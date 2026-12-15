"""Read-only historical fiscal lookup and configured retention rates.

The original /v1/fiscal-invoices/ remains current-order-only for write validation.
No historical OC is made eligible for payment or a new fiscal entry here.
"""
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
import logging
import unicodedata

import jpype
from fastapi import APIRouter, Depends, HTTPException, Query

from app.dependencies import get_repository
from app.fiscal_invoices import (OC_TABLE, OC_FIELDS, checked_table, indexed_rows,
                                 project, read_invoice_page)
from app.legacy.connection import LegacyDatabaseUnavailable
from app.legacy.repository import LegacyRepository, json_value, text
from app.security import require_service_auth

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/v1/fiscal-invoices', dependencies=[Depends(require_service_auth)])
OC_SOURCES = (('CURRENT', OC_TABLE), ('HISTORY', 'OrdemDeCompraHistorico'),
              ('BACKUP', 'Requisi\u00e7\u00e3o de Mat-Backup'))
HIST_FIELDS = tuple(field for field in OC_FIELDS if field != 'fornecedorID')
WORK_FIELDS = ('pc', 'cident', 'estent', 'aliquotaISS', 'aliquotaINSS')
RULE_FIELDS = ('issRegraID', 'municipio', 'UF', 'aliquota', 'vigencia', 'ativo')


def normalized(value):
    return unicodedata.normalize('NFC', text(value)).upper()


def read_order_sources(database, pc, oc_code):
    found = []
    for source, name in OC_SOURCES:
        fields = OC_FIELDS if source == 'CURRENT' else HIST_FIELDS
        table = checked_table(database, name, fields)
        if source != 'CURRENT' and 'fornecedorID' in {str(c.getName()) for c in table.getColumns()}:
            fields = OC_FIELDS
        rows = list(indexed_rows(table, fields, 'PrimaryKey', 'codigo', oc_code))
        if len(rows) > 1 or any(row.get('codigo') is None or int(row.get('codigo')) != oc_code for row in rows):
            raise LegacyDatabaseUnavailable('Índice de OC retornou referência inválida ou duplicada.')
        if rows:
            order = project(rows[0], fields)
            order.setdefault('fornecedorID', None)
            order['pc'] = normalized(order['pc'])
            found.append((source, order))
    matches = [(source, order) for source, order in found if order['pc'] == pc]
    if not matches:
        raise HTTPException(404, 'OC não localizada no PC informado.')
    if len(matches) != len(found):
        raise HTTPException(409, 'Código de OC associado a PCs divergentes nas fontes legadas.')
    source, order = matches[0]
    conflicts = sorted({field for _, other in matches[1:] for field in HIST_FIELDS
                        if other[field] != order[field] and
                        (field != 'vconf' or other[field] is None or order[field] is None
                         or Decimal(other[field]) != Decimal(order[field]))})
    return source, order, [name for name, _ in matches], conflicts


def read_historical(database, pc, oc_code, after_id, limit):
    source, order, sources, conflicts = read_order_sources(database, pc, oc_code)
    result = read_invoice_page(database, order, pc, oc_code, after_id, limit)
    result.update(order_source=source, order_sources=sources, conflicting_fields=conflicts)
    return result


def projected_rows(table, fields):
    cols = jpype.JClass('java.util.ArrayList')()
    for field in fields:
        cols.add(field)
    cursor = table.newCursor().toCursor()
    while True:
        row = cursor.getNextRow(cols)
        if row is None:
            return
        yield row


def valid_rate(value):
    try:
        rate = Decimal(str(value))
        return format(rate, 'f') if rate.is_finite() and 0 < rate <= 1 else None
    except (InvalidOperation, ValueError):
        return None


def empty_rate():
    return {'rate': None, 'source': 'UNCONFIGURED', 'rule_id': None, 'effective_at': None}


def work_rate(value):
    rate = valid_rate(value)
    return dict(empty_rate(), rate=rate, source='WORK') if rate is not None else empty_rate()


