"""BytePlus Vision AI DreamActor M2.0 provider adapter.

This adapter uses BytePlus' official legacy Vision AI SDK. The newer unified
Python SDK does not currently replace the Vision AI SDK path documented for
this service. All transport is injected in tests; CI never sends network calls.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import ipaddress
import json
import math
import os
import re
import threading
from collections.abc import Mapping
from urllib.parse import urlsplit

from .provider import (
    CancelUnsupported,
    GenerationRequest,
    PollCancelled,
    PollFailed,
    PollPending,
    PollReady,
    PollResult,
    PollUnavailable,
    PollUnknown,
    ProviderCapabilities,
    RemoteTaskRef,
    SubmissionAccepted,
    SubmissionRejected,
    SubmissionResult,
    SubmissionUnknown,
)


MODEL_ID = "dreamactor_m20_gen_video_cvtob"
API_VERSION = "2024-06-06"
REGION = "ap-singapore-1"
SERVICE = "cv"
SDK_VERSION = "v1.0.63"
MAX_IMAGE_BYTES = 4_700_000
MAX_VIDEO_DURATION_MS = 30_000
RESULT_URL_TTL_SECONDS = 3_600
TASK_RETENTION_SECONDS = 12 * 60 * 60
_RETRYABLE_CODES = frozenset({50429, 50430, 50500, 50501})
_INVALID_HOST_SUFFIXES = (".localhost", ".local", ".test", ".invalid")
_SDK_LOCK = threading.Lock()
_SDK_CLIENT = None
_SDK_CREDENTIAL_FINGERPRINT = None


class ProviderConfigurationError(ValueError):
    """Local configuration error detected before reserving or submitting a job."""


def _safe_identifier(value, limit=256):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    return value


def _public_asset_url(uri):
    """Require a public-looking HTTPS URL; DNS/public reachability is verified later."""
    if not isinstance(uri, str) or len(uri) > 4096:
        return False
    try:
        parsed = urlsplit(uri)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if (
        parsed.scheme.lower() != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in (None, 443)
        or host.lower() == "localhost"
        or host.lower().endswith(_INVALID_HOST_SUFFIXES)
        or "." not in host
    ):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return address.is_global


def _result_url(uri):
    """Validate the shape only; the existing downloader enforces HTTPS and host allowlist."""
    if not isinstance(uri, str) or len(uri) > 4096:
        return False
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in ("http", "https")
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
        and port in (None, 80, 443)
    )


def _response_mapping(value):
    return value if isinstance(value, Mapping) else None


def _exception_response(exc):
    """Read only a structured error body exposed by the SDK; never persist raw text."""
    for item in getattr(exc, "args", ()):
        if not isinstance(item, str):
            continue
        try:
            decoded = json.loads(item)
        except (TypeError, ValueError):
            continue
        if isinstance(decoded, Mapping) and type(decoded.get("code")) is int:
            return decoded
    return None


class BytePlusDreamActorProvider:
    """Provider implementation for Vision AI DreamActor M2.0.

    Credentials are read only from BYTEPLUS_VISION_ACCESS_KEY and
    BYTEPLUS_VISION_SECRET_KEY. They are never placed in repr, requests, or logs.
    Pass a client implementing the two VisualService methods to test offline.
    """

    name = "byteplus"
    model = MODEL_ID
    is_mock = False
    account_scope = "vision-ap-singapore-1-default"
    capabilities = ProviderCapabilities(
        provider=name,
        model=model,
        image_mime_types=("image/jpeg", "image/jpg", "image/png"),
        video_mime_types=("video/mp4", "video/quicktime", "video/webm"),
        max_image_bytes=MAX_IMAGE_BYTES,
        supports_cancel=None,
        task_retention_seconds=TASK_RETENTION_SECONDS,
        result_retention_seconds=RESULT_URL_TTL_SECONDS,
        price_per_output_second_usd=Decimal("0.05"),
        max_concurrency=1,
    )

    def __init__(
        self,
        access_key=None,
        secret_key=None,
        *,
        client=None,
        account_scope=None,
        connect_timeout_seconds=10,
        read_timeout_seconds=30,
    ):
        access_key = access_key if access_key is not None else os.getenv("BYTEPLUS_VISION_ACCESS_KEY")
        secret_key = secret_key if secret_key is not None else os.getenv("BYTEPLUS_VISION_SECRET_KEY")
        if (access_key is None) != (secret_key is None):
            raise ProviderConfigurationError("both BytePlus Vision access and secret keys are required")
        if access_key is not None and (
            not isinstance(access_key, str) or not access_key.strip()
            or not isinstance(secret_key, str) or not secret_key.strip()
        ):
            raise ProviderConfigurationError("BytePlus Vision credentials must be non-empty strings")
        if type(connect_timeout_seconds) is not int or not 1 <= connect_timeout_seconds <= 60:
            raise ValueError("connect timeout must be between 1 and 60 seconds")
        if type(read_timeout_seconds) is not int or not 1 <= read_timeout_seconds <= 120:
            raise ValueError("read timeout must be between 1 and 120 seconds")
        scope = account_scope or self.account_scope
        if not isinstance(scope, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", scope):
            raise ValueError("invalid BytePlus account scope")
        self._access_key = access_key.strip() if access_key is not None else None
        self._secret_key = secret_key.strip() if secret_key is not None else None
        self._client = client
        self._injected_client = client is not None
        self.account_scope = scope
        self.connect_timeout_seconds = connect_timeout_seconds
        self.read_timeout_seconds = read_timeout_seconds

    def __repr__(self):
        return (
            "BytePlusDreamActorProvider("
            f"model={self.model!r}, region={REGION!r}, "
            f"account_scope={self.account_scope!r}, credentials=[redacted])"
        )

    def _check_sdk(self):
        if self._injected_client:
            return
        if not self._access_key or not self._secret_key:
            raise ProviderConfigurationError(
                "set BYTEPLUS_VISION_ACCESS_KEY and BYTEPLUS_VISION_SECRET_KEY before enabling BytePlus"
            )
        try:
            from byteplus_sdk.visual.VisualService import VisualService
        except ImportError:
            raise ProviderConfigurationError(
                'install the official Vision AI SDK with: pip install -e ".[byteplus]"'
            ) from None
        for method in ("cv_sync2async_submit_task", "cv_sync2async_get_result"):
            if not callable(getattr(VisualService, method, None)):
                raise ProviderConfigurationError("installed BytePlus SDK lacks required Vision AI methods")

    def preflight(self):
        """Validate SDK installation and credentials without making a request."""
        self._check_sdk()
        return True

    def _get_client(self):
        if self._client is not None:
            return self._client
        self._check_sdk()
        global _SDK_CLIENT, _SDK_CREDENTIAL_FINGERPRINT
        fingerprint = hashlib.sha256(
            (self._access_key + "\0" + self._secret_key).encode("utf-8")
        ).hexdigest()
        with _SDK_LOCK:
            if _SDK_CLIENT is not None and _SDK_CREDENTIAL_FINGERPRINT != fingerprint:
                raise ProviderConfigurationError(
                    "one BytePlus Vision credential pair per process is supported"
                )
            if _SDK_CLIENT is None:
                from byteplus_sdk.visual.VisualService import VisualService
                client = VisualService()
                client.set_ak(self._access_key)
                client.set_sk(self._secret_key)
                client.service_info.connection_timeout = self.connect_timeout_seconds
                client.service_info.socket_timeout = self.read_timeout_seconds
                _SDK_CLIENT = client
                _SDK_CREDENTIAL_FINGERPRINT = fingerprint
            self._client = _SDK_CLIENT
        return self._client

    def validate(self, request: GenerationRequest) -> None:
        """Perform all local contract checks before Workflow reserves budget."""
        if not isinstance(request, GenerationRequest):
            raise TypeError("request must be a GenerationRequest")
        if request.model_id != MODEL_ID:
            raise ValueError("unsupported BytePlus DreamActor model identifier")
        if request.api_version != API_VERSION:
            raise ValueError("unsupported BytePlus Vision API version")
        if request.region != REGION:
            raise ValueError("DreamActor M2.0 requires the ap-singapore-1 region")
        image, dance = request.image, request.dance
        if image.mime_type.lower() not in self.capabilities.image_mime_types:
            raise ValueError("DreamActor image must be JPEG, JPG or PNG")
        if image.size_bytes > MAX_IMAGE_BYTES:
            raise ValueError("DreamActor image exceeds the 4.7 MB limit")
        if image.width is None or image.height is None:
            raise ValueError("DreamActor image dimensions are required")
        # The public documentation gives 480x480 to 1920x1080 but does not
        # unambiguously specify portrait orientation. Keep a conservative
        # orientation-neutral envelope and record this as a real-account check.
        if min(image.width, image.height) < 480 or max(image.width, image.height) > 1920:
            raise ValueError("DreamActor image dimensions are outside the documented envelope")
        if not _public_asset_url(image.uri):
            raise ValueError("DreamActor image URL must be a public HTTPS URL")
        if dance.mime_type.lower() not in self.capabilities.video_mime_types:
            raise ValueError("DreamActor video must be MP4, MOV or WebM")
        if dance.duration_ms is None or dance.duration_ms > MAX_VIDEO_DURATION_MS:
            raise ValueError("DreamActor reference video must be at most 30 seconds")
        if dance.width is None or dance.height is None:
            raise ValueError("DreamActor video dimensions are required")
        if (
            dance.width < 200 or dance.height < 200
            or dance.width > 2048 or dance.height > 1440
        ):
            raise ValueError("DreamActor video dimensions are outside the documented range")
        if not _public_asset_url(dance.uri):
            raise ValueError("DreamActor video URL must be a public HTTPS URL")
        unknown_options = set(request.options) - {"cut_result_first_second_switch"}
        if unknown_options:
            raise ValueError("unsupported DreamActor options: " + ", ".join(sorted(unknown_options)))
        if (
            "cut_result_first_second_switch" in request.options
            and type(request.options["cut_result_first_second_switch"]) is not bool
        ):
            raise ValueError("cut_result_first_second_switch must be boolean")
        self._check_sdk()

    @staticmethod
    def _body(request):
        cut_first = request.options.get("cut_result_first_second_switch", True)
        return {
            "req_key": MODEL_ID,
            "image_urls": [request.image.uri],
            "video_url": request.dance.uri,
            "cut_result_first_second_switch": cut_first,
        }

    @staticmethod
    def _submission_error(response):
        code = response.get("code")
        if type(code) is not int:
            return SubmissionUnknown("malformed provider error response")
        return SubmissionRejected(
            code=str(code),
            message=f"BytePlus rejected the submission (code {code})",
            retryable=code in _RETRYABLE_CODES,
        )

    def submit(self, request: GenerationRequest) -> SubmissionResult:
        self.validate(request)
        body = self._body(request)
        try:
            response = self._get_client().cv_sync2async_submit_task(body)
        except Exception as exc:
            structured = _exception_response(exc)
            if structured is not None and structured.get("code") != 10000:
                return self._submission_error(structured)
            # A transport exception may occur after the service accepted the job.
            return SubmissionUnknown("BytePlus submission transport outcome is unknown")

        response = _response_mapping(response)
        if response is None or type(response.get("code")) is not int:
            return SubmissionUnknown("BytePlus returned a malformed submission response")
        if response["code"] != 10000:
            return self._submission_error(response)
        data = response.get("data")
        task_id = data.get("task_id") if isinstance(data, Mapping) else None
        if _safe_identifier(task_id) is None:
            # A success envelope without a task ID cannot safely be retried.
            return SubmissionUnknown("BytePlus success response did not contain a valid task ID")
        request_id = _safe_identifier(response.get("request_id"))
        return SubmissionAccepted(remote_id=task_id, provider_request_id=request_id)

    def poll(self, remote_task: RemoteTaskRef) -> PollResult:
        if not isinstance(remote_task, RemoteTaskRef):
            raise TypeError("poll expects a RemoteTaskRef")
        if remote_task.provider != self.name or remote_task.account_scope != self.account_scope:
            return PollUnavailable("remote task belongs to another BytePlus account")
        body = {"req_key": MODEL_ID, "task_id": remote_task.remote_id}
        try:
            response = self._get_client().cv_sync2async_get_result(body)
        except Exception:
            # Polling is read-only. The Workflow may safely retry it later.
            return PollUnknown("BytePlus result query transport error")

        response = _response_mapping(response)
        if response is None or type(response.get("code")) is not int:
            return PollUnknown("malformed_provider_response")
        if response["code"] != 10000:
            # Per the API contract, data must be ignored when outer code != 10000.
            return PollUnknown(f"provider_api_error_{response['code']}")
        data = response.get("data")
        if not isinstance(data, Mapping):
            return PollUnknown("missing_result_data")
        status = data.get("status")
        if status in ("in_queue", "generating"):
            return PollPending(raw_status=status)
        if status == "canceled":
            return PollCancelled()
        if status in ("expired", "not_found"):
            return PollUnavailable(status)
        if status != "done":
            return PollUnknown("unknown_provider_status" if status is not None else "missing_status")

        raw_result = data.get("resp_data")
        if isinstance(raw_result, str):
            try:
                result_data = json.loads(raw_result)
            except (TypeError, ValueError):
                return PollFailed("INVALID_RESULT_DATA", "BytePlus returned malformed result metadata")
        elif isinstance(raw_result, Mapping):
            result_data = raw_result
        else:
            return PollFailed("MISSING_RESULT_DATA", "BytePlus completed without result metadata")
        if not isinstance(result_data, Mapping):
            return PollFailed("INVALID_RESULT_DATA", "BytePlus returned invalid result metadata")
        result_uri = result_data.get("video_url")
        if not _result_url(result_uri):
            return PollFailed("MISSING_RESULT_URL", "BytePlus completed without a valid video URL")
        duration = result_data.get("Duration")
        metadata = {"provider": self.name, "model": self.model}
        if isinstance(duration, (str, int, float)) and not isinstance(duration, bool):
            try:
                numeric_duration = float(duration)
                if math.isfinite(numeric_duration) and numeric_duration > 0:
                    metadata["duration_seconds"] = numeric_duration
            except (TypeError, ValueError, OverflowError):
                pass
        request_id = _safe_identifier(response.get("request_id"))
        if request_id:
            metadata["provider_request_id"] = request_id
        return PollReady(
            result_uri=result_uri,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=RESULT_URL_TTL_SECONDS),
            metadata=metadata,
        )

    def cancel(self, remote_task: RemoteTaskRef) -> CancelUnsupported:
        if not isinstance(remote_task, RemoteTaskRef):
            raise TypeError("cancel expects a RemoteTaskRef")
        # The generic SDK has CVCancelTask, but DreamActor-specific cancellation
        # and billing-stop semantics have not been verified for this model.
        return CancelUnsupported("DreamActor M2.0 cancellation semantics are not verified")
