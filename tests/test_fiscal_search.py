from decimal import Decimal
from unittest.mock import MagicMock, call

import pytest
from fastapi.testclient import TestClient

from app import fiscal_search as fs
from app.config import Settings, get_settings
from app.dependencies import get_repository
from app.legacy.connection import LegacyDatabaseUnavailable
from app.main import app


def row(i, **fields):
    return dict(CODIGO=i, codreq=25017001, pc='PC25017', numnf='001072',
                fornecnf='Fornecedor Teste', valor=Decimal('100.00'), **fields)


def fixture(monkeypatch, rows):
    db = MagicMock()
    monkeypatch.setattr(fs, 'checked_table', lambda *args: db)
    monkeypatch.setattr(fs, 'primary_rows', lambda table, cursor: (r for r in rows if r['CODIGO'] > cursor))
    return db


def test_filters_and_cursor(monkeypatch):
    a, b, c = row(1), row(2), row(3)
    b['pc'] = 'PC00001'
    db = fixture(monkeypatch, [a, b, c])
    page = fs.read_search(db, pc='PC25017', supplier='teste', invoice_number='001',
                          amount=Decimal('100'), limit=1)
    assert [r['CODIGO'] for r in page['items']] == [1]
    page = fs.read_search(db, pc='PC25017', after_id=page['next_after_id'])
    assert [r['CODIGO'] for r in page['items']] == [3]
    assert page['next_after_id'] is None
    assert page['read_only'] and page['oc_verified'] is False


def test_empty_window_advances(monkeypatch):
    db = fixture(monkeypatch, [row(i) for i in range(1, 5)])
    monkeypatch.setattr(fs, 'SCAN_BUDGET', 2)
    page = fs.read_search(db, pc='PC00000')
    assert page['items'] == [] and page['next_after_id'] == 2
    assert page['scanned'] == 2
    page = fs.read_search(db, pc='PC25017', after_id=2)
    assert [r['CODIGO'] for r in page['items']] == [3, 4]


def test_indexed_oc_sort_and_duplicate(monkeypatch):
    db = fixture(monkeypatch, [])
    monkeypatch.setattr(fs, 'indexed_rows', lambda *args: iter([row(3), row(1)]))
    page = fs.read_search(db, oc_code=25017001, limit=1)
    assert page['items'][0]['CODIGO'] == 1
    assert page['next_after_id'] == 1
    monkeypatch.setattr(fs, 'indexed_rows', lambda *args: iter([row(1), row(1)]))
    with pytest.raises(LegacyDatabaseUnavailable):
        fs.read_search(db, oc_code=25017001)


def test_primary_bounds(monkeypatch):
    table, index = MagicMock(), MagicMock()
    table.getIndexes.return_value = [index]
    index.getName.return_value = 'PrimaryKey'
    index.isUnique.return_value = True
    index.getColumns.return_value = [MagicMock()]
    index.getColumns.return_value[0].getName.return_value = 'CODIGO'
    builder = index.newCursor.return_value
    builder.setStartEntry.return_value = builder
    builder.setStartRowInclusive.return_value = builder
    builder.toCursor.return_value.getNextRow.side_effect = [row(5), None]
    cols = MagicMock()
    monkeypatch.setattr(fs.jpype, 'JClass', {'java.util.ArrayList': lambda: cols, 'java.lang.Integer': int}.__getitem__)
    assert [r['CODIGO'] for r in fs.primary_rows(table, 4)] == [5]
    assert builder.method_calls == [call.setStartEntry(4), call.setStartRowInclusive(False), call.toCursor()]
    index.isUnique.return_value = False
    with pytest.raises(LegacyDatabaseUnavailable):
        list(fs.primary_rows(table, 4))


def test_auth_and_read_only(monkeypatch):
    db = fixture(monkeypatch, [row(1)])
    repo = MagicMock()
    repo.factory.connect.return_value.__enter__.return_value = db
    settings = Settings(bridge_service_token='test-fiscal', bridge_allowed_clients='testclient')
    app.dependency_overrides.update({get_settings: lambda: settings, get_repository: lambda: repo})
    try:
        with TestClient(app) as client:
            url = '/v1/fiscal-invoices/search/'
            headers = {'Authorization': 'Bearer test-fiscal'}
            assert client.get(url).status_code == 401
            assert client.get(url, headers=headers).json()['items'][0]['CODIGO'] == 1
            assert client.get(url + '?limit=101', headers=headers).status_code == 422
            assert client.post(url, headers=headers).status_code == 405
    finally:
        app.dependency_overrides.clear()
