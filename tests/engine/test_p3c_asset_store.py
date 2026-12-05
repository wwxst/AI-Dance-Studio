import hashlib
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit, urlunsplit

import pytest
from PIL import Image

from ai_dance_studio.asset_store import FakeTOS
from ai_dance_studio.model import FakeProvider
from ai_dance_studio.package import freeze_draft
from ai_dance_studio.provider import PollReady, SubmissionUnknown
from ai_dance_studio.workflow import Workflow
from test_p0_template import config
from test_p0_package import draft, video


@pytest.fixture
def asset_fixture(config, draft, video, tmp_path):
    root = tmp_path / "data"
    version = freeze_draft(config, draft, root / "templates")
    photo = tmp_path / "person.png"
    Image.new("RGB", (100, 200), "red").save(photo)
    return root, version, photo


class CapturingFakeProvider(FakeProvider):
    def __init__(self, database):
        super().__init__(database)
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return super().submit(request)


class UrlResultProvider(FakeProvider):
    def __init__(self, database, result_uri):
        super().__init__(database)
        self.result_uri = result_uri
        self.submit_calls = 0

    def submit(self, request):
        self.submit_calls += 1
        return super().submit(request)

    def poll(self, remote_task):
        return PollReady(self.result_uri)


class MemoryResponse:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status
        self.headers = {
            "Content-Length": str(len(body)),
            "Content-Type": "video/mp4",
        }
        self.offset = 0
        self.closed = False

    def read(self, size=-1):
        if size < 0:
            size = len(self.body)
        chunk = self.body[self.offset:self.offset + size]
        self.offset += len(chunk)
        return chunk

    def close(self):
        self.closed = True


class SequenceOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def open(self, request, timeout):
        self.calls += 1
        return self.responses.pop(0)


class FlakyDeleteTOS(FakeTOS):
    def __init__(self, root):
        super().__init__(root)
        self.fail_delete_once = True

    def delete(self, object_key):
        if object_key.startswith("jobs/") and self.fail_delete_once:
            self.fail_delete_once = False
            raise OSError("simulated object-store delete failure")
        return super().delete(object_key)


def test_fake_tos_upload_is_idempotent_and_signed_url_survives_restart(tmp_path):
    source = tmp_path / "asset.png"
    source.write_bytes(b"synthetic image bytes")
    store = FakeTOS(tmp_path / "tos")
    first = store.put_file(source, "jobs/job-1/person.png", "image/png")
    second = store.put_file(source, "jobs/job-1/person.png", "image/png")

    assert first == second
    signed = store.presign_get(first.object_key, 60)
    assert store.read_presigned(signed.uri) == source.read_bytes()
    assert signed.expires_at.tzinfo is not None
    assert signed.uri not in repr(signed)

    reopened = FakeTOS(tmp_path / "tos")
    assert reopened.read_presigned(signed.uri) == source.read_bytes()


def test_fake_tos_rejects_traversal_expiry_and_tampered_signatures(tmp_path):
    source = tmp_path / "asset.bin"
    source.write_bytes(b"payload")
    store = FakeTOS(tmp_path / "tos")
    for key in ("../escape", "/absolute", "a//b", "a/./b", "a\\b"):
        with pytest.raises(ValueError, match="object key"):
            store.put_file(source, key, "application/octet-stream")

    stored = store.put_file(source, "safe/object", "application/octet-stream")
    signed = store.presign_get(stored.object_key, 60)
    parsed = urlsplit(signed.uri)
    query = parse_qs(parsed.query)
    bad_signature = query["signature"][0][:-1] + ("0" if query["signature"][0][-1] != "0" else "1")
    tampered = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                           f"expires={query['expires'][0]}&signature={bad_signature}", ""))
    with pytest.raises(ValueError, match="signature"):
        store.read_presigned(tampered)

    expired = urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                          "expires=1&signature=invalid", ""))
    with pytest.raises(ValueError, match="expired"):
        store.read_presigned(expired)

    with pytest.raises(ValueError, match="TTL"):
        store.presign_get(stored.object_key, 59)
    with pytest.raises(ValueError, match="TTL"):
        store.presign_get(stored.object_key, 7 * 86400 + 1)


