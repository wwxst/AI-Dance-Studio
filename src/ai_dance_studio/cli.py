"""Template authoring and job execution; paid model access is explicit and off by default."""
import argparse
import json
import os
from pathlib import Path

from .asset import reference_image
from .workflow import Workflow
from .package import _read, export_draft, freeze_draft, import_draft, preflight


def _workflow(a):
    if not a.paid_mode:
        if a.paid_budget_microusd is not None:
            raise ValueError('paid budget requires --paid-mode')
        return Workflow(a.root)
    from .byteplus_dreamactor import BytePlusDreamActorProvider
    from .tos_asset_store import BytePlusTOSAssetStore

    # Require an operator-supplied account label; never use the access key as a label.
    account = os.environ.get('BYTEPLUS_VISION_ACCOUNT_SCOPE')
    if not account:
        raise ValueError('set BYTEPLUS_VISION_ACCOUNT_SCOPE to a stable account identifier')
    if a.paid_budget_microusd is None:
        raise ValueError('--paid-budget-microusd is required in paid mode')
    hosts = tuple(host.strip() for host in os.environ.get('BYTEPLUS_RESULT_HOSTS', '').split(',') if host.strip())
    return Workflow(
        a.root, provider=BytePlusDreamActorProvider(account_scope=account),
        asset_store=BytePlusTOSAssetStore(), paid_mode=True,
        paid_budget_microusd=a.paid_budget_microusd, asset_url_ttl_seconds=86400,
        result_url_hosts=hosts, poll_interval=15,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name, args in [('validate', ['source']), ('freeze', ['source', 'store']), ('export', ['version', 'archive']), ('import', ['archive', 'store']), ('compose', ['photo', 'output'])]:
        p = sub.add_parser(name)
        for arg in args:
            p.add_argument(arg, type=Path)
        if name == 'compose':
            p.add_argument('--mode', choices=['single', 'trio_clone'], default='single')
    for name, args in [('enqueue', ['version', 'photo']), ('tick', []), ('status', ['job_id']), ('cancel', ['job_id']), ('reconcile', ['job_id']), ('retry-local', ['job_id']), ('storage-reconcile', []), ('result', ['job_id']), ('refresh-result-url', ['job_id']), ('reconcile-assets', []), ('preflight-paid', []), ('paid-budget', []), ('record-cost', ['job_id'])]:
        p = sub.add_parser(name)
        p.add_argument('root', type=Path)
        p.add_argument('--paid-mode', action='store_true', help='explicitly enable the configured paid provider')
        p.add_argument('--paid-budget-microusd', type=int, help='cumulative local budget, in millionths of a USD')
        for arg in args:
            p.add_argument(arg, type=Path if arg in ('version', 'photo') else str)
        if name == 'enqueue':
            p.add_argument('--approved-cost-microusd', type=int)
        if name == 'record-cost':
            p.add_argument('--actual-cost-microusd', type=int, required=True)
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
            if a.command == 'preflight-paid' and not a.paid_mode:
                raise ValueError('preflight-paid requires --paid-mode')
            w = _workflow(a)
            if a.command == 'enqueue':
                result = w.enqueue(a.version, a.photo, approved_cost_microusd=a.approved_cost_microusd)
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
            elif a.command == 'refresh-result-url':
                result = w.refresh_result_url(a.job_id)
            elif a.command == 'reconcile-assets':
                result = w.reconcile_assets()
            elif a.command == 'preflight-paid':
                result = {'local_configuration': 'ok', 'network_checked': False, 'paid_mode': True}
            elif a.command == 'paid-budget':
                result = w.paid_budget_status()
            elif a.command == 'record-cost':
                result = w.record_actual_cost(a.job_id, a.actual_cost_microusd)
            else:
                result = w.result(a.job_id)
        print(result)
        return 0
    except Exception as exc:
        parser.exit(1, f'error: {type(exc).__name__}: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(main())
