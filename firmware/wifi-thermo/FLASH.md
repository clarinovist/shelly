# Memasang firmware ke ESP32-C3 (lewat USB)

Alat bantu: `esptool` bawaan arduino-cli (sudah ada di Mac ini, arm64). Folder `build/` berisi hasil kompilasi.
Semua perintah dijalankan dari folder ini (`firmware/wifi-thermo`).

```bash
E=~/Library/Arduino15/packages/esp32/tools/esptool_py/5.3.1/esptool
```

## 0. Sebelum berangkat
- `secrets.h` sudah berisi token. Kalau jaringan lokasi berbeda dari Wi-Fi yang tersimpan di ESP32, isi `WIFI_SSID`/`WIFI_PASS`
  lalu kompilasi ulang (lihat README, bagian Kompilasi).
- Siapkan kabel USB data (bukan kabel charge-only) dan catat nama port setelah dicolok:
```bash
ls /dev/cu.*
```
  Biasanya `/dev/cu.usbmodem…` (USB bawaan C3) atau `/dev/cu.usbserial…`/`wchusbserial…` (jembatan UART). Pakai nama itu sebagai `PORT`.
- Matikan/lepas dulu sambungan RS-485 dari pengontrol bila ragu. Flashing tidak menulis ke pengontrol.

## 1. Pastikan chip dan ukuran flash (hanya membaca)
```bash
PORT=/dev/cu.usbmodemXXXX
$E --chip esp32c3 --port $PORT flash-id
```
Harus tertulis `ESP32-C3` dan `Detected flash size: 4MB` (atau lebih besar). Jika bukan C3, **berhenti**; firmware ini dikompilasi untuk C3.
Jika gagal tersambung: tahan tombol BOOT, tekan RESET (atau cabut-colok USB sambil menahan BOOT), lalu ulangi.

## 2. Cadangkan firmware lama (wajib, untuk kembali ke semula)
```bash
mkdir -p ~/Documents/thermo-backup
$E --chip esp32c3 --port $PORT read-flash 0 ALL ~/Documents/thermo-backup/esp32c3-original-$(date +%Y%m%d).bin
```
Isinya seluruh flash, **termasuk password Wi-Fi yang tersimpan**. Simpan pribadi, jangan dibagikan atau di-commit.

## 3. Cek tabel partisi sama dengan yang lama (agar Wi-Fi tersimpan tidak terhapus)
```bash
$E --chip esp32c3 --port $PORT read-flash 0x8000 0xC00 /tmp/pt-live.bin
cmp /tmp/pt-live.bin build/wifi-thermo.ino.partitions.bin && echo "partisi sama"
```
- **"partisi sama"** → lanjut langkah 4a (hanya mengganti aplikasi; Wi-Fi tersimpan tetap ada).
- **berbeda** → pakai langkah 4b dan **isi Wi-Fi di `secrets.h`** terlebih dulu, karena 4b menghapus Wi-Fi tersimpan.

## 4a. Flash aplikasi saja (disarankan)
```bash
$E --chip esp32c3 --port $PORT write-flash 0x10000 build/wifi-thermo.ino.bin
```

## 4b. Flash penuh (hanya bila partisi berbeda)
```bash
$E --chip esp32c3 --port $PORT write-flash 0x0 build/wifi-thermo.ino.merged.bin
```

## 5. Jalankan dan lihat log
Cabut-colok USB (atau tekan RESET), lalu:
```bash
arduino-cli monitor -p $PORT -c baudrate=115200
```
Yang diharapkan, berurutan:
1. `Wi-Fi OK, dashboard: http://192.168.x.x`
2. `WEB_PASS kosong: dashboard lokal hanya-baca.`
3. `Menyelaraskan waktu (NTP)...`
4. `Kirim ke cloud -> HTTP 204` berulang tiap ±10 detik.

Arti kode lain: `-1` koneksi/TLS gagal (cek internet atau jam NTP); `401` token ditolak (token salah atau sudah diganti,
dicoba lagi tiap 5 menit); `422` payload ditolak; `429` terlalu sering.

## 6. Cek di website
Buka `suryakita.biz.id/shelly/` → **Suhu**. Kartu Unit 1 dan Unit 2 harus menampilkan angka dan badge **Terhubung**.
Bandingkan PV dan SV dengan layar fisik pengontrol. Jika kartu menulis "Gagal membaca pengontrol", periksa kabel RS-485
(A/B), ID unit (1 dan 2), dan pengaturan 9600 baud 8N2 di pengontrol.

## Kembali ke firmware lama
```bash
$E --chip esp32c3 --port $PORT write-flash 0x0 ~/Documents/thermo-backup/esp32c3-original-YYYYMMDD.bin
```
