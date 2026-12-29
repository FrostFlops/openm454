"""Four-tier non-invasive USB pipe / FPGA / port recovery FSM (L1).

Recovery tiers:
  L1: ForceAcquire (W CTRL=0, 1 ms, W ACTION=4) in normal Device.open()
  L2: clearHalt(0x86) on halted/desynced bulk IN endpoint (in recover or post-EP86-error cleanup)
  L3: PROG_B pulse + verified FPGA bitstream reload (openm454 recover)
  L4: Explicit opt-in USB port reset via resetDevice() + re-open (--usb-reset)
"""
from __future__ import annotations

import threading
import time

import usb1

from ..errors import DscopeError
from .align import effective_packet_bytes

_EP86_FAULT_MARKERS = (
    "OVERFLOW",
    "STALL",
    "HEAD TRANSFER ENDED WITH STATUS",
    "DATA TRANSFER ENDED WITH STATUS",
    "EP 0X86 READS DID NOT COME BACK",
    "CANNOT QUEUE EP 0X86",
)


def classify_ep86_fault(reason: str | None, ep0_alive: bool = True) -> str:
    """Classify a session failure into 'ep86_halt', 'mcu_silent', or 'none'."""
    if not ep0_alive:
        return "mcu_silent"
    if not reason:
        return "none"
    upper = str(reason).upper()
    if any(marker in upper for marker in _EP86_FAULT_MARKERS):
        return "ep86_halt"
    return "none"


def clear_bulk_halt(handle, endpoints: tuple[int, ...] = (0x86,), log=None) -> dict[str, str]:
    """Best-effort libusb_clear_halt on bulk IN endpoints (after in-flight URBs are drained)."""
    results: dict[str, str] = {}
    if handle is None or not hasattr(handle, "clearHalt"):
        return results
    for ep in endpoints:
        key = f"0x{ep:02x}"
        try:
            handle.clearHalt(ep)
            results[key] = "ok"
            if log:
                log(f"clearHalt({key}) -> ok")
        except usb1.USBError as e:
            results[key] = str(e)
            if log:
                log(f"clearHalt({key}) -> {e}")
    return results


def usb_port_reset(transport, timeout_s: float = 3.0, log=None) -> dict[str, object]:
    """Explicit opt-in L4 recovery: resetDevice() and reopen across SuperSpeed re-enumeration."""
    if transport.h is None:
        return {"reset": "skipped", "reopened": False}
    waiter = threading.Event()
    reopen_needed = False
    try:
        transport.h.resetDevice()
        if log:
            log("resetDevice() -> ok")
        reopen_needed = True
    except usb1.USBError as e:
        reopen_needed = getattr(e, "value", None) in (
            getattr(usb1, "ERROR_NO_DEVICE", -4),
            getattr(usb1, "ERROR_NOT_FOUND", -5),
        )
        if log:
            log(f"resetDevice() -> {e}")
        if not reopen_needed:
            raise
    if reopen_needed:
        transport.close()
        deadline = time.monotonic() + timeout_s
        last_err = None
        while time.monotonic() < deadline:
            waiter.wait(0.15)
            try:
                transport.open()
                return {"reset": "ok", "reopened": True}
            except (DscopeError, usb1.USBError, OSError) as e:
                last_err = e
        if last_err is not None:
            raise last_err
    return {"reset": "ok", "reopened": False}


def verify_aligned_transfer(pkt_bytes: int, repeat: bool = False) -> int:
    """Validate and return the 1024-aligned EP 0x86 transfer length."""
    aligned = effective_packet_bytes(pkt_bytes, repeat=repeat)
    if aligned % 1024 != 0:
        raise ValueError(f"EP 0x86 transfer {aligned} is not a multiple of 1024")
    return aligned


def run_recovery_plan(
    transport,
    *,
    reload_fpga: bool = False,
    clear_halt: bool = True,
    usb_reset: bool = False,
    log=None,
) -> dict[str, object]:
    """Execute bounded USB recovery without side effects on healthy open()."""
    report: dict[str, object] = {
        "reload_fpga": bool(reload_fpga),
        "usb_reset": None,
        "clear_halt": {},
    }
    if usb_reset:
        report["usb_reset"] = usb_port_reset(transport, log=log)
    if clear_halt and transport.h is not None:
        report["clear_halt"] = clear_bulk_halt(transport.h, (0x86,), log=log)
    return report
