"""EP 0x86 bulk IN packet-size alignment helpers (zero internal dependencies).

Linux/xHCI raises -EOVERFLOW (COMP_BABBLE) and halts the endpoint ring if a bulk
IN transfer length is not a multiple of wMaxPacketSize (1024 B on USB 3 SuperSpeed,
512 B on USB 2 High-Speed which divides 1024).
"""

EP_MAX_PACKET = 1024


def align_ep_packet(pkt_bytes: int, max_packet: int = EP_MAX_PACKET) -> int:
    """Round a positive byte count up to the smallest multiple of `max_packet`."""
    if isinstance(pkt_bytes, bool) or not isinstance(pkt_bytes, int) or pkt_bytes <= 0:
        raise ValueError(f"pkt_bytes must be a positive integer, got {pkt_bytes!r}")
    if isinstance(max_packet, bool) or not isinstance(max_packet, int) or max_packet <= 0:
        raise ValueError(f"max_packet must be a positive integer, got {max_packet!r}")
    return ((pkt_bytes + max_packet - 1) // max_packet) * max_packet


def effective_packet_bytes(pkt_bytes: int, repeat: bool = False, max_packet: int = EP_MAX_PACKET) -> int:
    """Return the actual URB transfer length submitted to EP 0x86 for a run geometry.

    Repeat mode already aligns every frame transfer to 4096 B (data + 4 KiB tail)
    so each transfer carries exactly one frame and is not padded further.
    """
    if repeat:
        if isinstance(pkt_bytes, bool) or not isinstance(pkt_bytes, int) or pkt_bytes <= 0:
            raise ValueError(f"pkt_bytes must be a positive integer, got {pkt_bytes!r}")
        return pkt_bytes
    return align_ep_packet(pkt_bytes, max_packet)
