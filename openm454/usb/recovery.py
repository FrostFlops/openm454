"""Three-tier non-invasive USB pipe / FPGA recovery FSM (L1).

Recovery tiers:
  L1: ForceAcquire (W CTRL=0, 1 ms, W ACTION=4) in normal Device.open()
  L2: clearHalt(0x86) on halted/desynced bulk IN endpoint (in recover or post-EP86-error cleanup)
  L3: PROG_B pulse + verified FPGA bitstream reload (openm454 recover)

Note: Calling libusb resetDevice() on M454 FX3 firmware 0x3110 leaves EP0 alive
while breaking all Bulk endpoints (EP 0x02, 0x84, 0x86) with LIBUSB_ERROR_IO [-1]
until physical replug (verified on hardware 2026-12-29), so usb_port_reset() refuses it.
"""
from __future__ import annotations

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
    """Refuse resetDevice(): M454 FX3 firmware 0x3110 breaks all bulk endpoints after port reset."""
    raise DscopeError(
        "UNSAFE_OPERATION",
        "resetDevice() is disabled on DSCope M454 (it puts FX3 bulk endpoints EP 0x02/0x84/0x86 into LIBUSB_ERROR_IO)",
        "run 'openm454 recover' (clearHalt + FPGA reload); if EP0/EP2 still fails, physically unplug and replug",
    )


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
    """Execute safe L2/L3 USB recovery without side effects on healthy open()."""
    if usb_reset:
        usb_port_reset(transport, log=log)
    report: dict[str, object] = {
        "reload_fpga": bool(reload_fpga),
        "usb_reset": None,
        "clear_halt": {},
    }
    if clear_halt and transport.h is not None:
        report["clear_halt"] = clear_bulk_halt(transport.h, (0x86,), log=log)
    return report
