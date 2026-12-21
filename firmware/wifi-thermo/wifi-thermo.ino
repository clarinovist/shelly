/*
  wifi-thermo.ino
  Dua pengontrol Autonics TK4S (Modbus RTU / RS-485) -> ESP32 -> dashboard lokal
  + kirim data ke website Shelly lewat HTTPS POST (tanpa MQTT, tanpa perintah dari cloud).

  Library (Library Manager): ModbusMaster (Doc Walja)
  Board: ESP32 (arduino-esp32 core 3.x). Salin secrets.h.example -> secrets.h dan isi.

  Alur: tiap 10 detik POST JSON ke INGEST_URL dengan header "Authorization: Bearer <token>".
  Sertifikat server diverifikasi terhadap ISRG Root X1 (root_ca.h). Verifikasi sertifikat
  butuh jam yang benar, jadi ESP32 menyelaraskan waktu lewat NTP sebelum mengirim.
  Cloud hanya MENERIMA data; tidak ada jalur untuk menulis register dari internet.
*/

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <WebServer.h>
#include <ModbusMaster.h>
#include <time.h>

#if !__has_include("secrets.h")
#error "secrets.h tidak ditemukan: salin secrets.h.example menjadi secrets.h (satu folder dengan sketsa ini), lalu isi token dan Wi-Fi."
#endif
#include "secrets.h"
#include "root_ca.h"
#include "thermo_payload.h"

// ======================= KONFIGURASI =======================
const char* INGEST_URL = "https://suryakita.biz.id/shelly/api/thermo/ingest";
const unsigned long POST_INTERVAL_MS = 10000;      // server menolak < 2 detik
const unsigned long HTTP_TIMEOUT_MS = 8000;
const unsigned long RETRY_DEFAULT_MS = 30000;
const unsigned long RETRY_TOKEN_REJECTED_MS = 300000;  // server membatasi token salah berulang
const unsigned long RETRY_RATE_LIMITED_MS = 30000;
const time_t MIN_VALID_EPOCH = 1700000000;          // jam di bawah ini dianggap belum sinkron

// Modbus / RS-485 (Khurslabs: RX 20, TX 21)
const int RS485_RX = 20;
const int RS485_TX = 21;
const int SUHU_MIN = 0;
const int SUHU_MAX = 350;
const unsigned long READ_INTERVAL_MS = 1500;

// Arus heater dari masukan CT TK4S (input register 0x03EF, fungsi 04, 0,0-50,0 A). Isi 1 setelah CT terpasang.
// Skala (CT_RAW_PER_TENTH_A) BELUM diverifikasi: bandingkan dengan clamp meter lalu sesuaikan.
#ifndef ENABLE_HEATER_CT
#define ENABLE_HEATER_CT 0
#endif
const uint16_t HEATER_CT_REGISTER = 0x03EF;
const int CT_RAW_PER_TENTH_A = 1;     // 1 = nilai mentah dalam satuan 0,1 A (dugaan dari manual: 0-500 = 0,0-50,0 A)
// ===========================================================

struct Unit {
  ModbusMaster node;
  int pv = 0, sv = 0, run = 0;
  bool pvOk = false, svOk = false, runOk = false;
  int ctRaw = 0;
  bool ctOk = false;
};

Unit units[2];
WebServer server(80);

bool cloudOk = false;
int lastHttpCode = 0;
unsigned long lastReadTime = 0;
unsigned long nextPostAt = 0;
unsigned long lastWifiTry = 0;
unsigned long lastNtpTry = 0;

bool waktuValid() { return time(nullptr) > MIN_VALID_EPOCH; }
bool tulisDiizinkan() { return strlen(WEB_PASS) > 0; }

// ---------------------- Modbus ----------------------
void bacaUnit(Unit& u) {
  u.pvOk = (u.node.readInputRegisters(0x03E8, 1) == u.node.ku8MBSuccess);
  if (u.pvOk) u.pv = (int)(int16_t)u.node.getResponseBuffer(0);
  delay(10);

  u.svOk = (u.node.readHoldingRegisters(0x0000, 1) == u.node.ku8MBSuccess);
  if (u.svOk) u.sv = (int)(int16_t)u.node.getResponseBuffer(0);
  delay(10);

  u.runOk = (u.node.readHoldingRegisters(0x0032, 1) == u.node.ku8MBSuccess);
  if (u.runOk) u.run = (int)u.node.getResponseBuffer(0);
  delay(10);

#if ENABLE_HEATER_CT
  u.ctOk = (u.node.readInputRegisters(HEATER_CT_REGISTER, 1) == u.node.ku8MBSuccess);
  if (u.ctOk) u.ctRaw = (int)u.node.getResponseBuffer(0);
  delay(10);
#endif
}

