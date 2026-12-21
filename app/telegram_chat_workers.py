"""Server-owned Telegram → physical operator identity; no self-selection or role grants."""
from . import production

LINK_HELP = ('Akun Telegram Anda belum terhubung ke operator produksi aktif. '
             'Minta admin hubungkan ID Telegram Anda di website: '
             'Produksi → Telegram & akses pelapor → Akun Telegram pelapor → Operator produksi tetap. '
             'Nama operator disiapkan di Produksi → Daftar operator produksi. '
             'Setelah diperbarui, /batal lalu Input produksi lagi.')
RESTART = 'Identitas operator pada draf tidak sesuai akun saat ini. /batal lalu Input produksi untuk mulai ulang.'


def selection(data):
    return {key: data[key] for key in ('operator_id', 'operator_name') if key in data}


def linked(c, user_id):
    row = c.execute('''SELECT w.id,w.name FROM production_reporter_workers l
                       JOIN production_workers w ON w.id=l.operator_id
                       WHERE l.telegram_id=? AND w.active=1 AND w.deleted_at IS NULL''', (user_id,)).fetchone()
    if not row:
        raise production.ProductionError(LINK_HELP)
    return {'operator_id': row['id'], 'operator_name': row['name']}


def validate(c, data):
    worker_id = data.get('operator_id')
    if isinstance(worker_id, bool) or not isinstance(worker_id, int):
        raise production.ProductionError(RESTART)
    row = c.execute('SELECT name,active,deleted_at FROM production_workers WHERE id=?', (worker_id,)).fetchone()
    if not row or not row['active'] or row['deleted_at'] is not None:
        raise production.ProductionError(LINK_HELP)
    if row['name'] != data.get('operator_name'):
        raise production.ProductionError('Nama operator berubah sejak draf dibuat. /batal lalu Input produksi untuk mulai ulang.')
    return row


def validate_binding(c, user_id, data):
    identity = linked(c, user_id)
    if selection(data) != identity:
        raise production.ProductionError(RESTART)
    validate(c, data)
