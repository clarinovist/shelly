#!/usr/bin/env python3
"""Explicit, idempotent workflow schema install.

Run only as the approved migration step, with a verified backup and posting
disabled. The app API stays fail-closed until this has been applied.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, production_workflow_schema as schema


def main():
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        schema.install(c)
        if not schema.ready(c):
            raise RuntimeError('Workflow schema is not ready after install')
    print('workflow schema installed and ready')


if __name__ == '__main__':
    main()
