import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import threading
from collections import defaultdict, deque

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request

from . import db

COOKIE = 'shelly_session'
KIOSK_COOKIE = 'shelly_kiosk'
GUDANG_COOKIE = 'shelly_gudang'
REIMBURSE_COOKIE = 'shelly_reimburse'
BASE = '/shelly'
SECURE_COOKIE = os.environ.get('COOKIE_SECURE', 'true').lower() == 'true'
PUBLIC_ORIGIN = os.environ.get('PUBLIC_ORIGIN', 'https://suryakita.biz.id').rstrip('/')
ATTEMPTS = defaultdict(deque)
ATTEMPTS_LOCK = threading.Lock()
DASHBOARD_ROLES = frozenset(('admin', 'viewer', 'inventory'))
MONITORING_ROLES = frozenset(('admin', 'viewer'))
OPERATIONS_WRITE_ROLES = frozenset(('admin', 'inventory'))
KIOSK_ROLES = frozenset(('kiosk',))
KIOSK_USERNAME = 'operator-produksi'
INVENTORY_USERNAME = 'inventory-control'
GUDANG_ROLES = frozenset(('gudang',))
GUDANG_USERNAME = 'admin-gudang'
REIMBURSE_ROLE = 'reimburse'
# Who may use the Reimburse login door; whether an account has access is checked separately.
REIMBURSE_ROLES = DASHBOARD_ROLES | {REIMBURSE_ROLE}
# Admin always has Reimburse access; these roles only when listed; kiosk and gudang never.
REIMBURSE_GRANTABLE_ROLES = frozenset(('viewer', 'inventory', REIMBURSE_ROLE))
REIMBURSE_ACCESS_KEY = 'reimburse_access'
USERNAME_PATTERN = r'^[a-z0-9][a-z0-9-]{2,31}$'
BUILTIN_USERNAMES = frozenset(('admin', 'viewer', KIOSK_USERNAME, INVENTORY_USERNAME, GUDANG_USERNAME))
# Each scrypt call needs 16 MB; unbounded parallel logins could exhaust the container.
SCRYPT_PARALLEL = 4
SCRYPT_WAIT_SECONDS = 10
SCRYPT_SLOTS = threading.BoundedSemaphore(SCRYPT_PARALLEL)
DASHBOARD_DENIED = {
    'kiosk': 'Akun ini hanya dapat digunakan di Ruang Produksi.',
    'gudang': 'Akun ini hanya dapat digunakan di Aplikasi Gudang.',
    REIMBURSE_ROLE: 'Akun ini hanya dapat digunakan di aplikasi Reimburse.',
}


def derive_key(password, salt):
    if not SCRYPT_SLOTS.acquire(timeout=SCRYPT_WAIT_SECONDS):
        raise HTTPException(503, 'Server sedang sibuk. Coba masuk lagi sebentar.')
    try:
        return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    finally:
        SCRYPT_SLOTS.release()


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = derive_key(password, salt)
    return base64.b64encode(salt + digest).decode()


DUMMY_PASSWORD_HASH = hash_password('invalid-user-placeholder')


def verify_password(password, stored):
    try:
        data = base64.b64decode(stored)
        digest = derive_key(password, data[:16])
        return hmac.compare_digest(data[16:], digest)
    except (ValueError, TypeError):
        return False


def bootstrap_users():
    accounts = [('admin', 'admin', 'ADMIN_PASSWORD'), ('viewer', 'viewer', 'VIEWER_PASSWORD')]
    if os.environ.get('KIOSK_OPERATOR_PASSWORD'):
        accounts.append((KIOSK_USERNAME, 'kiosk', 'KIOSK_OPERATOR_PASSWORD'))
    if os.environ.get('INVENTORY_CONTROL_PASSWORD'):
        accounts.append((INVENTORY_USERNAME, 'inventory', 'INVENTORY_CONTROL_PASSWORD'))
    if os.environ.get('GUDANG_ADMIN_PASSWORD'):
        accounts.append((GUDANG_USERNAME, 'gudang', 'GUDANG_ADMIN_PASSWORD'))
    with db.connect() as c:
        for username, role, env in accounts:
            if c.execute('SELECT 1 FROM users WHERE username=?', (username,)).fetchone():
                continue
            password = os.environ.get(env, '')
            if len(password) < 14:
                raise RuntimeError(f'{env} must be set to at least 14 characters for initial setup')
            c.execute('INSERT INTO users VALUES (?,?,?)', (username, hash_password(password), role))


def cipher():
    key = os.environ.get('ENCRYPTION_KEY', '')
    if not key:
        raise RuntimeError('ENCRYPTION_KEY is required')
    return Fernet(key.encode())


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def check_origin(request):
    if request.headers.get('origin') != PUBLIC_ORIGIN:
        raise HTTPException(403, 'Origin permintaan tidak diizinkan.')


