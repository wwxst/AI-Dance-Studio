from __future__ import annotations

import base64
import hashlib
from io import BytesIO
import json
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from PIL import Image, ImageOps, UnidentifiedImageError

from .config import settings
from .db import db, init_db, now_iso, row_to_dict
from .sub2api import ProviderError, get_video_status, submit_video_generation

BASE_DIR = Path(__file__).resolve().parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="AI Dance Studio", version="0.2.0", lifespan=lifespan)
settings.upload_dir.mkdir(parents=True, exist_ok=True)
settings.output_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
# Only expose raw upload URLs when an external model needs to fetch them. Local runs use data URIs.
if settings.public_base_url:
    app.mount("/uploads", StaticFiles(directory=settings.upload_dir), name="uploads")

ALLOWED_IMAGES = {"image/jpeg", "image/png", "image/webp"}
ALLOWED_VIDEOS = {"video/mp4", "video/quicktime", "video/webm"}
SESSION_COOKIE = "aids_session"
MIME_EXTENSIONS = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
}


def _owner_id(request: Request, response: Response | None = None, create: bool = False) -> str:
    token = request.cookies.get(SESSION_COOKIE)
    if not token and create and response is not None:
        token = secrets.token_urlsafe(32)
        response.set_cookie(
            SESSION_COOKIE, token, max_age=60 * 60 * 24 * 30,
            httponly=True, secure=request.url.scheme == "https",
            samesite="lax", path="/",
        )
    if not token:
        raise HTTPException(status_code=401, detail="会话已失效，请重新上传素材。")
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _validate_file_signature(data: bytes, mime_type: str) -> bool:
    if mime_type == "image/jpeg":
        signature_ok = data.startswith(b"\xff\xd8\xff")
    elif mime_type == "image/png":
        signature_ok = data.startswith(b"\x89PNG\r\n\x1a\n")
    elif mime_type == "image/webp":
        signature_ok = len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    elif mime_type in {"video/mp4", "video/quicktime"}:
        signature_ok = len(data) >= 12 and data[4:8] == b"ftyp"
    elif mime_type == "video/webm":
        signature_ok = data.startswith(b"\x1a\x45\xdf\xa3")
    else:
        return False
    if not signature_ok:
        return False
    if mime_type in ALLOWED_IMAGES:
        try:
            with Image.open(BytesIO(data)) as image:
                image.verify()
        except (UnidentifiedImageError, OSError, ValueError):
            return False
    return True


def _enforce_job_rate_limit(ip: str) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with db() as conn:
        conn.execute("DELETE FROM job_rate_limits WHERE created_at < ?", (cutoff,))
        count = conn.execute(
            "SELECT COUNT(*) FROM job_rate_limits WHERE ip = ? AND created_at >= ?",
            (ip, cutoff),
        ).fetchone()[0]
        if count >= settings.max_jobs_per_hour_per_ip:
            raise HTTPException(status_code=429, detail="当前 IP 的生成次数已达到每小时限制，请稍后再试。")
        conn.execute("INSERT INTO job_rate_limits (ip, created_at) VALUES (?, ?)", (ip, now_iso()))


class JobCreate(BaseModel):
    mode: str = Field(pattern="^(single_dance|group_dance|video_replace)$")
    asset_ids: list[str] = Field(min_length=1, max_length=4)
    prompt: str | None = Field(default=None, max_length=2000)
    resolution: str = Field(default="720p", pattern="^(480p|720p|1080p)$")
    duration: int = Field(default=10, ge=1, le=15)
    dance_style: str = Field(default="shake_it_off", max_length=50)


