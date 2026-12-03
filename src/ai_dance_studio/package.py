"""Local immutable draft versions. Packages never convey release approval."""
import json
import math
import os
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

from PIL import Image

from .template import MAX_FILE, canonical, snapshot, validate

MAX_JSON = 65536
MAX_TOTAL = 400 * 1024 * 1024
FORMATS = 'mov,matroska,webm,mp3,wav'


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f'invalid JSON constant: {value}')


def _json(data):
    if len(data) > MAX_JSON:
        raise ValueError('JSON too large')
    return json.loads(data, object_pairs_hook=_pairs, parse_constant=_reject_constant)


def _plain(path):
    return not path.is_symlink() and not getattr(path, 'is_junction', lambda: False)()


def _read(path):
    if not _plain(path) or not path.is_file():
        raise ValueError('not a regular metadata file')
    with path.open('rb') as f:
        return _json(f.read(MAX_JSON + 1))


def _run(args, timeout):
    return subprocess.run(args, check=True, capture_output=True, timeout=timeout).stdout


def preflight(config, root):
    """Bounded, offline media validation. Not a provider capability check."""
    validate(config)
    result = {}
    for key, spec in config['assets'].items():
        path = Path(root) / spec['path']
        if not _plain(path) or not _plain(path.parent) or not path.is_file():
            raise ValueError('unsafe asset')
        if not 0 < path.stat().st_size <= MAX_FILE:
            raise ValueError('asset size limit')
        if spec['kind'] == 'image':
            with Image.open(path) as im:
                if im.format not in {'JPEG', 'PNG'} or im.width * im.height > 24_000_000 or getattr(im, 'n_frames', 1) != 1:
                    raise ValueError('unsupported cover')
                im.load()
                result[key] = {'width': im.width, 'height': im.height}
            continue
        common = ['-v', 'error', '-protocol_whitelist', 'file', '-format_whitelist', FORMATS, '-max_alloc', '134217728']
        data = json.loads(_run(['ffprobe', *common, '-show_streams', '-show_format', '-of', 'json', str(path.resolve())], 15))
        streams = [s for s in data['streams'] if s['codec_type'] == spec['kind'] and not s.get('disposition', {}).get('attached_pic')]
        if not streams:
            raise ValueError('missing required media stream')
        stream = streams[0]
        duration = float(stream.get('duration', data['format'].get('duration', 'nan')))
        limit = 30 if key == 'dance' else 300
        if not math.isfinite(duration) or not 0 < duration <= limit:
            raise ValueError('media duration limit')
        meta = {'duration_ms': round(duration * 1000)}
        if spec['kind'] == 'video':
            width, height = stream['width'], stream['height']
            if not 0 < width <= 4096 or not 0 < height <= 4096:
                raise ValueError('video dimension limit')
            meta.update(width=width, height=height)
        _run(['ffmpeg', *common, '-nostdin', '-xerror', '-abort_on', 'empty_output', '-threads', '2', '-i', str(path.resolve()), '-map', f"0:{stream['index']}", '-f', 'null', '-'], 90)
        result[key] = meta
    return result


def _copy(source, destination, limit):
    size = 0
    with destination.open('xb') as out:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise ValueError('asset exceeds limit')
            out.write(chunk)
    if not size:
        raise ValueError('empty file')


def _load(folder):
    if not _plain(folder) or not _plain(folder / 'assets'):
        raise ValueError('unsafe version directory')
    config = _read(folder / 'template.json')
    current = snapshot(config, folder)
    if canonical(_read(folder / 'manifest.json')) != canonical(current):
        raise ValueError('manifest mismatch')
    expected = {spec['path'] for spec in config['assets'].values()}
    actual = {f.relative_to(folder).as_posix() for f in (folder / 'assets').iterdir()}
    if expected != actual or {f.name for f in folder.iterdir()} != {'template.json', 'manifest.json', 'assets'}:
        raise ValueError('unexpected version files')
    return config, current


def freeze_draft(config, source, store):
    """Copy to a version directory; same identity+digest is idempotent."""
    source = Path(source)
    if not _plain(source) or not _plain(source / 'assets'):
        raise ValueError('unsafe source')
    before = snapshot(config, source)
    if sum(f['size'] for f in before['manifest']['files'].values()) > MAX_TOTAL - 2 * MAX_JSON:
        raise ValueError('package size limit')
    config = before['manifest']['config']
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    parent = store / config['template_id']
    parent.mkdir(exist_ok=True)
    if not _plain(store) or not _plain(parent):
        raise ValueError('unsafe store')
    target = parent / f"v{config['version']}"
    with tempfile.TemporaryDirectory(dir=parent, prefix='.stage-') as tmp:
        stage = Path(tmp) / 'version'
        (stage / 'assets').mkdir(parents=True)
        for spec in config['assets'].values():
            with (Path(source) / spec['path']).open('rb') as f:
                _copy(f, stage / spec['path'], MAX_FILE)
        after = snapshot(config, stage)
        if before != after:
            raise ValueError('source changed during freeze')
        preflight(config, stage)
        (stage / 'template.json').write_bytes(canonical(config))
        (stage / 'manifest.json').write_bytes(canonical(after))
        if not target.exists() and _plain(target):
            try:
                stage.rename(target)
                return target
            except OSError:
                if not target.exists():
                    raise
        _, existing = _load(target)
        if existing != after:
            raise ValueError('version conflict; create a new version')
    return target


def export_draft(folder, destination):
    folder, destination = Path(folder), Path(destination)
    config, manifest = _load(folder)
    names = ['template.json', 'manifest.json', *(s['path'] for s in config['assets'].values())]
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.export-') as tmp:
        archive = Path(tmp) / 'package.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            for name in names:
                z.write(folder / name, name)
        # Validate the exact archived bytes, not just the source directory.
        checked = _unpack(archive, Path(tmp) / 'check')
        if checked[1] != manifest:
            raise ValueError('source changed during export')
        # Publish the complete archive without replacing an existing destination.
        os.link(archive, destination)
    return destination


def _unpack(archive, folder):
    if Path(archive).stat().st_size > MAX_TOTAL + 1024 * 1024:
        raise ValueError('archive size limit')
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        names = [i.filename for i in entries]
        if len(entries) > 5 or len(names) != len(set(names)) or sum(i.file_size for i in entries) > MAX_TOTAL:
            raise ValueError('archive limits or duplicate names')
        for i in entries:
            mode = stat.S_IFMT(i.external_attr >> 16)
            if i.orig_filename != i.filename or i.is_dir() or mode not in (0, stat.S_IFREG) or i.flag_bits & 1 or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError('unsafe archive entry')
        def metadata(name):
            with z.open(name) as f:
                return _json(f.read(MAX_JSON + 1))
        config = metadata('template.json')
        validate(config)
        expected = {'template.json', 'manifest.json', *(s['path'] for s in config['assets'].values())}
        if set(names) != expected:
            raise ValueError('unexpected archive paths')
        manifest = metadata('manifest.json')
        (folder / 'assets').mkdir(parents=True)
        for spec in config['assets'].values():
            with z.open(spec['path']) as f:
                _copy(f, folder / spec['path'], MAX_FILE)
        if canonical(snapshot(config, folder)) != canonical(manifest):
            raise ValueError('archive manifest mismatch')
        (folder / 'template.json').write_bytes(canonical(config))
        (folder / 'manifest.json').write_bytes(canonical(manifest))
    return config, manifest


def import_draft(archive, store):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / 'version'
        config, _ = _unpack(archive, folder)
        return freeze_draft(config, folder, store)
