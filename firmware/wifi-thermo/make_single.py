#!/usr/bin/env python3
"""Gabungkan wifi-thermo.ino + root_ca.h + thermo_payload.h menjadi satu sketsa (secrets.h tetap terpisah).

Hasil: dist/wifi-thermo-single/wifi-thermo-single.ino. Sumber kebenaran tetap file terpisah (agar JSON bisa diuji).
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "dist" / "wifi-thermo-single"
BANNER = """// FILE GABUNGAN: dibuat otomatis dari wifi-thermo.ino + root_ca.h + thermo_payload.h (make_single.py).
// Jangan diedit di sini; ubah file sumbernya. Yang tetap terpisah hanya secrets.h (salin dari secrets.h.example).
"""


def body(name):
    return "\n".join(line for line in (HERE / name).read_text().splitlines() if line.strip() != "#pragma once")


def build():
    sketch = (HERE / "wifi-thermo.ino").read_text()
    for header in ("root_ca.h", "thermo_payload.h"):
        include = f'#include "{header}"'
        if sketch.count(include) != 1:
            raise SystemExit(f"{include} harus muncul tepat sekali di wifi-thermo.ino")
        sketch = sketch.replace(include, f"// ---- {header} (digabung) ----\n{body(header)}\n// ---- akhir {header} ----")
    return BANNER + sketch


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "wifi-thermo-single.ino").write_text(build())
    (OUT / "secrets.h.example").write_text((HERE / "secrets.h.example").read_text())
    (OUT / "BACA-DULU.txt").write_text(
        "Isi folder ini harus tetap satu folder bernama wifi-thermo-single:\n"
        "  wifi-thermo-single.ino\n  secrets.h   <- salin dari secrets.h.example, lalu isi token dan Wi-Fi\n\n"
        "Arduino IDE: buka wifi-thermo-single.ino, board ESP32C3 Dev Module (arduino-esp32 3.x),\n"
        "pasang library ModbusMaster (Library Manager), lalu Upload.\n"
        "WEB_PASS dibiarkan kosong untuk uji pertama: dashboard lokal hanya-baca, tidak menulis register Modbus.\n")
    print(OUT)


if __name__ == "__main__":
    main()
