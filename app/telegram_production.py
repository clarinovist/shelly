"""Optional private-chat operator intake. No webhook, no device control.

Durable update deduplication and confirmation nonce prevent double production
writes. Reply delivery is at-least-once (Telegram sendMessage has no idempotency
key); retries may repeat a reply but never the production record.
"""
import asyncio
import json
import logging
import math
import secrets
import sqlite3
import time
from datetime import datetime, timedelta

import httpx

from . import db, production, telegram_menu, telegram_chat_ui as ui, telegram_chat_workers as workers, telegram_display_policy as display
from .energy import TZ
from . import production_shifts as shifts, telegram_chat_shifts as shift_ui
from . import production_items, telegram_chat_items as item_ui, production_entries as entries
from .security import cipher

log = logging.getLogger('shelly.production')
HELP = ('Laporan produksi pelet jadi baik.\n'
        'Pilih Input produksi. Operator dikenali otomatis dari ID Telegram yang dihubungkan admin. '
        'Kirim angka kg, misalnya 1000 atau 1000,5, tanpa pemisah ribuan. '
        'Kirim 0 jika memang tidak ada hasil; jangan masukkan reject.\n'
        'Periode otomatis: jam terakhir yang sudah selesai saat pesan dikirim (WIB). '
        'Contoh kirim pukul 15:05 → produksi 14:00–15:00. Periksa lalu Konfirmasi & simpan.\n'
        '/produksi — mulai input untuk operator Anda\n/periode — pilih tanggal/jam untuk laporan terlambat\n'
        '/batal — batalkan draf\n/id — lihat ID Telegram Anda\n'
        'Admin menyiapkan nama di Produksi → Daftar operator produksi, lalu menghubungkan ID Telegram '
        'di Produksi → Telegram & akses pelapor → Akun Telegram pelapor → Operator produksi tetap. '
        'Anda tidak perlu memilih operator setiap laporan. '
        'Koreksi laporan tersimpan melalui admin di dashboard.')
DATE_PROMPT = ui.DATE_PROMPT
# Replies per user per window. Operators may exceed the normal limit to save or cancel.
RATE_WINDOW_SECONDS = 60
OPERATOR_REPLY_LIMIT = 30
OPERATOR_PRIORITY_LIMIT = 60
GUEST_REPLY_LIMIT = 6
THROTTLE_NOTICE = 'Terlalu cepat. Tunggu sebentar lalu ulangi langkah terakhir.'
# Telegram may pick a random (lower) update_id after a week without updates.
CURSOR_STALE_SECONDS = 6 * 86400
SEND_ATTEMPTS = 8
CALLBACK_ATTEMPTS = 2  # Telegram expires callback queries quickly.
DROPPED_ATTEMPTS = 5  # Given-up rows; release tooling counts attempts<5 as pending.
BLOCKED_ERROR = 'Pesan diblokir: akses, kebijakan tampilan, atau kedaluwarsa.'  # Never send.
FAILED_ERROR = 'Telegram menolak pesan atau jaringan bermasalah.'
RETRY_BASE_SECONDS = 60
MAX_RETRY_AFTER_SECONDS = 3600
MESSAGE_LIFETIME_SECONDS = 86400
FAILED_REPORT_SECONDS = 7 * 86400
SEND_PACE_SECONDS = 1.05
PAYLOAD_METHOD = "CASE WHEN json_valid(payload) THEN json_extract(payload,'$.method') END"


