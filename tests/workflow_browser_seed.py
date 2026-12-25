"""Disposable-database fixtures for the history-only Stok browser harnesses.

Everything here writes to the throw-away SQLite created by run-production-workflow-browser.py,
never to the application's data directory. Documents are created through the same store and
warehouse-app functions the product uses, so the browser only has to read them.
"""
import time
from datetime import date, timedelta
from types import SimpleNamespace

from app import gudang, production_entries, production_goods as goods, production_inventory as inventory
from app import production_shifts
from app import production_openings as openings, production_workflow_store as store

FIXTURE_ACTOR = 'web:fixture'
WAREHOUSE_USER = 'admin-gudang'
XSS = '<img src=x onerror=alert(1)>'
PAGINATION_RECEIPTS = 7
AUDIT_REVISIONS = 11
REPORT_PAGINATION_INPUTS = 12


def context(day, item, period, schedule_id):
    return SimpleNamespace(day=day, item=item, period=period, schedule_id=schedule_id)


def article(c, name, kind, opening_day=None, opening=None, **link):
    saved = goods.save(c, None, name, kind, FIXTURE_ACTOR, unit='kg', **link)
    if opening is not None:
        openings.save(c, saved['id'], saved['version'], opening_day, opening, FIXTURE_ACTOR, 'Saldo awal fixture')
    return inventory.article(c, saved['id'])


def line(article_id, role, quantity):
    return {'article_id': article_id, 'role': role, 'quantity': quantity, 'unit': 'kg'}


def draft(c, key, kind, day, lines, **header):
    return store.create(c, {'kind': kind, 'day': day, 'lines': lines, **header}, FIXTURE_ACTOR, key)


def cancelled_draft(c, key, kind, day, lines):
    return store.transition(c, draft(c, key, kind, day, lines), 'cancelled', FIXTURE_ACTOR, 'Batal fixture')


def warehouse_documents(c, material, product, now):
    """One posted receipt, shipment and adjustment, exactly as the warehouse app books them."""
    gudang.receive(c, WAREHOUSE_USER, 'history-gudang-receipt', [{'article_id': material['id'], 'quantity': '20'}],
                   'SJ-001', 'Catatan <b>tebal</b>', now)
    gudang.ship(c, WAREHOUSE_USER, 'history-gudang-ship', [{'article_id': product['id'], 'quantity': '5'}],
                'Pelanggan Gudang', 'SJ-002', '', now)
    current = inventory.article(c, material['id'])
    balance = gudang.plain(inventory.balance(c, current))
    gudang.adjust(c, WAREHOUSE_USER, 'history-gudang-adjust', material['id'], current['version'], balance, '10',
                  'Rusak ' + XSS, now)


def history(c, ctx):
    """Every document kind and status, XSS-bearing text, and enough receipts for two pages of 10."""
    material = article(c, 'Bahan uji', 'material', ctx.day, '100')
    product = article(c, 'Hasil uji', 'product', ctx.day, '50')
    mid, pid = material['id'], product['id']
    draft(c, 'history-receipt-0000', 'receipt', ctx.day, [line(mid, 'material', '12.5')])
    draft(c, 'history-production-0001', 'production', ctx.day, [line(pid, 'output', '8'), line(mid, 'material', '10')],
          shift_number=1, afal_kg='0.5')
    draft(c, 'history-shipment-0001', 'shipment', ctx.day, [line(pid, 'output', '2')], customer=XSS + ' Customer')
    cancelled_draft(c, 'history-cancelled-0001', 'shipment', ctx.day, [line(pid, 'output', '1')])
    warehouse_documents(c, material, product, time.time())
    for number in range(1, PAGINATION_RECEIPTS + 1):
        draft(c, f'history-receipt-{number:04}', 'receipt', ctx.day, [line(mid, 'material', '1')])
    revised(c, 'history-revised-0001', ctx.day, [line(mid, 'material', '3')])


