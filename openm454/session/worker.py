"""A resident CLI process for the MCP server: the process stays, the scope does not.

A cold `openm454 capture` pays for the Python start, the imports and the first USB enumeration (libusb asks every device
on the PC, 5 s when one of them does not answer) before it talks to the scope. The worker pays that once. It runs
cli.main() for every request, so checks, watchdog, messages and exit paths are those of the command line, and it
releases the scope after every command as the command line does. Only with hold_s > 0 (opt-in) does it keep the scope
open for that long after a command; until then DSWave and every other openm454 process get BUSY.

Protocol: JSON lines over private copies of stdin / stdout. Request {"id", "args"} or {"id", "release": true}; answers
{"id", "doc"} for every JSON document the command prints, then {"id", "end": exit code}. fd 0 of the worker is the null
device (a child process that inherits a pipe another thread is reading hangs on Windows) and fd 1 is stderr, so
nothing a command or a library prints can be taken for an answer.
"""
from __future__ import annotations

import collections
import gc
import json
import os
import queue
import subprocess
import sys
import threading
import time

STOP_GRACE_S = 15.0           # after max_wall: time for the command's own watchdog to stop the scope and answer


# --------------------------------------------------------------------------------------------- the worker process
class Hold:
    """The scope kept open between two commands (hold_s > 0). cli.main() takes it and gives it back."""

    def __init__(self, hold_s):
        self.hold_s, self.scope, self.until = float(hold_s), None, 0.0

    def take(self):
        scope, self.scope = self.scope, None
        return scope

    def keep(self, scope):
        self.scope, self.until = scope, time.monotonic() + self.hold_s

    def left(self):
        """Seconds until the held scope must be released; None when none is held."""
        return None if self.scope is None else max(0.0, self.until - time.monotonic())

    def release(self):
        scope = self.take()
        if scope is not None:
            scope.close()


def private_stdio():
    """-> (requests, answers): private text streams on the inherited stdin / stdout, which are then replaced."""
    r, w = os.dup(0), os.dup(1)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return os.fdopen(r, 'r', encoding='utf-8'), os.fdopen(w, 'w', encoding='utf-8', newline='\n')


def serve(requests, answers, hold_s=0.0, main=None):
    """Run the requests until EOF. main: cli.main (tests pass their own)."""
    from . import _sink
    if main is None:
        from ..cli import main
    from .. import transport
    transport.keep_context(True)
    hold = Hold(hold_s) if hold_s > 0 else None
    q = queue.Queue()

    def read():
        try:
            for line in requests:
                q.put(line)
        except (OSError, ValueError):
            pass
        q.put(None)
    threading.Thread(target=read, daemon=True).start()

    def answer(rid, **kw):
        answers.write(json.dumps({'id': rid, **kw}, separators=(',', ':')) + '\n')
        answers.flush()

    try:
        while True:
            try:
                line = q.get(timeout=hold.left() if hold else None)
            except queue.Empty:
                hold.release()
                continue
            if line is None:
                return 0
            req = json.loads(line)
            rid, code = req['id'], 0
            if req.get('release'):
                if hold:
                    hold.release()
            else:
                _sink.put = lambda doc: answer(rid, doc=doc)       # the watchdog thread answers through it too
                try:
                    code = main(list(req['args']), hold=hold)
                except SystemExit as e:                            # argparse: the usage is on stderr
                    code = e.code if isinstance(e.code, int) else 2
                finally:
                    _sink.put = None
            answer(rid, end=code)
            gc.collect()              # figures and captures are reference cycles: free them now, not some calls later
    finally:
        if hold:
            hold.release()
        transport.keep_context(False)


def worker_main(hold_s=0.0):
    requests, answers = private_stdio()
    return serve(requests, answers, hold_s)


