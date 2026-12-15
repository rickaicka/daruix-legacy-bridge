from pathlib import Path
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.legacy.connection import LegacyDatabaseUnavailable
from app.main import app
from app.payment_orders import FIELDS, get_payment_factory, read_page


def test_secondary_database_does_not_change_primary(tmp_path):
    main = tmp_path / 'SGO.accdb'
    payment = tmp_path / 'payments.accdb'
    main.touch(); payment.touch()
    settings = Settings(bridge_service_token='test', legacy_db_path=main,
                        legacy_payment_db_path=payment)
    factory = get_payment_factory(settings)
    assert factory.validate() == payment.resolve()
    assert settings.legacy_db_path == main


def test_unconfigured_database_fails_closed():
    with pytest.raises(LegacyDatabaseUnavailable):
        get_payment_factory(Settings(bridge_service_token='test', legacy_payment_db_path=None))


def test_same_database_is_rejected(tmp_path):
    path = tmp_path / 'SGO.accdb'
    with pytest.raises(LegacyDatabaseUnavailable):
        get_payment_factory(Settings(bridge_service_token='test', legacy_db_path=path,
                                     legacy_payment_db_path=path))


def test_page_projects_columns_and_excludes_credit(monkeypatch):
    monkeypatch.setattr('app.payment_orders.java_columns', lambda: FIELDS)
    table = MagicMock()
    cursor = table.newCursor.return_value.setIndexByName.return_value.toCursor.return_value
    cursor.getNextRow.side_effect = [dict(CODCONTA=10, TIPO='C'),
                                    dict(CODCONTA=11, TIPO='D', lancamentoTipo='rh'), None]
    result = read_page(table, None, 10)
    assert [item['CODCONTA'] for item in result['items']] == [11]
    assert result['next_after_id'] is None
    assert result['scanned'] == 2
    assert all(call.args == (FIELDS,) for call in cursor.getNextRow.call_args_list)
    assert 'comprovante' not in result['items'][0]
    assert 'pixChave' not in result['items'][0]


def test_page_continuation(monkeypatch):
    monkeypatch.setattr('app.payment_orders.java_columns', lambda: FIELDS)
    monkeypatch.setattr('app.payment_orders.jpype.JClass', lambda name: int)
    table = MagicMock()
    builder = table.newCursor.return_value.setIndexByName.return_value
    builder.toCursor.return_value.getNextRow.return_value = dict(CODCONTA=12, TIPO='D')
    result = read_page(table, 11, 1)
    builder.setStartEntry.assert_called_once_with(11)
    builder.setStartRowInclusive.assert_called_once_with(False)
    assert result['next_after_id'] == 12


def test_readiness_requires_token_and_old_health_works():
    settings = Settings(bridge_service_token='test-payment', bridge_allowed_clients='testclient')
    table = MagicMock()
    table.getColumns.return_value = [type('Col', (), {'getName': lambda self, n=n: n})() for n in FIELDS]
    table.getRowCount.return_value = 28724
    database = MagicMock()
    database.getTable.return_value = table
    @contextmanager
    def connect():
        yield database
    factory = MagicMock()
    factory.connect = connect
    overrides = dict(app.dependency_overrides)
    try:
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_payment_factory] = lambda: factory
        with TestClient(app) as client:
            assert client.get('/health/live').status_code == 200
            assert client.get('/v1/payment-orders/health/ready').status_code == 401
            assert client.get('/v1/payment-orders/health/ready', headers={'Authorization':'Bearer test-payment'}).json()['row_count'] == 28724
            assert client.post('/v1/payment-orders/', headers={'Authorization':'Bearer test-payment'}).status_code == 405
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(overrides)


def test_scan_is_bounded_when_only_credits(monkeypatch):
    monkeypatch.setattr('app.payment_orders.java_columns', lambda: FIELDS)
    table = MagicMock()
    cursor = table.newCursor.return_value.setIndexByName.return_value.toCursor.return_value
    cursor.getNextRow.side_effect = [dict(CODCONTA=i, TIPO='C') for i in range(1, 101)]
    result = read_page(table, None, 1)
    assert result['items'] == []
    assert result['scanned'] == 100
    assert result['next_after_id'] == 100


def test_primary_connection_stays_default(tmp_path):
    from app.legacy.connection import AccessConnectionFactory
    main = tmp_path / 'main.accdb'
    main.touch()
    settings = Settings(bridge_service_token='test', legacy_db_path=main,
                        legacy_payment_db_path=tmp_path / 'payment.accdb')
    assert AccessConnectionFactory(settings).validate() == main.resolve()
