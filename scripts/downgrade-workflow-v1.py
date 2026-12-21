#!/usr/bin/env python3
"""DANGEROUS, explicit workflow storage downgrade v2 -> v1. Only for rolling code back.

Run it only when the previous (v1-only) code must be restored, and only with a backup
that was verified restorable first. It refuses, changing nothing, while any 'adjustment'
document exists, because old code cannot read those documents. It never deletes data;
resolve that refusal by restoring the verified backup together with the previous image.
Normal releases never need this script.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, production_workflow_upgrade as upgrade


def main():
    with db.connect() as c:
        downgraded = upgrade.downgrade_to_v1(c)
    print('workflow storage downgraded to v1' if downgraded else 'workflow storage already v1; nothing changed')


if __name__ == '__main__':
    try:
        main()
    except ValueError as error:
        sys.exit(f'Downgrade dibatalkan: {error}')
