import hashlib
import json
import subprocess

import pytest
from PIL import Image

from ai_dance_studio.danceenhance import (
    EnhanceConfig,
    EnhancementError,
    analyze_video,
    create_comparison_sheet,
    enhance_video,
    probe_video,
)
from ai_dance_studio.danceenhance_cli import main


def make_video(path, *, duration=2, audio=True, size="320x240", rate=12):
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={duration}",
    ]
    if audio:
        command += [
            "-f", "lavfi", "-i",
            f"sine=frequency=440:sample_rate=48000:duration={duration}",
            "-shortest",
        ]
    command += [
        "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
    ]
    if audio:
        command += ["-c:a", "aac"]
    command += [str(path)]
    subprocess.run(command, check=True, timeout=60, capture_output=True)
    return path


@pytest.fixture
def source_video(tmp_path):
    return make_video(tmp_path / "source.mp4")


def test_probe_video_reports_stream_metadata(source_video):
    info = probe_video(source_video)
    assert info.filename == "source.mp4"
    assert info.width == 320
    assert info.height == 240
    assert info.audio_streams == 1
    assert 1.8 <= info.duration_seconds <= 2.2
    assert info.codec == "h264"


def test_analyze_video_returns_bounded_explainable_metrics(source_video):
    report = analyze_video(source_video, sample_fps=2, max_frames=8)
    analysis = report["analysis"]
    assert report["report_version"] == 1
    assert report["tool"] == "DanceEnhance DE1"
    assert 1 <= analysis["sampled_frame_count"] <= 8
    assert analysis["mean_luma_0_255"] >= 0
    assert analysis["laplacian_variance_mean"] >= 0
    assert analysis["high_frequency_residual_mean_0_255"] >= 0
    assert len(analysis["frames"]) == analysis["sampled_frame_count"]
    assert "do not prove flicker" in report["metric_notes"][0]


def test_analyze_rejects_bad_sampling_parameters(source_video):
    with pytest.raises(ValueError, match="sample_fps"):
        analyze_video(source_video, sample_fps=0)
    with pytest.raises(ValueError, match="max_frames"):
        analyze_video(source_video, max_frames=121)


def test_enhance_preserves_source_audio_duration_and_hash(source_video, tmp_path):
    source_hash = hashlib.sha256(source_video.read_bytes()).hexdigest()
    output = tmp_path / "enhanced.mp4"
    result = enhance_video(
        source_video,
        output,
        EnhanceConfig(denoise_strength=1.0, brightness=0.01, contrast=1.02, saturation=1.01),
    )
    assert output.is_file()
    assert result.input_sha256 == source_hash
    assert result.output_sha256 == hashlib.sha256(output.read_bytes()).hexdigest()
    assert result.audio_streams == 1
    assert abs(result.duration_seconds - 2.0) < 0.25
    assert hashlib.sha256(source_video.read_bytes()).hexdigest() == source_hash
    assert result.config["denoise_strength"] == 1.0


def test_enhance_without_audio_does_not_add_audio(tmp_path):
    source = make_video(tmp_path / "silent.mp4", audio=False)
    result = enhance_video(source, tmp_path / "silent-enhanced.mp4")
    assert result.audio_streams == 0


def test_enhance_refuses_to_overwrite_source_or_existing_output(source_video, tmp_path):
    with pytest.raises(ValueError, match="must not overwrite"):
        enhance_video(source_video, source_video)
    existing = tmp_path / "existing.mp4"
    existing.write_bytes(b"keep me")
    with pytest.raises(FileExistsError):
        enhance_video(source_video, existing)
    assert existing.read_bytes() == b"keep me"


@pytest.mark.parametrize(
    "config",
    [
        EnhanceConfig(denoise_strength=4),
        EnhanceConfig(brightness=0.2),
        EnhanceConfig(contrast=1.2),
        EnhanceConfig(saturation=0.8),
        EnhanceConfig(crf=15),
        EnhanceConfig(preset="placebo"),
        EnhanceConfig(brightness=float("nan")),
    ],
)
def test_enhance_config_rejects_unsafe_values(config):
    with pytest.raises(ValueError):
        config.validate()


def test_comparison_sheet_creates_labeled_png(source_video, tmp_path):
    enhanced = enhance_video(source_video, tmp_path / "enhanced.mp4")
    sheet = create_comparison_sheet(
        source_video, tmp_path / enhanced.output_filename, tmp_path / "comparison.png",
        sample_fps=1, max_frames=3,
    )
    with Image.open(sheet) as image:
        assert image.format == "PNG"
        assert image.width > 600
        assert image.height > 200


def test_analyze_cli_writes_json_report(source_video, tmp_path, capsys):
    report_path = tmp_path / "report.json"
    assert main(["analyze", str(source_video), "--report", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["tool"] == "DanceEnhance DE1"
    assert json.loads(capsys.readouterr().out)["report_version"] == 1


def test_analyze_cli_does_not_overwrite_report(source_video, tmp_path):
    report_path = tmp_path / "report.json"
    report_path.write_text("preserve", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["analyze", str(source_video), "--report", str(report_path)])
    assert exc.value.code == 1
    assert report_path.read_text(encoding="utf-8") == "preserve"


def test_corrupt_video_is_rejected(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(EnhancementError):
        analyze_video(bad)
