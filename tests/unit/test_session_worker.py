"""Unit tests for L2 idle-timeout session worker and WorkerClient (no hardware)."""
import io
import sys
import textwrap

from openm454.errors import DscopeError
from openm454.session.worker import (
    WorkerClient,
    execute_request,
    lease_expired,
    run_worker_loop,
    shutdown_on_idle,
)


class _FakeScope:
    opens = 0
    closes = 0

    def __init__(self):
        self.closed = False
        self.dev = None

    def open(self):
        _FakeScope.opens += 1
        return self

    def close(self):
        if not self.closed:
            self.closed = True
            _FakeScope.closes += 1


def test_lease_expired_and_warm_reuse():
    _FakeScope.opens = _FakeScope.closes = 0
    t = [10.0]
    state = {}
    assert not lease_expired(None, 100.0, 5.0)
    assert not lease_expired(10.0, 14.9, 5.0)
    assert lease_expired(10.0, 15.0, 5.0)

    def handler(scope, args):
        return {'ok': True, 'args': args, 'opens': scope.opens}

    for i in range(10):
        t[0] += 0.1
        res = execute_request(state, _FakeScope, handler, ['cap', str(i)], idle_s=5.0, now_fn=lambda: t[0])
        assert res['ok'] is True
    assert _FakeScope.opens == 1 and _FakeScope.closes == 0

    # Advance clock past idle lease -> closes old session and opens a fresh one
    t[0] += 6.0
    res2 = execute_request(state, _FakeScope, handler, ['cap', 'after'], idle_s=5.0, now_fn=lambda: t[0])
    assert res2['ok'] is True
    assert _FakeScope.opens == 2 and _FakeScope.closes == 1
    assert shutdown_on_idle(state) is True
    assert _FakeScope.closes == 2
    assert shutdown_on_idle(state) is False


def test_fatal_error_tears_down_warm_session():
    _FakeScope.opens = _FakeScope.closes = 0
    state = {}

    def failing_handler(_scope, _args):
        raise DscopeError('DEVICE_ERROR', 'head transfer ended with status ERROR')

    res = execute_request(state, _FakeScope, failing_handler, ['capture'], idle_s=5.0)
    assert res['ok'] is False and res['error']['code'] == 'DEVICE_ERROR'
    assert state.get('scope') is None
    assert state.get('recover_next') is True
    assert _FakeScope.closes == 1


def test_run_worker_loop_in_memory():
    _FakeScope.opens = _FakeScope.closes = 0
    stdin = io.StringIO('{"args":["info"]}\n{"args":["capture"]}\n{"cmd":"__release__"}\n')
    stdout = io.StringIO()
    rc = run_worker_loop(
        _FakeScope,
        lambda sc, args: {'ok': True, 'cmd': args[0], 'opens': sc.opens},
        idle_s=5.0,
        stdin=stdin,
        stdout=stdout,
    )
    assert rc == 0
    lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
    assert len(lines) == 3
    assert _FakeScope.opens == 1 and _FakeScope.closes == 1


def test_worker_client_subprocess_reuse_and_idle_exit(tmp_path):
    script = tmp_path / 'worker_echo.py'
    script.write_text(textwrap.dedent("""
        import os
        from openm454.session.worker import run_worker_loop

        class FakeSc:
            opens = 0
            def open(self):
                FakeSc.opens += 1
                return self
            def close(self):
                pass

        run_worker_loop(
            FakeSc,
            lambda sc, args: {'ok': True, 'pid': os.getpid(), 'opens': sc.opens, 'args': args},
            idle_s=0.3,
        )
    """))
    client = WorkerClient([sys.executable, str(script)], idle_s=0.3)
    r1 = client.call(['a'], max_wall=5.0)
    r2 = client.call(['b'], max_wall=5.0)
    assert r1['pid'] == r2['pid'] and r1['opens'] == 1 and r2['opens'] == 1
    assert client.is_alive()
    # Wait for subprocess idle exit without blind sleep using Popen.wait
    assert client._proc is not None
    rc = client._proc.wait(timeout=3.0)
    assert rc == 0
    assert not client.is_alive()
    # Next call transparently respawns a fresh worker
    r3 = client.call(['c'], max_wall=5.0)
    assert r3['opens'] == 1
    client.release()
    assert not client.is_alive()
