import sqlite3

import pytest
from PIL import Image

from ai_dance_studio.model import FakeProvider
from dataclasses import replace
from ai_dance_studio.provider import (
    CancelUnsupported,
    Cancelled,
    GenerationRequest,
    PollCancelled,
    PollFailed,
    PollPending,
    PollReady,
    PollUnavailable,
    PollUnknown,
    Provider,
    RemoteTaskRef,
    SubmissionRejected,
    SubmissionUnknown,
)
from ai_dance_studio.workflow import Workflow
from ai_dance_studio.package import freeze_draft
from test_p0_template import config
from test_p0_package import draft, video


class CapturingFakeProvider(FakeProvider):
    def submit(self, request):
        self.last_request = request
        return super().submit(request)


class WrappedFakeProvider:
    """A structural Provider adapter, deliberately not a FakeProvider subclass."""

    def __init__(self, database):
        self.delegate = FakeProvider(database)
        self.name = self.delegate.name
        self.model = self.delegate.model
        self.account_scope = self.delegate.account_scope
        self.is_mock = True
        self.capabilities = self.delegate.capabilities

    def validate(self, request):
        return self.delegate.validate(request)

    def submit(self, request):
        return self.delegate.submit(request)

    def poll(self, remote_task):
        return self.delegate.poll(remote_task)

    def cancel(self, remote_task):
        return self.delegate.cancel(remote_task)

    def lookup(self, job_id):
        return self.delegate.lookup(job_id)

    def count(self):
        return self.delegate.count()


class ResultProvider(FakeProvider):
    def __init__(self, database, *, submission=None, poll=None):
        super().__init__(database)
        self.submission = submission
        self.poll_result = poll
        self.submit_calls = 0

    def submit(self, request):
        self.submit_calls += 1
        if self.submission is not None:
            return self.submission
        return super().submit(request)

    def poll(self, remote_task):
        if self.poll_result is not None:
            if isinstance(self.poll_result, BaseException):
                raise self.poll_result
            return self.poll_result
        return super().poll(remote_task)


@pytest.fixture
def workflow_fixture(config, draft, video, tmp_path):
    root = tmp_path / "data"
    version = freeze_draft(config, draft, root / "templates")
    photo = tmp_path / "person.png"
    Image.new("RGB", (100, 200), "red").save(photo)
    return root, version, photo


def enqueue(workflow_fixture, provider=None):
    root, version, photo = workflow_fixture
    workflow = Workflow(root, provider=provider, poll_interval=0)
    job = workflow.enqueue(version, photo)
    return workflow, job


