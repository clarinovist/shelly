"""Literal workflow schema v1 (before the 'adjustment' kind), kept so migration tests need no live data."""
V1_STATEMENTS = (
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
    '''CREATE TABLE IF NOT EXISTS workflow_documents (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('receipt','production','shipment')),
        day TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('draft','posted','cancelled')),
        version INTEGER NOT NULL DEFAULT 1, payload TEXT NOT NULL,
        reported_by TEXT NOT NULL, actor TEXT NOT NULL, request_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL,
        linked_entry_id INTEGER UNIQUE REFERENCES production_shift_entries(id),
        UNIQUE(reported_by,request_key))''',
    'CREATE INDEX IF NOT EXISTS workflow_document_listing ON workflow_documents(day DESC,id DESC)',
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


def install_v1(c):
    for statement in V1_STATEMENTS:
        c.execute(statement)
    c.execute('INSERT INTO workflow_meta(id,version) VALUES (1,1)')
