"""Focused touch intake for the current factory shift; reuses production entries."""
import time

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from . import db, production, production_entries as entries, production_items as items, production_shifts as shifts, security

router = APIRouter(prefix='/shelly/api/production/kiosk')
clock = time.time
LATE_ENTRY_SECONDS = 2 * 3600
LATE_ENTRY_REASON = 'Input terlambat melalui kiosk'


class KioskInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schedule_id: int = Field(strict=True, ge=1, le=2**63-1)
    shift_number: int = Field(strict=True, ge=1, le=3)
    operator_id: int = Field(strict=True, ge=1, le=2**63-1)
    item_id: int = Field(strict=True, ge=1, le=2**63-1)
    kg: str = Field(min_length=1, max_length=20)
    request_key: str = Field(pattern=r'^kiosk:[A-Za-z0-9:_-]{12,153}$')
    period_start: int | None = Field(None, strict=True, ge=0)
    late_entry: bool = Field(False, strict=True)


class KioskCorrection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kg: str = Field(min_length=1, max_length=20)
    expected_version: int = Field(strict=True, ge=1, le=2**63-1)
    reason: str = Field(min_length=5, max_length=500)


def current_period(c, now):
    try:
        return shifts.current(c, now)
    except production.ProductionError:
        return None


def selectable_periods(c, now):
    current = current_period(c, now)
    if not current:
        return []
    result = [{**current, 'late_entry': False}]
    try:
        previous = shifts.previous_completed(c, now)
    except production.ProductionError:
        return result
    if previous['start'] != current['start'] and now <= previous['end'] + LATE_ENTRY_SECONDS:
        result.append({**previous, 'late_entry': True})
    return result


def period_value(c, period, now):
    if not period:
        return None
    entry_grams = c.execute(
        "SELECT COALESCE(SUM(grams),0) FROM production_shift_entries WHERE start=? AND status='active'",
        (period['start'],)).fetchone()[0]
    legacy_grams = c.execute(
        """SELECT COALESCE(SUM(grams),0) FROM production_hours
            WHERE start=? AND period_end=? AND schedule_id=? AND status='active'""",
        (period['start'], period['end'], period['schedule_id'])).fetchone()[0]
    return {**period, 'in_progress': period['start'] <= now < period['end'],
            'total_grams': entry_grams + legacy_grams}


def requested_period(c, body, now):
    choices = selectable_periods(c, now)
    if body.period_start is None:
        period = choices[0] if choices else None
        if (period and not body.late_entry and body.schedule_id == period['schedule_id']
                and body.shift_number == period['shift_number']):
            return period
    else:
        period = next((choice for choice in choices
                       if body.period_start == choice['start']
                       and body.schedule_id == choice['schedule_id']
                       and body.shift_number == choice['shift_number']), None)
        if period and body.late_entry == period['late_entry']:
            return period
    if not choices:
        raise production.ProductionError('Tidak ada shift yang sedang berjalan. Hubungi supervisor untuk memeriksa jadwal.')
    raise production.ProductionError(
        'Periode input tidak tersedia. Input terlambat hanya dapat dipilih sampai 2 jam setelah shift selesai. Muat ulang kiosk.')


def recent(c, limit=5):
    return [{**dict(row), 'items': entries.lines(c, row['id'])}
            for row in c.execute("""SELECT e.id,e.start,e.period_end,e.schedule_id,e.shift_number,e.operational_day,
                    e.grams,e.operator_id,e.operator_name,e.status,e.created,e.source
                FROM production_shift_entries e
                WHERE EXISTS (SELECT 1 FROM production_entry_audit a
                    WHERE a.entry_id=e.id AND a.version=1 AND a.source='kiosk')
                ORDER BY e.created DESC,e.id DESC LIMIT ?""", (limit,))]


def initial_source(c, entry_id):
    row = c.execute('SELECT source FROM production_entry_audit WHERE entry_id=? AND version=1', (entry_id,)).fetchone()
    return row['source'] if row else None


def is_kiosk_entry(c, entry_id):
    return initial_source(c, entry_id) == 'kiosk'


def room_entry(c, entry_id):
    record = entries.get(c, entry_id)
    if not is_kiosk_entry(c, entry_id):
        raise production.ProductionError('Input bukan berasal dari Ruang Produksi.')
    return record


