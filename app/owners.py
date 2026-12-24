"""Telegram notification owners. Does not grant website or production roles."""
import json
import re
import sqlite3
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import db, security

router = APIRouter(prefix='/shelly/api/owners')


def bot_id(config):
    if not config.get('telegram_token_encrypted'):
        return ''
    token = security.cipher().decrypt(config['telegram_token_encrypted'].encode()).decode()
    return token.split(':', 1)[0]


def recipients(c, config):
    bot = bot_id(config)
    values = {r['telegram_id'] for r in c.execute('SELECT telegram_id FROM telegram_owners WHERE active=1 AND confirmed IS NOT NULL AND verified_bot=? AND telegram_id IS NOT NULL', (bot,))}
    legacy = config.get('telegram_chat_id', '')
    # A managed contact owns the decision for that ID, including inactive state.
    # Unmanaged legacy destinations must not bypass the reporter display policy:
    # a production reporter receives operational intake only, not owner alarms.
    if (legacy and not c.execute('SELECT 1 FROM telegram_owners WHERE telegram_id=?', (legacy,)).fetchone()
            and not c.execute('SELECT 1 FROM production_operators WHERE telegram_id=?', (legacy,)).fetchone()):
        values.add(legacy)
    return sorted(values)


@router.get('')
def listing(user=Depends(security.admin)):
    with db.connect() as c:
        config = db.settings(c)
        bot = bot_id(config)
        return {'owners': [dict(r) | {'ready': bool(r['telegram_id'] and r['confirmed'] and r['verified_bot'] == bot)}
                           for r in c.execute('SELECT * FROM telegram_owners ORDER BY id')],
                'contacts': [dict(r) for r in c.execute('SELECT * FROM telegram_contacts WHERE bot=? AND seen>? ORDER BY seen DESC LIMIT 100', (bot, time.time() - 30 * 86400))],
                'bot_configured': bool(bot), 'receiver_enabled': bool(c.execute('SELECT enabled FROM production_config').fetchone()[0]),
                'effective_recipients': len(recipients(c, config)), 'notifications_enabled': config['telegram_enabled']}


class OwnerInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: int | None = Field(None, gt=0)
    name: str = Field(min_length=1, max_length=80)
    username: str = Field('', max_length=33)
    telegram_id: str | None = Field(None, pattern=r'^[1-9][0-9]{0,15}$')
    active: bool = False
    confirm_identity: bool = False
    expected_updated: float | None = Field(None, ge=0, allow_inf_nan=False)

    @field_validator('name')
    @classmethod
    def name_valid(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('Nama wajib diisi.')
        return value

    @field_validator('username')
    @classmethod
    def username_valid(cls, value):
        value = value.strip().lstrip('@').lower()
        if value and not re.fullmatch(r'[a-z][a-z0-9_]{4,31}', value):
            raise ValueError('Username Telegram tidak valid.')
        return value


async def verify_contact(token, telegram_id, username):
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        response = await client.post(f'https://api.telegram.org/bot{token}/getChat', json={'chat_id': telegram_id})
        if response.status_code != 200 or not response.json().get('ok'):
            raise HTTPException(400, 'Akun belum dapat diverifikasi. Minta pemilik akun mengirim /start lalu /id ke bot.')
        chat = response.json()['result']
        if chat.get('type') != 'private' or str(chat.get('id')) != telegram_id:
            raise HTTPException(400, 'Gunakan ID akun pribadi, bukan bot atau grup.')
        if username and chat.get('username', '').lower() != username:
            raise HTTPException(400, 'Username tidak cocok dengan ID Telegram. Periksa kembali identitas penerima.')


@router.put('')
async def save(body: OwnerInput, user=Depends(security.admin)):
    with db.connect() as c:
        existing = c.execute('SELECT * FROM telegram_owners WHERE id=?', (body.id,)).fetchone() if body.id else None
        if body.id and not existing:
            raise HTTPException(404, 'Owner tidak ditemukan.')
        if existing and body.expected_updated != existing['updated']:
            raise HTTPException(409, 'Data owner telah berubah. Muat ulang sebelum menyimpan.')
        old = dict(existing) if existing else None
        config = db.settings(c)
        bot = bot_id(config)
        unchanged = bool(old and body.telegram_id == old['telegram_id'] and body.username == old['username'] and old['confirmed'] and old['verified_bot'] == bot)
    verified = unchanged
    if body.telegram_id and not unchanged:
        if not body.confirm_identity:
            raise HTTPException(400, 'Centang konfirmasi identitas sebelum menghubungkan ID penerima.')
        if not bot or body.telegram_id == bot:
            raise HTTPException(400, 'Bot belum diatur atau ID yang dimasukkan adalah ID bot.')
        token = security.cipher().decrypt(config['telegram_token_encrypted'].encode()).decode()
        try:
            await verify_contact(token, body.telegram_id, body.username)
            verified = True
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'Verifikasi Telegram gagal. Coba kembali; token tidak ditampilkan.')
    if body.active and not (body.telegram_id and verified):
        raise HTTPException(400, 'Owner tanpa ID terverifikasi hanya dapat disimpan sebagai draf nonaktif.')
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            current = c.execute('SELECT * FROM telegram_owners WHERE id=?', (body.id,)).fetchone() if body.id else None
            if old and (not current or current['updated'] != body.expected_updated):
                raise HTTPException(409, 'Data owner berubah saat verifikasi. Muat ulang.')
            if db.settings(c)['telegram_token_encrypted'] != config['telegram_token_encrypted']:
                raise HTTPException(409, 'Bot berubah saat verifikasi. Ulangi penyimpanan.')
            if body.active and c.execute('SELECT 1 FROM production_operators WHERE telegram_id=? AND active=1', (body.telegram_id,)).fetchone():
                raise HTTPException(400, 'Akun ini operator aktif. Nonaktifkan akses operator sebelum menjadikannya owner.')
            if not body.id and c.execute('SELECT COUNT(*) FROM telegram_owners').fetchone()[0] >= 30:
                raise HTTPException(400, 'Maksimal 30 owner.')
            now = time.time()
            confirmed = (old['confirmed'] if unchanged else now) if verified and body.telegram_id else None
            values = (body.name, body.username, body.telegram_id, body.active, bot if confirmed else None, confirmed, now)
            if body.id:
                c.execute('UPDATE telegram_owners SET name=?,username=?,telegram_id=?,active=?,verified_bot=?,confirmed=?,updated=? WHERE id=?', values + (body.id,))
                owner_id = body.id
            else:
                owner_id = c.execute('INSERT INTO telegram_owners(name,username,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,?,?,?,?,?)', values).lastrowid
            if old and old['telegram_id'] and old['telegram_id'] != body.telegram_id and config['telegram_chat_id'] == old['telegram_id']:
                # Removing/moving a managed legacy ID must not silently resurrect old routing.
                current_config = db.settings(c)
                current_config['telegram_chat_id'] = ''
                c.execute('UPDATE settings SET value=? WHERE id=1', (json.dumps(current_config),))
            updated = dict(c.execute('SELECT * FROM telegram_owners WHERE id=?', (owner_id,)).fetchone())
            c.execute('INSERT INTO owner_audit(owner_id,actor,before_value,after_value,created) VALUES (?,?,?,?,?)',
                      (owner_id, user['username'], json.dumps(old), json.dumps(updated), now))
            return updated
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'ID Telegram atau username sudah terdaftar pada owner lain.')


@router.post('/{owner_id}/test')
async def test_message(owner_id: int = Path(ge=1, le=2**63-1), user=Depends(security.admin)):
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        config = db.settings(c)
        row = c.execute('SELECT * FROM telegram_owners WHERE id=?', (owner_id,)).fetchone()
        if not row or not row['active'] or not row['confirmed'] or row['verified_bot'] != bot_id(config):
            raise HTTPException(400, 'Owner belum aktif dan terverifikasi.')
        key = f'owner_test:{owner_id}'
        if time.time() - db.meta(c).get(key, 0) < 60:
            raise HTTPException(429, 'Tunggu 60 detik sebelum tes berikutnya.')
        db.set_meta(c, key, time.time())
        target = row['telegram_id']
    from .collector import send_telegram
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await send_telegram(client, config | {'telegram_chat_id': target}, 'Shelly LGP · Pesan tes penerima owner. Akses input produksi tidak diberikan.')
    except Exception:
        raise HTTPException(502, 'Pesan tes gagal. Periksa apakah akun sudah Start dan tidak memblokir bot.')
    return {'ok': True}
