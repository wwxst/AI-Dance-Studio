"""Private asset-store contract and deterministic local FakeTOS.

FakeTOS models object identity and short-lived GET signatures without opening
network sockets or using cloud credentials. It is intentionally mock-only.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
from contextlib import closing
from typing import Protocol, runtime_checkable
from urllib.parse import parse_qs, quote, unquote, urlsplit


MAX_OBJECT_BYTES = 200 * 1024 * 1024
MIN_URL_TTL_SECONDS = 60
MAX_URL_TTL_SECONDS = 7 * 86400
_FAKE_HOST = "fake-tos.local"


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not key or len(key) > 512:
        raise ValueError("invalid object key")
    if key.startswith("/") or "\\" in key or any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise ValueError("invalid object key")
    parts = key.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("invalid object key")
    return key


@dataclass(frozen=True)
class StoredObject:
    object_key: str
    sha256: str
    size_bytes: int
    mime_type: str


@dataclass(frozen=True)
class PresignedGet:
    uri: str = field(repr=False)
    expires_at: datetime

    def __post_init__(self):
        if not isinstance(self.expires_at, datetime) or self.expires_at.tzinfo is None:
            raise ValueError("presigned URL expiry must be timezone-aware")


@runtime_checkable
class AssetStore(Protocol):
    """Small object-store contract; Workflow owns cache and retention policy."""

    name: str
    is_mock: bool

    def put_file(self, source: Path, object_key: str, mime_type: str) -> StoredObject: ...

    def presign_get(self, object_key: str, expires_in_seconds: int) -> PresignedGet: ...

    def delete(self, object_key: str) -> None: ...

    def list_keys(self, prefix: str) -> tuple[str, ...]: ...


class FakeTOS:
    """Filesystem-backed TOS simulator with expiring HMAC-signed GET URLs."""

    name = "fake-tos"
    is_mock = True

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.objects_root = self.root / "objects"
        self.objects_root.mkdir(exist_ok=True)
        if self.objects_root.is_symlink():
            raise ValueError('FakeTOS object root must not be a symlink')
        self.database = self.root / "fake-tos.sqlite3"
        if self.database.is_symlink():
            raise ValueError('FakeTOS metadata database must not be a symlink')
        self.secret_path = self.root / ".signing-key"
        if os.name != "nt":
            os.chmod(self.root, 0o700)
            os.chmod(self.objects_root, 0o700)
        self._secret = self._load_secret()
        with closing(self._connect()) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS objects (
                    object_key TEXT PRIMARY KEY,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
                    mime_type TEXT NOT NULL
                )"""
            )
        if os.name != "nt":
            os.chmod(self.database, 0o600)

    def _connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _load_secret(self):
        if self.secret_path.is_symlink():
            raise ValueError("FakeTOS signing key must not be a symlink")
        if self.secret_path.exists():
            secret = self.secret_path.read_bytes()
            if len(secret) != 32:
                raise ValueError("invalid FakeTOS signing key")
            if os.name != "nt":
                os.chmod(self.secret_path, 0o600)
            return secret
        secret = secrets.token_bytes(32)
        try:
            descriptor = os.open(
                self.secret_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            return self._load_secret()
        with os.fdopen(descriptor, "wb") as output:
            output.write(secret)
            output.flush()
            os.fsync(output.fileno())
        return secret

    def _path(self, object_key, *, create_parent=False):
        key = _validate_key(object_key)
        root = self.objects_root.resolve()
        path = self.objects_root.joinpath(*key.split("/"))
        parent = path.parent
        if create_parent:
            parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = parent.resolve(strict=False)
        if not resolved_parent.is_relative_to(root):
            raise ValueError("object key escapes object store")
        cursor = self.objects_root
        for part in key.split("/")[:-1]:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError("symlink in object key path")
        if path.is_symlink():
            raise ValueError("object path must not be a symlink")
        return path

    @staticmethod
    def _hash_file(path):
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_OBJECT_BYTES:
                    raise ValueError("asset exceeds object size limit")
                digest.update(chunk)
        if size <= 0:
            raise ValueError("asset is empty")
        return digest.hexdigest(), size

    def put_file(self, source, object_key, mime_type):
        source = Path(source)
        if source.is_symlink() or not source.is_file():
            raise ValueError("asset source must be a regular non-symlink file")
        source = source.resolve(strict=True)
        if not isinstance(mime_type, str) or not mime_type or len(mime_type) > 128:
            raise ValueError("invalid asset MIME type")
        destination = self._path(object_key, create_parent=True)
        temporary = None
        digest = hashlib.sha256()
        size = 0
        try:
            with source.open("rb") as incoming, tempfile.NamedTemporaryFile(
                mode="wb", dir=destination.parent, prefix=".upload-", suffix=".part", delete=False
            ) as outgoing:
                temporary = Path(outgoing.name)
                while chunk := incoming.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_OBJECT_BYTES:
                        raise ValueError("asset exceeds object size limit")
                    digest.update(chunk)
                    outgoing.write(chunk)
                if size <= 0:
                    raise ValueError("asset is empty")
                outgoing.flush()
                os.fsync(outgoing.fileno())
            checksum = digest.hexdigest()
            if destination.exists():
                existing_hash, existing_size = self._hash_file(destination)
                if existing_hash != checksum or existing_size != size:
                    raise ValueError("object key already contains different bytes")
            else:
                try:
                    os.link(temporary, destination)
                except FileExistsError:
                    existing_hash, existing_size = self._hash_file(destination)
                    if existing_hash != checksum or existing_size != size:
                        raise ValueError("object key already contains different bytes") from None
            if os.name != "nt":
                os.chmod(destination, 0o600)
            with closing(self._connect()) as db, db:
                row = db.execute(
                    "SELECT sha256,size_bytes,mime_type FROM objects WHERE object_key=?",
                    (object_key,),
                ).fetchone()
                if row and row != (checksum, size, mime_type):
                    raise ValueError("object metadata conflicts with existing object")
                db.execute(
                    "INSERT OR IGNORE INTO objects(object_key,sha256,size_bytes,mime_type) VALUES (?,?,?,?)",
                    (object_key, checksum, size, mime_type),
                )
            return StoredObject(object_key, checksum, size, mime_type)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def presign_get(self, object_key, expires_in_seconds):
        key = _validate_key(object_key)
        if (type(expires_in_seconds) is not int
                or not MIN_URL_TTL_SECONDS <= expires_in_seconds <= MAX_URL_TTL_SECONDS):
            raise ValueError("presigned URL TTL must be between 60 seconds and 7 days")
        path = self._path(key)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT sha256,size_bytes FROM objects WHERE object_key=?", (key,)
            ).fetchone()
        if row is None or not path.is_file():
            raise FileNotFoundError("asset object does not exist")
        checksum, size = self._hash_file(path)
        if (checksum, size) != tuple(row):
            raise ValueError("stored asset failed integrity verification")
        expires = int(time.time()) + expires_in_seconds
        message = f"{key}\n{expires}".encode("utf-8")
        signature = hmac.new(self._secret, message, hashlib.sha256).hexdigest()
        uri = f"https://{_FAKE_HOST}/{quote(key, safe='/')}?expires={expires}&signature={signature}"
        return PresignedGet(uri, datetime.fromtimestamp(expires, timezone.utc))

    def read_presigned(self, uri):
        """Read a fake signed URL locally; never performs an HTTP request."""
        try:
            parsed = urlsplit(uri)
            query = parse_qs(parsed.query, strict_parsing=True)
            if (parsed.scheme != "https" or parsed.netloc != _FAKE_HOST
                    or parsed.username or parsed.password or parsed.fragment
                    or set(query) != {"expires", "signature"}
                    or len(query["expires"]) != 1 or len(query["signature"]) != 1):
                raise ValueError
            key = _validate_key(unquote(parsed.path.lstrip("/")))
            expires_text = query["expires"][0]
            if not expires_text.isdigit():
                raise ValueError
            expires = int(expires_text)
            if expires <= int(time.time()):
                raise ValueError("presigned URL has expired")
            expected = hmac.new(
                self._secret, f"{key}\n{expires}".encode("utf-8"), hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(query["signature"][0], expected):
                raise ValueError("invalid presigned URL signature")
            path = self._path(key)
            if not path.is_file():
                raise FileNotFoundError("asset object does not exist")
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT sha256,size_bytes FROM objects WHERE object_key=?", (key,)
                ).fetchone()
            if row is None:
                raise FileNotFoundError("asset object does not exist")
            checksum, size = self._hash_file(path)
            if (checksum, size) != tuple(row):
                raise ValueError("stored asset failed integrity verification")
            return path.read_bytes()
        except ValueError:
            raise
        except Exception:
            raise ValueError("invalid presigned URL") from None

    def delete(self, object_key):
        path = self._path(object_key)
        if path.exists():
            path.unlink()
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM objects WHERE object_key=?", (object_key,))
        parent = path.parent
        while parent != self.objects_root and parent.is_relative_to(self.objects_root):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent

    def list_keys(self, prefix):
        if not isinstance(prefix, str) or "\\" in prefix or ".." in prefix.split("/"):
            raise ValueError("invalid object prefix")
        keys = []
        for path in self.objects_root.rglob("*"):
            if path.is_symlink() or not path.is_file() or path.name.startswith("."):
                continue
            key = path.relative_to(self.objects_root).as_posix()
            if key.startswith(prefix):
                keys.append(key)
        return tuple(sorted(keys))
