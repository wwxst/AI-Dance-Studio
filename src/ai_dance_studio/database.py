"""Versioned SQLite schema and conservative P1 -> P3B migration."""
from pathlib import Path
import os
import sqlite3

SCHEMA_VERSION = 4
BACKUP_SUFFIX = ".pre-p3b.bak"


def _tables(db):
    return {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def _create_jobs(db, table="jobs"):
    db.execute(
        f"""
        CREATE TABLE {table} (
            id TEXT PRIMARY KEY,
            phase TEXT NOT NULL,
            quality_status TEXT NOT NULL DEFAULT 'pending',
            mock INTEGER NOT NULL CHECK(mock IN (0,1)),
            template_path TEXT NOT NULL,
            snapshot_json TEXT NOT NULL,
            snapshot_hash TEXT NOT NULL,
            input_hash TEXT NOT NULL,
            prepared_hash TEXT,
            active_attempt_id TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )


def _create_attempts(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS attempts (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(id),
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            account_scope TEXT NOT NULL,
            remote_id TEXT,
            state TEXT NOT NULL,
            next_poll_at REAL NOT NULL DEFAULT 0,
            reserved_units INTEGER NOT NULL CHECK(reserved_units>=0),
            error TEXT,
            provider_status TEXT,
            provider_request_id TEXT,
            error_code TEXT,
            error_category TEXT,
            result_uri TEXT,
            result_expires_at REAL,
            estimated_cost_microusd INTEGER
                CHECK(estimated_cost_microusd IS NULL OR estimated_cost_microusd>=0),
            cost_currency TEXT,
            actual_cost_microusd INTEGER
                CHECK(actual_cost_microusd IS NULL OR actual_cost_microusd>=0),
            cost_status TEXT NOT NULL DEFAULT 'unknown',
            UNIQUE(provider, account_scope, remote_id)
        )
        """
    )


def _create_child_tables(db):
    _create_attempts(db)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS artifacts (
            job_id TEXT NOT NULL REFERENCES jobs(id),
            kind TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            PRIMARY KEY(job_id,kind)
        )
        """
    )
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS resolutions (
            id INTEGER PRIMARY KEY,
            job_id TEXT NOT NULL REFERENCES jobs(id),
            outcome TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )


def _create_asset_objects(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS asset_objects (
            object_key TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
            mime_type TEXT NOT NULL,
            purpose TEXT NOT NULL CHECK(purpose IN ('dance_cache','job_input')),
            job_id TEXT REFERENCES jobs(id),
            created_at REAL NOT NULL,
            delete_pending INTEGER NOT NULL DEFAULT 0 CHECK(delete_pending IN (0,1)),
            CHECK (
                (purpose='dance_cache' AND job_id IS NULL AND delete_pending=0)
                OR (purpose='job_input' AND job_id IS NOT NULL)
            )
        )
        """
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_asset_dance_cache_sha "
        "ON asset_objects(sha256) WHERE purpose='dance_cache'"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_asset_job_cleanup "
        "ON asset_objects(job_id,delete_pending)"
    )