def help_message(c, user_id, role):
    commands = telegram_menu.OPERATOR_COMMANDS if role == 'operator' else telegram_menu.COMMON_COMMANDS
    lines = '\n'.join(f'/{cmd["command"]} — {cmd["description"]}' for cmd in commands)
    intro = f'Selamat datang di Shelly LGP.\nID Telegram Anda: {user_id}\n'
    if role == 'operator':
        intro += 'Peran: akun pelapor produksi aktif. Operator mengikuti hubungan ID Telegram dari admin.\n\n'
        try:
            identity = workers.linked(c, user_id)
            intro = f'Halo, {identity["operator_name"]} 👋\n' + intro
        except production.ProductionError:
            intro += workers.LINK_HELP + '\n\n'
        intro += item_ui.HELP if production_items.catalog_required(c) else shift_ui.HELP if shifts.active(c,time.time()) else HELP
    elif role == 'owner':
        enabled = db.settings(c)['telegram_enabled']
        intro += ('Peran: owner / penerima notifikasi. Bukan akun pelapor produksi.\n'
                  'Bot mengirim alarm listrik sesuai batas dan pengaturan admin.\n'
                  + ('Pengiriman notifikasi: aktif.\n' if enabled else 'Pengiriman notifikasi: dinonaktifkan di Pengaturan.\n')
                  + 'Lihat monitoring listrik dan laporan produksi di dashboard (perlu login website). '
                  'Rekap harian otomatis belum tersedia.\n'
                  'Akses owner Telegram tidak otomatis memberikan akun website atau akses input produksi.\n'
                  'Untuk input gunakan akun pelapor terpisah (bukan owner). Admin mendaftarkan ID Telegram akun tersebut di website: '
                  'Produksi → Telegram & akses pelapor → Akun Telegram pelapor. '
                  'Nama operator disiapkan di Produksi → Daftar operator produksi. '
                  'Setelah akses diaktifkan, kirim /start dari akun pelapor tersebut.\n'
                  'Dashboard: https://suryakita.biz.id/shelly/')
    else:
        intro += ('Belum terdaftar sebagai owner atau akun pelapor aktif. Belum ada akses laporan atau input produksi.\n'
                  '1. Kirim /id dan berikan ID tersebut kepada admin untuk diverifikasi.\n'
                  '2. Untuk input produksi, admin mendaftarkan ID di website: '
                  'Produksi → Telegram & akses pelapor → Akun Telegram pelapor, lalu mengaktifkan izin input.\n'
                  '3. Admin menyiapkan nama orang yang menjalankan produksi di Produksi → Daftar operator produksi, '
                  'lalu menghubungkan ID Telegram ke Operator produksi tetap pada form akun pelapor. '
                  'Nama operator saja tidak memberi izin Telegram.\n'
                  '4. Setelah akses diaktifkan, kirim /start lagi dari akun pelapor.\n'
                  'Mengirim pesan ke bot tidak otomatis memberikan akses.')
    return intro + '\n\nDaftar perintah:\n' + lines + '\n\nKetuk Menu atau ketik / untuk memilih perintah. Gunakan chat pribadi, bukan grup.'


def previous_completed_hour(sent_at):
    """Use Telegram message time, never polling or confirmation time."""
    end = datetime.fromtimestamp(sent_at, TZ).replace(minute=0, second=0, microsecond=0)
    return int((end - timedelta(hours=1)).timestamp())


def kg_text(grams):
    whole, fraction = divmod(grams, 1000)
    return str(whole) + (f',{fraction:03d}'.rstrip('0') if fraction else '')


def confirmation(c, data, renew=True, reporter=None, now=None):
    """Resume keeps the same nonce/expiry; only a changed draft gets a new nonce."""
    if renew:
        data['nonce'] = secrets.token_urlsafe(12)
        if data.get('schedule_id'):
            data['entry_mode'] = 'addition-v1'
    period = shift_ui.label(data)
    reply = f'Konfirmasi produksi\n{period}\nOperator: {data.get("operator_name", "Belum dipilih")}\nPelet jadi baik: {kg_text(data["grams"])} kg\n'
    if data.get('multi'):
        reply += item_ui.lines_text(data['items']) + '\n'
    if reporter:
        reply += f'Pelapor: {reporter}\n'
    unit = 'shift' if data.get('schedule_id') else 'jam'
    if data.get('automatic'):
        reply += ('Periode otomatis: shift yang berjalan saat pesan kg pertama dikirim.\n'
                  if data.get('automatic_shift') == 'running-v1'
                  else f'Periode otomatis dari waktu pesan: {unit} terakhir yang sudah selesai.\n')
        if data.get('schedule_id'):
            reply += 'Untuk hasil shift sebelumnya, pilih Ubah periode.\n'
    else:
        reply += 'Periode dipilih manual.\n'
    progress = shift_ui.progress(data, now)
    if progress:
        reply += progress + '\n'
    duplicate = c.execute('SELECT 1 FROM production_hours WHERE start=?', (data['start'],)).fetchone()
    buttons = []
    if data.get('schedule_id') and data.get('entry_mode') != 'addition-v1':
        reply += 'Alur input shift sudah berubah menjadi tambahan hasil. /batal lalu Input produksi untuk konfirmasi baru; draf lama tidak disimpan otomatis.'
    elif data.get('schedule_id'):
        reply += 'Ini tambahan hasil, bukan total berjalan. Setiap input tersimpan akan dijumlahkan dalam rekap shift. Periksa shift dan kg sebelum menyimpan.\n'
        buttons.append([{'text': 'Konfirmasi & simpan', 'callback_data': 'prod:' + data['nonce']}])
    elif duplicate:
        reply += (f'{unit.capitalize()} ini sudah dilaporkan. Data tidak ditimpa. Hubungi admin untuk koreksi, '
                  f'atau Ubah periode jika ini laporan {unit} lain. /batal untuk membatalkan.')
    else:
        reply += 'Periksa operator, tanggal, jam, dan kg sebelum menyimpan. /batal untuk membatalkan.'
        buttons.append([{'text': 'Konfirmasi & simpan', 'callback_data': 'prod:' + data['nonce']}])
    if data.get('multi'):
        buttons.append([ui.button('Edit rincian', 'itback:' + data['nonce'])])
    buttons.append([ui.button('Ubah periode', 'period:' + data['nonce']),
                    ui.button('Batal', 'cancel:' + data['nonce'])])
    buttons.append([ui.button('Menu', 'nav:menu')])
    return reply, {'inline_keyboard': buttons}


