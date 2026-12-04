"""Conservative filesystem/SQLite reconciliation for local job artifacts."""
import hashlib
import math
import os
import shutil
import sqlite3
import time
from pathlib import Path

ARTIFACT_PATHS = {
    "raw": Path("raw") / "mock.mp4",
    "output": Path("output") / "mock.mp4",
}


def _sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def reconcile_storage(root, database, grace_seconds=3600):
    """Clean only stale temporary/orphan job files; never delete referenced artifacts.

    Artifact problems are reported, not silently repaired or regenerated. The caller
    must hold the workflow's exclusive scheduler lock for the whole operation.
    """
    try:
        valid_grace = (not isinstance(grace_seconds, bool)
                       and isinstance(grace_seconds, (int, float))
                       and math.isfinite(float(grace_seconds))
                       and 0 <= grace_seconds <= 7 * 86400)
    except (OverflowError, ValueError):
        valid_grace = False
    if not valid_grace:
        raise ValueError("grace_seconds must be between 0 and 7 days")
    root = Path(root).resolve()
    jobs_root = root / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database) as db:
        job_modes = dict(db.execute("SELECT id,mock FROM jobs"))
        job_ids = set(job_modes)
        artifacts = list(db.execute("SELECT job_id,kind,sha256 FROM artifacts"))

    # Zero grace explicitly means immediate cleanup; using a wall-clock cutoff
    # can miss freshly created paths on filesystems with coarse/future mtimes.
    cutoff = float('inf') if grace_seconds == 0 else time.time() - grace_seconds
    report = {
        "removed_orphan_jobs": [],
        "removed_temp_dirs": [],
        "removed_temp_files": [],
        "missing_artifacts": [],
        "corrupt_artifacts": [],
        "unknown_artifacts": [],
    }

    for job_dir in jobs_root.iterdir():
        if job_dir.is_symlink() or not job_dir.is_dir():
            continue
        if job_dir.name not in job_ids:
            if job_dir.stat().st_mtime <= cutoff:
                shutil.rmtree(job_dir)
                report["removed_orphan_jobs"].append(job_dir.name)
            continue

        for current, directories, files in os.walk(job_dir, topdown=True, followlinks=False):
            parent = Path(current)
            keep = []
            for name in directories:
                child = parent / name
                if child.is_symlink():
                    continue
                if name.startswith(".render-") and child.stat().st_mtime <= cutoff:
                    shutil.rmtree(child)
                    report["removed_temp_dirs"].append(child.relative_to(job_dir).as_posix())
                else:
                    keep.append(name)
            directories[:] = keep
            for name in files:
                child = parent / name
                if child.is_symlink() or not (name.endswith(".part") or name == "pending.mp4"):
                    continue
                if child.stat().st_mtime <= cutoff:
                    child.unlink()
                    report["removed_temp_files"].append(child.relative_to(job_dir).as_posix())

    for job_id, kind, expected_hash in artifacts:
        relative = ARTIFACT_PATHS.get(kind)
        if relative is None:
            report["unknown_artifacts"].append({"job_id": job_id, "kind": kind})
            continue
        if Path(job_id).name != job_id or "/" in job_id or "\\" in job_id:
            report["missing_artifacts"].append({"job_id": job_id, "kind": kind})
            continue
        if not job_modes.get(job_id, 1):
            relative = relative.with_name("provider.mp4")
        path = jobs_root / job_id / relative
        if path.is_symlink() or not path.is_file():
            report["missing_artifacts"].append({"job_id": job_id, "kind": kind})
            continue
        if _sha256(path) != expected_hash:
            report["corrupt_artifacts"].append({"job_id": job_id, "kind": kind})
    return report
