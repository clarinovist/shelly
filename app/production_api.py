import csv
import io
import time
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import db, production, production_shifts as shifts, production_items as items, production_catalog, security, production_entries as entries, listing, telegram_production
from typing import Literal
from .energy import TZ

router = APIRouter(prefix='/shelly/api/production')


class ItemLine(BaseModel):
    model_config = ConfigDict(extra='forbid')
    item_id: int = Field(strict=True, ge=1, le=2**63-1)
    kg: str = Field(min_length=1, max_length=20)


def input_weight(c, body, start, *, existing=None):
    if body.items is not None:
        lines = items.validate_lines(c, [line.model_dump() for line in body.items], existing=items.record_lines(c, start) if existing is None else existing)
        grams = sum(line['grams'] for line in lines)
        if body.kg is not None and production.parse_kg(body.kg) != grams:
            raise production.ProductionError('Total kg tidak cocok dengan rincian item.')
        return grams, lines
    if body.kg is None:
        raise production.ProductionError('Masukkan rincian item atau kg laporan lama.')
    return production.parse_kg(body.kg), None


class ProductionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date
    hour: int = Field(ge=0, le=23)
    kg: str | None = Field(None, min_length=1, max_length=20)
    items: list[ItemLine] | None = Field(None, min_length=1, max_length=20)
    operator_id: int | None = Field(None, ge=1, le=2**63-1, strict=True)
    expected_version: int = Field(0, ge=0)
    reason: str = Field('', max_length=500)


@router.post('/records')
def save(body: ProductionInput, user=Depends(security.operations_writer)):
    try:
        start = production.hour_start(body.day.isoformat(), body.hour)
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            grams, lines = input_weight(c, body, start)
            return production.save_record(c, start, grams, f'web:{user["username"]}', 'web', body.reason, body.expected_version, operator_id=body.operator_id, items=lines)
    except production.ProductionError as e:
        raise HTTPException(409, str(e))


def report_day(day):
    today = datetime.now(TZ).date()
    day = day or today
    if day > today or day < today - timedelta(days=366):
        raise HTTPException(400, 'Pilih tanggal hari ini atau maksimal 366 hari ke belakang.')
    return day


@router.get('/report')
def report(day: date | None = None, days: int = Query(1, ge=1, le=31), user=Depends(security.session), view: Literal['auto', 'hourly', 'shift'] = 'auto'):
    day = report_day(day)
    with db.connect() as c:
        c.execute('BEGIN')
        if view == 'shift' or (view == 'auto' and any(shifts.periods(c, (day + timedelta(days=i)).isoformat()) for i in range(days))):
            return shifts.report(c, day.isoformat(), db.settings(c), days=days, include_legacy=view != 'shift')
        return production.report(c, day.isoformat(), db.settings(c), hours=days * 24)


@router.get('/month-total')
def month_total(user=Depends(security.session)):
    with db.connect() as c:
        c.execute('BEGIN')  # Shift schedules and reports must share a read snapshot.
        return shifts.month_total(c, time.time())


@router.get('/ratings')
def ratings(day: date | None = None, user=Depends(security.session)):
    day = report_day(day)
    with db.connect() as c:
        c.execute('BEGIN')  # Production, energy, and samples must share a read snapshot.
        return shifts.ratings(c, day.isoformat(), db.settings(c), time.time())


@router.get('/audit')
def audit(start: int = Query(ge=0, le=2**63-1), user=Depends(security.operations_writer), limit: int | None = Query(None, ge=1, le=100),
          offset: int = Query(0, ge=0, le=100000)):
    with db.connect() as c:
        if limit is not None:
            c.execute('BEGIN')
            return listing.page_rows(c, 'production_audit', 'start=?', [start], 'version DESC', limit, offset)
        return [dict(r) for r in c.execute('SELECT * FROM production_audit WHERE start=? ORDER BY version DESC', (start,))]


def csv_text(value):
    """Keep user-controlled identity text literal in spreadsheet applications."""
    value = value or ''
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')) else value


