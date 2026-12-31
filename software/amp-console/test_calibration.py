"""A mic calibration file must cancel the mic's own response, not add to it."""
import unittest

import numpy as np

import audio_io

RATE = 48000
CAL = '''"Sens Factor =-1.2dB, SERNO: 0000000"
20 -4 20
200 0 0
1000 0 0
10000 3 -30
20000 6 -60
'''


class CalibrationTest(unittest.TestCase):
    def test_known_mic_error_is_removed(self):
        nfft = 16384
        f = np.fft.rfftfreq(nfft, 1 / RATE)
        rows = np.array([[float(x) for x in line.split()] for line in CAL.splitlines()[1:]])
        log_f = np.log(np.maximum(f, 1))
        db, phase = (np.interp(log_f, np.log(rows[:, 0]), rows[:, i]) for i in (1, 2))
        mic = 10 ** (db / 20) * np.exp(1j * np.radians(phase))
        # A flat speaker heard through this mic. The delay keeps the impulse whole.
        recorded = np.fft.irfft(mic * np.exp(-2j * np.pi * f * 4096 / RATE), nfft)

        fixed = audio_io.apply_calibration(recorded, RATE, audio_io.parse_calibration(CAL))

        used = (f >= 50) & (f <= 18000)
        before = 20 * np.log10(np.abs(np.fft.rfft(recorded))[used])
        spectrum = np.fft.rfft(np.roll(fixed, -4096))[used]
        self.assertGreater(np.max(np.abs(before)), 3)
        self.assertLess(np.max(np.abs(20 * np.log10(np.abs(spectrum)))), .1)
        self.assertLess(np.max(np.abs(np.degrees(np.angle(spectrum)))), 1)


if __name__ == '__main__':
    unittest.main()
