import asyncio
import csv
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import billing, collector, daily_energy, db, monthly, production_shifts, security, telegram_production, telegram_menu, owners, listing, thermo
from .production_api import router as production_router
from .production_kiosk import router as kiosk_router
from .gudang_api import router as gudang_router
from .production_workflow_api import router as workflow_router
from .energy import TZ, period_totals

STATIC = Path(__file__).parent / 'static'
# Served inline: release tooling refuses new runtime files, so the main PWA reuses the Gudang icon PNGs.
MAIN_MANIFEST = {
    'id': '/shelly/', 'name': 'Shelly — Suryakita Energy Monitor', 'short_name': 'Shelly',
    'description': 'Monitor energi, produksi, dan stok Suryakita.',
    'start_url': '/shelly/', 'scope': '/shelly/', 'display': 'standalone', 'orientation': 'any',
    'lang': 'id', 'dir': 'ltr', 'theme_color': '#102e30', 'background_color': '#f3f6f2',
    'icons': [
        {'src': '/shelly/static/gudang-icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/shelly/static/gudang-icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
        {'src': '/shelly/static/gudang-icon-maskable-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
    ],
}
CLOCK_PATTERN = r'^(?:[01]\d|2[0-3]):[0-5]\d$'
log = logging.getLogger('shelly.main')


def background_result(task):
    if task.cancelled():
        return
    error = task.exception()
    if error:
        log.error('Background loop exited (%s)', type(error).__name__)


def warm_monthly_cache():
    """Fill the per-day and per-shift caches so Histori opens quickly after a restart."""
    now = time.time()
    with db.connect() as c:
        config = db.settings(c)
        for device in [r['id'] for r in c.execute('SELECT id FROM devices ORDER BY id')]:
            rows = c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', (device,)).fetchall()
            production_shifts.history_months(c, device, monthly.recap(c, device, rows, now, config), now, config)


@asynccontextmanager
async def lifespan(app):
    db.initialize()
    security.cipher()
    security.bootstrap_users()
    stop = asyncio.Event()
    tasks = []
    if os.environ.get('DISABLE_COLLECTOR') != 'true':
        tasks.append(asyncio.create_task(collector.run(stop)))
        tasks.append(asyncio.create_task(asyncio.to_thread(warm_monthly_cache)))
    if os.environ.get('DISABLE_TELEGRAM_RECEIVER') != 'true' and os.environ.get('DISABLE_COLLECTOR') != 'true':
        tasks.append(asyncio.create_task(telegram_production.run(stop)))
        tasks.append(asyncio.create_task(telegram_menu.run(stop)))
    for task in tasks:
        task.add_done_callback(background_result)
    yield
    stop.set()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(production_router)
app.include_router(kiosk_router)
app.include_router(workflow_router)  # fail-closed; never installs workflow schema
app.include_router(gudang_router)
app.include_router(owners.router)
app.include_router(thermo.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Pydantic's default error payload includes input values (possibly passwords/tokens).
    return JSONResponse(status_code=422, content={'detail': [
        {'loc': list(e['loc']), 'msg': e['msg'], 'type': e['type']} for e in exc.errors()
    ]})


@app.exception_handler(sqlite3.OperationalError)
async def database_unavailable(request, exc):
    reason = getattr(exc, 'sqlite_errorname', '')
    log.error('Database error (%s) on %s', reason or 'unknown', request.method)
    if not reason.startswith(('SQLITE_BUSY', 'SQLITE_LOCKED')):
        return JSONResponse({'detail': 'Terjadi kesalahan database. Hubungi admin.'}, status_code=500)
    # Writers wait 15 s for the lock; after that nothing was saved and a retry is safe.
    return JSONResponse({'detail': 'Database sedang sibuk; data belum disimpan. Coba lagi sebentar.'}, status_code=503)


@app.middleware('http')
async def harden(request: Request, call_next):
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        if request.headers.get('content-type', '').split(';')[0] != 'application/json':
            return JSONResponse({'detail': 'Gunakan application/json.'}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 16384:
                return JSONResponse({'detail': 'Permintaan terlalu besar.'}, status_code=413)
        request._body = bytes(body)
    response = await call_next(request)
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    # Static files keep ETag/Last-Modified revalidation; dynamic data stays uncached.
    response.headers['Cache-Control'] = 'no-cache' if request.url.path.startswith('/shelly/static/') else 'no-store'
    return response


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


def authenticated_user(c, body, request, *, role=None):
    security.check_origin(request)
    security.throttle(request)
    row = c.execute('SELECT * FROM users WHERE username=?', (body.username,)).fetchone()
    # Equal-cost verification for unknown usernames and disallowed roles.
    stored = row['password'] if row else security.DUMMY_PASSWORD_HASH
    valid = security.verify_password(body.password, stored)
    if not row or not valid or (role is not None and row['role'] != role):
        security.throttle(request, record=True)
        raise HTTPException(401, 'Nama pengguna atau kata sandi salah.')
    return dict(row)


def open_session(body, request, roles, cookie, require=None):
    """Verify credentials for one door, then start a session bound to that door's cookie.

    `require(account)` may refuse a verified account before any session exists.
    """
    with db.connect() as c:
        row = authenticated_user(c, body, request)
        if row['role'] not in roles:
            raise HTTPException(401, 'Nama pengguna atau kata sandi salah.')
        if require:
            require(row)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        c.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                  (security.token_hash(token), row['username'], csrf, time.time() + 43200))
    response = JSONResponse({'username': row['username'], 'role': row['role'], 'csrf': csrf})
    response.set_cookie(cookie, token, max_age=43200, path='/shelly',
                        secure=security.SECURE_COOKIE, httponly=True, samesite='strict')
    return response


def close_session(user, cookie):
    with db.connect() as c:
        c.execute('DELETE FROM sessions WHERE token_hash=?', (user['token_hash'],))
    response = JSONResponse({'ok': True})
    response.delete_cookie(cookie, path='/shelly', secure=security.SECURE_COOKIE, httponly=True, samesite='strict')
    return response


@app.post('/shelly/api/login')
def login(body: Login, request: Request):
    return open_session(body, request, security.DASHBOARD_ROLES, security.COOKIE)


@app.post('/shelly/api/kiosk/login')
def kiosk_login(body: Login, request: Request):
    return open_session(body, request, security.KIOSK_ROLES, security.KIOSK_COOKIE)


@app.get('/shelly/api/kiosk/me')
def kiosk_me(user=Depends(security.kiosk_session)):
    return {'username': user['username'], 'role': 'kiosk', 'csrf': user['csrf']}


@app.post('/shelly/api/kiosk/logout')
def kiosk_logout(user=Depends(security.kiosk_session)):
    return close_session(user, security.KIOSK_COOKIE)


@app.post('/shelly/api/gudang/login')
def gudang_login(body: Login, request: Request):
    return open_session(body, request, security.GUDANG_ROLES, security.GUDANG_COOKIE)


@app.get('/shelly/api/gudang/me')
def gudang_me(user=Depends(security.gudang_session)):
    return {'username': user['username'], 'role': 'gudang', 'csrf': user['csrf']}


@app.post('/shelly/api/gudang/logout')
def gudang_logout(user=Depends(security.gudang_session)):
    return close_session(user, security.GUDANG_COOKIE)


def identity(user):
    return {k: user[k] for k in ('username', 'role', 'csrf')}


@app.get('/shelly/api/me')
def me(user=Depends(security.session)):
    return identity(user)


@app.post('/shelly/api/logout')
def logout(user=Depends(security.session)):
    return close_session(user, security.COOKIE)


def require_reimburse(user):
    if not security.can_reimburse(user):
        raise HTTPException(403, 'Akun ini belum diberi akses Reimburse.')


@app.post('/shelly/api/reimburse/login')
def reimburse_login(body: Login, request: Request):
    return open_session(body, request, security.REIMBURSE_ROLES, security.REIMBURSE_COOKIE, require_reimburse)


@app.get('/shelly/api/reimburse/me')
def reimburse_me(user=Depends(security.reimburse_session)):
    # Contract with the Reimburse app (it forwards its session cookie over loopback).
    require_reimburse(user)
    return identity(user)


@app.post('/shelly/api/reimburse/logout')
def reimburse_logout(user=Depends(security.reimburse_session)):
    return close_session(user, security.REIMBURSE_COOKIE)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=14, max_length=256)
    target: str | None = Field(default=None, pattern=security.USERNAME_PATTERN)


def confirm_current_password(c, request, user, password):
    row = c.execute('SELECT password FROM users WHERE username=?', (user['username'],)).fetchone()
    if not security.verify_password(password, row['password']):
        security.throttle(request, record=True)
        raise HTTPException(400, 'Kata sandi saat ini salah.')


@app.post('/shelly/api/password')
def change_password(body: PasswordChange, request: Request, user=Depends(security.session)):
    security.throttle(request)
    target = body.target or user['username']
    if target != user['username'] and user['role'] != 'admin':
        raise HTTPException(403, 'Tidak diizinkan.')
    with db.connect() as c:
        confirm_current_password(c, request, user, body.current_password)
        if not c.execute('SELECT 1 FROM users WHERE username=?', (target,)).fetchone():
            raise HTTPException(404, 'Akun tujuan belum tersedia.')
        c.execute('UPDATE users SET password=? WHERE username=?', (security.hash_password(body.new_password), target))
        c.execute('DELETE FROM sessions WHERE username=?', (target,))
    return {'ok': True, 'logout': target == user['username']}


class AccountCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(pattern=security.USERNAME_PATTERN)
    password: str = Field(min_length=14, max_length=256)
    current_password: str = Field(min_length=1, max_length=256)


class AccountDelete(BaseModel):
    model_config = ConfigDict(extra='forbid')
    current_password: str = Field(min_length=1, max_length=256)


class ReimburseAccess(BaseModel):
    model_config = ConfigDict(extra='forbid')
    allowed: bool = Field(strict=True)


def account_role(c, username):
    row = c.execute('SELECT role FROM users WHERE username=?', (username,)).fetchone()
    if not row:
        raise HTTPException(404, 'Akun tidak ditemukan.')
    return row['role']


@app.get('/shelly/api/accounts')
def list_accounts(user=Depends(security.admin)):
    with db.connect() as c:
        granted = security.reimburse_access(c)
        rows = c.execute('SELECT username,role FROM users ORDER BY username').fetchall()
    return [{'username': r['username'], 'role': r['role'], 'reimburse': security.reimburse_allowed(r, granted)}
            for r in rows]


@app.post('/shelly/api/accounts')
def create_account(body: AccountCreate, request: Request, user=Depends(security.admin)):
    security.throttle(request)
    with db.connect() as c:
        confirm_current_password(c, request, user, body.current_password)
        if body.username in security.BUILTIN_USERNAMES:
            raise HTTPException(409, 'Nama pengguna ini dipakai akun bawaan.')
        hashed = security.hash_password(body.password)  # slow: before taking the write lock
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM users WHERE username=?', (body.username,)).fetchone():
            raise HTTPException(409, 'Nama pengguna sudah dipakai.')
        c.execute('INSERT INTO users VALUES (?,?,?)', (body.username, hashed, security.REIMBURSE_ROLE))
        security.set_reimburse_access(c, body.username, True)
    return {'username': body.username, 'role': security.REIMBURSE_ROLE, 'reimburse': True}


@app.put('/shelly/api/accounts/{username}/reimburse')
def set_account_reimburse(body: ReimburseAccess, username: str = PathParam(pattern=security.USERNAME_PATTERN),
                          user=Depends(security.admin)):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if account_role(c, username) not in security.REIMBURSE_GRANTABLE_ROLES:
            raise HTTPException(400, 'Akses Reimburse akun ini tidak bisa diubah.')
        security.set_reimburse_access(c, username, body.allowed)
    return {'ok': True}


@app.delete('/shelly/api/accounts/{username}')
def delete_account(body: AccountDelete, request: Request,
                   username: str = PathParam(pattern=security.USERNAME_PATTERN), user=Depends(security.admin)):
    security.throttle(request)
    with db.connect() as c:
        confirm_current_password(c, request, user, body.current_password)
        c.execute('BEGIN IMMEDIATE')
        if account_role(c, username) != security.REIMBURSE_ROLE:
            raise HTTPException(400, 'Hanya akun Reimburse yang bisa dihapus.')
        c.execute('DELETE FROM sessions WHERE username=?', (username,))  # sessions reference users
        security.set_reimburse_access(c, username, False)
        c.execute('DELETE FROM users WHERE username=?', (username,))
    return {'ok': True}


def selected_device(c, device):
    if device:
        row = c.execute('SELECT * FROM devices WHERE id=?', (device,)).fetchone()
    else:
        row = c.execute('SELECT * FROM devices ORDER BY id LIMIT 1').fetchone()
    if device and not row:
        raise HTTPException(404, 'Perangkat tidak ditemukan.')
    return row


@app.get('/shelly/api/dashboard')
def dashboard(device: str | None = Query(None, max_length=64), user=Depends(security.monitoring)):
    now = time.time()
    with db.connect() as c:
        c.execute('BEGIN')  # Daily totals and interval ledger must share a read snapshot.
        config = db.settings(c)
        state = db.meta(c)
        row = selected_device(c, device)
        devices = [dict(r) for r in c.execute('SELECT id,model,online,last_seen FROM devices ORDER BY id')]
        active_alerts = c.execute('SELECT COUNT(*) FROM alerts WHERE resolved IS NULL').fetchone()[0]
        daily, totals, sample = [], None, None
        if row:
            sample = json.loads(row['payload'])
            sample['online'] = bool(row['online'])
            sample['fresh'] = bool(row['online']) and now - row['last_seen'] <= config['offline_seconds']
            today = datetime.fromtimestamp(now, TZ).date()
            month_start = today.replace(day=1).isoformat()
            first = min(month_start, (today - timedelta(days=29)).isoformat())
            daily = [dict(r) for r in c.execute('SELECT * FROM daily WHERE device=? AND day>=? AND day<=? ORDER BY day', (row['id'], first, today.isoformat()))]
            totals = period_totals(daily, now, state.get(f"first:{row['id']}"))
            daily = billing.price_days(c, row['id'], daily, config)
            billing.cost_totals([r for r in daily if r['day'] >= month_start], totals, now, config)
        return {
            'now': now, 'devices': devices, 'sample': sample, 'totals': totals,
            'daily_summary': daily_energy.summarize(daily, now),
            'site_name': config['site_name'], 'tariff': config['tariff'], 'monthly_budget': config['monthly_budget'],
            'billing': billing.tariff_info(config, now),
            'power_limit_kw': config['power_limit_kw'], 'active_alerts': active_alerts,
            'first_sample': state.get(f"first:{row['id']}") if row else None,
            'last_success': state.get('last_success'), 'collector_error': state.get('collector_error'),
            'poll_interval': collector.INTERVAL, 'backup_day': state.get('backup_day'),
            'telegram_enabled': config['telegram_enabled'],
        }


@app.get('/shelly/api/history')
def history(period: str = Query('24h', pattern=r'^(24h|7d|30d)$'),
            device: str | None = Query(None, max_length=64), production: bool = Query(False),
            user=Depends(security.monitoring)):
    now = time.time()
    days = {'24h': 1, '7d': 7, '30d': 30}[period]
    start, bucket = now - days * 86400, {'24h': 300, '7d': 1800, '30d': 7200}[period]
    with db.connect() as c:
        c.execute('BEGIN')
        row = selected_device(c, device)
        if not row:
            return {'points': [], 'daily': [], 'bucket_seconds': bucket,
                    'daily_summary': daily_energy.summarize([], now, days), 'billing': billing.tariff_info(db.settings(c))}
        points = []
        # Phase JSON extraction on 30d scans is 5-7x the plain aggregate; the
        # overview table only needs phases for the shorter periods.
        phases = '' if period == '30d' else (
            ", AVG(json_extract(payload,'$.phases[0].power')) AS a"
            ", AVG(json_extract(payload,'$.phases[1].power')) AS b"
            ", AVG(json_extract(payload,'$.phases[2].power')) AS c")
        for p in c.execute('''SELECT CAST(ts/? AS INTEGER)*? AS ts, AVG(power) AS power''' + phases + ''',
            COUNT(*) AS samples FROM samples WHERE device=? AND ts>=? GROUP BY 1 ORDER BY 1''',
                           (bucket, bucket, row['id'], start)):
            points.append(dict(p))
        day_start = (datetime.fromtimestamp(now, TZ).date() - timedelta(days=days - 1)).isoformat()
        day_end = datetime.fromtimestamp(now, TZ).date().isoformat()
        daily = c.execute('SELECT day,kwh,seconds,estimated_seconds,resets FROM daily WHERE device=? AND day>=? AND day<=? ORDER BY day', (row['id'], day_start, day_end)).fetchall()
        config = db.settings(c)
        daily = daily_energy.annotate(billing.price_days(c, row['id'], daily, config), now)
        # Only the Histori table asks for production; overview polling stays cheap.
        if production:
            produced = production_shifts.history_by_day(c, row['id'], day_start, day_end, config, now)
            daily = [d | {'production': produced.get(d['day'])} for d in daily]
    return {'points': points, 'daily': daily, 'bucket_seconds': bucket,
            'daily_summary': daily_energy.summarize(daily, now, days), 'billing': billing.tariff_info(config),
            'efficiency': production_shifts.efficiency_targets(config)}


@app.get('/shelly/api/export')
def export(days: int = Query(30, ge=1, le=366), device: str | None = Query(None, max_length=64), user=Depends(security.monitoring)):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['tanggal_WIB', 'energi_kWh', 'jam_tercakup', 'jam_alokasi_estimasi', 'reset_counter',
                     'mode_tarif', 'LWBP_kWh', 'WBP_kWh', 'biaya_energi_Rp', 'biaya_LWBP_Rp', 'biaya_WBP_Rp',
                     'jam_alokasi_tarif_estimasi', 'energi_tanpa_detail_waktu_kWh', 'jam_tanpa_detail_waktu',
                     'tarif_tunggal_Rp_per_kWh', 'tarif_LWBP_Rp_per_kWh', 'tarif_WBP_Rp_per_kWh',
                     'WBP_mulai_WIB', 'WBP_selesai_WIB'])
    with db.connect() as c:
        c.execute('BEGIN')
        row = selected_device(c, device)
        if row:
            start = (datetime.now(TZ).date() - timedelta(days=days - 1)).isoformat()
            config = db.settings(c)
            rows = c.execute('SELECT * FROM daily WHERE device=? AND day>=? ORDER BY day', (row['id'], start)).fetchall()
            def rounded(value):
                return round(value, 5) if value is not None else ''
            for r in billing.price_days(c, row['id'], rows, config):
                writer.writerow([r['day'], round(r['kwh'], 5), round(r['seconds'] / 3600, 3), round(r['estimated_seconds'] / 3600, 3), r['resets'],
                                 config['tariff_mode'], rounded(r['lwbp_kwh']), rounded(r['wbp_kwh']), rounded(r['cost']),
                                 rounded(r['lwbp_cost']), rounded(r['wbp_cost']), round(r['tariff_estimated_seconds'] / 3600, 3),
                                 rounded(r['tariff_unknown_kwh']), round(r['tariff_unknown_seconds'] / 3600, 3),
                                 config['tariff'], config['tariff_lwbp'], config['tariff_wbp'], config['wbp_start'], config['wbp_end']])
    return Response('\ufeff' + output.getvalue(), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="shelly-energi.csv"'})


@app.get('/shelly/api/monthly')
def monthly_recap(device: str | None = Query(None, max_length=64), user=Depends(security.monitoring)):
    now = time.time()
    with db.connect() as c:
        c.execute('BEGIN')  # Daily rows and tariff ledger must share a read snapshot.
        row = selected_device(c, device)
        if not row:
            return {'months': [], 'billing': billing.tariff_info(db.settings(c))}
        config = db.settings(c)
        rows = c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', (row['id'],)).fetchall()
        months = production_shifts.history_months(c, row['id'], monthly.recap(c, row['id'], rows, now, config), now, config)
    return {'months': months, 'billing': billing.tariff_info(config), 'production_scope': production_shifts.HISTORY_SCOPE,
            'efficiency': production_shifts.efficiency_targets(config)}


@app.get('/shelly/api/monthly/export')
def monthly_export(device: str | None = Query(None, max_length=64), user=Depends(security.monitoring)):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['bulan_WIB', 'bulan_berjalan', 'hari_kalender', 'hari_tercatat', 'hari_lengkap',
                     'hari_parsial', 'hari_tanpa_cakupan', 'energi_kWh', 'cakupan_persen',
                     'jam_tercakup', 'jam_alokasi_estimasi', 'reset_counter', 'mode_tarif',
                     'LWBP_kWh', 'WBP_kWh', 'biaya_energi_Rp', 'biaya_LWBP_Rp', 'biaya_WBP_Rp',
                     'hari_tanpa_harga', 'jam_alokasi_tarif_estimasi', 'energi_tanpa_detail_waktu_kWh',
                     'tarif_tunggal_Rp_per_kWh', 'tarif_LWBP_Rp_per_kWh', 'tarif_WBP_Rp_per_kWh',
                     'WBP_mulai_WIB', 'WBP_selesai_WIB'])
    with db.connect() as c:
        c.execute('BEGIN')
        row = selected_device(c, device)
        if row:
            config = db.settings(c)
            rows = c.execute('SELECT * FROM daily WHERE device=? ORDER BY day', (row['id'],)).fetchall()
            months = monthly.recap(c, row['id'], rows, time.time(), config)
            def rounded(value):
                return round(value, 5) if value is not None else ''
            for m in months:
                writer.writerow([m['month'], 'ya' if m['ongoing'] else '', m['day_count'], m['recorded_days'],
                                 m['complete_days'], m['partial_days'], m['missing_days'],
                                 round(m['kwh'], 5), round(m['coverage'], 1), round(m['seconds'] / 3600, 3),
                                 round(m['estimated_seconds'] / 3600, 3), m['resets'], config['tariff_mode'],
                                 rounded(m['lwbp_kwh']), rounded(m['wbp_kwh']), rounded(m['cost']),
                                 rounded(m['lwbp_cost']), rounded(m['wbp_cost']),
                                 '' if m['unpriced_days'] is None else m['unpriced_days'],
                                 round(m['tariff_estimated_seconds'] / 3600, 3),
                                 rounded(m['tariff_unknown_kwh']),
                                 config['tariff'], config['tariff_lwbp'], config['tariff_wbp'],
                                 config['wbp_start'], config['wbp_end']])
    return Response('\ufeff' + output.getvalue(), media_type='text/csv',
                    headers={'Content-Disposition': 'attachment; filename="shelly-rekap-bulanan.csv"'})


@app.get('/shelly/api/alerts')
def alerts(user=Depends(security.monitoring)):
    with db.connect() as c:
        return [dict(r) for r in c.execute('SELECT * FROM alerts ORDER BY opened DESC LIMIT 100')]


@app.get('/shelly/api/alerts/history')
def alert_history(status: Literal['all', 'active', 'resolved'] = 'active',
                  start_day: date | None = None, end_day: date | None = None,
                  kind: str | None = Query(None, max_length=64),
                  limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=100000),
                  user=Depends(security.monitoring)):
    # Active defaults to all dates: an old unresolved alarm must never disappear.
    where, params = ['1=1'], []
    if status != 'all':
        where.append('resolved IS NULL' if status == 'active' else 'resolved IS NOT NULL')
    try:
        if start_day and end_day and not 0 <= (end_day-start_day).days <= 365:
            raise ValueError()
        if start_day:
            where.append('opened>=?')
            params.append(datetime.combine(start_day, datetime.min.time(), TZ).timestamp())
        if end_day:
            where.append('opened<?')
            params.append(datetime.combine(end_day+timedelta(days=1), datetime.min.time(), TZ).timestamp())
    except (ValueError, OverflowError, OSError):
        raise HTTPException(400, 'Pilih rentang tanggal valid, maksimal 366 hari bila kedua tanggal diisi.')
    if kind:
        where.append('kind=?'); params.append(kind)
    with db.connect() as c:
        c.execute('BEGIN')
        result = listing.page_rows(c, 'alerts', ' AND '.join(where), params, 'opened DESC,id DESC', limit, offset)
        result['active_total'] = c.execute('SELECT COUNT(*) FROM alerts WHERE resolved IS NULL').fetchone()[0]
        return result


