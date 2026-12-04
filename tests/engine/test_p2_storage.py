import os
import sqlite3
import subprocess
import sys
import time

import pytest

from ai_dance_studio.workflow import Workflow, SchedulerBusy, scheduler_lock
from test_p0_template import config
from test_p0_package import draft, video
from test_p1_workflow import engine


@pytest.fixture
def completed(engine):
    w, version, photo = engine
    job = w.enqueue(version, photo)
    for _ in range(4):
        assert w.tick() == job
    assert w.get(job)["phase"] == "succeeded"
    return w, job


def test_cleanup_only_stale_temporary_and_orphan_paths(completed):
    w, job = completed
    folder = w.root / "jobs" / job
    temp_files = [
        folder / "prepared/reference.part",
        folder / "raw/pending.mp4",
        folder / "output/pending.mp4",
    ]
    for path in temp_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        os.utime(path, (time.time() - 100, time.time() - 100))
    temp_dir = folder / "output/.render-crashed"
    temp_dir.mkdir()
    (temp_dir / "partial.mp4").write_bytes(b"partial")
    os.utime(temp_dir, (time.time() - 100, time.time() - 100))
    orphan = w.root / "jobs/orphan-job/input"
    orphan.mkdir(parents=True)
    (orphan / "photo").write_bytes(b"orphan")
    os.utime(orphan.parent, (time.time() - 100, time.time() - 100))

    report = w.reconcile_storage(grace_seconds=0)
    assert len(report["removed_temp_files"]) == 3
    assert report["removed_temp_dirs"] == ["output/.render-crashed"]
    assert report["removed_orphan_jobs"] == ["orphan-job"]
    assert not report["missing_artifacts"] and not report["corrupt_artifacts"]
    assert (folder / "input/person").is_file()
    assert (folder / "raw/mock.mp4").is_file()
    assert (folder / "output/mock.mp4").is_file()


def test_reports_missing_and_corrupt_artifacts(completed):
    w, job = completed
    folder = w.root / "jobs" / job
    (folder / "raw/mock.mp4").unlink()
    (folder / "output/mock.mp4").write_bytes(b"tampered")
    report = w.reconcile_storage(grace_seconds=3600)
    assert report["missing_artifacts"] == [{"job_id": job, "kind": "raw"}]
    assert report["corrupt_artifacts"] == [{"job_id": job, "kind": "output"}]
    with pytest.raises(ValueError, match="output missing or changed"):
        w.result(job)


def test_interrupted_enqueue_orphan_is_recoverable(engine):
    w, version, photo = engine
    script = '''import os,sys
import ai_dance_studio.workflow as module
from ai_dance_studio.workflow import Workflow
original=module._copy
def crash(source,destination,limit):
    original(source,destination,limit)
    os._exit(95)
module._copy=crash
Workflow(sys.argv[1],poll_interval=0).enqueue(sys.argv[2],sys.argv[3])
'''
    env = dict(os.environ, PYTHONPATH=os.path.abspath("src"))
    result = subprocess.run([sys.executable, "-c", script, str(w.root), str(version), str(photo)],
                            env=env, timeout=20)
    assert result.returncode == 95
    report = Workflow(w.root, poll_interval=0).reconcile_storage(grace_seconds=0)
    assert len(report["removed_orphan_jobs"]) == 1
    with sqlite3.connect(w.root / "engine.db") as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0


