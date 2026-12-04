import http.client
import io
import json
import threading
from urllib.parse import urlencode

import pytest
from PIL import Image

from ai_dance_studio.local_web import LocalServer, MAX_BYTES
from ai_dance_studio.package import export_draft, freeze_draft
from test_p0_template import config
from test_p0_package import draft, video


@pytest.fixture
def server(tmp_path):
    app = LocalServer(tmp_path / "studio", port=0)
    thread = threading.Thread(target=app.serve_forever)
    thread.start()
    try:
        yield app
    finally:
        app.shutdown()
        thread.join(timeout=10)
        app.server_close()


def call(server, path, body=None, headers=None, method=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=120)
    try:
        h = {} if headers is None else dict(headers)
        if body is not None:
            h.setdefault("Origin", server.origin)
            h.setdefault("X-Studio-Token", server.token)
        connection.request(method or ("GET" if body is None else "POST"), path, body=body, headers=h)
        response = connection.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


def decode(response):
    return json.loads(response[1])


def photo_bytes():
    data = io.BytesIO()
    Image.new("RGB", (100, 200), "red").save(data, format="PNG")
    return data.getvalue()


def create_template(server, video, mode="trio_clone"):
    params = {"id": "demo", "version": "1", "name": "测试模板", "mode": mode, "fit": "contain", "ext": "mp4"}
    return call(server, "/api/create?" + urlencode(params), video.read_bytes())


def test_static_and_session(server):
    for route in ("/", "/app.js", "/style.css"):
        status, body, headers = call(server, route)
        assert status == 200
        assert body
        assert headers["Cache-Control"] == "no-store"
        assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert decode(call(server, "/api/session")) == {"token": server.token, "mode": "mock"}
    assert decode(call(server, "/api/templates"))["templates"] == []
    assert decode(call(server, "/api/jobs"))["jobs"] == []


def test_rejects_host_origin_and_token(server):
    assert call(server, "/api/session", headers={"Host": "attacker.example"})[0] == 403
    assert call(server, "/api/session", headers={"Origin": "http://attacker.example"})[0] == 403
    assert call(server, "/api/tick", b"", {"X-Studio-Token": "wrong"})[0] == 403
    assert call(server, "/api/tick", b"", {"Origin": "http://attacker.example"})[0] == 403
    assert call(server, "/api/tick", b"", {"Origin": ""})[0] == 403


def test_create_preview_enqueue_and_render(server, video):
    response = create_template(server, video)
    assert response[0] == 201, response
    key = decode(response)["key"]
    assert key == "demo/v1"
    assert decode(call(server, "/api/templates"))["templates"][0]["mode"] == "trio_clone"
    query = "?"+urlencode({"template": key})
    response = call(server, "/api/preview"+query, photo_bytes())
    assert response[0] == 200, response
    with Image.open(io.BytesIO(response[1])) as image:
        assert image.size == (720, 1280)
        assert all(image.getpixel((x,640)) == (255,0,0) for x in (120,360,600))
    assert decode(call(server, "/api/jobs"))["jobs"] == []
    response = call(server, "/api/enqueue"+query, photo_bytes())
    assert response[0] == 201, response
    job = decode(response)["job_id"]
    for _ in range(4):
        assert decode(call(server, "/api/tick", b""))["job_id"] == job
    record = decode(call(server, "/api/jobs"))["jobs"][0]
    assert record["phase"] == "succeeded"
    assert record["mock"] is True
    route = "/api/result?job="+job
    status, body, headers = call(server, route, headers={"Range":"bytes=0-31"})
    assert status == 206
    assert len(body) == 32
    assert headers["Content-Range"].startswith("bytes 0-31/")
    assert call(server, route, headers={"Range":"bytes=999999999999-"})[0] == 416
    assert call(server, route)[0] == 200
    assert server.workflow.provider.count() == 1


def test_import_and_cancel(server, config, draft, tmp_path):
    version = freeze_draft(config, draft, tmp_path / "versions")
    archive = export_draft(version, tmp_path / "template.zip")
    response = call(server, "/api/import", archive.read_bytes())
    assert response[0] == 201
    key = decode(response)["key"]
    response = call(server, "/api/enqueue?"+urlencode({"template":key}), photo_bytes())
    job = decode(response)["job_id"]
    assert call(server, "/api/cancel?job="+job, b"")[0] == 200
    assert decode(call(server, "/api/jobs"))["jobs"][0]["phase"] == "cancelled"
    assert decode(call(server, "/api/tick", b""))["job_id"] is None
    assert server.workflow.provider.count() == 0


