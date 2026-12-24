"""Bounded operational item drafts/history. No network, metrics or role grants."""
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import hmac
import secrets

from . import production, production_items, production_shifts as shifts
from . import telegram_chat_ui as ui, telegram_chat_shifts as shift_ui
from .energy import TZ

PAGE_SIZE = 6
MAX_LINES = 20
_HISTORY_KEY = secrets.token_bytes(32)  # Restart invalidates old navigation, not saved data.
HELP = ('Operator dikenali dari ID Telegram. Pilih item → kg. Tambah item jika perlu, lalu Selesai dan Konfirmasi & simpan. '
        'Maksimal 20 item berbeda; total maksimal 1.000.000 kg. Input shift adalah tambahan hasil, bukan total berjalan; boleh beberapa input dan semuanya dijumlahkan per shift. '
        'Jika jadwal shift aktif, periode otomatis adalah shift yang berjalan saat pesan kg pertama dikirim; hasil sementara sampai shift selesai. '
        'Periode dikunci pada kg pertama, bukan saat item terakhir. '
        'Ubah periode atau /periode untuk laporan terlambat. /laporan menampilkan laporan kiriman akun Anda. '
        'Barang jadi/item produksi dikelola admin di Persediaan → Daftar barang; nama operator di Daftar operator produksi.')


def kg_text(grams):
    whole, fraction = divmod(grams, 1000)
    return str(whole) + (f',{fraction:03d}'.rstrip('0') if fraction else '')


def lines_text(lines):
    # Bound message size for 20 names incl astral Unicode; full snapshots stored.
    return '\n'.join(f'• {r["item_name"][:60]}{"…" if len(r["item_name"])>60 else ""}: {kg_text(r["grams"])} kg' for r in lines)


def selection(data):
    return {k: deepcopy(data[k]) for k in ('multi', 'items', 'grams', 'first_kg_at') if k in data}


def page(c, data, index=0):
    used = {r['item_id'] for r in data.get('items', [])}
    available = [r for r in production_items.catalog(c, active_only=True) if r['id'] not in used]
    if index < 0 or (index and index * PAGE_SIZE >= len(available)):
        raise production.ProductionError(ui.STALE_BUTTON)
    data.update(item_page=index, item_more=len(available)>(index+1)*PAGE_SIZE,
                item_options=[{'item_id':r['id'], 'item_name':r['name']} for r in available[index*PAGE_SIZE:(index+1)*PAGE_SIZE]],
                nonce=secrets.token_urlsafe(12))
    return view('item_pick', data)


def summary(data):
    data.pop('pending_item', None)
    data['grams'] = sum(r['grams'] for r in data['items'])
    data['nonce'] = secrets.token_urlsafe(12)
    return view('item_summary', data)


def view(stage, data):
    nonce = data['nonce']
    if stage == 'item_pick':
        reply = 'Pilih item yang dibuat.' if data.get('item_options') else 'Tidak ada item aktif yang bisa ditambahkan. Minta admin mendaftarkan barang jadi di Persediaan → Daftar barang.'
        buttons = [[ui.button(r['item_name'][:55], f'item:{nonce}:{r["item_id"]}')] for r in data.get('item_options', [])]
        paging = []
        if data.get('item_page', 0): paging.append(ui.button('Sebelumnya', 'itprev:'+nonce))
        if data.get('item_more'): paging.append(ui.button('Berikutnya', 'itnext:'+nonce))
        if paging: buttons.append(paging)
        if data.get('items'): buttons.append([ui.button('Kembali ke rincian', 'itback:'+nonce)])
    elif stage == 'item_kg':
        reply = (f'Item: {data["pending_item"]["item_name"]}\nBerapa kg produk jadi baik pada input ini? Bukan total berjalan. '
                 'Tanpa pemisah ribuan, contoh 1000,5. Kirim 0 jika tidak ada hasil; jangan masukkan reject.')
        buttons = [[ui.button('Kembali ke rincian', 'itback:'+nonce)]]
    else:
        reply = ('Rincian produksi (belum disimpan)\n' + (shift_ui.label(data)+'\n' if 'start' in data else '')
                 + lines_text(data['items']) + f'\nTotal: {kg_text(data["grams"])} kg')
        buttons = []
        for r in data['items']:
            buttons.append([ui.button('Edit '+r['item_name'][:25], f'itedit:{nonce}:{r["item_id"]}'),
                            ui.button('Hapus '+r['item_name'][:25], f'itdrop:{nonce}:{r["item_id"]}')])
        if len(data['items']) < MAX_LINES: buttons.append([ui.button('Tambah item', 'itadd:'+nonce)])
        if data['items']: buttons.append([ui.button('Selesai', 'itdone:'+nonce)])
    buttons += ui.step_keyboard(data)['inline_keyboard']
    return reply, {'inline_keyboard': buttons}


def enter(c, data):
    """After worker/period selection, don't silently revert a multi draft to scalar."""
    if data.get('multi') or production_items.catalog_required(c):
        data.update(multi=True, items=data.get('items', []))
        if data['items']:
            return 'item_summary', *summary(data)
        return 'item_pick', *page(c, data)
    return None


def _automatic_period(c, sent_at, now):
    if shifts.active(c, sent_at):
        return {**shifts.current(c, sent_at), 'automatic_shift': 'running-v1'}
    end = datetime.fromtimestamp(sent_at, TZ).replace(minute=0, second=0, microsecond=0)
    start = int(end.timestamp()) - 3600
    local = datetime.fromtimestamp(start, TZ)
    production.hour_start(local.date().isoformat(), local.hour, now)
    return {'start': start, 'end': start + 3600}


