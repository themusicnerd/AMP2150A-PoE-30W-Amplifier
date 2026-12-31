"""Read-only speaker monitoring and the play/mute control.

Monitoring reads registers that do not disturb audio. It never reads the
latched fault register 0x05, because reading clears those flags.
"""
from concurrent.futures import ThreadPoolExecutor
import socket
import time

import fs2105 as fs
from dante_routes import private_ip
from dsp_apply import LOCK

FAULTS = ((0x0020, 'Overcurrent'), (0x3000, 'Output overcurrent'), (0x0C00, 'DC protection'),
          (0x0010, 'Supply undervoltage'), (0x0008, 'Supply overvoltage'), (0x0004, 'Overtemperature'))
POWER = {0: 'off', 1: 'standby', 2: 'mute', 3: 'play'}


def _quick_read(sock, ip, reg):
    payload = (b'acombc' + bytes([0xF0, 0xD0, reg]) + bytes(5) + bytes([0xF3, 0xD1]) + bytes(6))
    reply = fs._bridge_exchange(sock, ip, payload, lambda r: len(r) >= 18 and r[:9] == payload[:9], retries=1)
    return int.from_bytes(reply[16:18], 'big')


def read_status(ip, timeout=.4):
    ip = private_ip(ip)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            status, power, volume, cfg, ctrl, mode = (_quick_read(sock, ip, r) for r in (0, 0x11, 0x39, 0x40, 0x41, 0x28))
    except OSError:
        return {'ip': ip, 'online': False}
    dsp = bool(ctrl & 0x1000)
    return {'ip': ip, 'online': True, 'ready': mode == 0xF891, 'power': POWER[(power >> 8) & 3],
            'output_db': -.1875 * (511 - (volume >> 7)),
            'clock_ok': bool(status & 0x0040), 'pll_ok': bool(status & 0x0002), 'hot': bool(status & 0x0100),
            'faults': [name for mask, name in FAULTS if status & mask],
            'stages': {'eq': dsp and bool(ctrl & 0x100), 'dynamics': dsp and not cfg & 0x200,
                       'limiter': dsp and not cfg & 0x100, 'clip': dsp and not cfg & 0x80}}


def read_many(ips):
    ips = list(dict.fromkeys(private_ip(ip) for ip in ips))[:64]
    if not ips:
        return []
    with ThreadPoolExecutor(max_workers=min(16, len(ips))) as pool:
        return list(pool.map(read_status, ips))


# Working single-output setup, verified by ear on an AMP2105A_1V2 board. A power
# cut without a saved tuning loses it: the board starts at 0 dB with its DSP off.
WORKING = ((0x39, 0xAF80), (0x3A, 0xAF80), (0x3B, 0xAF80), (0x18, 0x111B),
           (0x28, 0xF891), (0x40, 0x8304), (0x41, 0x103F))


def prepare(ip):
    """Put a restarted speaker back in its working setup, at -30 dB and in HiZ."""
    ip = private_ip(ip)
    with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.5)
        def read(reg): return fs.bridge_read_reg(sock, ip, reg)
        def write(reg, value): fs.bridge_write_reg(sock, ip, reg, value)
        if read(3) != 0x2019 or read(4) != 0xFFC1:
            raise ValueError('Setup is only known for the FS2105SE revision FFC1.')
        write(0x11, 0x100)
        time.sleep(.05)
        if read(6) & 2:
            raise RuntimeError('The output did not stop, so the setup was not changed.')
        for reg, value in WORKING:
            write(reg, value)
        for reg, value in WORKING:
            mask = 0xFFFE if reg == 0x18 else 0xFFFF
            if read(reg) & mask != value & mask:
                raise RuntimeError('The speaker did not confirm its setup. Its output is left off.')


def set_power(ip, state):
    """Mute or resume the output. DAC level and tuning are not touched."""
    ip = private_ip(ip)
    word = {'mute': 0x200, 'play': 0x300}[state]
    with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.5)
        fs.bridge_write_reg(sock, ip, 0x11, word)
        if fs.bridge_read_reg(sock, ip, 0x11) != word:
            raise RuntimeError('The speaker did not confirm the mute change.')
    return read_status(ip)
