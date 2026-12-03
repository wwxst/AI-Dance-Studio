from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load the project .env for local runs; Docker Compose env_file also works.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    sub2api_base_url: str = os.getenv("SUB2API_BASE_URL", "").rstrip("/")
    sub2api_api_key: str = os.getenv("SUB2API_API_KEY", "")
    grok_video_model: str = os.getenv("GROK_VIDEO_MODEL", "grok-imagine-video-1.5")
    grok_video_edit_model: str = os.getenv("GROK_VIDEO_EDIT_MODEL", "grok-imagine-video")
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    price_image_rmb: float = _float("PRICE_IMAGE_RMB", 0.10)
    price_video_480p: float = _float("PRICE_VIDEO_480P_PER_SEC_RMB", 0.10)
    price_video_720p: float = _float("PRICE_VIDEO_720P_PER_SEC_RMB", 0.15)
    price_video_1080p: float = _float("PRICE_VIDEO_1080P_PER_SEC_RMB", 0.20)
    max_image_mb: int = _int("MAX_IMAGE_MB", 12)
    max_video_mb: int = _int("MAX_VIDEO_MB", 25)
    max_jobs_per_hour_per_ip: int = _int("MAX_JOBS_PER_HOUR_PER_IP", 10)
    database_path: Path = Path(os.getenv("DATABASE_PATH", "./data/app.db"))
    upload_dir: Path = Path(os.getenv("UPLOAD_DIR", "./uploads"))
    output_dir: Path = Path(os.getenv("OUTPUT_DIR", "./outputs"))

    @property
    def configured(self) -> bool:
        return bool(self.sub2api_base_url and self.sub2api_api_key)

    def price_for_resolution(self, resolution: str) -> float:
        return {
            "480p": self.price_video_480p,
            "720p": self.price_video_720p,
            "1080p": self.price_video_1080p,
        }.get(resolution, self.price_video_720p)


settings = Settings()
