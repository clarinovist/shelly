# wifi-thermo (ESP32 + 2x Autonics TK4S)

Membaca 2 pengontrol TK4S (Modbus RTU, slave 1 dan 2) dan mengirim PV/SV/RUN ke website Shelly
(`/shelly/api/thermo/ingest`) lewat HTTPS. Detail rancangan: `../../THERMO-PLAN.md`.

**Status: lolos kompilasi untuk ESP32-C3, belum diuji di alat.** Hasil: arduino-esp32 3.3.12 + ModbusMaster 2.0.1,
`esp32:esp32:esp32c3`, tanpa peringatan; flash 1,13 MB (86%), RAM 38 KB (11%). Pembentuk JSON (`thermo_payload.h`)
juga dikompilasi di komputer dan outputnya diterima API ingest (`tests/test_firmware_payload.py`). Belum ada uji di
ESP32 asli (Wi-Fi, TLS/NTP, Modbus RS-485). Board dikonfirmasi pengguna: ESP32-C3 (pin RX 20/TX 21 = UART0 C3). Board lain belum dikompilasi.

## Kompilasi
```bash
cp secrets.h.example secrets.h
arduino-cli compile --fqbn esp32:esp32:esp32c3 .
```
Catatan Apple Silicon tanpa Rosetta: `ctags` bawaan arduino-cli adalah x86_64 dan gagal ("bad CPU type"). Sketsa ini
mendefinisikan fungsi sebelum dipakai sehingga tidak butuh prototipe otomatis; gunakan ctags pengganti yang tidak
menghasilkan apa pun atau pasang Rosetta. Jangan memakai universal-ctags apa adanya: prototipe yang dihasilkannya salah.

## Versi satu file (untuk dikirim lewat chat)
`python3 make_single.py` menggabungkan `root_ca.h` dan `thermo_payload.h` ke `dist/wifi-thermo-single/wifi-thermo-single.ino`.
Hanya `secrets.h` yang tetap terpisah. Edit selalu di file sumber, lalu jalankan ulang skripnya.

## Arus heater (CT) — mati secara default
TK4S-B4CR punya masukan CT sendiri; arusnya dibaca dari **input register 0x03EF** (fungsi 04), 0,0-50,0 A, lewat bus RS-485 yang sama.
Setelah CT Autonics terpasang dan dikonfigurasi di unit: ubah `#define ENABLE_HEATER_CT 0` menjadi `1` di sketsa, kompilasi, flash.
Server menampilkan "Arus heater (CT)" di kartu unit hanya bila nilainya ada. **Skala belum terverifikasi** (dugaan: satuan 0,1 A);
bandingkan dengan clamp meter dan sesuaikan `CT_RAW_PER_TENTH_A` bila beda. Pembacaan gagal dikirim `null`, bukan nilai lama.

## Pemakaian
1. Di website: Suhu → Kelola perangkat ESP32 → Daftarkan perangkat. Salin token (hanya tampil sekali).
2. `cp secrets.h.example secrets.h`, isi Wi-Fi, `THERMO_TOKEN`, dan (disarankan) `WEB_PASS`. `secrets.h` diabaikan git.
3. Library Manager: **ModbusMaster** (Doc Walja). Core: arduino-esp32 3.x. Buka `wifi-thermo.ino`.
4. Unggah. Serial monitor 115200: `Kirim ke cloud -> HTTP 204` berarti berhasil.

## Perilaku penting
- Jam ESP32 diselaraskan lewat NTP; sertifikat HTTPS baru diverifikasi setelah jam valid. Tanpa NTP tidak ada pengiriman.
- Sertifikat server diverifikasi terhadap ISRG Root X1 (`root_ca.h`, berlaku sampai 2035-06-04). Tidak ada `setInsecure()`.
- Kode balasan: `204` ok; `401` token ditolak (coba lagi tiap 5 menit); `429` terlalu sering; lainnya coba lagi 30 detik.
- Pembacaan Modbus yang gagal dikirim sebagai `null` + `*_ok:false`; server tidak menyimpan angka lama.
- Cloud hanya menerima data dari ESP32. Tidak ada perintah dari internet ke Modbus.
- Dashboard lokal: ubah SV dan RUN/STOP **dinonaktifkan** bila `WEB_PASS` kosong. Dengan `WEB_PASS`, perilaku sama seperti kode asli (menulis register 0x0000 dan 0x0032).