def handle(c, stage, original, action, text, sent_at, now):
    """Copy-on-validation. A rejected edit never damages the current draft."""
    if stage not in ('item_pick','item_kg','item_summary','confirm') or not original.get('multi'):
        return None
    data = deepcopy(original)
    nonce = data.get('nonce')
    if action:
        if stage == 'confirm' and action == 'itback:'+nonce:
            return 'item_summary', data, *summary(data)
        if stage in ('item_pick','item_kg') and action == 'itback:'+nonce:
            if data['items']: return 'item_summary', data, *summary(data)
            return 'item_pick', data, *page(c, data)
        if stage == 'item_pick' and action in ('itnext:'+nonce,'itprev:'+nonce):
            index = data['item_page'] + (1 if action.startswith('itnext:') else -1)
            return 'item_pick', data, *page(c,data,index)
        if stage == 'item_pick' and action.startswith('item:'+nonce+':'):
            item = next((r for r in data['item_options'] if action==f'item:{nonce}:{r["item_id"]}'), None)
            if item is None: raise production.ProductionError(ui.STALE_BUTTON)
            production_items.validate_lines(c,[{**item,'grams':0}])
            data.update(pending_item=item,nonce=secrets.token_urlsafe(12))
            return 'item_kg', data, *view('item_kg',data)
        if stage == 'item_summary':
            if action == 'itadd:'+nonce:
                if len(data['items']) >= MAX_LINES: raise production.ProductionError('Maksimal 20 item.')
                return 'item_pick', data, *page(c,data)
            for prefix in ('itedit','itdrop'):
                item = next((r for r in data['items'] if action==f'{prefix}:{nonce}:{r["item_id"]}'), None)
                if item:
                    if prefix=='itedit':
                        data.update(pending_item={'item_id':item['item_id'],'item_name':item['item_name']},nonce=secrets.token_urlsafe(12))
                        return 'item_kg', data, *view('item_kg',data)
                    data['items'] = [r for r in data['items'] if r['item_id']!=item['item_id']]
                    return 'item_summary', data, *summary(data)
            if action == 'itdone:'+nonce:
                data['items'] = production_items.validate_lines(c,data['items'])
                data['grams'] = sum(r['grams'] for r in data['items'])
                return 'confirm', data, '', None
        if action.startswith(('item:','itnext:','itprev:','itadd:','itedit:','itdrop:','itdone:','itback:')):
            raise production.ProductionError(ui.STALE_BUTTON)
        return None
    if stage == 'item_kg' and text and not text.startswith('/'):
        grams = production.parse_kg(text)
        line = {**data['pending_item'], 'grams':grams}
        existing = data['items']
        updated = [line if r['item_id']==line['item_id'] else r for r in existing]
        if not any(r['item_id']==line['item_id'] for r in existing): updated.append(line)
        data['items'] = production_items.validate_lines(c,updated)
        if 'start' not in data:
            data.update(**_automatic_period(c,sent_at,now),automatic=True)
        data.setdefault('device',production.device_for_factory(c))
        data.setdefault('first_kg_at',sent_at)
        return 'item_summary', data, *summary(data)
    if stage in ('item_pick','item_summary') and text and not text.startswith('/'):
        return stage, data, *view(stage,data)
    return None


def _history_button(bot, user_id, end_day, offset, expires):
    payload = f'{end_day}:{offset}:{expires}'
    signature=hmac.new(_HISTORY_KEY,f'{bot}:{user_id}:{payload}'.encode(),hashlib.sha256).hexdigest()[:20]
    return 'hist:'+payload+':'+signature


def history_view(c, bot, user_id, now, action=''):
    """Signed navigation, no reads/writes of production draft/session state."""
    day=datetime.fromtimestamp(now,TZ).date()
    end_day=day.strftime('%Y%m%d'); offset=0; expires=int(now)+900
    if action.startswith('hist:'):
        try:
            _,end_day,index,deadline,signature=action.split(':')
            if not index.isdigit() or not deadline.isdigit(): raise ValueError()
            offset=int(index);expires=int(deadline)
            expected=_history_button(bot,user_id,end_day,offset,expires)
            if not hmac.compare_digest(action.encode(),expected.encode()) or not 0<=offset<=100000 or not now<expires<=now+900: raise ValueError()
            day=datetime.strptime(end_day,'%Y%m%d').date()
        except (ValueError,OverflowError):
            raise production.ProductionError(ui.STALE_BUTTON)
    first=(day-timedelta(days=365)).isoformat()
    result=production_items.history(c,first,day.isoformat(),reporter_id=user_id,limit=1,offset=offset)
    reply=f'Laporan saya · {first}–{day.isoformat()}\n'
    if not result['rows']:
        reply+='Belum ada laporan kiriman akun Anda pada halaman ini.'
    else:
        r=result['rows'][0]
        period={**r,'end':r['period_end']}
        if r.get('entry_id') is not None:
            reply += f'Input #{r["entry_id"]}\n'
        reply+=(f'{offset+1} dari {result["total"]}\n{shift_ui.label(period)}\n'
                f'Status: {"Dibatalkan" if r["status"]=="cancelled" else "Tersimpan"} · versi {r["version"]}\n'
                f'Operator: {r["operator_name"] or "Belum tercatat"}\n'
                +(lines_text(r['items']) if r['items'] else 'Item belum tercatat')
                +f'\nTotal produk jadi baik: {kg_text(r["grams"])} kg')
    buttons=[]
    if offset: buttons.append(ui.button('Sebelumnya',_history_button(bot,user_id,end_day,max(0,offset-1),expires)))
    if offset+1<result['total'] and offset<100000:
        buttons.append(ui.button('Berikutnya',_history_button(bot,user_id,end_day,offset+1,expires)))
    rows=[buttons] if buttons else []
    rows.append([ui.button('Menu','nav:menu')])
    return reply, {'inline_keyboard':rows}
