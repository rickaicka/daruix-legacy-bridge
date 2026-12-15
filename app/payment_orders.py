"""Private, read-only integration with the payment Access database.

This is a service API; end-user authorization belongs to the Django BFF.
Never use the historical T_LANÇAMENTOS-20-05-2024 as a fallback.
"""
import logging
from typing import Any

import jpype
from fastapi import APIRouter, Depends, Query, HTTPException

from app.config import Settings, get_settings
from app.legacy.connection import AccessConnectionFactory, LegacyDatabaseUnavailable
from app.legacy.repository import json_value
from app.security import require_service_auth

logger = logging.getLogger(__name__)
TABLE = 'T_LANÇAMENTOS'
# Explicit projection: no complex attachments, payroll, bank details or PIX keys.
FIELDS = (
    'CODCONTA', 'TIPO', 'pc', 'lancamentoTipo', 'AUT', 'statusD',
    'cancelada', 'opDescartada', 'ocultarRegistro', 'dataDeEmissao',
    'VENCIMENTO', 'PAGAMENTO', 'VALORD', 'VALOR QUITADO',
    'centronome', 'LANÇAMENTO', 'ordemDeCompraNumero',
    'fornecedorID', 'favorecidoID', 'pagadorID',
)
router = APIRouter(prefix='/v1/payment-orders', dependencies=[Depends(require_service_auth)])


def get_payment_factory(settings: Settings = Depends(get_settings)) -> AccessConnectionFactory:
    if settings.legacy_payment_db_path is None:
        raise LegacyDatabaseUnavailable('Base de pagamentos não configurada.')
    if settings.legacy_payment_db_path.resolve() == settings.legacy_db_path.resolve():
        raise LegacyDatabaseUnavailable('Base de pagamentos deve ser independente da base principal.')
    return AccessConnectionFactory(settings, database_path=settings.legacy_payment_db_path)


def payment_table(database: Any) -> Any:
    # The exact table name is fixed by the verified schema.
    table = database.getTable(TABLE)
    if table is None:
        raise LegacyDatabaseUnavailable('Tabela de pagamentos indisponível.')
    columns = {str(c.getName()) for c in table.getColumns()}
    if not set(FIELDS).issubset(columns):
        raise LegacyDatabaseUnavailable('Estrutura da base de pagamentos incompatível.')
    return table


def java_columns():
    cols = jpype.JClass('java.util.ArrayList')()
    for name in FIELDS:
        cols.add(name)
    return cols


def read_page(table, after_id: int | None, limit: int) -> dict:
    # Read in primary key order, not in physical table order. Bound the scan
    # even when the database contains long runs of non-debit transactions.
    builder = table.newCursor().setIndexByName('PrimaryKey')
    if after_id is not None:
        builder.setStartEntry(jpype.JClass('java.lang.Integer')(after_id))
        builder.setStartRowInclusive(False)
    cursor = builder.toCursor()
    cols = java_columns()
    items = []
    scanned = 0
    last = after_id
    scan_limit = max(100, limit * 5)
    exhausted = False
    while scanned < scan_limit and len(items) < limit:
        row = cursor.getNextRow(cols)
        if row is None:
            exhausted = True
            break
        scanned += 1
        identifier = int(row.get('CODCONTA'))
        if last is not None and identifier <= last:
            raise RuntimeError('Ordem do índice de pagamentos inválida.')
        last = identifier
        if str(row.get('TIPO') or '').strip().upper() != 'D':
            continue
        item = {name: json_value(row.get(name)) for name in FIELDS}
        item['CODCONTA'] = identifier
        items.append(item)
    # A full page may be followed by an empty terminal page. Consumers must
    # continue until next_after_id is null, even if a page contains no debits.
    return {'items': items, 'limit': limit, 'scanned': scanned,
            'next_after_id': None if exhausted else last}


@router.get('/health/ready')
def payment_readiness(factory: AccessConnectionFactory = Depends(get_payment_factory)):
    try:
        with factory.connect() as database:
            table = payment_table(database)
            return {'status': 'ok', 'database': 'reachable', 'table': TABLE,
                    'row_count': int(table.getRowCount()), 'read_only': True}
    except LegacyDatabaseUnavailable:
        raise
    except Exception as exc:
        logger.exception('Falha ao verificar base de pagamentos.')
        raise HTTPException(503, 'Base de pagamentos indisponível.') from exc


@router.get('/')
def payment_orders(
    after_id: int | None = Query(default=None, ge=0, le=2147483647),
    limit: int = Query(default=100, ge=1, le=200),
    factory: AccessConnectionFactory = Depends(get_payment_factory),
):
    try:
        with factory.connect() as database:
            return read_page(payment_table(database), after_id, limit)
    except LegacyDatabaseUnavailable:
        raise
    except Exception as exc:
        logger.exception('Falha na leitura paginada de pagamentos.')
        raise HTTPException(503, 'Não foi possível consultar pagamentos legados.') from exc
