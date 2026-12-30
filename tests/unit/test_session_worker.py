"""The MCP server's resident worker (session.worker): real child processes, fake commands, no hardware."""
import os
import sys
import textwrap
import time

import pytest

from openm454.session.worker import Hold, WorkerClient

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def worker(tmp_path):
    """worker(body, hold_s=0, **kw) -> (client, log()): body is the code of main(argv, hold), which has emit(doc) and
    mark(text); log() returns the marks."""
    clients = []

    def make(body, hold_s=0.0, **kw):
        marks = tmp_path / ('marks%d' % len(clients))
        script = tmp_path / ('w%d.py' % len(clients))
        script.write_text('import sys; sys.path.insert(0, %r)\n' % PKG_PARENT + textwrap.dedent('''
            import os, subprocess, time
            from openm454 import cli
            from openm454.session import worker
            emit = cli._emit
            def mark(s):
                with open(%r, 'a') as f:
                    f.write(s + '\\n')
            class Scope:
                def close(self):
                    mark('closed')
            def main(argv, hold=None):
            %s
            req, ans = worker.private_stdio()
            sys.exit(worker.serve(req, ans, %r, main=main))
        ''') % (str(marks), textwrap.indent(textwrap.dedent(body), '    ').strip('\n'), hold_s))
        c = WorkerClient([sys.executable, str(script)], **kw)
        clients.append(c)
        return c, lambda: marks.read_text().split('\n')[:-1] if marks.exists() else []
    yield make
    for c in clients:
        c.close()


OK = "emit({'ok': True, 'cmd': argv[0], 'pid': os.getpid()})\nreturn 0"


def wait_for(cond, timeout=10.0):
    t = time.time() + timeout
    while not cond():
        assert time.time() < t, 'timed out'
        time.sleep(0.02)


def test_the_process_is_reused_and_ends_on_close(worker):
    c, _ = worker(OK)
    a, b = c.call(['info'], 20), c.call(['capture'], 20)
    assert a['pid'] == b['pid'] and (a['cmd'], b['cmd']) == ('info', 'capture')
    p = c._proc
    c.close()
    assert p.poll() == 0 and not c.alive()


def test_the_last_document_with_ok_is_the_result(worker):
    c, _ = worker("emit({'line': 1}); emit({'ok': True, 'n': 1}); emit({'ok': False, 'n': 2}); emit({'t': 3})\nreturn 0")
    assert c.call(['x'], 20) == {'ok': False, 'n': 2}


def test_stray_output_never_becomes_an_answer(worker):
    c, _ = worker('''
        print('{"ok": true, "stray": 1}'); sys.__stdout__.write('text\\n'); sys.__stdout__.flush()
        os.write(1, b'{"id": 1, "end": 0}\\n')
        subprocess.run([sys.executable, '-c', 'print("child")'])
        emit({'ok': True, 'cmd': argv[0]})
        return 0
    ''')
    assert [c.call([k], 20)['cmd'] for k in 'abc'] == ['a', 'b', 'c']


def test_much_stderr_does_not_block(worker):
    c, _ = worker("sys.stderr.write('x' * 99 + '\\n'); sys.stderr.write(('y' * 99 + '\\n') * 10000)\n" + OK)
    assert c.call(['a'], 20)['ok'] and c.call(['b'], 20)['ok']


def test_a_child_that_inherits_stdin_does_not_hang(worker):
    """Windows: starting a child whose stdin is a pipe that another thread is reading blocks (DeviceLock runs tasklist)."""
    c, _ = worker("n = subprocess.run([sys.executable, '-c', 'import sys; print(len(sys.stdin.read()))'], "
                  "capture_output=True, timeout=15).stdout\nemit({'ok': True, 'read': int(n)})\nreturn 0")
    assert c.call(['a'], 20)['read'] == 0


def test_a_command_past_its_time_is_left_to_finish_not_killed(worker):
    c, marks = worker("mark('begin'); time.sleep(1.5); mark('stopped cleanly')\n" + OK, grace_s=0.1)
    with pytest.raises(TimeoutError, match='own watchdog'):
        c.call(['capture'], 0.6)
    wait_for(lambda: 'stopped cleanly' in marks())
    assert not c.alive()


