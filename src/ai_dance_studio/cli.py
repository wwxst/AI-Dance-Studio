"""Offline authoring commands. No command submits a paid request."""
import argparse
from pathlib import Path

from .asset import reference_image
from .package import _read, export_draft, freeze_draft, import_draft, preflight


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name, args in [('validate', ['source']), ('freeze', ['source', 'store']), ('export', ['version', 'archive']), ('import', ['archive', 'store']), ('compose', ['photo', 'output'])]:
        p = sub.add_parser(name)
        for arg in args:
            p.add_argument(arg, type=Path)
        if name == 'compose':
            p.add_argument('--mode', choices=['single', 'trio_clone'], default='single')
    a = parser.parse_args(argv)
    try:
        if a.command in ('validate', 'freeze'):
            config = _read(a.source / 'template.json')
            result = preflight(config, a.source) if a.command == 'validate' else freeze_draft(config, a.source, a.store)
        elif a.command == 'export':
            result = export_draft(a.version, a.archive)
        elif a.command == 'import':
            result = import_draft(a.archive, a.store)
        else:
            image = reference_image(a.photo, a.mode)
            with a.output.open('xb') as f:
                image.save(f, format='PNG')
            result = a.output
        print(result)
        return 0
    except Exception as exc:
        parser.exit(1, f'error: {type(exc).__name__}: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