@app.post('/shelly/api/alerts/{alert_id}/ack')
def acknowledge(alert_id: int = PathParam(ge=1, le=2**63-1), user=Depends(security.admin)):
    with db.connect() as c:
        result = c.execute('UPDATE alerts SET acknowledged=COALESCE(acknowledged,?) WHERE id=?', (time.time(), alert_id))
        if not result.rowcount:
            raise HTTPException(404, 'Notifikasi tidak ditemukan.')
    return {'ok': True}


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    site_name: str = Field(min_length=1, max_length=80)
    tariff: float | None = Field(None, ge=0, le=100000)
    tariff_mode: Literal['flat', 'tou'] = 'flat'
    tariff_lwbp: float | None = Field(None, ge=0, le=100000)
    tariff_wbp: float | None = Field(None, ge=0, le=100000)
    wbp_start: str | None = Field(None, pattern=CLOCK_PATTERN)
    wbp_end: str | None = Field(None, pattern=CLOCK_PATTERN)
    monthly_budget: float | None = Field(None, gt=0, le=1e12)
    power_limit_kw: float | None = Field(None, gt=0, le=100000)
    voltage_min: float | None = Field(None, gt=0, le=1000)
    voltage_max: float | None = Field(None, gt=0, le=1000)
    imbalance_percent: float | None = Field(None, gt=0, le=200)
    temperature_max: float | None = Field(None, ge=0, le=150)
    alert_delay_seconds: int = Field(120, ge=30, le=3600)
    offline_seconds: int = Field(180, ge=90, le=3600)
    efficiency_target_kwh_per_kg: float | None = Field(None, gt=0, le=100)
    efficiency_limit_kwh_per_kg: float | None = Field(None, gt=0, le=100)
    rating_min_kg: float | None = Field(None, gt=0, le=1e6)
    rating_max_stop_minutes: float | None = Field(None, ge=0, le=1440)
    stop_power_kw: float | None = Field(None, gt=0, le=100000)
    stop_min_minutes: float | None = Field(None, ge=1, le=240)
    break_day_start: str | None = Field(None, pattern=CLOCK_PATTERN)
    break_day_end: str | None = Field(None, pattern=CLOCK_PATTERN)
    break_night_start: str | None = Field(None, pattern=CLOCK_PATTERN)
    break_night_end: str | None = Field(None, pattern=CLOCK_PATTERN)
    telegram_enabled: bool = False
    telegram_chat_id: str = Field('', max_length=64)
    telegram_token: str = Field('', max_length=200)
    clear_telegram: bool = False

    @model_validator(mode='after')
    def valid_thresholds(self):
        if self.tariff_mode == 'tou':
            if self.tariff_lwbp is None or self.tariff_wbp is None or not self.wbp_start or not self.wbp_end:
                raise ValueError('Lengkapi tarif LWBP, WBP, serta jam mulai dan selesai WBP.')
            if self.wbp_start == self.wbp_end:
                raise ValueError('Jam mulai dan selesai WBP harus berbeda.')
        if self.voltage_min is not None and self.voltage_max is not None and self.voltage_min >= self.voltage_max:
            raise ValueError('Tegangan minimum harus lebih kecil dari maksimum.')
        target, limit = self.efficiency_target_kwh_per_kg, self.efficiency_limit_kwh_per_kg
        if (target is None) != (limit is None):
            raise ValueError('Isi target dan batas efisiensi sekaligus, atau kosongkan keduanya.')
        if target is not None and target >= limit:
            raise ValueError('Target efisiensi (kWh/kg) harus lebih kecil dari batas boros.')
        if self.telegram_token and not re.fullmatch(r'\d{5,20}:[A-Za-z0-9_-]{20,160}', self.telegram_token):
            raise ValueError('Format bot token Telegram tidak valid.')
        if self.telegram_chat_id and not re.fullmatch(r'-?\d{1,20}|@[A-Za-z0-9_]{5,32}', self.telegram_chat_id):
            raise ValueError('Format chat ID Telegram tidak valid.')
        return self

    @model_validator(mode='after')
    def valid_breaks(self):
        criteria = production_shifts.rating_criteria(self.model_dump())
        for name in production_shifts.BREAK_NAMES:
            if criteria[f'break_{name}_start'] == criteria[f'break_{name}_end']:
                raise ValueError('Jam mulai dan selesai istirahat harus berbeda.')
        return self


