"""Local-only browser UI. P4A deliberately cannot enable paid providers."""
import argparse
import io
import json
import re
import secrets
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .asset import MAX_BYTES, reference_image
from .package import MAX_TOTAL, _load, _plain, freeze_draft, import_draft
from .template import MAX_FILE, validate
from .workflow import SchedulerBusy, Workflow

STATIC = Path(__file__).with_name("web_static")
TEMPLATE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
VERSION = re.compile(r"v[1-9][0-9]{0,9}")
JOB_ID = re.compile(r"[0-9a-f]{32}")
ARCHIVE_LIMIT = MAX_TOTAL + 1024 * 1024


class RequestError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def checked_path(root, *parts):
    path = root
    for part in parts:
        path = path / part
        if not _plain(path):
            raise RequestError(404, "Unsafe local path")
    if not path.resolve().is_relative_to(root.resolve()):
        raise RequestError(404, "Unsafe local path")
    return path


def template_folder(root, key):
    parts = key.split("/")
    if len(parts) != 2 or not TEMPLATE_ID.fullmatch(parts[0]) or not VERSION.fullmatch(parts[1]):
        raise RequestError(400, "Invalid template version")
    path = checked_path(root, "templates", *parts)
    if not path.is_dir():
        raise RequestError(404, "Template not found")
    config, snapshot = _load(path)
    if config["template_id"] != parts[0] or "v" + str(config["version"]) != parts[1]:
        raise RequestError(409, "Template identity mismatch")
    return path, config, snapshot


def list_templates(root):
    store = checked_path(root, "templates")
    if not store.exists():
        return {"templates": [], "invalid_count": 0}
    items, invalid = [], 0
    for parent in sorted(store.iterdir()):
        if not TEMPLATE_ID.fullmatch(parent.name) or not _plain(parent) or not parent.is_dir():
            continue
        for version in sorted(parent.iterdir()):
            if not VERSION.fullmatch(version.name):
                continue
            key = parent.name + "/" + version.name
            try:
                _, config, snapshot = template_folder(root, key)
            except Exception:
                invalid += 1
                continue
            items.append({
                "key": key, "name": config["name"], "version": config["version"],
                "mode": config["composition"]["mode"], "fit": config["render"]["fit"],
                "music": bool(config["render"]["music"]), "sha256": snapshot["sha256"],
            })
    return {"templates": items, "invalid_count": invalid}