def test_bad_upload_and_paths(server, video):
    assert create_template(server, video)[0] == 201
    route = "/api/enqueue?template=demo%2Fv1"
    assert call(server, route, b"not-image")[0] == 400
    assert call(server, route, b"x", {"Content-Length": str(MAX_BYTES+1)})[0] == 413
    assert call(server, "/api/enqueue?template=..%2Fv1", photo_bytes())[0] == 400
    assert call(server, "/api/result?job=..%2Fsecret")[0] == 400
    assert call(server, "/api/import", b"not-zip")[0] == 400
    assert decode(call(server, "/api/jobs"))["jobs"] == []


def test_web_rejects_paid_bound_root(tmp_path):
    # The UI has no paid mode switch and cannot open a paid-bound data root.
    import sqlite3
    from ai_dance_studio.workflow import Workflow
    root = tmp_path / "bound"
    Workflow(root)
    with sqlite3.connect(root / "engine.db") as db:
        db.execute("UPDATE runtime_binding SET identity=? WHERE id=1", ('{"mock":false}',))
    with pytest.raises(ValueError, match="bound"):
        LocalServer(root, port=0)

def test_revise_export_and_job_detail(server, video):
    import subprocess
    import zipfile
    import tempfile
    from pathlib import Path
    assert create_template(server, video)[0] == 201
    key = "demo/v1"
    detail = decode(call(server, "/api/template?template=demo%2Fv1"))
    cover = photo_bytes()
    with tempfile.TemporaryDirectory() as tmp:
        music = Path(tmp) / "music.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(music)], check=True, timeout=30)
        audio = music.read_bytes()
    params = {"template":key,"base_hash":detail["sha256"],"version":"2","name":"新版本","mode":"single","fit":"cover",
              "dance":"keep","dance_size":"0","music":"wav","music_size":str(len(audio)),
              "cover":"png","cover_size":str(len(cover)),"music_source_start_ms":"0","music_delay_ms":"100"}
    route = "/api/revise?" + urlencode(params)
    assert call(server, route, audio + cover[:-1])[0] == 400
    assert call(server, route, audio + cover)[0] == 201
    revised = decode(call(server, "/api/template?template=demo%2Fv2"))
    assert revised["config"]["render"]["music"] == "music"
    assert revised["config"]["render"]["music_delay_ms"] == 100
    assert revised["files"]["dance"] == detail["files"]["dance"]
    assert decode(call(server, "/api/template?template=demo%2Fv1")) == detail
    assert call(server, "/api/template-asset?template=demo%2Fv2&kind=cover")[1] == cover
    assert call(server, "/api/template-asset?template=demo%2Fv2&kind=../secret")[0] == 404
    status, body, _ = call(server, "/api/export?template=demo%2Fv2")
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        assert set(archive.namelist()) == {"template.json","manifest.json","assets/dance.mp4","assets/music.wav","assets/cover.png"}
    job = decode(call(server, "/api/enqueue?template=demo%2Fv1", photo_bytes()))["job_id"]
    record = decode(call(server, "/api/job?job=" + job))
    assert record["template"]["version"] == 1
    assert "result_uri" not in record and "template_path" not in record
    assert server.workflow.provider.count() == 0
    params.update(template="demo/v2",base_hash=revised["sha256"],version="3",music="remove",music_size="0",cover="remove",cover_size="0",music_delay_ms="0")
    assert call(server, "/api/revise?" + urlencode(params), b"")[0] == 201
    newest = decode(call(server, "/api/template?template=demo%2Fv3"))
    assert set(newest["files"]) == {"dance"}
    assert newest["config"]["render"]["music"] is None
    params["base_hash"] = "wrong"
    assert call(server, "/api/revise?" + urlencode(params), b"")[0] == 409

def test_revise_retains_inactive_music(server, config, draft):
    import subprocess
    from ai_dance_studio.package import freeze_draft
    path = draft / "assets/music.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(path)], check=True, timeout=30)
    config["assets"]["music"] = {"kind":"audio","path":"assets/music.wav"}
    config["render"]["music"] = None
    freeze_draft(config, draft, server.workflow.root / "templates")
    key = config["template_id"] + "/v" + str(config["version"])
    detail = decode(call(server, "/api/template?" + urlencode({"template":key})))
    params = {"template":key,"base_hash":detail["sha256"],"version":str(config["version"]+1),"name":"新版本","mode":"single","fit":"contain",
              "dance":"keep","dance_size":"0","music":"keep","music_size":"0","cover":"keep","cover_size":"0","music_source_start_ms":"0","music_delay_ms":"0"}
    response = call(server, "/api/revise?" + urlencode(params), b"")
    assert response[0] == 201, response
    new = decode(call(server, "/api/template?" + urlencode({"template":decode(response)["key"]})))
    assert new["config"]["render"]["music"] is None
    assert new["files"]["music"] == detail["files"]["music"]