def public_settings(config):
    visible = {k: v for k, v in config.items() if k != 'telegram_token_encrypted'}
    configured = {'telegram_configured': bool(config['telegram_token_encrypted'])}
    return visible | production_shifts.rating_criteria(config) | configured


@app.get('/shelly/api/settings')
def get_settings(user=Depends(security.admin)):
    return public_settings(db.settings())


@app.put('/shelly/api/settings')
def update_settings(body: SettingsUpdate, user=Depends(security.admin)):
    config = db.settings()
    # Merge only supplied fields: stale clients must not reset new tariff settings.
    new = body.model_dump(exclude={'telegram_token', 'clear_telegram'}, exclude_unset=True)
    config.update(new)
    try:
        SettingsUpdate.model_validate({k: v for k, v in config.items() if k != 'telegram_token_encrypted'})
    except ValueError:
        raise HTTPException(400, 'Konfigurasi gabungan tidak valid. Muat ulang pengaturan dan lengkapi tarif/jam WBP.')
    if body.clear_telegram:
        config['telegram_token_encrypted'] = ''
    elif body.telegram_token:
        config['telegram_token_encrypted'] = security.cipher().encrypt(body.telegram_token.encode()).decode()
    with db.connect() as c:
        has_recipients = bool(owners.recipients(c, config)) if config['telegram_token_encrypted'] else False
    if config['telegram_enabled'] and not (config['telegram_token_encrypted'] and has_recipients):
        raise HTTPException(400, 'Lengkapi bot token dan aktifkan owner terverifikasi atau chat ID tujuan sebelum mengaktifkan Telegram.')
    with db.connect() as c:
        if body.clear_telegram:
            c.execute('UPDATE production_config SET enabled=0 WHERE id=1')
            c.execute('DELETE FROM telegram_sessions')
        c.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(config),))
        db.set_meta(c, 'settings_updated', time.time())
    return public_settings(config)


