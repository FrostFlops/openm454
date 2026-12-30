"""Unified fast analog measurement dispatcher (L1).

Bridges L0 uint8 bincount statistics and chunked/O(E log E) edge kernels into
Capture._measure() (zero float64 full-array allocation) and legacy measure.analog().
"""
from __future__ import annotations

import numpy as np

from .bincount import analog_from_codes
from .edges import measure_transitions


def _round_sig(x: float | None, n: int = 5) -> float | None:
    if x is None:
        return None
    val = float(x)
    if not np.isfinite(val):
        return None
    if val == 0.0:
        return 0.0
    return float(f"{val:.{n}g}")


def _mode_level_float(v: np.ndarray, lo: float, hi: float) -> float | None:
    sel = v[(v >= lo) & (v <= hi)]
    if sel.size == 0:
        return None
    nb = 64
    h, e = np.histogram(sel, bins=nb, range=(lo, hi) if hi > lo else None)
    k = int(np.argmax(h))
    inb = sel[(sel >= e[k]) & (sel <= e[k + 1])]
    return float(inb.mean()) if inb.size else float((e[k] + e[k + 1]) / 2.0)


def scale_thresholds(vtop: float, vbase: float, vamp: float, noise: float, lsb: float) -> tuple[float, float, float]:
    """Compute Schmitt (lo_thr, hi_thr, hyst) around the waveform midpoint."""
    hyst = max(0.2 * vamp, 4.0 * noise, 2.5 * lsb)
    mid = (vtop + vbase) / 2.0
    return mid - hyst / 2.0, mid + hyst / 2.0, hyst


def _fft_freq(x_centered: np.ndarray, rate: float) -> float | None:
    n = x_centered.size
    sp = np.abs(np.fft.rfft(x_centered * np.hanning(n)))
    k = int(np.argmax(sp[1:]) + 1)
    if sp[k] > 10.0 * (np.median(sp[1:]) + 1e-12) and 3 <= k < len(sp) - 1:
        a = np.log(sp[k - 1] + 1e-30)
        b = np.log(sp[k] + 1e-30)
        c = np.log(sp[k + 1] + 1e-30)
        denom = a - 2.0 * b + c
        dk = 0.5 * (a - c) / denom if denom != 0.0 else 0.0
        return float((k + dk) * rate / n)
    return None


def _finalize_result(
    n: int,
    rate: float,
    vmin: float,
    vmax: float,
    vmean: float,
    vrms: float,
    vac_rms: float,
    vtop: float,
    vbase: float,
    vamp: float,
    tr: dict,
    edges_n: int,
    clip_lo_flag: bool | None,
    clip_hi_flag: bool | None,
    fft_fn,
    lsb: float,
) -> dict:
    freq, period, duty = tr["freq"], tr["period"], tr["duty"]
    freq_method = None
    if freq is None and n >= 64 and (vmax - vmin) > 4.0 * lsb:
        fft_f = fft_fn()
        if fft_f is not None:
            freq = fft_f
            period = 1.0 / freq
            freq_method = "fft"
    rises, falls = tr["rises"], tr["falls"]
    res: dict = {
        "samples": int(n),
        "vmin_v": _round_sig(vmin),
        "vmax_v": _round_sig(vmax),
        "vpp_v": _round_sig(vmax - vmin),
        "vmean_v": _round_sig(vmean),
        "vrms_v": _round_sig(vrms),
        "vac_rms_v": _round_sig(vac_rms),
        "vtop_v": _round_sig(vtop),
        "vbase_v": _round_sig(vbase),
        "vamp_v": _round_sig(vamp),
        "freq_hz": _round_sig(freq, 7),
        "period_s": _round_sig(period, 7),
        "duty_pct": _round_sig(duty, 4),
        "edges_rise": len(rises),
        "edges_fall": len(falls),
        "periods_in_window": _round_sig(n / rate / period, 3) if period else None,
        "rise_s": _round_sig(tr["rise_s"]),
        "fall_s": _round_sig(tr["fall_s"]),
    }
    if tr["period_irregular"]:
        res["period_irregular"] = True
    if tr["noise_like"]:
        res["noise_like"] = True
    if tr["freq_res"] is not None:
        res["freq_res_hz"] = _round_sig(tr["freq_res"], 3)
    if freq_method is not None:
        res["freq_method"] = freq_method
    if duty is not None and period:
        res["pwidth_s"] = _round_sig(duty / 100.0 * period)
        res["nwidth_s"] = _round_sig((1.0 - duty / 100.0) * period)
    if vamp > 0.0:
        res["overshoot_pct"] = _round_sig((vmax - vtop) / vamp * 100.0, 3)
        res["undershoot_pct"] = _round_sig((vbase - vmin) / vamp * 100.0, 3)
    if clip_lo_flag is not None:
        res["clip_lo"] = clip_lo_flag
    if clip_hi_flag is not None:
        res["clip_hi"] = clip_hi_flag
    if edges_n:
        res["edges_rise_s"] = [_round_sig(float(x) / rate, 10) for x in rises[:edges_n]]
        res["edges_fall_s"] = [_round_sig(float(x) / rate, 10) for x in falls[:edges_n]]
    return res


