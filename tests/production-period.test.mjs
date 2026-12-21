import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

const context = vm.createContext({window:{}, Intl, Date});
vm.runInContext(readFileSync(new URL('../app/static/production-period.js', import.meta.url), 'utf8'), context);
const period = (start, end) => context.window.productionPeriod(Date.parse(start)/1000, Date.parse(end)/1000);

test('same WIB day prints date once and leaves timezone to the column heading', () => {
  const value = period('2026-09-19T04:00:00Z', '2026-09-19T05:00:00Z');
  assert.equal(value.primary, '19 Sep 2026');
  assert.equal(value.secondary, '11.00–12.00');
  assert.equal(value.text, '19 Sep 2026 · 11.00–12.00');
  assert.ok(!value.text.includes('WIB'));
});

test('overnight WIB includes both dates even within the same UTC day', () => {
  const value = period('2026-09-19T12:00:00Z', '2026-09-20T00:00:00Z');
  assert.equal(value.primary, '19 Sep 2026, 19.00');
  assert.equal(value.secondary, '→ 20 Sep 2026, 07.00');
  const midnight = period('2026-09-19T16:00:00Z', '2026-09-19T17:00:00Z');
  assert.equal(midnight.secondary, '→ 20 Sep 2026, 00.00');
});

test('cross-year range retains both years', () => {
  assert.equal(period('2026-12-31T12:00:00Z', '2027-01-01T00:00:00Z').text,
    '31 Des 2026, 19.00 → 01 Jan 2027, 07.00');
});