def test_fake_tos_does_not_overwrite_different_content(tmp_path):
    store = FakeTOS(tmp_path / "tos")
    one, two = tmp_path / "one", tmp_path / "two"
    one.write_bytes(b"first")
    two.write_bytes(b"second")
    store.put_file(one, "cache/object", "application/octet-stream")
    with pytest.raises(ValueError, match="different bytes"):
        store.put_file(two, "cache/object", "application/octet-stream")


def test_fake_tos_signed_read_detects_local_object_tampering(tmp_path):
    source = tmp_path / "asset.bin"
    source.write_bytes(b"original")
    store = FakeTOS(tmp_path / "tos")
    stored = store.put_file(source, "jobs/job-1/asset.bin", "application/octet-stream")
    signed = store.presign_get(stored.object_key, 60)
    object_path = store._path(stored.object_key)
    object_path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="integrity"):
        store.read_presigned(signed.uri)
    with pytest.raises(ValueError, match="integrity"):
        store.presign_get(stored.object_key, 60)


def test_workflow_uploads_signed_assets_and_records_hashes(asset_fixture):
    root, version, photo = asset_fixture
    provider = CapturingFakeProvider(root / "remote.db")
    workflow = Workflow(root, provider=provider, poll_interval=0)
    job = workflow.enqueue(version, photo)

    assert workflow.tick() == job
    request = provider.requests[0]
    image_url = request.image.uri
    dance_url = request.dance.uri
    assert image_url.startswith("https://fake-tos.local/jobs/")
    assert dance_url.startswith("https://fake-tos.local/cache/dance/")
    assert workflow.asset_store.read_presigned(image_url) == (
        root / "jobs" / job / "prepared" / "reference.png"
    ).read_bytes()
    dance_path = version / "assets" / "dance.mp4"
    assert workflow.asset_store.read_presigned(dance_url) == dance_path.read_bytes()
    assert request.image.sha256 == hashlib.sha256(
        workflow.asset_store.read_presigned(image_url)
    ).hexdigest()

    with sqlite3.connect(root / "engine.db") as db:
        rows = db.execute(
            "SELECT purpose,job_id,sha256,delete_pending FROM asset_objects ORDER BY purpose"
        ).fetchall()
    assert rows == [
        ("dance_cache", None, request.dance.sha256, 0),
        ("job_input", job, request.image.sha256, 0),
    ]


def test_dance_asset_is_cached_by_sha_and_job_images_are_isolated(asset_fixture):
    root, version, photo = asset_fixture
    provider = CapturingFakeProvider(root / "remote.db")
    workflow = Workflow(root, provider=provider, poll_interval=0)
    first = workflow.enqueue(version, photo)
    second = workflow.enqueue(version, photo)

    for _ in range(4):
        assert workflow.tick() == first
    assert workflow.get(first)["phase"] == "succeeded"
    assert workflow.tick() == second

    first_request, second_request = provider.requests
    first_image_path = urlsplit(first_request.image.uri).path
    second_image_path = urlsplit(second_request.image.uri).path
    assert first_image_path != second_image_path
    assert urlsplit(first_request.dance.uri).path == urlsplit(second_request.dance.uri).path
    assert len(workflow.asset_store.list_keys("cache/dance/")) == 1
    assert len(workflow.asset_store.list_keys("jobs/")) == 1
    assert first in first_image_path and second in second_image_path


def test_terminal_job_image_cleanup_retries_after_store_error(asset_fixture):
    root, version, photo = asset_fixture
    store = FlakyDeleteTOS(root / "fake-tos")
    workflow = Workflow(root, asset_store=store, poll_interval=0)
    job = workflow.enqueue(version, photo)
    workflow.tick()
    workflow.tick()

    assert workflow.get(job)["phase"] == "downloading"
    remaining = store.list_keys("jobs/")
    assert len(remaining) == 1
    with sqlite3.connect(root / "engine.db") as db:
        assert db.execute(
            "SELECT delete_pending FROM asset_objects WHERE purpose='job_input'"
        ).fetchone()[0] == 1

    report = workflow.reconcile_assets()
    assert report == {"removed_orphan_objects": [], "removed_orphan_cache_objects": [], "cleanup_errors": []}
    assert store.list_keys("jobs/") == ()
    with sqlite3.connect(root / "engine.db") as db:
        assert db.execute(
            "SELECT count(*) FROM asset_objects WHERE purpose='job_input'"
        ).fetchone()[0] == 0
    assert len(store.list_keys("cache/dance/")) == 1


