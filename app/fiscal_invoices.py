"""Private read-only fiscal tracking for one current legacy purchase order.

Return the Access values, not a computed payable balance or OP eligibility.
Historical orders and orphaned fiscal entries are outside this first endpoint.
"""
import logging

import jpype
from fastapi import APIRouter, Depends, HTTPException, Query

from app.dependencies import get_repository
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import LegacyRepository, json_value, text
from app.security import require_service_auth
from app.payment_oc_catalog import TABLE as OC_TABLE

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/v1/fiscal-invoices', dependencies=[Depends(require_service_auth)])
NF_TABLE = 'T_Nota Fiscal'
OC_FIELDS = ('codigo', 'pc', 'fornec', 'fornecedorID', 'vconf', 'aut', 'cancel',
             'pgCli', 'pgDaruix', 'pgOpcional', 'quitado', 'encerrado')
NF_FIELDS = (
    'CODIGO', 'codreq', 'pc', 'numnf', 'fornecnf', 'doc', 'emissao', 'vr',
    'valor', 'nfTipoLancamento', 'nfNatureza', 'nfSituacao', 'notaFiscalOrigemID',
    'nfValorBruto', 'issRegraID', 'nfAliquotaCalculada', 'nfValorCalculado',
    'boleto', 'notaf', 'notacancelada', 'ISS', 'INSS', 'status', 'autpg',
    'dataPagamentoReal', 'valorQuitado', 'usadaNaOP', 'solicitacaoDePagamentoID',
)
INT_FIELDS = {'CODIGO', 'codreq', 'codigo', 'fornecedorID', 'nfTipoLancamento',
              'nfNatureza', 'nfSituacao', 'notaFiscalOrigemID', 'issRegraID',
              'usadaNaOP', 'solicitacaoDePagamentoID'}
BOOL_FIELDS = {'aut', 'cancel', 'pgCli', 'pgDaruix', 'pgOpcional', 'quitado',
               'encerrado', 'boleto', 'notaf', 'notacancelada', 'ISS', 'INSS', 'autpg'}
MONEY_FIELDS = {'vconf', 'valor', 'nfValorBruto', 'nfValorCalculado', 'valorQuitado'}


def project(row, fields):
    result = {}
    for name in fields:
        value = row.get(name)
        if value is None:
            result[name] = None
        elif name in INT_FIELDS:
            result[name] = int(value)
        elif name in BOOL_FIELDS:
            result[name] = bool(value.booleanValue()) if hasattr(value, 'booleanValue') else bool(value)
        elif name in MONEY_FIELDS:
            result[name] = str(json_value(value))
        elif name == 'nfAliquotaCalculada':
            result[name] = float(value)
        else:
            result[name] = json_value(value)
    return result


def checked_table(database, name, fields):
    table = database.getTable(name)
    if table is None:
        raise LegacyDatabaseUnavailable('Tabela fiscal legada indisponível.')
    columns = {str(col.getName()) for col in table.getColumns()}
    if not set(fields).issubset(columns):
        raise LegacyDatabaseUnavailable('Estrutura fiscal legada incompatível.')
    return table


def indexed_rows(table, fields, index_name, key_field, oc_code):
    # Only use the verified Access indexes. Do not silently fall back to
    # scanning the full fiscal table if an index disappears or changes.
    index = next((i for i in table.getIndexes()
                  if str(i.getName()) == index_name), None)
    if index is None or [str(c.getName()) for c in index.getColumns()] != [key_field]:
        raise LegacyDatabaseUnavailable('Índice fiscal legado indisponível ou incompatível.')
    if key_field == 'codigo' and not bool(index.isUnique()):
        raise LegacyDatabaseUnavailable('Índice de OC legado não é único.')
    cols = jpype.JClass('java.util.ArrayList')()
    for field in fields:
        cols.add(field)
    key = jpype.JClass('java.lang.Integer')(oc_code)
    cursor = (index.newCursor()
              .setStartEntry(key)
              .setEndEntry(key)
              .setStartRowInclusive(True)
              .setEndRowInclusive(True)
              .toCursor())
    while True:
        row = cursor.getNextRow(cols)
        if row is None:
            return
        yield row


def read_invoices(database, pc, oc_code, after_id, limit):
    oc_table = checked_table(database, OC_TABLE, OC_FIELDS)
    order = None
    for row in indexed_rows(oc_table, OC_FIELDS, "PrimaryKey", "codigo", oc_code):
        if row.get('codigo') is None or int(row.get('codigo')) != oc_code:
            continue
        if order is not None:
            raise LegacyDatabaseUnavailable('Código de OC legado duplicado.')
        order = project(row, OC_FIELDS)
    if order is None or text(order['pc']).upper() != pc:
        raise HTTPException(404, 'OC não localizada no PC informado.')
    order['pc'] = pc
    return read_invoice_page(database, order, pc, oc_code, after_id, limit)


def read_invoice_page(database, order, pc, oc_code, after_id, limit):
    table = checked_table(database, NF_TABLE, NF_FIELDS)
    items = []
    seen = set()
    for row in indexed_rows(table, NF_FIELDS, "codreq", "codreq", oc_code):
        if row.get('codreq') is None or int(row.get('codreq')) != oc_code:
            continue
        if text(row.get('pc')).upper() != pc:
            # Never resolve inconsistent PC references by guessing.
            continue
        identifier = row.get('CODIGO')
        if identifier is None or int(identifier) <= 0 or int(identifier) in seen:
            raise LegacyDatabaseUnavailable('Identificador fiscal legado inválido ou duplicado.')
        identifier = int(identifier)
        seen.add(identifier)
        if after_id is None or identifier > after_id:
            item = project(row, NF_FIELDS)
            item['pc'] = pc
            items.append(item)
    items.sort(key=lambda item: item['CODIGO'])
    page = items[:limit]
    return {'purchase_order': order, 'items': page, 'count': len(seen),
            'limit': limit, 'next_after_id': page[-1]['CODIGO'] if len(items) > limit else None,
            'read_only': True}


@router.get('/')
def fiscal_invoices(
    pc: str = Query(min_length=1, max_length=20),
    oc_code: int = Query(ge=1, le=2147483647),
    after_id: int | None = Query(default=None, ge=0, le=2147483647),
    limit: int = Query(default=100, ge=1, le=200),
    repository: LegacyRepository = Depends(get_repository),
):
    pc = pc.strip().upper()
    if not pc:
        raise HTTPException(422, 'Informe o PC.')
    try:
        with repository.factory.connect() as database:
            return read_invoices(database, pc, oc_code, after_id, limit)
    except (LegacyDatabaseUnavailable, HTTPException):
        raise
    except Exception as error:
        logger.exception('Falha ao consultar lançamentos fiscais legados.')
        raise HTTPException(503, 'Rastreamento fiscal legado indisponível.') from error
