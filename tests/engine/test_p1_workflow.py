import os
import subprocess
import sys

import pytest
from PIL import Image
from ai_dance_studio.model import FakeProvider, Rejected
from ai_dance_studio.package import freeze_draft
from ai_dance_studio.workflow import Workflow, SchedulerBusy, scheduler_lock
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
    def submit(job_id):
        assert w.cancel(job_id)
        return original(job_id)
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
    def lost(job_id):
        original(job_id)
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
    def lost(remote_id):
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
    w.provider.poll = lambda remote: 'unavailable'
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
    assert [w.tick() for _ in range(4)] == [j, j, k, k]
    assert w.provider.count() == 2
    assert w.get(j)['phase'] == w.get(k)['phase'] == 'downloading'
