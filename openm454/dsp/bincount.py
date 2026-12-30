"""256-bin uint8 ADC histogram statistics and IEEE 181 state-level estimation.

Zero internal dependencies. Avoids materializing float32/float64 sample arrays
for 8-bit oscilloscope captures (eliminating ~1.2 GB transient RAM at 100M samples).
"""
from __future__ import annotations

import math

import numpy as np


def _lut(zero_code: float, scale_v: float) -> np.ndarray:
    """256-entry voltage lookup table for uint8 ADC codes 0..255."""
    return (np.arange(256, dtype=np.float64) - float(zero_code)) * float(scale_v)


def code_histogram(codes) -> np.ndarray:
    """Return exact 256-bin integer occupancy counts for a uint8 code array."""
    arr = np.asarray(codes, dtype=np.uint8)
    return np.bincount(arr.ravel(), minlength=256)


def code_moments(
    hist: np.ndarray,
    zero_code: float,
    scale_v: float,
    clip_lo: float | None = None,
    clip_hi: float | None = None,
) -> dict:
    """Compute vmin, vmax, vpp, vmean, vrms, vac_rms, and clip flags from a 256-bin histogram."""
    n = int(hist.sum())
    if n == 0:
        return {"samples": 0}
    lut = _lut(zero_code, scale_v)
    nz = np.flatnonzero(hist)
    active_v = lut[nz]
    vmin = float(active_v.min())
    vmax = float(active_v.max())
    vmean = float(np.dot(hist, lut) / n)
    diff = lut - vmean
    var = max(0.0, float(np.dot(hist, diff * diff) / n))
    vrms = math.sqrt(max(0.0, float(np.dot(hist, lut * lut) / n)))
    vac_rms = math.sqrt(var)
    out = {
        "samples": n,
        "vmin": vmin,
        "vmax": vmax,
        "vpp": vmax - vmin,
        "vmean": vmean,
        "vrms": vrms,
        "vac_rms": vac_rms,
    }
    if clip_lo is not None:
        out["clip_lo"] = bool(float(hist[lut <= clip_lo].sum()) / n > 0.001)
    if clip_hi is not None:
        out["clip_hi"] = bool(float(hist[lut >= clip_hi].sum()) / n > 0.001)
    return out


def _hist_mode_level(hist: np.ndarray, lut: np.ndarray, lo: float, hi: float) -> float | None:
    """Weighted 64-bin histogram mode matching measure._mode_level without scanning full arrays."""
    mask = (hist > 0) & (lut >= lo) & (lut <= hi)
    if not mask.any():
        return None
    sel_v = lut[mask]
    sel_w = hist[mask]
    nb = 64
    h, e = np.histogram(sel_v, bins=nb, range=(lo, hi) if hi > lo else None, weights=sel_w)
    k = int(np.argmax(h))
    inb = (sel_v >= e[k]) & (sel_v <= e[k + 1])
    w_in = int(sel_w[inb].sum())
    if w_in > 0:
        return float(np.dot(sel_w[inb], sel_v[inb]) / w_in)
    return float((e[k] + e[k + 1]) / 2.0)


def code_mode_levels(hist: np.ndarray, zero_code: float, scale_v: float, vmin: float, vmax: float) -> tuple[float, float]:
    """Return IEEE 181 (vtop, vbase) state levels from 256-bin occupancy counts."""
    lut = _lut(zero_code, scale_v)
    midr = (vmin + vmax) / 2.0
    vtop = _hist_mode_level(hist, lut, midr, vmax)
    vbase = _hist_mode_level(hist, lut, vmin, midr)
    if vtop is None or vbase is None or vtop - vbase < 1e-9:
        return vmax, vmin
    return vtop, vbase


def analog_from_codes(
    codes,
    zero_code: float,
    scale_v: float,
    clip_lo: float | None = None,
    clip_hi: float | None = None,
) -> dict:
    """Compute scalar waveform moments, clip flags, and IEEE 181 state levels from uint8 codes."""
    hist = code_histogram(codes)
    moments = code_moments(hist, zero_code, scale_v, clip_lo=clip_lo, clip_hi=clip_hi)
    if moments["samples"] == 0:
        return moments
    vtop, vbase = code_mode_levels(hist, zero_code, scale_v, moments["vmin"], moments["vmax"])
    moments["vtop"] = vtop
    moments["vbase"] = vbase
    moments["vamp"] = vtop - vbase
    return moments
