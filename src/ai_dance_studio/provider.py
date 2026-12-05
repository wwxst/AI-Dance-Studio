"""Small, typed contract shared by offline and remote motion providers.

Provider methods describe remote-model outcomes only. Workflow owns task state,
budget reservations, retries, persistence, and artifact lifecycle.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import json
import math
import re
from types import MappingProxyType
from typing import Any, Mapping, Protocol, TypeAlias, runtime_checkable


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _text(value: str, name: str, limit: int = 1024) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"invalid {name}")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f"invalid {name}")


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _frozen_mapping(value: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    copied = dict(value)
    if any(not isinstance(key, str) or not key for key in copied):
        raise ValueError(f"invalid {name} key")
    try:
        encoded = json.dumps(copied, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must contain JSON-compatible values") from None
    if len(encoded.encode("utf-8")) > 16 * 1024:
        raise ValueError(f"{name} is too large")
    return _freeze_json(json.loads(encoded))


@dataclass(frozen=True)
class AssetReference:
    """A verified media asset plus a provider-readable URI.

    The URI may be a short-lived signed URL. It is deliberately excluded from
    repr so routine logging cannot disclose bearer credentials.
    """

    uri: str = field(repr=False)
    sha256: str
    mime_type: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None

    def __post_init__(self) -> None:
        _text(self.uri, "asset URI", 4096)
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise ValueError("asset sha256 must be 64 lowercase hexadecimal characters")
        _text(self.mime_type, "asset MIME type", 128)
        if type(self.size_bytes) is not int or self.size_bytes <= 0:
            raise ValueError("asset size_bytes must be a positive integer")
        for name in ("width", "height", "duration_ms"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"asset {name} must be a positive integer")


@dataclass(frozen=True)
class GenerationRequest:
    """Immutable, provider-neutral description of one motion-transfer request."""

    correlation_id: str
    model_id: str
    api_version: str
    region: str
    image: AssetReference
    dance: AssetReference
    options: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        _text(self.correlation_id, "correlation_id", 128)
        _text(self.model_id, "model_id", 256)
        _text(self.api_version, "api_version", 128)
        _text(self.region, "region", 128)
        if not isinstance(self.image, AssetReference) or not isinstance(self.dance, AssetReference):
            raise TypeError("image and dance must be AssetReference instances")
        object.__setattr__(self, "options", _frozen_mapping(self.options, "options"))


@dataclass(frozen=True)
class RemoteTaskRef:
    """A remote task identity scoped to its provider account."""

    provider: str
    account_scope: str
    remote_id: str

    def __post_init__(self) -> None:
        _text(self.provider, "provider", 128)
        _text(self.account_scope, "account_scope", 256)
        _text(self.remote_id, "remote_id", 256)


@dataclass(frozen=True)
class ProviderCapabilities:
    """Known provider limits; None means the value has not been verified."""

    provider: str
    model: str
    image_mime_types: tuple[str, ...] | None = None
    video_mime_types: tuple[str, ...] | None = None
    max_image_bytes: int | None = None
    max_video_bytes: int | None = None
    supports_cancel: bool | None = None
    task_retention_seconds: int | None = None
    result_retention_seconds: int | None = None
    price_per_output_second_usd: Decimal | None = None
    max_concurrency: int | None = None

    def __post_init__(self) -> None:
        _text(self.provider, "capability provider", 128)
        _text(self.model, "capability model", 256)
        for name in ("image_mime_types", "video_mime_types"):
            value = getattr(self, name)
            if value is not None:
                if not isinstance(value, tuple) or any(not isinstance(item, str) or not item for item in value):
                    raise ValueError(f"{name} must be a tuple of non-empty strings")
        for name in ("max_image_bytes", "max_video_bytes", "task_retention_seconds",
                     "result_retention_seconds", "max_concurrency"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"{name} must be a positive integer or None")
        if self.supports_cancel is not None and type(self.supports_cancel) is not bool:
            raise ValueError("supports_cancel must be bool or None")
        price = self.price_per_output_second_usd
        if price is not None and (not isinstance(price, Decimal) or not price.is_finite() or price < 0):
            raise ValueError("price must be a finite non-negative Decimal or None")


# Submission results are values, not exceptions. Unknown means the remote side
# may have accepted the request; callers must not blindly submit it again.
@dataclass(frozen=True)
class SubmissionAccepted:
    remote_id: str
    provider_request_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.remote_id, "remote_id", 256)
        if self.provider_request_id is not None:
            _text(self.provider_request_id, "provider_request_id", 256)


@dataclass(frozen=True)
class SubmissionRejected:
    code: str
    message: str
    retryable: bool = False

    def __post_init__(self) -> None:
        _text(self.code, "rejection code", 128)
        _text(self.message, "rejection message", 1024)
        if type(self.retryable) is not bool:
            raise ValueError("retryable must be bool")


@dataclass(frozen=True)
class SubmissionUnknown:
    reason: str

    def __post_init__(self) -> None:
        _text(self.reason, "unknown submission reason", 1024)


SubmissionResult: TypeAlias = SubmissionAccepted | SubmissionRejected | SubmissionUnknown


@dataclass(frozen=True)
class PollPending:
    raw_status: str
    retry_after_seconds: float | None = None

    def __post_init__(self) -> None:
        _text(self.raw_status, "pending status", 128)
        value = self.retry_after_seconds
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not math.isfinite(value) or value < 0):
            raise ValueError("retry_after_seconds must be finite and non-negative")


@dataclass(frozen=True)
class PollReady:
    result_uri: str = field(repr=False)
    expires_at: datetime | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        _text(self.result_uri, "result URI", 4096)
        if self.expires_at is not None:
            if (not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None
                    or self.expires_at.utcoffset() is None):
                raise ValueError("expires_at must be a timezone-aware datetime")
        object.__setattr__(self, "metadata", _frozen_mapping(self.metadata, "result metadata"))


@dataclass(frozen=True)
class PollFailed:
    code: str
    message: str

    def __post_init__(self) -> None:
        _text(self.code, "failure code", 128)
        _text(self.message, "failure message", 1024)


@dataclass(frozen=True)
class PollCancelled:
    pass


@dataclass(frozen=True)
class PollUnavailable:
    reason: str

    def __post_init__(self) -> None:
        _text(self.reason, "unavailable reason", 1024)


@dataclass(frozen=True)
class PollUnknown:
    raw_status: str

    def __post_init__(self) -> None:
        _text(self.raw_status, "unknown provider status", 256)


PollResult: TypeAlias = PollPending | PollReady | PollFailed | PollCancelled | PollUnavailable | PollUnknown


@dataclass(frozen=True)
class Cancelled:
    pass


@dataclass(frozen=True)
class CancelPending:
    raw_status: str

    def __post_init__(self) -> None:
        _text(self.raw_status, "cancel status", 128)


@dataclass(frozen=True)
class CancelRejected:
    code: str
    message: str

    def __post_init__(self) -> None:
        _text(self.code, "cancel rejection code", 128)
        _text(self.message, "cancel rejection message", 1024)


@dataclass(frozen=True)
class CancelUnsupported:
    reason: str

    def __post_init__(self) -> None:
        _text(self.reason, "cancel unsupported reason", 1024)


CancelResult: TypeAlias = Cancelled | CancelPending | CancelRejected | CancelUnsupported


@runtime_checkable
class Provider(Protocol):
    """Minimal structural contract for a motion-generation provider."""

    name: str
    model: str
    account_scope: str
    is_mock: bool
    capabilities: ProviderCapabilities

    def validate(self, request: GenerationRequest) -> None: ...

    def submit(self, request: GenerationRequest) -> SubmissionResult: ...

    def poll(self, remote_task: RemoteTaskRef) -> PollResult: ...

    def cancel(self, remote_task: RemoteTaskRef) -> CancelResult: ...
