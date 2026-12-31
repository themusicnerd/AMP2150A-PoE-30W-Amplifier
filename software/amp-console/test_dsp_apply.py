"""Regression checks for audible failure modes of volatile preset Apply."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dsp_apply as app
import fs2105 as fs


class Bridge:
    def __init__(self):
        self.regs = {r: 0 for r in app.REGISTERS}
        self.regs.update({0: 0x42, 3: 0x2019, 4: 0xFFC1, 6: 2, 0x11: 0x300,
                          0x28: 0xF891, 0x17: 0x900B, 0x18: 0x111B,
                          0x39: 0xAF80, 0x3A: 0xAF80, 0x3B: 0xAF80,
                          0x40: 0x8304, 0x41: 0x103F})
        self.ram = {b+i: (i*1237+1) & fs.RAM_MASK for n,b in app.BASES.items() for i in range(app.COUNTS[n])}
        self.pointer = 0
        self.writes = []
        self.fail_once = False

    def write(self, sock, ip, reg, value):
        self.writes.append((reg, value))
        if reg == 0x46: self.pointer = value
        elif reg == 0x42:
            self.ram[self.pointer] = (self.ram[self.pointer] & 0x3FF0000) | value
        elif reg == 0x43:
            self.ram[self.pointer] = (self.ram[self.pointer] & 0xFFFF) | (value << 16)
        self.regs[reg] = value
        if reg == 0x11: self.regs[6] = 0 if value == 0x100 else 2

    def read(self, sock, ip, reg):
        if reg in (0x44, 0x45):
            value = self.ram[self.pointer]
            self.pointer += 1  # Split read transactions require re-addressing.
            if self.fail_once and any(r == 0x42 for r,v in self.writes):
                self.fail_once = False
                value ^= 1
            return (value & 0xFFFF) if reg == 0x44 else (value >> 16)
        return self.regs[reg]


class ApplyTests(unittest.TestCase):
    def run_apply(self, bridge, directory):
        with patch.object(fs, 'bridge_read_reg', bridge.read), patch.object(fs, 'bridge_write_reg', bridge.write), patch.object(app.time, 'sleep'):
            return app.apply_verified('192.168.1.50', fs.default_preset(), backup_dir=directory)

    def test_preserves_hardware_and_validates_all_words(self):
        b = Bridge(); before = {r:b.regs[r] for r in app.HARDWARE}
        comp = {base+i:b.ram[base+i] for base in (0,0x200) for i in app.COMPENSATION}
        with tempfile.TemporaryDirectory() as d:
            result = self.run_apply(b, d)
            backup = json.loads(Path(result['backup']).read_text())
            self.assertEqual(654, sum(map(len, backup['ram'].values())))
            self.assertTrue(result['verified'])
            self.assertEqual(654, result['words_verified'])
        self.assertEqual(before, {r:b.regs[r] for r in app.HARDWARE})
        self.assertEqual(comp, {a:b.ram[a] for a in comp})
        self.assertFalse(any(r in (0x10, 0x39, 0x3A, 0x3B) for r,v in b.writes))
        self.assertEqual(0x300, b.regs[0x11])
        self.assertTrue(b.regs[0x41] & 0x1100)

    def test_one_bad_readback_is_tried_again(self):
        b = Bridge(); b.fail_once = True
        with tempfile.TemporaryDirectory() as d:
            result = self.run_apply(b, d)
        self.assertEqual((True, 1), (result['verified'], result['words_retried']))
        self.assertEqual(0x300, b.regs[0x11])

    def stuck(self, bridge, value, after=None):
        """A word that will not take the new value, and stays wrong for the restore too if asked."""
        write = bridge.write
        def stubborn(sock, ip, reg, new):
            write(sock, ip, reg, new)
            if reg == 0x43 and bridge.pointer == 262 and (after or bridge.ram[262] != value): bridge.ram[262] = after or value
        bridge.write = stubborn

    def test_an_undone_send_goes_back_to_playing(self):
        b = Bridge(); before = dict(b.ram); self.stuck(b, before[262])
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, 'earlier tuning is back'):
                self.run_apply(b, d)
            result = json.loads(next(Path(d).glob('*-result.json')).read_text())
            self.assertTrue(result['rollback_verified'])
            self.assertEqual([262], result['mismatches']['left'])
        self.assertEqual(before, b.ram)
        self.assertEqual((0x300, 0xAF80), (b.regs[0x11], b.regs[0x39]))

    def test_an_undone_send_stays_quiet_after_a_fault(self):
        b = Bridge(); self.stuck(b, b.ram[262]); read = b.read
        b.read = lambda s, ip, r: 0x46 if r == 0 and any(reg == 0x42 for reg, _ in b.writes) else read(s, ip, r)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, 'output is off'):
                self.run_apply(b, d)
        self.assertEqual(0x100, b.regs[0x11])

    def test_a_failed_restore_stays_quiet(self):
        b = Bridge(); before = dict(b.ram); self.stuck(b, 0, after=0x155)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(RuntimeError, 'readback failed'):
                self.run_apply(b, d)
            result = json.loads(next(Path(d).glob('*-result.json')).read_text())
            self.assertIn('did not verify', result['rollback_error'])
        self.assertNotEqual(before, b.ram)
        self.assertEqual(0x100, b.regs[0x11])
        self.assertEqual(0xAF80, b.regs[0x39])

    def test_unsupported_device_has_no_writes(self):
        b = Bridge(); b.regs[4] = 0x1234
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): self.run_apply(b, d)
        self.assertEqual([], b.writes)

    def test_se_nonunity_fir_is_rejected_before_writes(self):
        b = Bridge()
        preset = fs.default_preset()
        preset['fir']['left'] = fs.design_windowed_sinc(128, fs.DSP_RATE, 1000)
        with tempfile.TemporaryDirectory() as d:
            with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write):
                with self.assertRaisesRegex(ValueError, 'FIR playback is not verified'):
                    app.apply_verified('192.168.1.50', preset, backup_dir=d)
        self.assertEqual([], b.writes)

    def test_fir_warning_optin_allows_verified_ram_only_at_minus30(self):
        b = Bridge(); preset = fs.default_preset()
        preset['fir']['left'] = fs.design_windowed_sinc(128, fs.DSP_RATE, 1000)
        with tempfile.TemporaryDirectory() as d:
            with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write), patch.object(app.time, 'sleep'):
                result = app.apply_verified('192.168.1.50', preset, backup_dir=d, allow_unverified_fir=True)
        self.assertTrue(result['verified']); self.assertTrue(result['unverified_fir_test'])
        self.assertFalse(result['flash_written'])
        self.assertEqual(0xAF80, b.regs[0x39])

    def test_fir_optin_requires_minus30_without_writes(self):
        b = Bridge(); b.regs[0x39] = 0xFF80
        preset = fs.default_preset(); preset['fir']['left'][0] = .5
        with tempfile.TemporaryDirectory() as d:
            with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write):
                with self.assertRaisesRegex(ValueError, '-30 dB'):
                    app.apply_verified('192.168.1.50', preset, backup_dir=d, allow_unverified_fir=True)
        self.assertEqual([], b.writes)


if __name__ == '__main__': unittest.main()
