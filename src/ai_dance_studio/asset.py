"""CPU-only reference image preparation; no identity or segmentation claims."""
from pathlib import Path
from PIL import Image, ImageOps

MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 24_000_000


def reference_image(source: Path, mode: str) -> Image.Image:
    if mode not in {"single", "trio_clone"}:
        raise ValueError("unsupported composition")
    if not 0 < Path(source).stat().st_size <= MAX_BYTES:
        raise ValueError("image size limit")
    with Image.open(source) as raw:
        if raw.format not in {"JPEG", "PNG"} or raw.width * raw.height > MAX_PIXELS:
            raise ValueError("unsupported image")
        if getattr(raw, "n_frames", 1) != 1:
            raise ValueError("animated input unsupported")
        oriented = ImageOps.exif_transpose(raw).convert("RGBA")
        clean = Image.new("RGBA", oriented.size, "white")
        clean.alpha_composite(oriented)
        person = clean.convert("RGB")
    canvas = Image.new("RGB", (720, 1280), "white")
    boxes = [(0, 0, 720, 1280)] if mode == "single" else [(0, 0, 240, 1280), (240, 0, 240, 1280), (480, 0, 240, 1280)]
    for x, y, w, h in boxes:
        image = ImageOps.contain(person, (w, h), Image.Resampling.LANCZOS)
        canvas.paste(image, (x + (w - image.width) // 2, y + (h - image.height) // 2))
    return canvas
