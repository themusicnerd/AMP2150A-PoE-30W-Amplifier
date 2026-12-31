"""Checks that the suggested EQ stays inside the correction limits."""
import base64
import unittest

import numpy as np

import fs2105 as fs


def small_speaker(freq):
    """An 8-inch style roll-off: 24 dB per octave below 90 Hz, with a bump and a dip."""
    drop = -10 * np.log10(1 + (90 / freq) ** 8)
    return drop + 5 * np.exp(-np.log2(freq / 1500) ** 2 * 8) - 5 * np.exp(-np.log2(freq / 400) ** 2 * 8)


def response(bands, freq):
    total = np.zeros_like(freq)
    for band in bands:
        total += 20 * np.log10(np.abs(fs._band_response(band, freq, fs.DSP_RATE)))
    return total


FREQ = np.geomspace(20, 20000, 600)


class RangeTest(unittest.TestCase):
    def test_bass_the_speaker_cannot_play_is_left_alone(self):
        for low, high in ((100, 16000), (60, 16000), (350, 8000)):
            bands, _ = fs.suggest_eq(FREQ, small_speaker(FREQ), {'min_hz': low, 'max_hz': high}, fs.DSP_RATE)
            eq = response(bands, FREQ)
            outside = (FREQ < low / 2 ** .5) | (FREQ > high * 2 ** .5)
            self.assertLess(np.abs(eq[outside]).max(), .6, (low, high))
            self.assertLess(eq.max(), 6.6)
            self.assertLessEqual(len(bands), 13)

    def test_it_still_corrects_inside(self):
        measured = small_speaker(FREQ)
        bands, target = fs.suggest_eq(FREQ, measured, {'min_hz': 150, 'max_hz': 16000}, fs.DSP_RATE)
        inside = (FREQ > 200) & (FREQ < 12000)
        before, after = (measured - target)[inside], (measured + response(bands, FREQ) - target)[inside]
        self.assertGreater(np.abs(before).max(), 4)
        self.assertLess(np.abs(after).max(), 1.5)

    def test_an_imported_file_follows_the_limits_and_target(self):
        text = '\n'.join(f'{f},{m}' for f, m in zip(FREQ, small_speaker(FREQ)))
        data = base64.b64encode(text.encode()).decode()
        options = {'min_hz': 150, 'max_hz': 10000, 'target_points': [[20, 0], [1000, 0], [4000, -6], [20000, -6]]}
        eq = response(fs.analyze_measurement(fs.default_preset(), 'sweep.csv', data, options)['bands'], FREQ)
        self.assertLess(np.abs(eq[FREQ < 100]).max(), .6)
        self.assertAlmostEqual(np.interp(6000, FREQ, eq), -6, delta=2)


if __name__ == '__main__':
    unittest.main()