def navigation(c, user_id, role, action, stage='', data=None):
    """Render navigation without modifying a pending draft or its expiry."""
    data = data or {}
    markup = ui.menu_keyboard(role, stage, data)
    if action == 'nav:help':
        reply = help_message(c, user_id, role)
        if stage:
            reply += '\n\nMasih ada draf belum disimpan. Pilih Lanjutkan draf atau /batal.'
    elif action == 'nav:resume' and stage:
        if stage == 'shift':
            return shift_ui.view(data)
        if stage in ('item_pick','item_kg','item_summary'):
            return item_ui.view(stage,data)
        if stage == 'confirm':
            reporter = c.execute('SELECT name FROM production_operators WHERE telegram_id=?', (user_id,)).fetchone()
            return confirmation(c, data, renew=False, reporter=f'{reporter["name"]} (ID {user_id})')
        if stage == 'kg' and data.get('schedule_id'):
            reply = shift_ui.label(data) + '\n' + shift_ui.MANUAL_KG_PROMPT
        elif stage == 'quick_kg' and shifts.active(c,time.time()):
            reply = shift_ui.KG_PROMPT
        else:
            reply = ui.draft_prompt(stage, data)
        if data.get('operator_name'):
            reply = f'Operator: {data["operator_name"]}\n' + reply
        if 'grams' in data:
            reply = f'Berat {kg_text(data["grams"])} kg tetap disimpan di draf. ' + reply
        reply += '\n/batal untuk membatalkan draf.'
        markup = ui.step_keyboard(data)
    else:
        reply = ui.welcome(user_id, role, bool(db.settings(c)['telegram_enabled']), stage)
        if role == 'operator':
            try:
                identity = workers.linked(c, user_id)
                reply = f'Halo, {identity["operator_name"]} 👋\n' + reply
            except production.ProductionError:
                reply = (f'Halo 👋\nID Telegram Anda: {user_id}\nPeran: akun pelapor produksi aktif.\n'
                         + workers.LINK_HELP + '\nKetuk Menu atau /bantuan untuk panduan.')
    return reply, markup


def receiver_config(c):
    row = dict(c.execute('SELECT * FROM production_config WHERE id=1').fetchone())
    row['token'] = db.settings(c)['telegram_token_encrypted']
    return row


def enqueue(c, bot, user_id, text, now, markup=None, public=False):
    payload = {'chat_id': user_id, 'text': text, 'link_preview_options': {'is_disabled': True}}
    if markup:
        payload['reply_markup'] = markup
    c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt) VALUES (?,?,?,?,?)',
              (bot, user_id, json.dumps(display.message(c, bot, user_id, payload, public)), now, now))


def live_offset(c, bot, now):
    """Stored cursor, or 0 when it is too old to compare against new update IDs."""
    row = c.execute('SELECT offset FROM telegram_cursors WHERE bot=?', (bot,)).fetchone()
    newest = c.execute('SELECT MAX(created) FROM telegram_updates WHERE bot=?', (bot,)).fetchone()[0]
    if not row or newest is None or now - newest > CURSOR_STALE_SECONDS:
        return 0
    return row['offset']


def mark_seen(c, bot, uid, now):
    c.execute('INSERT OR IGNORE INTO telegram_updates(bot,update_id,created) VALUES (?,?,?)', (bot, uid, now))
    c.execute('INSERT INTO telegram_cursors(bot,offset) VALUES (?,?) ON CONFLICT(bot) DO UPDATE SET offset=excluded.offset', (bot, uid + 1))


def throttled(c, bot, user_id, role, priority, now):
    """Only chat messages count. An operator is told once per window, then ignored."""
    if role != 'operator':
        limit = GUEST_REPLY_LIMIT
    else:
        limit = OPERATOR_PRIORITY_LIMIT if priority else OPERATOR_REPLY_LIMIT
    rows = c.execute(f"""SELECT json_extract(payload,'$.body.text') FROM telegram_outbox
        WHERE bot=? AND user_id=? AND created>? AND {PAYLOAD_METHOD}='sendMessage'""",
                     (bot, user_id, now - RATE_WINDOW_SECONDS))
    texts = [row[0] for row in rows]
    if len(texts) < limit:
        return False
    if role == 'operator' and THROTTLE_NOTICE not in texts:
        enqueue(c, bot, user_id, THROTTLE_NOTICE, now)
    return True