def _create_paid_approvals(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS paid_approvals (
            job_id TEXT PRIMARY KEY REFERENCES jobs(id),
            estimated_cost_microusd INTEGER NOT NULL CHECK(estimated_cost_microusd>=0),
            approved_cost_microusd INTEGER NOT NULL CHECK(approved_cost_microusd>=0),
            currency TEXT NOT NULL CHECK(currency='USD'),
            approved_at REAL NOT NULL,
            CHECK(approved_cost_microusd>=estimated_cost_microusd)
        )
        """
    )


_ATTEMPT_COLUMNS = {
    "provider_status": "TEXT",
    "provider_request_id": "TEXT",
    "error_code": "TEXT",
    "error_category": "TEXT",
    "result_uri": "TEXT",
    "result_expires_at": "REAL",
    "estimated_cost_microusd": (
        "INTEGER CHECK(estimated_cost_microusd IS NULL OR estimated_cost_microusd>=0)"
    ),
    "cost_currency": "TEXT",
    "actual_cost_microusd": (
        "INTEGER CHECK(actual_cost_microusd IS NULL OR actual_cost_microusd>=0)"
    ),
    "cost_status": "TEXT NOT NULL DEFAULT 'unknown'",
}


def _backup_database(path):
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    if backup.exists():
        if os.name != 'nt':
            os.chmod(backup, 0o600)
        return backup
    source = sqlite3.connect(path, timeout=10)
    target = sqlite3.connect(backup)
    try:
        source.backup(target)
    except Exception:
        target.close()
        backup.unlink(missing_ok=True)
        raise
    else:
        target.close()
    finally:
        source.close()
    if os.name != 'nt':
        os.chmod(backup, 0o600)
    return backup


def initialize_database(path):
    """Create schema v4 or migrate legacy P1 / v2 / v3 databases atomically.

    The destructive P1 jobs-table rebuild is backed up first. The P3C v2 -> v3
    migration is additive and creates only the asset-object lifecycle table.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    if os.name != "nt":
        os.chmod(path, 0o600)
    try:
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=OFF")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = _tables(db)

        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema {version} is newer than supported schema {SCHEMA_VERSION}"
            )

        if not tables:
            db.execute("BEGIN IMMEDIATE")
            _create_jobs(db)
            _create_child_tables(db)
            _create_asset_objects(db)
            _create_paid_approvals(db)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        elif version == SCHEMA_VERSION:
            required = {
                "jobs": {"id", "mock", "phase"},
                "attempts": {"id", "job_id", "provider_status", "result_uri", "cost_status"},
                "artifacts": {"job_id", "kind", "sha256"},
                "resolutions": {"id", "job_id", "outcome", "created_at"},
                "asset_objects": {
                    "object_key", "sha256", "size_bytes", "mime_type", "purpose",
                    "job_id", "created_at", "delete_pending",
                },
                "paid_approvals": {
                    "job_id", "estimated_cost_microusd", "approved_cost_microusd",
                    "currency", "approved_at",
                },
            }
            for table, columns in required.items():
                if table not in tables or not columns.issubset(_columns(db, table)):
                    raise RuntimeError(f"database schema v4 is incomplete: {table}")
        elif version == 3:
            required = {
                "jobs": {"id", "mock", "phase"},
                "attempts": {"id", "job_id", "provider_status", "result_uri", "cost_status"},
                "artifacts": {"job_id", "kind", "sha256"},
                "resolutions": {"id", "job_id", "outcome", "created_at"},
                "asset_objects": {
                    "object_key", "sha256", "size_bytes", "mime_type", "purpose",
                    "job_id", "created_at", "delete_pending",
                },
            }
            for table, columns in required.items():
                if table not in tables or not columns.issubset(_columns(db, table)):
                    raise RuntimeError(f"database schema v3 is incomplete: {table}")
            db.execute("BEGIN IMMEDIATE")
            _create_paid_approvals(db)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        elif version == 2:
            required = {
                "jobs": {"id", "mock", "phase"},
                "attempts": {"id", "job_id", "provider_status", "result_uri", "cost_status"},
                "artifacts": {"job_id", "kind", "sha256"},
                "resolutions": {"id", "job_id", "outcome", "created_at"},
            }
            for table, columns in required.items():
                if table not in tables or not columns.issubset(_columns(db, table)):
                    raise RuntimeError(f"database schema v2 is incomplete: {table}")
            db.execute("BEGIN IMMEDIATE")
            _create_asset_objects(db)
            _create_paid_approvals(db)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        elif version == 0:
            if "jobs" not in tables:
                raise RuntimeError("legacy database is missing jobs table")
            job_columns = _columns(db, "jobs")
            expected_jobs = {
                "id", "phase", "quality_status", "mock", "template_path",
                "snapshot_json", "snapshot_hash", "input_hash", "prepared_hash",
                "active_attempt_id", "cancel_requested", "error", "created_at", "updated_at",
            }
            if not expected_jobs.issubset(job_columns):
                raise RuntimeError("legacy jobs table does not match the supported P1 schema")

            _backup_database(path)
            db.execute("BEGIN IMMEDIATE")
            _create_jobs(db, "jobs_p3b")
            db.execute(
                """
                INSERT INTO jobs_p3b (
                    id,phase,quality_status,mock,template_path,snapshot_json,
                    snapshot_hash,input_hash,prepared_hash,active_attempt_id,
                    cancel_requested,error,created_at,updated_at
                )
                SELECT
                    id,phase,quality_status,mock,template_path,snapshot_json,
                    snapshot_hash,input_hash,prepared_hash,active_attempt_id,
                    cancel_requested,error,created_at,updated_at
                FROM jobs
                """
            )
            db.execute("DROP TABLE jobs")
            db.execute("ALTER TABLE jobs_p3b RENAME TO jobs")

            if "attempts" not in tables:
                _create_attempts(db)
            else:
                columns = _columns(db, "attempts")
                for name, declaration in _ATTEMPT_COLUMNS.items():
                    if name not in columns:
                        db.execute(f"ALTER TABLE attempts ADD COLUMN {name} {declaration}")

            db.execute(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    kind TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    PRIMARY KEY(job_id,kind)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS resolutions (
                    id INTEGER PRIMARY KEY,
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    outcome TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )
            _create_asset_objects(db)
            _create_paid_approvals(db)
            violations = db.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise sqlite3.IntegrityError(
                    f"foreign key violations after P3B/P3C migration: {violations[:5]}"
                )
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.commit()
        else:
            raise RuntimeError(f"unsupported database schema version {version}")

        db.execute("PRAGMA foreign_keys=ON")
        violations = db.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"database contains foreign key violations: {violations[:5]}"
            )
    except Exception:
        if db.in_transaction:
            db.rollback()
        raise
    finally:
        db.close()