def test_crash_after_raw_rename_before_artifact_commit(engine):
    w, version, photo = engine
    job = w.enqueue(version, photo)
    assert w.tick() == job
    assert w.tick() == job
    script = '''import os,sys
import ai_dance_studio.workflow as module
from ai_dance_studio.workflow import Workflow
original=module.digest
def crash(path):
    if path.name == "mock.mp4" and path.parent.name == "raw":
        os._exit(93)
    return original(path)
module.digest=crash
Workflow(sys.argv[1],poll_interval=0).tick()
os._exit(92)
'''
    env = dict(os.environ, PYTHONPATH=os.path.abspath("src"))
    result = subprocess.run([sys.executable, "-c", script, str(w.root)], env=env, timeout=20)
    assert result.returncode == 93
    folder = w.root / "jobs" / job
    assert (folder / "raw/mock.mp4").is_file()
    with sqlite3.connect(w.root / "engine.db") as db:
        assert db.execute("SELECT count(*) FROM artifacts WHERE job_id=? AND kind='raw'", (job,)).fetchone()[0] == 0
    w = Workflow(w.root, poll_interval=0)
    assert w.tick() == job and w.get(job)["phase"] == "rendering"
    assert w.tick() == job and w.get(job)["phase"] == "succeeded"
    assert w.result(job).is_file() and w.provider.count() == 1



def test_interrupted_enqueue_disk_full_reaps_partial_job(engine, monkeypatch):
    import ai_dance_studio.workflow as module

    w, version, photo = engine

    def partial_copy(source, destination, limit):
        destination.write_bytes(b"partial input before disk full")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module, "_copy", partial_copy)
    with pytest.raises(OSError, match="No space left"):
        w.enqueue(version, photo)

    report = w.reconcile_storage(grace_seconds=0)
    assert len(report["removed_orphan_jobs"]) == 1
    with sqlite3.connect(w.root / "engine.db") as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    assert w.provider.count() == 0


def test_crash_after_output_rename_before_artifact_commit(engine):
    w, version, photo = engine
    job = w.enqueue(version, photo)
    for _ in range(3):
        assert w.tick() == job

    script = '''import os,sys
import ai_dance_studio.workflow as module
from ai_dance_studio.workflow import Workflow
original=module.digest
def crash(path):
    if path.name == "mock.mp4" and path.parent.name == "output":
        os._exit(96)
    return original(path)
module.digest=crash
Workflow(sys.argv[1],poll_interval=0).tick()
os._exit(92)
'''
    env = dict(os.environ, PYTHONPATH=os.path.abspath("src"))
    result = subprocess.run([sys.executable, "-c", script, str(w.root)], env=env, timeout=30)
    assert result.returncode == 96

    folder = w.root / "jobs" / job
    assert (folder / "output/mock.mp4").is_file()
    with sqlite3.connect(w.root / "engine.db") as db:
        assert db.execute(
            "SELECT count(*) FROM artifacts WHERE job_id=? AND kind='output'", (job,)
        ).fetchone()[0] == 0

    w = Workflow(w.root, poll_interval=0)
    assert w.tick() == job
    assert w.get(job)["phase"] == "succeeded"
    assert w.result(job).is_file()
    assert w.provider.count() == 1

def test_committed_artifacts_survive_process_exit(completed):
    w, job = completed
    script = '''import os,sys
from ai_dance_studio.workflow import Workflow
w=Workflow(sys.argv[1],poll_interval=0)
assert w.get(sys.argv[2])["phase"] == "succeeded"
assert w.result(sys.argv[2]).is_file()
os._exit(94)
'''
    env = dict(os.environ, PYTHONPATH=os.path.abspath("src"))
    result = subprocess.run([sys.executable, "-c", script, str(w.root), job], env=env, timeout=20)
    assert result.returncode == 94
    reopened = Workflow(w.root, poll_interval=0)
    assert reopened.get(job)["phase"] == "succeeded"
    assert reopened.result(job).is_file()
    assert reopened.provider.count() == 1


def test_enqueue_and_storage_reconcile_share_scheduler_lock(engine):
    w, version, photo = engine
    with scheduler_lock(w.root / "scheduler.lock"):
        with pytest.raises(SchedulerBusy):
            w.enqueue(version, photo)
        with pytest.raises(SchedulerBusy):
            w.reconcile_storage(grace_seconds=0)


def test_invalid_storage_grace_rejected(engine):
    w, _, _ = engine
    with pytest.raises(ValueError):
        w.reconcile_storage(grace_seconds=-1)
    with pytest.raises(ValueError):
        w.reconcile_storage(grace_seconds=float("nan"))