def authenticated_session(request, cookie, message='Silakan masuk kembali.'):
    token = request.cookies.get(cookie, '')
    with db.connect() as c:
        row = c.execute('''SELECT s.*,u.role FROM sessions s JOIN users u USING(username)
                           WHERE token_hash=? AND expires>?''', (token_hash(token), time.time())).fetchone()
    if not row:
        raise HTTPException(401, message)
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        check_origin(request)
        if not hmac.compare_digest(request.headers.get('x-csrf-token', ''), row['csrf']):
            raise HTTPException(403, 'Token keamanan tidak valid. Muat ulang halaman.')
    return dict(row)


def session(request: Request):
    user = authenticated_session(request, COOKIE)
    if user['role'] not in DASHBOARD_ROLES:
        raise HTTPException(403, DASHBOARD_DENIED.get(user['role'], 'Akun ini tidak memiliki akses ke dashboard.'))
    return user


def reimburse_access(c):
    """Usernames granted Reimburse access. An unreadable value grants nobody."""
    row = c.execute('SELECT value FROM meta WHERE key=?', (REIMBURSE_ACCESS_KEY,)).fetchone()
    if not row:
        return frozenset()
    try:
        names = json.loads(row['value'])
    except (ValueError, TypeError):
        names = None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        logging.getLogger(__name__).error('Stored %s is invalid; no access granted', REIMBURSE_ACCESS_KEY)
        return frozenset()
    return frozenset(names)


def set_reimburse_access(c, username, allowed):
    """Call inside BEGIN IMMEDIATE so concurrent admins cannot overwrite each other."""
    names = reimburse_access(c)
    updated = names | {username} if allowed else names - {username}
    db.set_meta(c, REIMBURSE_ACCESS_KEY, sorted(updated))


def reimburse_allowed(user, granted):
    if user['role'] == 'admin':
        return True
    return user['role'] in REIMBURSE_GRANTABLE_ROLES and user['username'] in granted


def can_reimburse(user):
    with db.connect() as c:
        return reimburse_allowed(user, reimburse_access(c))


def monitoring(request: Request):
    user = session(request)
    if user['role'] not in MONITORING_ROLES:
        raise HTTPException(403, 'Akun Inventory Control hanya dapat mengakses Produksi dan Stok.')
    return user


def operations_writer(request: Request):
    user = session(request)
    if user['role'] not in OPERATIONS_WRITE_ROLES:
        raise HTTPException(403, 'Akun ini hanya dapat melihat data.')
    return user


def admin(request: Request):
    user = session(request)
    if user['role'] != 'admin':
        raise HTTPException(403, 'Hanya admin yang dapat mengubah pengaturan.')
    return user


def kiosk_session(request: Request):
    user = authenticated_session(request, KIOSK_COOKIE, 'Kiosk terkunci. Silakan masuk kembali.')
    if user['role'] not in KIOSK_ROLES:
        raise HTTPException(403, 'Kiosk hanya tersedia untuk akun Ruang Produksi.')
    return user


def gudang_session(request: Request):
    user = authenticated_session(request, GUDANG_COOKIE, 'Aplikasi Gudang terkunci. Silakan masuk kembali.')
    if user['role'] not in GUDANG_ROLES:
        raise HTTPException(403, 'Aplikasi Gudang hanya tersedia untuk akun admin gudang.')
    return user


def reimburse_session(request: Request):
    """Role only; access is checked by the route, so a revoked account can still sign out."""
    user = authenticated_session(request, REIMBURSE_COOKIE, 'Reimburse terkunci. Silakan masuk kembali.')
    if user['role'] not in REIMBURSE_ROLES:
        raise HTTPException(403, 'Akun ini tidak bisa membuka Reimburse.')
    return user


def throttle(request, *, record=False, scope=None):
    """Reject excessive attempts; only failures are recorded, so valid logins never consume quota.

    A scope keeps its own quota: a sensor with an old token must not lock out people
    signing in from the same building.
    """
    now = time.time()
    # Peer headers are accepted only from the loopback nginx proxy by uvicorn.
    ip = request.client.host if request.client else 'unknown'
    source = f'{scope}:{ip}' if scope else ip
    # FastAPI sync handlers run concurrently in a thread pool.
    with ATTEMPTS_LOCK:
        for key in list(ATTEMPTS):
            while ATTEMPTS[key] and ATTEMPTS[key][0] < now - 900:
                ATTEMPTS[key].popleft()
            if not ATTEMPTS[key]:
                del ATTEMPTS[key]
        queue = ATTEMPTS[source]
        if len(queue) >= 10 or sum(map(len, ATTEMPTS.values())) >= 2000:
            raise HTTPException(429, 'Terlalu banyak percobaan. Coba lagi dalam 15 menit.')
        if record:
            queue.append(now)