@router.get('/state')
def state(user=Depends(security.kiosk_session)):
    now = clock()
    with db.connect() as c:
        c.execute('BEGIN')
        periods = [period_value(c, period, now) for period in selectable_periods(c, now)]
        return {
            'now': now,
            'period': periods[0] if periods else None,
            'periods': periods,
            'late_entry_seconds': LATE_ENTRY_SECONDS,
            'workers': [dict(row) for row in c.execute(
                'SELECT id,name FROM production_workers WHERE active=1 AND deleted_at IS NULL ORDER BY name COLLATE NOCASE,id')],
            'items': [{'id': row['id'], 'name': row['name']} for row in items.catalog(c, active_only=True)],
            'recent': recent(c),
        }


@router.get('/recent')
def recent_inputs(limit: int = Query(5, ge=1, le=5), user=Depends(security.kiosk_session)):
    with db.connect() as c:
        c.execute('BEGIN')
        return {'rows': recent(c, limit)}


@router.get('/history')
def room_history(limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                 user=Depends(security.kiosk_session)):
    with db.connect() as c:
        c.execute('BEGIN')
        where = """EXISTS (SELECT 1 FROM production_entry_audit a
            WHERE a.entry_id=e.id AND a.version=1 AND a.source='kiosk')"""
        total = c.execute(f'SELECT COUNT(*) FROM production_shift_entries e WHERE {where}').fetchone()[0]
        rows = [{**dict(row), 'items': entries.lines(c, row['id'])} for row in c.execute(f'''SELECT e.*
            FROM production_shift_entries e WHERE {where}
            ORDER BY e.start DESC,e.id DESC LIMIT ? OFFSET ?''', (limit, offset))]
        return {'room_id': 'RUANG-PRODUKSI-01', 'rows': rows, 'total': total, 'limit': limit, 'offset': offset}


@router.put('/entries/{entry_id}')
def correct_room_entry(body: KioskCorrection, entry_id: int = Path(ge=1, le=2**63-1), user=Depends(security.kiosk_session)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            prior = room_entry(c, entry_id)
            if prior['status'] != 'active':
                raise production.ProductionError('Input sudah dibatalkan. Koreksi tidak tersedia.')
            if len(prior['items']) != 1:
                raise production.ProductionError('Input multi-item hanya dapat dikoreksi admin melalui dashboard.')
            grams = production.parse_kg(body.kg)
            values = [{'item_id': prior['items'][0]['item_id'], 'kg': body.kg}]
            return entries.revise(c, entry_id, grams, f'room:{user["username"]}', body.expected_version,
                                  body.reason, operator_id=prior['operator_id'], items=values)
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))


@router.post('/entries')
def add(body: KioskInput, user=Depends(security.kiosk_session)):
    now = clock()
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            actor = f'web:{user["username"]}'
            grams = production.parse_kg(body.kg)
            values = [{'item_id': body.item_id, 'kg': body.kg}]
            prior = c.execute(
                'SELECT id FROM production_shift_entries WHERE reported_by=? AND request_key=?',
                (actor, body.request_key)).fetchone()
            if prior:
                record = entries.get(c, prior['id'])
                if initial_source(c, record['id']) != 'kiosk':
                    raise production.ProductionError('Identitas pengiriman sudah digunakan kanal lain. Mulai input kiosk baru.')
                period = {'day': record['operational_day'], 'start': record['start'], 'end': record['period_end'],
                          'schedule_id': record['schedule_id'], 'shift_number': record['shift_number']}
                # Let the shared fingerprint return an exact retry (even after shift end)
                # or reject a request key reused for different input.
                reason = LATE_ENTRY_REASON if body.late_entry else ''
                return entries.create(c, period, grams, actor, 'kiosk', body.request_key,
                                      operator_id=body.operator_id, items=values, now=now, reason=reason)
            period = requested_period(c, body, now)
            reason = LATE_ENTRY_REASON if body.late_entry else ''
            return entries.create(c, period, grams, actor, 'kiosk', body.request_key,
                                  operator_id=body.operator_id, items=values, now=now, reason=reason)
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))
