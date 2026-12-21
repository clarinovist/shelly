import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import test from 'node:test';

const escapeHtml = value => String(value).replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const context = vm.createContext({window: {}, esc: escapeHtml});
// The reporter block lives in production-history.js (fast releases cannot add runtime files); run only that block.
const historySource = readFileSync(new URL('../app/static/production-history.js', import.meta.url), 'utf8');
const reporterBlock = historySource.match(/\/\/ productionReporter:start[^\n]*\n([\s\S]*?)\/\/ productionReporter:end/);
assert.ok(reporterBlock, 'production-history.js keeps the productionReporter block markers');
vm.runInContext(reporterBlock[1], context);
const {label, cell} = context.window.productionReporter;

test('kiosk actor shows the kiosk name before the generic website rule', () => {
  assert.equal(label('web:operator-produksi'), 'Kiosk ruang produksi');
});

test('website actor shows the username with the website prefix', () => {
  assert.equal(label('web:admin'), 'Website · admin');
});

test('telegram actor shows the display name from id and name', () => {
  assert.equal(label('telegram:123 (Budi Purnama)'), 'Telegram · Budi Purnama');
});

test('combined reporter values are mapped part by part', () => {
  assert.equal(label('web:admin · telegram:123 (Budi)'), 'Website · admin · Telegram · Budi');
});

test('unknown values are shown as stored and empty values as a dash', () => {
  assert.equal(label('laporan lama'), 'laporan lama');
  assert.equal(label(null), '—');
});

test('cell keeps the raw value in title and escapes markup', () => {
  assert.equal(cell('web:admin'), '<span title="web:admin">Website · admin</span>');
  assert.equal(cell('<b>x</b>'), '<span title="&lt;b&gt;x&lt;/b&gt;">&lt;b&gt;x&lt;/b&gt;</span>');
});