def process_update(c, bot, update, now):
    """Caller holds BEGIN IMMEDIATE. Returns without trusting forwarded/chat IDs."""
    uid = update.get('update_id')
    if not isinstance(uid, int):
        return
    if c.execute('SELECT 1 FROM telegram_updates WHERE bot=? AND update_id=?', (bot, uid)).fetchone():
        return
    config = c.execute('SELECT enabled FROM production_config WHERE id=1').fetchone()
    if not config['enabled']:
        return
    if uid < live_offset(c, bot, now):
        return
    mark_seen(c, bot, uid, now)
    callback = update.get('callback_query')
    message = callback.get('message', {}) if callback else update.get('message', {})
    sender = callback.get('from', {}) if callback else message.get('from', {})
    chat = message.get('chat', {})
    user_id = str(sender.get('id', ''))
    if (not user_id.isdigit() or sender.get('is_bot') or chat.get('type') != 'private'
            or str(chat.get('id')) != user_id):
        return
    if not callback:
        sent_at = message.get('date')
        if (isinstance(sent_at, bool) or not isinstance(sent_at, (int, float)) or not math.isfinite(sent_at)
                or now - sent_at > 900 or sent_at > now + 60):
            return  # Do not interpret missing timestamps or an old backlog as fresh input.
    operator = c.execute('SELECT * FROM production_operators WHERE telegram_id=? AND active=1', (user_id,)).fetchone()
    text = str(message.get('text', '')).strip()[:256] if not callback else ''
    action = str(callback.get('data', '')) if callback else ''
    owner = c.execute('SELECT 1 FROM telegram_owners WHERE telegram_id=? AND active=1 AND confirmed IS NOT NULL AND verified_bot=?', (user_id, bot)).fetchone()
    role = 'owner' if owner else 'operator' if operator else 'unregistered'
    if role != 'operator':
        # Revocation cleanup is not conditional on the reply rate limit.
        c.execute('DELETE FROM telegram_sessions WHERE bot=? AND user_id=?', (bot, user_id))
    priority = text.lower() == '/batal' or action.startswith(('prod:', 'cancel:'))
    if throttled(c, bot, user_id, role, priority, now):
        return
    if callback:
        # Public callback ACKs contain no report data; owners/new users need them too.
        c.execute('INSERT INTO telegram_outbox(bot,user_id,payload,created,next_attempt) VALUES (?,?,?,?,?)',
                  (bot, user_id, json.dumps({'method': 'answerCallbackQuery', 'body': {'callback_query_id': callback.get('id', '')}, 'public': True}), now, now))
    if text.lower() in ('/id', '/start') or action == 'nav:id':
        # Discovery is not approval; only the website admin can grant roles.
        c.execute('DELETE FROM telegram_contacts WHERE seen<?', (now - 30 * 86400,))
        c.execute('INSERT INTO telegram_contacts VALUES (?,?,?,?,?) ON CONFLICT(bot,telegram_id) DO UPDATE SET username=excluded.username,name=excluded.name,seen=excluded.seen',
                  (bot, user_id, str(sender.get('username', '')).lower()[:32], ' '.join(str(sender.get(k, '')) for k in ('first_name', 'last_name')).strip()[:80], now))
        c.execute('DELETE FROM telegram_contacts WHERE rowid IN (SELECT rowid FROM telegram_contacts ORDER BY seen DESC LIMIT -1 OFFSET 500)')
    if role != 'operator':
        if text or callback:
            view = 'nav:help' if text.lower() == '/bantuan' or action == 'nav:help' else 'nav:menu'
            reply, markup = navigation(c, user_id, role, view)
            enqueue(c, bot, user_id, reply, now, markup, public=True)
        return
    session = c.execute('SELECT * FROM telegram_sessions WHERE bot=? AND user_id=? AND expires>?', (bot, user_id, now)).fetchone()
    stage, data = (session['stage'], json.loads(session['data'])) if session else ('', {})
    expires = session['expires'] if session else now + 900
    original_stage = stage
    original_data = json.loads(session['data']) if session else {}
    command = text.lower()
    if command == '/laporan' or action == 'nav:reports' or action.startswith('hist:'):
        try:
            reply,markup=item_ui.history_view(c,bot,user_id,now,action)
        except production.ProductionError as exc:
            reply,markup=str(exc),ui.menu_keyboard(role,stage,data)
        enqueue(c,bot,user_id,reply,now,markup)
        return
    cancelling = command == '/batal' or (callback and data.get('nonce') and action == 'cancel:' + data['nonce'])
    if stage and not cancelling:
        try:
            workers.validate_binding(c, user_id, data)
        except production.ProductionError as exc:
            enqueue(c, bot, user_id, str(exc), now, ui.menu_keyboard(role, stage, data))
            return  # Invalid identity cannot mutate the draft, extend expiry or expose old choices.
    # Static navigation may show the current draft, but never replaces it. In
    # particular an old Input/Periode menu cannot change a newer pending draft.
    if action in ('nav:input', 'nav:period'):
        if stage:
            reply, markup = navigation(c, user_id, role, 'nav:menu', stage, data)
            enqueue(c, bot, user_id, reply, now, markup)
            return
        text = command = '/produksi' if action == 'nav:input' else '/periode'
        callback = None  # Only starts a prompt; kg uses its own message timestamp.
    view = None
    if action in ('nav:menu', 'nav:help', 'nav:id', 'nav:resume'):
        view = action
    elif command in ('/', '/start', '/menu', '/id'):
        view = 'nav:menu'
    elif command == '/bantuan':
        view = 'nav:help'
    elif (command in ('/produksi', 'input produksi') and stage) or (
            text.startswith('/') and command not in ('/produksi', '/periode', '/batal')):
        view = 'nav:menu'
    if view:
        reply, markup = navigation(c, user_id, role, view, stage, data)
        if text.startswith('/') and command not in ('/', '/start', '/menu', '/id', '/bantuan', '/produksi'):
            reply = 'Perintah tidak dikenal.\n\n' + reply
        enqueue(c, bot, user_id, reply, now, markup)
        return
    reply, markup = '', None
    renew_confirmation = False
    try:
        if stage and not data.get('multi') and production_items.catalog_required(c) and not cancelling:
            raise production.ProductionError('Daftar item sudah digunakan. Draf lama belum memiliki item. /batal lalu Input produksi untuk mulai ulang.')
        item_transition=None
        if data.get('multi') and not cancelling:
            workers.validate(c,data)
            item_transition=item_ui.handle(c,stage,data,action,text,sent_at if not callback else None,now)
        if item_transition:
            stage,data,reply,markup=item_transition
            if stage=='confirm':
                reply,markup=confirmation(c,data,reporter=f'{operator["name"]} (ID {user_id})',now=now)
                renew_confirmation=True
        elif callback:
            nonce = data.get('nonce')
            if stage and nonce and action == 'cancel:' + nonce:
                stage, data, reply = '', {}, ui.CANCELLED
            elif stage == 'shift' and nonce and action == 'legacyhours:'+nonce and data.get('legacy_hours'):
                workers.validate(c,data)
                stage,data='hour',{'day':data['day'],**workers.selection(data),**item_ui.selection(data),**({'grams':data['grams']} if 'grams' in data else {})}
                reply=f'Tanggal {data["day"]}. Jam MULAI laporan lama? Kirim 00–23; hanya jam sebelum jadwal shift berlaku.'
            elif stage == 'shift' and nonce and action.startswith('shift:'):
                workers.validate(c,data)
                p=shift_ui.choose(c,data,action,now)
                data={**workers.selection(data),**item_ui.selection(data),**p,**({'grams':data['grams']} if 'grams' in data else {}),
                      'device':production.device_for_factory(c),'automatic':False}
                if data.get('multi'):
                    stage,reply,markup=item_ui.enter(c,data)
                elif 'grams' in data:
                    stage='confirm'
                    reply,markup=confirmation(c,data,reporter=f'{operator["name"]} (ID {user_id})',now=now)
                    renew_confirmation=True
                else:
                    stage='kg'
                    reply=shift_ui.label(data) + '\n' + shift_ui.MANUAL_KG_PROMPT
            elif stage != 'confirm' or not nonce or action not in ('prod:' + nonce, 'period:' + nonce):
                reply = ui.STALE_BUTTON
                markup = ui.menu_keyboard(role, stage, data)
            elif action == 'period:' + nonce:
                workers.validate(c, data)
                stage, data = 'date', {'grams': data['grams'], **workers.selection(data), **item_ui.selection(data)}
                reply = f'Berat {kg_text(data["grams"])} kg tetap disimpan di draf. ' + DATE_PROMPT
                expires = now + 900
            else:
                # Recheck meter selection so a supervisor change cannot silently reassign the draft.
                if production.device_for_factory(c) != data['device']:
                    raise production.ProductionError('Pilihan meter berubah. Batalkan dan buat input baru.')
                workers.validate(c, data)
                lines=production_items.validate_lines(c,data['items']) if data.get('multi') else None
                kwargs={'items':lines} if lines is not None else {}
                if data.get('schedule_id'):
                    if data.get('entry_mode') != 'addition-v1':
                        raise production.ProductionError('Draf shift lama belum mengonfirmasi tambahan hasil. /batal lalu Input produksi untuk mulai ulang.')
                    record = entries.create(c,data,data['grams'],f'telegram:{user_id} ({operator["name"]})','telegram',
                                            f'telegram:{bot}:{user_id}:{nonce}',now=now,operator_id=data['operator_id'],**kwargs)
                else:
                    record = production.save_record(c, data['start'], data['grams'], f'telegram:{user_id} ({operator["name"]})', 'telegram', now=now, operator_id=data['operator_id'],**kwargs)
                reply = (f'Tersimpan · {shift_ui.label(data)}\n'
                         f'Operator: {record["operator_name"]}\nPelapor: {operator["name"]} (ID {user_id})\n'
                         f'Produk jadi baik: {kg_text(data["grams"])} kg')
                if lines is not None:
                    reply+='\n'+item_ui.lines_text(record['items'] if data.get('schedule_id') else production_items.record_lines(c,record['start']))
                if data.get('schedule_id'):
                    reply += f'\nInput #{record["id"]} · Tambahan hasil masuk rekap shift. Untuk tambahan berikutnya pilih Input produksi.'
                    if shift_ui.progress(data, now):
                        reply += '\n' + shift_ui.progress(data, now)
                stage, data = '', {}
        elif text.lower() == '/batal':
            stage, data, reply = '', {}, ui.CANCELLED
        elif text.lower() == '/periode':
            identity = workers.linked(c, user_id)
            stage, data = 'date', {**identity, **item_ui.selection(data), **({'grams': data['grams']} if 'grams' in data else {})}
            if production_items.catalog_required(c) and not data.get('multi'):
                data.update(multi=True, items=[])
            reply = f'Operator: {data["operator_name"]}\n' + (f'Berat {kg_text(data["grams"])} kg tetap disimpan di draf. ' if 'grams' in data else '') + DATE_PROMPT
        elif command in ('/produksi', 'input produksi') or not stage:
            identity = workers.linked(c, user_id)
            stage, data = 'quick_kg', identity
            reply = shift_ui.KG_PROMPT if shifts.active(c, now) else ui.KG_PROMPT
            if production_items.catalog_required(c):
                data.update(multi=True, items=[])
                stage, reply, markup = item_ui.enter(c, data)
            reply = f'Operator: {data["operator_name"]}\n' + reply
            if command not in ('/produksi', 'input produksi'):
                reply = 'Angka tadi belum disimpan. Ikuti input berikut lalu kirim ulang kg.\n\n' + reply
        elif 'operator_id' not in data:
            raise production.ProductionError(workers.RESTART)
        elif stage == 'date':
            today = datetime.fromtimestamp(now, TZ).date()
            if text.lower() == 'hari ini':
                day = today
            elif text.lower() == 'kemarin':
                day = today - timedelta(days=1)
            else:
                day = datetime.strptime(text, '%Y-%m-%d').date()
            if not 0 <= (today - day).days <= 365:
                raise production.ProductionError('Pilih tanggal hari ini atau maksimal 365 hari ke belakang.')
            selected = {'day': day.isoformat(), **workers.selection(data), **item_ui.selection(data), **({'grams': data['grams']} if 'grams' in data else {})}
            if shifts.periods(c,day.isoformat()):
                reply,markup=shift_ui.prepare(c,selected,day.isoformat(),now)
                stage,data='shift',selected
            else:
                stage,data='hour',selected
                reply = f'Tanggal {day}. Jam MULAI produksi? Kirim 00–23; contoh 14 untuk periode 14:00–15:00 WIB.'
        elif stage == 'shift':
            reply,markup=shift_ui.view(data,now)
        elif stage == 'hour':
            if not text.isdigit() or len(text) > 2:
                raise production.ProductionError('Kirim jam mulai 00–23, misalnya 14.')
            start = production.hour_start(data['day'], int(text), now)
            if c.execute('SELECT 1 FROM production_shift_schedules WHERE effective_start<? LIMIT 1',(start+3600,)).fetchone():
                raise production.ProductionError('Jam ini sudah memakai jadwal shift. Gunakan /periode dan pilih shift, bukan jam lama.')
            if c.execute('SELECT 1 FROM production_hours WHERE start=?', (start,)).fetchone():
                raise production.ProductionError('Jam ini sudah dilaporkan. Hubungi admin untuk koreksi atau kirim jam lain.')
            data.update(start=start, device=production.device_for_factory(c), automatic=False)
            if data.get('multi'):
                stage,reply,markup=item_ui.enter(c,data)
            elif 'grams' in data:
                stage = 'confirm'
                reply, markup = confirmation(c, data, reporter=f'{operator["name"]} (ID {user_id})', now=now)
                renew_confirmation = True
            else:
                stage = 'kg'
                reply = 'Berapa kg pelet jadi BAIK pada jam tersebut? Tanpa pemisah ribuan. Contoh 1000 atau 1000,5. Kirim 0 jika memang tidak ada hasil; jangan masukkan reject.'
        elif stage == 'kg':
            data['grams'] = production.parse_kg(text)
            stage = 'confirm'
            reply, markup = confirmation(c, data, reporter=f'{operator["name"]} (ID {user_id})', now=now)
            renew_confirmation = True
        elif stage in ('', 'quick_kg'):
            grams = production.parse_kg(text)
            if shifts.active(c,sent_at):
                period={**shifts.current(c,sent_at),'automatic_shift':'running-v1'}
            else:
                start = previous_completed_hour(sent_at)
                local = datetime.fromtimestamp(start, TZ)
                production.hour_start(local.date().isoformat(), local.hour, now)
                period={'start':start}
            data = {**period, 'grams': grams, 'device': production.device_for_factory(c), 'automatic': True, **workers.selection(data)}
            stage = 'confirm'
            reply, markup = confirmation(c, data, reporter=f'{operator["name"]} (ID {user_id})', now=now)
            renew_confirmation = True
        else:
            reply = 'Draf belum disimpan. Tekan Konfirmasi & simpan atau Ubah periode pada pesan terakhir. Untuk mengganti kg, /batal lalu kirim angka lagi.'
    except (production.ProductionError, ValueError) as exc:
        reply = str(exc) if isinstance(exc, production.ProductionError) else 'Format tanggal tidak valid. Gunakan YYYY-MM-DD.'
    # Bind cancellation to each draft step. Legacy drafts acquire a nonce on
    # their next real transition, not merely by viewing help or resuming.
    if stage and stage not in ('worker', 'shift', 'item_pick', 'item_kg', 'item_summary', 'confirm') and (stage != original_stage or command == '/periode'):
        data['nonce'] = secrets.token_urlsafe(12)
    # Text, or a button that moved the draft, renews it. A stale/wrong callback
    # must not keep an old confirmation alive indefinitely.
    changed = (stage, data) != (original_stage, original_data)
    if stage != 'confirm' and (not callback or changed):
        expires = now + 900
    if renew_confirmation:
        expires = now + 900
    if stage:
        c.execute('INSERT INTO telegram_sessions VALUES (?,?,?,?,?) ON CONFLICT(bot,user_id) DO UPDATE SET stage=excluded.stage,data=excluded.data,expires=excluded.expires',
                  (bot, user_id, stage, json.dumps(data), expires))
    else:
        c.execute('DELETE FROM telegram_sessions WHERE bot=? AND user_id=?', (bot, user_id))
    if reply:
        if markup is None:
            markup = ui.step_keyboard(data) if stage and stage != 'confirm' else ui.menu_keyboard(role, stage, data)
        enqueue(c, bot, user_id, reply, now, markup)


