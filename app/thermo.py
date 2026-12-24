"""TK4S temperature monitoring: device ingest (bearer token) and read-only dashboard/history."""
import secrets
import threading
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import db, security

router = APIRouter(prefix='/shelly/api/thermo')

MIN_INTERVAL_SECONDS = 2
LAST_INGEST = {}
LAST_INGEST_LOCK = threading.Lock()
TOKEN_PREFIX = 'tk_'
OFFLINE_SECONDS = 60  # becomes a setting together with the thermo alerts
PERIODS = {'24h': (86400, 300), '7d': (7 * 86400, 1800), '30d': (30 * 86400, 7200)}
TEMP_MIN, TEMP_MAX = -50, 1000
CURRENT_MAX = 100  # TK4S CT input measures 0.0-50.0 A; leave headroom for scaling mistakes to be visible
DEVICE_ID = r'^[a-z0-9][a-z0-9-]{2,39}$'


def new_token():
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


class Reading(BaseModel):
    id: int = Field(ge=1, le=2)
    pv: float | None = Field(None, ge=TEMP_MIN, le=TEMP_MAX, allow_inf_nan=False)
    sv: float | None = Field(None, ge=TEMP_MIN, le=TEMP_MAX, allow_inf_nan=False)
    run: int | None = Field(None, ge=0, le=1)
    current_a: float | None = Field(None, ge=0, le=CURRENT_MAX, allow_inf_nan=False)
    pv_ok: bool = True
    sv_ok: bool = True
    run_ok: bool = True
    current_ok: bool = True


class Ingest(BaseModel):
    units: list[Reading] = Field(min_length=1, max_length=2)
    rssi: int | None = Field(None, ge=-120, le=0)
    uptime: int | None = Field(None, ge=0, le=2**31)

    @field_validator('units')
    @classmethod
    def unique_units(cls, units):
        if len({u.id for u in units}) != len(units):
            raise ValueError('unit duplikat')
        return units


def trusted(reading, field):
    """A value is kept only when the device says the Modbus read succeeded."""
    value = getattr(reading, field)
    flag = 'current_ok' if field == 'current_a' else f'{field}_ok'
    return value if getattr(reading, flag) else None


def device_for_token(request: Request):
    header = request.headers.get('authorization', '')
    token = header[7:] if header.lower().startswith('bearer ') else ''
    with db.connect() as c:
        row = c.execute('SELECT id FROM thermo_devices WHERE token_hash=? AND active=1',
                        (security.token_hash(token),)).fetchone() if token else None
    if not row:
        security.throttle(request, record=True, scope='thermo')
        raise HTTPException(401, 'Token perangkat tidak valid.')
    return row['id']


def claim_slot(device, now):
    with LAST_INGEST_LOCK:
        if now - LAST_INGEST.get(device, 0) < MIN_INTERVAL_SECONDS:
            raise HTTPException(429, 'Kirim data terlalu sering.')
        LAST_INGEST[device] = now


@router.post('/ingest', status_code=204)
def ingest(body: Ingest, device=Depends(device_for_token)):
    # Server time is authoritative: the ESP32 has no trusted clock.
    now = time.time()
    claim_slot(device, now)
    with db.connect() as c:
        c.execute('UPDATE thermo_devices SET last_seen=?,rssi=?,uptime=? WHERE id=?',
                  (now, body.rssi, body.uptime, device))
        for u in body.units:
            pv, sv, run, amps = trusted(u, 'pv'), trusted(u, 'sv'), trusted(u, 'run'), trusted(u, 'current_a')
            c.execute('''INSERT INTO thermo_units(device,unit,last_good,pv,sv,run,current_a) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(device,unit) DO UPDATE SET pv=excluded.pv,sv=excluded.sv,run=excluded.run,
                current_a=excluded.current_a,
                last_good=COALESCE(excluded.last_good,thermo_units.last_good)''',
                      (device, u.id, now if pv is not None else None, pv, sv, run, amps))
            c.execute('INSERT OR REPLACE INTO thermo_samples(device,unit,ts,pv,sv,run,current_a) VALUES (?,?,?,?,?,?,?)',
                      (device, u.id, now, pv, sv, run, amps))
    return Response(status_code=204)


class DeviceCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=DEVICE_ID)
    label: str = Field('', max_length=80)


class DeviceActive(BaseModel):
    model_config = ConfigDict(extra='forbid')
    active: bool


