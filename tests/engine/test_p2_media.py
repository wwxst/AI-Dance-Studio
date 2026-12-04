import io
import subprocess
import wave
from array import array

import pytest

from ai_dance_studio.download import DownloadError, download_to_file
from ai_dance_studio.render import inspect, probe_video, render


def make_video(path, *, size="361x641", duration=2, sar="1/1", vfr=False, audio=False):
    vf = f"setsar={sar}"
    if vfr:
        vf = f"setpts='if(lt(N,20),N,20+(N-20)*2)',{vf}"
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", f"testsrc=size={size}:rate=25:duration={duration}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}"]
    args += ["-vf", vf, "-fps_mode", "vfr" if vfr else "cfr", "-c:v", "libx264",
             "-threads", "1", "-pix_fmt", "yuv444p"]
    if audio:
        args += ["-c:a", "aac"]
    args += [str(path)]
    subprocess.run(args, check=True, timeout=60, capture_output=True)
    return path


@pytest.fixture
def media(tmp_path):
    source = make_video(tmp_path / "source.mp4", duration=2, sar="4/3", vfr=True, audio=True)
    rotated = tmp_path / "rotated.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(source),
                    "-c", "copy", str(rotated)],
                   check=True, timeout=30, capture_output=True)
    music = tmp_path / "music.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=880:sample_rate=48000:duration=1.5",
                    "-c:a", "pcm_s16le", str(music)], check=True, timeout=30, capture_output=True)
    return rotated, music


@pytest.mark.parametrize("fit", ["contain", "cover"])
def test_vfr_rotation_sar_odd_dimensions_normalize(media, tmp_path, fit):
    source, music = media
    metadata = probe_video(source)
    assert metadata["rotation"] in (90, 270)
    assert metadata["sample_aspect_ratio"] == "4/3"
    assert metadata["avg_frame_rate"] != "30/1"
    config = {"width": 720, "height": 1280, "fps": 30, "fit": fit,
              "music_source_start_ms": 0, "music_delay_ms": 0}
    output = tmp_path / f"{fit}.mp4"
    frames, has_audio = render(source, output, config)
    assert 0 < frames <= 900 and not has_audio
    assert inspect(output) == (frames, False)


def test_music_source_offset_delay_and_silence_tail(media, tmp_path):
    source, music = media
    output = tmp_path / "music.mp4"
    config = {"width": 720, "height": 1280, "fps": 30, "fit": "contain",
              "music_source_start_ms": 250, "music_delay_ms": 300}
    frames, has_audio = render(source, output, config, music)
    assert has_audio
    assert inspect(output) == (frames, True)
    decoded = tmp_path / "decoded.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-map", "0:a:0",
                    "-c:a", "pcm_s16le", str(decoded)], check=True, timeout=30, capture_output=True)
    with wave.open(str(decoded), "rb") as wav:
        samples = array("h")
        samples.frombytes(wav.readframes(wav.getnframes()))
        rate = wav.getframerate()
        channels = wav.getnchannels()
        frame_count = wav.getnframes()
    onset = next((i for i, sample in enumerate(samples) if abs(sample) > 1500), None)
    assert onset is not None
    assert channels == 2
    assert abs(onset / (rate * channels) - 0.3) < 0.04
    assert frames / 30 > 1.5
    # The source music ends well before this clip; the tail must be real silence.
    tail_start = int((frame_count / rate - 0.2) * rate) * channels
    tail = samples[tail_start:]
    assert tail and max(abs(sample) for sample in tail) < 100


def test_original_audio_is_not_implicitly_kept(media, tmp_path):
    source, _ = media
    output = tmp_path / "silent.mp4"
    frames, has_audio = render(source, output, {"fit": "contain", "music_source_start_ms": 0, "music_delay_ms": 0})
    assert frames > 0 and not has_audio


def test_music_offset_beyond_source_rejected(media, tmp_path):
    source, music = media
    with pytest.raises(ValueError, match="offset is beyond"):
        render(source, tmp_path / "bad.mp4",
               {"fit": "contain", "music_source_start_ms": 5000, "music_delay_ms": 0}, music)


def test_music_delay_beyond_video_rejected(media, tmp_path):
    source, music = media
    with pytest.raises(ValueError, match="delay exceeds"):
        render(source, tmp_path / "bad.mp4",
               {"fit": "contain", "music_source_start_ms": 0, "music_delay_ms": 30000}, music)



