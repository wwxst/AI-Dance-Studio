import json
from datetime import timezone

import pytest

from ai_dance_studio.byteplus_dreamactor import (
    API_VERSION,
    MAX_IMAGE_BYTES,
    MODEL_ID,
    REGION,
    SDK_VERSION,
    BytePlusDreamActorProvider,
    ProviderConfigurationError,
)
from ai_dance_studio.provider import (
    AssetReference,
    CancelUnsupported,
    GenerationRequest,
    PollCancelled,
    PollFailed,
    PollPending,
    PollReady,
    PollUnavailable,
    PollUnknown,
    RemoteTaskRef,
    SubmissionAccepted,
    SubmissionRejected,
    SubmissionUnknown,
)


class StubVisualService:
    def __init__(self, *, submit=None, poll=None, submit_error=None, poll_error=None):
        self.submit_response = submit
        self.poll_response = poll
        self.submit_error = submit_error
        self.poll_error = poll_error
        self.submit_calls = []
        self.poll_calls = []

    def cv_sync2async_submit_task(self, body):
        self.submit_calls.append(body)
        if self.submit_error:
            raise self.submit_error
        return self.submit_response

    def cv_sync2async_get_result(self, body):
        self.poll_calls.append(body)
        if self.poll_error:
            raise self.poll_error
        return self.poll_response


def make_request(**overrides):
    values = {
        "correlation_id": "job-123",
        "model_id": MODEL_ID,
        "api_version": API_VERSION,
        "region": REGION,
        "image": {
            "uri": "https://bucket.tos.example.com/person.png?X-TOS-Signature=private",
            "sha256": "a" * 64,
            "mime_type": "image/png",
            "size_bytes": 120_000,
            "width": 720,
            "height": 1280,
        },
        "dance": {
            "uri": "https://bucket.tos.example.com/dance.mp4?X-TOS-Signature=private",
            "sha256": "b" * 64,
            "mime_type": "video/mp4",
            "size_bytes": 2_000_000,
            "width": 720,
            "height": 1280,
            "duration_ms": 10_000,
        },
        "options": {},
    }
    values.update(overrides)
    for name in ("image", "dance"):
        if isinstance(values[name], dict):
            values[name] = AssetReference(**values[name])
    return GenerationRequest(**values)


def provider(client, **kwargs):
    return BytePlusDreamActorProvider(
        access_key="test-access-key",
        secret_key="test-secret-key",
        client=client,
        **kwargs,
    )


def test_provider_implements_common_contract_and_capabilities():
    instance = provider(StubVisualService())
    assert instance.is_mock is False
    assert instance.name == "byteplus"
    assert instance.model == MODEL_ID
    assert instance.capabilities.supports_cancel is None
    assert instance.capabilities.max_concurrency == 1
    assert str(instance.capabilities.price_per_output_second_usd) == "0.05"
    assert instance.capabilities.task_retention_seconds == 43_200
    assert instance.capabilities.result_retention_seconds == 3_600


def test_submit_builds_only_documented_request_fields_and_maps_task_id():
    client = StubVisualService(submit={
        "code": 10000,
        "data": {"task_id": "remote-task-1"},
        "request_id": "request-1",
    })
    instance = provider(client)
    request = make_request(options={"cut_result_first_second_switch": False})

    result = instance.submit(request)

    assert result == SubmissionAccepted("remote-task-1", "request-1")
    assert client.submit_calls == [{
        "req_key": MODEL_ID,
        "image_urls": [request.image.uri],
        "video_url": request.dance.uri,
        "cut_result_first_second_switch": False,
    }]
    assert set(client.submit_calls[0]) == {
        "req_key", "image_urls", "video_url", "cut_result_first_second_switch"
    }


def test_submit_uses_documented_default_cut_switch():
    client = StubVisualService(submit={"code": 10000, "data": {"task_id": "task"}})
    result = provider(client).submit(make_request())
    assert isinstance(result, SubmissionAccepted)
    assert client.submit_calls[0]["cut_result_first_second_switch"] is True