def test_workflow_builds_and_submits_provider_neutral_request(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = CapturingFakeProvider(root / "remote.db")
    workflow, job = enqueue(workflow_fixture, provider)

    assert isinstance(provider, Provider)
    assert workflow.tick() == job
    request = provider.last_request
    assert isinstance(request, GenerationRequest)
    assert request.correlation_id == job
    assert request.model_id == "offline-motion-fixture"
    assert request.api_version == "local-v1"
    assert request.region == "local"
    assert request.image.uri.startswith("https://fake-tos.local/")
    assert request.image.mime_type == "image/png"
    assert (request.image.width, request.image.height) == (720, 1280)
    assert request.image.sha256
    assert request.dance.uri.startswith("https://fake-tos.local/")
    assert request.dance.mime_type == "video/mp4"
    assert (request.dance.width, request.dance.height) == (160, 240)
    assert request.dance.duration_ms == 1000
    assert request.options == {}
    assert workflow.get(job)["phase"] == "polling"


def test_workflow_accepts_structural_provider_not_fakeprovider(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = WrappedFakeProvider(root / "wrapped-remote.db")
    assert not isinstance(provider, FakeProvider)
    assert isinstance(provider, Provider)
    workflow, job = enqueue(workflow_fixture, provider)

    for _ in range(4):
        assert workflow.tick() == job
    assert workflow.get(job)["phase"] == "succeeded"
    assert workflow.result(job).is_file()
    assert provider.count() == 1


def test_real_provider_is_blocked_until_explicit_paid_mode(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = FakeProvider(root / "real-remote.db")
    provider.is_mock = False
    with pytest.raises(ValueError, match="real submissions remain disabled"):
        Workflow(root, provider=provider)
    assert provider.count() == 0


def test_typed_submission_unknown_keeps_reservation_and_never_resubmits(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = ResultProvider(root / "unknown-remote.db",
                              submission=SubmissionUnknown("response was lost"))
    workflow, job = enqueue(workflow_fixture, provider)

    assert workflow.tick() == job
    state = workflow.get(job)
    assert state["phase"] == "submission_unknown"
    assert state["attempt"]["state"] == "submission_unknown"
    assert state["attempt"]["reserved_units"] == 1
    assert provider.submit_calls == 1
    assert workflow.tick() is None
    reopened = Workflow(root, provider=provider, poll_interval=0, budget_units=5)
    assert reopened.tick() is None
    assert provider.submit_calls == 1


def test_typed_submission_rejection_releases_reservation(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = ResultProvider(root / "rejected-remote.db",
                              submission=SubmissionRejected("INVALID_INPUT", "bad fixture", False))
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    state = workflow.get(job)
    assert state["phase"] == "failed"
    assert state["attempt"]["state"] == "rejected"
    assert state["attempt"]["reserved_units"] == 0
    assert state["attempt"]["error_code"] == "INVALID_INPUT"


@pytest.mark.parametrize(
    ("poll_result", "phase", "attempt_state", "reserved"),
    [
        (PollPending("queued", 0), "polling", "polling", 1),
        (PollUnknown("future_state"), "polling", "polling", 1),
        (PollFailed("MODEL_FAILED", "failed"), "failed", "failed", 0),
        (PollCancelled(), "cancelled", "cancelled", 0),
        (PollUnavailable("expired"), "result_unavailable", "unavailable", 1),
    ],
)
def test_typed_poll_outcome_mapping(workflow_fixture, poll_result, phase, attempt_state, reserved):
    root, _, _ = workflow_fixture
    provider = ResultProvider(root / f"poll-{phase}.db", poll=poll_result)
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    workflow.tick()
    state = workflow.get(job)
    assert state["phase"] == phase
    assert state["attempt"]["state"] == attempt_state
    assert state["attempt"]["reserved_units"] == reserved


def test_poll_exception_is_unknown_and_keeps_reservation(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = ResultProvider(root / "poll-error.db", poll=TimeoutError())
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    workflow.tick()
    state = workflow.get(job)
    assert state["phase"] == "polling"
    assert state["attempt"]["reserved_units"] == 1
    assert state["attempt"]["provider_status"] == "TimeoutError"


def test_ready_result_uri_is_stored_but_redacted_from_public_job_state(workflow_fixture):
    root, _, _ = workflow_fixture
    secret = "short-lived-bearer-token"
    provider = ResultProvider(
        root / "ready-remote.db",
        poll=PollReady(f"https://cdn.example.test/result.mp4?sig={secret}"),
    )
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    workflow.tick()

    public = workflow.get(job)
    assert public["phase"] == "downloading"
    assert public["attempt"]["result_uri"] == "[redacted]"
    with sqlite3.connect(root / "engine.db") as db:
        stored = db.execute("SELECT result_uri FROM attempts WHERE job_id=?", (job,)).fetchone()[0]
    assert secret in stored
    assert secret not in str(public)


def test_result_uri_is_cleared_after_local_download_commit(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = FakeProvider(root / "clear-url-remote.db")
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    workflow.tick()
    assert workflow._get(job)["attempt"]["result_uri"] == f"fake://result/{workflow._get(job)['attempt']['remote_id']}"
    workflow.tick()
    attempt = workflow._get(job)["attempt"]
    assert workflow.get(job)["phase"] == "rendering"
    assert attempt["result_uri"] is None
    assert attempt["result_expires_at"] is None


def test_fake_provider_cancel_is_explicitly_unsupported_in_workflow_contract(workflow_fixture):
    root, _, _ = workflow_fixture
    provider = FakeProvider(root / "cancel-remote.db")
    assert provider.capabilities.supports_cancel is False
    result = provider.cancel(RemoteTaskRef("fake", "local", "remote-1"))
    assert isinstance(result, CancelUnsupported)


def test_provider_confirmed_remote_cancel_releases_reservation(workflow_fixture):
    root, _, _ = workflow_fixture

    class CancelableProvider(FakeProvider):
        capabilities = replace(FakeProvider.capabilities, supports_cancel=True)

        def __init__(self, database):
            super().__init__(database)
            self.cancel_calls = 0

        def cancel(self, remote_task):
            self.cancel_calls += 1
            return Cancelled()

    provider = CancelableProvider(root / "cancel-supported.db")
    workflow, job = enqueue(workflow_fixture, provider)
    workflow.tick()
    assert workflow.get(job)["phase"] == "polling"
    assert workflow.get(job)["attempt"]["reserved_units"] == 1
    assert workflow.cancel(job)
    workflow.tick()
    state = workflow.get(job)
    assert state["phase"] == "cancelled"
    assert state["attempt"]["state"] == "cancelled"
    assert state["attempt"]["reserved_units"] == 0
    assert provider.cancel_calls == 1
