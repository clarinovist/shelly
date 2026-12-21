"""SQLite connection context commits/rolls back; it does not close the handle."""
import sqlite3
import time
from pathlib import Path

import pytest

from app import collector, db
from test_app import client


@pytest.mark.parametrize('fails', [False, True])
def test_housekeeping_closes_backup_destination_on_success_and_failure(client, monkeypatch, fails):
    original = sqlite3.connect
    destinations = []

    class Source(sqlite3.Connection):
        def backup(self, target, **kwargs):
            if fails:
                raise sqlite3.OperationalError('simulated backup failure')
            return super().backup(target, **kwargs)

    def connect(path, *args, **kwargs):
        destination = Path(path).parent.name == 'backups'
        connection = original(path, *args, **kwargs, factory=sqlite3.Connection if destination else Source)
        if destination:
            destinations.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, 'connect', connect)
    try:
        if fails:
            with pytest.raises(sqlite3.OperationalError, match='simulated backup failure'):
                collector.housekeeping(time.time())
        else:
            collector.housekeeping(time.time())
        assert len(destinations) == 1
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            destinations[0].execute('SELECT 1')
        with db.connect() as c:
            assert ('backup_day' in db.meta(c)) is not fails
    finally:
        # Also close in the RED reproduction, so a leaked connection doesn't
        # obscure the direct assertion with a later GC-time ResourceWarning.
        for connection in destinations:
            connection.close()