def due_jobs(c, bot, now):
    return c.execute(f"""SELECT * FROM telegram_outbox WHERE bot=? AND sent IS NULL AND error IS NOT ?
        AND attempts<CASE WHEN {PAYLOAD_METHOD}='answerCallbackQuery' THEN ? ELSE ? END
        AND next_attempt<=? ORDER BY id LIMIT 10""",
                     (bot, BLOCKED_ERROR, CALLBACK_ATTEMPTS, SEND_ATTEMPTS, now)).fetchall()


def failed_reply_count(c, now):
    """Recent chat messages given up on because delivery kept failing."""
    return c.execute(f"""SELECT COUNT(*) FROM telegram_outbox WHERE sent IS NULL AND attempts>=?
        AND created>? AND error IS NOT ? AND {PAYLOAD_METHOD}='sendMessage'""",
                     (SEND_ATTEMPTS, now - FAILED_REPORT_SECONDS, BLOCKED_ERROR)).fetchone()[0]


def load_payload(job):
    try:
        return json.loads(job['payload'])
    except (TypeError, ValueError):
        return None


def prepare_job(token, bot, job, previous_payload, now):
    """Returns (receiver still current, safe payload or None when blocked)."""
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        config = receiver_config(c)
        if not config['enabled'] or not config['token'] or cipher().decrypt(config['token'].encode()).decode() != token:
            return False, None
        payload = display.for_dispatch(c, bot, job['user_id'], previous_payload)
        if payload is None or now - job['created'] > MESSAGE_LIFETIME_SECONDS:
            c.execute('UPDATE telegram_outbox SET attempts=?,error=? WHERE id=?', (DROPPED_ATTEMPTS, BLOCKED_ERROR, job['id']))
            return True, None
        if payload != previous_payload:
            # Persist safe legacy replacement before HTTP so all later retries
            # use the same policy, never the old analytics-bearing text.
            c.execute('UPDATE telegram_outbox SET payload=? WHERE id=?', (json.dumps(payload), job['id']))
    return True, payload


