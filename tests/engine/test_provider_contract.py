import pytest

from ai_dance_studio.model import FakeProvider
from ai_dance_studio.provider import (
    AssetReference,
    CancelUnsupported,
    GenerationRequest,
    PollFailed,
    PollPending,
    PollReady,
    PollUnknown,
    PollUnavailable,
    Provider,
    RemoteTaskRef,
    SubmissionAccepted,
    SubmissionRejected,
    SubmissionUnknown,
)


def asset(uri, mime_type, *, width=None, height=None, duration_ms=None):
    return AssetReference(
        uri=uri,
        sha256="a" * 64,
        mime_type=mime_type,
        size_bytes=1024,
        width=width,
        height=height,
        duration_ms=duration_ms,
    )


def request(**overrides):
    values = {
        "correlation_id": "job-123",
        "model_id": "offline-motion-fixture",
        "api_version": "local-v1",
        "region": "local",
        "image": asset("https://assets.invalid/person.png", "image/png", width=720, height=1280),
        "dance": asset("https://assets.invalid/dance.mp4", "video/mp4", width=720, height=1280, duration_ms=5000),
        "options": {},
    }
    values.update(overrides)
    return GenerationRequest(**values)


def test_fake_provider_implements_provider_protocol_without_network(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    assert isinstance(provider, Provider)
    provider.validate(request())

    submitted = provider.submit(request())
    assert isinstance(submitted, SubmissionAccepted)
    assert submitted.remote_id
    assert provider.lookup("job-123") == [submitted.remote_id]

    remote = RemoteTaskRef("fake", "local", submitted.remote_id)
    result = provider.poll(remote)
    assert isinstance(result, PollReady)
    assert result.result_uri == f"fake://result/{submitted.remote_id}"
    assert result.metadata["mock"] is True
    assert provider.count() == 1


def test_fake_provider_maps_missing_remote_task_to_unavailable(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    result = provider.poll(RemoteTaskRef("fake", "local", "missing"))
    assert result == PollUnavailable("fake remote task does not exist")


def test_fake_provider_rejects_foreign_provider_account(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    result = provider.poll(RemoteTaskRef("byteplus", "account-a", "remote-1"))
    assert isinstance(result, PollUnavailable)


def test_fake_provider_cancel_is_explicitly_unsupported(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    result = provider.cancel(RemoteTaskRef("fake", "local", "remote-1"))
    assert isinstance(result, CancelUnsupported)


def test_fake_provider_keeps_p1_string_api_compatible(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    remote_id = provider.submit("legacy-job")
    assert isinstance(remote_id, str)
    assert provider.poll(remote_id) == "result_ready"
    assert provider.lookup("legacy-job") == [remote_id]
    assert provider.count() == 1


def test_fake_provider_validates_model_and_media_types(tmp_path):
    provider = FakeProvider(tmp_path / "remote.db")
    with pytest.raises(ValueError, match="offline fixture model"):
        provider.validate(request(model_id="unapproved-model"))
    with pytest.raises(ValueError, match="unsupported fake image MIME"):
        provider.validate(request(image=asset("https://assets.invalid/person.gif", "image/gif")))


def test_asset_reference_rejects_invalid_digest_and_size():
    with pytest.raises(ValueError, match="sha256"):
        AssetReference(
            uri="https://assets.invalid/person.png",
            sha256="bad",
            mime_type="image/png",
            size_bytes=1024,
        )
    with pytest.raises(ValueError, match="size_bytes"):
        AssetReference("https://assets.invalid/person.png", "a" * 64, "image/png", 0)


def test_request_copies_and_deep_freezes_options():
    options = {"cut_result_first_second_switch": True, "nested": {"items": [1, 2]}}
    frozen = request(options=options)
    options["cut_result_first_second_switch"] = False
    options["nested"]["items"].append(3)
    assert frozen.options["cut_result_first_second_switch"] is True
    assert frozen.options["nested"]["items"] == (1, 2)
    with pytest.raises(TypeError):
        frozen.options["new"] = True
    with pytest.raises(TypeError):
        frozen.options["nested"]["new"] = True
    with pytest.raises(ValueError, match="JSON-compatible"):
        request(options={"bad": object()})


def test_signed_asset_and_result_uris_are_redacted_from_repr():
    secret = "signed-token-do-not-log"
    source = asset(f"https://assets.invalid/person.png?token={secret}", "image/png")
    result = PollReady(f"https://cdn.invalid/result.mp4?token={secret}")
    assert secret not in repr(source)
    assert secret not in repr(result)


def test_provider_outcomes_keep_distinct_semantics():
    assert SubmissionRejected("400", "invalid input", retryable=False).retryable is False
    assert SubmissionUnknown("request may have reached provider").reason.startswith("request")
    assert PollPending("generating", retry_after_seconds=2).retry_after_seconds == 2
    assert PollFailed("MODEL_ERROR", "generation failed").code == "MODEL_ERROR"
    assert PollUnknown("new-provider-state").raw_status == "new-provider-state"