def revised(c, key, day, lines):
    """A draft corrected AUDIT_REVISIONS times, so its audit trail needs a second page of 10."""
    current = draft(c, key, 'receipt', day, lines)
    for number in range(AUDIT_REVISIONS):
        body = {'kind': 'receipt', 'day': day, 'lines': lines, 'notes': f'Koreksi {number}'}
        current = store.revise(c, current['id'], body, FIXTURE_ACTOR, current['version'], f'Revisi fixture {number}')
    return current


def manpro(c, ctx):
    """ManPro recap: one detailed shift-1 log plus 26 shift-2 logs, no opening balances (stock unknown)."""
    primary = article(c, 'Bahan primer', 'material')
    mixed = article(c, 'Bahan campuran', 'material')
    product = article(c, 'Hasil pelet', 'product')
    draft(c, 'manpro-logged-0001', 'production', ctx.day,
          [line(product['id'], 'output', '90'), line(primary['id'], 'material', '100'), line(mixed['id'], 'additional', '5')],
          shift_number=1, afal_kg='2.5', notes='Timbang manual')
    draft(c, 'manpro-receipt-0001', 'receipt', ctx.day, [line(primary['id'], 'material', '100')])
    draft(c, 'manpro-shipment-0001', 'shipment', ctx.day, [line(product['id'], 'output', '10')])
    for number in range(26):
        draft(c, f'manpro-pages-{number:04}', 'production', ctx.day,
              [line(product['id'], 'output', '1'), line(primary['id'], 'material', '2')],
              shift_number=2, afal_kg=None if number == 0 else '0.1')
    manpro_reports(c, ctx)


def report(c, ctx, day, shift, grams, key):
    period = production_shifts.resolve(c, day, shift, ctx.schedule_id, allow_running=True)  # today's shift 1 may be running
    return production_entries.create(c, period, grams, FIXTURE_ACTOR, 'web', key, operator_id=1,
                                     items=[{'item_id': ctx.item['id'], 'grams': grams}])


def manpro_reports(c, ctx):
    """Report history for the totals: two days, more than one page of 10, and one cancelled input."""
    for number in range(REPORT_PAGINATION_INPUTS):
        report(c, ctx, ctx.day, 2, 1000, f'manpro-report-{number:04}')
    today = (date.fromisoformat(ctx.day) + timedelta(days=1)).isoformat()
    for number in range(2):
        report(c, ctx, today, 1, 5000, f'manpro-today-{number:04}')
    gone = report(c, ctx, ctx.day, 2, 100000, 'manpro-report-cancelled')
    production_entries.revise(c, gone['id'], gone['grams'], FIXTURE_ACTOR, gone['version'], 'Batal fixture', cancel=True)


def telegram(c, ctx):
    """A Telegram production report (entry 2) already linked to a draft, and dated openings to read."""
    goods.save(c, None, 'Pelet laporan', 'product', FIXTURE_ACTOR, production_item_id=ctx.item['id'],
               expected_item_updated=ctx.item['updated'], unit='kg')
    material = article(c, 'Bahan uji Telegram', 'material', ctx.day, '100')
    production_entries.create(c, ctx.period, 8000, 'telegram:123 (Reporter)', 'telegram', 'telegram-fixture-001',
                              operator_id=1, items=[{'item_id': ctx.item['id'], 'grams': 8000}])
    draft(c, 'telegram-linked-0001', 'production', ctx.day, [line(1, 'output', '8')], reference='Produksi #2',
          source_entry_id=2, source_entry_version=1, operator_id=1, schedule_id=ctx.schedule_id, shift_number=1)
    draft(c, 'telegram-material-0001', 'receipt', ctx.day, [line(material['id'], 'material', '3')])


SEEDS = {
    'tests/production-workflow-browser.mjs': history,
    'tests/inventory-role-browser.mjs': history,
    'tests/manpro-inventory-browser.mjs': manpro,
    'tests/telegram-inventory-browser.mjs': telegram,
}