def test_probe_blocks_network_playlist(tmp_path):
    playlist = tmp_path / "remote.m3u8"
    playlist.write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n"
        "#EXTINF:1.0,\nhttp://127.0.0.1:9/nope.ts\n#EXT-X-ENDLIST\n",
        encoding="utf-8",
    )
    with pytest.raises(subprocess.CalledProcessError) as exc:
        probe_video(playlist)
    assert b"Protocol 'http' not on whitelist" in exc.value.stderr

def test_corrupt_video_rejected(tmp_path):
    source = tmp_path / "bad.mp4"
    source.write_bytes(b"not a media file")
    with pytest.raises(subprocess.CalledProcessError):
        render(source, tmp_path / "out.mp4", {"fit": "contain"})


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(body)), "Content-Type": "video/mp4"}
        self.closed = False

    def read(self, size=-1):
        return self.body.read(size)

    def close(self):
        self.closed = True


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.request = None

    def open(self, request, timeout):
        self.request = request
        return self.response


def test_download_stream_and_hash(tmp_path):
    body = b"synthetic video bytes"
    response = FakeResponse(body)
    opener = FakeOpener(response)
    dest = tmp_path / "result.mp4"
    result = download_to_file("https://cdn.example.test/result?sig=secret", dest,
                              allowed_hosts={"cdn.example.test"}, opener=opener)
    import hashlib
    assert dest.read_bytes() == body
    assert result["sha256"] == hashlib.sha256(body).hexdigest()
    assert result["size"] == len(body) and response.closed
    assert opener.request.get_header("Accept-encoding") == "identity"


@pytest.mark.parametrize("url", [
    "http://cdn.example.test/file", "https://evil.example.test/file",
    "https://user:pass@cdn.example.test/file", "https://cdn.example.test:8443/file",
    "https://127.0.0.1/file", "https://cdn.example.test/file#fragment",
])
def test_download_rejects_unsafe_urls(tmp_path, url):
    opener = FakeOpener(FakeResponse(b"abc"))
    with pytest.raises(DownloadError):
        download_to_file(url, tmp_path / "out.mp4", allowed_hosts={"cdn.example.test"}, opener=opener)
    assert opener.request is None


@pytest.mark.parametrize("status", [302, 403, 404, 500])
def test_download_rejects_non_200(tmp_path, status):
    response = FakeResponse(b"abc", status=status)
    with pytest.raises(DownloadError):
        download_to_file("https://cdn.example.test/file", tmp_path / "out.mp4",
                         allowed_hosts={"cdn.example.test"}, opener=FakeOpener(response))
    assert response.closed and not (tmp_path / "out.mp4").exists()


def test_download_rejects_oversize_and_truncation(tmp_path):
    with pytest.raises(DownloadError, match="size limit"):
        download_to_file("https://cdn.example.test/file", tmp_path / "large.mp4",
                         allowed_hosts={"cdn.example.test"}, max_bytes=2,
                         opener=FakeOpener(FakeResponse(b"abc")))
    with pytest.raises(DownloadError, match="truncated"):
        download_to_file("https://cdn.example.test/file", tmp_path / "short.mp4",
                         allowed_hosts={"cdn.example.test"},
                         opener=FakeOpener(FakeResponse(b"ab", headers={"Content-Length": "3"})))
    assert not (tmp_path / "large.mp4").exists()
    assert not (tmp_path / "short.mp4").exists()
    assert not list(tmp_path.glob("*.part"))


def test_download_total_deadline(tmp_path):
    import time

    class SlowResponse(FakeResponse):
        def read(self, size=-1):
            time.sleep(0.02)
            return super().read(size)

    response = SlowResponse(b"slow")
    with pytest.raises(DownloadError, match="time limit"):
        download_to_file("https://cdn.example.test/file", tmp_path / "slow.mp4",
                         allowed_hosts={"cdn.example.test"}, timeout=1, total_timeout=0.005,
                         opener=FakeOpener(response))
    assert response.closed and not (tmp_path / "slow.mp4").exists()
    assert not list(tmp_path.glob("*.part"))


def test_download_does_not_overwrite(tmp_path):
    dest = tmp_path / "existing.mp4"
    dest.write_bytes(b"keep")
    with pytest.raises(DownloadError, match="already exists"):
        download_to_file("https://cdn.example.test/file", dest,
                         allowed_hosts={"cdn.example.test"}, opener=FakeOpener(FakeResponse(b"new")))
    assert dest.read_bytes() == b"keep"
