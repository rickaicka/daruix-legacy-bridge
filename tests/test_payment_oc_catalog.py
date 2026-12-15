from unittest.mock import MagicMock

import pytest

from app.legacy.connection import LegacyDatabaseUnavailable
from app.payment_oc_catalog import FIELDS, catalog_rows, reference_code


def test_reference_formats():
    assert reference_code('PC21071', 0) == '21071000'
    assert reference_code('PC21071', 10) == '21071010'
    assert reference_code('PC21071', 21071010) == '21071010'
    assert reference_code('AD00001', 10) == '10'
    assert reference_code('PC21071', None) is None


def test_catalog_filters_pc_and_preserves_cancellation_and_duplicates(monkeypatch):
    table = MagicMock()
    table.getColumns.return_value = [type('Col', (), {'getName': lambda self, n=n: n})() for n in FIELDS]
    rows = [
        dict(ordemDeCompraId=1, ordemDeCompraPC=' pc21071 ', ordemDeCompraNumero=10, ordemDeCompraFornecedor='Teste', ordemDeCompraCancelada=True, secret='not exposed'),
        dict(ordemDeCompraId=2, ordemDeCompraPC='PC21072', ordemDeCompraNumero=10),
        dict(ordemDeCompraId=3, ordemDeCompraPC='PC21071', ordemDeCompraNumero=21071010),
    ]
    monkeypatch.setattr('app.payment_oc_catalog.projected_rows', lambda table: rows)
    result = catalog_rows(table, 'PC21071')
    assert [r['legacy_id'] for r in result] == [1, 3]
    assert result[0]['cancelled'] is True
    assert result[0]['code'] == result[1]['code'] == '21071010'
    assert 'secret' not in result[0]


def test_invalid_schema_fails_closed():
    table = MagicMock()
    table.getColumns.return_value = []
    with pytest.raises(LegacyDatabaseUnavailable):
        catalog_rows(table, 'PC21071')
