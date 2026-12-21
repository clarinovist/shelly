// Prints the firmware's ingest JSON for a named scenario (see tests/test_firmware_payload.py).
#include <cstdio>
#include <cstring>
#include "../../firmware/wifi-thermo/thermo_payload.h"

int main(int argc, char** argv) {
  const char* scenario = argc > 1 ? argv[1] : "ok";
  UnitReading units[2] = {{1, 27, 31, 0, true, true, true}, {2, 24, 7, 1, true, true, true}};
  size_t cap = 400;
  if (!strcmp(scenario, "unit1-failed")) units[0] = {1, 99, 99, 0, false, false, false};
  if (!strcmp(scenario, "negative")) units[1] = {2, -12, -5, 1, true, true, true};
  if (!strcmp(scenario, "tiny-buffer")) cap = 20;
  if (!strcmp(scenario, "ct-ok")) { units[0].ctEnabled = units[1].ctEnabled = true; units[0].ctOk = true; units[0].ctTenthsA = 123; units[1].ctOk = true; units[1].ctTenthsA = 5; }
  if (!strcmp(scenario, "ct-failed")) { units[0].ctEnabled = true; units[0].ctOk = false; units[0].ctTenthsA = 999; }
  char buf[400];
  size_t len = buildPayload(buf, cap, units, 2, -61, 120UL);
  if (len == 0) { std::puts("OVERFLOW"); return 0; }
  std::fwrite(buf, 1, len, stdout);
  return 0;
}
