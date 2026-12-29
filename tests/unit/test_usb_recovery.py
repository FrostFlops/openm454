"""Unit tests for L1 4-tier USB recovery FSM (no hardware required)."""
import collections
import time

import usb1

from openm454 import regs
from openm454.acquire import Engine
from openm454.device import Device
from openm454.transport import REQ_WRITE
from openm454.usb.recovery import (
    classify_ep86_fault,
    clear_bulk_halt,
    run_recovery_plan,
)
from tests.support.sim import FakeDevice, Sim


class _OpenHandle:
    """Minimal USB handle responding to version, HW_STATUS, CTRL, and NVM reads."""

    def __init__(self, done=True):
        self.ops, self._read, self.done = [], None, done

    def controlWrite(self, rt, req, v, i, data, timeout=0):
        if req == REQ_WRITE:
            self.ops.append(('W', data[0], data[1] | data[2] << 8, time.time()))
        else:
            self._read = data[0]
            self.ops.append(('R', data[0], None, time.time()))
        return len(data)

    def controlRead(self, rt, req, v, i, n, timeout=0):
        val = {0xF0: 0x3110, 0xF2: 0x3100, 0xF1: 0x3100, 0xFF: 0x0082 if self.done else 0x0002,
               regs.CTRL: 0x0004}.get(self._read, 0x1111)
        return (val.to_bytes(2, 'little') * 64)[:n]


def test_fault_classification():
    assert classify_ep86_fault('data transfer ended with status OVERFLOW') == 'ep86_halt'
    assert classify_ep86_fault('head transfer ended with status ERROR') == 'ep86_halt'
    assert classify_ep86_fault('data transfer ended with status STALL') == 'ep86_halt'
    assert classify_ep86_fault('EP 0x84 handshake: expected 02, got timeout') == 'none'
    assert classify_ep86_fault('any', ep0_alive=False) == 'mcu_silent'


def test_normal_open_never_calls_clear_halt_or_reset(monkeypatch):
    monkeypatch.setattr('openm454.device.time.sleep', lambda _s: None)
    monkeypatch.setattr('openm454.transport.time.sleep', lambda _s: None)
    d = Device()
    h = _OpenHandle(done=True)
    calls = []
    h.clearHalt = lambda ep: calls.append(('clearHalt', ep))
    h.resetDevice = lambda: calls.append(('resetDevice',))
    d.t.open = lambda: (setattr(d.t, 'h', h), setattr(d.t, 'speed', 4), d.t)[2]
    d.open(reload_fpga=False, usb_reset=False)
    assert calls == []


def test_recover_calls_clear_halt_before_prog_b(monkeypatch):
    monkeypatch.setattr('openm454.device.time.sleep', lambda _s: None)
    monkeypatch.setattr('openm454.transport.time.sleep', lambda _s: None)
    monkeypatch.setattr('openm454.firmware.bitstream', lambda: b'\xff' * 1000)
    d = Device()
    h = _OpenHandle(done=True)
    calls = []
    h.clearHalt = lambda ep: calls.append(('clearHalt', ep))
    h.resetDevice = lambda: calls.append(('resetDevice',))
    h.bulkWrite = lambda ep, data, timeout=0: (h.ops.append(('B', ep, len(data), 0.0)), setattr(h, 'done', True), len(data))[2]
    d.t.open = lambda: (setattr(d.t, 'h', h), setattr(d.t, 'speed', 4), d.t)[2]
    d.open(reload_fpga=True, usb_reset=False)
    assert ('clearHalt', 0x86) in calls
    assert ('resetDevice',) not in calls
    writes = [o[:3] for o in h.ops if o[0] == 'W']
    assert writes[:2] == [('W', regs.PROG_B, 0xFFFE), ('W', regs.PROG_B, 0x0001)]
    assert d.info['recovery']['clear_halt'] == {'0x86': 'ok'}


def test_opt_in_usb_reset_recovers_after_disconnect(monkeypatch):
    monkeypatch.setattr('openm454.device.time.sleep', lambda _s: None)
    monkeypatch.setattr('openm454.transport.time.sleep', lambda _s: None)
    monkeypatch.setattr('openm454.firmware.bitstream', lambda: b'\xff' * 1000)
    d = Device()
    h1 = _OpenHandle(done=True)
    h2 = _OpenHandle(done=False)
    calls = []
    opens = [0]

    def reset_dev():
        calls.append('resetDevice')
        raise usb1.USBErrorNoDevice(-4)

    h1.resetDevice = reset_dev
    h2.clearHalt = lambda ep: calls.append(('clearHalt', ep))
    h2.bulkWrite = lambda ep, data, timeout=0: (setattr(h2, 'done', True), len(data))[1]

    def fake_open():
        opens[0] += 1
        d.t.h = h1 if opens[0] == 1 else h2
        d.t.speed = 4
        return d.t

    d.t.open = fake_open
    d.t.close = lambda: calls.append('close')
    d.open(reload_fpga=False, usb_reset=True)
    assert opens[0] == 2
    assert 'resetDevice' in calls and 'close' in calls
    assert ('clearHalt', 0x86) in calls
    assert d.info['fpga_configured_now'] is True


def test_stop_error_clears_halted_ep86_after_drain():
    dev = FakeDevice(Sim())
    halted = []
    dev.t.h.clearHalt = halted.append
    eng = Engine(dev)
    eng._trs = []
    eng._events = collections.deque()
    cap = type('Cap', (), {'stop': None, 'error': None})()
    eng._stop_error(cap, 'data transfer ended with status OVERFLOW')
    assert halted == [0x86]
    assert dev.t.failed is not None


def test_clear_bulk_halt_handles_usb_error():
    class BadHandle:
        def clearHalt(self, _ep):
            raise usb1.USBErrorPipe(-9)

    res = clear_bulk_halt(BadHandle(), (0x86,))
    assert '0x86' in res and res['0x86'] != 'ok'
    assert run_recovery_plan(type('T', (), {'h': None})(), clear_halt=True)['clear_halt'] == {}
