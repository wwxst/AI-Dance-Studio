"""Offline authoring commands. No command submits a paid request."""
import argparse
import json
from pathlib import Path

from .asset import reference_image
from .workflow import Workflow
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
    for name, args in [('enqueue', ['version', 'photo']), ('tick', []), ('status', ['job_id']), ('cancel', ['job_id']), ('reconcile', ['job_id']), ('retry-local', ['job_id']), ('storage-reconcile', []), ('result', ['job_id'])]:
        p = sub.add_parser(name)
        p.add_argument('root', type=Path)
        for arg in args:
            p.add_argument(arg, type=Path if arg in ('version', 'photo') else str)
        if name == 'storage-reconcile':
            p.add_argument('--grace-seconds', type=float, default=3600)
    a = parser.parse_args(argv)
    try:
        if a.command in ('validate', 'freeze'):
            config = _read(a.source / 'template.json')
            result = preflight(config, a.source) if a.command == 'validate' else freeze_draft(config, a.source, a.store)
        elif a.command == 'export':
            result = export_draft(a.version, a.archive)
        elif a.command == 'import':
            result = import_draft(a.archive, a.store)
        elif a.command == 'compose':
            image = reference_image(a.photo, a.mode)
            with a.output.open('xb') as f:
                image.save(f, format='PNG')
            result = a.output
        else:
            w = Workflow(a.root)
            if a.command == 'enqueue':
                result = w.enqueue(a.version, a.photo)
            elif a.command == 'tick':
                result = w.tick()
            elif a.command == 'status':
                result = json.dumps(w.get(a.job_id), ensure_ascii=False)
            elif a.command == 'cancel':
                result = w.cancel(a.job_id)
            elif a.command == 'reconcile':
                result = w.reconcile(a.job_id)
            elif a.command == 'retry-local':
                w.retry_local(a.job_id)
                result = 'local retry queued'
            elif a.command == 'storage-reconcile':
                result = w.reconcile_storage(a.grace_seconds)
            else:
                result = w.result(a.job_id)
        print(result)
        return 0
    except Exception as exc:
        parser.exit(1, f'error: {type(exc).__name__}: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
