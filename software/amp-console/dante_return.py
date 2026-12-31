"""What the amplifier chip sends back to the board for its Dante transmit channels.

The chip's DOUT pin feeds the board's serial audio input. Its first two slots reach
Dante transmit 1 and 2 through the board's input mixer, which is one-to-one by default.
Register choices come from the FS2105SE datasheet (I2SCTRL 17h, I2SSET 18h).
"""
import socket

import fs2105 as fs
from dsp_apply import LOCK

I2SCTRL, I2SSET = 0x17, 0x18
DATA_OUT = 0x0800  # I2SDOE: drive DOUT
SOURCES = 0xFF80   # right source, left source, swap; the bits below set clocks and framing
CLOCK_FLAG = 0x0001  # reports the bit clock, so it is never compared

# The speaker plays the chip's left path. The app mirrors every tuning to the right path,
# which reaches no speaker, so the right path supplies the processed signal (after volume)
# and the left slot carries the untouched input.
MIXER_AND_SPEAKER = 0xB700
NAMES = ("MIXER OUT", "SPEAKER OUT")
IDLE = 0x1100  # chip default sources


def _state(control, sources):
    return bool(control & DATA_OUT) and sources & SOURCES == MIXER_AND_SPEAKER


def _open(ip):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(.5)
    return sock


def read_return(ip):
    """True when the chip sends the processed signal and the mix back to the board."""
    with LOCK, _open(ip) as sock:
        return _state(fs.bridge_read_reg(sock, ip, I2SCTRL), fs.bridge_read_reg(sock, ip, I2SSET))


def set_return(ip, on):
    """Start or stop the return. Changes no level, coefficient or speaker setting."""
    with LOCK, _open(ip) as sock:
        def read(reg):
            return fs.bridge_read_reg(sock, ip, reg)
        if read(3) != 0x2019 or read(4) != 0xFFC1:
            raise ValueError("Dante outputs are supported on FS2105SE revision FFC1 only.")
        control, sources = read(I2SCTRL), read(I2SSET)
        wanted = [(I2SSET, sources & ~SOURCES | (MIXER_AND_SPEAKER if on else IDLE)),
                  (I2SCTRL, control | DATA_OUT if on else control & ~DATA_OUT)]
        # Choose the signal before the pin goes live, and stop the pin before letting go of it.
        for reg, word in wanted if on else wanted[::-1]:
            fs.bridge_write_reg(sock, ip, reg, word)
        for reg, word in wanted:
            if (read(reg) ^ word) & ~(CLOCK_FLAG if reg == I2SSET else 0):
                raise RuntimeError("The amplifier did not keep the Dante output setting.")
