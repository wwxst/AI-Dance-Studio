import json
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from ai_dance_studio.cli import main
from ai_dance_studio.package import freeze_draft, export_draft, import_draft, preflight
from ai_dance_studio.template import snapshot
from test_p0_template import config


@pytest.fixture(scope='module')
def video(tmp_path_factory):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.fail('FFmpeg and FFprobe required for P0 integration tests')
    p = tmp_path_factory.mktemp('video') / 'dance.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=160x240:r=10:d=1', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', str(p)], check=True, timeout=30)
    return p


@pytest.fixture
def draft(config, video, tmp_path):
    root = tmp_path / 'draft'
    (root / 'assets').mkdir(parents=True)
    shutil.copyfile(video, root / 'assets/dance.mp4')
    (root / 'template.json').write_text(json.dumps(config), encoding='utf-8')
    return root


def test_roundtrip(config, draft, tmp_path):
    store = tmp_path / 'versions'
    version = freeze_draft(config, draft, store)
    assert freeze_draft(config, draft, store) == version
    original = snapshot(config, version)
    archive = export_draft(version, tmp_path / 'draft.zip')
    imported = import_draft(archive, tmp_path / 'imported')
    assert snapshot(config, imported) == original
    with pytest.raises(FileExistsError):
        export_draft(version, archive)
    config['name'] = 'changed'
    with pytest.raises(ValueError, match='version conflict'):
        freeze_draft(config, draft, store)
    config['version'] += 1
    assert freeze_draft(config, draft, store).name == 'v2'
    (draft / 'assets/dance.mp4').write_bytes(b'changed')
    assert snapshot(original['manifest']['config'], version) == original


@pytest.mark.parametrize('name', ['../escape', 'C:/escape', 'assets\\escape', 'assets/DANCE.mp4', 'assets/unlisted.txt'])
def test_archive_paths(config, draft, tmp_path, name):
    archive = export_draft(freeze_draft(config, draft, tmp_path / 'versions'), tmp_path / 'draft.zip')
    with zipfile.ZipFile(archive, 'a') as z:
        z.writestr(name, b'unsafe')
    with pytest.raises(ValueError):
        import_draft(archive, tmp_path / 'imported')
    assert not (tmp_path / 'imported').exists()


def test_duplicate_entry(config, draft, tmp_path):
    archive = export_draft(freeze_draft(config, draft, tmp_path / 'versions'), tmp_path / 'draft.zip')
    with pytest.warns(UserWarning), zipfile.ZipFile(archive, 'a') as z:
        z.writestr('template.json', b'{}')
    with pytest.raises(ValueError):
        import_draft(archive, tmp_path / 'imported')


def test_symlink_entry(config, draft, tmp_path):
    archive = tmp_path / 'link.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        entry = zipfile.ZipInfo('assets/dance.mp4')
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(entry, '../escape')
    with pytest.raises(ValueError, match='unsafe archive'):
        import_draft(archive, tmp_path / 'imported')


def test_tampered_archive(config, draft, tmp_path):
    archive = export_draft(freeze_draft(config, draft, tmp_path / 'versions'), tmp_path / 'draft.zip')
    other = tmp_path / 'tampered.zip'
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(other, 'w') as out:
        for name in source.namelist():
            out.writestr(name, b'modified' if name.endswith('.mp4') else source.read(name))
    with pytest.raises(ValueError, match='manifest mismatch'):
        import_draft(other, tmp_path / 'imported')


def test_corrupt_video(config, draft, tmp_path):
    (draft / 'assets/dance.mp4').write_bytes(b'not a video')
    with pytest.raises(subprocess.CalledProcessError):
        freeze_draft(config, draft, tmp_path / 'versions')
    assert not (tmp_path / 'versions/dance-001/v1').exists()


def test_audio_only_mov(config, draft):
    p = draft / 'assets/music.mov'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-c:a', 'aac', str(p)], check=True, timeout=30)
    config['assets']['music'] = {'kind': 'audio', 'path': 'assets/music.mov'}
    config['render']['music'] = 'music'
    assert preflight(config, draft)['music']['duration_ms'] == 1000
    config['assets']['dance']['path'] = 'assets/dance.mov'
    shutil.copyfile(p, draft / 'assets/dance.mov')
    with pytest.raises(ValueError, match='missing required'):
        preflight(config, draft)


def test_duplicate_json(draft):
    (draft / 'template.json').write_text('{"name":"a","name":"b"}')
    with pytest.raises(SystemExit) as exc:
        main(['validate', str(draft)])
    assert exc.value.code == 1


def test_cli(config, draft, tmp_path):
    assert main(['validate', str(draft)]) == 0
    assert main(['freeze', str(draft), str(tmp_path / 'versions')]) == 0
    photo, output = tmp_path / 'person.png', tmp_path / 'out.png'
    Image.new('RGB', (120, 240), 'red').save(photo)
    assert main(['compose', str(photo), str(output), '--mode', 'trio_clone']) == 0
    with Image.open(output) as im:
        assert im.size == (720, 1280)