def active(value):
    return bool(value.booleanValue()) if hasattr(value, 'booleanValue') else value is True


def municipal_rate(database, city, uf, reference_date):
    table = checked_table(database, 'tblISSRegra', RULE_FIELDS)
    eligible = []
    for row in projected_rows(table, RULE_FIELDS):
        if not active(row.get('ativo')) or normalized(row.get('municipio')) != city or normalized(row.get('UF')) != uf:
            continue
        if row.get('vigencia') is None:
            continue
        try:
            effective = datetime.fromisoformat(str(json_value(row.get('vigencia'))))
            rule_id = int(row.get('issRegraID'))
        except (TypeError, ValueError) as exc:
            raise LegacyDatabaseUnavailable('Regra municipal de ISS incompatível.') from exc
        # VBA uses a date literal at midnight, then vigencia DESC, ID DESC.
        if effective <= datetime.combine(reference_date, time.min):
            eligible.append((effective, rule_id, row.get('aliquota')))
    if not eligible:
        return empty_rate()
    effective, rule_id, value = max(eligible, key=lambda row: (row[0], row[1]))
    rate = valid_rate(value)
    if rule_id <= 0 or rate is None:
        return dict(empty_rate(), source='INVALID_MUNICIPAL_RULE', rule_id=rule_id,
                    effective_at=effective.isoformat())
    return {'rate': rate, 'source': 'MUNICIPAL', 'rule_id': rule_id,
            'effective_at': effective.isoformat()}


def read_rates(database, pc, reference_date):
    # A small projected scan (380 works in the verified BE) preserves the
    # VBA UCase/Trim semantics, including possible whitespace in PC values.
    table = checked_table(database, 'Cadastro Obra', WORK_FIELDS)
    matches = [row for row in projected_rows(table, WORK_FIELDS) if normalized(row.get('pc')) == pc]
    if len(matches) > 1:
        raise HTTPException(409, 'PC duplicado no cadastro de obras.')
    work = matches[0] if matches else {}
    city, uf = normalized(work.get('cident')), normalized(work.get('estent'))
    iss, inss = work_rate(work.get('aliquotaISS')), work_rate(work.get('aliquotaINSS'))
    if iss['rate'] is None and city and uf:
        iss = municipal_rate(database, city, uf, reference_date)
    return {'pc': pc, 'work_found': bool(matches), 'municipality': city or None,
            'uf': uf or None, 'location_source': 'Cadastro Obra.cident/estent' if matches else None,
            'reference_date': reference_date.isoformat(), 'iss': iss, 'inss': inss,
            'read_only': True}


def require_pc(pc):
    pc = normalized(pc)
    if not pc:
        raise HTTPException(422, 'Informe o PC.')
    return pc


@router.get('/historical/')
def historical_invoices(pc: str = Query(min_length=1, max_length=20),
                        oc_code: int = Query(ge=1, le=2147483647),
                        after_id: int | None = Query(default=None, ge=0, le=2147483647),
                        limit: int = Query(default=100, ge=1, le=200),
                        repository: LegacyRepository = Depends(get_repository)):
    pc = require_pc(pc)
    try:
        with repository.factory.connect() as db:
            return read_historical(db, pc, oc_code, after_id, limit)
    except (HTTPException, LegacyDatabaseUnavailable):
        raise
    except Exception as exc:
        logger.exception('Falha na consulta fiscal histórica.')
        raise HTTPException(503, 'Consulta fiscal histórica indisponível.') from exc


@router.get('/tax-rates/')
def tax_rates(pc: str = Query(min_length=1, max_length=20),
              reference_date: date = Query(),
              repository: LegacyRepository = Depends(get_repository)):
    pc = require_pc(pc)
    try:
        with repository.factory.connect() as db:
            return read_rates(db, pc, reference_date)
    except (HTTPException, LegacyDatabaseUnavailable):
        raise
    except Exception as exc:
        logger.exception('Falha na consulta de alíquotas cadastradas.')
        raise HTTPException(503, 'Consulta de alíquotas indisponível.') from exc
