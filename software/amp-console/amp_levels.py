"""Live FS2105 DAC attenuation, separate from FPGA/preset mixer gain."""
import socket
import math
from datetime import datetime, timezone
import fs2105 as fs
from dsp_apply import LOCK

VOLUMES = (0x39, 0x3A, 0x3B)


def _snapshot(sock, ip):
    def read(r): return fs.bridge_read_reg(sock, ip, r)
    values = {r: read(r) for r in VOLUMES}
    mute, power, cfg, ctrl = (read(r) for r in (0x30, 0x11, 0x40, 0x41))
    return {'ip': ip, 'read_at': datetime.now(timezone.utc).isoformat(),
            'baseline': {f'{r:02X}': value for r, value in values.items()},
            'channels': [{'name': name, 'register': f'0x{r:02X}', 'raw': f'0x{values[r]:04X}',
                          'gain_db': -.1875 * (511 - (values[r] >> 7)),
                          'muted': bool(mute & mask)}
                         for r, name, mask in zip(VOLUMES, ('Left / mono', 'Right', 'Woofer'), (0x10, 0x100, 0x1000))],
            'power': {0: 'Power down', 1: 'HiZ', 2: 'Mute', 3: 'Play'}[(power >> 8) & 3],
            'dsp_enabled': bool(ctrl & 0x1000), 'eq_enabled': bool(ctrl & 0x100),
            'multiband_bypassed': bool(cfg & 0x200), 'post_drc_bypassed': bool(cfg & 0x100),
            'compensation_fir_bypassed': bool(cfg & 4), 'clipper_bypassed': bool(cfg & 0x80),
            'fir_128': 'Not verified on FS2105SE; offline design only'}


def read_levels(ip, timeout=.5):
    with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        return _snapshot(sock, ip)


def apply_level(ip, gain_db, baseline, timeout=.5):
    gain = float(gain_db)
    if not math.isfinite(gain) or not -95.8125 <= gain <= 0:
        raise ValueError('Amp output gain must be between -95.8125 and 0 dB.')
    index = max(0, min(511, round(511 + gain / .1875)))
    with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        before = _snapshot(sock, ip)
        if baseline != before['baseline']:
            raise ValueError('Amp output gain changed. Read the amp again before applying.')
        try:
            for reg in VOLUMES:
                word = (index << 7) | (before['baseline'][f'{reg:02X}'] & 127)
                fs.bridge_write_reg(sock, ip, reg, word)
                if fs.bridge_read_reg(sock, ip, reg) != word:
                    raise RuntimeError('Output gain readback did not match.')
            result = _snapshot(sock, ip)
            result['flash_written'] = False
            return result
        except Exception:
            try:
                fs.bridge_write_reg(sock, ip, 0x11, 0x100)
                for reg in VOLUMES:
                    fs.bridge_write_reg(sock, ip, reg, before['baseline'][f'{reg:02X}'])
            finally:
                raise RuntimeError('Output gain update failed; attempted original gain restoration and left amp in HiZ. Read the amp before continuing.')
