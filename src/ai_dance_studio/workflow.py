"""P3B offline scheduler using the provider-neutral contract and durable state."""
import hashlib
import mimetypes
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .asset import MAX_BYTES, reference_image
from .asset_store import AssetStore, FakeTOS, PresignedGet, StoredObject
from .download import DownloadError, download_to_file
from .database import initialize_database
from .model import FakeProvider, Rejected
from .package import _copy, _load
from .provider import (
    CancelPending,
    CancelRejected,
    CancelUnsupported,
    Cancelled,
    GenerationRequest,
    AssetReference,
    PollCancelled,
    PollFailed,
    PollPending,
    PollReady,
    PollResult,
    PollUnavailable,
    PollUnknown,
    Provider,
    ProviderCapabilities,
    RemoteTaskRef,
    SubmissionAccepted,
    SubmissionRejected,
    SubmissionUnknown,
)
from .template import canonical
from .render import fixture, inspect, probe_video, render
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
    def __init__(
        self, root, provider=None, *, budget_units=1, poll_interval=1,
        asset_store=None, asset_url_ttl_seconds=3600, result_url_hosts=(),
        download_opener=None,
    ):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.provider = provider if provider is not None else FakeProvider(self.root / 'fake-remote.db')
        if not isinstance(self.provider, Provider):
            raise TypeError('provider must implement the Provider contract')
        if self.provider.is_mock is not True:
            raise ValueError('P3C permits mock providers only; real submissions remain disabled until P3E')
        if not isinstance(self.provider.capabilities, ProviderCapabilities):
            raise TypeError('provider capabilities must use ProviderCapabilities')
        if (self.provider.capabilities.provider != self.provider.name
                or self.provider.capabilities.model != self.provider.model):
            raise ValueError('provider identity does not match its declared capabilities')
        self.asset_store = asset_store if asset_store is not None else FakeTOS(self.root / 'fake-tos')
        if not isinstance(self.asset_store, AssetStore):
            raise TypeError('asset_store must implement the AssetStore contract')
        if self.asset_store.is_mock is not True:
            raise ValueError('P3C permits FakeTOS only; real object storage remains disabled until P3E')
        if type(asset_url_ttl_seconds) is not int or not 60 <= asset_url_ttl_seconds <= 7 * 86400:
            raise ValueError('asset URL TTL must be between 60 seconds and 7 days')
        if isinstance(result_url_hosts, str):
            raise TypeError('result_url_hosts must be an iterable of exact host names')
        self.asset_url_ttl_seconds = asset_url_ttl_seconds
        self.result_url_hosts = frozenset(result_url_hosts)
        if any(not isinstance(host, str) or not host for host in self.result_url_hosts):
            raise ValueError('result_url_hosts must contain exact non-empty host names')
        self.download_opener = download_opener
        if type(budget_units) is not int or budget_units < 1 or not 0 <= poll_interval <= 60:
            raise ValueError('invalid simulation settings')
        self.budget_units, self.poll_interval = budget_units, poll_interval
        initialize_database(self.root / 'engine.db')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / 'engine.db', timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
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
                              VALUES (?,?,?,?,?,?,?,?,?)''', (job_id, 'queued', int(self.provider.is_mock), str(version.relative_to(self.root)),
                              canonical(frozen).decode(), frozen['sha256'], digest(input_path), now, now))
            return job_id

    def reconcile_storage(self, grace_seconds=3600):
        """Remove stale job temporaries/orphan directories and report artifact integrity."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            return scan_storage(self.root, self.root / 'engine.db', grace_seconds)

    def _get(self, job_id):
        with self.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            result = dict(row)
            attempt = db.execute('SELECT * FROM attempts WHERE id=?', (row['active_attempt_id'],)).fetchone()
            result['attempt'] = dict(attempt) if attempt else None
            return result

    def get(self, job_id):
        """Return job state with temporary result URLs redacted for CLI/UI safety."""
        result = self._get(job_id)
        if result['attempt'] and result['attempt'].get('result_uri'):
            result['attempt']['result_uri'] = '[redacted]'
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
        db.execute("UPDATE attempts SET state='submission_unknown',error='submission interrupted',error_code='SUBMISSION_INTERRUPTED',error_category='submission' WHERE state='submitting'")
        db.execute("UPDATE jobs SET phase='submission_unknown',error='submission interrupted',updated_at=? WHERE phase='submitting'", (time.time(),))

    def tick(self):
        """Perform one due operation using mock-only provider and object-store adapters."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            self._mark_terminal_assets_for_cleanup()
            self._cleanup_pending_assets()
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

    def _upload_asset(
        self, path, *, purpose, job_id=None, mime_type, extension,
        width=None, height=None, duration_ms=None,
    ):
        path = Path(path).resolve(strict=True)
        checksum = digest(path)
        if purpose == 'dance_cache':
            if job_id is not None:
                raise ValueError('dance cache assets cannot belong to a job')
            object_key = f'cache/dance/{checksum}'
        elif purpose == 'job_input' and job_id:
            object_key = f'jobs/{job_id}/reference-{checksum}{extension}'
        else:
            raise ValueError('invalid asset object purpose')

        stored = self.asset_store.put_file(path, object_key, mime_type)
        if not isinstance(stored, StoredObject):
            raise TypeError('asset store must return StoredObject')
        expected = (object_key, checksum, path.stat().st_size, mime_type)
        actual = (stored.object_key, stored.sha256, stored.size_bytes, stored.mime_type)
        if actual != expected:
            raise ValueError('asset store returned mismatched object metadata')

        with self.db() as db:
            row = db.execute(
                'SELECT sha256,size_bytes,mime_type,purpose,job_id FROM asset_objects WHERE object_key=?',
                (object_key,),
            ).fetchone()
            expected_row = (checksum, stored.size_bytes, mime_type, purpose, job_id)
            if row is not None and tuple(row) != expected_row:
                raise ValueError('asset database metadata conflicts with object')
            db.execute(
                """INSERT OR IGNORE INTO asset_objects(
                    object_key,sha256,size_bytes,mime_type,purpose,job_id,created_at,delete_pending
                ) VALUES (?,?,?,?,?,?,?,0)""",
                (object_key, checksum, stored.size_bytes, mime_type, purpose, job_id, time.time()),
            )

        signed = self.asset_store.presign_get(object_key, self.asset_url_ttl_seconds)
        if not isinstance(signed, PresignedGet):
            raise TypeError('asset store must return PresignedGet')
        return AssetReference(
            uri=signed.uri,
            sha256=checksum,
            mime_type=mime_type,
            size_bytes=stored.size_bytes,
            width=width,
            height=height,
            duration_ms=duration_ms,
        )

    def _request(self, job_id, config, prepared_path, dance_path):
        if not self.provider.is_mock:
            raise ValueError('real provider requests are disabled until P3E')
        image_path = Path(prepared_path).resolve(strict=True)
        dance_path = Path(dance_path).resolve(strict=True)
        with Image.open(image_path) as image:
            image.load()
            width, height = image.size
        dance = probe_video(dance_path)
        suffix = dance_path.suffix.lower()
        mime_type = {
            '.mp4': 'video/mp4',
            '.mov': 'video/quicktime',
            '.webm': 'video/webm',
        }.get(suffix)
        if mime_type is None:
            mime_type = mimetypes.guess_type(dance_path.name)[0]
        if not mime_type:
            raise ValueError('cannot determine dance asset MIME type')
        extension = {
            'video/mp4': '.mp4',
            'video/quicktime': '.mov',
            'video/webm': '.webm',
        }.get(mime_type, '.bin')
        image_asset = self._upload_asset(
            image_path, purpose='job_input', job_id=job_id,
            mime_type='image/png', extension='.png', width=width, height=height,
        )
        dance_asset = self._upload_asset(
            dance_path, purpose='dance_cache', mime_type=mime_type,
            extension=extension, width=dance['width'], height=dance['height'],
            duration_ms=round(dance['duration_seconds'] * 1000),
        )
        return GenerationRequest(
            correlation_id=job_id,
            model_id=self.provider.model,
            api_version='local-v1',
            region=self.provider.account_scope,
            image=image_asset,
            dance=dance_asset,
            options={},
        )

    def _cleanup_pending_assets(self):
        """Retry deletions only for per-job input objects known to be terminal."""
        with self.db() as db:
            rows = db.execute(
                "SELECT object_key FROM asset_objects WHERE purpose='job_input' AND delete_pending=1"
            ).fetchall()
        errors = []
        for row in rows:
            object_key = row['object_key']
            try:
                self.asset_store.delete(object_key)
            except Exception as exc:
                errors.append({'object_key': object_key, 'error': type(exc).__name__})
                continue
            with self.db() as db:
                db.execute(
                    "DELETE FROM asset_objects WHERE object_key=? AND delete_pending=1",
                    (object_key,),
                )
        return errors

    def _mark_terminal_assets_for_cleanup(self):
        with self.db() as db:
            db.execute(
                """UPDATE asset_objects SET delete_pending=1
                   WHERE purpose='job_input' AND job_id IN (
                       SELECT j.id FROM jobs j
                       LEFT JOIN attempts a ON a.id=j.active_attempt_id
                       WHERE j.phase IN ('downloading','rendering','render_paused','succeeded','failed','cancelled')
                         AND coalesce(a.state,'') NOT IN
                             ('submitting','accepted','polling','submission_unknown','unavailable','cancel_pending')
                   )"""
            )

    def _mark_job_assets_for_cleanup(self, job_id):
        with self.db() as db:
            db.execute(
                "UPDATE asset_objects SET delete_pending=1 WHERE job_id=? AND purpose='job_input'",
                (job_id,),
            )
        return self._cleanup_pending_assets()

    def reconcile_assets(self):
        """Retry terminal-job cleanup and remove untracked per-job upload orphans."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            self._mark_terminal_assets_for_cleanup()
            errors = self._cleanup_pending_assets()
            with self.db() as db:
                known = {
                    row['object_key']
                    for row in db.execute("SELECT object_key FROM asset_objects")
                }
            removed_orphans = []
            removed_orphan_cache = []
            for prefix, removed in (
                ('jobs/', removed_orphans),
                ('cache/dance/', removed_orphan_cache),
            ):
                for object_key in self.asset_store.list_keys(prefix):
                    if object_key in known:
                        continue
                    try:
                        self.asset_store.delete(object_key)
                        removed.append(object_key)
                    except Exception as exc:
                        errors.append({'object_key': object_key, 'error': type(exc).__name__})
            return {
                'removed_orphan_objects': removed_orphans,
                'removed_orphan_cache_objects': removed_orphan_cache,
                'cleanup_errors': errors,
            }

    def _prepare_submit(self, job_id):
        job = self._get(job_id)
        folder = self.root / 'jobs' / job_id
        try:
            version = self.root / job['template_path']
            config, frozen = _load(version)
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
            dance_path = version / config['assets']['dance']['path']
            request = self._request(job_id, config, output, dance_path)
            # Provider validation is local-only and occurs before reserving/submitting.
            self.provider.validate(request)
        except Exception as exc:
            self._mark_job_assets_for_cleanup(job_id)
            with self.db() as db:
                db.execute("UPDATE jobs SET phase='failed',error=?,updated_at=? WHERE id=? AND phase='preparing'", (type(exc).__name__, time.time(), job_id))
            return

        attempt = uuid4().hex
        changed = 0
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            reserved = db.execute('SELECT coalesce(sum(reserved_units),0) FROM attempts').fetchone()[0]
            if reserved + 1 <= self.budget_units:
                changed = db.execute("UPDATE jobs SET phase='submitting',active_attempt_id=?,prepared_hash=?,updated_at=? WHERE id=? AND phase='preparing' AND cancel_requested=0",
                                     (attempt, prepared_hash, time.time(), job_id)).rowcount
                if changed:
                    db.execute('''INSERT INTO attempts(
                        id,job_id,provider,model,account_scope,state,reserved_units,provider_status
                    ) VALUES (?,?,?,?,?,?,1,'submitting')''',
                               (attempt, job_id, self.provider.name, request.model_id, self.provider.account_scope, 'submitting'))

        if not changed:
            self._mark_job_assets_for_cleanup(job_id)
            return

        # No SQLite transaction spans the external call. Any ambiguous outcome is durable
        # and blocks automatic resubmission until explicit reconciliation.
        try:
            outcome = self.provider.submit(request)
        except Rejected:
            outcome = SubmissionRejected('REJECTED', 'provider confirmed rejection', retryable=False)
        except Exception as exc:
            outcome = SubmissionUnknown(type(exc).__name__)

        if isinstance(outcome, SubmissionAccepted):
            with self.db() as db:
                db.execute("""UPDATE attempts SET remote_id=?,provider_request_id=?,provider_status='accepted',
                    state='accepted',next_poll_at=?,error=NULL,error_code=NULL,error_category=NULL WHERE id=?""",
                    (outcome.remote_id, outcome.provider_request_id, time.time(), attempt))
                self._phase(db, job_id, 'polling')
        elif isinstance(outcome, SubmissionRejected):
            with self.db() as db:
                db.execute("""UPDATE attempts SET state='rejected',provider_status='rejected',reserved_units=0,
                    error=?,error_code=?,error_category='submission' WHERE id=?""",
                    (outcome.code, outcome.code, attempt))
                self._phase(db, job_id, 'failed', outcome.code)
            self._mark_job_assets_for_cleanup(job_id)
        else:
            # SubmissionUnknown and malformed provider responses both require manual review.
            with self.db() as db:
                db.execute("""UPDATE attempts SET state='submission_unknown',provider_status='unknown',
                    error='submission outcome unknown',error_code='SUBMISSION_UNKNOWN',
                    error_category='submission' WHERE id=?""", (attempt,))
                self._phase(db, job_id, 'submission_unknown', 'submission outcome unknown')

    def _poll(self, job_id):
        job = self._get(job_id)
        attempt = job['attempt']
        remote = RemoteTaskRef(
            provider=attempt['provider'],
            account_scope=attempt['account_scope'],
            remote_id=attempt['remote_id'],
        )

        # A provider must explicitly advertise cancellation support before Workflow
        # attempts remote cancellation. Unsupported/unknown means continue polling.
        if job['cancel_requested'] and self.provider.capabilities.supports_cancel is True:
            try:
                cancellation = self.provider.cancel(remote)
            except Exception as exc:
                cancellation = None
                with self.db() as db:
                    db.execute("UPDATE attempts SET error=?,error_code='CANCEL_ERROR',error_category='cancel' WHERE id=?",
                               (type(exc).__name__, attempt['id']))
            if isinstance(cancellation, Cancelled):
                with self.db() as db:
                    db.execute("UPDATE attempts SET state='cancelled',provider_status='cancelled',reserved_units=0 WHERE id=?", (attempt['id'],))
                    self._phase(db, job_id, 'cancelled')
                self._mark_job_assets_for_cleanup(job_id)
                return
            if isinstance(cancellation, CancelPending):
                with self.db() as db:
                    db.execute("UPDATE attempts SET state='cancel_pending',provider_status=?,next_poll_at=? WHERE id=?",
                               (cancellation.raw_status, time.time() + self.poll_interval, attempt['id']))
                return
            if isinstance(cancellation, CancelRejected):
                with self.db() as db:
                    db.execute("UPDATE attempts SET error=?,error_code=?,error_category='cancel' WHERE id=?",
                               (cancellation.code, cancellation.code, attempt['id']))
            # CancelUnsupported or an unknown response does not imply remote termination.

        try:
            status = self.provider.poll(remote)
        except Exception as exc:
            status = PollUnknown(type(exc).__name__)
        if not isinstance(status, (PollPending, PollReady, PollFailed, PollCancelled, PollUnavailable, PollUnknown)):
            status = PollUnknown('invalid_provider_response')

        if isinstance(status, PollReady):
            expiry = status.expires_at.timestamp() if status.expires_at else None
            with self.db() as db:
                db.execute("""UPDATE attempts SET state='ready',provider_status='ready',result_uri=?,
                    result_expires_at=?,reserved_units=0,error=NULL,error_code=NULL,error_category=NULL WHERE id=?""",
                    (status.result_uri, expiry, attempt['id']))
                self._phase(db, job_id, 'downloading')
            self._mark_job_assets_for_cleanup(job_id)
        elif isinstance(status, PollFailed):
            with self.db() as db:
                db.execute("""UPDATE attempts SET state='failed',provider_status='failed',reserved_units=0,
                    error=?,error_code=?,error_category='remote_failure' WHERE id=?""",
                    (status.code, status.code, attempt['id']))
                self._phase(db, job_id, 'failed', status.code)
            self._mark_job_assets_for_cleanup(job_id)
        elif isinstance(status, PollCancelled):
            with self.db() as db:
                db.execute("UPDATE attempts SET state='cancelled',provider_status='cancelled',reserved_units=0 WHERE id=?", (attempt['id'],))
                self._phase(db, job_id, 'cancelled')
            self._mark_job_assets_for_cleanup(job_id)
        elif isinstance(status, PollUnavailable):
            # Unavailable does not prove remote termination: retain the reservation.
            with self.db() as db:
                db.execute("UPDATE attempts SET state='unavailable',provider_status='unavailable',error='remote result unavailable',error_code='RESULT_UNAVAILABLE',error_category='poll' WHERE id=?", (attempt['id'],))
                self._phase(db, job_id, 'result_unavailable', 'remote result unavailable')
        else:
            raw_status = status.raw_status if isinstance(status, (PollPending, PollUnknown)) else 'unknown'
            delay = status.retry_after_seconds if isinstance(status, PollPending) else self.poll_interval
            delay = min(60.0, max(0.0, float(delay)))
            with self.db() as db:
                db.execute("""UPDATE attempts SET state='polling',provider_status=?,next_poll_at=?,
                    error=?,error_code=?,error_category='poll' WHERE id=?""",
                    (raw_status, time.time() + delay,
                     'unknown provider status' if isinstance(status, PollUnknown) else None,
                     'POLL_UNKNOWN' if isinstance(status, PollUnknown) else None,
                     attempt['id']))

    def reconcile(self, job_id):
        """Explicit reconciliation against a mock provider's local evidence only."""
        if not self.provider.is_mock or not callable(getattr(self.provider, 'lookup', None)):
            raise ValueError('this mock provider does not support explicit reconciliation')
        with scheduler_lock(self.root / 'scheduler.lock'):
            job = self._get(job_id)
            if job['phase'] not in ('submission_unknown', 'result_unavailable'):
                raise ValueError('job does not require reconciliation')
            ids = self.provider.lookup(job_id)
            if len(ids) > 1 or (job['attempt']['remote_id'] and ids != [job['attempt']['remote_id']]):
                raise ValueError('ambiguous remote evidence')
            with self.db() as db:
                attempt = job['attempt']['id']
                if ids:
                    db.execute("""UPDATE attempts SET remote_id=?,state='accepted',provider_status='accepted',
                        next_poll_at=0,error=NULL,error_code=NULL,error_category=NULL WHERE id=?""", (ids[0], attempt))
                    self._phase(db, job_id, 'polling')
                    outcome = 'matched_mock_request'
                else:
                    db.execute("""UPDATE attempts SET state='rejected',provider_status='rejected',
                        reserved_units=0,error='mock service confirms no submission',
                        error_code='CONFIRMED_ABSENCE',error_category='submission' WHERE id=?""", (attempt,))
                    self._phase(db, job_id, 'failed', 'mock service confirms no submission')
                    outcome = 'confirmed_mock_absence'
                db.execute('INSERT INTO resolutions(job_id,outcome,created_at) VALUES (?,?,?)', (job_id,outcome,time.time()))
            if not ids:
                self._mark_job_assets_for_cleanup(job_id)
            return outcome

    def refresh_result_url(self, job_id):
        """Refresh an expired result URL by polling the same remote task; never resubmit."""
        with scheduler_lock(self.root / 'scheduler.lock'):
            job = self._get(job_id)
            attempt = job['attempt']
            if job['phase'] != 'downloading' or not attempt or not attempt['remote_id']:
                raise ValueError('job is not waiting for a downloadable remote result')
            remote = RemoteTaskRef(
                provider=attempt['provider'],
                account_scope=attempt['account_scope'],
                remote_id=attempt['remote_id'],
            )
            try:
                status = self.provider.poll(remote)
            except Exception as exc:
                raise RuntimeError(f'result URL refresh failed: {type(exc).__name__}') from None
            if not isinstance(status, PollReady):
                raise ValueError('provider did not return a ready result URL')
            expiry = status.expires_at.timestamp() if status.expires_at else None
            with self.db() as db:
                db.execute(
                    """UPDATE attempts SET result_uri=?,result_expires_at=?,error=NULL,
                       error_code=NULL,error_category=NULL WHERE id=? AND state='ready'""",
                    (status.result_uri, expiry, attempt['id']),
                )
                self._phase(db, job_id, 'downloading')
            return status.expires_at

    def retry_local(self, job_id):
        with scheduler_lock(self.root / 'scheduler.lock'), self.db() as db:
            changed = db.execute("UPDATE jobs SET phase=CASE WHEN phase='render_paused' THEN 'rendering' ELSE phase END,error=NULL,cancel_requested=0,updated_at=? WHERE id=? AND (phase='render_paused' OR (phase IN ('downloading','rendering') AND error IS NOT NULL))", (time.time(),job_id)).rowcount
            if not changed:
                raise ValueError('not a retryable local phase')

    def _local(self, job_id, phase):
        job = self._get(job_id)
        folder = self.root / 'jobs' / job_id
        raw = folder / 'raw' / 'mock.mp4'
        output = folder / 'output' / 'mock.mp4'
        temp = None
        try:
            if phase == 'downloading':
                attempt = job['attempt']
                if not job['mock'] or not self.provider.is_mock:
                    raise ValueError('P3C local result path accepts mock providers only')
                if not attempt or attempt['state'] != 'ready' or not attempt['result_uri']:
                    raise ValueError('provider result identity is missing')
                reference = folder / 'prepared' / 'reference.png'
                if digest(reference) != job['prepared_hash']:
                    raise ValueError('reference changed')
                raw.parent.mkdir(exist_ok=True)
                temp = raw.with_name('pending.mp4')
                temp.unlink(missing_ok=True)

                # A crash after atomic publication but before the artifact DB commit
                # leaves a complete raw file. Validate and commit it rather than
                # depending on a short-lived result URL being reusable.
                if raw.is_file():
                    try:
                        probe_video(raw)
                    except Exception:
                        raw.unlink(missing_ok=True)

                if not raw.is_file():
                    result_uri = attempt['result_uri']
                    expiry = attempt.get('result_expires_at')
                    if expiry is not None and expiry <= time.time():
                        raise DownloadError('provider result URL expired; refresh is required')
                    if result_uri == f"fake://result/{attempt['remote_id']}":
                        fixture(reference, temp)
                        probe_video(temp)
                        os.replace(temp, raw)
                    elif result_uri.startswith('https://'):
                        download_to_file(
                            result_uri, temp, allowed_hosts=self.result_url_hosts,
                            opener=self.download_opener,
                        )
                        probe_video(temp)
                        os.replace(temp, raw)
                    else:
                        raise DownloadError('unsupported provider result URI scheme')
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
                output.parent.mkdir(parents=True, exist_ok=True)
                temp = output.with_name('pending.mp4')
                temp.unlink(missing_ok=True)
                render(raw, temp, config['render'], music_path)
                os.replace(temp, output)
                artifact, kind, next_phase = output, 'output', 'succeeded'
            checksum = digest(artifact)
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT OR REPLACE INTO artifacts VALUES (?,?,?)', (job_id,kind,checksum))
                if kind == 'raw':
                    db.execute('UPDATE attempts SET result_uri=NULL,result_expires_at=NULL WHERE id=?', (job['attempt']['id'],))
                cancelled = db.execute('SELECT cancel_requested FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
                self._phase(db, job_id, 'render_paused' if cancelled else next_phase)
        except Exception as exc:
            if temp is not None:
                temp.unlink(missing_ok=True)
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
