"""Strict v1 draft contract and content-bound preview snapshots."""
import hashlib
import json
import re
import stat
from pathlib import Path

from jsonschema import Draft202012Validator


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def const(value):
    return {"const": value}


def integer(minimum, maximum):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def asset(kind):
    return obj({"kind": const(kind), "path": {"type": "string", "maxLength": 120}})


SCHEMA = obj({
    "schema_version": const(1),
    "template_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$"},
    "version": integer(1, 2147483647),
    "name": {"type": "string", "minLength": 1, "maxLength": 120},
    "inputs": obj({"person": obj({"kind": const("image"), "required": const(True)})}),
    "assets": obj({"dance": asset("video"), "music": asset("audio"), "cover": asset("image")}, ["dance"]),
    "composition": obj({"mode": {"enum": ["single", "trio_clone"]}}),
    "generation": obj({"kind": const("motion_transfer"), "person": const("person"), "movement": const("dance")}),
    "render": obj({"width": const(720), "height": const(1280), "fps": const(30),
                   "fit": {"enum": ["contain", "cover"]}, "music": {"enum": [None, "music"]},
                   "music_source_start_ms": integer(0, 86400000), "music_delay_ms": integer(0, 30000)}),
    "approved_model": obj({"provider": const("byteplus"), "model": const("dreamactor_m20_gen_video_cvtob"),
                           "api_version": const("2024-06-06"), "region": const("ap-singapore-1"),
                           "parameters": obj({"cut_result_first_second_switch": {"type": "boolean"}})})
}, ["schema_version", "template_id", "version", "name", "inputs", "assets", "composition", "generation", "render"])
VALIDATOR = Draft202012Validator(SCHEMA)
# Fixed, portable names; disallow path traversal, device names and aliases.
NAMES = {"dance": {"assets/dance.mp4", "assets/dance.mov", "assets/dance.webm"},
         "music": {"assets/music.m4a", "assets/music.mp3", "assets/music.wav", "assets/music.mov"},
         "cover": {"assets/cover.jpg", "assets/cover.png"}}
MAX_FILE = 200 * 1024 * 1024


def validate(config):
    VALIDATOR.validate(config)
    if type(config["schema_version"]) is not int or type(config["version"]) is not int:
        raise ValueError("integer version required")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", config["template_id"]):
        raise ValueError("invalid template id")
    if config["template_id"].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("reserved template id")
    for key, spec in config["assets"].items():
        if spec["path"] not in NAMES[key]:
            raise ValueError(f"invalid {key} asset path")
    render = config["render"]
    if render["music"] is not None and "music" not in config["assets"]:
        raise ValueError("missing music reference")
    if render["music"] is None and (render["music_source_start_ms"] or render["music_delay_ms"]):
        raise ValueError("music timing without music")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def snapshot(config, root: Path):
    """Hash config and fixed assets. Draft fingerprint, not a release approval."""
    validate(config)
    root = Path(root).resolve(strict=True)
    if not root.is_dir() or (root / "assets").is_symlink():
        raise ValueError("invalid asset directory")
    files = {}
    for key, spec in config["assets"].items():
        path = root / spec["path"]
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE:
            raise ValueError("invalid asset file")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if path.lstat() != info:
            # Reading can update atime; compare the identity and content metadata only.
            after = path.lstat()
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
                raise ValueError("asset changed while hashing")
        files[key] = {"path": spec["path"], "size": info.st_size, "sha256": digest}
    manifest = {"config": json.loads(canonical(config)), "files": files}
    return {"manifest": manifest, "sha256": hashlib.sha256(canonical(manifest)).hexdigest()}
