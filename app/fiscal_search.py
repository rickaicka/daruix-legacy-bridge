"""Bounded, read-only search of fiscal entries, including unmatched historical rows."""
from decimal import Decimal, InvalidOperation
import logging

import jpype
from fastapi import APIRouter, Depends, HTTPException, Query

from app.dependencies import get_repository
from app.fiscal_invoices import NF_TABLE, NF_FIELDS, checked_table, indexed_rows, project
from app.fiscal_extensions import normalized
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import LegacyRepository, text
from app.security import require_service_auth

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/v1/fiscal-invoices', dependencies=[Depends(require_service_auth)])
SCAN_BUDGET = 2000
MAX_ID = 2147483647


def primary_rows(table, after_id):
    index = next((i for i in table.getIndexes() if str(i.getName()) == 'PrimaryKey'), None)
    if (index is None or not bool(index.isUnique())
            or [str(c.getName()) for c in index.getColumns()] != ['CODIGO']):
        raise LegacyDatabaseUnavailable('Índice primário fiscal indisponível.')
    cols = jpype.JClass('java.util.ArrayList')()
    for field in NF_FIELDS:
        cols.add(field)
    key = jpype.JClass('java.lang.Integer')(after_id)
    cursor = (index.newCursor().setStartEntry(key).setStartRowInclusive(False).toCursor())
    while True:
        row = cursor.getNextRow(cols)
        if row is None:
            return
        yield row


def matches(row, *, pc='', oc_code=None, invoice_number='', supplier='', amount=None,
            kind=None, situation=None):
    if pc and normalized(row.get('pc')) != pc:
        return False
    if oc_code is not None and row.get('codreq') != oc_code:
        return False
    if invoice_number and normalized(invoice_number) not in normalized(row.get('numnf')):
        return False
    if supplier and normalized(supplier) not in normalized(row.get('fornecnf')):
        return False
    if kind is not None and row.get('nfTipoLancamento') != kind:
        return False
    if situation is not None and row.get('nfSituacao') != situation:
        return False
    if amount is not None:
        try:
            return row.get('valor') is not None and Decimal(str(row['valor'])) == amount
        except InvalidOperation:
            raise LegacyDatabaseUnavailable('Valor fiscal legado inválido.') from None
    return True


def read_search(database, *, after_id=0, limit=50, **filters):
    table = checked_table(database, NF_TABLE, NF_FIELDS)
    # An OC-specific lookup uses its existing index. Other searches advance
    # on the primary key in bounded windows, even if there are no matches.
    oc_code = filters.get('oc_code')
    if oc_code is not None:
        rows = [project(row, NF_FIELDS) for row in
                indexed_rows(table, NF_FIELDS, 'codreq', 'codreq', oc_code)]
        identifiers = [row['CODIGO'] for row in rows]
        if (any(type(i) is not int or not 0 < i <= MAX_ID for i in identifiers)
                or len(set(identifiers)) != len(identifiers)
                or any(row['codreq'] != oc_code for row in rows)):
            raise LegacyDatabaseUnavailable('Índice fiscal retornou referência inválida.')
        candidates = (row for row in sorted(rows, key=lambda row: row['CODIGO'])
                      if row['CODIGO'] > after_id)
    else:
        candidates = (project(row, NF_FIELDS) for row in primary_rows(table, after_id))
    items, scanned, last = [], 0, after_id
    next_id = None
    for row in candidates:
        identifier = row['CODIGO']
        if type(identifier) is not int or not last < identifier <= MAX_ID:
            raise LegacyDatabaseUnavailable('Cursor fiscal inválido ou duplicado.')
        last = identifier
        scanned += 1
        if matches(row, **filters):
            items.append(row)
        if scanned >= SCAN_BUDGET or len(items) >= limit:
            next_id = last if last < MAX_ID else None
            break
    return {'items': items, 'limit': limit, 'scanned': scanned,
            'next_after_id': next_id, 'read_only': True, 'oc_verified': False}


@router.get('/search/')
def search_fiscal(pc: str = Query(default='', max_length=20),
                  oc_code: int | None = Query(default=None, ge=1, le=MAX_ID),
                  invoice_number: str = Query(default='', max_length=255),
                  supplier: str = Query(default='', max_length=255),
                  amount: Decimal | None = Query(default=None, max_digits=36, decimal_places=4),
                  kind: int | None = Query(default=None, ge=0, le=5),
                  situation: int | None = Query(default=None, ge=0, le=1),
                  after_id: int = Query(default=0, ge=0, le=MAX_ID),
                  limit: int = Query(default=50, ge=1, le=100),
                  repository: LegacyRepository = Depends(get_repository)):
    try:
        with repository.factory.connect() as db:
            return read_search(db, pc=normalized(pc), oc_code=oc_code,
                               invoice_number=text(invoice_number), supplier=text(supplier),
                               amount=amount, kind=kind, situation=situation,
                               after_id=after_id, limit=limit)
    except LegacyDatabaseUnavailable:
        raise
    except Exception as exc:
        logger.exception('Falha na pesquisa fiscal legada.')
        raise HTTPException(503, 'Pesquisa fiscal legada indisponível.') from exc