def retry_after_seconds(response):
    """Wait requested by a 429, capped. 0 when absent or not a positive number."""
    if response.status_code != 429:
        return 0
    try:
        value = response.json()['parameters']['retry_after']
    except (ValueError, KeyError, TypeError):
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        return 0
    return min(value, MAX_RETRY_AFTER_SECONDS)


async def post_job(client, token, payload):
    """Returns (delivered, retry_after). Never log the token-bearing URL."""
    try:
        r = await client.post(f'https://api.telegram.org/bot{token}/{payload["method"]}', json=payload['body'])
        retry_after = retry_after_seconds(r)
        return r.status_code == 200 and r.json().get('ok') is True, retry_after
    except Exception:
        return False, 0


def record_attempt(job, method, ok, retry_after):
    now = time.time()
    delay = max(RETRY_BASE_SECONDS * 2 ** job['attempts'], retry_after)
    attempts = job['attempts'] + 1
    if method == 'answerCallbackQuery' and not ok and attempts >= CALLBACK_ATTEMPTS:
        attempts = DROPPED_ATTEMPTS
    with db.connect() as c:
        c.execute('UPDATE telegram_outbox SET attempts=?,next_attempt=?,sent=?,error=? WHERE id=?',
                  (attempts, now + delay, now if ok else None, None if ok else FAILED_ERROR, job['id']))


