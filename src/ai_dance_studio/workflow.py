"""P1 offline scheduler: durable submission boundary and conservative recovery."""
import hashlib
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from .asset import MAX_BYTES, reference_image
from .model import FakeProvider, Rejected
from .package import _copy, _load
from .template import canonical
from .render import fixture, inspect, render
from .storage import reconcile_storage as scan_storage


class SchedulerBusy(RuntimeError):
    pass


@contextmanager
def scheduler_lock(path):
    # A live process holds the OS lock; a crashed process releases it automatically.
    with path.open('a+b') as file:
        if os.name == 'nt':
            import msvcrt
            file.seek(0, os.SEEK_END)
            if file.tell() == 0:
                file.write(b'0')
                file.flush()
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise SchedulerBusy('scheduler already running') from exc
        else:
            import fcntl
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SchedulerBusy('scheduler already running') from exc
        yield  # Closing the file releases the OS lock on either platform.


def digest(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


class Workflow:
    def __init__(self, root, provider=None, *, budget_units=1, poll_interval=1):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.provider = provider if provider is not None else FakeProvider(self.root / 'fake-remote.db')
        if not isinstance(self.provider, FakeProvider):
            raise ValueError('P1 permits offline FakeProvider only')
        if type(budget_units) is not int or budget_units < 1 or not 0 <= poll_interval <= 60:
            raise ValueError('invalid simulation settings')
        self.budget_units, self.poll_interval = budget_units, poll_interval
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, phase TEXT NOT NULL, quality_status TEXT NOT NULL DEFAULT 'pending',
                    mock INTEGER NOT NULL CHECK(mock=1), template_path TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL, snapshot_hash TEXT NOT NULL, input_hash TEXT NOT NULL,
                    prepared_hash TEXT, active_attempt_id TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                    error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                    provider TEXT NOT NULL, model TEXT NOT NULL, account_scope TEXT NOT NULL,
                    remote_id TEXT, state TEXT NOT NULL, next_poll_at REAL NOT NULL DEFAULT 0,
                    reserved_units INTEGER NOT NULL CHECK(reserved_units>=0), error TEXT,
                    UNIQUE(provider, account_scope, remote_id));
                CREATE TABLE IF NOT EXISTS artifacts (
                    job_id TEXT NOT NULL REFERENCES jobs(id), kind TEXT NOT NULL, sha256 TEXT NOT NULL,
                    PRIMARY KEY(job_id,kind));
                CREATE TABLE IF NOT EXISTS resolutions (
                    id INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id),
                    outcome TEXT NOT NULL, created_at REAL NOT NULL);
            ''')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / 'engine.db', timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db

    def enqueue(self, version, photo):
        with scheduler_lock(self.root / 'scheduler.lock'):
            version = Path(version).resolve(strict=True)
            config, frozen = _load(version)
            expected = self.root / 'templates' / config['template_id'] / f"v{config['version']}"
            if version != expected:
                raise ValueError('template must be in the local version store')
            job_id = uuid4().hex
            folder = self.root / 'jobs' / job_id
            (folder / 'input').mkdir(parents=True)
            input_path = folder / 'input' / 'person'
            with Path(photo).open('rb') as file:
                _copy(file, input_path, MAX_BYTES)
            with self.db() as db:
                now = time.time()
                db.execute('''INSERT INTO jobs(id,phase,mock,template_path,snapshot_json,snapshot_hash,input_hash,created_at,updated_at)
                              VALUES (?,?,?,?,?,?,?,?,?)''', (job_id, 'queued', 1, str(version.relative_to(self.root)),
                              canonical(frozen).decode(), frozen['sha256'], digest(input_path), now, now))
            return job_id
    
    def reconcile_storage(self, grace_seconds=3600):
        """Remove stale job temporaries/orphan directories and report artifact integrity."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            return scan_storage(self.root, self.root / 'engine.db', grace_seconds)

    def get(self, job_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            result = dict(row)
            attempt = db.execute('SELECT * FROM attempts WHERE id=?', (row['active_attempt_id'],)).fetchone()
            result['attempt'] = dict(attempt) if attempt else None
            return result

    def cancel(self, job_id):
        with self.db() as db:
            changed = db.execute('''UPDATE jobs SET cancel_requested=1,
                phase=CASE WHEN phase IN ('queued','preparing') THEN 'cancelled' ELSE phase END, updated_at=?
                WHERE id=? AND phase IN ('queued','preparing','submitting','submission_unknown','polling','downloading','rendering')''',
                (time.time(), job_id)).rowcount
        return bool(changed)

    def _phase(self, db, job_id, phase, error=None):
        db.execute('UPDATE jobs SET phase=?,error=?,updated_at=? WHERE id=?', (phase, error, time.time(), job_id))

    def _recover(self, db):
        # Called only under the exclusive scheduler lock; no live submission can be active.
        db.execute("UPDATE attempts SET state='submission_unknown' WHERE state='submitting'")
        db.execute("UPDATE jobs SET phase='submission_unknown',error='submission interrupted',updated_at=? WHERE phase='submitting'", (time.time(),))

    def tick(self):
        """Perform one due operation. Offline-only operation; mock outputs never qualify as real previews."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                self._recover(db)
                poll = db.execute('''SELECT j.id FROM jobs j JOIN attempts a ON a.id=j.active_attempt_id
                    WHERE j.phase='polling' AND a.next_poll_at<=? ORDER BY a.next_poll_at,j.created_at LIMIT 1''', (time.time(),)).fetchone()
                local = db.execute("SELECT id,phase FROM jobs WHERE phase IN ('downloading','rendering') AND error IS NULL ORDER BY CASE phase WHEN 'downloading' THEN 0 ELSE 1 END,created_at LIMIT 1").fetchone()
                candidate = None
                if poll is None and local is None:
                    active = db.execute("SELECT 1 FROM jobs WHERE phase IN ('submission_unknown','polling','result_unavailable') LIMIT 1").fetchone()
                    candidate = None if active else db.execute("SELECT id FROM jobs WHERE phase IN ('queued','preparing') ORDER BY created_at,id LIMIT 1").fetchone()
                    if candidate:
                        self._phase(db, candidate['id'], 'preparing')
            if poll:
                self._poll(poll['id'])
                return poll['id']
            if local:
                self._local(local['id'], local['phase'])
                return local['id']
            if candidate:
                self._prepare_submit(candidate['id'])
                return candidate['id']
            return None

    def _prepare_submit(self, job_id):
        job = self.get(job_id)
        folder = self.root / 'jobs' / job_id
        try:
            config, frozen = _load(self.root / job['template_path'])
            if frozen['sha256'] != job['snapshot_hash'] or canonical(frozen).decode() != job['snapshot_json']:
                raise ValueError('template changed')
            source = folder / 'input' / 'person'
            if digest(source) != job['input_hash']:
                raise ValueError('input changed')
            prepared = folder / 'prepared'
            prepared.mkdir(exist_ok=True)
            temp = prepared / 'reference.part'
            reference_image(source, config['composition']['mode']).save(temp, format='PNG')
            output = prepared / 'reference.png'
            os.replace(temp, output)
            prepared_hash = digest(output)
        except Exception as exc:
            with self.db() as db:
                db.execute("UPDATE jobs SET phase='failed',error=?,updated_at=? WHERE id=? AND phase='preparing'", (type(exc).__name__, time.time(), job_id))
            return
        attempt = uuid4().hex
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            reserved = db.execute('SELECT coalesce(sum(reserved_units),0) FROM attempts').fetchone()[0]
            if reserved + 1 > self.budget_units:
                return
            changed = db.execute("UPDATE jobs SET phase='submitting',active_attempt_id=?,prepared_hash=?,updated_at=? WHERE id=? AND phase='preparing' AND cancel_requested=0",
                                 (attempt, prepared_hash, time.time(), job_id)).rowcount
            if not changed:
                return
            db.execute('INSERT INTO attempts(id,job_id,provider,model,account_scope,state,reserved_units) VALUES (?,?,?,?,?,?,1)',
                       (attempt, job_id, 'fake', 'offline-motion-fixture', 'local', 'submitting'))
        # No SQLite transaction spans the external call. Never automatically resubmit.
        try:
            remote_id = self.provider.submit(job_id)
            if not isinstance(remote_id, str) or not remote_id or len(remote_id) > 256:
                raise ValueError('invalid remote id')
        except Rejected:
            with self.db() as db:
                db.execute("UPDATE attempts SET state='rejected',reserved_units=0 WHERE id=?", (attempt,))
                self._phase(db, job_id, 'failed', 'confirmed rejection')
            return
        except Exception as exc:
            with self.db() as db:
                db.execute("UPDATE attempts SET state='submission_unknown',error=? WHERE id=?", (type(exc).__name__, attempt))
                self._phase(db, job_id, 'submission_unknown', 'submission outcome unknown')
            return
        with self.db() as db:
            db.execute("UPDATE attempts SET remote_id=?,state='accepted',next_poll_at=? WHERE id=?", (remote_id, time.time(), attempt))
            self._phase(db, job_id, 'polling')

    def _poll(self, job_id):
        attempt = self.get(job_id)['attempt']
        try:
            status = self.provider.poll(attempt['remote_id'])
        except Exception:
            status = 'unknown'
        if not isinstance(status, str):
            status = 'unknown'
        phases = {'result_ready': 'downloading', 'failed': 'failed', 'cancelled': 'cancelled', 'unavailable': 'result_unavailable'}
        with self.db() as db:
            if status in phases:
                # Unavailable does not prove remote termination: keep the reservation.
                reserve = 1 if status == 'unavailable' else 0
                db.execute('UPDATE attempts SET state=?,reserved_units=? WHERE id=?', (status, reserve, attempt['id']))
                self._phase(db, job_id, phases[status])
            else:
                db.execute('UPDATE attempts SET next_poll_at=?,error=? WHERE id=?', (time.time()+self.poll_interval, None if status == 'pending' else 'poll outcome unknown', attempt['id']))

    def reconcile(self, job_id):
        """Explicit reconciliation against the local fake service only."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            job = self.get(job_id)
            if job['phase'] not in ('submission_unknown', 'result_unavailable'):
                raise ValueError('job does not require reconciliation')
            ids = self.provider.lookup(job_id)
            if len(ids) > 1 or (job['attempt']['remote_id'] and ids != [job['attempt']['remote_id']]):
                raise ValueError('ambiguous remote evidence')
            with self.db() as db:
                attempt = job['attempt']['id']
                if ids:
                    db.execute("UPDATE attempts SET remote_id=?,state='accepted',next_poll_at=0,error=NULL WHERE id=?", (ids[0], attempt))
                    self._phase(db, job_id, 'polling')
                    outcome = 'matched_mock_request'
                else:
                    db.execute("UPDATE attempts SET state='rejected',reserved_units=0 WHERE id=?", (attempt,))
                    self._phase(db, job_id, 'failed', 'mock service confirms no submission')
                    outcome = 'confirmed_mock_absence'
                db.execute('INSERT INTO resolutions(job_id,outcome,created_at) VALUES (?,?,?)', (job_id,outcome,time.time()))
            return outcome

    def retry_local(self, job_id):
        with scheduler_lock(self.root / 'scheduler.lock'), self.db() as db:
            changed = db.execute("UPDATE jobs SET phase=CASE WHEN phase='render_paused' THEN 'rendering' ELSE phase END,error=NULL,cancel_requested=0,updated_at=? WHERE id=? AND (phase='render_paused' OR (phase IN ('downloading','rendering') AND error IS NOT NULL))", (time.time(),job_id)).rowcount
            if not changed:
                raise ValueError('not a retryable local phase')

    def _local(self, job_id, phase):
        job = self.get(job_id)
        folder = self.root / 'jobs' / job_id
        raw = folder / 'raw' / 'mock.mp4'
        output = folder / 'output' / 'mock.mp4'
        try:
            if phase == 'downloading':
                if self.provider.lookup(job_id) != [job['attempt']['remote_id']]:
                    raise ValueError('remote identity mismatch')
                reference = folder / 'prepared' / 'reference.png'
                if digest(reference) != job['prepared_hash']:
                    raise ValueError('reference changed')
                raw.parent.mkdir(exist_ok=True)
                temp = raw.with_name('pending.mp4')
                fixture(reference, temp)
                os.replace(temp, raw)
                artifact, kind, next_phase = raw, 'raw', 'rendering'
            else:
                if job['cancel_requested']:
                    with self.db() as db:
                        self._phase(db, job_id, 'render_paused')
                    return
                with self.db() as db:
                    record = db.execute("SELECT sha256 FROM artifacts WHERE job_id=? AND kind='raw'", (job_id,)).fetchone()
                if not record or digest(raw) != record['sha256']:
                    raise ValueError('raw artifact changed')
                config, frozen = _load(self.root / job['template_path'])
                if canonical(frozen).decode() != job['snapshot_json']:
                    raise ValueError('template changed')
                music = config['render']['music']
                music_path = self.root / job['template_path'] / config['assets'][music]['path'] if music else None
                output.parent.mkdir(exist_ok=True)
                temp = output.with_name('pending.mp4')
                render(raw, temp, config['render'], music_path)
                os.replace(temp, output)
                artifact, kind, next_phase = output, 'output', 'succeeded'
            checksum = digest(artifact)
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT OR REPLACE INTO artifacts VALUES (?,?,?)', (job_id,kind,checksum))
                cancelled = db.execute('SELECT cancel_requested FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
                self._phase(db, job_id, 'render_paused' if cancelled else next_phase)
        except Exception as exc:
            with self.db() as db:
                self._phase(db, job_id, phase, type(exc).__name__)

    def result(self, job_id):
        job = self.get(job_id)
        if job['phase'] != 'succeeded':
            raise ValueError('no completed result')
        path = self.root / 'jobs' / job_id / 'output' / 'mock.mp4'
        with self.db() as db:
            record = db.execute("SELECT sha256 FROM artifacts WHERE job_id=? AND kind='output'", (job_id,)).fetchone()
        if not record or not path.is_file() or digest(path) != record['sha256']:
            raise ValueError('output missing or changed')
        inspect(path)
        return path
