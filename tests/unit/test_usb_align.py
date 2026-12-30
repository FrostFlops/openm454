"""Unit tests for openm454.usb.align (L0 EP 0x86 alignment primitives)."""
import pytest

from openm454.usb.align import EP_MAX_PACKET, align_ep_packet, effective_packet_bytes


@pytest.mark.parametrize('raw,want', [
    (1, 1024),
    (512, 1024),
    (1023, 1024),
    (1024, 1024),
    (1025, 2048),
    (45000, 45056),
    (225000, 225280),
    (1048320, 1048576),
])
def test_align_ep_packet_boundaries(raw, want):
    got = align_ep_packet(raw)
    assert got == want
    assert got >= raw and got < raw + EP_MAX_PACKET
    assert got % EP_MAX_PACKET == 0


def test_effective_packet_bytes_repeat_preserves_frame_size():
    assert effective_packet_bytes(45000, repeat=False) == 45056
    assert effective_packet_bytes(8192, repeat=True) == 8192
    assert effective_packet_bytes(4096, repeat=True) == 4096


@pytest.mark.parametrize('bad', [0, -1, -1024, True, 1.5, '1024', None])
def test_align_ep_packet_rejects_invalid_inputs(bad):
    with pytest.raises(ValueError):
        align_ep_packet(bad)
    with pytest.raises(ValueError):
        effective_packet_bytes(bad, repeat=True)
