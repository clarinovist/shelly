# Suryakita · Shelly Energy Monitor

Dashboard energi 3-fasa berbahasa Indonesia untuk meter Shelly (Gen2/Gen3 `em:0` / `emdata:0`), dengan modul produksi, persediaan/gudang, kiosk operator, notifikasi Telegram, dan sensor suhu ESP32.

## Stack

- Python FastAPI + SQLite (WAL), satu worker (collector + rate limiter dalam satu proses)
- Frontend statis HTML/CSS/JS, Chart.js 4.4.8 di-vendor (`app/static/`, lisensi di `CHART-LICENSE.md`)
- Docker Compose, di belakang reverse proxy nginx pada `127.0.0.1:8092`
- Firmware ESP32 untuk sensor suhu Wi-Fi di `firmware/wifi-thermo/`

## Fitur utama

- Polling Shelly Cloud baca-saja; daya, tegangan, arus, PF, frekuensi per fase
- Tren daya, kWh harian, ekspor CSV, tarif tunggal atau LWBP/WBP, anggaran, dan prakiraan bulanan
- Log alarm (offline, daya, tegangan, ketidakseimbangan fase, suhu, anggaran) + Telegram opsional
- Produksi per shift, katalog barang, persediaan, dan aplikasi gudang (PWA)
- Sesi HttpOnly/Secure/SameSite=Strict, CSRF + cek origin, peran terpisah, password scrypt, throttling login, CSP

## Menjalankan secara lokal

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock -r requirements-dev.txt
cp .env.example .env   # isi semua nilai replace-with-...
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8092
```

Buat `ENCRYPTION_KEY` dengan:

```bash
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Password di `.env` hanya untuk bootstrap awal; setelah akun dibuat, ganti lewat **Pengaturan → Ganti kata sandi**. Jaga `ENCRYPTION_KEY` tetap sama agar token Telegram terenkripsi tetap bisa dibaca.

## Test

```bash
.venv/bin/python -m pytest tests -q
```

Harness browser (`tests/*-browser.mjs`, `tests/run-*-browser.py`) memakai `puppeteer-core` (`npm ci`) dan Chrome headless. Suite yang memakai `puppeteer.connect` butuh Chrome dengan `--remote-debugging-port=9223`; path Chrome bisa diatur lewat `CHROME_PATH`.

## CI/CD (GitHub Actions)

- **CI** (`.github/workflows/ci.yml`): setiap push dan PR menjalankan `pip check`, test node, dan full pytest.
- **Deploy** (`.github/workflows/deploy.yml`): setiap push ke `main` menjalankan `scripts/release.py --risk auto` (gate fokus, overlay image, backup, cutover, verifikasi live) bila variabel repo `DEPLOY_ENABLED=true`. Perubahan berisiko tinggi ditolak alat ini: run-nya tetap hijau dengan peringatan **Belum di-deploy**; rilis lewat **Actions → Deploy → Run workflow** dengan mode `strict`, `dry_run` off, dan `confirm_sha` = SHA pendek HEAD.
- Secret di environment `production`: `SSH_PRIVATE_KEY`, `SSH_KNOWN_HOSTS`, `SSH_HOST`. Log rilis hanya menampilkan ringkasan karena repo ini publik.

## Deploy manual

```bash
docker compose up -d --build
```

`compose.yaml` menjalankan container read-only, non-root, tanpa capability, dengan batas memori/CPU/PID. Data SQLite disimpan di `./data` (tidak di-commit). `scripts/release.py` adalah alat rilis via SSH ke VPS; `scripts/backup-r2.sh` + `deploy/shelly-backup-r2.cron` menyalin backup harian ke bucket R2 privat.

## Firmware sensor suhu

Salin `firmware/wifi-thermo/secrets.h.example` menjadi `secrets.h`, isi Wi-Fi dan token perangkat dari website (Suhu → Kelola perangkat ESP32). `secrets.h` diabaikan git. Lihat `firmware/wifi-thermo/README.md` dan `FLASH.md`.

## Yang tidak ada di repo ini

`.env`, `data/`, `private/`, kredensial, backup database, dan dokumen perencanaan/audit internal sengaja tidak disertakan.