@router.get('/devices')
def list_devices(user=Depends(security.admin)):
    with db.connect() as c:
        rows = c.execute('SELECT id,label,active,last_seen,rssi,uptime,created FROM thermo_devices ORDER BY id').fetchall()
    return {'devices': [dict(r) for r in rows]}


@router.post('/devices', status_code=201)
def create_device(body: DeviceCreate, user=Depends(security.admin)):
    token = new_token()
    with db.connect() as c:
        if c.execute('SELECT 1 FROM thermo_devices WHERE id=?', (body.id,)).fetchone():
            raise HTTPException(409, 'ID perangkat sudah dipakai.')
        c.execute('INSERT INTO thermo_devices(id,label,token_hash,created) VALUES (?,?,?,?)',
                  (body.id, body.label.strip(), security.token_hash(token), time.time()))
    return {'id': body.id, 'token': token}


def device_or_404(c, device_id):
    if not c.execute('SELECT 1 FROM thermo_devices WHERE id=?', (device_id,)).fetchone():
        raise HTTPException(404, 'Perangkat tidak ditemukan.')


@router.post('/devices/{device_id}/token')
def rotate_token(device_id: str, user=Depends(security.admin)):
    token = new_token()
    with db.connect() as c:
        device_or_404(c, device_id)
        c.execute('UPDATE thermo_devices SET token_hash=? WHERE id=?', (security.token_hash(token), device_id))
    return {'id': device_id, 'token': token}


@router.post('/devices/{device_id}/active')
def set_active(device_id: str, body: DeviceActive, user=Depends(security.admin)):
    with db.connect() as c:
        device_or_404(c, device_id)
        c.execute('UPDATE thermo_devices SET active=? WHERE id=?', (int(body.active), device_id))
    return {'id': device_id, 'active': body.active}


@router.get('/dashboard')
def dashboard(user=Depends(security.monitoring)):
    now = time.time()
    with db.connect() as c:
        devices = c.execute('SELECT * FROM thermo_devices WHERE active=1 ORDER BY id').fetchall()
        units = c.execute('SELECT * FROM thermo_units ORDER BY device,unit').fetchall()
    result = []
    for d in devices:
        age = None if d['last_seen'] is None else max(0, now - d['last_seen'])
        result.append({
            'id': d['id'], 'label': d['label'], 'last_seen': d['last_seen'], 'rssi': d['rssi'],
            'uptime': d['uptime'], 'age_seconds': age, 'stale': age is None or age > OFFLINE_SECONDS,
            'units': [{'unit': u['unit'], 'pv': u['pv'], 'sv': u['sv'], 'run': u['run'],
                       'current_a': u['current_a'], 'last_good': u['last_good']}
                      for u in units if u['device'] == d['id']]})
    return {'devices': result, 'offline_seconds': OFFLINE_SECONDS}


@router.get('/history')
def history(period: Literal['24h', '7d', '30d'] = '24h', device: str | None = Query(None, max_length=40),
            unit: int | None = Query(None, ge=1, le=2), user=Depends(security.monitoring)):
    seconds, bucket = PERIODS[period]
    since = time.time() - seconds
    with db.connect() as c:
        if device is None:
            row = c.execute('SELECT id FROM thermo_devices WHERE active=1 ORDER BY id LIMIT 1').fetchone()
            device = row['id'] if row else None
        elif not c.execute('SELECT 1 FROM thermo_devices WHERE id=?', (device,)).fetchone():
            raise HTTPException(404, 'Perangkat tidak ditemukan.')
        wanted = [unit] if unit else [1, 2]
        series = {str(n): [] for n in wanted}
        if device is not None:
            rows = c.execute('''SELECT unit,CAST(ts/? AS INTEGER)*? AS t,AVG(pv) AS pv,AVG(sv) AS sv,
                AVG(current_a) AS current_a
                FROM thermo_samples WHERE device=? AND ts>=? AND unit IN (%s)
                GROUP BY unit,t HAVING COUNT(pv)>0 OR COUNT(sv)>0 OR COUNT(current_a)>0 ORDER BY unit,t''' % ','.join('?' * len(wanted)),
                             (bucket, bucket, device, since, *wanted)).fetchall()
            for r in rows:
                series[str(r['unit'])].append({'ts': r['t'], 'pv': r['pv'], 'sv': r['sv'], 'current_a': r['current_a']})
    return {'device': device, 'period': period, 'bucket_seconds': bucket, 'units': series}
