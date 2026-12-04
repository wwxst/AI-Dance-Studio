"""Offline model simulator. Its database represents a separate remote service."""
import sqlite3
from contextlib import closing
from typing import overload
from uuid import uuid4

from .provider import (
    CancelUnsupported,
    GenerationRequest,
    PollReady,
    PollResult,
    PollUnavailable,
    ProviderCapabilities,
    RemoteTaskRef,
    SubmissionAccepted,
    SubmissionResult,
)


class Rejected(Exception):
    """The provider has positively confirmed that it did not accept a request."""


class FakeProvider:
    """Offline provider implementing the typed contract and the P1 compatibility API.

    The string-based submit/poll calls remain temporarily for Workflow P1. P3B
    will move Workflow to the typed GenerationRequest/RemoteTaskRef contract.
    """

    name = "fake"
    model = "offline-motion-fixture"
    is_mock = True
    account_scope = "local"
    capabilities = ProviderCapabilities(
        provider=name,
        model=model,
        image_mime_types=("image/png", "image/jpeg"),
        video_mime_types=("video/mp4", "video/quicktime", "video/webm"),
        supports_cancel=False,
    )

    def __init__(self, database):
        self.database = database
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, job_id TEXT NOT NULL)")

    def validate(self, request: GenerationRequest) -> None:
        """Validate the provider-specific portion without performing I/O."""
        if not isinstance(request, GenerationRequest):
            raise TypeError("request must be a GenerationRequest")
        if request.model_id != self.model:
            raise ValueError("FakeProvider only accepts its offline fixture model")
        if request.image.mime_type not in self.capabilities.image_mime_types:
            raise ValueError("unsupported fake image MIME type")
        if request.dance.mime_type not in self.capabilities.video_mime_types:
            raise ValueError("unsupported fake dance MIME type")

    def _submit(self, correlation_id: str) -> str:
        remote_id = uuid4().hex
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO requests VALUES (?, ?)", (remote_id, correlation_id))
        return remote_id

    @overload
    def submit(self, request: GenerationRequest) -> SubmissionResult: ...

    @overload
    def submit(self, request: str) -> str: ...

    def submit(self, request: GenerationRequest | str) -> SubmissionResult | str:
        if isinstance(request, GenerationRequest):
            self.validate(request)
            return SubmissionAccepted(remote_id=self._submit(request.correlation_id))
        if isinstance(request, str) and request:
            return self._submit(request)
        raise TypeError("submit expects a GenerationRequest or a non-empty legacy job id")

    def _exists(self, remote_id: str) -> bool:
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT 1 FROM requests WHERE id=?", (remote_id,)).fetchone() is not None

    @overload
    def poll(self, remote_task: RemoteTaskRef) -> PollResult: ...

    @overload
    def poll(self, remote_task: str) -> str: ...

    def poll(self, remote_task: RemoteTaskRef | str) -> PollResult | str:
        if isinstance(remote_task, RemoteTaskRef):
            if remote_task.provider != self.name or remote_task.account_scope != self.account_scope:
                return PollUnavailable("remote task belongs to another provider account")
            if self._exists(remote_task.remote_id):
                return PollReady(
                    result_uri=f"fake://result/{remote_task.remote_id}",
                    metadata={"mock": True},
                )
            return PollUnavailable("fake remote task does not exist")
        if isinstance(remote_task, str) and remote_task:
            return "result_ready" if self._exists(remote_task) else "unavailable"
        raise TypeError("poll expects a RemoteTaskRef or non-empty legacy remote id")

    def cancel(self, remote_task: RemoteTaskRef) -> CancelUnsupported:
        if not isinstance(remote_task, RemoteTaskRef):
            raise TypeError("cancel expects a RemoteTaskRef")
        return CancelUnsupported("FakeProvider does not simulate remote cancellation")

    def count(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT count(*) FROM requests").fetchone()[0]

    def lookup(self, job_id):
        with closing(sqlite3.connect(self.database)) as db:
            return [r[0] for r in db.execute(
                "SELECT id FROM requests WHERE job_id=? ORDER BY id", (job_id,)
            )]