def list_jobs(workflow):
    with workflow.db() as db:
        rows = db.execute(
            """SELECT id,phase,quality_status,mock,snapshot_json,cancel_requested,error,
               created_at,updated_at FROM jobs ORDER BY created_at DESC,id DESC LIMIT 100"""
        ).fetchall()
    jobs = []
    for row in rows:
        snapshot = json.loads(row["snapshot_json"])
        config = snapshot["manifest"]["config"]
        jobs.append({
            "id": row["id"], "phase": row["phase"], "quality_status": row["quality_status"],
            "mock": bool(row["mock"]), "template_name": config["name"],
            "mode": config["composition"]["mode"], "cancel_requested": bool(row["cancel_requested"]),
            "error": row["error"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        })
    return jobs


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, root, port=8765):
        self.workflow = Workflow(root, poll_interval=0)
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = "127.0.0.1:" + str(self.server_port)
        self.origin = "http://" + self.authority


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0 closes the connection after each response, including rejected bodies.
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        pass

    def _headers(self, status, mime, length, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' blob:; media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()

    def _bytes(self, data, mime, status=200):
        self._headers(status, mime, len(data))
        self.wfile.write(data)

    def _json(self, data, status=200):
        self._bytes(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"), "application/json; charset=utf-8", status)

    def _guard(self, post=False):
        if self.headers.get_all("Host") != [self.server.authority]:
            raise RequestError(403, "Local host required")
        origins = self.headers.get_all("Origin") or []
        if origins and origins != [self.server.origin]:
            raise RequestError(403, "Cross-origin request refused")
        if post:
            tokens = self.headers.get_all("X-Studio-Token") or []
            if origins != [self.server.origin] or len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.token):
                raise RequestError(403, "Local session token required")

    def _length(self, limit):
        values = self.headers.get_all("Content-Length") or []
        if self.headers.get("Transfer-Encoding") or len(values) != 1 or not re.fullmatch(r"[0-9]{1,12}", values[0]):
            raise RequestError(400, "Content-Length required")
        size = int(values[0])
        if not 0 <= size <= limit:
            raise RequestError(413, "Upload exceeds size limit")
        return size

    def _upload(self, destination, limit):
        remaining = self._length(limit)
        if not remaining:
            raise RequestError(400, "Empty upload")
        with destination.open("xb") as output:
            while remaining:
                chunk = self.rfile.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise RequestError(400, "Incomplete upload")
                output.write(chunk)
                remaining -= len(chunk)

    def _file(self, path, mime):
        if not _plain(path) or not path.is_file():
            raise RequestError(404, "Media not found")
        with path.open("rb") as source:
            size = path.stat().st_size
            start, end = 0, size - 1
            status = 200
            extra = [("Accept-Ranges", "bytes")]
            value = self.headers.get("Range")
            if value:
                match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", value)
                if match and (match[1] or match[2]) and size:
                    if not match[1]:
                        start = max(0, size - int(match[2]))
                    else:
                        start = int(match[1])
                        if match[2]:
                            end = min(end, int(match[2]))
                else:
                    start = size
                if start >= size or start > end:
                    self._headers(416, mime, 0, [("Content-Range", f"bytes */{size}")])
                    return
                status = 206
                extra.append(("Content-Range", f"bytes {start}-{end}/{size}"))
            self._headers(status, mime, end - start + 1, extra)
            source.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = source.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _dispatch(self, post):
        self._guard(post)
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment:
            raise RequestError(400, "Invalid request target")
        query = parse_qs(target.query, keep_blank_values=True, max_num_fields=12, strict_parsing=True)

        def param(name):
            values = query.get(name, [])
            if len(values) != 1:
                raise RequestError(400, "Missing or repeated parameter: " + name)
            return values[0]

        workflow = self.server.workflow
        root = workflow.root
        route = target.path
        if not post:
            static = {"/": ("index.html", "text/html; charset=utf-8"),
                      "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                      "/style.css": ("style.css", "text/css; charset=utf-8")}
            if route in static:
                filename, mime = static[route]
                return self._bytes((STATIC / filename).read_bytes(), mime)
            if route == "/api/session":
                return self._json({"token": self.server.token, "mode": "mock"})
            if route == "/api/templates":
                return self._json(list_templates(root))
            if route == "/api/jobs":
                return self._json({"jobs": list_jobs(workflow)})
            if route == "/api/result":
                job_id = param("job")
                if not JOB_ID.fullmatch(job_id):
                    raise RequestError(400, "Invalid job ID")
                checked_path(root, "jobs", job_id, "output", "mock.mp4")
                return self._file(workflow.result(job_id), "video/mp4")
            raise RequestError(404, "Not found")

        if route == "/api/import":
            with tempfile.TemporaryDirectory(prefix="dance-web-") as tmp:
                archive = Path(tmp) / "package.zip"
                self._upload(archive, ARCHIVE_LIMIT)
                version = import_draft(archive, checked_path(root, "templates"))
            return self._json({"key": version.relative_to(root / "templates").as_posix()}, 201)

        if route == "/api/create":
            template_id, version, name, mode, fit, ext = (param(k) for k in
                ("id", "version", "name", "mode", "fit", "ext"))
            if not re.fullmatch(r"[1-9][0-9]{0,9}", version) or ext not in ("mp4", "mov", "webm"):
                raise RequestError(400, "Invalid version or video extension")
            config = {
                "schema_version": 1, "template_id": template_id, "version": int(version), "name": name,
                "inputs": {"person": {"kind": "image", "required": True}},
                "assets": {"dance": {"kind": "video", "path": "assets/dance." + ext}},
                "composition": {"mode": mode},
                "generation": {"kind": "motion_transfer", "person": "person", "movement": "dance"},
                "render": {"width": 720, "height": 1280, "fps": 30, "fit": fit, "music": None,
                           "music_source_start_ms": 0, "music_delay_ms": 0},
            }
            validate(config)
            with tempfile.TemporaryDirectory(prefix="dance-web-") as tmp:
                draft = Path(tmp)
                (draft / "assets").mkdir()
                self._upload(draft / config["assets"]["dance"]["path"], MAX_FILE)
                saved = freeze_draft(config, draft, checked_path(root, "templates"))
            return self._json({"key": saved.relative_to(root / "templates").as_posix()}, 201)

        if route in ("/api/preview", "/api/enqueue"):
            folder, config, _ = template_folder(root, param("template"))
            with tempfile.TemporaryDirectory(prefix="dance-web-") as tmp:
                photo = Path(tmp) / "photo"
                self._upload(photo, MAX_BYTES)
                image = reference_image(photo, config["composition"]["mode"])
                if route == "/api/preview":
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG")
                    return self._bytes(buffer.getvalue(), "image/png")
                job = workflow.enqueue(folder, photo)
            return self._json({"job_id": job}, 201)

        if route in ("/api/tick", "/api/cancel", "/api/retry", "/api/reconcile"):
            if self._length(0) != 0:
                raise RequestError(400, "Unexpected request body")
            if route == "/api/tick":
                return self._json({"job_id": workflow.tick()})
            job_id = param("job")
            if not JOB_ID.fullmatch(job_id):
                raise RequestError(400, "Invalid job ID")
            if route == "/api/cancel":
                result = workflow.cancel(job_id)
            elif route == "/api/retry":
                workflow.retry_local(job_id)
                result = True
            else:
                result = workflow.reconcile(job_id)
            return self._json({"result": result})
        raise RequestError(404, "Not found")

    def _handle(self, post):
        try:
            self._dispatch(post)
        except (BrokenPipeError, ConnectionResetError):
            return
        except RequestError as exc:
            self._json({"error": str(exc)}, exc.status)
        except SchedulerBusy:
            self._json({"error": "Scheduler busy; refresh or try again"}, 409)
        except (FileNotFoundError, KeyError):
            self._json({"error": "Resource not found"}, 404)
        except Exception as exc:
            # Never include raw exception text, paths, request bodies or URLs.
            self._json({"error": "Operation failed: " + type(exc).__name__}, 400)

    def do_GET(self):
        self._handle(False)

    def do_POST(self):
        self._handle(True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    with LocalServer(args.root, args.port) as server:
        print("AI Dance Studio (MOCK ONLY): " + server.origin, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
