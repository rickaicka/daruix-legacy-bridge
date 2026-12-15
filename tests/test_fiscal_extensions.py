from datetime import date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.dependencies import get_repository
from app.fiscal_extensions import (OC_SOURCES, HIST_FIELDS, WORK_FIELDS, RULE_FIELDS,
                                    read_historical, read_rates)
from app.fiscal_invoices import OC_FIELDS, NF_FIELDS, NF_TABLE
from app.main import app

PC = 'PC25017'
CODE = 25017001
DAY = date(2026, 12, 15)


def setup(monkeypatch, *, sources=None, works=None, rules=None, invoices=None):
    tables = {}
    records = {}
    sources = sources or {}
    for source, name in OC_SOURCES:
        fields = OC_FIELDS if source == 'CURRENT' else HIST_FIELDS
        records[name] = (fields, sources.get(source, []))
    records[NF_TABLE] = (NF_FIELDS, invoices or [])
    records['Cadastro Obra'] = (WORK_FIELDS, works or [])
    records['tblISSRegra'] = (RULE_FIELDS, rules or [])
    for name, (fields, rows) in records.items():
        table = MagicMock()
        table.getColumns.return_value = [type('Col', (), {'getName': lambda self, n=n: n})() for n in fields]
        tables[name] = table
    by_table = {table: records[name] for name, table in tables.items()}
    db = MagicMock()
    db.getTable.side_effect = tables.get

    def indexed(table, fields, index, key, value):
        assert fields == by_table[table][0]
        assert index == ('PrimaryKey' if key == 'codigo' else 'codreq')
        return iter(r for r in by_table[table][1] if r.get(key) == value)

    def projected(table, fields):
        assert fields == by_table[table][0]
        return iter(by_table[table][1])

    monkeypatch.setattr('app.fiscal_extensions.indexed_rows', indexed)
    monkeypatch.setattr('app.fiscal_invoices.indexed_rows', indexed)
    monkeypatch.setattr('app.fiscal_extensions.projected_rows', projected)
    return db


def oc(pc=PC, value='100.00'):
    return dict(codigo=CODE, pc=pc, vconf=Decimal(value))


def work(iss=None, inss=None, city=' Lins ', uf='sp'):
    return dict(pc=PC, cident=city, estent=uf, aliquotaISS=iss, aliquotaINSS=inss)


def rule(identifier, rate='0.02', effective=datetime(2026, 1, 1), city='Lins', uf='SP', active=True):
    return dict(issRegraID=identifier, municipio=city, UF=uf, aliquota=rate, vigencia=effective, ativo=active)


@pytest.mark.parametrize('source', ['CURRENT', 'HISTORY', 'BACKUP'])
def test_historical_sources_and_pagination(monkeypatch, source):
    db = setup(monkeypatch, sources={source: [oc()]}, invoices=[
        dict(CODIGO=2, codreq=CODE, pc=PC), dict(CODIGO=1, codreq=CODE, pc=PC),
        dict(CODIGO=3, codreq=CODE, pc='PC99999')])
    result = read_historical(db, PC, CODE, None, 1)
    assert result['order_source'] == source and result['read_only'] is True
    assert result['count'] == 2 and result['next_after_id'] == 1
    assert [r['CODIGO'] for r in result['items']] == [1]
    assert read_historical(db, PC, CODE, 1, 1)['items'][0]['CODIGO'] == 2


def test_priority_and_conflicts(monkeypatch):
    db = setup(monkeypatch, sources={'CURRENT': [oc()], 'HISTORY': [oc(value='100.0000')],
                                    'BACKUP': [oc(value='200.00')]})
    result = read_historical(db, PC, CODE, None, 100)
    assert result['order_source'] == 'CURRENT'
    assert result['order_sources'] == ['CURRENT', 'HISTORY', 'BACKUP']
    assert result['conflicting_fields'] == ['vconf']
    assert result['purchase_order']['vconf'] == '100.00'


@pytest.mark.parametrize('sources,status', [({}, 404), ({'HISTORY': [oc('PC99999')]}, 404),
    ({'HISTORY': [oc()], 'BACKUP': [oc('PC99999')]}, 409)])
def test_wrong_pc_or_missing(monkeypatch, sources, status):
    with pytest.raises(HTTPException) as exc:
        read_historical(setup(monkeypatch, sources=sources), PC, CODE, None, 100)
    assert exc.value.status_code == status


def test_work_rate_precedes_municipal(monkeypatch):
    result = read_rates(setup(monkeypatch, works=[work('0.05', '0.11')], rules=[rule(1)]), PC, DAY)
    assert result['iss']['source'] == 'WORK' and result['iss']['rate'] == '0.05'
    assert result['inss']['rate'] == '0.11'


def test_latest_active_same_municipality_and_date(monkeypatch):
    result = read_rates(setup(monkeypatch, works=[work()], rules=[rule(1), rule(2, '0.03'),
        rule(3, '0.04', datetime(2027,1,1)), rule(4, active=False), rule(5, city='Outra'),
        rule(6, uf='RJ'), rule(7, effective=datetime(2025,1,1))]), PC, DAY)
    assert result['iss']['rule_id'] == 2 and result['iss']['rate'] == '0.03'
    assert result['inss']['rate'] is None


@pytest.mark.parametrize('works,rules,expected', [([], [rule(1)], 'UNCONFIGURED'),
    ([work(city=None)], [rule(1)], 'UNCONFIGURED'),
    ([work(iss='0', inss='2')], [rule(1, effective=datetime(2027,1,1))], 'UNCONFIGURED'),
    ([work()], [rule(1), rule(2,'2')], 'INVALID_MUNICIPAL_RULE')])
def test_missing_or_invalid_rate_never_becomes_zero(monkeypatch, works, rules, expected):
    result = read_rates(setup(monkeypatch, works=works, rules=rules), PC, DAY)
    assert result['iss']['source'] == expected and result['iss']['rate'] is None
    assert result['inss']['rate'] is None


def test_routes_authenticated_get_only(monkeypatch):
    db = setup(monkeypatch, sources={'HISTORY': [oc()]}, works=[work()], rules=[rule(1)])
    repo = MagicMock()
    repo.factory.connect.return_value.__enter__.return_value = db
    settings = Settings(bridge_service_token='test-fiscal', bridge_allowed_clients='testclient')
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)
    monkeypatch.setitem(app.dependency_overrides, get_repository, lambda: repo)
    headers = {'Authorization': 'Bearer test-fiscal'}
    with TestClient(app) as client:
        for url in (f'/v1/fiscal-invoices/historical/?pc={PC}&oc_code={CODE}',
                    f'/v1/fiscal-invoices/tax-rates/?pc={PC}&reference_date={DAY}'):
            assert client.get(url).status_code == 401
            assert client.get(url, headers=headers).status_code == 200
            assert client.post(url, headers=headers).status_code == 405
        assert client.get(f'/v1/fiscal-invoices/tax-rates/?pc={PC}',headers=headers).status_code == 422
        assert client.get(f'/v1/fiscal-invoices/?pc={PC}&oc_code={CODE}',headers=headers).status_code == 404
