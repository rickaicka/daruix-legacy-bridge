"""Read-only OC references for payment requests; independent of OC numbering."""
import logging

import jpype
from fastapi import APIRouter, Depends, HTTPException, Query

from app.dependencies import get_repository
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import LegacyRepository, text
from app.security import require_service_auth

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_service_auth)])
# This is the fiscal source used by T_Nota Fiscal.codreq in the SGO.
TABLE = 'Requisi\u00e7\u00e3o de Mat'
FIELDS = ('codigo', 'pc', 'fornec', 'cancel')


def reference_code(number):
    # codigo is already the actual OC reference, not a per-PC sequence.
    raw = text(number)
    if not raw.isascii() or not raw.isdecimal() or int(raw) <= 0:
        return None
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
    seen = set()
    for row in projected_rows(table):
        if text(row.get('pc')).upper() != pc:
            continue
        code = reference_code(row.get('codigo'))
        if code is None:
            continue
        identifier = int(code)
        if identifier in seen:
            raise LegacyDatabaseUnavailable('Código de OC legado duplicado no PC.')
        seen.add(identifier)
        items.append({'legacy_id': identifier, 'pc': pc, 'code': code,
                      'legacy_number': code,
                      'supplier_name': text(row.get('fornec')),
                      'cancelled': bool(row.get('cancel'))})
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
