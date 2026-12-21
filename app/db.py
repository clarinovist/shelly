import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get('DATA_DIR', './data'))
DEFAULT_SETTINGS = {
    'site_name': 'Suryakita · Energy Monitor', 'tariff': None, 'monthly_budget': None,
    'tariff_mode': 'flat', 'tariff_lwbp': None, 'tariff_wbp': None,
    'wbp_start': None, 'wbp_end': None,
    'power_limit_kw': None, 'voltage_min': None, 'voltage_max': None,
    'imbalance_percent': None, 'temperature_max': None,
    'alert_delay_seconds': 120, 'offline_seconds': 180,
    'telegram_enabled': False, 'telegram_chat_id': '', 'telegram_token_encrypted': '',
}


@contextmanager
def connect():
    conn = sqlite3.connect(DATA_DIR / 'shelly.sqlite3', timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Large SQLite sorts (30d history with json_extract) spill past the 32m /tmp tmpfs;
    # TMPDIR (compose) points temp files at the roomy /data volume instead.
    (DATA_DIR / 'tmp').mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username), csrf TEXT NOT NULL, expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, model TEXT, online INTEGER NOT NULL, last_seen REAL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS samples (device TEXT NOT NULL, ts REAL NOT NULL, power REAL NOT NULL, energy_wh REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(device,ts));
        CREATE TABLE IF NOT EXISTS daily (device TEXT NOT NULL, day TEXT NOT NULL, kwh REAL NOT NULL DEFAULT 0, seconds REAL NOT NULL DEFAULT 0, estimated_seconds REAL NOT NULL DEFAULT 0, resets INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(device,day));
        CREATE TABLE IF NOT EXISTS energy_intervals (
            device TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
            kwh REAL NOT NULL CHECK(kwh>=0), PRIMARY KEY(device,end), CHECK(end>start));
        CREATE TABLE IF NOT EXISTS alert_state (device TEXT NOT NULL, kind TEXT NOT NULL, since REAL NOT NULL, alert_id INTEGER, PRIMARY KEY(device,kind));
        CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, opened REAL NOT NULL, resolved REAL, acknowledged REAL, notified REAL, attempted REAL, delivery_error TEXT);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS alerts_opened ON alerts(opened);
        CREATE TABLE IF NOT EXISTS telegram_owners (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, username TEXT NOT NULL DEFAULT '', telegram_id TEXT UNIQUE, active INTEGER NOT NULL DEFAULT 0, verified_bot TEXT, confirmed REAL, updated REAL NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS owner_username_unique ON telegram_owners(username COLLATE NOCASE) WHERE username<>'';
        CREATE TABLE IF NOT EXISTS telegram_contacts (bot TEXT NOT NULL, telegram_id TEXT NOT NULL, username TEXT NOT NULL, name TEXT NOT NULL, seen REAL NOT NULL, PRIMARY KEY(bot,telegram_id));
        CREATE TABLE IF NOT EXISTS owner_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, actor TEXT NOT NULL, before_value TEXT, after_value TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS alert_deliveries (alert_id INTEGER NOT NULL REFERENCES alerts(id) ON DELETE CASCADE, recipient TEXT NOT NULL, sent REAL, attempted REAL, error TEXT, PRIMARY KEY(alert_id,recipient));
        CREATE TABLE IF NOT EXISTS alert_batches (alert_id INTEGER PRIMARY KEY REFERENCES alerts(id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS production_config (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, device TEXT NOT NULL DEFAULT '');
        -- Legacy table name: this is the Telegram REPORTER allowlist, not the worker master.
        CREATE TABLE IF NOT EXISTS production_operators (telegram_id TEXT PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_workers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_reporter_workers (
            telegram_id TEXT PRIMARY KEY REFERENCES production_operators(telegram_id) ON DELETE CASCADE,
            operator_id INTEGER NOT NULL REFERENCES production_workers(id),
            actor TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_shift_schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT, effective_start INTEGER NOT NULL UNIQUE,
            shift_count INTEGER NOT NULL CHECK(shift_count IN (2,3)),
            start_minute INTEGER NOT NULL CHECK(start_minute>=0 AND start_minute<1440),
            actor TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_hours (start INTEGER PRIMARY KEY, device TEXT NOT NULL, grams INTEGER NOT NULL CHECK(grams>=0), version INTEGER NOT NULL, actor TEXT NOT NULL, source TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_audit (id INTEGER PRIMARY KEY AUTOINCREMENT, start INTEGER NOT NULL, version INTEGER NOT NULL, before_grams INTEGER, after_grams INTEGER NOT NULL, actor TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL, UNIQUE(start,version));
        CREATE TABLE IF NOT EXISTS production_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), updated REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_catalog_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL CHECK(kind IN ('workers','items')),
            entity_id INTEGER NOT NULL, actor TEXT NOT NULL, before_value TEXT NOT NULL,
            after_value TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS production_record_items (
            start INTEGER NOT NULL REFERENCES production_hours(start), position INTEGER NOT NULL,
            item_id INTEGER NOT NULL REFERENCES production_items(id), item_name TEXT NOT NULL,
            grams INTEGER NOT NULL CHECK(grams>=0 AND grams<=1000000000),
            PRIMARY KEY(start,item_id), UNIQUE(start,position));
        CREATE INDEX IF NOT EXISTS production_record_item_lookup ON production_record_items(item_id,start);
        CREATE TABLE IF NOT EXISTS production_shift_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT, start INTEGER NOT NULL, period_end INTEGER NOT NULL,
            schedule_id INTEGER NOT NULL REFERENCES production_shift_schedules(id),
            shift_number INTEGER NOT NULL, operational_day TEXT NOT NULL, device TEXT NOT NULL,
            grams INTEGER NOT NULL CHECK(grams>=0 AND grams<=1000000000),
            operator_id INTEGER REFERENCES production_workers(id), operator_name TEXT,
            reported_by TEXT NOT NULL, actor TEXT NOT NULL, source TEXT NOT NULL,
            version INTEGER NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','cancelled')),
            created REAL NOT NULL, updated REAL NOT NULL, request_key TEXT NOT NULL,
            request_fingerprint TEXT NOT NULL, UNIQUE(reported_by,request_key));
        CREATE INDEX IF NOT EXISTS production_entry_period ON production_shift_entries(start);
        CREATE TABLE IF NOT EXISTS production_entry_items (
            entry_id INTEGER NOT NULL REFERENCES production_shift_entries(id), position INTEGER NOT NULL,
            item_id INTEGER NOT NULL REFERENCES production_items(id), item_name TEXT NOT NULL, grams INTEGER NOT NULL,
            PRIMARY KEY(entry_id,item_id), UNIQUE(entry_id,position));
        CREATE INDEX IF NOT EXISTS production_entry_item_lookup ON production_entry_items(item_id,entry_id);
        CREATE TABLE IF NOT EXISTS production_entry_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, entry_id INTEGER NOT NULL REFERENCES production_shift_entries(id),
            version INTEGER NOT NULL, before_grams INTEGER, after_grams INTEGER NOT NULL,
            before_operator_id INTEGER, before_operator_name TEXT, after_operator_id INTEGER, after_operator_name TEXT,
            before_items TEXT NOT NULL, after_items TEXT NOT NULL, before_status TEXT, after_status TEXT NOT NULL,
            actor TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL,
            before_period TEXT, after_period TEXT, UNIQUE(entry_id,version));
        CREATE TABLE IF NOT EXISTS telegram_sessions (bot TEXT NOT NULL, user_id TEXT NOT NULL, stage TEXT NOT NULL, data TEXT NOT NULL, expires REAL NOT NULL, PRIMARY KEY(bot,user_id));
        CREATE TABLE IF NOT EXISTS telegram_updates (bot TEXT NOT NULL, update_id INTEGER NOT NULL, created REAL NOT NULL, PRIMARY KEY(bot,update_id));
        CREATE TABLE IF NOT EXISTS telegram_cursors (bot TEXT PRIMARY KEY, offset INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS telegram_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, bot TEXT NOT NULL, user_id TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0, sent REAL, error TEXT);
        CREATE TABLE IF NOT EXISTS thermo_devices (
            id TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '', token_hash TEXT NOT NULL UNIQUE,
            active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
            last_seen REAL, rssi INTEGER, uptime INTEGER, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS thermo_units (
            device TEXT NOT NULL REFERENCES thermo_devices(id), unit INTEGER NOT NULL CHECK(unit IN (1,2)),
            last_good REAL, pv REAL, sv REAL, run INTEGER, PRIMARY KEY(device,unit));
        CREATE TABLE IF NOT EXISTS thermo_samples (
            device TEXT NOT NULL, unit INTEGER NOT NULL CHECK(unit IN (1,2)), ts REAL NOT NULL,
            pv REAL, sv REAL, run INTEGER, PRIMARY KEY(device,unit,ts));
        ''')
        c.execute('INSERT OR IGNORE INTO settings VALUES (1,?)', (json.dumps(DEFAULT_SETTINGS),))
        c.execute('INSERT OR IGNORE INTO production_config(id) VALUES (1)')
        # Additive identity migration. Never infer a physical worker from a Telegram
        # account. Old reports keep NULL worker identity, and all audit rows survive.
        for table, additions in {
            'production_workers': {'deleted_at': 'REAL'},
            'production_items': {'deleted_at': 'REAL'},
            'production_hours': {'operator_id': 'INTEGER REFERENCES production_workers(id)',
                                 'operator_name': 'TEXT', 'reported_by': 'TEXT',
                                 'period_end': 'INTEGER', 'schedule_id': 'INTEGER REFERENCES production_shift_schedules(id)',
                                 'shift_number': 'INTEGER', 'operational_day': 'TEXT',
                                 'status': "TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','cancelled'))"},
            'production_audit': {'before_operator_id': 'INTEGER', 'before_operator_name': 'TEXT',
                                 'after_operator_id': 'INTEGER', 'after_operator_name': 'TEXT',
                                 'before_items': "TEXT NOT NULL DEFAULT '[]'", 'after_items': "TEXT NOT NULL DEFAULT '[]'",
                                 'before_status': 'TEXT', 'after_status': "TEXT NOT NULL DEFAULT 'active'"},
        }.items():
            columns = {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}
            for column, kind in additions.items():
                if column not in columns:
                    c.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
        # Heater current (TK4S CT input) arrived after the first thermo release: additive columns only.
        for table in ('thermo_units', 'thermo_samples'):
            if 'current_a' not in {r['name'] for r in c.execute(f'PRAGMA table_info({table})')}:
                c.execute(f'ALTER TABLE {table} ADD COLUMN current_a REAL')
        c.execute('''UPDATE production_hours SET reported_by=COALESCE(
            (SELECT actor FROM production_audit WHERE production_audit.start=production_hours.start AND version=1), actor)
            WHERE reported_by IS NULL''')
        c.execute('UPDATE production_hours SET period_end=start+3600 WHERE period_end IS NULL')
        entry_audit_columns = {r['name'] for r in c.execute('PRAGMA table_info(production_entry_audit)')}
        for column in ('before_period', 'after_period'):
            if column not in entry_audit_columns:
                c.execute(f'ALTER TABLE production_entry_audit ADD COLUMN {column} TEXT')
        if not c.execute("SELECT 1 FROM meta WHERE key='owner_contacts_v1'").fetchone():
            state = meta(c)
            owner = state.get('telegram_owner_contact', {})
            bot = str(state.get('telegram_bot_identity', {}).get('id', ''))
            if owner.get('id') and bot:
                c.execute('INSERT OR IGNORE INTO telegram_owners(name,username,telegram_id,active,verified_bot,confirmed,updated) VALUES (?,?,?,1,?,?,?)',
                          (owner.get('name', 'Owner'), owner.get('username', '').lower(), str(owner['id']), bot, time.time(), time.time()))
            # Previously sent alerts must not be replayed to newly registered owners.
            c.execute('INSERT OR IGNORE INTO alert_batches SELECT id FROM alerts WHERE notified IS NOT NULL')
            legacy = settings(c)['telegram_chat_id']
            if legacy:
                c.execute('INSERT OR IGNORE INTO alert_deliveries SELECT id,?,notified,attempted,delivery_error FROM alerts WHERE notified IS NOT NULL', (legacy,))
            set_meta(c, 'owner_contacts_v1', True)
        # Additive migration: preserve daily totals and configuration byte-for-byte.
        # Window boundaries include resets so the next positive delta starts at the reset.
        if not c.execute("SELECT 1 FROM meta WHERE key='interval_ledger_v1'").fetchone():
            c.execute('''INSERT OR IGNORE INTO energy_intervals(device,start,end,kwh)
                SELECT device,previous_ts,ts,(energy_wh-previous_wh)/1000 FROM (
                    SELECT device,ts,energy_wh,
                        LAG(ts) OVER (PARTITION BY device ORDER BY ts) AS previous_ts,
                        LAG(energy_wh) OVER (PARTITION BY device ORDER BY ts) AS previous_wh
                    FROM samples
                ) WHERE previous_ts IS NOT NULL AND ts>previous_ts AND energy_wh>=previous_wh''')
            set_meta(c, 'interval_ledger_v1', True)


def settings(c=None):
    if c is None:
        with connect() as conn:
            return settings(conn)
    row = c.execute('SELECT value FROM settings WHERE id=1').fetchone()
    return DEFAULT_SETTINGS | json.loads(row['value'])


def set_meta(c, key, value):
    c.execute('INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
              (key, json.dumps(value)))


def meta(c):
    return {r['key']: json.loads(r['value']) for r in c.execute('SELECT * FROM meta')}
