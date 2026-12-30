"""Unit tests for L2 single-copy capture URB buffer accumulator."""
import pytest

from openm454.session.buffer import (
    allocate_capture_buf,
    append_urb_chunk,
    finalize_capture_buf,
)


def test_capture_buffer_single_copy_parity():
    buf = allocate_capture_buf(45000, need_bytes=12)
    assert buf.pkt_bytes == 45056
    assert append_urb_chunk(buf, b'abcd') == 4
    assert append_urb_chunk(buf, b'') == 4
    assert append_urb_chunk(buf, bytearray(b'efgh')) == 8
    assert append_urb_chunk(buf, memoryview(b'ijkl')) == 12
    out = finalize_capture_buf(buf)
    assert isinstance(out, bytearray)
    assert bytes(out) == b'abcdefghijkl'
    assert buf.chunks == []


def test_capture_buffer_empty_and_repeat():
    empty = allocate_capture_buf(1024, repeat=True)
    assert empty.pkt_bytes == 1024
    out = finalize_capture_buf(empty)
    assert isinstance(out, bytearray) and len(out) == 0


def test_capture_buffer_rejects_invalid_pkt():
    with pytest.raises(ValueError):
        allocate_capture_buf(0)
