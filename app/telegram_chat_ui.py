"""Small Telegram chat views; no database access, permissions, or network calls."""

DASHBOARD_URL = 'https://suryakita.biz.id/shelly/'
KG_PROMPT = ('Berapa kg pelet jadi baik?\nContoh: 1000,5. Tanpa pemisah ribuan; jangan masukkan reject. '
             'Kirim 0 jika memang tidak ada hasil.\n'
             'Periode otomatis: jam terakhir yang sudah selesai saat angka kg dikirim (WIB). '
             'Tanggal/jam akan ditampilkan sebelum disimpan.')
DATE_PROMPT = 'Tanggal produksinya? Kirim YYYY-MM-DD, atau ketik hari ini / kemarin. Zona waktu WIB.'
CANCELLED = 'Input dibatalkan. Data yang sudah tersimpan tidak dihapus.\nMau melakukan apa berikutnya?'
STALE_BUTTON = 'Tombol kedaluwarsa atau sudah diproses. Lanjutkan draf terbaru, atau mulai input baru jika tidak ada draf.'


def button(text, action):
    return {'text': text, 'callback_data': action}


def menu_keyboard(role, stage='', data=None):
    data = data or {}
    if role == 'operator':
        if stage:
            rows = [[button('Lanjutkan draf', 'nav:resume')]]
            if data.get('nonce'):
                rows.append([button('Batal', 'cancel:' + data['nonce'])])
        else:
            rows = [[button('Input produksi', 'nav:input')],
                    [button('Input laporan terlambat', 'nav:period')]]
        rows.append([button('Laporan saya', 'nav:reports'), button('Bantuan', 'nav:help')])
    elif role == 'owner':
        rows = [[{'text': 'Buka dashboard', 'url': DASHBOARD_URL}],
                [button('Bantuan', 'nav:help'), button('Lihat ID saya', 'nav:id')]]
    else:
        rows = [[button('Lihat ID saya', 'nav:id'), button('Bantuan', 'nav:help')]]
    return {'inline_keyboard': rows}


def step_keyboard(data):
    rows = []
    if data.get('nonce'):
        rows.append([button('Batal', 'cancel:' + data['nonce'])])
    rows.append([button('Menu', 'nav:menu')])
    return {'inline_keyboard': rows}


def welcome(user_id, role, notifications=False, stage=''):
    text = f'Shelly LGP\nID Telegram Anda: {user_id}\n'
    if role == 'operator':
        text += 'Peran: akun pelapor produksi aktif.\n\n'
        text += ('Masih ada draf belum disimpan. Pilih Lanjutkan draf atau Batal. '
                 'Membuka menu tidak menghapus draf.' if stage else
                 'Operator dikenali dari ID Telegram Anda. Pilih Input produksi → item/kg → periksa ringkasan → konfirmasi.\n'
                 'Hubungan akun diatur admin di Produksi → Telegram & akses pelapor.')
    elif role == 'owner':
        status = 'aktif' if notifications else 'dinonaktifkan di Pengaturan'
        text += ('Peran: owner / penerima notifikasi. Bukan akun pelapor produksi.\n'
                 f'Pengiriman notifikasi: {status}.\n'
                 'Buka dashboard untuk monitoring (perlu login website), bukan input Telegram.\n'
                 'Input Telegram memakai akun pelapor terpisah (bukan owner), didaftarkan admin di website: '
                 'Produksi → Telegram & akses pelapor → Akun Telegram pelapor.\n'
                 'Dari akun pelapor itu, kirim /start setelah admin mengaktifkan akses.')
    else:
        text += ('Belum terdaftar sebagai owner atau akun pelapor aktif.\n'
                 'Berikan ID di atas kepada admin untuk diverifikasi dan didaftarkan di website: '
                 'Produksi → Telegram & akses pelapor → Akun Telegram pelapor.\n'
                 'Nama operator saja tidak memberi izin Telegram. '
                 'Setelah admin mengaktifkan akses, kirim /start lagi. Mengirim pesan tidak otomatis memberikan akses.')
    return text + '\n\nKetuk Menu atau ketik / untuk memilih perintah. /bantuan untuk panduan lengkap.'


def draft_prompt(stage, data):
    if stage == 'date':
        return DATE_PROMPT
    if stage == 'hour':
        return f'Tanggal {data["day"]}. Jam MULAI produksi? Kirim 00–23; contoh 14 untuk periode 14:00–15:00 WIB.'
    if stage == 'kg':
        return ('Berapa kg pelet jadi BAIK pada jam tersebut? Tanpa pemisah ribuan. '
                'Contoh 1000 atau 1000,5. Kirim 0 jika memang tidak ada hasil; jangan masukkan reject.')
    return KG_PROMPT
