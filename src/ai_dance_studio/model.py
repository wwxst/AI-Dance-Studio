"""Offline model simulator. Its database represents a separate remote service."""
import sqlite3
from contextlib import closing
from uuid import uuid4


class Rejected(Exception):
    """The provider has positively confirmed that it did not accept a request."""


class FakeProvider:
    name = 'fake'
    model = 'offline-motion-fixture'

    def __init__(self, database):
        self.database = database
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, job_id TEXT NOT NULL)')

    def submit(self, job_id):
        remote_id = uuid4().hex
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO requests VALUES (?, ?)', (remote_id, job_id))
        return remote_id

    def poll(self, remote_id):
        with closing(sqlite3.connect(self.database)) as db:
            found = db.execute('SELECT 1 FROM requests WHERE id=?', (remote_id,)).fetchone()
        return 'result_ready' if found else 'unavailable'

    def count(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute('SELECT count(*) FROM requests').fetchone()[0]

    def lookup(self, job_id):
        with closing(sqlite3.connect(self.database)) as db:
            return [r[0] for r in db.execute('SELECT id FROM requests WHERE job_id=? ORDER BY id', (job_id,))]
