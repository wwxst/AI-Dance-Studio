"""CPU video normalization and deterministic music replacement. No model inference."""
import json
import math
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

MAX_INPUT_BYTES = 500 * 1024 * 1024
MAX_OUTPUT_BYTES = 200 * 1024 * 1024
MAX_DURATION_SECONDS = 30
TARGET_WIDTH = 720
TARGET_HEIGHT = 1280
TARGET_FPS = 30


def _probe(path):
    path = Path(path)
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_INPUT_BYTES:
        raise ValueError("input file missing or exceeds size limit")
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
         "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True, capture_output=True, timeout=20,
    )
    return json.loads(result.stdout)


def _ratio(value, default=Fraction(1, 1)):
    try:
        result = Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError, TypeError):
        return default
    return result if result > 0 else default


def _duration(stream, data):
    for value in (stream.get("duration"), data.get("format", {}).get("duration")):
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    raise ValueError("media duration unavailable")


def probe_video(path):
    """Inspect one primary video stream. FFmpeg performs display-matrix autorotation."""
    data = _probe(path)
    videos = [s for s in data["streams"] if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    if len(videos) != 1:
        raise ValueError("expected exactly one primary video stream")
    stream = videos[0]
    width, height = int(stream["width"]), int(stream["height"])
    sar = _ratio(stream.get("sample_aspect_ratio", "1:1"))
    if not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 40_000_000):
        raise ValueError("source dimensions exceed limits")
    if sar < Fraction(1, 4) or sar > 4 or width * sar > 8192:
        raise ValueError("source sample aspect ratio exceeds limits")
    duration = _duration(stream, data)
    if duration > MAX_DURATION_SECONDS:
        raise ValueError("source video exceeds 30 seconds")
    rotation = 0
    for side in stream.get("side_data_list", []):
        if "rotation" in side:
            try:
                rotation = int(round(float(side["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    return {
        "width": width, "height": height, "sample_aspect_ratio": str(sar),
        "duration_seconds": duration, "avg_frame_rate": stream.get("avg_frame_rate"),
        "r_frame_rate": stream.get("r_frame_rate"), "rotation": rotation,
        "codec": stream.get("codec_name"),
    }


def probe_audio(path):
    data = _probe(path)
    audio = [s for s in data["streams"] if s.get("codec_type") == "audio"]
    if len(audio) != 1:
        raise ValueError("expected exactly one audio stream")
    duration = _duration(audio[0], data)
    if duration > 300:
        raise ValueError("music exceeds 300 seconds")
    return {"duration_seconds": duration, "codec": audio[0].get("codec_name"), "channels": audio[0].get("channels")}


def run(args, timeout=300):
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
        check=True, timeout=timeout, capture_output=True,
    )


def inspect(path):
    path = Path(path)
    if not path.is_file() or not 0 < path.stat().st_size <= MAX_OUTPUT_BYTES:
        raise ValueError("output size limit or missing file")
    data = _probe(path)
    video = [s for s in data["streams"] if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
    audio = [s for s in data["streams"] if s.get("codec_type") == "audio"]
    if len(video) != 1 or len(audio) > 1 or len(data["streams"]) != 1 + len(audio):
        raise ValueError("unexpected output stream layout")
    stream = video[0]
    expected = (
        stream.get("codec_name") == "h264"
        and (int(stream.get("width", 0)), int(stream.get("height", 0))) == (TARGET_WIDTH, TARGET_HEIGHT)
        and _ratio(stream.get("avg_frame_rate", "0/1"), Fraction(0, 1)) == TARGET_FPS
        and stream.get("pix_fmt") == "yuv420p"
        and _ratio(stream.get("sample_aspect_ratio", "0:1"), Fraction(0, 1)) == 1
    )
    if not expected:
        raise ValueError("unexpected output video format")
    frame_value = stream.get("nb_frames") or stream.get("nb_read_frames")
    try:
        frames = int(frame_value)
        duration = Fraction(stream["duration"])
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        raise ValueError("output frame count or duration unavailable") from None
    if not 0 < frames <= TARGET_FPS * MAX_DURATION_SECONDS:
        raise ValueError("output frame count exceeds limit")
    expected_duration = Fraction(frames, TARGET_FPS)
    if abs(duration - expected_duration) > Fraction(1, 1000):
        raise ValueError("output duration does not match frame count")
    if audio:
        if (audio[0].get("codec_name") != "aac"
                or int(audio[0].get("sample_rate", 0)) != 48000
                or int(audio[0].get("channels", 0)) != 2):
            raise ValueError("unexpected output audio codec, sample rate, or channel layout")
        try:
            audio_duration = Fraction(audio[0]["duration"])
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            raise ValueError("output audio duration unavailable") from None
        if abs(audio_duration - duration) > Fraction(1, TARGET_FPS):
            raise ValueError("audio and video duration mismatch")
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
         "-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:v:0", "-map", "0:a?",
         "-f", "null", "-"],
        check=True, timeout=300, capture_output=True,
    )
    return frames, bool(audio)


def fixture(reference, destination):
    """Create an unmistakable static fixture; this is not a generated dance."""
    run([
        "-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe", "-i", str(reference),
        "-vf", "drawbox=x=0:y=0:w=iw:h=24:color=magenta:t=fill,setsar=1",
        "-frames:v", "30", "-an", "-c:v", "libx264", "-threads", "2",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination),
    ])
    if inspect(destination) != (30, False):
        raise ValueError("invalid mock fixture")


