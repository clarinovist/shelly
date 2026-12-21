"""Telegram command discovery only; never grants permissions or consumes updates."""
import asyncio
import logging
import time

import httpx

from . import db
from .security import cipher

log = logging.getLogger('shelly.telegram_menu')
COMMON_COMMANDS = [
    {'command': 'start', 'description': 'Mulai bot dan lihat informasi akses'},
    {'command': 'bantuan', 'description': 'Panduan penggunaan sesuai peran Anda'},
    {'command': 'id', 'description': 'Lihat ID Telegram untuk pendaftaran akses'},
]
OPERATOR_COMMANDS = COMMON_COMMANDS + [
    {'command': 'produksi', 'description': 'Input produksi untuk operator Anda'},
    {'command': 'periode', 'description': 'Laporan terlambat: pilih periode produksi'},
    {'command': 'batal', 'description': 'Batalkan draf yang belum disimpan'},
    {'command': 'laporan', 'description': 'Lihat laporan produksi kiriman akun Anda'},
]


def registrations(c, bot):
    """Keep production commands out of group chats and revoked operators' menus."""
    enabled = bool(c.execute('SELECT enabled FROM production_config WHERE id=1').fetchone()[0])
    owners = {r[0] for r in c.execute('''SELECT telegram_id FROM telegram_owners
        WHERE active=1 AND confirmed IS NOT NULL AND verified_bot=?''', (bot,))}
    jobs = [
        ('default', 'setMyCommands', {'scope': {'type': 'default'}, 'commands': []}),
        ('private', 'setMyCommands', {'scope': {'type': 'all_private_chats'}, 'commands': COMMON_COMMANDS}),
        ('groups', 'setMyCommands', {'scope': {'type': 'all_group_chats'}, 'commands': []}),
        ('button', 'setChatMenuButton', {'menu_button': {'type': 'commands'}}),
    ]
    # Operator rows are retained on revocation. Overwrite their more-specific
    # chat menus with common commands, rather than leaving stale production menus.
    for row in c.execute('SELECT telegram_id,active FROM production_operators ORDER BY telegram_id'):
        operator = enabled and row['active'] and row['telegram_id'] not in owners
        jobs.append(('chat:' + row['telegram_id'], 'setMyCommands', {
            'scope': {'type': 'chat', 'chat_id': row['telegram_id']},
            'commands': OPERATOR_COMMANDS if operator else COMMON_COMMANDS,
        }))
    return jobs


async def sync_commands(client, token, registered, stop=None):
    """Cache only successful calls; one unreachable chat must not block the rest."""
    bot = token.split(':', 1)[0]
    with db.connect() as c:
        jobs = registrations(c, bot)
    failed = False
    for key, method, body in jobs:
        if stop and stop.is_set():
            return
        with db.connect() as c:
            encrypted = db.settings(c)['telegram_token_encrypted']
        if not encrypted or cipher().decrypt(encrypted.encode()).decode() != token:
            return  # Do not continue registering an old bot after a settings change.
        if registered.get(key) == body:
            continue
        try:
            response = await client.post(f'https://api.telegram.org/bot{token}/{method}', json=body)
            if response.status_code != 200 or response.json().get('ok') is not True:
                raise ValueError('Command registration rejected')
            registered[key] = body
        except Exception:
            # Never persist/log a token-bearing request URL or Telegram response.
            failed = True
        await asyncio.sleep(0.1)
    with db.connect() as c:
        db.set_meta(c, 'telegram_menu_error', 'Sebagian menu Telegram belum tersinkron. Pastikan akun operator sudah Start; sistem mencoba lagi otomatis.' if failed else None)
        if not failed:
            db.set_meta(c, 'telegram_menu_success', time.time())


async def run(stop):
    registered, previous_token = {}, None
    async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
        while not stop.is_set():
            try:
                with db.connect() as c:
                    encrypted = db.settings(c)['telegram_token_encrypted']
                token = cipher().decrypt(encrypted.encode()).decode() if encrypted else None
                if token != previous_token:
                    registered, previous_token = {}, token
                if token:
                    await sync_commands(client, token, registered, stop)
            except Exception as exc:
                log.warning('Telegram menu sync failed (%s)', type(exc).__name__)
                try:
                    with db.connect() as c:
                        db.set_meta(c, 'telegram_menu_error', 'Sinkronisasi menu Telegram gagal. Periksa token atau jaringan; sistem mencoba lagi otomatis.')
                except Exception:
                    pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass
