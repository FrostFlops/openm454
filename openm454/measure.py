"""Waveform measurements (analog volts arrays and digital 0/1 arrays). Pure numpy, no device access.

Definitions (documented for the agent reading the JSON):
  vtop/vbase  modes of the histogram of the upper / lower half of the range (robust high/low levels)
  vamp        vtop - vbase
  edges       crossings of the mid level (vtop+vbase)/2 with hysteresis max(20 % vamp, 4 noise, 2.5 LSB), interpolated
  freq        1 / period, period from a least-squares line through all rising edges (median interval when glitches
              make them irregular); FFT peak if fewer than 2 rising edges. freq_res_hz = freq / (edge span in samples),
              on the fitted path only: an edge faster than the sample interval is placed to +-0.5 sample, so a short
              record at a low rate bounds the accuracy
  duty        high time / period averaged over whole periods between the first and last rising edge
  rise/fall   10-90 % transition times, median over edges
"""
import numpy as np

from .dsp.edges import schmitt_crossings
from .dsp.fast_measure import measure_float_channel


def _r(x, n=5):
    if x is None:
        return None
    x = float(x)
    if not np.isfinite(x):
        return None
    if x == 0:
        return 0.0
    return float('%.*g' % (n, x))


def _mode_level(v, lo, hi):
    sel = v[(v >= lo) & (v <= hi)]
    if sel.size == 0:
        return None
    nb = 64
    h, e = np.histogram(sel, bins=nb, range=(lo, hi) if hi > lo else None)
    k = int(np.argmax(h))
    # mean of samples inside the winning bin (sub-bin resolution)
    inb = sel[(sel >= e[k]) & (sel <= e[k + 1])]
    return float(inb.mean()) if inb.size else float((e[k] + e[k + 1]) / 2)


def crossings(v, lo_thr, hi_thr):
    """Schmitt-trigger crossings. Returns (rise_idx_float, fall_idx_float) using linear interpolation
    at the midpoint threshold."""
    return schmitt_crossings(v, lo_thr, hi_thr, is_codes=False)


def _fit_period(ref):
    """Period in samples from a least-squares line through all reference edges (edge index -> position). An edge
    faster than the sample interval is placed to about +-0.5 sample only; the fit averages that over every edge
    instead of resting on the first and the last one (measured on the generator at 80 samples per period over 50
    periods: +-150 ppm -> +-18 ppm). The opposite edges are left out: a drifting duty cycle would bias the period."""
    k = np.arange(len(ref), dtype=np.float64)
    if len(ref) < 3:
        return float(ref[-1] - ref[0]) / max(len(ref) - 1, 1)
    return float(np.polyfit(k, np.asarray(ref, dtype=np.float64), 1)[0])


def _transition_time(v, edges, lo, hi, rate, rising):
    """Median 10-90 % time around each edge (samples searched within +-half period)."""
    if len(edges) == 0:
        return None
    p10, p90 = lo + 0.1 * (hi - lo), lo + 0.9 * (hi - lo)
    out = []
    win = int(max(4, min(len(v) // max(len(edges) * 2, 1), 100000)))
    for e in edges[:200]:
        e = int(e)
        a, b = max(0, e - win), min(len(v), e + win)
        seg = v[a:b]
        c = e - a
        if rising:
            pre = np.nonzero(seg[:c + 1] <= p10)[0]
            post = np.nonzero(seg[c:] >= p90)[0]
        else:
            pre = np.nonzero(seg[:c + 1] >= p90)[0]
            post = np.nonzero(seg[c:] <= p10)[0]
        if pre.size and post.size:
            out.append((c + post[0]) - pre[-1])
    return float(np.median(out)) / rate if out else None


def analog(v, rate, clip_lo=None, clip_hi=None, edges_n=0, lsb=0.0):
    return measure_float_channel(v, rate, clip_lo=clip_lo, clip_hi=clip_hi, edges_n=edges_n, lsb=lsb)


def _deglitch(b):
    """Collapse comparator chatter on slow edges at high sample rates (calibration square at 400 MSa/s: 3-5
    transitions within 20 ns of each rising edge) into one transition. A group of consecutive runs shorter than 0.2 %
    of the signal's time-weighted median run is merged only when the levels before and after it differ (an edge);
    with the same level on both sides it is a pulse or spike and is kept. Fast clocks have no short runs by this
    measure. Returns (bits, transitions removed)."""
    idx = np.flatnonzero(np.diff(b)) + 1
    if idx.size < 2:
        return b, 0
    starts = np.concatenate(([0], idx))
    lens = np.diff(np.concatenate((starts, [b.size])))
    srt = np.sort(lens)
    cum = np.cumsum(srt)
    g = 0.002 * srt[np.searchsorted(cum, cum[-1] / 2)]
    short = lens < g
    short[0] = short[-1] = False
    if not short.any():
        return b, 0
    k = np.arange(lens.size)
    prev = np.maximum.accumulate(np.where(~short, k, 0))
    nxt = np.minimum.accumulate(np.where(~short, k, lens.size - 1)[::-1])[::-1]
    v = b[starts]
    merge = short & (v[prev] != v[nxt])
    if not merge.any():
        return b, 0
    vals = np.where(merge, v[prev], v)
    out = np.repeat(vals, lens)
    return out, int(idx.size - np.count_nonzero(np.diff(out)))


def digital(bits, rate, edges_n=0):
    b = np.asarray(bits, dtype=np.int8)
    n = b.size
    res = {'samples': int(n)}
    if n == 0:
        return res
    b, glitches = _deglitch(b)
    if glitches:
        res['glitch_edges'] = glitches          # chatter transitions ignored by the measurements below
    d = np.diff(b)
    rises = np.nonzero(d > 0)[0] + 1
    falls = np.nonzero(d < 0)[0] + 1
    hf = float(b.mean())
    if len(rises) + len(falls) == 0:
        res['state'] = 'high' if b[0] else 'low'
    else:
        res['state'] = 'toggling'
    res['high_frac'] = _r(hf, 4)
    res['edges'] = int(len(rises) + len(falls))
    if len(rises) >= 2:
        iv = np.diff(rises)
        med = float(np.median(iv))
        if len(iv) >= 3 and np.max(np.abs(iv - med)) > 0.1 * med:
            p = med
            widths = np.concatenate([np.diff(np.sort(np.concatenate([rises, falls])))])
            res['runts'] = int(np.sum(widths < 0.1 * med / 2))
        else:
            p = (rises[-1] - rises[0]) / (len(rises) - 1)
        res['freq_hz'] = _r(rate / p, 7)
        res['period_s'] = _r(p / rate, 7)
        seg = b[rises[0]:rises[-1]]
        res['duty_pct'] = _r(seg.mean() * 100, 4)
    if edges_n:
        res['edges_rise_s'] = [_r(x / rate, 10) for x in rises[:edges_n]]
        res['edges_fall_s'] = [_r(x / rate, 10) for x in falls[:edges_n]]
    return res
