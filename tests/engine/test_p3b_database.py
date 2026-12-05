import os
import sqlite3
import stat

import pytest

from ai_dance_studio.database import BACKUP_SUFFIX, SCHEMA_VERSION
from ai_dance_studio.workflow import Workflow


def create_legacy_database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                phase TEXT NOT NULL,
                quality_status TEXT NOT NULL DEFAULT 'pending',
                mock INTEGER NOT NULL CHECK(mock=1),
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
            );
            CREATE TABLE attempts (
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
                UNIQUE(provider, account_scope, remote_id)
            );
            CREATE TABLE artifacts (
                job_id TEXT NOT NULL REFERENCES jobs(id),
                kind TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                PRIMARY KEY(job_id,kind)
            );
            CREATE TABLE resolutions (
                id INTEGER PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id),
                outcome TEXT NOT NULL,
                created_at REAL NOT NULL
            );
        """)
        db.execute(
            """INSERT INTO jobs(
                id,phase,quality_status,mock,template_path,snapshot_json,snapshot_hash,
                input_hash,prepared_hash,active_attempt_id,cancel_requested,error,created_at,updated_at
            ) VALUES ('legacy-job','succeeded','pending',1,'templates/dance-001/v1','{}',
                      'snapshot-hash','input-hash','prepared-hash','legacy-attempt',0,NULL,1,2)"""
        )
        db.execute(
            """INSERT INTO attempts(
                id,job_id,provider,model,account_scope,remote_id,state,next_poll_at,reserved_units,error
            ) VALUES ('legacy-attempt','legacy-job','fake','offline-motion-fixture','local',
                      'legacy-remote','succeeded',0,0,NULL)"""
        )
        db.execute(
            "INSERT INTO artifacts(job_id,kind,sha256) VALUES ('legacy-job','raw','raw-hash')"
        )
        db.execute(
            "INSERT INTO resolutions(job_id,outcome,created_at) VALUES ('legacy-job','matched_mock_request',3)"
        )


def test_p3b_migration_preserves_legacy_rows_and_foreign_keys(tmp_path):
    root = tmp_path / "data"
    database = root / "engine.db"
    create_legacy_database(database)

    workflow = Workflow(root)

    state = workflow.get("legacy-job")
    assert state["phase"] == "succeeded"
    assert state["mock"] == 1
    assert state["active_attempt_id"] == "legacy-attempt"
    assert state["attempt"]["remote_id"] == "legacy-remote"
    assert state["attempt"]["state"] == "succeeded"

    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT count(*) FROM artifacts WHERE job_id='legacy-job'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM resolutions WHERE job_id='legacy-job'").fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
        assert {
            "provider_status", "provider_request_id", "error_code", "error_category",
            "result_uri", "result_expires_at", "estimated_cost_microusd",
            "cost_currency", "actual_cost_microusd", "cost_status",
        }.issubset(columns)
        # P3B removes the mock-only CHECK while retaining a strict boolean domain.
        db.execute(
            """INSERT INTO jobs(
                id,phase,mock,template_path,snapshot_json,snapshot_hash,input_hash,created_at,updated_at
            ) VALUES ('future-real-job','queued',0,'templates/x/v1','{}','s','i',4,4)"""
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """INSERT INTO jobs(
                    id,phase,mock,template_path,snapshot_json,snapshot_hash,input_hash,created_at,updated_at
                ) VALUES ('invalid-mock-job','queued',2,'templates/x/v1','{}','s','i',4,4)"""
            )

    backup = root / ("engine.db" + BACKUP_SUFFIX)
    assert backup.is_file()
    with sqlite3.connect(backup) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 0
        old_sql = old.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0]
        assert "CHECK(mock=1)" in old_sql
        assert old.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
        old_attempt_columns = {row[1] for row in old.execute("PRAGMA table_info(attempts)")}
        assert "provider_status" not in old_attempt_columns


def test_p3b_migration_is_idempotent_and_keeps_original_backup(tmp_path):
    root = tmp_path / "data"
    database = root / "engine.db"
    create_legacy_database(database)
    Workflow(root)
    backup = root / ("engine.db" + BACKUP_SUFFIX)
    original_backup = backup.read_bytes()

    reopened = Workflow(root)
    assert reopened.get("legacy-job")["phase"] == "succeeded"
    assert backup.read_bytes() == original_backup
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_new_database_uses_v4_schema_without_backup(tmp_path):
    root = tmp_path / "fresh"
    Workflow(root)
    with sqlite3.connect(root / "engine.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        sql = db.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0]
        assert "CHECK(mock IN (0,1))" in sql
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='asset_objects'").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='paid_approvals'").fetchone()[0] == 1
    assert not (root / ("engine.db" + BACKUP_SUFFIX)).exists()

@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not Windows ACLs")
def test_database_and_backup_permissions_protect_stored_result_urls(tmp_path):
    root = tmp_path / "secure"
    database = root / "engine.db"
    create_legacy_database(database)
    Workflow(root)
    for path in (database, root / ("engine.db" + BACKUP_SUFFIX)):
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode & 0o077 == 0



def test_additive_v2_to_v4_migration_preserves_jobs(tmp_path):
    root = tmp_path / "v2"
    workflow = Workflow(root)
    job = "preserved-job"
    with sqlite3.connect(root / "engine.db") as db:
        db.execute(
            """INSERT INTO jobs(
                id,phase,mock,template_path,snapshot_json,snapshot_hash,input_hash,created_at,updated_at
            ) VALUES (?, 'queued', 1, 'templates/x/v1', '{}', 's', 'i', 1, 1)""",
            (job,),
        )
        db.execute("DROP TABLE paid_approvals")
        db.execute("DROP TABLE asset_objects")
        db.execute("PRAGMA user_version=2")

    reopened = Workflow(root)
    assert reopened.get(job)["phase"] == "queued"
    with sqlite3.connect(root / "engine.db") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='asset_objects'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='paid_approvals'"
        ).fetchone()[0] == 1
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

def test_p3e_additive_v3_to_v4_migration_preserves_asset_rows(tmp_path):
    root = tmp_path / "v3"
    Workflow(root)
    database = root / "engine.db"
    with sqlite3.connect(database) as db:
        db.execute(
            """INSERT INTO jobs(
                id,phase,mock,template_path,snapshot_json,snapshot_hash,input_hash,created_at,updated_at
            ) VALUES ('existing-job','queued',1,'templates/x/v1','{}','s','i',1,1)"""
        )
        db.execute(
            """INSERT INTO asset_objects(
                object_key,sha256,size_bytes,mime_type,purpose,job_id,created_at,delete_pending
            ) VALUES ('cache/dance/hash',?,10,'video/mp4','dance_cache',NULL,1,0)""",
            ("a" * 64,),
        )
        db.execute("DROP TABLE paid_approvals")
        db.execute("PRAGMA user_version=3")

    reopened = Workflow(root)
    assert reopened.get("existing-job")["phase"] == "queued"
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute("SELECT sha256 FROM asset_objects WHERE object_key='cache/dance/hash'").fetchone()[0] == "a" * 64
        assert db.execute("SELECT count(*) FROM paid_approvals").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_newer_database_schema_is_rejected(tmp_path):
    root = tmp_path / "future"
    root.mkdir()
    with sqlite3.connect(root / "engine.db") as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError, match="newer than supported"):
        Workflow(root)