@pytest.mark.parametrize("code,retryable", [
    (50429, True), (50430, True), (50500, True), (50501, True), (50510, False), (50400, False),
])
def test_explicit_business_rejection_maps_retryability_without_repeating(code, retryable):
    client = StubVisualService(submit={
        "code": code, "data": {"task_id": "must-be-ignored"}, "message": "not persisted"
    })
    result = provider(client).submit(make_request())
    assert isinstance(result, SubmissionRejected)
    assert result.code == str(code)
    assert result.retryable is retryable
    assert "not persisted" not in result.message
    assert len(client.submit_calls) == 1


def test_submit_transport_exception_is_unknown_and_not_retried():
    client = StubVisualService(submit_error=TimeoutError("connection timed out"))
    instance = provider(client)
    first = instance.submit(make_request())
    assert isinstance(first, SubmissionUnknown)
    assert len(client.submit_calls) == 1


def test_submit_structured_http_error_is_explicit_rejection():
    client = StubVisualService(
        submit_error=RuntimeError(json.dumps({"code": 50429, "data": None, "message": "rate limited"}))
    )
    result = provider(client).submit(make_request())
    assert isinstance(result, SubmissionRejected)
    assert result.code == "50429"
    assert result.retryable is True


@pytest.mark.parametrize("response", [
    None,
    {"message": "missing code"},
    {"code": "10000", "data": {"task_id": "task"}},
    {"code": 10000, "data": {}},
    {"code": 10000, "data": {"task_id": ""}},
])
def test_malformed_or_incomplete_submit_success_is_unknown(response):
    result = provider(StubVisualService(submit=response)).submit(make_request())
    assert isinstance(result, SubmissionUnknown)


def test_poll_maps_pending_ready_and_expiry():
    client = StubVisualService(poll={
        "code": 10000, "request_id": "poll-request",
        "data": {"status": "in_queue"},
    })
    instance = provider(client)
    remote = RemoteTaskRef("byteplus", instance.account_scope, "task-1")
    assert instance.poll(remote) == PollPending("in_queue")

    client.poll_response = {
        "code": 10000,
        "request_id": "poll-request-2",
        "data": {
            "status": "done",
            "resp_data": json.dumps({
                "Duration": "10.12",
                "video_url": "https://cdn.example.com/result.mp4?signature=private",
            }),
        },
    }
    ready = instance.poll(remote)
    assert isinstance(ready, PollReady)
    assert ready.result_uri.startswith("https://cdn.example.com/")
    assert ready.expires_at is not None
    assert ready.expires_at.tzinfo == timezone.utc
    assert ready.metadata["duration_seconds"] == pytest.approx(10.12)
    assert ready.metadata["provider_request_id"] == "poll-request-2"
    assert "signature=private" not in repr(ready)


@pytest.mark.parametrize("status,expected", [
    ("generating", PollPending),
    ("canceled", PollCancelled),
    ("expired", PollUnavailable),
    ("not_found", PollUnavailable),
    ("brand_new_state", PollUnknown),
])
def test_poll_maps_documented_and_unknown_statuses(status, expected):
    client = StubVisualService(poll={"code": 10000, "data": {"status": status}})
    instance = provider(client)
    result = instance.poll(RemoteTaskRef("byteplus", instance.account_scope, "task"))
    assert isinstance(result, expected)


def test_poll_ignores_data_when_outer_code_is_not_success():
    client = StubVisualService(poll={
        "code": 50400,
        "data": {"status": "done", "resp_data": '{"video_url":"https://cdn.example.com/f.mp4"}'},
    })
    result = provider(client).poll(RemoteTaskRef("byteplus", provider(client).account_scope, "task"))
    assert result == PollUnknown("provider_api_error_50400")


@pytest.mark.parametrize("resp_data", [
    None,
    "not-json",
    "[]",
    "{}",
    '{"Duration":"5"}',
    '{"video_url":"file:///tmp/result.mp4"}',
    '{"video_url":"https://user:password@cdn.example.com/result.mp4"}',
])
def test_poll_done_without_valid_video_url_is_terminal_failure(resp_data):
    client = StubVisualService(poll={
        "code": 10000, "data": {"status": "done", "resp_data": resp_data}
    })
    instance = provider(client)
    result = instance.poll(RemoteTaskRef("byteplus", instance.account_scope, "task"))
    assert isinstance(result, PollFailed)


