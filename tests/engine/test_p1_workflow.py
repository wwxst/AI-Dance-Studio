import os
import subprocess
import sys

import pytest
from PIL import Image
from ai_dance_studio.model import FakeProvider, Rejected
from ai_dance_studio.package import freeze_draft
from ai_dance_studio.workflow import Workflow, SchedulerBusy, scheduler_lock
from ai_dance_studio.provider import PollUnavailable
from test_p0_template import config
from test_p0_package import draft, video


@pytest.fixture
def engine(config, draft, tmp_path):
    root = tmp_path / 'data'
    version = freeze_draft(config, draft, root / 'templates')
    photo = tmp_path / 'person.png'
    Image.new('RGB', (100, 200), 'red').save(photo)
    return Workflow(root, poll_interval=0), version, photo


def test_normal(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    photo.write_bytes(b'changed external source')
    assert w.tick() == j
    state = w.get(j)
    assert state['phase'] == 'polling' and state['attempt']['reserved_units'] == 1
    assert (w.root / 'jobs' / j / 'prepared/reference.png').is_file()
    remote = state['attempt']['remote_id']
    w = Workflow(w.root, poll_interval=0)
    assert w.tick() == j
    state = w.get(j)
    assert state['phase'] == 'downloading' and state['mock'] == 1
    assert state['quality_status'] == 'pending' and state['attempt']['remote_id'] == remote
    assert state['attempt']['reserved_units'] == 0
    assert w.tick() == j and w.get(j)['phase'] == 'rendering'
    assert w.tick() == j and w.get(j)['phase'] == 'succeeded'
    assert w.result(j).is_file()
    assert w.tick() is None and w.provider.count() == 1


def test_cancel_before_submit(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    assert w.cancel(j) and w.get(j)['phase'] == 'cancelled'
    assert w.tick() is None and w.provider.count() == 0


def test_cancel_during_submit(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    original = w.provider.submit
    def submit(request):
        assert w.cancel(request.correlation_id)
        return original(request)
    w.provider.submit = submit
    w.tick()
    assert w.get(j)['phase'] == 'polling' and w.get(j)['cancel_requested'] == 1
    w.tick()
    assert w.get(j)['phase'] == 'downloading' and w.provider.count() == 1


def test_rejected(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    def reject(job_id):
        raise Rejected()
    w.provider.submit = reject
    w.tick()
    assert w.get(j)['phase'] == 'failed' and w.get(j)['attempt']['reserved_units'] == 0
    assert w.tick() is None and w.provider.count() == 0


def test_unknown_submit_blocks_queue(engine):
    w, version, photo = engine
    j, k = w.enqueue(version, photo), w.enqueue(version, photo)
    original = w.provider.submit
    def lost(request):
        original(request)
        raise TimeoutError()
    w.provider.submit = lost
    w.tick()
    w = Workflow(w.root, poll_interval=0, budget_units=5)
    assert w.get(j)['phase'] == 'submission_unknown'
    assert w.get(j)['attempt']['reserved_units'] == 1
    assert w.tick() is None and w.get(k)['phase'] == 'queued' and w.provider.count() == 1


def test_poll_unknown_keeps_remote_id(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    w.tick()
    remote = w.get(j)['attempt']['remote_id']
    original = w.provider.poll
    def lost(remote_task):
        raise TimeoutError()
    w.provider.poll = lost
    w.tick()
    assert w.get(j)['phase'] == 'polling' and w.get(j)['attempt']['remote_id'] == remote
    w.provider.poll = original
    w.tick()
    assert w.get(j)['phase'] == 'downloading' and w.provider.count() == 1


@pytest.mark.parametrize('after_response', [False, True])
def test_process_exit_recovery(engine, after_response):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    script = '''import os,sys
from ai_dance_studio.workflow import Workflow
w=Workflow(sys.argv[1],poll_interval=0)
if sys.argv[2]=='False':
    original=w.provider.submit
    def exit_after_remote(job):
        original(job)
        os._exit(91)
    w.provider.submit=exit_after_remote
w.tick()
os._exit(92)
'''
    env = dict(os.environ, PYTHONPATH=os.path.abspath('src'))
    result = subprocess.run([sys.executable, '-c', script, str(w.root), str(after_response)], env=env, timeout=20)
    assert result.returncode == (92 if after_response else 91)
    w = Workflow(w.root, poll_interval=0)
    w.tick()
    assert w.get(j)['phase'] == ('downloading' if after_response else 'submission_unknown')
    assert w.provider.count() == 1


def test_scheduler_lock(engine):
    w, _, _ = engine
    with scheduler_lock(w.root / 'scheduler.lock'):
        with pytest.raises(SchedulerBusy):
            w.tick()
    assert w.tick() is None


def test_input_mutation(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    (w.root / 'jobs' / j / 'input/person').write_bytes(b'changed')
    w.tick()
    assert w.get(j)['phase'] == 'failed' and w.provider.count() == 0


def test_template_mutation(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    (version / 'assets/dance.mp4').write_bytes(b'changed')
    w.tick()
    assert w.get(j)['phase'] == 'failed' and w.provider.count() == 0


def test_unavailable_blocks_new_submissions(engine):
    w, version, photo = engine
    j, k = w.enqueue(version, photo), w.enqueue(version, photo)
    w.tick()
    w.provider.poll = lambda remote: PollUnavailable('fake remote task unavailable')
    w.tick()
    assert w.get(j)['phase'] == 'result_unavailable'
    assert w.get(j)['attempt']['reserved_units'] == 1
    w = Workflow(w.root, budget_units=5, poll_interval=0)
    assert w.tick() is None and w.get(k)['phase'] == 'queued'
    assert w.provider.count() == 1


def test_malformed_poll(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    w.tick()
    w.provider.poll = lambda remote: {'unexpected': True}
    w.tick()
    assert w.get(j)['phase'] == 'polling' and w.provider.count() == 1


def test_two_jobs_in_order(engine):
    w, version, photo = engine
    j, k = w.enqueue(version, photo), w.enqueue(version, photo)
    assert [w.tick() for _ in range(8)] == [j, j, j, j, k, k, k, k]
    assert w.provider.count() == 2
    assert w.get(j)['phase'] == w.get(k)['phase'] == 'succeeded'


def test_reconcile_lost_response(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    original = w.provider.submit
    def lost(job_id):
        original(job_id)
        raise TimeoutError()
    w.provider.submit = lost
    w.tick()
    assert w.reconcile(j) == 'matched_mock_request'
    for _ in range(3):
        assert w.tick() == j
    assert w.result(j).exists() and w.provider.count() == 1


def test_reconcile_confirmed_absence(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    def lost(request):
        raise TimeoutError()
    w.provider.submit = lost
    w.tick()
    assert w.reconcile(j) == 'confirmed_mock_absence'
    assert w.get(j)['phase'] == 'failed' and w.provider.count() == 0


def test_render_retry(engine, monkeypatch):
    import ai_dance_studio.workflow as module
    w, version, photo = engine
    j = w.enqueue(version, photo)
    for _ in range(3):
        w.tick()
    original = module.render
    def fail(*args):
        raise OSError('test fault')
    monkeypatch.setattr(module, 'render', fail)
    w.tick()
    assert w.get(j)['phase'] == 'rendering' and w.get(j)['error'] == 'OSError'
    assert w.tick() is None
    monkeypatch.setattr(module, 'render', original)
    w.retry_local(j)
    w.tick()
    path = w.result(j)
    assert w.provider.count() == 1
    path.write_bytes(b'bad')
    with pytest.raises(ValueError, match='output missing or changed'):
        w.result(j)


def test_download_retry(engine, monkeypatch):
    import ai_dance_studio.workflow as module
    w, version, photo = engine
    j = w.enqueue(version, photo)
    w.tick(); w.tick()
    original = module.fixture
    def fail(*args):
        raise OSError('test fault')
    monkeypatch.setattr(module, 'fixture', fail)
    w.tick()
    assert w.get(j)['error'] == 'OSError' and w.tick() is None
    monkeypatch.setattr(module, 'fixture', original)
    w.retry_local(j)
    w.tick(); w.tick()
    assert w.result(j).exists() and w.provider.count() == 1


def test_cancel_preserves_raw(engine):
    w, version, photo = engine
    j = w.enqueue(version, photo)
    w.tick(); w.tick()
    assert w.cancel(j)
    w.tick()
    assert w.get(j)['phase'] == 'render_paused'
    assert (w.root / 'jobs' / j / 'raw/mock.mp4').exists()
    assert w.tick() is None
    w.retry_local(j)
    w.tick()
    assert w.result(j).exists() and w.provider.count() == 1


def test_music_trio(config, draft, tmp_path):
    from ai_dance_studio.render import inspect
    p = draft / 'assets/music.mov'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=0.5', '-c:a', 'aac', str(p)], check=True, timeout=30)
    config['assets']['music'] = {'kind': 'audio', 'path': 'assets/music.mov'}
    config['render'].update(music='music', music_delay_ms=200)
    config['composition']['mode'] = 'trio_clone'
    root = tmp_path / 'data'
    version = freeze_draft(config, draft, root / 'templates')
    photo = tmp_path / 'person.png'
    Image.new('RGB', (100, 200), 'red').save(photo)
    w = Workflow(root, poll_interval=0)
    j = w.enqueue(version, photo)
    for _ in range(4):
        w.tick()
    assert inspect(w.result(j)) == (30, True)
    assert w.provider.count() == 1 and w.get(j)['quality_status'] == 'pending'


def test_workflow_cli(engine, capsys):
    from ai_dance_studio.cli import main
    w, version, photo = engine
    root = str(w.root)
    assert main(['enqueue', root, str(version), str(photo)]) == 0
    j = capsys.readouterr().out.strip()
    for _ in range(4):
        assert main(['tick', root]) == 0
    assert main(['status', root, j]) == 0
    assert '"phase": "succeeded"' in capsys.readouterr().out
    assert main(['result', root, j]) == 0
    assert 'mock.mp4' in capsys.readouterr().out
