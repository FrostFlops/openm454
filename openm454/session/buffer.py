"""Single-copy capture URB chunk accumulation (L2).

Eliminates repeated bytearray reallocation/resize copies when collecting deep
captures from EP 0x86 callbacks.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..usb.align import align_ep_packet


@dataclass
class CaptureBuffer:
    """Chunk accumulator that materializes one exact-sized bytearray on finalize."""

    pkt_bytes: int
    need_bytes: int | None = None
    chunks: list[bytes] = field(default_factory=list)
    total_bytes: int = 0


def allocate_capture_buf(pkt_bytes: int, need_bytes: int | None = None, repeat: bool = False) -> CaptureBuffer:
    """Create a CaptureBuffer validated against EP 0x86 alignment rules."""
    aligned = int(pkt_bytes) if repeat else align_ep_packet(int(pkt_bytes))
    return CaptureBuffer(pkt_bytes=aligned, need_bytes=need_bytes)


def append_urb_chunk(cap_buf: CaptureBuffer, chunk: bytes | bytearray | memoryview) -> int:
    """Append a completed URB payload without resizing a backing bytearray."""
    if not chunk:
        return cap_buf.total_bytes
    raw = chunk if isinstance(chunk, bytes) else bytes(chunk)
    cap_buf.chunks.append(raw)
    cap_buf.total_bytes += len(raw)
    return cap_buf.total_bytes


def finalize_capture_buf(cap_buf: CaptureBuffer) -> bytearray:
    """Materialize all collected chunks into a single exact-sized bytearray."""
    total = cap_buf.total_bytes
    if total == 0:
        cap_buf.chunks.clear()
        return bytearray()
    out = bytearray(total)
    mv = memoryview(out)
    pos = 0
    for c in cap_buf.chunks:
        n = len(c)
        mv[pos : pos + n] = c
        pos += n
    mv.release()
    cap_buf.chunks.clear()
    return out