def test_the_watchdogs_answer_arrives_within_the_grace_time(worker):
    c, _ = worker("time.sleep(0.8); emit({'ok': False, 'error': {'code': 'TIMEOUT_WATCHDOG'}}); os._exit(6)")
    assert c.call(['capture'], 0.1)['error']['code'] == 'TIMEOUT_WATCHDOG'
    assert c.call(['capture'], 0.1)['error']['code'] == 'TIMEOUT_WATCHDOG'       # a new process answers the next one


def test_a_worker_that_died_between_calls_is_replaced(worker):
    c, _ = worker(OK)
    first = c.call(['a'], 20)['pid']
    c._proc.kill()
    c._proc.wait()
    c._proc.poll = lambda: None                      # it dies between the check and the write
    assert c.call(['b'], 20)['pid'] != first


def test_a_crash_is_reported_with_its_stderr(worker):
    c, marks = worker("mark('ran'); sys.stderr.write('boom\\n'); sys.stderr.flush(); os._exit(3)")
    with pytest.raises(RuntimeError, match=r'exit 3.*boom'):
        c.call(['a'], 20)
    assert marks() == ['ran']                         # it may have reached the scope: never run twice


def test_idle_end_never_meets_a_request(worker):
    c, _ = worker(OK, idle_s=0.05)
    for k in range(12):
        assert c.call(['a'], 20)['ok']
        time.sleep(0.05 + (k % 6 - 3) * 0.004)
    wait_for(lambda: not c.alive())


HOLD = '''
s = hold.take() if hold else None
mark('reused' if s else 'opened')
s = s or Scope()
if hold: hold.keep(s)
else: s.close()
emit({'ok': True})
return 0
'''


def test_the_scope_is_released_after_every_command_by_default(worker):
    c, marks = worker(HOLD)
    c.call(['a'], 20), c.call(['b'], 20)
    assert marks() == ['opened', 'closed', 'opened', 'closed'] and c.alive()


def test_hold_keeps_the_scope_until_time_release_or_end(worker):
    c, marks = worker(HOLD, hold_s=0.5)
    c.call(['a'], 20), c.call(['b'], 20)
    assert marks() == ['opened', 'reused']
    wait_for(lambda: marks()[-1] == 'closed')
    assert c.alive()
    c.call(['c'], 20)
    c.release()
    assert marks()[-2:] == ['opened', 'closed'] and c.alive()
    c.call(['d'], 20)
    c.close()
    assert marks()[-2:] == ['opened', 'closed']


def test_the_real_cli_answers_like_the_command_line(tmp_path):
    env = dict(os.environ, OPENM454_NO_USB='1', OPENM454_HOME=str(tmp_path))
    boot = 'import sys; sys.path.insert(0, %r); from openm454.session.worker import worker_main; sys.exit(worker_main())'
    c = WorkerClient([sys.executable, '-X', 'utf8', '-c', boot % PKG_PARENT], env=env)
    try:
        assert c.call(['info'], 30)['error']['code'] == 'NOT_FOUND'
        assert c.call(['capture', '-c', 'A1', '--vdiv', '7km'], 30)['error']['code'] == 'INVALID_ARG'
        with pytest.raises(RuntimeError, match='exit 2'):
            c.call(['capture', '--no-such-option'], 30)
        assert c.call(['info'], 30)['error']['code'] == 'NOT_FOUND' and c.alive()
    finally:
        c.close()


def test_main_gives_a_held_scope_back_only_after_success(monkeypatch):
    from openm454 import cli, scope as S
    from openm454.errors import DscopeError
    log = []

    class T:
        stale, failed = False, None

    class FakeScope:
        fail = False

        def __init__(self, log=None):
            self.dev = None

        def open(self, reload_fpga=False):
            log.append('open')
            self.dev = type('D', (), {'t': T()})()

        def info(self):
            if FakeScope.fail:
                raise DscopeError('DEVICE_ERROR', 'x')
            return {}

        def close(self):
            log.append('close')
    monkeypatch.setattr(S, 'Scope', FakeScope)
    h = Hold(60)
    assert cli.main(['info'], hold=h) == 0 and cli.main(['info'], hold=h) == 0
    assert log == ['open'] and h.scope is not None
    FakeScope.fail = True
    assert cli.main(['info'], hold=h) == 6
    assert log == ['open', 'close'] and h.scope is None
    FakeScope.fail = False
    assert cli.main(['info']) == 0 and log[-2:] == ['open', 'close']
