"""Operational-only shift labels/selection; no analytics or role changes."""
import secrets
import time
from datetime import datetime

from . import production, production_shifts as shifts, telegram_chat_ui as ui
from .energy import TZ

KG_PROMPT = ('Berapa kg TAMBAHAN pelet jadi baik untuk shift ini? Bukan total berjalan. Boleh beberapa input dalam satu shift; semuanya dijumlahkan.\nContoh: 1000,5. Tanpa pemisah ribuan; jangan masukkan reject. '
             'Kirim 0 jika memang tidak ada hasil.\nPeriode otomatis: shift yang berjalan saat angka kg dikirim (WIB). '
             'Hasil shift berjalan bersifat sementara. Tanggal/shift ditampilkan untuk konfirmasi; Ubah periode untuk laporan shift sebelumnya.')
MANUAL_KG_PROMPT = ('Berapa kg TAMBAHAN pelet jadi baik pada shift terpilih? Bukan total berjalan.\nContoh: 1000,5. Tanpa pemisah ribuan; '
                    'jangan masukkan reject. Kirim 0 jika memang tidak ada hasil.')
HELP = ('Laporan produksi per shift. Pilih Input produksi → tambahan kg produk jadi baik → konfirmasi. Boleh beberapa input pada shift yang sama; rekap menjumlahkan input aktif, bukan total berjalan. Operator dikenali dari ID Telegram.\n'
        'Periode otomatis adalah shift yang berjalan saat pesan kg dikirim, berdasarkan Pengaturan shift di website. Hasilnya sementara sampai shift selesai. '
        'Tanggal mengikuti awal shift. Periksa tanggal dan jam lengkap; gunakan /periode atau Ubah periode untuk laporan terlambat. '
        'Kirim angka tanpa pemisah ribuan, contoh 1000 atau 1000,5; 0 jika memang tidak ada hasil. Jangan masukkan reject.\n'
        '/batal membatalkan draf. Koreksi laporan tersimpan melalui admin. Nama belum tersedia? '
        'Admin mengatur Produksi → Daftar operator produksi. Hubungkan ID Telegram ke Operator produksi tetap di Telegram & akses pelapor.')


def label(data):
    start=datetime.fromtimestamp(data['start'],TZ)
    end=datetime.fromtimestamp(data.get('end',data['start']+3600),TZ)
    period=f'{start:%Y-%m-%d %H:%M}–{end:%H:%M} WIB'
    if start.date()!=end.date():period=f'{start:%Y-%m-%d %H:%M}–{end:%Y-%m-%d %H:%M} WIB'
    if data.get('schedule_id'):
        period=f'Shift {data["shift_number"]} · {(data["end"]-data["start"])//3600} jam\n'+period
    return period


def progress(data, now=None):
    now = time.time() if now is None else now
    if data.get('schedule_id') and data['start'] <= now < data['end']:
        return 'Shift berjalan · hasil sementara sampai shift selesai.'
    return ''


def view(data, now=None):
    rows=[[ui.button(label(p).replace('\n',' · ') + (' · berjalan' if progress(p, now) else ''),f'shift:{data["nonce"]}:{p["schedule_id"]}:{p["shift_number"]}')]
          for p in data['shift_options']]
    if data.get('legacy_hours'):
        rows.append([ui.button('Jam lama sebelum jadwal shift', 'legacyhours:'+data['nonce'])])
    rows+=ui.step_keyboard(data)['inline_keyboard']
    return f'Tanggal awal shift {data["day"]}. Pilih shift berjalan atau yang sudah selesai:',{'inline_keyboard':rows}


def prepare(c,data,day,now):
    options=[p for p in shifts.periods(c,day) if p['start']<=now]
    first=c.execute('SELECT MIN(effective_start) FROM production_shift_schedules').fetchone()[0]
    legacy_hours=first is not None and shifts.midnight(day)+3600 <= min(first,now)
    if not options and not legacy_hours:
        raise production.ProductionError('Belum ada shift yang dimulai pada tanggal ini. Periksa tanggal awal shift dan jadwal; jangan pindahkan hasil ke periode lain.')
    data.update(day=day,shift_options=options,legacy_hours=legacy_hours,nonce=secrets.token_urlsafe(12))
    return view(data, now)


def choose(c,data,action,now):
    p=next((p for p in data['shift_options'] if action==f'shift:{data["nonce"]}:{p["schedule_id"]}:{p["shift_number"]}'),None)
    if not p:raise production.ProductionError(ui.STALE_BUTTON)
    current=shifts.resolve(c,p['day'],p['shift_number'],p['schedule_id'],now,allow_running=True)
    if current!=p:raise production.ProductionError('Jadwal berubah. /periode untuk memilih ulang.')
    return current
