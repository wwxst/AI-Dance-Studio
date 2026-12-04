import os
from types import SimpleNamespace

import pytest

from ai_dance_studio.tos_asset_store import (
    BytePlusTOSAssetStore,
    TOSConfigurationError,
)


class FakeTOSClient:
    def __init__(self):
        self.objects = {}
        self.put_calls = []
        self.delete_calls = []
        self.presign_calls = []
        self.list_calls = []
        self.fail_put_after_commit = False
        self.pages = []

    def head_object(self, bucket, key):
        if key not in self.objects:
            raise FileNotFoundError(key)
        item = self.objects[key]
        return SimpleNamespace(
            meta={"sha256": item["sha256"]},
            content_length=len(item["content"]),
            content_type=item["content_type"],
        )

    def put_object(self, bucket, key, *, content_length, content_sha256, content_type, meta, forbid_overwrite, content):
        self.put_calls.append((bucket, key, content_length, content_type, dict(meta), forbid_overwrite))
        if key in self.objects and forbid_overwrite:
            raise FileExistsError(key)
        data = content.read()
        assert len(data) == content_length
        assert content_sha256 == meta['sha256']
        self.objects[key] = {
            "content": data,
            "content_type": content_type,
            "sha256": meta["sha256"],
        }
        if self.fail_put_after_commit:
            self.fail_put_after_commit = False
            raise TimeoutError("response lost after commit")
        return SimpleNamespace(status_code=200)

    def pre_signed_url(self, method, *, bucket, key, expires):
        self.presign_calls.append((method, bucket, key, expires))
        return SimpleNamespace(
            signed_url=f"https://bucket.tos.example.com/{key}?X-Tos-Expires={expires}&signature=private"
        )

    def delete_object(self, bucket, key):
        self.delete_calls.append((bucket, key))
        if key not in self.objects:
            raise FileNotFoundError(key)
        del self.objects[key]

    def list_objects(self, bucket, **kwargs):
        self.list_calls.append((bucket, dict(kwargs)))
        if self.pages:
            return self.pages.pop(0)
        prefix = kwargs["prefix"]
        items = [SimpleNamespace(key=key) for key in sorted(self.objects) if key.startswith(prefix)]
        return SimpleNamespace(contents=items, is_truncated=False, next_marker=None)


def make_store(client, **kwargs):
    return BytePlusTOSAssetStore(
        access_key="test-ak",
        secret_key="test-sk",
        endpoint="tos-ap-southeast-1.bytepluses.com",
        region="ap-southeast-1",
        bucket="private-dance-assets",
        client=client,
        **kwargs,
    )


def test_tos_upload_is_private_idempotent_and_metadata_verified(tmp_path):
    source = tmp_path / "image.png"
    source.write_bytes(b"synthetic image data")
    client = FakeTOSClient()
    store = make_store(client)

    first = store.put_file(source, "jobs/job-1/reference.png", "image/png")
    second = store.put_file(source, "jobs/job-1/reference.png", "image/png")

    assert first == second
    assert len(client.put_calls) == 1
    assert client.put_calls[0][-1] is True
    assert client.objects["jobs/job-1/reference.png"]["content"] == source.read_bytes()


def test_tos_upload_recovers_ambiguous_commit_without_overwriting(tmp_path):
    source = tmp_path / "dance.mp4"
    source.write_bytes(b"synthetic video")
    client = FakeTOSClient()
    client.fail_put_after_commit = True
    store = make_store(client)

    stored = store.put_file(source, "cache/dance/hash", "video/mp4")

    assert stored.sha256
    assert len(client.put_calls) == 1
    assert client.objects["cache/dance/hash"]["content"] == source.read_bytes()


