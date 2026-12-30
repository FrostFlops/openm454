"""transport.keep_context: one libusb context for many opens, never the device (no hardware)."""
import pytest
import usb1

from openm454 import transport as T
from openm454.errors import DscopeError


class Handle:
    def __init__(self, log):
        self.log = log

    def getManufacturer(self):
        return 'DreamSourceLab'

    def getProduct(self):
        return 'USB-based DSL Instrument v3'

    def claimInterface(self, n):
        pass

    def releaseInterface(self, n):
        self.log.append('release')

    def close(self):
        self.log.append('h.close')


@pytest.fixture
def usb(monkeypatch):
    log, gone = [], []

    class Dev:
        def __init__(self, ctx):
            self.ctx = ctx

        def getDeviceSpeed(self):
            return 4

        def open(self):
            if self.ctx in gone:
                raise usb1.USBErrorNoDevice()
            return Handle(log)

    class Ctx:
        def open(self):
            log.append('ctx.open')

        def close(self):
            log.append('ctx.close')

        def getDeviceList(self, **k):
            return [Dev(self)]

        def getByVendorIDAndProductID(self, *a, **k):
            return Dev(self)
    monkeypatch.setattr(T.usb1, 'USBContext', Ctx)
    monkeypatch.delenv('OPENM454_NO_USB', raising=False)
    yield log, gone
    T.keep_context(False)


def cycle():
    t = T.Transport().open()
    t.close()
    return t


def test_by_default_every_open_has_its_own_context(usb):
    cycle(), cycle()
    assert usb[0] == ['ctx.open', 'release', 'h.close', 'ctx.close'] * 2


def test_kept_context_outlives_the_device(usb):
    log, _ = usb
    T.keep_context(True)
    cycle(), cycle()
    assert log == ['ctx.open'] + ['release', 'h.close'] * 2          # the device itself is released every time
    T.keep_context(False)
    assert log[-1] == 'ctx.close'


def test_a_replugged_device_gets_a_fresh_context_once(usb):
    log, gone = usb
    T.keep_context(True)
    cycle()
    gone.append(T._KEPT['ctx'])
    cycle()
    assert log.count('ctx.open') == 2 and log.count('ctx.close') == 1
    gone.append(T._KEPT['ctx'])
    monkey = T.usb1.USBContext.open
    T.usb1.USBContext.open = lambda self: (gone.append(self), monkey(self))
    with pytest.raises(DscopeError) as e:
        T.Transport().open()
    assert e.value.code == 'BUSY' and log.count('ctx.open') == 3


def test_a_device_error_drops_the_context(usb):
    T.keep_context(True)
    t = T.Transport().open()
    t.fail('data transfer ended with status STALL')
    t.close()
    assert usb[0][-1] == 'ctx.close' and T._KEPT['ctx'] is None


def test_abandoned_context_is_not_used_again(usb):
    T.keep_context(True)
    t = T.Transport().open()
    t.stale = True
    t.close()
    assert T._KEPT['ctx'] is None and T._KEPT['list'] is None and 'ctx.close' not in usb[0]
