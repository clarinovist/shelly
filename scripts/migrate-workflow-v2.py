#!/usr/bin/env python3
"""Explicit, idempotent workflow storage migration v1 -> v2 ('adjustment' document kind).

Run only as the approved migration step, with a verified backup. Old code rejects
v2 storage, so roll back by restoring that backup together with the previous image.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, production_workflow_upgrade as upgrade


def main():
    with db.connect() as c:
        migrated = upgrade.upgrade_to_v2(c)
    print('workflow storage migrated to v2' if migrated else 'workflow storage already v2; nothing changed')


if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        sys.exit(f'Migrasi dibatalkan: {error}')
