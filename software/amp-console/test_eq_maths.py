"""Checks the EQ and DSP words against what each filter is supposed to do."""
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

import fs2105 as fs

RATE = 96000


def level(coefs, hz):
    z = np.exp(-2j * np.pi * hz / RATE)
    b0, b1, b2, a1, a2 = coefs
    return 20 * math.log10(max(abs((b0 + b1 * z + b2 * z * z) / (1 + a1 * z + a2 * z * z)), 1e-9))


class FilterTests(unittest.TestCase):
    def check(self, ftype, wanted, gain=0.0, q=0.707, ripple=1.0, fc=1000):
        coefs = fs.calc_eq_coefs(fc, RATE, gain, q, ftype, ripple)
        for hz, db in wanted.items():
            self.assertAlmostEqual(db, level(coefs, hz), delta=0.05, msg=f'type {ftype} at {hz} Hz')

    def test_passes_sit_at_their_corner_level(self):
        for low, high, corner in ((0, 2, -3.01), (1, 3, -3.01), (14, 17, -4.77), (15, 18, -6.02)):
            self.check(low, {5: 0, 1000: corner})
            self.check(high, {47000: 0, 1000: corner})
            self.check(low, {5: 6, 1000: corner + 6}, gain=6)

    def test_chebyshev_ripples_by_ten_db_per_unit(self):
        self.check(16, {5: -1.0, 1000: -1.0}, ripple=0.1)
        self.check(19, {47000: -1.0, 1000: -1.0}, ripple=0.1)

    def test_shelves_and_peaks_reach_their_gain(self):
        for ftype, gain in ((4, 9), (5, -9), (20, 9), (20, -9)):
            self.check(ftype, {5: 0, 47000: gain}, gain=gain)
        for ftype, gain in ((6, 9), (7, -9), (21, 9), (21, -9)):
            self.check(ftype, {5: gain, 47000: 0}, gain=gain)
        for ftype, gain in ((8, 9), (9, -9), (22, 9), (22, -9)):
            self.check(ftype, {5: 0, 1000: gain, 47000: 0}, gain=gain, q=2)

    def test_the_rest(self):
        self.check(10, {1000: 0}, q=3)
        self.check(11, {5: 0, 1000: -180, 47000: 0}, q=3)
        self.check(12, {5: 0, 1000: 0, 9000: 0}, q=3)
        self.assertEqual([1.0, 0.0, 0.0, 0.0, 0.0], fs.calc_eq_coefs(1000, RATE, 6, 1, 13))
        self.assertEqual([0.0] * 5, fs.calc_eq_coefs(1000, RATE, 0, 1, 30))


class LayoutTests(unittest.TestCase):
    def test_every_block_has_its_place(self):
        preset = fs.default_preset()
        left, right, woofer = fs.build_rams(preset)
        self.assertEqual((308, 308, 38), (len(left), len(right), len(woofer)))
        self.assertEqual([1 << 23] + [0] * 127, left[3:131])
        self.assertEqual([1 << 22, 0, 0, 0, 0] * 15, left[131:206])
        self.assertEqual(((1 << 26) - 1,) * 3, (left[307], right[307], woofer[37]))

    def test_the_limiter_does_not_turn_the_signal_down(self):
        # This chip ignores writes to the filter that would have to give the level back.
        preset = fs.default_preset()
        off = fs.build_rams(preset)[0]
        preset['postprocessor']['bands'][0]['enabled'] = True
        on = fs.build_rams(preset)[0]
        self.assertEqual([288], [i for i, (a, b) in enumerate(zip(off, on)) if a != b])
        self.assertEqual(1 << 18, on[287])

    def test_thresholds_use_the_se_grid(self):
        def db(word):
            self.assertTrue(word & 0x800)
            return -125.8125 + .1875 * (word & 0x7FF)
        preset = fs.default_preset()
        drc = preset['postprocessor']['bands'][0]
        drc['thresh1'], drc['thresh2'] = fs.threshold_index(-24), fs.threshold_index(-60)
        left = fs.build_rams(preset)[0]
        self.assertEqual((-24, -60), (db(left[291]), db(left[292])))
        drc['type1'] = drc['type2'] = 0
        left = fs.build_rams(preset)[0]
        self.assertEqual((800 | 0x800, 0x800), (left[291], left[292]))

    def test_an_imported_se_project_keeps_its_thresholds(self):
        project = ('<P><Settings><DeviceRevId>%d</DeviceRevId></Settings><Preset name="x"><PresetDevice><FsEffectSettings>'
                   '<Postprocessor>%s</Postprocessor></FsEffectSettings></PresetDevice></Preset></P>')
        band = '<Band><DrcThreshIndex1>607</DrcThreshIndex1><DrcThreshIndex2>287</DrcThreshIndex2></Band>'
        for revision, node, expected in ((0xFFA0, band, (447, 127)), (0, band, (607, 287)), (0xFFA0, '<Band/>', (447, 127))):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'p.xml'
                path.write_text(project % (revision, node), encoding='utf-8')
                drc = fs.preset_from_xml(path)['postprocessor']['bands'][0]
            self.assertEqual(expected, (drc['thresh1'], drc['thresh2']))


if __name__ == '__main__':
    unittest.main()