def test_unknown_submission_keeps_job_input_object(asset_fixture):
    root, version, photo = asset_fixture

    class LostResponseProvider(FakeProvider):
        def submit(self, request):
            super().submit(request)
            raise TimeoutError("response lost")

    provider = LostResponseProvider(root / "remote.db")
    workflow = Workflow(root, provider=provider, poll_interval=0)
    job = workflow.enqueue(version, photo)
    workflow.tick()

    assert workflow.get(job)["phase"] == "submission_unknown"
    assert len(workflow.asset_store.list_keys("jobs/")) == 1
    with sqlite3.connect(root / "engine.db") as db:
        row = db.execute(
            "SELECT delete_pending FROM asset_objects WHERE purpose='job_input'"
        ).fetchone()
    assert row == (0,)
    assert workflow.reconcile_assets()["removed_orphan_objects"] == []


def test_asset_reconciliation_removes_untracked_job_uploads(asset_fixture):
    root, _, _ = asset_fixture
    workflow = Workflow(root, poll_interval=0)
    orphan = root / "orphan.png"
    orphan.write_bytes(b"orphaned upload")
    workflow.asset_store.put_file(orphan, "jobs/crashed-job/person.png", "image/png")
    workflow.asset_store.put_file(orphan, "cache/dance/orphan-hash", "video/mp4")

    report = workflow.reconcile_assets()
    assert report == {
        "removed_orphan_objects": ["jobs/crashed-job/person.png"],
        "removed_orphan_cache_objects": ["cache/dance/orphan-hash"],
        "cleanup_errors": [],
    }
    assert workflow.asset_store.list_keys("jobs/") == ()


def test_workflow_downloads_https_result_with_exact_host_allowlist(asset_fixture):
    root, version, photo = asset_fixture
    result_bytes = (version / "assets" / "dance.mp4").read_bytes()
    provider = UrlResultProvider(root / "remote.db", "https://cdn.example.test/result.mp4?sig=private")
    opener = SequenceOpener([MemoryResponse(result_bytes)])
    workflow = Workflow(
        root, provider=provider, poll_interval=0,
        result_url_hosts={"cdn.example.test"}, download_opener=opener,
    )
    job = workflow.enqueue(version, photo)

    workflow.tick()
    workflow.tick()
    assert workflow.get(job)["phase"] == "downloading"
    workflow.tick()

    raw = root / "jobs" / job / "raw" / "mock.mp4"
    assert raw.read_bytes() == result_bytes
    assert workflow.get(job)["phase"] == "rendering"
    assert workflow._get(job)["attempt"]["result_uri"] is None
    assert provider.submit_calls == 1
    assert opener.calls == 1


def test_https_download_failure_can_retry_without_resubmission(asset_fixture):
    root, version, photo = asset_fixture
    result_bytes = (version / "assets" / "dance.mp4").read_bytes()
    provider = UrlResultProvider(root / "remote.db", "https://cdn.example.test/result.mp4?sig=private")
    opener = SequenceOpener([
        MemoryResponse(b"temporary failure", status=503),
        MemoryResponse(result_bytes),
    ])
    workflow = Workflow(
        root, provider=provider, poll_interval=0,
        result_url_hosts={"cdn.example.test"}, download_opener=opener,
    )
    job = workflow.enqueue(version, photo)
    workflow.tick()
    workflow.tick()
    workflow.tick()

    state = workflow.get(job)
    assert state["phase"] == "downloading"
    assert state["error"] == "DownloadError"
    assert state["attempt"]["result_uri"] == "[redacted]"
    assert provider.submit_calls == 1

    workflow.retry_local(job)
    workflow.tick()
    assert workflow.get(job)["phase"] == "rendering"
    assert workflow._get(job)["attempt"]["result_uri"] is None
    assert provider.submit_calls == 1
    assert opener.calls == 2


