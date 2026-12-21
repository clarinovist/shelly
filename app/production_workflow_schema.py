"""Explicit additive installer. Never imported/called by normal app startup.

Only a separately approved migration or disposable test harness may call install.
"""
VERSION = 2
LEGACY_VERSION = 1  # Code stays compatible with v1 storage so a release can precede its migration.
SUPPORTED_VERSIONS = frozenset((LEGACY_VERSION, VERSION))
LEGACY_DOCUMENT_KINDS = ('receipt', 'production', 'shipment')
DOCUMENT_KINDS = (*LEGACY_DOCUMENT_KINDS, 'adjustment')
TABLES = frozenset({'workflow_meta', 'workflow_articles', 'workflow_catalog_audit',
                    'workflow_documents', 'workflow_audit', 'workflow_movements'})
DOCUMENT_INDEX = 'CREATE INDEX IF NOT EXISTS workflow_document_listing ON workflow_documents(day DESC,id DESC)'
DOCUMENT_COLUMNS = ('id', 'kind', 'day', 'status', 'version', 'payload', 'reported_by', 'actor', 'request_key',
                    'fingerprint', 'created', 'updated', 'linked_entry_id')


def documents_sql(name, guard='', kinds=DOCUMENT_KINDS):
    """Single definition of workflow_documents; the v1<->v2 rebuilds build their replacement from it."""
    allowed = ','.join(f"'{kind}'" for kind in kinds)
    return f'''CREATE TABLE {guard}{name} (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ({allowed})),
        day TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('draft','posted','cancelled')),
        version INTEGER NOT NULL DEFAULT 1, payload TEXT NOT NULL,
        reported_by TEXT NOT NULL, actor TEXT NOT NULL, request_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL,
        linked_entry_id INTEGER UNIQUE REFERENCES production_shift_entries(id),
        UNIQUE(reported_by,request_key))'''


STATEMENTS = (
    'CREATE TABLE IF NOT EXISTS workflow_meta (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS workflow_articles (
        id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('material','product','afal')),
        active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)), version INTEGER NOT NULL DEFAULT 1,
        unit TEXT, opening_quantity TEXT, grams_per_unit TEXT,
        production_item_id INTEGER UNIQUE REFERENCES production_items(id),
        CHECK(grams_per_unit IS NULL OR unit IS NOT NULL))''',
    '''CREATE TABLE IF NOT EXISTS workflow_catalog_audit (
        id INTEGER PRIMARY KEY, article_id INTEGER NOT NULL REFERENCES workflow_articles(id),
        actor TEXT NOT NULL, before_value TEXT, after_value TEXT NOT NULL, created REAL NOT NULL)''',
    documents_sql('workflow_documents', 'IF NOT EXISTS '),
    DOCUMENT_INDEX,
    '''CREATE TABLE IF NOT EXISTS workflow_audit (
        id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES workflow_documents(id),
        version INTEGER NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
        before_value TEXT, after_value TEXT NOT NULL, created REAL NOT NULL, UNIQUE(document_id,version))''',
    '''CREATE TABLE IF NOT EXISTS workflow_movements (
        id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES workflow_documents(id),
        article_id INTEGER NOT NULL REFERENCES workflow_articles(id), unit TEXT NOT NULL,
        quantity TEXT NOT NULL, reversal_of INTEGER UNIQUE REFERENCES workflow_movements(id), created REAL NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS workflow_article_movements ON workflow_movements(article_id,id)',
)


def stored_version(c):
    """Installed version, or None when the tables are incomplete or unversioned."""
    names = frozenset(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'workflow_%'"))
    if not TABLES.issubset(names):
        return None
    row = c.execute('SELECT version FROM workflow_meta WHERE id=1').fetchone()
    return row[0] if row is not None else None


def ready(c):
    return stored_version(c) in SUPPORTED_VERSIONS


def adjustments_ready(c):
    version = stored_version(c)
    return version is not None and version >= VERSION


def install(c):
    c.execute('SAVEPOINT workflow_install')
    try:
        for statement in STATEMENTS:
            c.execute(statement)
        c.execute('INSERT OR IGNORE INTO workflow_meta(id,version) VALUES (1,?)', (VERSION,))
        if not ready(c):
            raise ValueError('Versi penyimpanan workflow tidak cocok; migrasi perlu ditinjau.')
        c.execute('RELEASE workflow_install')
    except Exception:
        c.execute('ROLLBACK TO workflow_install')
        c.execute('RELEASE workflow_install')
        raise
