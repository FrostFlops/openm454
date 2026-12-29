"""Live hardware benchmark for warm idle-timeout WorkerClient session latency (REQ-SESS-001)."""
import argparse
import os
import statistics
import sys
import time

from openm454 import Scope, timing
from openm454.session.worker import WorkerClient

_WORKER_CODE = """
import os, sys
from openm454 import Scope, cli
from openm454.scope import settings_from_args
from openm454.session.worker import run_worker_loop
from openm454.units import si

def handler(scope, args):
    ap = cli.build_parser()
    ns = ap.parse_args(args)
    if ns.cmd == 'awg':
        if ns.awg_cmd == 'set':
            st = scope.awg_set(ns.wave, si(ns.freq, 'Hz'), si(ns.high, 'V'),
                               si(ns.low, 'V'), si(ns.duty, None, 'duty'), float(ns.phase), cal=ns.cal)
            return {'ok': True, 'cmd': 'awg', 'awg': st}
        if ns.awg_cmd == 'off':
            return {'ok': True, 'cmd': 'awg', 'awg': scope.awg_off()}
    if ns.cmd == 'capture':
        st = settings_from_args(ns)
        cap = scope.capture(st)
        m = cap.measure(st.analog[0])
        return {
            'ok': True,
            'cmd': 'capture',
            'acq': cap.meta['acq'],
            'analog': {st.analog[0]: m},
        }
    return {'ok': False, 'error': {'code': 'INVALID_ARG', 'message': 'unsupported'}}

idle_s = float(os.environ.get('OPENM454_WORKER_IDLE_S', '15.0'))
run_worker_loop(Scope, handler, idle_s=idle_s)
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark warm worker session capture latency on live M454.")
    ap.add_argument("--captures", type=int, default=10)
    ap.add_argument("--max-p50-ms", type=float, default=60.0)
    ap.add_argument("--idle-s", type=float, default=0.6)
    args = ap.parse_args()

    floor_timing = "gap=0.005,quiet=0.005,setup=0.002,submit=0.005"
    timing.activate(floor_timing)
    env = dict(os.environ, OPENM454_TIMING=floor_timing, OPENM454_WORKER_IDLE_S=str(args.idle_s))
    client = WorkerClient([sys.executable, "-X", "utf8", "-c", _WORKER_CODE], env=env, idle_s=args.idle_s)
    latencies_ms: list[float] = []
    try:
        # Program declared awg_to_a0 1 kHz 0..3 V square
        r_awg = client.call(["awg", "set", "--wave", "square", "--freq", "1k", "--low", "0V", "--high", "3V"], max_wall=15.0)
        assert r_awg["ok"], f"awg set failed: {r_awg}"
        # Warm-up capture pays ANALOG_WAKE_SETTLE (150 ms) once per session
        warm_cmd = [
            "capture", "-c", "A0", "--vdiv", "1V", "--offset", "1.5V",
            "--rate", "10M", "--duration", "3ms", "--no-plot", "--no-save",
        ]
        r0 = client.call(warm_cmd, max_wall=15.0)
        assert r0["ok"] and r0["acq"]["complete"], f"warmup capture failed: {r0}"

        # Benchmark N consecutive warm captures (1 ms window at 10 MSa/s)
        bench_cmd = [
            "capture", "-c", "A0", "--vdiv", "1V", "--offset", "1.5V",
            "--rate", "10M", "--duration", "1ms", "--no-plot", "--no-save",
        ]
        for _ in range(args.captures):
            t0 = time.perf_counter()
            r = client.call(bench_cmd, max_wall=15.0)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            assert r["ok"] and r["acq"]["complete"], f"capture failed: {r}"
            a0 = r["analog"]["A0"]
            assert 2.5 <= a0["vpp_v"] <= 3.5, f"unexpected A0 Vpp: {a0}"
            latencies_ms.append(dt_ms)

        # Verify a 3 ms measurement capture reads 1 kHz / 50% duty cleanly
        r_meas = client.call(warm_cmd, max_wall=15.0)
        a0m = r_meas["analog"]["A0"]
        assert 980.0 <= a0m["freq_hz"] <= 1020.0, f"unexpected A0 freq: {a0m}"
        assert 48.0 <= a0m["duty_pct"] <= 52.0, f"unexpected A0 duty: {a0m}"

        # Turn AWG back off cleanly before verifying idle auto-release
        r_off = client.call(["awg", "off"], max_wall=15.0)
        assert r_off["ok"]

        # Verify worker automatically exits & releases USB lock after idle_s
        assert client._proc is not None
        rc = client._proc.wait(timeout=args.idle_s + 3.0)
        assert rc == 0, f"worker did not exit cleanly on idle timeout (rc={rc})"
        # Confirm lock was genuinely released by opening Scope directly
        sc = Scope()
        sc.open()
        sc.close()
    finally:
        try:
            if client.is_alive():
                client.call(["awg", "off"], max_wall=5.0)
        except (OSError, RuntimeError, TimeoutError):
            pass
        client.release()
        timing.reset()

    p50 = statistics.median(latencies_ms)
    p95 = max(latencies_ms)
    print(f"SESSION_BENCH_OK captures={len(latencies_ms)} p50_ms={p50:.2f} max_ms={p95:.2f}")
    assert p50 <= args.max_p50_ms, f"warm p50 {p50:.2f} ms > {args.max_p50_ms:.2f} ms"
    return 0


if __name__ == "__main__":
    sys.exit(main())
