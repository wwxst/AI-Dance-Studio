"""Paid execution contract, using injected SDK and download transports only."""
import json
import sqlite3
import subprocess

import pytest
from PIL import Image

from ai_dance_studio.byteplus_dreamactor import MODEL_ID, API_VERSION, REGION
from ai_dance_studio.package import freeze_draft
from ai_dance_studio.workflow import Workflow
from ai_dance_studio.cli import main
from test_p0_template import config
from test_p0_package import draft, video
from test_p3d_byteplus_dreamactor import StubVisualService, provider
from test_p3e_tos_asset_store import FakeTOSClient, make_store
from test_p3c_asset_store import MemoryResponse, SequenceOpener


@pytest.fixture
def paid_fixture(config, draft, video, tmp_path):
    config["approved_model"] = {
        "provider": "byteplus", "model": MODEL_ID,
        "api_version": API_VERSION, "region": REGION,
        "parameters": {"cut_result_first_second_switch": False},
    }
    path = draft / "assets/dance.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video),
                    "-vf", "scale=240:360", "-c:v", "libx264", "-threads", "1",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=30)
    root = tmp_path / "paid"
    version = freeze_draft(config, draft, root / "templates")
    photo = tmp_path / "person.png"
    Image.new("RGB", (300, 600), "red").save(photo)
    return root, version, photo, path


def create_workflow(fixture, *, budget=200_000, client=None, storage=None, opener=None, scope="test-account", hosts=("cdn.example.com",)):
    root, _, _, _ = fixture
    if client is None:
        client = StubVisualService(submit={"code": 10000, "data": {"task_id": "task-1"}})
    if storage is None:
        storage = FakeTOSClient()
    w = Workflow(root, provider=provider(client, account_scope=scope),
                 asset_store=make_store(storage), paid_mode=True,
                 paid_budget_microusd=budget, asset_url_ttl_seconds=86400,
                 poll_interval=0, result_url_hosts=hosts, download_opener=opener)
    return w, client, storage


def test_paid_approval_and_budget_block_without_upload(paid_fixture):
    w, client, storage = create_workflow(paid_fixture)
    _, version, photo, _ = paid_fixture
    for cost in (None, 0, 49_999, 200_001, True):
        with pytest.raises(ValueError):
            w.enqueue(version, photo, approved_cost_microusd=cost)
    first = w.enqueue(version, photo, approved_cost_microusd=150_000)
    assert w.get(first)["paid_approval"]["estimated_cost_microusd"] == 50_000
    with pytest.raises(ValueError, match="budget"):
        w.enqueue(version, photo, approved_cost_microusd=60_000)
    assert client.submit_calls == []
    assert storage.put_calls == []
    assert w.cancel(first)
    assert w.paid_budget_status()["remaining_microusd"] == 200_000


def test_paid_end_to_end_with_signed_urls_and_actual_cost(paid_fixture):
    _, version, photo, raw = paid_fixture
    opener = SequenceOpener([MemoryResponse(raw.read_bytes())])
    w, client, storage = create_workflow(paid_fixture, opener=opener)
    job = w.enqueue(version, photo, approved_cost_microusd=100_000)
    assert w.tick() == job
    assert w.get(job)["phase"] == "polling"
    assert len(client.submit_calls) == 1
    assert client.submit_calls[0]["cut_result_first_second_switch"] is False
    assert len(storage.put_calls) == 2
    client.poll_response = {"code": 10000, "data": {"status": "generating"}}
    w.tick()
    assert w.get(job)["phase"] == "polling"
    client.poll_response = {"code": 10000, "data": {"status": "done", "resp_data": json.dumps(
        {"video_url": "https://cdn.example.com/output.mp4?sig=hidden"})}}
    w.tick()
    assert w.get(job)["attempt"]["result_uri"] == "[redacted]"
    assert w.get(job)["attempt"]["result_host"] == "cdn.example.com"
    assert "sig=hidden" not in str(w.get(job))
    w.tick()
    w.tick()
    assert w.get(job)["phase"] == "succeeded"
    assert w.result(job).name == "provider.mp4"
    assert w.get(job)["attempt"]["result_uri"] is None
    assert not any(key.startswith("jobs/") for key in storage.objects)
    assert w.reconcile_storage(0)["missing_artifacts"] == []
    assert w.paid_budget_status()["used_microusd"] == 100_000
    assert w.get(job)["attempt"]["actual_cost_microusd"] is None
    assert w.record_actual_cost(job, 60_000)["over_approved"] is False
    assert w.paid_budget_status()["remaining_microusd"] == 140_000
    assert len(client.submit_calls) == 1


def test_unknown_submit_keeps_budget_and_never_repeats(paid_fixture):
    _, version, photo, _ = paid_fixture
    client = StubVisualService(submit_error=TimeoutError("lost"))
    w, _, storage = create_workflow(paid_fixture, client=client)
    j = w.enqueue(version, photo, approved_cost_microusd=100_000)
    k = w.enqueue(version, photo, approved_cost_microusd=100_000)
    w.tick()
    assert w.get(j)["phase"] == "submission_unknown"
    assert w.get(j)["attempt"]["reserved_units"] == 1
    w, _, _ = create_workflow(paid_fixture, client=client, storage=storage)
    assert w.tick() is None
    assert w.get(k)["phase"] == "queued"
    assert len(client.submit_calls) == 1
    assert w.paid_budget_status()["remaining_microusd"] == 0


def test_root_cannot_switch_mode_or_account(paid_fixture):
    w, _, _ = create_workflow(paid_fixture)
    with pytest.raises(ValueError, match="bound"):
        Workflow(w.root)
    with pytest.raises(ValueError, match="bound"):
        create_workflow(paid_fixture, scope="other-account")


def test_mock_root_cannot_become_paid(paid_fixture):
    root, _, _, _ = paid_fixture
    Workflow(root)
    with pytest.raises(ValueError, match="bound"):
        create_workflow(paid_fixture)


def test_missing_approval_prevents_upload(paid_fixture):
    w, client, storage = create_workflow(paid_fixture)
    _, version, photo, _ = paid_fixture
    j = w.enqueue(version, photo, approved_cost_microusd=100_000)
    with sqlite3.connect(w.root / "engine.db") as db:
        db.execute("DELETE FROM paid_approvals WHERE job_id=?", (j,))
    w.tick()
    assert w.get(j)["phase"] == "failed"
    assert storage.put_calls == []
    assert client.submit_calls == []


def test_real_bucket_untracked_objects_are_reported_not_deleted(paid_fixture):
    w, _, storage = create_workflow(paid_fixture)
    storage.objects["jobs/other/asset"] = {"content": b"x", "content_type": "image/png", "sha256": "x"}
    report = w.reconcile_assets()
    assert report["untracked_objects"] == ["jobs/other/asset"]
    assert storage.delete_calls == []


def test_cli_paid_preflight_requires_explicit_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("BYTEPLUS_VISION_ACCOUNT_SCOPE", raising=False)
    for args in ([], ["--paid-mode", "--paid-budget-microusd", "100000"]):
        with pytest.raises(SystemExit) as exc:
            main(["preflight-paid", str(tmp_path / "paid"), *args])
        assert exc.value.code == 1