def test_tos_upload_refuses_conflicting_content_or_metadata(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    one.write_bytes(b"first")
    two.write_bytes(b"second")
    client = FakeTOSClient()
    store = make_store(client)
    store.put_file(one, "cache/dance/same-key", "video/mp4")
    with pytest.raises(ValueError, match="metadata"):
        store.put_file(two, "cache/dance/same-key", "video/mp4")
    with pytest.raises(ValueError, match="metadata"):
        store.put_file(one, "cache/dance/same-key", "video/webm")


def test_tos_presign_requires_ttl_and_https(tmp_path):
    client = FakeTOSClient()
    store = make_store(client)
    for ttl in (59, 7 * 86400 + 1, True):
        with pytest.raises(ValueError, match="TTL"):
            store.presign_get("jobs/job-1/image.png", ttl)
    signed = store.presign_get("jobs/job-1/image.png", 3600)
    assert signed.uri.startswith("https://")
    assert signed.expires_at.tzinfo is not None
    assert "signature=private" not in repr(signed)


def test_tos_delete_is_idempotent_and_list_paginates():
    client = FakeTOSClient()
    client.objects = {
        "jobs/a/1.png": {"content": b"x", "content_type": "image/png", "sha256": "a"},
        "jobs/b/2.png": {"content": b"y", "content_type": "image/png", "sha256": "b"},
        "cache/dance/a": {"content": b"z", "content_type": "video/mp4", "sha256": "c"},
    }
    client.pages = [
        SimpleNamespace(contents=[SimpleNamespace(key="jobs/a/1.png")], is_truncated=True, next_marker="jobs/a/1.png"),
        SimpleNamespace(contents=[SimpleNamespace(key="jobs/b/2.png")], is_truncated=False, next_marker=None),
    ]
    store = make_store(client)
    assert store.list_keys("jobs/") == ("jobs/a/1.png", "jobs/b/2.png")
    assert len(client.list_calls) == 2
    store.delete("jobs/a/1.png")
    store.delete("jobs/a/1.png")
    assert "jobs/a/1.png" not in client.objects


def test_tos_configuration_requires_endpoint_region_bucket_and_credentials(monkeypatch):
    monkeypatch.delenv("BYTEPLUS_TOS_ACCESS_KEY", raising=False)
    monkeypatch.delenv("BYTEPLUS_TOS_SECRET_KEY", raising=False)
    monkeypatch.delenv("BYTEPLUS_TOS_ENDPOINT", raising=False)
    monkeypatch.delenv("BYTEPLUS_TOS_REGION", raising=False)
    monkeypatch.delenv("BYTEPLUS_TOS_BUCKET", raising=False)
    store = BytePlusTOSAssetStore()
    with pytest.raises(TOSConfigurationError, match="ENDPOINT"):
        store.validate_configuration()

    with pytest.raises(TOSConfigurationError, match="both TOS"):
        BytePlusTOSAssetStore(access_key="one", secret_key=None)

    with pytest.raises(TOSConfigurationError, match="endpoint"):
        BytePlusTOSAssetStore(
            access_key="a", secret_key="s", endpoint="https://tos.example.com/path",
            region="ap-southeast-1", bucket="private-bucket",
        ).validate_configuration()


def test_tos_rejects_symlink_source(tmp_path):
    if os.name == "nt":
        pytest.skip("symlink creation requires elevated Windows privileges")
    source = tmp_path / "source"
    source.write_bytes(b"private")
    link = tmp_path / "link"
    link.symlink_to(source)
    store = make_store(FakeTOSClient())
    with pytest.raises(ValueError, match="non-symlink"):
        store.put_file(link, "jobs/job-1/file", "application/octet-stream")


def test_official_tos_sdk_exposes_required_interfaces():
    import inspect
    import tos

    assert callable(tos.TosClientV2)
    assert callable(getattr(tos.TosClientV2, "put_object", None))
    assert callable(getattr(tos.TosClientV2, "head_object", None))
    assert callable(getattr(tos.TosClientV2, "pre_signed_url", None))
    assert callable(getattr(tos.TosClientV2, "delete_object", None))
    assert "forbid_overwrite" in inspect.signature(tos.TosClientV2.put_object).parameters