def recap_range(start_day: date | None = None, end_day: date | None = None):
    today = datetime.now(TZ).date()
    end = end_day or today
    start = start_day or end.replace(day=1)
    if not start <= end <= today or (end - start).days >= shifts.RECAP_MAX_DAYS:
        raise HTTPException(400, f'Pilih rentang tanggal valid sampai hari ini, maksimal {shifts.RECAP_MAX_DAYS} hari.')
    return start.isoformat(), end.isoformat()


def read_operator_recap(span):
    with db.connect() as c:
        c.execute('BEGIN')  # Production, energy, and samples must share a read snapshot.
        return shifts.operator_recap(c, *span, db.settings(c), time.time())


@router.get('/operator-recap')
def operator_recap(span=Depends(recap_range), user=Depends(security.session)):
    return read_operator_recap(span)


@router.get('/operator-recap/export')
def operator_recap_export(span=Depends(recap_range), user=Depends(security.session)):
    data = read_operator_recap(span)
    out = io.StringIO(); writer = csv.writer(out)
    writer.writerow(['dari_tanggal', 'sampai_tanggal', 'operator', 'jumlah_shift', 'jumlah_laporan', 'total_kg', 'rata_kg_per_shift',
                     'shift_energi_lengkap', 'kwh', 'kwh_per_kg', 'rata_menit_berhenti_per_shift', 'excellent', 'normal', 'jelek'])
    for g in data['groups']:
        writer.writerow([data['start_day'], data['end_day'], csv_text(' + '.join(g['operators'])), g['shifts'], g['entries'], g['kg'],
                         g['kg_per_shift'], g['measured_shifts'], g['kwh'], g['kwh_per_kg'], g['stop_minutes_per_shift'],
                         *(g['counts'][name] for name in ('excellent', 'normal', 'poor'))])
    return Response('\ufeff' + out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="rekap-per-grup.csv"'})


def item_description(lines):
    return '; '.join(f'{line["item_name"]}: {line["grams"]/1000:g} kg' for line in lines) or 'Item belum tercatat'


class CatalogItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: int | None = Field(None, strict=True, ge=1, le=2**63-1)
    name: str = Field(min_length=1, max_length=80)
    active: bool = True


@router.get('/items')
def item_catalog(user=Depends(security.session)):
    with db.connect() as c:
        return items.catalog(c)


@router.put('/items')
def save_item(body: CatalogItem, user=Depends(security.admin)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            from .production_goods import linked_article
            if body.id is not None and linked_article(c, body.id):
                raise production.ProductionError('Item ini adalah barang jadi. Ubah melalui Stok → Stok barang agar identitas tetap konsisten.')
            return items.save_catalog(c, body.name, body.active, body.id)
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))


class CatalogDeletion(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_updated: float = Field(strict=True, ge=0, allow_inf_nan=False)


def delete_catalog_entry(kind, entity_id, body, user):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if kind == 'items':
                from .production_goods import linked_article
                if linked_article(c, entity_id):
                    raise production.ProductionError('Item ini terhubung ke barang jadi. Hapus melalui Stok → Stok barang.')
            return production_catalog.delete(c, kind, entity_id, body.expected_updated, f'web:{user["username"]}')
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))


@router.delete('/items/{item_id}')
def delete_item(body: CatalogDeletion, item_id: int = Path(ge=1, le=2**63-1), user=Depends(security.admin)):
    return delete_catalog_entry('items', item_id, body, user)


@router.delete('/workers/{worker_id}')
def delete_worker(body: CatalogDeletion, worker_id: int = Path(ge=1, le=2**63-1), user=Depends(security.admin)):
    return delete_catalog_entry('workers', worker_id, body, user)


class Cancellation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(strict=True, ge=1, le=2**63-1)
    reason: str = Field(min_length=5, max_length=500)


@router.post('/records/{start}/cancel')
def cancel_record(start: int, body: Cancellation, user=Depends(security.admin)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return items.cancel(c, start, body.expected_version, body.reason, f'web:{user["username"]}')
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))


def history_filters(start_day: date | None = None, end_day: date | None = None,
                    operator_id: int | None = Query(None, ge=1, le=2**63-1),
                    item_id: int | None = Query(None, ge=1, le=2**63-1),
                    status: Literal['all', 'active', 'cancelled'] = 'all'):
    end = end_day or datetime.now(TZ).date()
    start = start_day or end - timedelta(days=29)
    return dict(start_day=start.isoformat(), end_day=end.isoformat(), operator_id=operator_id, item_id=item_id, status=status)


