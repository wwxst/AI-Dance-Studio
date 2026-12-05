"""CPU-first video analysis and conservative enhancement for DanceEnhance DE1.

FFmpeg handles media decoding/encoding. OpenCV computes sampled, explicitly
non-diagnostic quality proxies. No model inference, network calls, or GPU use.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageDraw, ImageFont

MAX_INPUT_BYTES = 500 * 1024 * 1024
MAX_OUTPUT_BYTES = 500 * 1024 * 1024
MAX_DURATION_SECONDS = 120
MAX_DIMENSION = 8192
MAX_PIXELS = 40_000_000
SUPPORTED_OUTPUT_SUFFIX = ".mp4"
PLAYLIST_SUFFIXES = {".m3u8", ".m3u", ".pls", ".asx", ".xspf"}


class EnhancementError(RuntimeError):
    """Raised when analysis or enhancement cannot safely complete."""


@dataclass(frozen=True)
class VideoInfo:
    filename: str
    size_bytes: int
    duration_seconds: float
    width: int
    height: int
    codec: str | None
    pixel_format: str | None
    average_frame_rate: str | None
    frame_count: int | None
    audio_streams: int
    rotation_degrees: int


@dataclass(frozen=True)
class EnhanceConfig:
    """Conservative FFmpeg settings. Zero denoise and neutral EQ are no-ops."""

    denoise_strength: float = 0.0
    brightness: float = 0.0
    contrast: float = 1.0
    saturation: float = 1.0
    crf: int = 18
    preset: str = "medium"

    def validate(self) -> None:
        values = (self.denoise_strength, self.brightness, self.contrast, self.saturation)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise ValueError("enhancement parameters must be numeric")
        if not all(math.isfinite(float(value)) for value in values):
            raise ValueError("enhancement parameters must be finite numbers")
        if not 0 <= self.denoise_strength <= 3:
            raise ValueError("denoise_strength must be between 0 and 3")
        if not -0.1 <= self.brightness <= 0.1:
            raise ValueError("brightness must be between -0.1 and 0.1")
        if not 0.9 <= self.contrast <= 1.1:
            raise ValueError("contrast must be between 0.9 and 1.1")
        if not 0.9 <= self.saturation <= 1.1:
            raise ValueError("saturation must be between 0.9 and 1.1")
        if type(self.crf) is not int or not 16 <= self.crf <= 28:
            raise ValueError("crf must be an integer between 16 and 28")
        if self.preset not in {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"}:
            raise ValueError("unsupported x264 preset")


@dataclass(frozen=True)
class EnhanceResult:
    input_filename: str
    output_filename: str
    input_sha256: str
    output_sha256: str
    input_size_bytes: int
    output_size_bytes: int
    duration_seconds: float
    audio_streams: int
    config: dict


class VideoProcessor(Protocol):
    name: str

    def process(self, source: Path, destination: Path, config: EnhanceConfig) -> EnhanceResult:
        """Create a new output file without modifying the source."""


def _cv2():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise EnhancementError(
            'OpenCV is required for analysis. Install with: pip install -e ".[enhance]"'
        ) from exc
    return cv2, np


def _run(command: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise EnhancementError("FFmpeg and FFprobe must be installed and available on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise EnhancementError("media operation timed out") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        detail = detail[-800:] if detail else "unknown FFmpeg error"
        raise EnhancementError(f"media operation failed: {detail}") from None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def probe_video(source: str | Path) -> VideoInfo:
    """Read local media metadata; network playlists and oversized media are rejected."""
    path = Path(source).expanduser().resolve(strict=True)
    if path.suffix.lower() in PLAYLIST_SUFFIXES:
        raise ValueError("playlist inputs are not supported; provide a local video file")
    if not path.is_file():
        raise ValueError("input must be a regular local file")
    size = path.stat().st_size
    if not 0 < size <= MAX_INPUT_BYTES:
        raise ValueError("input file is empty or exceeds the 500 MiB limit")

    result = _run([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-show_streams", "-show_format", "-of", "json", str(path),
    ], timeout=30)
    try:
        data = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EnhancementError("FFprobe returned invalid metadata") from exc

    streams = data.get("streams")
    if not isinstance(streams, list):
        raise ValueError("video stream metadata is missing")
    all_videos = [stream for stream in streams if stream.get("codec_type") == "video"]
    videos = [
        stream for stream in all_videos
        if not stream.get("disposition", {}).get("attached_pic")
    ]
    if len(videos) != 1 or len(all_videos) != 1:
        raise ValueError("expected exactly one video stream; attached cover art is not supported")
    video = videos[0]
    try:
        width, height = int(video["width"]), int(video["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("video dimensions are unavailable") from exc
    if (
        width <= 0 or height <= 0
        or width > MAX_DIMENSION or height > MAX_DIMENSION
        or width * height > MAX_PIXELS
    ):
        raise ValueError("video dimensions exceed DE1 limits")

    duration_value = video.get("duration") or data.get("format", {}).get("duration")
    try:
        duration = float(duration_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("video duration is unavailable") from exc
    if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION_SECONDS:
        raise ValueError("video duration must be greater than 0 and no more than 120 seconds")

    frame_count = None
    try:
        candidate = int(video.get("nb_frames"))
        if candidate > 0:
            frame_count = candidate
    except (TypeError, ValueError):
        pass

    rotation = 0
    for side_data in video.get("side_data_list", []):
        if "rotation" in side_data:
            try:
                rotation = int(round(float(side_data["rotation"]))) % 360
            except (TypeError, ValueError):
                pass

    audio_streams = sum(stream.get("codec_type") == "audio" for stream in streams)
    return VideoInfo(
        filename=path.name,
        size_bytes=size,
        duration_seconds=duration,
        width=width,
        height=height,
        codec=video.get("codec_name"),
        pixel_format=video.get("pix_fmt"),
        average_frame_rate=video.get("avg_frame_rate"),
        frame_count=frame_count,
        audio_streams=audio_streams,
        rotation_degrees=rotation,
    )


def _extract_frames(
    source: str | Path,
    *,
    sample_fps: float,
    max_frames: int,
    max_side: int = 640,
) -> list:
    if not math.isfinite(sample_fps) or not 0.1 <= sample_fps <= 10:
        raise ValueError("sample_fps must be between 0.1 and 10")
    if type(max_frames) is not int or not 1 <= max_frames <= 120:
        raise ValueError("max_frames must be an integer between 1 and 120")
    cv2, _ = _cv2()
    path = Path(source).expanduser().resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="danceenhance-frames-") as temporary:
        pattern = str(Path(temporary) / "frame-%04d.jpg")
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-protocol_whitelist", "file,pipe", "-i", str(path),
            "-map", "0:v:0",
            "-vf", (
                f"fps={sample_fps:.6f},"
                f"scale={max_side}:{max_side}:force_original_aspect_ratio=decrease:force_divisible_by=2"
            ),
            "-frames:v", str(max_frames), "-q:v", "3", pattern,
        ], timeout=180)
        frame_paths = sorted(Path(temporary).glob("frame-*.jpg"))
        frames = []
        for frame_path in frame_paths:
            frame = cv2.imread(str(frame_path), cv2.IMREAD_COLOR)
            if frame is not None and frame.size:
                frames.append(frame)
    if not frames:
        raise EnhancementError("FFmpeg could not extract any video frames")
    return frames


def analyze_video(
    source: str | Path,
    *,
    sample_fps: float = 2.0,
    max_frames: int = 60,
) -> dict:
    """Return sampled metrics; these are diagnostic proxies, not defect classifications."""
    info = probe_video(source)
    cv2, np = _cv2()
    frames = _extract_frames(source, sample_fps=sample_fps, max_frames=max_frames)

    frame_rows = []
    luma_values = []
    sharpness_values = []
    high_frequency_values = []
    frame_difference_values = []
    previous_gray = None

    for index, frame in enumerate(frames):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        luma_mean = float(np.mean(gray))
        luma_std = float(np.std(gray))
        sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)
        high_frequency = float(np.mean(cv2.absdiff(gray, blurred)))

        frame_difference = None
        if previous_gray is not None:
            frame_difference = float(np.mean(cv2.absdiff(previous_gray, gray)) / 255.0)
            frame_difference_values.append(frame_difference)

        frame_rows.append({
            "sample_index": index,
            "approx_timestamp_seconds": round(index / sample_fps, 3),
            "mean_luma_0_255": round(luma_mean, 3),
            "luma_std_0_255": round(luma_std, 3),
            "laplacian_variance": round(sharpness, 3),
            "high_frequency_residual_0_255": round(high_frequency, 3),
            "mean_frame_difference_0_1": (
                None if frame_difference is None else round(frame_difference, 5)
            ),
        })
        luma_values.append(luma_mean)
        sharpness_values.append(sharpness)
        high_frequency_values.append(high_frequency)
        previous_gray = gray

    luma_deltas = np.abs(np.diff(np.asarray(luma_values, dtype=np.float64)))
    report = {
        "report_version": 1,
        "tool": "DanceEnhance DE1",
        "input": asdict(info),
        "analysis": {
            "sample_fps": sample_fps,
            "sampled_frame_count": len(frame_rows),
            "mean_luma_0_255": round(float(np.mean(luma_values)), 3),
            "global_luma_delta_mean_0_255": (
                round(float(np.mean(luma_deltas)), 3) if len(luma_deltas) else 0.0
            ),
            "global_luma_delta_p95_0_255": (
                round(float(np.percentile(luma_deltas, 95)), 3) if len(luma_deltas) else 0.0
            ),
            "laplacian_variance_mean": round(float(np.mean(sharpness_values)), 3),
            "high_frequency_residual_mean_0_255": round(float(np.mean(high_frequency_values)), 3),
            "mean_frame_difference_0_1": (
                round(float(np.mean(frame_difference_values)), 5)
                if frame_difference_values else 0.0
            ),
            "frames": frame_rows,
        },
        "metric_notes": [
            "Global luma changes can be caused by lighting or scene changes; they do not prove flicker.",
            "Frame differences include real body movement and camera movement; they are not a defect score.",
            "Laplacian variance depends on resolution and scene content; compare like-for-like clips.",
            "High-frequency residual includes real texture and edges; it is not a pure noise measurement.",
            "Sampled metrics do not replace frame-by-frame visual review.",
        ],
    }
    return report


def _validate_destination(source: Path, destination: Path, suffix: str) -> tuple[Path, Path]:
    src = source.expanduser().resolve(strict=True)
    dst = destination.expanduser().resolve(strict=False)
    if src == dst:
        raise ValueError("output must not overwrite the source video")
    if dst.exists():
        raise FileExistsError("output already exists; choose a new filename")
    if dst.suffix.lower() != suffix:
        raise ValueError(f"output filename must end in {suffix}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    return src, dst


def enhance_video(
    source: str | Path,
    destination: str | Path,
    config: EnhanceConfig | None = None,
) -> EnhanceResult:
    """Apply conservative spatial denoise/EQ and re-encode into a new MP4."""
    settings = config or EnhanceConfig()
    settings.validate()
    src, dst = _validate_destination(Path(source), Path(destination), SUPPORTED_OUTPUT_SUFFIX)
    info = probe_video(src)
    source_hash = _sha256(src)

    filters = []
    if settings.denoise_strength > 0:
        strength = settings.denoise_strength
        # Spatial-only hqdn3d: temporal denoise is intentionally disabled to
        # avoid smearing fast-moving dance limbs in the first release.
        filters.append(f"hqdn3d={strength:.3f}:{strength * 0.75:.3f}:0:0")
    if (
        settings.brightness != 0
        or settings.contrast != 1
        or settings.saturation != 1
    ):
        filters.append(
            "eq="
            f"brightness={settings.brightness:.5f}:"
            f"contrast={settings.contrast:.5f}:"
            f"saturation={settings.saturation:.5f}"
        )

    with tempfile.TemporaryDirectory(dir=dst.parent, prefix=".danceenhance-") as temporary:
        temporary_output = Path(temporary) / "enhanced.mp4"
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
            "-autorotate", "-protocol_whitelist", "file,pipe", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a?",
            "-map_metadata", "0", "-map_chapters", "0",
        ]
        if filters:
            command += ["-vf", ",".join(filters)]
        command += [
            "-c:v", "libx264", "-preset", settings.preset, "-crf", str(settings.crf),
            "-pix_fmt", "yuv420p", "-threads", "2",
        ]
        if info.audio_streams:
            command += [
                "-af", f"atrim=duration={info.duration_seconds:.6f}",
                "-c:a", "aac", "-b:a", "192k",
            ]
        else:
            command += ["-an"]
        command += [
            "-metadata:s:v:0", "rotate=0",
            "-movflags", "+faststart", "-max_muxing_queue_size", "1024",
            "-f", "mp4", str(temporary_output),
        ]
        _run(command, timeout=max(300, int(info.duration_seconds * 30)))

        if not temporary_output.is_file() or not 0 < temporary_output.stat().st_size <= MAX_OUTPUT_BYTES:
            raise EnhancementError("enhanced output is missing, empty, or exceeds 500 MiB")

        output_info = probe_video(temporary_output)
        if output_info.audio_streams != info.audio_streams:
            raise EnhancementError("audio stream count changed during enhancement")
        duration_tolerance = max(0.25, 2 / 24)
        if abs(output_info.duration_seconds - info.duration_seconds) > duration_tolerance:
            raise EnhancementError("output duration differs too much from the source")

        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
            "-protocol_whitelist", "file,pipe", "-i", str(temporary_output),
            "-map", "0:v:0", "-map", "0:a?", "-f", "null", "-",
        ], timeout=max(300, int(info.duration_seconds * 30)))

        # Hard-link creation is atomic and refuses to replace an existing file.
        try:
            os.link(temporary_output, dst)
        except FileExistsError:
            raise FileExistsError("output already exists; choose a new filename") from None
        except OSError:
            if dst.exists():
                raise FileExistsError("output already exists; choose a new filename") from None
            os.replace(temporary_output, dst)

    return EnhanceResult(
        input_filename=src.name,
        output_filename=dst.name,
        input_sha256=source_hash,
        output_sha256=_sha256(dst),
        input_size_bytes=info.size_bytes,
        output_size_bytes=dst.stat().st_size,
        duration_seconds=output_info.duration_seconds,
        audio_streams=output_info.audio_streams,
        config=asdict(settings),
    )


class FFmpegBasicProcessor:
    """Default DE1 processor; no neural model or GPU is loaded."""

    name = "ffmpeg-basic"

    def process(self, source: Path, destination: Path, config: EnhanceConfig) -> EnhanceResult:
        return enhance_video(source, destination, config)


def create_comparison_sheet(
    original: str | Path,
    enhanced: str | Path,
    destination: str | Path,
    *,
    sample_fps: float = 1.0,
    max_frames: int = 6,
) -> Path:
    """Create a labeled side-by-side contact sheet from matching sample times."""
    _, _ = _cv2()
    original_path = Path(original).expanduser().resolve(strict=True)
    enhanced_path = Path(enhanced).expanduser().resolve(strict=True)
    output = Path(destination).expanduser().resolve(strict=False)
    if output.suffix.lower() != ".png":
        raise ValueError("comparison sheet must be a PNG file")
    if output.exists():
        raise FileExistsError("comparison sheet already exists")
    output.parent.mkdir(parents=True, exist_ok=True)

    left_frames = _extract_frames(original_path, sample_fps=sample_fps, max_frames=max_frames, max_side=480)
    right_frames = _extract_frames(enhanced_path, sample_fps=sample_fps, max_frames=max_frames, max_side=480)
    count = min(len(left_frames), len(right_frames))
    if count == 0:
        raise EnhancementError("no matching frames available for comparison")

    cell_width, cell_height, label_height, margin = 360, 270, 30, 12
    sheet = Image.new(
        "RGB",
        (margin * 3 + cell_width * 2, margin + count * (cell_height + label_height + margin)),
        "white",
    )
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    def fit_frame(frame) -> Image.Image:
        cv2, _ = _cv2()
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = Image.fromarray(rgb)
        image.thumbnail((cell_width, cell_height), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (cell_width, cell_height), "#202020")
        canvas.paste(image, ((cell_width - image.width) // 2, (cell_height - image.height) // 2))
        return canvas

    for index in range(count):
        top = margin + index * (cell_height + label_height + margin)
        draw.text((margin, top), f"Original  |  {index / sample_fps:.1f}s", fill="black", font=font)
        draw.text((margin * 2 + cell_width, top), f"Enhanced  |  {index / sample_fps:.1f}s", fill="black", font=font)
        sheet.paste(fit_frame(left_frames[index]), (margin, top + label_height))
        sheet.paste(fit_frame(right_frames[index]), (margin * 2 + cell_width, top + label_height))

    sheet.save(output, format="PNG", optimize=True)
    return output