def test_https_download_rejects_non_allowlisted_host_before_open(asset_fixture):
    root, version, photo = asset_fixture
    provider = UrlResultProvider(root / "remote.db", "https://evil.example.test/result.mp4")
    opener = SequenceOpener([MemoryResponse(b"not used")])
    workflow = Workflow(
        root, provider=provider, poll_interval=0,
        result_url_hosts={"cdn.example.test"}, download_opener=opener,
    )
    job = workflow.enqueue(version, photo)
    workflow.tick()
    workflow.tick()
    workflow.tick()

    assert workflow.get(job)["phase"] == "downloading"
    assert workflow.get(job)["error"] == "DownloadError"
    assert opener.calls == 0
    assert provider.submit_calls == 1


def test_asset_url_ttl_and_real_object_store_are_rejected(asset_fixture):
    root, _, _ = asset_fixture
    with pytest.raises(ValueError, match="TTL"):
        Workflow(root / "bad-ttl", asset_url_ttl_seconds=59)
    store = FakeTOS(root / "not-mock")
    store.is_mock = False
    with pytest.raises(ValueError, match="FakeTOS only"):
        Workflow(root / "real-store", asset_store=store)


def test_asset_cleanup_is_recovered_after_restart(asset_fixture):
    root, version, photo = asset_fixture
    store = FlakyDeleteTOS(root / "fake-tos")
    workflow = Workflow(root, asset_store=store, poll_interval=0)
    job = workflow.enqueue(version, photo)
    workflow.tick()
    # Simulate process exit after the provider reached Ready but before the
    # delete-pending object could be removed successfully.
    workflow.tick()
    assert len(store.list_keys("jobs/")) == 1

    reopened = Workflow(root, asset_store=store, poll_interval=0)
    reopened.reconcile_assets()
    assert store.list_keys("jobs/") == ()
    assert reopened.get(job)["phase"] == "downloading"



def test_expired_result_url_can_be_refreshed_without_resubmission(asset_fixture):
    root, version, photo = asset_fixture
    result_bytes = (version / "assets" / "dance.mp4").read_bytes()

    class RefreshingProvider(FakeProvider):
        def __init__(self, database):
            super().__init__(database)
            self.poll_calls = 0
            self.submit_calls = 0

        def submit(self, request):
            self.submit_calls += 1
            return super().submit(request)

        def poll(self, remote_task):
            self.poll_calls += 1
            if self.poll_calls == 1:
                return PollReady(
                    "https://cdn.example.test/expired.mp4",
                    expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                )
            return PollReady(
                "https://cdn.example.test/fresh.mp4",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            )

    provider = RefreshingProvider(root / "remote.db")
    opener = SequenceOpener([MemoryResponse(result_bytes)])
    workflow = Workflow(
        root, provider=provider, poll_interval=0,
        result_url_hosts={"cdn.example.test"}, download_opener=opener,
    )
    job = workflow.enqueue(version, photo)
    workflow.tick()
    workflow.tick()
    workflow.tick()

    assert workflow.get(job)["phase"] == "downloading"
    assert workflow.get(job)["error"] == "DownloadError"
    assert provider.submit_calls == 1
    workflow.refresh_result_url(job)
    workflow.tick()

    assert workflow.get(job)["phase"] == "rendering"
    assert provider.submit_calls == 1
    assert provider.poll_calls == 2
    assert opener.calls == 1


def test_fake_tos_symlink_source_is_rejected(tmp_path):
    if os.name == "nt":
        pytest.skip("symlink creation requires elevated Windows privileges")
    store = FakeTOS(tmp_path / "tos")
    source = tmp_path / "source"
    source.write_bytes(b"private")
    link = tmp_path / "link"
    link.symlink_to(source)
    with pytest.raises(ValueError, match="non-symlink"):
        store.put_file(link, "jobs/job-1/file", "application/octet-stream")
