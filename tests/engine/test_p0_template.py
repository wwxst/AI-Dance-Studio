from copy import deepcopy

import pytest
from jsonschema import ValidationError
from PIL import Image
from ai_dance_studio.template import validate, snapshot
from ai_dance_studio.asset import reference_image


@pytest.fixture
def config():
    return {"schema_version": 1, "template_id": "dance-001", "version": 1, "name": "Dance",
            "inputs": {"person": {"kind": "image", "required": True}},
            "assets": {"dance": {"kind": "video", "path": "assets/dance.mp4"}},
            "composition": {"mode": "single"},
            "generation": {"kind": "motion_transfer", "person": "person", "movement": "dance"},
            "render": {"width": 720, "height": 1280, "fps": 30, "fit": "contain", "music": None,
                       "music_source_start_ms": 0, "music_delay_ms": 0}}


def test_valid(config):
    validate(config)
    config["composition"]["mode"] = "trio_clone"
    validate(config)


@pytest.mark.parametrize("path", ["../dance.mp4", "C:/dance.mp4", "assets\\dance.mp4", "assets/DANCE.mp4", "https://example.com/dance.mp4"])
def test_invalid_path(config, path):
    config["assets"]["dance"]["path"] = path
    with pytest.raises(ValueError):
        validate(config)


@pytest.mark.parametrize("name", ["con", "lpt1", "aux", "dance\n"])
def test_invalid_id(config, name):
    config["template_id"] = name
    with pytest.raises((ValueError, ValidationError)):
        validate(config)


def test_unknown_field(config):
    config["api_key"] = "not-allowed"
    with pytest.raises(ValidationError):
        validate(config)


def test_missing_music(config):
    config["render"]["music"] = "music"
    with pytest.raises(ValueError):
        validate(config)


def test_snapshot(config, tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    path = assets / "dance.mp4"
    path.write_bytes(b"synthetic fingerprint fixture")
    first = snapshot(config, tmp_path)
    assert first == snapshot(deepcopy(config), tmp_path)
    config["name"] = "changed"
    assert first["manifest"]["config"]["name"] == "Dance"
    assert first["sha256"] != snapshot(config, tmp_path)["sha256"]
    config["name"] = "Dance"
    path.write_bytes(b"modified")
    assert first["sha256"] != snapshot(config, tmp_path)["sha256"]


def test_missing_file(config, tmp_path):
    with pytest.raises(FileNotFoundError):
        snapshot(config, tmp_path)


def test_composition(tmp_path):
    p = tmp_path / "person.png"
    Image.new("RGB", (120, 240), "red").save(p)
    single = reference_image(p, "single")
    trio = reference_image(p, "trio_clone")
    assert single.size == trio.size == (720, 1280)
    assert [trio.getpixel((x, 640)) for x in (120, 360, 600)] == [(255, 0, 0)] * 3
    assert trio.getpixel((120, 0)) == (255, 255, 255)
    assert single.getpixel((360, 640)) == (255, 0, 0)


def test_wrong_image_format(tmp_path):
    p = tmp_path / "person.gif"
    Image.new("RGB", (10, 10)).save(p)
    with pytest.raises(ValueError):
        reference_image(p, "single")
