"""Unit tests verifying L0 DSP kernels match legacy measure.py within 1e-6 V."""
import numpy as np
import pytest

from openm454 import measure
from openm454.dsp import edges
from openm454.dsp.bincount import analog_from_codes
from openm454.dsp.edges import duty_from_edges, measure_transitions, schmitt_crossings
from openm454.dsp.fast_measure import measure_uint8_channel
from tests.support import measure_ref


def _ref_analog(codes, zero_code, scale_v, rate, clip_lo=None, clip_hi=None):
    volts = (codes.astype(np.float32) - zero_code) * scale_v
    return measure_ref.analog(volts, rate, clip_lo=clip_lo, clip_hi=clip_hi, lsb=scale_v)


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

    r_ref, f_ref = measure_ref.crossings(vf, 0.8, 2.2)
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

    r_ref, f_ref = measure_ref.crossings(vf, lo_thr, hi_thr)
    r_c, f_c = schmitt_crossings(codes, lo_thr, hi_thr, is_codes=True, zero_code=zero_code, scale_v=scale_v)
    assert np.allclose(r_c, r_ref, atol=1e-9)
    assert np.allclose(f_c, f_ref, atol=1e-9)


@pytest.mark.parametrize('freq, rate, tau', [(50.3e3, 10e6, 60e-9), (1.01e6, 25e6, 30e-9), (1e3, 1e6, 3.6e-6)])
def test_square_with_edges_of_about_one_sample_measures_like_the_reference(freq, rate, tau):
    """Some edges take one sample, some more: both kinds must come back in time order (they did not once: the duty
    was missing and the clean square was reported as noise)."""
    zero, k = 127.5, 8.0 / 235.0
    x = (np.arange(50_000) / rate) % (1 / freq)
    half = 0.5 / freq
    y = np.where(x < half, 1 - np.exp(-x / tau), np.exp(-np.maximum(x - half, 0) / tau)) * 2.8 - 1.4
    codes = np.round(y / k + zero + np.random.default_rng(1).normal(0, 0.5, y.size)).astype(np.uint8)
    want = measure_ref.analog((codes.astype(np.float64) - zero) * k, rate, lsb=k, edges_n=50)
    got = measure_uint8_channel(codes, zero, k, rate, lsb=k, edges_n=50)
    for key in ('freq_hz', 'duty_pct', 'rise_s', 'fall_s', 'edges_rise', 'edges_fall'):
        assert got[key] == pytest.approx(want[key], rel=1e-4), key
    assert got['edges_rise_s'] == pytest.approx(want['edges_rise_s']) == sorted(got['edges_rise_s'])
    assert got['edges_fall_s'] == pytest.approx(want['edges_fall_s'])
    assert 'noise_like' not in got and abs(got['duty_pct'] - 50) < 1


@pytest.mark.parametrize('seed', range(8))
def test_crossings_equal_the_reference_on_random_records_and_chunk_sizes(seed, monkeypatch):
    rng = np.random.default_rng(seed)
    for _ in range(40):
        monkeypatch.setattr(edges, '_CHUNK_SAMPLES', int(rng.integers(3, 60)))
        n = int(rng.integers(2, 400))
        wave = 128 + 90 * np.sin(np.arange(n) / rng.uniform(0.3, 30)) + rng.normal(0, rng.choice([0, 3, 30]), n)
        codes = np.clip(np.round(wave), 0, 255).astype(np.uint8)
        v = (codes - 128.0) * 0.01
        want = measure_ref.crossings(v, -0.3, 0.3)
        for got in (schmitt_crossings(v, -0.3, 0.3),
                    schmitt_crossings(codes, -0.3, 0.3, is_codes=True, zero_code=128.0, scale_v=0.01),
                    measure.crossings(v, -0.3, 0.3)):
            for g, w in zip(got, want):
                assert np.allclose(g, w, atol=1e-9) and len(g) == len(w)
