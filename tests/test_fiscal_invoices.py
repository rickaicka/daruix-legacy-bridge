from datetime import datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException

from app.config import Settings, get_settings
from app.dependencies import get_repository
from app.fiscal_invoices import OC_TABLE, NF_TABLE, OC_FIELDS, NF_FIELDS, read_invoices
from app.legacy.connection import LegacyDatabaseUnavailable
from app.main import app


def fixture_db(monkeypatch, *, orders=None, invoices=None, missing_field=None):
    order = dict(codigo=25017001, pc=' PC25017 ', fornec='Teste', vconf=Decimal('1000.00'),
                 pgCli=False, pgDaruix=True, cancel=False)
    if orders is None:
        orders = [order]
    if invoices is None:
        invoices = [
            dict(CODIGO=3, codreq=25017001, pc='pc25017', nfTipoLancamento=3,
                 notaFiscalOrigemID=1, valor=Decimal('50.00'), nfValorBruto=Decimal('1000.00')),
            dict(CODIGO=1, codreq=25017001, pc='PC25017', nfTipoLancamento=0,
                 valor=Decimal('950.00'), nfValorBruto=Decimal('1000.00'), emissao=datetime(2026, 12, 1),
                 nfSituacao=0, notacancelada=False, secret='not exposed'),
            dict(CODIGO=2, codreq=25017001, pc='PC25017', nfTipoLancamento=None, nfSituacao=None),
            dict(CODIGO=4, codreq=25017001, pc='PC25018'),
            dict(CODIGO=5, codreq=25017002, pc='PC25017'),
            dict(CODIGO=6, codreq=25017001, pc=None),
        ]
    db = MagicMock()
    tables = {}
    rows_by_table = {}
    for name, fields, rows in [(OC_TABLE, OC_FIELDS, orders), (NF_TABLE, NF_FIELDS, invoices)]:
        table = MagicMock()
        table.getColumns.return_value = [type('Col', (), {'getName': lambda self, n=n: n})()
                                           for n in fields if n != missing_field]
        tables[name] = table
        rows_by_table[table] = (fields, rows)
    db.getTable.side_effect = tables.get
    def projected(table, fields):
        expected, rows = rows_by_table[table]
        assert fields == expected
        return iter(rows)
    monkeypatch.setattr('app.fiscal_invoices.projected_rows', projected)
    return db


def test_exact_pc_and_oc_and_raw_values(monkeypatch):
    db = fixture_db(monkeypatch)
    payload = read_invoices(db, 'PC25017', 25017001, None, 100)
    assert payload['read_only'] is True
    assert payload['count'] == 3
    assert payload['purchase_order']['pgDaruix'] is True
    assert payload['purchase_order']['vconf'] == '1000.00'
    assert [r['CODIGO'] for r in payload['items']] == [1, 2, 3]
    first, second, third = payload['items']
    assert first['valor'] == '950.00' and first['nfValorBruto'] == '1000.00'
    assert first['emissao'] == '2026-12-01T00:00:00'
    assert 'secret' not in first
    assert second['nfTipoLancamento'] is None and second['nfSituacao'] is None
    assert third['notaFiscalOrigemID'] == 1 and third['nfTipoLancamento'] == 3
    assert payload['next_after_id'] is None


def test_cursor_pagination(monkeypatch):
    db = fixture_db(monkeypatch)
    first = read_invoices(db, 'PC25017', 25017001, None, 2)
    assert first['next_after_id'] == 2
    second = read_invoices(db, 'PC25017', 25017001, first['next_after_id'], 2)
    assert [r['CODIGO'] for r in second['items']] == [3]
    assert second['count'] == 3 and second['next_after_id'] is None
    empty = read_invoices(db, 'PC25017', 25017001, 3, 2)
    assert empty['items'] == [] and empty['next_after_id'] is None


def test_missing_oc_or_wrong_pc(monkeypatch):
    db = fixture_db(monkeypatch)
    for pc, code in [('PC25018', 25017001), ('PC25017', 999)]:
        with pytest.raises(HTTPException) as error:
            read_invoices(db, pc, code, None, 100)
        assert error.value.status_code == 404


def test_empty_invoices(monkeypatch):
    db = fixture_db(monkeypatch, invoices=[])
    payload = read_invoices(db, 'PC25017', 25017001, None, 100)
    assert payload['count'] == 0 and payload['items'] == []


def test_old_schema_fails_closed(monkeypatch):
    db = fixture_db(monkeypatch, missing_field='nfTipoLancamento')
    with pytest.raises(LegacyDatabaseUnavailable):
        read_invoices(db, 'PC25017', 25017001, None, 100)


def test_duplicate_fiscal_id_fails_closed(monkeypatch):
    row = dict(CODIGO=1, codreq=25017001, pc='PC25017')
    db = fixture_db(monkeypatch, invoices=[row, row])
    with pytest.raises(LegacyDatabaseUnavailable):
        read_invoices(db, 'PC25017', 25017001, None, 100)


def test_duplicate_order_code_fails_closed(monkeypatch):
    db = fixture_db(monkeypatch, orders=[dict(codigo=25017001, pc=p) for p in ['PC25017', 'PC25018']])
    with pytest.raises(LegacyDatabaseUnavailable):
        read_invoices(db, 'PC25017', 25017001, None, 100)


def test_service_auth_and_get_only(monkeypatch):
    db = fixture_db(monkeypatch)
    repo = MagicMock()
    repo.factory.connect.return_value.__enter__.return_value = db
    settings = Settings(bridge_service_token='test-fiscal', bridge_allowed_clients='testclient')
    overrides = dict(app.dependency_overrides)
    try:
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_repository] = lambda: repo
        url = '/v1/fiscal-invoices/?pc=pc25017&oc_code=25017001'
        headers = {'Authorization': 'Bearer test-fiscal'}
        with TestClient(app) as client:
            assert client.get(url).status_code == 401
            assert client.get(url, headers=headers).json()['count'] == 3
            assert client.post(url, headers=headers).status_code == 405
            assert client.get('/v1/fiscal-invoices/?pc=PC25017&oc_code=0', headers=headers).status_code == 422
            assert client.get(url + '&limit=201', headers=headers).status_code == 422
            assert client.get('/health/live').status_code == 200
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)
