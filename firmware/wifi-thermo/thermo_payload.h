// Pembentuk JSON untuk POST /shelly/api/thermo/ingest. Tanpa dependensi Arduino,
// sehingga bisa diuji di komputer (tests/firmware/payload_check.cpp).
#pragma once
#include <stddef.h>
#include <stdio.h>

struct UnitReading {
  int id;            // 1 atau 2 (slave Modbus)
  int pv, sv, run;   // run: 0 = RUN, 1 = STOP
  bool pvOk, svOk, runOk;
  // Arus heater dari masukan CT TK4S (register 0x03EF). Hanya dikirim bila ctEnabled.
  bool ctEnabled = false;
  bool ctOk = false;
  int ctTenthsA = 0;  // 0,1 A per satuan; skala perlu diverifikasi dengan clamp meter
};

static inline int appendCurrent(char* out, size_t cap, const UnitReading& u) {
  if (!u.ctEnabled) { out[0] = '\0'; return 0; }
  if (!u.ctOk) return snprintf(out, cap, ",\"current_a\":null,\"current_ok\":false");
  return snprintf(out, cap, ",\"current_a\":%d.%d,\"current_ok\":true", u.ctTenthsA / 10, u.ctTenthsA % 10);
}

static inline int appendNumber(char* out, size_t cap, bool ok, int value) {
  return ok ? snprintf(out, cap, "%d", value) : snprintf(out, cap, "null");
}

// Mengembalikan panjang JSON, atau 0 jika buffer tidak cukup.
static inline size_t buildPayload(char* buf, size_t cap, const UnitReading* units, size_t count,
                                  int rssi, unsigned long uptimeSeconds) {
  size_t len = 0;
  int n = snprintf(buf, cap, "{\"units\":[");
  if (n < 0 || (size_t)n >= cap) return 0;
  len = (size_t)n;
  for (size_t i = 0; i < count; i++) {
    char pv[12], sv[12], run[12], ct[64];
    appendNumber(pv, sizeof(pv), units[i].pvOk, units[i].pv);
    appendNumber(sv, sizeof(sv), units[i].svOk, units[i].sv);
    appendNumber(run, sizeof(run), units[i].runOk, units[i].run);
    appendCurrent(ct, sizeof(ct), units[i]);
    n = snprintf(buf + len, cap - len,
                 "%s{\"id\":%d,\"pv\":%s,\"sv\":%s,\"run\":%s,\"pv_ok\":%s,\"sv_ok\":%s,\"run_ok\":%s%s}",
                 i ? "," : "", units[i].id, pv, sv, run,
                 units[i].pvOk ? "true" : "false", units[i].svOk ? "true" : "false",
                 units[i].runOk ? "true" : "false", ct);
    if (n < 0 || (size_t)n >= cap - len) return 0;
    len += (size_t)n;
  }
  n = snprintf(buf + len, cap - len, "],\"rssi\":%d,\"uptime\":%lu}", rssi, uptimeSeconds);
  if (n < 0 || (size_t)n >= cap - len) return 0;
  return len + (size_t)n;
}
