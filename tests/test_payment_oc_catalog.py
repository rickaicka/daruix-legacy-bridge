from unittest.mock import MagicMock

import pytest

from app.legacy.connection import LegacyDatabaseUnavailable
from app.payment_oc_catalog import FIELDS, TABLE, catalog_rows, purchase_order_catalog, reference_code


def test_reference_formats():
    assert reference_code(21071010) == '21071010'
    assert reference_code(10) == '10'  # never synthesize a PC prefix
    assert reference_code(0) is None
    assert reference_code(-1) is None
    assert reference_code(None) is None


def mock_table(rows, monkeypatch):
    table = MagicMock()
    table.getColumns.return_value = [type('Col', (), {'getName': lambda self, n=n: n})() for n in FIELDS]
    monkeypatch.setattr('app.payment_oc_catalog.projected_rows', lambda table: rows)
    return table


def test_catalog_filters_pc_and_preserves_cancellation(monkeypatch):
    table = mock_table([
        dict(codigo=25017002, pc=' pc25017 ', fornec='Teste', cancel=True, secret='not exposed'),
        dict(codigo=25018001, pc='PC25018'),
        dict(codigo=25017001, pc='PC25017', fornec='Outro', cancel=False),
        dict(codigo=None, pc='PC25017'),
    ], monkeypatch)
    result = catalog_rows(table, 'PC25017')
    assert [r['legacy_id'] for r in result] == [25017001, 25017002]
    assert result[1] == {'legacy_id': 25017002, 'pc': 'PC25017', 'code': '25017002',
                         'legacy_number': '25017002', 'supplier_name': 'Teste', 'cancelled': True}
    assert result[0]['cancelled'] is False
    assert catalog_rows(table, 'PC26064') == []


def test_duplicate_code_fails_closed(monkeypatch):
    table = mock_table([dict(codigo=25017001, pc='PC25017')] * 2, monkeypatch)
    with pytest.raises(LegacyDatabaseUnavailable):
        catalog_rows(table, 'PC25017')


def test_invalid_schema_fails_closed():
    table = MagicMock()
    table.getColumns.return_value = []
    with pytest.raises(LegacyDatabaseUnavailable):
        catalog_rows(table, 'PC21071')


def test_route_uses_fiscal_source(monkeypatch):
    repository = MagicMock()
    database = repository.factory.connect.return_value.__enter__.return_value
    table = mock_table([dict(codigo=25017001, pc='PC25017', fornec='Teste', cancel=False)], monkeypatch)
    database.getTable.return_value = table
    payload = purchase_order_catalog(' pc25017 ', repository)
    assert TABLE == 'Requisi\u00e7\u00e3o de Mat'
    database.getTable.assert_called_once_with(TABLE)
    assert payload['read_only'] is True
    assert payload['items'][0]['code'] == '25017001'
