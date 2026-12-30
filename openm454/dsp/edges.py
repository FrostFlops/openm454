"""Vectorized chunked Schmitt crossings and O(E log E) edge-pairing kernels.

Zero internal dependencies. Processes waveforms in L3-cache-sized chunks
(4M samples) to avoid allocating 100M-sample temporary arrays.
"""
from __future__ import annotations

import numpy as np

_CHUNK_SAMPLES = 4_000_000


def _interp_direct(j: np.ndarray, v_vals, mid: float) -> np.ndarray:
    """Linearly interpolate crossing indices `j` using `(j - 1, j)`."""
    if j.size == 0:
        return np.array([], dtype=np.float64)
    jm1 = np.maximum(j - 1, 0)
    vj = v_vals(j)
    vjm1 = v_vals(jm1)
    dv = vj - vjm1
    safe = np.where((j > 0) & (dv != 0.0), dv, 1.0)
    frac = np.clip((mid - vjm1) / safe, 0.0, 1.0)
    return np.where((j > 0) & (dv != 0.0), (j - 1) + frac, j.astype(np.float64))


def _resolve_interval(
    hits: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    v_vals,
    mid: float,
) -> np.ndarray:
    """Locate the first crossing inside each `(a[k], b[k]]` interval and interpolate."""
    if a.size == 0:
        return np.array([], dtype=np.float64)
    if hits.size == 0:
        j = b.copy()
    else:
        pos_idx = np.searchsorted(hits, a, side="right")
        valid = pos_idx < hits.size
        j = np.where(valid, hits[np.minimum(pos_idx, hits.size - 1)], b)
        j = np.where(j <= b, j, b)
    return _interp_direct(j, v_vals, mid)


def _resolve_chunk_transitions(
    seg: np.ndarray,
    off: int,
    a: np.ndarray,
    b: np.ndarray,
    rising: np.ndarray,
    mid: float,
    *,
    is_codes: bool,
    lut: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """Resolve transitions whose endpoints both sit inside the current chunk `[off, off + len(seg))`."""
    r_parts: list[np.ndarray] = []
    f_parts: list[np.ndarray] = []
    if a.size == 0:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)

    a_loc = a - off
    b_loc = b - off
    val_fn = (lambda i: lut[seg[i]]) if is_codes else (lambda i: seg[i])
    direct = b_loc == a_loc + 1
    if direct.any():
        r_dir = direct & rising
        f_dir = direct & (~rising)
        if r_dir.any():
            r_parts.append(_interp_direct(b_loc[r_dir], val_fn, mid) + off)
        if f_dir.any():
            f_parts.append(_interp_direct(b_loc[f_dir], val_fn, mid) + off)

    wide = ~direct
    if wide.any():
        r_wide = wide & rising
        f_wide = wide & (~rising)
        if r_wide.any():
            if is_codes:
                ge_mid = (lut >= mid)[seg]
                up_hits = np.flatnonzero((~ge_mid[:-1]) & ge_mid[1:]) + 1
            else:
                up_hits = np.flatnonzero((seg[:-1] < mid) & (seg[1:] >= mid)) + 1
            r_parts.append(_resolve_interval(up_hits, a_loc[r_wide], b_loc[r_wide], val_fn, mid) + off)
        if f_wide.any():
            if is_codes:
                le_mid = (lut <= mid)[seg]
                dn_hits = np.flatnonzero((~le_mid[:-1]) & le_mid[1:]) + 1
            else:
                dn_hits = np.flatnonzero((seg[:-1] > mid) & (seg[1:] <= mid)) + 1
            f_parts.append(_resolve_interval(dn_hits, a_loc[f_wide], b_loc[f_wide], val_fn, mid) + off)

    # direct and wide transitions were resolved apart: put the edges back in time order
    r_out = np.sort(np.concatenate(r_parts)) if r_parts else np.array([], dtype=np.float64)
    f_out = np.sort(np.concatenate(f_parts)) if f_parts else np.array([], dtype=np.float64)
    return r_out, f_out