async def dispatch(client, token, bot):
    now = time.time()
    with db.connect() as c:
        jobs = due_jobs(c, bot, now)
    previous_method = None
    for job in jobs:
        previous_payload = load_payload(job)
        method = previous_payload.get('method') if isinstance(previous_payload, dict) else None
        if previous_method == method == 'sendMessage':
            await asyncio.sleep(SEND_PACE_SECONDS)
        current, payload = prepare_job(token, bot, job, previous_payload, now)
        if not current:
            return
        if payload is None:
            continue
        ok, retry_after = await post_job(client, token, payload)
        previous_method = payload['method']
        record_attempt(job, previous_method, ok, retry_after)


def skip_update(bot, update):
    """Mark a failing update as processed, in its own transaction."""
    uid = update.get('update_id') if isinstance(update, dict) else None
    if not isinstance(uid, int):
        return
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        mark_seen(c, bot, uid, time.time())


def receive_update(encrypted_token, bot, update):
    """One bad update is skipped; a busy database propagates so it is retried."""
    try:
        with db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            current = receiver_config(c)
            if current['enabled'] and current['token'] == encrypted_token:
                process_update(c, bot, update, time.time())
    except sqlite3.OperationalError:
        raise
    except Exception as exc:
        log.warning('Production bot skipped an update (%s)', type(exc).__name__)
        skip_update(bot, update)


