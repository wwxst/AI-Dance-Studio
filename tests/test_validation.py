from io import BytesIO

from PIL import Image

from app.main import _default_prompt, _validate_file_signature


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (64, 128), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_valid_png_is_accepted():
    assert _validate_file_signature(_png_bytes(), "image/png")


def test_fake_png_is_rejected():
    assert not _validate_file_signature(b"not really a png", "image/png")


def test_group_prompt_has_three_reference_slots():
    prompt = _default_prompt("shake_it_off", "group_dance")
    assert all(token in prompt for token in ("<IMAGE_0>", "<IMAGE_1>", "<IMAGE_2>"))


def test_single_prompt_does_not_promise_forced_aspect_ratio():
    prompt = _default_prompt("shake_it_off", "single_dance")
    assert "preserve the source image aspect ratio" in prompt