// Hanya dipanggil dari dashboard lokal yang sudah login. unit = 1 atau 2.
bool terapkanPerintah(int unit, const String& kind, int value) {
  if (unit < 1 || unit > 2) return false;
  Unit& u = units[unit - 1];
  uint16_t reg;
  if (kind == "sv") {
    if (value < SUHU_MIN || value > SUHU_MAX) return false;
    reg = 0x0000;
  } else if (kind == "run") {
    if (value != 0 && value != 1) return false;   // 0 = RUN, 1 = STOP
    reg = 0x0032;
  } else {
    return false;
  }
  bool sukses = (u.node.writeSingleRegister(reg, (uint16_t)value) == u.node.ku8MBSuccess);
  if (sukses) {
    if (kind == "sv") { u.sv = value; u.svOk = true; }
    else { u.run = value; u.runOk = true; }
  }
  Serial.printf("Tulis unit %d %s=%d -> %s\n", unit, kind.c_str(), value, sukses ? "OK" : "GAGAL");
  return sukses;
}

// ---------------------- Cloud (HTTPS POST) ----------------------
int bangunPayload(char* buf, size_t cap) {
  UnitReading readings[2];
  for (int i = 0; i < 2; i++) {
    readings[i] = {i + 1, units[i].pv, units[i].sv, units[i].run, units[i].pvOk, units[i].svOk, units[i].runOk};
#if ENABLE_HEATER_CT
    readings[i].ctEnabled = true;
    readings[i].ctOk = units[i].ctOk;
    readings[i].ctTenthsA = units[i].ctRaw / CT_RAW_PER_TENTH_A;
#endif
  }
  return (int)buildPayload(buf, cap, readings, 2, WiFi.RSSI(), millis() / 1000UL);
}

unsigned long jedaSetelahKode(int code) {
  if (code == 204) return POST_INTERVAL_MS;
  if (code == 401) return RETRY_TOKEN_REJECTED_MS;
  if (code == 429) return RETRY_RATE_LIMITED_MS;
  return RETRY_DEFAULT_MS;
}

void kirimKeCloud() {
  if (WiFi.status() != WL_CONNECTED || !waktuValid()) return;
  if ((long)(millis() - nextPostAt) < 0) return;

  char body[400];
  if (bangunPayload(body, sizeof(body)) == 0) { Serial.println("Payload terlalu besar"); nextPostAt = millis() + RETRY_DEFAULT_MS; return; }

  WiFiClientSecure client;
  client.setCACert(ROOT_CA_ISRG_X1);       // verifikasi sertifikat server (tanpa setInsecure)
  HTTPClient http;
  http.setReuse(false);
  http.setTimeout(HTTP_TIMEOUT_MS);
  int code = -1;
  if (http.begin(client, INGEST_URL)) {
    http.addHeader("Content-Type", "application/json");
    http.addHeader("Authorization", String("Bearer ") + THERMO_TOKEN);
    code = http.POST((uint8_t*)body, strlen(body));
    http.end();
  }
  lastHttpCode = code;
  cloudOk = (code == 204);
  nextPostAt = millis() + jedaSetelahKode(code);
  Serial.printf("Kirim ke cloud -> HTTP %d\n", code);
}

// ---------------------- Web (lokal) ----------------------
bool cekLogin() {
  if (!tulisDiizinkan()) return true;     // tanpa password: hanya baca (lihat handleUpdateParam)
  if (!server.authenticate(WEB_USER, WEB_PASS)) {
    server.requestAuthentication();
    return false;
  }
  return true;
}

