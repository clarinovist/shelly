#!/bin/bash
# Salin backup harian SQLite Shelly ke bucket R2 privat. Dijalankan cron root di VPS:
# lihat deploy/shelly-backup-r2.cron. Pemulihan: bagian "Backup R2" di DEPLOYMENT.md.
# Backup lama di R2 hanya dihapus setelah unggahan hari ini terverifikasi.
set -euo pipefail
umask 077

SOURCE_DIR="${SOURCE_DIR:-/opt/shelly/data/backups}"
DEST="${DEST:-r2:shelly-cadangan/harian}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
LOCK="${LOCK:-/run/shelly-backup-r2.lock}"
# Token R2 tidak perlu izin membuat bucket pada setiap unggahan.
RCLONE=(rclone --s3-no-check-bucket --retries 5 --contimeout 30s --timeout 5m)

log() { echo "$(date '+%F %T') $*"; }
fail() { log "ERROR $*"; exit 1; }

exec 9>"$LOCK"
flock -n 9 || fail "backup lain masih berjalan"

day="$(TZ=Asia/Jakarta date +%F)"
source_file="$SOURCE_DIR/shelly-$day.sqlite3"
[ -s "$source_file" ] || fail "backup hari ini tidak ada: $source_file"

work="$(mktemp -d /var/tmp/shelly-r2.XXXXXX)"
trap 'rm -rf "$work"' EXIT

# immutable=1: membaca tanpa meninggalkan berkas -wal/-shm di samping backup.
python3 -I - "$source_file" <<'PY' || fail "integritas backup tidak lolos"
import sqlite3, sys
from urllib.parse import quote
c = sqlite3.connect(f"file:{quote(sys.argv[1])}?mode=ro&immutable=1", uri=True)
assert c.execute("PRAGMA quick_check").fetchone()[0] == "ok"
assert not c.execute("PRAGMA foreign_key_check").fetchall()
assert c.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
PY

name="shelly-$day.sqlite3.zst"
nice -n 15 zstd -q -10 "$source_file" -o "$work/$name"
zstd -q -t "$work/$name"
"${RCLONE[@]}" copyto "$work/$name" "$DEST/$name" || fail "unggah gagal"
# --download membandingkan isi sebenarnya, bukan hanya ukuran.
"${RCLONE[@]}" check "$work" "$DEST" --one-way --download --include "$name" 2>"$work/check.log" \
  || { tail -3 "$work/check.log"; fail "verifikasi isi gagal"; }

"${RCLONE[@]}" delete "$DEST" --min-age "${RETENTION_DAYS}d" --include 'shelly-????-??-??.sqlite3.zst' \
  || fail "unggahan baru aman, tetapi pembersihan backup lama gagal"
count="$("${RCLONE[@]}" lsf "$DEST" --include 'shelly-*.sqlite3.zst' | wc -l)"
log "OK $name $(stat -c%s "$work/$name") byte; tersimpan $count backup"
