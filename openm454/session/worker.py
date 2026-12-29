"""Idle-timeout warm session worker and JSON-lines IPC client (L2).

Strict dependency layering: depends only on L1 (usb.recovery, dsp.fast_measure)
and receives concrete Scope/CLI handlers via dependency injection from L3.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from ..dsp.fast_measure import measure_uint8_channel
from ..errors import DscopeError
from ..usb.recovery import classify_ep86_fault, run_recovery_plan

_FATAL_CODES = frozenset({"DEVICE_ERROR", "USB_ERROR", "TIMEOUT_WATCHDOG", "BUSY", "PROTOCOL_ERROR"})


def lease_expired(last_ts: float | None, now_ts: float, idle_s: float) -> bool:
    """Return True when the warm session has been idle for at least `idle_s` seconds."""
    if last_ts is None or idle_s < 0:
        return False
    return (now_ts - last_ts) >= idle_s


def open_fast_session(scope_factory, *, recover_ep86: bool = False):
    """Open a fresh Scope-shaped session, optionally running L2 clearHalt recovery."""
    scope = scope_factory()
    scope.open()
    if recover_ep86 and getattr(scope, "dev", None) is not None:
        run_recovery_plan(scope.dev.t, reload_fpga=False, clear_halt=True, usb_reset=False)
    return scope


def shutdown_on_idle(session_state: dict[str, Any]) -> bool:
    """Close and clear the warm session if currently open."""
    scope = session_state.pop("scope", None)
    session_state["last_ts"] = None
    if scope is None:
        return False
    try:
        scope.close()
    except (DscopeError, OSError, RuntimeError):
        pass
    return True


def summarize_uint8_fast(codes, zero_code: float, scale_v: float, rate: float) -> dict[str, Any]:
    """Quick L1 uint8 channel summary helper exported for worker callers."""
    return measure_uint8_channel(codes, zero_code, scale_v, rate, lsb=scale_v)


def execute_request(
    session_state: dict[str, Any],
    scope_factory,
    handler,
    args: list[str],
    *,
    idle_s: float = 15.0,
    now_fn=time.monotonic,
) -> dict[str, Any]:
    """Execute one request against a warm session, reopening if missing or lease-expired."""
    now = now_fn()
    if session_state.get("scope") is not None and lease_expired(session_state.get("last_ts"), now, idle_s):
        shutdown_on_idle(session_state)

    recover_flag = bool(session_state.pop("recover_next", False))
    try:
        if session_state.get("scope") is None:
            session_state["scope"] = open_fast_session(scope_factory, recover_ep86=recover_flag)
        scope = session_state["scope"]
        doc = handler(scope, list(args))
    except DscopeError as e:
        if classify_ep86_fault(e.message) == "ep86_halt":
            session_state["recover_next"] = True
        shutdown_on_idle(session_state)
        return {"ok": False, "cmd": args[0] if args else "", "error": e.to_dict()}

    session_state["last_ts"] = now_fn()
    if isinstance(doc, dict) and not doc.get("ok", True):
        err = doc.get("error") or {}
        if err.get("code") in _FATAL_CODES:
            if classify_ep86_fault(err.get("message")) == "ep86_halt":
                session_state["recover_next"] = True
            shutdown_on_idle(session_state)
    return doc


def run_worker_loop(
    scope_factory,
    handler,
    *,
    idle_s: float = 15.0,
    stdin=None,
    stdout=None,
) -> int:
    """Serve JSON-line requests from `stdin` on a warm session until EOF, release, or idle timeout."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    req_q: queue.Queue[str | None] = queue.Queue()
    state: dict[str, Any] = {"scope": None, "last_ts": None}

    def _reader() -> None:
        try:
            for line in in_stream:
                req_q.put(line)
        finally:
            req_q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    try:
        while True:
            timeout = idle_s if (state.get("scope") is not None and idle_s > 0) else None
            try:
                raw = req_q.get(timeout=timeout)
            except queue.Empty:
                shutdown_on_idle(state)
                break
            if raw is None:
                break
            text = raw.strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except ValueError as e:
                doc = {"ok": False, "error": {"code": "INTERNAL", "message": f"bad worker json: {e}"}}
                out_stream.write(json.dumps(doc) + "\n")
                out_stream.flush()
                continue
            if msg.get("cmd") == "__release__":
                shutdown_on_idle(state)
                out_stream.write(json.dumps({"ok": True, "released": True}) + "\n")
                out_stream.flush()
                break
            args = msg.get("args") or []
            doc = execute_request(state, scope_factory, handler, args, idle_s=idle_s)
            out_stream.write(json.dumps(doc) + "\n")
            out_stream.flush()
    finally:
        shutdown_on_idle(state)
    return 0


class WorkerClient:
    """Subprocess client keeping a warm session worker alive until idle timeout or explicit release."""

    def __init__(
        self,
        cmd_argv: list[str],
        *,
        env: dict[str, str] | None = None,
        idle_s: float = 15.0,
    ) -> None:
        self.cmd_argv = list(cmd_argv)
        self.env = dict(os.environ if env is None else env)
        self.idle_s = idle_s
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._line_q: queue.Queue[str | None] | None = None
        self._reader_thread: threading.Thread | None = None

    def _ensure_proc(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        kw: dict[str, Any] = {}
        if os.name == "nt":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            self.cmd_argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=self.env,
            **kw,
        )
        q: queue.Queue[str | None] = queue.Queue()

        def _pump() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    q.put(line)
            finally:
                q.put(None)

        t = threading.Thread(target=_pump, daemon=True)
        t.start()
        self._proc = proc
        self._line_q = q
        self._reader_thread = t
        return proc

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def call(self, args: list[str], max_wall: float) -> dict[str, Any]:
        """Send one command to the warm worker subprocess and return its JSON response."""
        with self._lock:
            proc = self._ensure_proc()
            assert proc.stdin is not None and self._line_q is not None
            payload = json.dumps({"args": list(args), "max_wall": max_wall}) + "\n"
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except BrokenPipeError:
                self._cleanup_proc_locked(kill=False)
                proc = self._ensure_proc()
                assert proc.stdin is not None and self._line_q is not None
                proc.stdin.write(payload)
                proc.stdin.flush()
            try:
                line = self._line_q.get(timeout=max_wall)
            except queue.Empty as exc:
                self._cleanup_proc_locked(kill=True)
                raise TimeoutError(f"worker command {args[0] if args else ''} timed out after {max_wall} s") from exc
            if line is None:
                rc = proc.wait(timeout=2.0)
                err = proc.stderr.read() if proc.stderr is not None else ""
                self._cleanup_proc_locked(kill=False)
                raise RuntimeError(f"worker exited (code {rc}) without a result: {err.strip()[-300:]}")
            return json.loads(line)

    def release(self, timeout_s: float = 2.0) -> None:
        """Ask the worker to release the scope and exit cleanly."""
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._cleanup_proc_locked(kill=False)
                return
            assert self._proc.stdin is not None and self._line_q is not None
            try:
                self._proc.stdin.write(json.dumps({"cmd": "__release__"}) + "\n")
                self._proc.stdin.flush()
                self._line_q.get(timeout=timeout_s)
            except (BrokenPipeError, OSError, queue.Empty):
                pass
            self._cleanup_proc_locked(kill=False, wait_s=timeout_s)

    def _cleanup_proc_locked(self, *, kill: bool, wait_s: float = 1.0) -> None:
        proc, self._proc = self._proc, None
        self._line_q = None
        self._reader_thread = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if kill and proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1.0)
