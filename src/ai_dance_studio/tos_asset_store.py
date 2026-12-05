"""Production BytePlus TOS adapter for private, short-lived model input assets.

This module is lazy: importing it never creates a client or makes a network call.
Tests inject a client. Production configuration must supply endpoint, region and
bucket explicitly; no bucket is created and no public ACL is applied.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .asset_store import (
    MAX_OBJECT_BYTES,
    MAX_URL_TTL_SECONDS,
    MIN_URL_TTL_SECONDS,
    PresignedGet,
    StoredObject,
    _validate_key,
)


_BUCKET = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_REGION = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")


class TOSConfigurationError(ValueError):
    """Local TOS configuration error detected before any network request."""


def _not_found(exc):
    if isinstance(exc, FileNotFoundError):
        return True
    status = getattr(exc, "status_code", None)
    if status == 404:
        return True
    code = str(getattr(exc, "code", "") or "").lower()
    ec = str(getattr(exc, "ec", "") or "").lower()
    return code in {"nosuchkey", "nosuchobject", "notfound", "404"} or ec in {
        "nosuchkey", "nosuchobject", "notfound", "404"
    }


class BytePlusTOSAssetStore:
    """AssetStore implementation using the official TOS Python SDK."""

    name = "byteplus-tos"
    is_mock = False

    def __init__(
        self,
        *,
        access_key=None,
        secret_key=None,
        endpoint=None,
        region=None,
        bucket=None,
        client=None,
        connection_timeout_seconds=10,
        socket_timeout_seconds=30,
        max_retry_count=3,
    ):
        self._access_key = access_key if access_key is not None else os.getenv("BYTEPLUS_TOS_ACCESS_KEY")
        self._secret_key = secret_key if secret_key is not None else os.getenv("BYTEPLUS_TOS_SECRET_KEY")
        self.endpoint = endpoint if endpoint is not None else os.getenv("BYTEPLUS_TOS_ENDPOINT")
        self.region = region if region is not None else os.getenv("BYTEPLUS_TOS_REGION")
        self.bucket = bucket if bucket is not None else os.getenv("BYTEPLUS_TOS_BUCKET")
        if (self._access_key is None) != (self._secret_key is None):
            raise TOSConfigurationError("both TOS access and secret keys are required")
        if self._access_key is not None and (
            not isinstance(self._access_key, str) or not self._access_key.strip()
            or not isinstance(self._secret_key, str) or not self._secret_key.strip()
        ):
            raise TOSConfigurationError("TOS credentials must be non-empty strings")
        if type(connection_timeout_seconds) is not int or not 1 <= connection_timeout_seconds <= 60:
            raise ValueError("TOS connection timeout must be between 1 and 60 seconds")
        if type(socket_timeout_seconds) is not int or not 1 <= socket_timeout_seconds <= 120:
            raise ValueError("TOS socket timeout must be between 1 and 120 seconds")
        if type(max_retry_count) is not int or not 0 <= max_retry_count <= 5:
            raise ValueError("TOS max retry count must be between 0 and 5")
        self.connection_timeout_seconds = connection_timeout_seconds
        self.socket_timeout_seconds = socket_timeout_seconds
        self.max_retry_count = max_retry_count
        self._client = client

    def __repr__(self):
        return (
            f"BytePlusTOSAssetStore(endpoint={self.endpoint!r}, region={self.region!r}, "
            f"bucket={self.bucket!r}, credentials=[redacted])"
        )

    def validate_configuration(self):
        if not isinstance(self.endpoint, str) or not self.endpoint.strip():
            raise TOSConfigurationError("set BYTEPLUS_TOS_ENDPOINT")
        endpoint = self.endpoint.strip()
        parsed = urlsplit("//" + endpoint)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or parsed.port not in (None, 443)
            or "." not in parsed.hostname
        ):
            raise TOSConfigurationError("TOS endpoint must be a hostname without scheme or path")
        if not isinstance(self.region, str) or not _REGION.fullmatch(self.region):
            raise TOSConfigurationError("set a valid BYTEPLUS_TOS_REGION")
        if not isinstance(self.bucket, str) or not _BUCKET.fullmatch(self.bucket):
            raise TOSConfigurationError("set a valid BYTEPLUS_TOS_BUCKET")
        if self._client is None:
            if not self._access_key or not self._secret_key:
                raise TOSConfigurationError(
                    "set BYTEPLUS_TOS_ACCESS_KEY and BYTEPLUS_TOS_SECRET_KEY"
                )
            try:
                import tos  # noqa: F401
            except ImportError:
                raise TOSConfigurationError(
                    'install the official TOS SDK with: pip install -e ".[byteplus]"'
                ) from None
        return True

    def _get_client(self):
        if self._client is not None:
            return self._client
        self.validate_configuration()
        import tos
        self._client = tos.TosClientV2(
            self._access_key,
            self._secret_key,
            'https://' + self.endpoint.strip(),
            self.region,
            connection_time=self.connection_timeout_seconds,
            socket_timeout=self.socket_timeout_seconds,
            max_retry_count=self.max_retry_count,
            enable_verify_ssl=True,
            enable_crc=True,
        )
        return self._client

    @staticmethod
    def _hash_open_file(source):
        digest = hashlib.sha256()
        size = 0
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_OBJECT_BYTES:
                raise ValueError("asset exceeds object size limit")
            digest.update(chunk)
        if size <= 0:
            raise ValueError("asset is empty")
        return digest.hexdigest(), size

    @staticmethod
    def _verify_head(head, checksum, size, mime_type):
        metadata = getattr(head, "meta", None)
        actual_hash = metadata.get("sha256") if isinstance(metadata, dict) else None
        actual_size = getattr(head, "content_length", None)
        actual_mime = getattr(head, "content_type", None)
        if (actual_hash, actual_size, actual_mime) != (checksum, size, mime_type):
            raise ValueError("existing TOS object metadata does not match requested content")

    def _head_if_exists(self, key):
        try:
            return self._get_client().head_object(self.bucket, key)
        except Exception as exc:
            if _not_found(exc):
                return None
            raise RuntimeError(f"TOS object metadata lookup failed: {type(exc).__name__}") from None

    def put_file(self, source, object_key, mime_type):
        key = _validate_key(object_key)
        if not isinstance(mime_type, str) or not mime_type.strip() or len(mime_type) > 128:
            raise ValueError("invalid asset MIME type")
        path = Path(source)
        if path.is_symlink() or not path.is_file():
            raise ValueError("asset source must be a regular non-symlink file")
        client = self._get_client()

        with path.open("rb") as incoming:
            before = os.fstat(incoming.fileno())
            checksum, size = self._hash_open_file(incoming)
            incoming.seek(0)
            existing = self._head_if_exists(key)
            if existing is not None:
                self._verify_head(existing, checksum, size, mime_type)
                return StoredObject(key, checksum, size, mime_type)

            try:
                client.put_object(
                    self.bucket,
                    key,
                    content_length=size,
                    content_sha256=checksum,
                    content_type=mime_type,
                    meta={"sha256": checksum},
                    forbid_overwrite=True,
                    content=incoming,
                )
            except Exception as upload_error:
                # A timeout may occur after the object was committed. HEAD is safe
                # and content metadata proves whether this exact upload succeeded.
                existing = self._head_if_exists(key)
                if existing is None:
                    raise RuntimeError(
                        f"TOS object upload failed: {type(upload_error).__name__}"
                    ) from None
                self._verify_head(existing, checksum, size, mime_type)

            after = os.fstat(incoming.fileno())
            path_after = path.stat()
            identity_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            identity_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            if identity_before != identity_after or path_after.st_ino != before.st_ino:
                # Do not delete an object potentially shared by another process.
                raise ValueError("asset source changed while uploading")
            # Verify TOS metadata after the upload, including the stored hash and MIME.
            head = self._head_if_exists(key)
            if head is None:
                raise RuntimeError("TOS upload returned but object cannot be found")
            self._verify_head(head, checksum, size, mime_type)
        return StoredObject(key, checksum, size, mime_type)

    def presign_get(self, object_key, expires_in_seconds):
        key = _validate_key(object_key)
        if (
            type(expires_in_seconds) is not int
            or not MIN_URL_TTL_SECONDS <= expires_in_seconds <= MAX_URL_TTL_SECONDS
        ):
            raise ValueError("presigned URL TTL must be between 60 seconds and 7 days")
        import tos
        result = self._get_client().pre_signed_url(
            tos.HttpMethodType.Http_Method_Get,
            bucket=self.bucket,
            key=key,
            expires=expires_in_seconds,
        )
        uri = getattr(result, "signed_url", None)
        if not isinstance(uri, str) or len(uri) > 4096:
            raise ValueError("TOS SDK returned an invalid presigned URL")
        parsed = urlsplit(uri)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise ValueError("TOS presigned URL must use HTTPS")
        return PresignedGet(
            uri=uri,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
        )

    def delete(self, object_key):
        key = _validate_key(object_key)
        try:
            self._get_client().delete_object(self.bucket, key)
        except Exception as exc:
            if not _not_found(exc):
                raise RuntimeError(f"TOS object deletion failed: {type(exc).__name__}") from None

    def list_keys(self, prefix):
        if not isinstance(prefix, str) or not prefix or "\\" in prefix or ".." in prefix.split("/"):
            raise ValueError("invalid object prefix")
        client = self._get_client()
        keys = []
        marker = None
        seen_markers = set()
        while True:
            kwargs = {"prefix": prefix, "max_keys": 1000}
            if marker:
                kwargs["marker"] = marker
            page = client.list_objects(self.bucket, **kwargs)
            for item in getattr(page, "contents", ()):
                key = getattr(item, "key", None)
                if isinstance(key, str) and key.startswith(prefix):
                    keys.append(_validate_key(key))
            if not getattr(page, "is_truncated", False):
                break
            next_marker = getattr(page, "next_marker", None)
            if not next_marker and getattr(page, "contents", None):
                next_marker = page.contents[-1].key
            if not next_marker or next_marker == marker or next_marker in seen_markers:
                raise RuntimeError("TOS object listing did not advance its pagination marker")
            seen_markers.add(next_marker)
            marker = next_marker
        return tuple(sorted(set(keys)))

    def close(self):
        close = getattr(self._client, "close", None)
        if callable(close):
            close()