@router.get('/history')
def record_history(filters=Depends(history_filters), limit: int = Query(25, ge=1, le=100),
                   offset: int = Query(0, ge=0, le=100000), user=Depends(security.session)):
    try:
        with db.connect() as c:
            c.execute('BEGIN')
            return {**items.history(c, **filters, limit=limit, offset=offset), 'totals': items.history_totals(c, **filters)}
    except production.ProductionError as exc:
        raise HTTPException(400, str(exc))


@router.get('/history/options')
def history_options(user=Depends(security.session)):
    with db.connect() as c:
        return {'workers': [dict(r) for r in c.execute('SELECT id,name FROM production_workers ORDER BY name COLLATE NOCASE,id')],
                'items': items.catalog(c, include_deleted=True)}


@router.get('/history/export')
def history_export(filters=Depends(history_filters), user=Depends(security.session)):
    out = io.StringIO(); writer = csv.writer(out)
    writer.writerow(['mulai_WIB', 'selesai_WIB', 'jenis_periode', 'shift', 'operator', 'pelapor_awal',
                     'status', 'produk_jadi_kg_tercatat', 'rincian_item', 'versi', 'input_id'])
    try:
        with db.connect() as c:
            c.execute('BEGIN')
            offset = 0
            while True:
                data = items.history(c, **filters, limit=100, offset=offset)
                for r in data['rows']:
                    writer.writerow([datetime.fromtimestamp(r['start'], TZ).isoformat(), datetime.fromtimestamp(r['period_end'], TZ).isoformat(),
                                     'shift' if r['schedule_id'] else 'hourly', r['shift_number'], csv_text(r['operator_name']),
                                     csv_text(r['reported_by']), r['status'], r['grams']/1000, csv_text(item_description(r['items'])), r['version'], r['record_ref']])
                offset += 100
                if offset >= data['total']:
                    break
    except production.ProductionError as exc:
        raise HTTPException(400, str(exc))
    return Response('\ufeff' + out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="riwayat-produksi.csv"'})


@router.get('/export')
def export(day: date | None = None, days: int = Query(1, ge=1, le=31), user=Depends(security.session), view: Literal['auto', 'hourly', 'shift'] = 'auto'):
    data = report(day, days, user, view)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['tanggal_WIB', 'jam_mulai_WIB', 'produk_jadi_kg', 'kWh_pabrik_tercatat', 'biaya_listrik_Rp',
                'Rp_per_kg', 'kWh_per_kg', 'kg_per_kWh', 'cakupan_detik', 'alokasi_estimasi_detik', 'laporan_versi',
                'operator_id', 'nama_operator', 'pelapor_awal', 'pengubah_terakhir',
                'tanggal_selesai_WIB', 'jam_selesai_WIB', 'jenis_periode', 'shift', 'jadwal_id', 'tanggal_operasional', 'status_laporan', 'rincian_item', 'jumlah_input_aktif', 'rekap_historis', 'sumber_input', 'catatan_energi', 'status_periode'])
    for r in data['rows']:
        local = datetime.fromtimestamp(r['start'], TZ)
        w.writerow([local.date().isoformat(), local.strftime('%H:%M'), r['kg'], r['kwh'], r['cost'],
                    r['rp_per_kg'], r['kwh_per_kg'], r['kg_per_kwh'], r['covered_seconds'], r['estimated_seconds'], r['version'],
                    r['operator_id'], csv_text(r['operator_name']), csv_text(r['reported_by']), csv_text(r['actor']),
                    datetime.fromtimestamp(r['end'], TZ).date().isoformat(), datetime.fromtimestamp(r['end'], TZ).strftime('%H:%M'),
                    r['kind'], r.get('shift_number'), r.get('schedule_id'), r['day'], r['status'], csv_text(item_description(r['items'])), r.get('entry_count', int(r['kg'] is not None)),
                    bool(r.get('historical')), '; '.join(r.get('source_records',[])), r.get('energy_issue') or '',
                    'berjalan_sementara' if r.get('in_progress') else 'selesai' if r['finished'] else 'belum_dimulai'])
    return Response('\ufeff' + out.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="produksi-pelet.csv"'})


@router.get('/config')
def config(user=Depends(security.operations_writer)):
    with db.connect() as c:
        workers = [dict(r) for r in c.execute('SELECT * FROM production_workers WHERE deleted_at IS NULL ORDER BY name COLLATE NOCASE,id')]
        if user['role'] != 'admin':
            return {'workers': workers, 'items': items.catalog(c), 'items_required': items.catalog_required(c)}
        value = dict(c.execute('SELECT * FROM production_config WHERE id=1').fetchone())
        state = db.meta(c)
        reporters = [dict(r) for r in c.execute('''SELECT p.*, w.id AS operator_id, w.name AS operator_name,
            w.active AS operator_active, w.deleted_at AS operator_deleted_at
            FROM production_operators p LEFT JOIN production_reporter_workers l ON l.telegram_id=p.telegram_id
            LEFT JOIN production_workers w ON w.id=l.operator_id ORDER BY p.name''')]
        return {**value, 'operators': reporters, 'reporters': reporters, 'shift_schedules': shifts.schedules(c),
                'workers': workers, 'items': items.catalog(c), 'items_required': items.catalog_required(c),
                'devices': [dict(r) for r in c.execute('SELECT id,model FROM devices ORDER BY id')],
                'token_configured': bool(db.settings(c)['telegram_token_encrypted']),
                'last_success': state.get('production_bot_success'), 'error': state.get('production_bot_error'),
                'outbox_failed': telegram_production.failed_reply_count(c, time.time()),
                'menu_last_success': state.get('telegram_menu_success'), 'menu_error': state.get('telegram_menu_error')}


class ReceiverConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: bool
    device: str = Field('', max_length=64)


@router.put('/config')
def configure(body: ReceiverConfig, user=Depends(security.admin)):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        previous = c.execute('SELECT * FROM production_config WHERE id=1').fetchone()
        if body.device and not c.execute('SELECT 1 FROM devices WHERE id=?', (body.device,)).fetchone():
            raise HTTPException(400, 'Meter tidak ditemukan.')
        if body.enabled and not db.settings(c)['telegram_token_encrypted']:
            raise HTTPException(400, 'Simpan bot token di Pengaturan terlebih dahulu.')
        c.execute('UPDATE production_config SET enabled=?,device=? WHERE id=1', (body.enabled, body.device))
        if body.enabled:
            try:
                production.device_for_factory(c)
            except production.ProductionError as e:
                raise HTTPException(400, str(e))
        if not body.enabled or previous['device'] != body.device:
            c.execute('DELETE FROM telegram_sessions')
        return {'ok': True}


class Reporter(BaseModel):
    model_config = ConfigDict(extra='forbid')
    telegram_id: str = Field(pattern=r'^[1-9]\d{0,15}$')
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    operator_id: int | None = Field(None, strict=True, ge=1, le=2**63-1)


@router.put('/operators', include_in_schema=False)  # Legacy reporter endpoint; never a worker master.
@router.put('/reporters')
def reporter(body: Reporter, user=Depends(security.admin)):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM production_operators WHERE telegram_id=?', (body.telegram_id,)).fetchone() and c.execute('SELECT COUNT(*) FROM production_operators').fetchone()[0] >= 100:
            raise HTTPException(400, 'Maksimal 100 akun pelapor.')
        if body.active and c.execute('SELECT 1 FROM telegram_owners WHERE telegram_id=? AND active=1', (body.telegram_id,)).fetchone():
            raise HTTPException(400, 'Akun ini owner aktif. Akses input produksi tidak diberikan kepada owner.')
        if not body.name.strip():
            raise HTTPException(400, 'Nama akun pelapor tidak boleh kosong.')
        link = c.execute('SELECT operator_id FROM production_reporter_workers WHERE telegram_id=?', (body.telegram_id,)).fetchone()
        previous_id = link['operator_id'] if link else None
        operator_id = body.operator_id if 'operator_id' in body.model_fields_set else previous_id
        if operator_id is not None and operator_id != previous_id:
            if not c.execute('SELECT 1 FROM production_workers WHERE id=? AND active=1 AND deleted_at IS NULL', (operator_id,)).fetchone():
                raise HTTPException(400, 'Hubungkan akun ke operator produksi aktif yang tersedia.')
        now = time.time()
        c.execute('INSERT INTO production_operators VALUES (?,?,?,?) ON CONFLICT(telegram_id) DO UPDATE SET name=excluded.name,active=excluded.active,updated=excluded.updated',
                  (body.telegram_id, body.name.strip(), body.active, now))
        if operator_id != previous_id:
            c.execute('DELETE FROM production_reporter_workers WHERE telegram_id=?', (body.telegram_id,))
            if operator_id is not None:
                c.execute('INSERT INTO production_reporter_workers VALUES (?,?,?,?)', (body.telegram_id, operator_id, f'web:{user["username"]}', now))
            c.execute('DELETE FROM telegram_sessions WHERE user_id=?', (body.telegram_id,))
        if not body.active:
            c.execute('DELETE FROM telegram_sessions WHERE user_id=?', (body.telegram_id,))
        return {'ok': True}


class Worker(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: int | None = Field(None, ge=1, le=2**63-1, strict=True)
    name: str = Field(min_length=1, max_length=80)
    active: bool = True


@router.put('/workers')
def worker(body: Worker, user=Depends(security.admin)):
    name = body.name.strip()
    if not name or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise HTTPException(400, 'Nama operator wajib diisi dalam satu baris, tanpa karakter kontrol.')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if body.id is not None and not c.execute('SELECT 1 FROM production_workers WHERE id=? AND deleted_at IS NULL', (body.id,)).fetchone():
            raise HTTPException(404, 'Operator tidak ditemukan. Muat ulang daftar.')
        if any(row['id'] != body.id and row['name'].casefold() == name.casefold()
               for row in c.execute('SELECT id,name FROM production_workers WHERE deleted_at IS NULL')):
            raise HTTPException(409, 'Nama operator sudah ada. Gunakan nama pembeda jika orangnya berbeda.')
        if body.id is None:
            if c.execute('SELECT COUNT(*) FROM production_workers WHERE deleted_at IS NULL').fetchone()[0] >= 100:
                raise HTTPException(400, 'Maksimal 100 operator. Ubah operator yang sudah terdaftar.')
            worker_id = c.execute('INSERT INTO production_workers(name,active,updated) VALUES (?,?,?)',
                                  (name, body.active, time.time())).lastrowid
        else:
            worker_id = body.id
            c.execute('UPDATE production_workers SET name=?,active=?,updated=? WHERE id=?',
                      (name, body.active, time.time(), worker_id))
        return dict(c.execute('SELECT * FROM production_workers WHERE id=?', (worker_id,)).fetchone())


class ShiftScheduleInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date
    start_time: str = Field(pattern=r'^(?:[01]\d|2[0-3]):[0-5]\d$')
    shift_count: int = Field(strict=True, ge=2, le=3)
    expected_revision: int = Field(0, strict=True, ge=0, le=2**63-1)


@router.get('/shifts/schedules')
def shift_schedules(user=Depends(security.session)):
    with db.connect() as c:
        # Viewer needs period definitions, not admin identity.
        return [{k:v for k,v in s.items() if k != 'actor'} for s in shifts.schedules(c)]


@router.post('/shifts/schedules')
def add_shift_schedule(body: ShiftScheduleInput, user=Depends(security.admin)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return shifts.create_schedule(c, body.day.isoformat(), body.start_time, body.shift_count,
                                          f'web:{user["username"]}', body.expected_revision)
    except production.ProductionError as exc:
        raise HTTPException(409, str(exc))


class ShiftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date
    shift_number: int = Field(strict=True, ge=1, le=3)
    schedule_id: int = Field(strict=True, ge=1, le=2**63-1)
    kg: str | None = Field(None, min_length=1, max_length=20)
    items: list[ItemLine] | None = Field(None, min_length=1, max_length=20)
    operator_id: int | None = Field(None, strict=True, ge=1, le=2**63-1)
    expected_version: int = Field(0, strict=True, ge=0)
    reason: str = Field('', max_length=500)


class ShiftEntryInput(ShiftInput):
    request_key: str = Field(pattern=r'^[A-Za-z0-9:_-]{12,160}$')


class EntryCorrection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    day: date | None = None
    shift_number: int | None = Field(None, strict=True, ge=1, le=3)
    schedule_id: int | None = Field(None, strict=True, ge=1, le=2**63-1)
    kg: str | None = Field(None, min_length=1, max_length=20)
    items: list[ItemLine] | None = Field(None, min_length=1, max_length=20)
    operator_id: int | None = Field(None, strict=True, ge=1, le=2**63-1)
    expected_version: int = Field(strict=True, ge=1, le=2**63-1)
    reason: str = Field(min_length=5, max_length=500)

    @model_validator(mode='after')
    def complete_period(self):
        supplied = (self.day is not None, self.shift_number is not None, self.schedule_id is not None)
        if any(supplied) and not all(supplied):
            raise ValueError('Tanggal, shift, dan jadwal koreksi harus dipilih bersama.')
        return self


@router.post('/shifts/entries')
def add_shift_entry(body: ShiftEntryInput, user=Depends(security.operations_writer)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if body.expected_version != 0:
                raise production.ProductionError('Gunakan koreksi input melalui Riwayat, bukan menambah total ulang.')
            p = shifts.resolve(c,body.day.isoformat(),body.shift_number,body.schedule_id,allow_running=True)
            # Raw item weights are validated by create; retry compares the original payload.
            values = [line.model_dump() for line in body.items] if body.items is not None else None
            grams = sum(production.parse_kg(line['kg']) for line in values) if values is not None else production.parse_kg(body.kg)
            if body.kg is not None and production.parse_kg(body.kg) != grams:
                raise production.ProductionError('Total kg tidak cocok dengan rincian item.')
            return entries.create(c,p,grams,f'web:{user["username"]}','web',body.request_key,operator_id=body.operator_id,items=values,reason=body.reason)
    except production.ProductionError as exc:
        raise HTTPException(409,str(exc))


@router.put('/shifts/entries/{entry_id}')
def correct_shift_entry(body: EntryCorrection, entry_id: int = Path(ge=1,le=2**63-1), user=Depends(security.operations_writer)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            prior = entries.get(c,entry_id)
            grams, values = input_weight(c,body,prior['start'],existing=prior['items'])
            period = (shifts.resolve(c, body.day.isoformat(), body.shift_number, body.schedule_id, allow_running=True)
                      if body.day is not None else None)
            return entries.revise(c,entry_id,grams,f'web:{user["username"]}',body.expected_version,body.reason,
                                  operator_id=body.operator_id,items=values,period=period)
    except production.ProductionError as exc:
        raise HTTPException(409,str(exc))


@router.post('/shifts/entries/{entry_id}/cancel')
def cancel_shift_entry(body: Cancellation, entry_id: int = Path(ge=1,le=2**63-1), user=Depends(security.admin)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            return entries.revise(c,entry_id,None,f'web:{user["username"]}',body.expected_version,body.reason,cancel=True)
    except production.ProductionError as exc:
        raise HTTPException(409,str(exc))


@router.get('/shifts/entries/{entry_id}/audit')
def shift_entry_audit(entry_id: int = Path(ge=1,le=2**63-1), user=Depends(security.operations_writer),
                      limit: int | None = Query(None, ge=1, le=100), offset: int = Query(0, ge=0, le=100000)):
    with db.connect() as c:
        if limit is not None:
            c.execute('BEGIN')
            return listing.page_rows(c, 'production_entry_audit', 'entry_id=?', [entry_id], 'version DESC', limit, offset)
        return [dict(r) for r in c.execute('SELECT * FROM production_entry_audit WHERE entry_id=? ORDER BY version DESC',(entry_id,))]


@router.post('/shifts/records')
def save_shift(body: ShiftInput, user=Depends(security.operations_writer)):
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            p=shifts.resolve(c, body.day.isoformat(), body.shift_number, body.schedule_id)
            grams, lines = input_weight(c, body, p['start'])
            return shifts.save(c,p,grams,f'web:{user["username"]}','web',
                               body.reason,body.expected_version,operator_id=body.operator_id,items=lines)
    except production.ProductionError as exc:
        raise HTTPException(409,str(exc))
