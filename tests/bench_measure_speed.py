"""Benchmark and equivalence gate for fast uint8 DSP measurement (REQ-MEAS-001)."""
import argparse
import sys
import time

import numpy as np

from openm454.capture import Capture
from openm454.dsp.fast_measure import measure_float_channel, measure_uint8_channel


def _check_parity() -> float:
    zero_code, vdiv = 128.0, 1.0
    scale_v = vdiv * 8.0 / 235.0
    n = 200_000
    t = np.arange(n) / 10e6
    v = np.where((t * 1000.0) % 1.0 < 0.25, 3.0, 0.0)
    codes = np.clip(np.round(v / scale_v + zero_code), 0, 255).astype(np.uint8)
    vf = (codes.astype(np.float64) - zero_code) * scale_v
    ref = measure_float_channel(vf, 10e6, lsb=scale_v)
    fast = measure_uint8_channel(codes, zero_code, scale_v, 10e6, lsb=scale_v)
    max_drift = max(
        abs(fast[k] - ref[k])
        for k in ("vmin_v", "vmax_v", "vpp_v", "vmean_v", "vrms_v", "vac_rms_v", "vtop_v", "vbase_v", "vamp_v")
    )
    assert max_drift <= 1e-6, f"voltage drift {max_drift} > 1e-6 V"
    assert abs(fast["freq_hz"] - ref["freq_hz"]) < 1e-3
    assert abs(fast["duty_pct"] - ref["duty_pct"]) < 1e-3

    # Verify Capture._measure() uses the fast uint8 path end-to-end
    cap = Capture(
        {
            "channels": {"A0": {"zero_code": zero_code, "volts_per_code": scale_v, "probe": 1.0}},
            "analog_rate_hz": 10e6,
            "t0_analog_s": 0.0,
        },
        analog={"A0": codes},
    )
    cm = cap.measure("A0")
    assert abs(cm["vmean_v"] - ref["vmean_v"]) <= 1e-6
    return max_drift


def _bench_10m_50k(max_ms: float) -> float:
    t = np.arange(10_000_000, dtype=np.uint32)
    codes = np.where((t % 200) < 100, 200, 56).astype(np.uint8)
    scale_v = 8.0 / 235.0
    t0 = time.perf_counter()
    res = measure_uint8_channel(codes, 128.0, scale_v, 100e6, lsb=scale_v)
    ms = (time.perf_counter() - t0) * 1000.0
    assert res["edges_rise"] == 49999 and abs(res["duty_pct"] - 50.0) < 0.05
    assert ms <= max_ms, f"10M/50k-edge took {ms:.2f} ms > {max_ms:.2f} ms"
    return ms


def _bench_samples(n_samples: int, max_ms: float) -> float:
    t = np.arange(n_samples, dtype=np.uint32)
    codes = np.where((t % 100_000) < 50_000, 200, 56).astype(np.uint8)
    scale_v = 8.0 / 235.0
    t0 = time.perf_counter()
    res = measure_uint8_channel(codes, 128.0, scale_v, 100e6, lsb=scale_v)
    ms = (time.perf_counter() - t0) * 1000.0
    assert res["samples"] == n_samples and abs(res["duty_pct"] - 50.0) < 0.05
    assert ms <= max_ms, f"{n_samples}-sample measure took {ms:.2f} ms > {max_ms:.2f} ms"
    return ms


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark fast uint8 analog measurement.")
    ap.add_argument("--samples", type=int, default=100_000_000)
    ap.add_argument("--max-ms", type=float, default=500.0)
    ap.add_argument("--max-50k-ms", type=float, default=150.0)
    args = ap.parse_args()

    drift = _check_parity()
    ms_50k = _bench_10m_50k(args.max_50k_ms)
    ms_n = _bench_samples(args.samples, args.max_ms)
    print(f"PARITY_OK max_drift_v={drift:.2e} ms_10m_50k={ms_50k:.2f} ms_{args.samples}={ms_n:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