def _boundary_crossing(
    v: np.ndarray,
    a: int,
    b: int,
    is_rise: bool,
    mid: float,
    *,
    is_codes: bool,
    lut: np.ndarray | None,
) -> float:
    """Resolve a single transition spanning a chunk boundary `(a < off <= b)`."""
    seg = v[a : b + 1]
    vals = lut[seg] if is_codes else np.asarray(seg, dtype=np.float64)
    k = np.nonzero(vals >= mid if is_rise else vals <= mid)[0]
    j_loc = int(k[0]) if k.size else (b - a)
    j = a + j_loc
    if j > 0 and j_loc > 0 and vals[j_loc] != vals[j_loc - 1]:
        frac = (mid - vals[j_loc - 1]) / (vals[j_loc] - vals[j_loc - 1])
        return (j - 1) + float(min(max(frac, 0.0), 1.0))
    if j > 0:
        vj = float(lut[v[j]] if is_codes else v[j])
        vjm1 = float(lut[v[j - 1]] if is_codes else v[j - 1])
        if vj != vjm1:
            frac = (mid - vjm1) / (vj - vjm1)
            return (j - 1) + float(min(max(frac, 0.0), 1.0))
    return float(j)


def schmitt_crossings(
    v: np.ndarray,
    lo_thr: float,
    hi_thr: float,
    *,
    is_codes: bool = False,
    zero_code: float = 0.0,
    scale_v: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Chunked vectorized Schmitt-trigger crossing detector matching measure.crossings()."""
    n = len(v)
    if n < 2:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
    mid = (lo_thr + hi_thr) / 2.0
    if is_codes:
        lut = (np.arange(256, dtype=np.float64) - float(zero_code)) * float(scale_v)
        dec_lut = np.where(lut >= hi_thr, 1, np.where(lut <= lo_thr, -1, 0)).astype(np.int8)
    else:
        lut = None
        dec_lut = None

    r_chunks: list[np.ndarray] = []
    f_chunks: list[np.ndarray] = []
    prev_val: int | None = None
    prev_end: int = 0

    for off in range(0, n, _CHUNK_SAMPLES):
        seg = v[off : off + _CHUNK_SAMPLES]
        if is_codes:
            dec = dec_lut[seg]
        else:
            seg = np.asarray(seg, dtype=np.float64)
            dec = np.where(seg >= hi_thr, 1, np.where(seg <= lo_thr, -1, 0)).astype(np.int8)
        chg = np.flatnonzero(dec[1:] != dec[:-1]) + 1
        starts = np.concatenate(([0], chg))
        ends = np.concatenate((chg - 1, [len(dec) - 1]))
        vals = dec[starts]
        nz = vals != 0
        if not nz.any():
            continue
        s_nz = starts[nz] + off
        e_nz = ends[nz] + off
        v_nz = vals[nz]

        if prev_val is not None and int(v_nz[0]) != prev_val:
            is_rise = int(v_nz[0]) > 0
            pos = _boundary_crossing(v, prev_end, int(s_nz[0]), is_rise, mid, is_codes=is_codes, lut=lut)
            (r_chunks if is_rise else f_chunks).append(np.array([pos], dtype=np.float64))

        diff = np.flatnonzero(v_nz[1:] != v_nz[:-1])
        if diff.size:
            rc, fc = _resolve_chunk_transitions(
                seg,
                off,
                e_nz[diff],
                s_nz[diff + 1],
                v_nz[diff + 1] > 0,
                mid,
                is_codes=is_codes,
                lut=lut,
            )
            if rc.size:
                r_chunks.append(rc)
            if fc.size:
                f_chunks.append(fc)

        prev_val = int(v_nz[-1])
        prev_end = int(e_nz[-1])

    rises = np.concatenate(r_chunks) if r_chunks else np.array([], dtype=np.float64)
    falls = np.concatenate(f_chunks) if f_chunks else np.array([], dtype=np.float64)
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
    """Period in samples from a least-squares line through all reference edges (edge index -> position). An edge
    faster than the sample interval is placed to about +-0.5 sample only; the fit averages that over every edge
    instead of resting on the first and the last one (measured on the generator at 80 samples per period over 50
    periods: +-150 ppm -> +-18 ppm). The opposite edges are left out: a drifting duty cycle would bias the period."""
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