def _asset(asset_id: str, owner_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM assets WHERE id = ? AND owner_id = ?", (asset_id, owner_id)).fetchone()
    item = row_to_dict(row)
    if not item:
        raise HTTPException(status_code=404, detail=f"找不到上传素材：{asset_id}")
    return item


def _asset_ref(asset: dict[str, Any]) -> str:
    path = Path(asset["path"])
    mime = asset["mime_type"]
    if mime in ALLOWED_IMAGES:
        # Normalize EXIF orientation, cap dimensions, and compress before sending
        # references. This keeps 3-photo requests from becoming huge JSON payloads.
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=88, optimize=True, progressive=True)
            raw = buffer.getvalue()
        return f"data:image/jpeg;base64,{base64.b64encode(raw).decode('ascii')}"
    if settings.public_base_url:
        return f"{settings.public_base_url}/uploads/{asset['filename']}"
    raw = path.read_bytes()
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _default_prompt(style: str, mode: str) -> str:
    styles = {
        "shake_it_off": "Perform an upbeat, playful pop dance inspired by a viral shake-it-off dance trend. Use clear, energetic full-body choreography, natural weight shifts, coordinated arm movements, and a confident finish.",
        "hiphop": "Perform an energetic hip-hop dance with clean rhythmic footwork, controlled upper-body grooves, coordinated arm movements, and confident stage presence.",
        "tiktok_viral": "Perform a catchy short-form social media dance with simple memorable choreography, sharp beats, playful gestures, and a clean final pose.",
        "freestyle": "Perform a lively freestyle dance with natural body mechanics, expressive movement, rhythmic footwork, and a confident final pose.",
    }
    dance = styles.get(style, styles["shake_it_off"])
    if mode == "single_dance":
        return f"Animate the person in the provided image into a realistic full-body dance video. Preserve the person's identity, face, hairstyle, outfit, and body proportions. {dance} Keep the camera mostly fixed, show the full body, preserve the source image aspect ratio, and avoid cuts, extra people, text, or logos. For a vertical social video, use a full-body portrait source photo."
    return f"Create a realistic vertical 9:16 group dance video featuring exactly three distinct people from the three reference images. Place the person from <IMAGE_0> on the left, the person from <IMAGE_1> in the center, and the person from <IMAGE_2> on the right. Preserve each person's identity, face, hairstyle, outfit, and body proportions. All three dancers perform the same choreography together, staying in their own positions and moving in sync. {dance} Show all three full bodies in a wide, stable shot. Do not merge, duplicate, swap, or omit any person. No cuts, text, or logos."


def _estimate_cost(resolution: str, duration: int) -> float:
    return round(settings.price_for_resolution(resolution) * duration, 2)


def _job_public(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job["id"],
        "mode": job["mode"],
        "status": job["status"],
        "prompt": job["prompt"],
        "resolution": job["resolution"],
        "duration": job["duration"],
        "estimated_cost_rmb": job["estimated_cost_rmb"],
        "output_url": job["output_url"],
        "download_url": f"/api/jobs/{job['id']}/download" if job.get("output_path") or job.get("output_url") else None,
        "error": job["error"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
    }


def _extract_video_url(data: dict[str, Any]) -> str | None:
    candidates = [
        data.get("video", {}).get("url") if isinstance(data.get("video"), dict) else None,
        data.get("video_url"),
        data.get("url"),
        data.get("output_url"),
        data.get("output", {}).get("url") if isinstance(data.get("output"), dict) else None,
        data.get("result", {}).get("video", {}).get("url") if isinstance(data.get("result"), dict) and isinstance(data.get("result", {}).get("video"), dict) else None,
    ]
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.startswith(("https://", "http://")):
            return candidate
    return None


async def _save_provider_video(job_id: str, request_id: str, status_data: dict[str, Any]) -> tuple[str | None, str | None]:
    remote_url = _extract_video_url(status_data)
    output_name = f"{job_id}.mp4"
    output_path = settings.output_dir / output_name
    try:
        if remote_url:
            async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=30), follow_redirects=True) as client:
                response = await client.get(remote_url)
                response.raise_for_status()
                if not ("video/" in response.headers.get("content-type", "") or response.content[4:8] == b"ftyp"):
                    raise ProviderError("上游返回的结果不是可识别的视频文件。")
                output_path.write_bytes(response.content)
            return str(output_path), f"/api/jobs/{job_id}/media"
    except Exception:
        # Keep the provider URL as a temporary fallback if local download fails.
        if remote_url:
            return None, remote_url
    return None, None


@app.get("/", response_class=HTMLResponse)
async def home() -> HTMLResponse:
    html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "provider_configured": settings.configured, "provider": "Sub2API / Grok Imagine"}


@app.get("/api/config")
def public_config() -> dict[str, Any]:
    return {
        "provider_configured": settings.configured,
        "models": {"video": settings.grok_video_model, "video_edit": settings.grok_video_edit_model},
        "prices": {
            "image_per_image": settings.price_image_rmb,
            "video_per_second": {"480p": settings.price_video_480p, "720p": settings.price_video_720p, "1080p": settings.price_video_1080p},
        },
        "features": {
            "single_dance": True,
            "group_dance": True,
            "video_replace": False,
            "image_generation": False,
        },
    }