const char PAGE[] PROGMEM = R"rawliteral(<!DOCTYPE html><html><head><meta charset='UTF-8'>
<meta name='viewport' content='width=device-width, initial-scale=1.0'>
<title>Dual TK4S Control</title><style>
body{font-family:sans-serif;background:#0f1115;color:#f0f2f5;margin:0;padding:15px;}
.grid{display:grid;grid-template-columns:1fr;gap:15px;max-width:820px;margin:auto;}
@media(min-width:620px){.grid{grid-template-columns:1fr 1fr;}}
.card{background:#181b22;border-radius:12px;padding:16px;}
.badge{padding:4px;border-radius:5px;font-size:11px;font-weight:bold;text-align:center;margin-bottom:12px;}
.ok{background:#1b5e20;color:#a5d6a7;} .err{background:#b71c1c;color:#ffcdd2;}
.pvbox{background:#101318;padding:12px;border-radius:8px;margin-bottom:12px;display:flex;justify-content:space-between;align-items:center;border-left:4px solid #00e676;}
.pvnum{font-size:42px;font-weight:bold;color:#00e676;}
.svnum{font-size:22px;font-weight:bold;color:#ffeb3b;}
.row{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;}
input{width:75px;padding:7px;font-size:15px;text-align:center;background:#101318;border:1px solid #3e4656;color:#fff;border-radius:6px;}
.btn{padding:8px;font-size:12px;font-weight:bold;border:none;border-radius:6px;cursor:pointer;}
.save{background:#1976d2;color:#fff;} .run{background:#2e7d32;color:#fff;width:48%;} .stop{background:#c62828;color:#fff;width:48%;}
.active{outline:2px solid #fff;}
.foot{text-align:center;font-size:12px;color:#8a93a3;margin-top:14px;}
</style></head><body>
<h2 style='text-align:center;color:#90caf9;'>MONITORING DUAL AUTONICS TK4S</h2>
<div class='grid'>
<div class='card'><h3>UNIT 1 (ID: 1)</h3><div id='b1' class='badge ok'>MEMUAT...</div>
<div class='pvbox'><div><small>SUHU AKTUAL</small><div class='pvnum'><span id='p1'>--</span>&deg;C</div></div>
<div style='text-align:right;'><small>TARGET (SV)</small><div class='svnum'><span id='s1'>--</span>&deg;C</div></div></div>
<form action='/update' method='POST' class='row'><span>Ubah SV:</span><div><input type='number' name='sv1' id='in1' min='0' max='350' required><button type='submit' class='btn save'>Set</button></div></form>
<form action='/update' method='POST' style='display:flex;justify-content:space-between;'><button type='submit' name='run1' value='0' id='r1' class='btn run'>RUN</button><button type='submit' name='run1' value='1' id='st1' class='btn stop'>STOP</button></form></div>
<div class='card'><h3>UNIT 2 (ID: 2)</h3><div id='b2' class='badge ok'>MEMUAT...</div>
<div class='pvbox'><div><small>SUHU AKTUAL</small><div class='pvnum'><span id='p2'>--</span>&deg;C</div></div>
<div style='text-align:right;'><small>TARGET (SV)</small><div class='svnum'><span id='s2'>--</span>&deg;C</div></div></div>
<form action='/update' method='POST' class='row'><span>Ubah SV:</span><div><input type='number' name='sv2' id='in2' min='0' max='350' required><button type='submit' class='btn save'>Set</button></div></form>
<form action='/update' method='POST' style='display:flex;justify-content:space-between;'><button type='submit' name='run2' value='0' id='r2' class='btn run'>RUN</button><button type='submit' name='run2' value='1' id='st2' class='btn stop'>STOP</button></form></div>
</div>
<div class='foot'>Cloud: <span id='mq'>--</span> | Wi-Fi: <span id='rs'>--</span> dBm | Arus: <span id='ar'>--</span> A</div>
<script>
function poll(){fetch('/status').then(r=>r.json()).then(d=>{
document.getElementById('p1').innerText=d.pv1; document.getElementById('s1').innerText=d.sv1;
document.getElementById('p2').innerText=d.pv2; document.getElementById('s2').innerText=d.sv2;
if(!document.getElementById('in1').value) document.getElementById('in1').placeholder=d.sv1;
if(!document.getElementById('in2').value) document.getElementById('in2').placeholder=d.sv2;
document.getElementById('b1').className=d.ok1?'badge ok':'badge err'; document.getElementById('b1').innerText=d.ok1?'TERHUBUNG (ID: 1)':'TIMEOUT (ID: 1)';
document.getElementById('b2').className=d.ok2?'badge ok':'badge err'; document.getElementById('b2').innerText=d.ok2?'TERHUBUNG (ID: 2)':'TIMEOUT (ID: 2)';
document.getElementById('r1').className=d.run1===0?'btn run active':'btn run'; document.getElementById('st1').className=d.run1===1?'btn stop active':'btn stop';
document.getElementById('r2').className=d.run2===0?'btn run active':'btn run'; document.getElementById('st2').className=d.run2===1?'btn stop active':'btn stop';
document.getElementById('mq').innerText=d.cloud?'terkirim':'belum/gagal';
document.querySelectorAll('form[action="/update"]').forEach(f=>{f.style.display=d.write?'':'none';});document.getElementById('rs').innerText=d.rssi; document.getElementById('ar').innerText=d.arus.toFixed(2);
}).catch(()=>{});}
setInterval(poll,2000); poll();
</script></body></html>)rawliteral";

void handleRoot() {
  if (!cekLogin()) return;
  server.send_P(200, "text/html", PAGE);
}

// Jumlah arus heater kedua unit untuk dashboard lokal (0 bila CT dimatikan atau gagal dibaca).
float totalArus() {
#if ENABLE_HEATER_CT
  float total = 0;
  for (int i = 0; i < 2; i++) if (units[i].ctOk) total += (units[i].ctRaw / CT_RAW_PER_TENTH_A) / 10.0f;
  return total;
#else
  return 0.0f;
#endif
}

void handleGetStatus() {
  if (!cekLogin()) return;
  char buf[400];
  snprintf(buf, sizeof(buf),
    "{\"pv1\":%d,\"sv1\":%d,\"run1\":%d,\"ok1\":%s,"
    "\"pv2\":%d,\"sv2\":%d,\"run2\":%d,\"ok2\":%s,"
    "\"arus\":%.1f,\"rssi\":%d,\"cloud\":%s,\"write\":%s,\"uptime\":%lu}",
    units[0].pv, units[0].sv, units[0].run, units[0].pvOk ? "true" : "false",
    units[1].pv, units[1].sv, units[1].run, units[1].pvOk ? "true" : "false",
    totalArus(), WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0, cloudOk ? "true" : "false",
    tulisDiizinkan() ? "true" : "false", millis() / 1000UL);
  server.send(200, "application/json", buf);
}

void handleUpdateParam() {
  if (!tulisDiizinkan()) { server.send(403, "text/plain", "Isi WEB_PASS di secrets.h untuk mengaktifkan perubahan SV/RUN."); return; }
  if (!cekLogin()) return;
  if (server.method() != HTTP_POST) { server.send(405, "text/plain", "Gunakan POST"); return; }

  if (server.hasArg("sv1"))  terapkanPerintah(1, "sv",  server.arg("sv1").toInt());
  if (server.hasArg("run1")) terapkanPerintah(1, "run", server.arg("run1").toInt());
  if (server.hasArg("sv2"))  terapkanPerintah(2, "sv",  server.arg("sv2").toInt());
  if (server.hasArg("run2")) terapkanPerintah(2, "run", server.arg("run2").toInt());

  server.sendHeader("Location", "/");
  server.send(303);
}

// ---------------------- Wi-Fi & waktu ----------------------
void wifiMulai() {
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  if (strlen(WIFI_SSID)) WiFi.begin(WIFI_SSID, WIFI_PASS);
  else WiFi.begin();
}

void wifiJaga() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - lastWifiTry < 10000) return;
  lastWifiTry = millis();
  Serial.println("Wi-Fi putus, mencoba sambung ulang...");
  WiFi.disconnect();
  wifiMulai();
}

void waktuJaga() {
  if (WiFi.status() != WL_CONNECTED || waktuValid()) return;
  if (lastNtpTry != 0 && millis() - lastNtpTry < 30000) return;
  lastNtpTry = millis();
  configTime(0, 0, "pool.ntp.org", "time.google.com");   // UTC; server memakai waktunya sendiri
  Serial.println("Menyelaraskan waktu (NTP)...");
}

// ---------------------- Setup / Loop ----------------------
void setup() {
  Serial.begin(115200);
  delay(500);

  Serial1.begin(9600, SERIAL_8N2, RS485_RX, RS485_TX);
  units[0].node.begin(1, Serial1);
  units[1].node.begin(2, Serial1);

  wifiMulai();
  Serial.print("Menghubungkan Wi-Fi");
  for (int i = 0; i < 20 && WiFi.status() != WL_CONNECTED; i++) {
    delay(500);
    Serial.print(".");
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("\nWi-Fi OK, dashboard: http://");
    Serial.println(WiFi.localIP());
  } else {
    Serial.println("\nWi-Fi belum tersambung, akan dicoba ulang otomatis. Modbus tetap berjalan.");
  }
  if (!tulisDiizinkan()) Serial.println("WEB_PASS kosong: dashboard lokal hanya-baca.");

  server.on("/", handleRoot);
  server.on("/status", handleGetStatus);
  server.on("/update", handleUpdateParam);
  server.begin();
}

void loop() {
  wifiJaga();
  waktuJaga();
  server.handleClient();

  if (millis() - lastReadTime >= READ_INTERVAL_MS) {
    lastReadTime = millis();
    bacaUnit(units[0]);
    bacaUnit(units[1]);
  }

  kirimKeCloud();
}
