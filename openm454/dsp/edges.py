"""Vectorized Schmitt crossings and O(E log E) edge-pairing transition kernels.

Zero internal dependencies.
"""
from __future__ import annotations

import numpy as np


def _interp_crossings(hits: np.ndarray, a: np.ndarray, b: np.ndarray, v_vals, mid: float) -> np.ndarray:
    """Locate the first midpoint crossing inside each (a[k], b[k]] interval and linearly interpolate."""
    if a.size == 0:
        return np.array([], dtype=np.float64)
    if hits.size == 0:
        j = b.copy()
    else:
        pos_idx = np.searchsorted(hits, a, side="right")
        valid = pos_idx < hits.size
        j = np.where(valid, hits[np.minimum(pos_idx, hits.size - 1)], b)
        j = np.where(j <= b, j, b)
    jm1 = np.maximum(j - 1, 0)
    vj = v_vals(j)
    vjm1 = v_vals(jm1)
    dv = vj - vjm1
    safe = np.where((j > 0) & (dv != 0.0), dv, 1.0)
    frac = np.clip((mid - vjm1) / safe, 0.0, 1.0)
    return np.where((j > 0) & (dv != 0.0), (j - 1) + frac, j.astype(np.float64))


def schmitt_crossings(
    v: np.ndarray,
    lo_thr: float,
    hi_thr: float,
    *,
    is_codes: bool = False,
    zero_code: float = 0.0,
    scale_v: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized Schmitt-trigger crossing detector matching measure.crossings()."""
    mid = (lo_thr + hi_thr) / 2.0
    if is_codes:
        lut = (np.arange(256, dtype=np.float64) - float(zero_code)) * float(scale_v)
        dec_lut = np.where(lut >= hi_thr, 1, np.where(lut <= lo_thr, -1, 0)).astype(np.int8)
        dec = dec_lut[v]
        idx = np.flatnonzero(dec)
        if idx.size < 2:
            return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
        d = dec[idx]
        ch = np.flatnonzero(np.diff(d))
        if ch.size == 0:
            return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
        a = idx[ch]
        b = idx[ch + 1]
        rising = d[ch + 1] > 0

        ge_mid = (lut >= mid)[v]
        le_mid = (lut <= mid)[v]
        up_hits = np.flatnonzero((~ge_mid[:-1]) & ge_mid[1:]) + 1
        dn_hits = np.flatnonzero((~le_mid[:-1]) & le_mid[1:]) + 1
        val_fn = lambda i: lut[v[i]]
        rises = _interp_crossings(up_hits, a[rising], b[rising], val_fn, mid)
        falls = _interp_crossings(dn_hits, a[~rising], b[~rising], val_fn, mid)
        return rises, falls

    arr = np.asarray(v, dtype=np.float64)
    dec = np.where(arr >= hi_thr, 1, np.where(arr <= lo_thr, -1, 0)).astype(np.int8)
    idx = np.flatnonzero(dec)
    if idx.size < 2:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
    d = dec[idx]
    ch = np.flatnonzero(np.diff(d))
    if ch.size == 0:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
    a = idx[ch]
    b = idx[ch + 1]
    rising = d[ch + 1] > 0
    up_hits = np.flatnonzero((arr[:-1] < mid) & (arr[1:] >= mid)) + 1
    dn_hits = np.flatnonzero((arr[:-1] > mid) & (arr[1:] <= mid)) + 1
    val_fn = lambda i: arr[i]
    rises = _interp_crossings(up_hits, a[rising], b[rising], val_fn, mid)
    falls = _interp_crossings(dn_hits, a[~rising], b[~rising], val_fn, mid)
    return rises, falls


def duty_from_edges(ref: np.ndarray, other: np.ndarray, period_samples: float, by_rise: bool = True) -> float | None:
    """Compute duty cycle (%) in O(E log E) via searchsorted edge interval matching."""
    if len(ref) < 2 or len(other) == 0 or period_samples <= 0:
        return None
    idx = np.searchsorted(other, ref[:-1], side="right")
    valid = idx < other.size
    if not valid.any():
        return None
    idx_v = idx[valid]
    ref_lo = ref[:-1][valid]
    ref_hi = ref[1:][valid]
    within = other[idx_v] < ref_hi
    if not within.any():
        return None
    spans = other[idx_v[within]] - ref_lo[within]
    frac = float(np.mean(spans)) / period_samples * 100.0
    return frac if by_rise else 100.0 - frac


def _fit_period(ref: np.ndarray) -> float:
    """Least-squares line slope through reference edge positions (samples/period)."""
    if len(ref) < 3:
        return float(ref[-1] - ref[0]) / max(len(ref) - 1, 1)
    k = np.arange(len(ref), dtype=np.float64)
    return float(np.polyfit(k, np.asarray(ref, dtype=np.float64), 1)[0])


def _transition_time(
    v: np.ndarray,
    edges: np.ndarray,
    lo: float,
    hi: float,
    rate: float,
    rising: bool,
    *,
    is_codes: bool = False,
    zero_code: float = 0.0,
    scale_v: float = 1.0,
) -> float | None:
    """Median 10-90% transition time around each edge (up to 200 edges)."""
    if len(edges) == 0:
        return None
    p10, p90 = lo + 0.1 * (hi - lo), lo + 0.9 * (hi - lo)
    out = []
    win = int(max(4, min(len(v) // max(len(edges) * 2, 1), 100000)))
    for e in edges[:200]:
        ei = int(e)
        a, b = max(0, ei - win), min(len(v), ei + win)
        seg = v[a:b]
        if is_codes:
            seg = (seg.astype(np.float64) - float(zero_code)) * float(scale_v)
        c = ei - a
        if rising:
            pre = np.nonzero(seg[: c + 1] <= p10)[0]
            post = np.nonzero(seg[c:] >= p90)[0]
        else:
            pre = np.nonzero(seg[: c + 1] >= p90)[0]
            post = np.nonzero(seg[c:] <= p10)[0]
        if pre.size and post.size:
            out.append((c + post[0]) - pre[-1])
    return float(np.median(out)) / rate if out else None


def measure_transitions(
    v: np.ndarray,
    rate: float,
    vtop: float,
    vbase: float,
    vamp: float,
    noise: float,
    lsb: float,
    *,
    is_codes: bool = False,
    zero_code: float = 0.0,
    scale_v: float = 1.0,
) -> dict:
    """Detect Schmitt edges and compute period, frequency, duty cycle, and rise/fall times."""
    hyst = max(0.2 * vamp, 4.0 * noise, 2.5 * lsb)
    freq = period = duty = freq_res = None
    noise_like = False
    period_irregular = False
    rises = np.array([], dtype=np.float64)
    falls = np.array([], dtype=np.float64)
    if vamp > max(4.0 * noise, 3.0 * lsb) and vamp > 0.0:
        mid = (vtop + vbase) / 2.0
        rises, falls = schmitt_crossings(
            v,
            mid - hyst / 2.0,
            mid + hyst / 2.0,
            is_codes=is_codes,
            zero_code=zero_code,
            scale_v=scale_v,
        )
        by_rise = len(rises) >= 2 or len(falls) < 2
        ref, other = (rises, falls) if by_rise else (falls, rises)
        iv = np.diff(ref) if len(ref) >= 2 else np.array([], dtype=np.float64)
        if len(iv) >= 8 and np.std(iv) > 0.6 * np.mean(iv):
            period_irregular = True
            noise_like = True
        elif len(ref) >= 2:
            med = float(np.median(iv))
            if len(iv) >= 3 and np.max(np.abs(iv - med)) > 0.1 * med:
                period_s = med / rate
                period_irregular = True
            else:
                period_s = _fit_period(ref) / rate
                freq_res = 1.0 / period_s / max(float(ref[-1] - ref[0]), 1.0)
            freq, period = 1.0 / period_s, period_s
            duty = duty_from_edges(ref, other, period_s * rate, by_rise=by_rise)
    rise_s = _transition_time(
        v, rises, vbase, vtop, rate, True, is_codes=is_codes, zero_code=zero_code, scale_v=scale_v
    )
    fall_s = _transition_time(
        v, falls, vbase, vtop, rate, False, is_codes=is_codes, zero_code=zero_code, scale_v=scale_v
    )
    return {
        "rises": rises,
        "falls": falls,
        "freq": freq,
        "period": period,
        "duty": duty,
        "freq_res": freq_res,
        "period_irregular": period_irregular,
        "noise_like": noise_like,
        "rise_s": rise_s,
        "fall_s": fall_s,
    }
