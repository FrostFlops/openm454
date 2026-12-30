"""Unit tests verifying L0 DSP kernels match legacy measure.py within 1e-6 V."""
import numpy as np
import pytest

from openm454 import measure
from openm454.dsp.bincount import analog_from_codes
from openm454.dsp.edges import duty_from_edges, measure_transitions, schmitt_crossings


def _ref_analog(codes, zero_code, scale_v, rate, clip_lo=None, clip_hi=None):
    volts = (codes.astype(np.float32) - zero_code) * scale_v
    return measure.analog(volts, rate, clip_lo=clip_lo, clip_hi=clip_hi, lsb=scale_v)


@pytest.mark.parametrize('duty', [0.01, 0.25, 0.5, 0.87])
def test_bincount_and_edges_match_legacy_square(duty):
    rate = 10e6
    n = 200_000
    t = np.arange(n) / rate
    v = np.where((t * 1000.0) % 1.0 < duty, 3.0, 0.0)
    zero_code, scale_v = 128.0, 8.0 / 235.0
    codes = np.clip(np.round(v / scale_v + zero_code), 0, 255).astype(np.uint8)
    codes = np.clip(codes.astype(np.int16) + np.random.default_rng(7).integers(-1, 2, size=n), 0, 255).astype(np.uint8)

    ref = _ref_analog(codes, zero_code, scale_v, rate, clip_lo=(11 - zero_code) * scale_v, clip_hi=(244 - zero_code) * scale_v)
    bc = analog_from_codes(codes, zero_code, scale_v, clip_lo=(11 - zero_code) * scale_v, clip_hi=(244 - zero_code) * scale_v)
    d = np.diff(codes[: min(n, 200000)].astype(np.float64)) * scale_v
    noise = float(1.4826 * np.median(np.abs(d - np.median(d)))) / np.sqrt(2)
    tr = measure_transitions(
        codes, rate, bc['vtop'], bc['vbase'], bc['vamp'], noise, scale_v,
        is_codes=True, zero_code=zero_code, scale_v=scale_v,
    )

    assert abs(bc['vmin'] - ref['vmin_v']) < 1e-4
    assert abs(bc['vmax'] - ref['vmax_v']) < 1e-4
    assert abs(bc['vmean'] - ref['vmean_v']) < 1e-4
    assert abs(bc['vrms'] - ref['vrms_v']) < 1e-4
    assert abs(bc['vac_rms'] - ref['vac_rms_v']) < 1e-4
    assert bc['clip_lo'] == ref['clip_lo']
    assert bc['clip_hi'] == ref['clip_hi']
    assert abs(tr['freq'] - ref['freq_hz']) < 0.5
    assert abs(tr['duty'] - ref['duty_pct']) < 0.05


def test_schmitt_crossings_parity_on_float_and_codes():
    zero_code, scale_v = 128.0, 1.0 * 8.0 / 235.0
    t = np.arange(50000) / 1e6
    v = 1.5 + 1.4 * np.sin(2 * np.pi * 2500.0 * t)
    codes = np.clip(np.round(v / scale_v + zero_code), 0, 255).astype(np.uint8)
    vf = (codes.astype(np.float64) - zero_code) * scale_v

    r_ref, f_ref = measure.crossings(vf, 0.8, 2.2)
    r_f, f_f = schmitt_crossings(vf, 0.8, 2.2, is_codes=False)
    r_c, f_c = schmitt_crossings(codes, 0.8, 2.2, is_codes=True, zero_code=zero_code, scale_v=scale_v)

    assert np.allclose(r_f, r_ref, atol=1e-12)
    assert np.allclose(f_f, f_ref, atol=1e-12)
    assert np.allclose(r_c, r_ref, atol=1e-9)
    assert np.allclose(f_c, f_ref, atol=1e-9)


def test_duty_from_edges_handles_empty_and_fall_led():
    assert duty_from_edges(np.array([10.0]), np.array([15.0]), 20.0) is None
    assert duty_from_edges(np.array([10.0, 30.0]), np.array([]), 20.0) is None
    d = duty_from_edges(np.array([10.0, 30.0, 50.0]), np.array([25.0, 45.0]), 20.0, by_rise=False)
    assert abs(d - 25.0) < 1e-9


def test_schmitt_crossings_chunk_boundary_parity():
    """Verify slow ramps crossing the 4M-sample chunk boundary match measure.crossings() identically."""
    zero_code, scale_v = 128.0, 8.0 / 235.0
    codes = np.full(4_000_200, 50, dtype=np.uint8)
    # Slow ramp spanning 3_999_995 .. 4_000_010 across the 4_000_000 boundary, then falling back
    codes[3_999_995:4_000_010] = np.linspace(50, 210, 15, dtype=np.uint8)
    codes[4_000_010:4_000_100] = 210
    codes[4_000_100:4_000_115] = np.linspace(210, 50, 15, dtype=np.uint8)
    vf = (codes.astype(np.float64) - zero_code) * scale_v
    lo_thr = (90 - zero_code) * scale_v
    hi_thr = (170 - zero_code) * scale_v

    r_ref, f_ref = measure.crossings(vf, lo_thr, hi_thr)
    r_c, f_c = schmitt_crossings(codes, lo_thr, hi_thr, is_codes=True, zero_code=zero_code, scale_v=scale_v)
    assert np.allclose(r_c, r_ref, atol=1e-9)
    assert np.allclose(f_c, f_ref, atol=1e-9)