@app.post("/api/uploads")
async def upload_asset(request: Request, response: Response, file: UploadFile = File(...)) -> dict[str, Any]:
    owner_id = _owner_id(request, response, create=True)
    content_type = (file.content_type or "").lower()
    is_image = content_type in ALLOWED_IMAGES
    is_video = content_type in ALLOWED_VIDEOS
    if not (is_image or is_video):
        raise HTTPException(status_code=415, detail="仅支持 JPG、PNG、WebP 图片，以及 MP4、MOV、WebM 视频。")
    max_bytes = (settings.max_image_mb if is_image else settings.max_video_mb) * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"文件过大，当前上限为 {max_bytes // (1024 * 1024)}MB。")
    if not _validate_file_signature(data, content_type):
        raise HTTPException(status_code=415, detail="文件内容与声明格式不匹配，请重新选择真实的图片或视频文件。")
    ext = MIME_EXTENSIONS[content_type]
    asset_id = uuid.uuid4().hex
    filename = f"{asset_id}{ext}"
    path = settings.upload_dir / filename
    path.write_bytes(data)
    created_at = now_iso()
    with db() as conn:
        conn.execute(
            "INSERT INTO assets (id, filename, original_name, mime_type, size_bytes, path, owner_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (asset_id, filename, file.filename or filename, content_type, len(data), str(path), owner_id, created_at),
        )
    return {
        "id": asset_id,
        "filename": filename,
        "original_name": file.filename,
        "mime_type": content_type,
        "size_bytes": len(data),
        "url": f"/api/assets/{asset_id}/preview",
        "kind": "image" if is_image else "video",
    }


@app.get("/api/assets/{asset_id}/preview")
def preview_asset(asset_id: str, request: Request):
    owner_id = _owner_id(request)
    asset = _asset(asset_id, owner_id)
    return FileResponse(asset["path"], media_type=asset["mime_type"])


@app.post("/api/jobs")
async def create_job(payload: JobCreate, request: Request) -> dict[str, Any]:
    owner_id = _owner_id(request)
    client_ip = request.client.host if request.client else "unknown"
    _enforce_job_rate_limit(client_ip)
    if not settings.configured:
        raise HTTPException(status_code=503, detail="服务端尚未配置 Sub2API，请先填写 .env 中的 SUB2API_BASE_URL 和 SUB2API_API_KEY。")
    if payload.mode == "video_replace":
        raise HTTPException(status_code=501, detail="参考视频人物替换尚未实现。当前 Grok 视频编辑接口没有确认支持照片人物参考输入。")

    assets = [_asset(asset_id, owner_id) for asset_id in payload.asset_ids]
    if payload.mode == "single_dance":
        if len(assets) != 1 or assets[0]["mime_type"] not in ALLOWED_IMAGES:
            raise HTTPException(status_code=422, detail="单人跳舞需要上传且仅上传1张 JPG、PNG 或 WebP 人物照片。")
    elif payload.mode == "group_dance":
        if len(assets) != 3 or any(a["mime_type"] not in ALLOWED_IMAGES for a in assets):
            raise HTTPException(status_code=422, detail="三人群舞需要上传3张 JPG、PNG 或 WebP 人物照片。")
        if payload.resolution == "1080p":
            raise HTTPException(status_code=422, detail="Grok 1.5 的参考图生视频目前最高支持720P，请选择720P或480P。")

    # Public URL is preferred. Without it, xAI-compatible data URLs are used.
    refs = [_asset_ref(asset) for asset in assets]
    base_prompt = _default_prompt(payload.dance_style, payload.mode)
    extra_prompt = (payload.prompt or "").strip()
    prompt = base_prompt if not extra_prompt else f"{base_prompt} Additional user direction: {extra_prompt}"
    model = settings.grok_video_model
    if payload.mode == "single_dance":
        provider_payload = {
            "model": model,
            "prompt": prompt,
            "image": {"url": refs[0]},
            "duration": payload.duration,
            "resolution": payload.resolution,
        }
    else:
        provider_payload = {
            "model": model,
            "prompt": prompt,
            "reference_images": [{"url": ref} for ref in refs],
            "duration": payload.duration,
            "aspect_ratio": "9:16",
            "resolution": payload.resolution,
        }

    job_id = uuid.uuid4().hex
    created_at = now_iso()
    estimated_cost = _estimate_cost(payload.resolution, payload.duration)
    with db() as conn:
        conn.execute(
            """INSERT INTO jobs (id, mode, status, prompt, resolution, duration, model, owner_id, provider_request_id,
            input_asset_ids, output_path, output_url, estimated_cost_rmb, error, provider_payload, provider_result,
            created_at, updated_at, last_polled_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, NULL, ?, NULL, ?, NULL, ?, ?, NULL)""",
            (job_id, payload.mode, "SUBMITTING", prompt, payload.resolution, payload.duration, model, owner_id,
             json.dumps(payload.asset_ids), estimated_cost, json.dumps({"model": model, "endpoint": "/videos/generations"}), created_at, created_at),
        )

    try:
        result = await submit_video_generation(provider_payload)
    except (ProviderError, httpx.HTTPError) as exc:
        message = str(exc) or exc.__class__.__name__
        with db() as conn:
            conn.execute("UPDATE jobs SET status = 'FAILED', error = ?, updated_at = ? WHERE id = ?", (message, now_iso(), job_id))
        raise HTTPException(status_code=502, detail=f"Sub2API 调用失败：{message}")

    with db() as conn:
        conn.execute(
            "UPDATE jobs SET status = 'PROCESSING', provider_request_id = ?, provider_result = ?, updated_at = ? WHERE id = ?",
            (result["request_id"], json.dumps(result), now_iso(), job_id),
        )
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _job_public(row_to_dict(row))