def test_poll_transport_failure_is_unknown_and_read_only():
    client = StubVisualService(poll_error=TimeoutError("query timeout"))
    instance = provider(client)
    remote = RemoteTaskRef("byteplus", instance.account_scope, "task")
    assert instance.poll(remote) == PollUnknown("BytePlus result query transport error")
    assert len(client.poll_calls) == 1


def test_poll_rejects_foreign_account_without_network():
    client = StubVisualService(poll={"code": 10000, "data": {"status": "generating"}})
    instance = provider(client)
    result = instance.poll(RemoteTaskRef("byteplus", "another-account", "task"))
    assert isinstance(result, PollUnavailable)
    assert client.poll_calls == []


def test_cancel_is_not_claimed_supported():
    instance = provider(StubVisualService())
    result = instance.cancel(RemoteTaskRef("byteplus", instance.account_scope, "task"))
    assert isinstance(result, CancelUnsupported)
    assert instance.capabilities.supports_cancel is None


@pytest.mark.parametrize("generation_request", [
    make_request(model_id="wrong-model"),
    make_request(api_version="wrong-version"),
    make_request(region="wrong-region"),
    make_request(image={"uri": "http://bucket.example.com/person.png", "sha256": "a" * 64,
                        "mime_type": "image/png", "size_bytes": 1000, "width": 720, "height": 1280}),
    make_request(image={"uri": "https://bucket.local/person.png", "sha256": "a" * 64,
                        "mime_type": "image/png", "size_bytes": 1000, "width": 720, "height": 1280}),
    make_request(image={"uri": "https://bucket.example.com/person.png", "sha256": "a" * 64,
                        "mime_type": "image/gif", "size_bytes": 1000, "width": 720, "height": 1280}),
    make_request(image={"uri": "https://bucket.example.com/person.png", "sha256": "a" * 64,
                        "mime_type": "image/png", "size_bytes": MAX_IMAGE_BYTES + 1, "width": 720, "height": 1280}),
    make_request(dance={"uri": "https://bucket.example.com/dance.mp4", "sha256": "b" * 64,
                        "mime_type": "video/mp4", "size_bytes": 1000, "width": 720, "height": 1280,
                        "duration_ms": 30_001}),
    make_request(dance={"uri": "https://bucket.example.com/dance.mp4", "sha256": "b" * 64,
                        "mime_type": "video/avi", "size_bytes": 1000, "width": 720, "height": 1280,
                        "duration_ms": 1000}),
    make_request(options={"prompt": "do something"}),
    make_request(options={"cut_result_first_second_switch": "true"}),
])
def test_validate_rejects_unapproved_model_inputs_and_options(generation_request):
    instance = provider(StubVisualService())
    with pytest.raises(ValueError):
        instance.validate(generation_request)


def test_validate_rejects_fake_local_asset_host():
    instance = provider(StubVisualService())
    request = make_request(image={
        "uri": "https://fake-tos.local/jobs/job/person.png?signature=x",
        "sha256": "a" * 64, "mime_type": "image/png", "size_bytes": 1000,
        "width": 720, "height": 1280,
    })
    with pytest.raises(ValueError, match="public HTTPS"):
        instance.validate(request)


def test_credentials_are_not_in_repr_and_missing_credentials_fail_before_submit(monkeypatch):
    monkeypatch.delenv("BYTEPLUS_VISION_ACCESS_KEY", raising=False)
    monkeypatch.delenv("BYTEPLUS_VISION_SECRET_KEY", raising=False)
    instance = BytePlusDreamActorProvider()
    assert "test-secret" not in repr(provider(StubVisualService()))
    with pytest.raises(ProviderConfigurationError, match="set BYTEPLUS_VISION"):
        instance.validate(make_request())


def test_official_vision_ai_sdk_is_installed_and_exposes_required_methods():
    from byteplus_sdk import VERSION
    from byteplus_sdk.visual.VisualService import VisualService

    assert VERSION == SDK_VERSION
    assert callable(VisualService.cv_sync2async_submit_task)
    assert callable(VisualService.cv_sync2async_get_result)
    assert callable(VisualService.cv_cancel_task)
