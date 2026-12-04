"""Bounded HTTPS downloader for provider-owned result URLs."""
import hashlib
import ipaddress
import os
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


class DownloadError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _validate_url(url, allowed_hosts):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        port = parsed.port
    except (ValueError, UnicodeError, AttributeError):
        raise DownloadError("invalid download URL") from None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise DownloadError("IP literal download hosts are not allowed")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.fragment:
        raise DownloadError("download URL must be an HTTPS provider URL")
    allowed = {h.encode("idna").decode("ascii").lower() for h in allowed_hosts}
    if port not in (None, 443) or host not in allowed:
        raise DownloadError("download host is not allowlisted")
    return host


def download_to_file(url, destination, *, allowed_hosts, max_bytes=200 * 1024 * 1024,
                     timeout=30, total_timeout=300, opener=None, chunk_size=1024 * 1024):
    """Stream to a same-directory temporary file; publish only a complete response.

    Redirects are deliberately rejected. timeout limits socket operations; total_timeout
    is checked between streamed reads. A provider CDN host must be explicitly allowlisted.
    """
    if (not allowed_hosts or type(max_bytes) is not int or max_bytes <= 0
            or not 0 < timeout <= 120 or not 0 < total_timeout <= 3600 or chunk_size <= 0):
        raise DownloadError("invalid download limits")
    _validate_url(url, allowed_hosts)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        raise DownloadError("destination already exists")
    client = opener or urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "AI-Dance-Studio/0.1"})
    response = None
    temporary = None
    try:
        deadline = time.monotonic() + total_timeout
        response = client.open(request, timeout=min(timeout, total_timeout))
        status = getattr(response, "status", None)
        if status is None and hasattr(response, "getcode"):
            status = response.getcode()
        if status != 200:
            raise DownloadError("provider download returned a non-200 response")
        headers = response.headers
        length = headers.get("Content-Length")
        expected = None
        if length is not None:
            if not str(length).isdigit():
                raise DownloadError("invalid content length")
            expected = int(length)
            if expected <= 0 or expected > max_bytes:
                raise DownloadError("download exceeds size limit")
        digest = hashlib.sha256()
        total = 0
        with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent,
                                         prefix=f".{destination.name}.", suffix=".part",
                                         delete=False) as output:
            temporary = Path(output.name)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DownloadError("download total time limit exceeded")
                sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
                if sock is not None:
                    sock.settimeout(min(timeout, remaining))
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise DownloadError("download exceeds size limit")
                digest.update(chunk)
                output.write(chunk)
            if total <= 0 or (expected is not None and total != expected):
                raise DownloadError("download is empty or truncated")
            output.flush()
            os.fsync(output.fileno())
        if destination.exists() or destination.is_symlink():
            raise DownloadError("destination already exists")
        # Hard-link publication is atomic and does not overwrite a concurrent file.
        os.link(temporary, destination)
        temporary.unlink()
        temporary = None
        if os.name != "nt":
            try:
                directory_fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
        return {"path": destination, "size": total, "sha256": digest.hexdigest(),
                "content_type": headers.get("Content-Type")}
    except DownloadError:
        raise
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        raise DownloadError(f"download failed: {type(exc).__name__}") from None
    finally:
        if response is not None and hasattr(response, "close"):
            try:
                response.close()
            except OSError:
                pass
        if temporary is not None:
            temporary.unlink(missing_ok=True)