@app.get("/api/jobs")
def list_jobs(request: Request) -> dict[str, Any]:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        return {"items": []}
    owner_id = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    with db() as conn:
        rows = conn.execute("SELECT * FROM jobs WHERE owner_id = ? ORDER BY created_at DESC LIMIT 30", (owner_id,)).fetchall()
    return {"items": [_job_public(row_to_dict(row)) for row in rows]}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str, request: Request) -> dict[str, Any]:
    owner_id = _owner_id(request)
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ? AND owner_id = ?", (job_id, owner_id)).fetchone()
    job = row_to_dict(row)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在。")

    if job["status"] in {"PROCESSING", "SUBMITTING"} and job.get("provider_request_id"):
        last_polled = job.get("last_polled_at")
        should_poll = True
        if last_polled:
            try:
                should_poll = (datetime.now(timezone.utc) - datetime.fromisoformat(last_polled)).total_seconds() >= 3
            except ValueError:
                should_poll = True
        if should_poll:
            try:
                status_data = await get_video_status(job["provider_request_id"])
                provider_status = str(status_data.get("status", "")).lower()
                now = now_iso()
                if provider_status in {"done", "completed", "succeeded", "success"}:
                    output_path, output_url = await _save_provider_video(job_id, job["provider_request_id"], status_data)
                    if output_path or output_url:
                        with db() as conn:
                            conn.execute(
                                "UPDATE jobs SET status = 'SUCCEEDED', output_path = ?, output_url = ?, error = NULL, provider_result = ?, updated_at = ?, last_polled_at = ? WHERE id = ?",
                                (output_path, output_url, json.dumps(status_data), now, now, job_id),
                            )
                    else:
                        with db() as conn:
                            conn.execute(
                                "UPDATE jobs SET status = 'FAILED', error = ?, provider_result = ?, updated_at = ?, last_polled_at = ? WHERE id = ?",
                                ("上游任务已完成，但响应中没有可下载的视频 URL。", json.dumps(status_data), now, now, job_id),
                            )
                elif provider_status in {"failed", "error", "expired", "cancelled"}:
                    err = status_data.get("error") or status_data.get("message") or f"上游任务状态：{provider_status}"
                    if isinstance(err, dict):
                        err = err.get("message") or str(err)
                    with db() as conn:
                        conn.execute("UPDATE jobs SET status = 'FAILED', error = ?, provider_result = ?, updated_at = ?, last_polled_at = ? WHERE id = ?",
                                     (str(err), json.dumps(status_data), now, now, job_id))
                else:
                    with db() as conn:
                        conn.execute("UPDATE jobs SET provider_result = ?, updated_at = ?, last_polled_at = ? WHERE id = ?",
                                     (json.dumps(status_data), now, now, job_id))
            except (ProviderError, httpx.HTTPError) as exc:
                with db() as conn:
                    conn.execute("UPDATE jobs SET error = ?, updated_at = ?, last_polled_at = ? WHERE id = ?",
                                 (str(exc) or exc.__class__.__name__, now_iso(), now_iso(), job_id))
            with db() as conn:
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            job = row_to_dict(row)
    return _job_public(job)


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str, request: Request):
    owner_id = _owner_id(request)
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ? AND owner_id = ?", (job_id, owner_id)).fetchone()
    job = row_to_dict(row)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if job.get("output_path") and Path(job["output_path"]).exists():
        return FileResponse(job["output_path"], media_type="video/mp4", filename=f"ai-dance-{job_id[:8]}.mp4")
    if job.get("output_url"):
        return RedirectResponse(job["output_url"])
    raise HTTPException(status_code=409, detail="视频尚未生成完成。")


@app.get("/api/jobs/{job_id}/media")
def stream_job_media(job_id: str, request: Request):
    owner_id = _owner_id(request)
    with db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ? AND owner_id = ?", (job_id, owner_id)).fetchone()
    job = row_to_dict(row)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在。")
    if job.get("output_path") and Path(job["output_path"]).exists():
        return FileResponse(job["output_path"], media_type="video/mp4")
    if job.get("output_url"):
        return RedirectResponse(job["output_url"])
    raise HTTPException(status_code=409, detail="视频尚未生成完成。")