@app.post('/shelly/api/telegram/test')
async def telegram_test(user=Depends(security.admin)):
    config = db.settings()
    if not config['telegram_token_encrypted'] or not config['telegram_chat_id']:
        raise HTTPException(400, 'Simpan bot token dan chat ID terlebih dahulu.')
    with db.connect() as c:
        if config['telegram_chat_id'] not in owners.recipients(c, config):
            raise HTTPException(400, 'Penerima lama dikelola sebagai owner nonaktif. Aktifkan melalui daftar owner sebelum tes.')
        state = db.meta(c)
        if time.time() - state.get('telegram_test', 0) < 60:
            raise HTTPException(429, 'Tunggu 60 detik sebelum mengirim tes lagi.')
        db.set_meta(c, 'telegram_test', time.time())
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await collector.send_telegram(client, config, 'Suryakita · Shelly\nPesan tes: notifikasi Telegram berhasil terhubung.')
    except Exception:
        raise HTTPException(502, 'Pesan tes gagal. Periksa bot token, chat ID, dan apakah bot sudah menerima /start.')
    return {'ok': True}


@app.api_route('/shelly/api/health', methods=['GET', 'HEAD'])
def health():
    with db.connect() as c:
        c.execute('SELECT 1')
    return {'status': 'ok'}