# --------------------------------------------------------------------------------------------- the MCP server's side
class WorkerClient:
    """Starts the worker on the first call, ends it after idle_s without one (or on close()).

    The worker never ends by itself between two calls, so a request cannot meet a worker that is just leaving. A command
    is never killed: past max_wall + grace the worker is left to its own watchdog, which stops the scope."""

    def __init__(self, argv, env=None, idle_s=600.0, grace_s=STOP_GRACE_S):
        self.argv, self.env, self.idle_s, self.grace_s = list(argv), env, idle_s, grace_s
        self._lock = threading.Lock()
        self._proc = self._q = self._err = self._timer = None
        self._id = 0

    # ---------------------------------------------------------------- process
    def _start(self):
        kw = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)} if os.name == 'nt' else {}
        p = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=self.env, **kw)
        q, err = queue.Queue(), collections.deque(maxlen=40)

        def pump():
            for line in p.stdout:
                q.put(line)
            q.put(None)

        def drain():                                 # always read: a full pipe would block the command
            for line in p.stderr:
                err.append(line)
        for f in (pump, drain):
            threading.Thread(target=f, daemon=True).start()
        self._proc, self._q, self._err = p, q, err

    def _send(self, **req):
        """-> the request's id. A worker that died since the last call is replaced: it never saw the request."""
        self._id += 1
        data = (json.dumps({'id': self._id, **req}) + '\n').encode()
        for last in (False, True):
            if self._proc is None or self._proc.poll() is not None:
                self._forget()
                self._start()
            try:
                self._proc.stdin.write(data)
                self._proc.stdin.flush()
                return self._id
            except OSError:                          # BrokenPipeError, or EINVAL on Windows
                self._forget()
                if last:
                    raise

    def _forget(self):
        """Close our end: the worker ends when it is idle, or after the command it is still running."""
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass
        return p

    # ---------------------------------------------------------------- calls
    def _answers(self, rid, deadline):
        """The request's documents, until its end line or the worker's death. -> (docs, exit code or None)"""
        docs = []
        while True:
            line = self._q.get(timeout=max(0.0, deadline - time.monotonic()))
            if line is None:
                p = self._forget()
                try:
                    code = p.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    code = None
                return docs, code
            a = json.loads(line)
            if a.get('id') != rid:
                continue
            if 'end' in a:
                return docs, a['end']
            docs.append(a['doc'])

    def call(self, args, max_wall):
        """Run one CLI command -> its last JSON document. TimeoutError: no answer within max_wall + grace_s.
        RuntimeError: the command ended without one."""
        with self._lock:
            self._stop_timer()
            try:
                rid = self._send(args=list(args))
                try:
                    docs, code = self._answers(rid, time.monotonic() + max_wall + self.grace_s)
                except queue.Empty:
                    p = self._forget()
                    raise TimeoutError('process %d keeps the scope until its own watchdog stops it (BUSY until then)'
                                       % p.pid) from None
                docs = [d for d in docs if isinstance(d, dict) and 'ok' in d]
                if not docs:
                    time.sleep(0.05)                 # let the drain thread catch the last lines
                    err = b''.join(self._err).decode('utf-8', 'replace').strip().splitlines()[-3:]
                    raise RuntimeError('ended (exit %s) without a result: %s' % (code, ' | '.join(err)))
                return docs[-1]
            finally:
                self._start_timer()

    def release(self):
        """Make a worker that holds the scope (hold_s > 0) give it up; it stays resident."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._answers(self._send(release=True), time.monotonic() + 5.0)
                except (OSError, queue.Empty):
                    self._forget()

    def alive(self):
        p = self._proc
        return p is not None and p.poll() is None

    # ---------------------------------------------------------------- end
    def _stop_timer(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _start_timer(self):
        if self._proc is None:
            return
        t = threading.Timer(self.idle_s, lambda: self._expire(t))
        t.daemon = True
        self._timer = t
        t.start()

    def _expire(self, timer):
        with self._lock:
            if self._timer is timer:                 # no call since: end it
                self._timer = None
                self._forget()

    def close(self, wait=5.0):
        """End the worker. One that is still running a command finishes (or is stopped by its watchdog) first."""
        if not self._lock.acquire(timeout=1.0):
            return                                   # a call is in progress: the worker sees EOF when we exit
        try:
            self._stop_timer()
            p = self._forget()
        finally:
            self._lock.release()
        if p is not None:
            try:
                p.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                pass