def measure_uint8_channel(
    codes,
    zero_code: float,
    scale_v: float,
    rate: float,
    clip_lo: float | None = None,
    clip_hi: float | None = None,
    edges_n: int = 0,
    lsb: float = 0.0,
) -> dict:
    """Measure an analog uint8 ADC array directly without materializing float32/float64 samples."""
    arr = np.asarray(codes, dtype=np.uint8)
    n = int(arr.size)
    if n == 0:
        return {"samples": 0}
    bc = analog_from_codes(arr, zero_code, scale_v, clip_lo=clip_lo, clip_hi=clip_hi)
    d = np.diff(arr[: min(n, 200000)].astype(np.float64)) * float(scale_v) if n > 2 else np.zeros(1)
    noise = float(1.4826 * np.median(np.abs(d - np.median(d)))) / np.sqrt(2.0)
    tr = measure_transitions(
        arr,
        rate,
        bc["vtop"],
        bc["vbase"],
        bc["vamp"],
        noise,
        lsb,
        is_codes=True,
        zero_code=zero_code,
        scale_v=scale_v,
    )

    def _fft() -> float | None:
        v = (arr.astype(np.float64) - float(zero_code)) * float(scale_v)
        return _fft_freq(v - bc["vmean"], rate)

    return _finalize_result(
        n,
        rate,
        bc["vmin"],
        bc["vmax"],
        bc["vmean"],
        bc["vrms"],
        bc["vac_rms"],
        bc["vtop"],
        bc["vbase"],
        bc["vamp"],
        tr,
        edges_n,
        bc.get("clip_lo"),
        bc.get("clip_hi"),
        _fft,
        lsb,
    )


def measure_float_channel(
    v,
    rate: float,
    clip_lo: float | None = None,
    clip_hi: float | None = None,
    edges_n: int = 0,
    lsb: float = 0.0,
) -> dict:
    """Measure a float voltage array using vectorized crossings and O(E log E) duty pairing."""
    arr = np.asarray(v, dtype=np.float64)
    n = int(arr.size)
    if n == 0:
        return {"samples": 0}
    vmin, vmax = float(arr.min()), float(arr.max())
    vmean = float(arr.mean())
    vrms = float(np.sqrt(np.mean(arr * arr)))
    vac_rms = float(arr.std())
    midr = (vmin + vmax) / 2.0
    vtop = _mode_level_float(arr, midr, vmax)
    vbase = _mode_level_float(arr, vmin, midr)
    if vtop is None or vbase is None or vtop - vbase < 1e-9:
        vtop, vbase = vmax, vmin
    vamp = vtop - vbase
    d = np.diff(arr[: min(n, 200000)]) if n > 2 else np.zeros(1)
    noise = float(1.4826 * np.median(np.abs(d - np.median(d)))) / np.sqrt(2.0)
    tr = measure_transitions(arr, rate, vtop, vbase, vamp, noise, lsb, is_codes=False)
    clip_lo_flag = bool(np.mean(arr <= clip_lo) > 0.001) if clip_lo is not None else None
    clip_hi_flag = bool(np.mean(arr >= clip_hi) > 0.001) if clip_hi is not None else None
    return _finalize_result(
        n,
        rate,
        vmin,
        vmax,
        vmean,
        vrms,
        vac_rms,
        vtop,
        vbase,
        vamp,
        tr,
        edges_n,
        clip_lo_flag,
        clip_hi_flag,
        lambda: _fft_freq(arr - vmean, rate),
        lsb,
    )