def _decimal(value):
    return f"{float(value):.9f}"


def render(raw, destination, config, music=None):
    """Normalize arbitrary supported input video, then replace its audio with optional music."""
    source = Path(raw)
    destination = Path(destination)
    probe_video(source)
    fit = config.get("fit", "contain")
    if fit not in {"contain", "cover"}:
        raise ValueError("unsupported fit mode")
    width = int(config.get("width", TARGET_WIDTH))
    height = int(config.get("height", TARGET_HEIGHT))
    fps = int(config.get("fps", TARGET_FPS))
    if (width, height, fps) != (TARGET_WIDTH, TARGET_HEIGHT, TARGET_FPS):
        raise ValueError("unsupported output profile")

    source_start = config.get("music_source_start_ms", 0)
    delay = config.get("music_delay_ms", 0)
    if type(source_start) is not int or source_start < 0 or type(delay) is not int or delay < 0:
        raise ValueError("invalid music timing")
    destination.parent.mkdir(parents=True, exist_ok=True)

    # Autorotation is enabled by FFmpeg. Convert display aspect ratio to square
    # pixels before fitting; fps resamples timestamps but does not interpolate AI frames.
    square_pixels = "scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1"
    if fit == "contain":
        geometry = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    else:
        geometry = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2,"
            f"crop={width}:{height}"
        )
    filters = f"setpts=PTS-STARTPTS,{square_pixels},{geometry},setsar=1,fps={fps},format=yuv420p"

    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".render-") as work:
        work = Path(work)
        normalized = work / "normalized.mp4"
        final = work / "final.mp4"
        run([
            "-autorotate", "-protocol_whitelist", "file,pipe", "-i", str(source),
            "-map", "0:v:0", "-an", "-vf", filters,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-threads", "2", "-pix_fmt", "yuv420p", "-fps_mode", "cfr",
            "-movflags", "+faststart", str(normalized),
        ])
        frames, _ = inspect(normalized)
        duration = Fraction(frames, fps)

        if music is None:
            shutil.copyfile(normalized, final)
        else:
            music = Path(music)
            music_info = probe_audio(music)
            if source_start >= math.ceil(music_info["duration_seconds"] * 1000):
                raise ValueError("music source offset is beyond the audio")
            if delay >= duration * 1000:
                raise ValueError("music delay exceeds video")
            remaining = duration - Fraction(delay, 1000)
            audio_filter = (
                f"[1:a:0]atrim=start={source_start / 1000:.3f}:duration={_decimal(remaining)},"
                f"asetpts=PTS-STARTPTS,adelay={delay}:all=1,"
                "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[music];"
                f"[2:a:0]atrim=duration={_decimal(duration)},asetpts=PTS-STARTPTS,"
                "aresample=48000,aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[silence];"
                f"[silence][music]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"atrim=duration={_decimal(duration)},asetpts=PTS-STARTPTS[a]"
            )
            run([
                "-protocol_whitelist", "file,pipe", "-i", str(normalized),
                "-protocol_whitelist", "file,pipe", "-i", str(music),
                "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={_decimal(duration)}",
                "-filter_complex", audio_filter,
                "-map", "0:v:0", "-map", "[a]", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-movflags", "+faststart", str(final),
            ])
        if inspect(final) != (frames, music is not None):
            raise ValueError("render validation failed")
        os.replace(final, destination)
    return inspect(destination)