@app.get('/shelly')
def base_redirect():
    return RedirectResponse('/shelly/', status_code=308)


@app.api_route('/shelly/', methods=['GET', 'HEAD'])
def index():
    return FileResponse(STATIC / 'index.html')


@app.get('/shelly/manifest.webmanifest')
def main_manifest():
    return JSONResponse(MAIN_MANIFEST, media_type='application/manifest+json')


@app.get('/shelly/kiosk')
def kiosk_redirect():
    return RedirectResponse('/shelly/kiosk/', status_code=308)


@app.api_route('/shelly/kiosk/', methods=['GET', 'HEAD'])
def kiosk():
    return FileResponse(STATIC / 'kiosk.html')


@app.get('/shelly/gudang')
def gudang_redirect():
    return RedirectResponse('/shelly/gudang/', status_code=308)


@app.api_route('/shelly/gudang/', methods=['GET', 'HEAD'])
def gudang():
    return FileResponse(STATIC / 'gudang.html')


@app.get('/shelly/gudang/manifest.webmanifest')
def gudang_manifest():
    return FileResponse(STATIC / 'gudang.webmanifest', media_type='application/manifest+json')


@app.get('/shelly/gudang/sw.js')
def gudang_service_worker():
    return FileResponse(STATIC / 'gudang-sw.js', media_type='text/javascript')


app.mount('/shelly/static', StaticFiles(directory=STATIC), name='static')