async def run(stop):
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        while not stop.is_set():
            delay = 5
            try:
                with db.connect() as c:
                    config = receiver_config(c)
                if config['enabled'] and config['token']:
                    token = cipher().decrypt(config['token'].encode()).decode()
                    bot = token.split(':', 1)[0]  # Stable bot ID across secret rotation.
                    with db.connect() as c:
                        offset = live_offset(c, bot, time.time())
                    r = await client.post(f'https://api.telegram.org/bot{token}/getUpdates', json={
                        'offset': offset, 'timeout': 10, 'limit': 30,
                        'allowed_updates': ['message', 'callback_query']})
                    if r.status_code != 200 or not r.json().get('ok'):
                        raise ValueError('Telegram polling rejected')
                    for update in r.json()['result']:
                        receive_update(config['token'], bot, update)
                    with db.connect() as c:
                        db.set_meta(c, 'production_bot_success', time.time())
                        db.set_meta(c, 'production_bot_error', None)
                        c.execute('DELETE FROM telegram_updates WHERE created<?', (time.time() - 30 * 86400,))
                        c.execute('DELETE FROM telegram_sessions WHERE expires<?', (time.time(),))
                        c.execute('DELETE FROM telegram_outbox WHERE created<?', (time.time() - 30 * 86400,))
                    await dispatch(client, token, bot)
                    delay = 1
            except Exception as exc:
                log.warning('Production bot polling failed (%s)', type(exc).__name__)
                try:
                    with db.connect() as c:
                        db.set_meta(c, 'production_bot_error', 'Penerima Telegram bermasalah. Periksa token, jaringan, atau konflik webhook/poller lain. Tidak ada webhook yang dihapus otomatis.')
                except Exception:
                    pass
                delay = 30
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
