"""Read-only OC references for payment requests; independent of OC numbering."""
import logging
import re

import jpype
from fastapi import APIRouter, Depends, HTTPException, Query

from app.dependencies import get_repository
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import LegacyRepository, text
from app.security import require_service_auth

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_service_auth)])
TABLE = 'tblOrdemDeCompra'
FIELDS = ('ordemDeCompraId', 'ordemDeCompraPC', 'ordemDeCompraNumero',
          'ordemDeCompraFornecedor', 'ordemDeCompraCancelada')


def reference_code(pc, number):
    # Same full-code convention used by the existing OC sequence integration.
    # Keep other historical numbers verbatim; never invent an OC sequence.
    raw = text(number)
    if not raw.isascii() or not raw.isdecimal():
        return None
    if re.fullmatch(r'PC[0-9]{5}', pc) and len(raw) <= 3:
        return pc[2:] + raw.zfill(3)
    return raw


def projected_rows(table):
    cols = jpype.JClass('java.util.ArrayList')()
    for field in FIELDS:
        cols.add(field)
    cursor = table.newCursor().toCursor()
    while True:
        row = cursor.getNextRow(cols)
        if row is None:
            return
        yield row


def catalog_rows(table, pc):
    columns = {str(c.getName()) for c in table.getColumns()}
    if not set(FIELDS).issubset(columns):
        raise LegacyDatabaseUnavailable('Estrutura de OCs legadas incompatível.')
    items = []
    for row in projected_rows(table):
        if text(row.get('ordemDeCompraPC')).upper() != pc:
            continue
        code = reference_code(pc, row.get('ordemDeCompraNumero'))
        identifier = row.get('ordemDeCompraId')
        if code is None or identifier is None:
            continue
        items.append({'legacy_id': int(identifier), 'pc': pc, 'code': code,
                      'legacy_number': text(row.get('ordemDeCompraNumero')),
                      'supplier_name': text(row.get('ordemDeCompraFornecedor')),
                      'cancelled': bool(row.get('ordemDeCompraCancelada'))})
    return sorted(items, key=lambda row: (row['code'], row['legacy_id']))


@router.get('/v1/payment-orders/purchase-order-catalog')
def purchase_order_catalog(
    pc: str = Query(min_length=1, max_length=20),
    repository: LegacyRepository = Depends(get_repository),
):
    pc = pc.strip().upper()
    if not pc:
        raise HTTPException(422, 'Informe o PC.')
    try:
        with repository.factory.connect() as database:
            table = database.getTable(TABLE)
            if table is None:
                raise LegacyDatabaseUnavailable('Tabela de OCs legadas indisponível.')
            return {'items': catalog_rows(table, pc), 'read_only': True}
    except LegacyDatabaseUnavailable:
        raise
    except Exception as error:
        logger.exception('Falha ao consultar catálogo de OCs para pagamentos.')
        raise HTTPException(503, 'Catálogo de OCs legadas indisponível.') from error
