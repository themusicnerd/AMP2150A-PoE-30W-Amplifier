import unittest
from unittest.mock import patch
import amp_levels
import fs2105 as fs
from test_dsp_apply import Bridge


class OutputLevelTests(unittest.TestCase):
    def test_read_decodes_dac_attenuation_without_writes(self):
        b = Bridge()
        with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write):
            levels = amp_levels.read_levels('192.168.1.50')
        self.assertEqual([-30., -30., -30.], [c['gain_db'] for c in levels['channels']])
        self.assertEqual(['0x39', '0x3A', '0x3B'], [c['register'] for c in levels['channels']])
        self.assertEqual('Play', levels['power'])
        self.assertEqual([], b.writes)

    def test_output_change_touches_only_dac_registers(self):
        b = Bridge()
        with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write):
            levels = amp_levels.read_levels('192.168.1.50')
            result = amp_levels.apply_level('192.168.1.50', -30, levels['baseline'])
        self.assertFalse(result['flash_written'])
        self.assertEqual([(0x39, 0xAF80), (0x3A, 0xAF80), (0x3B, 0xAF80)], b.writes)
        self.assertEqual(0x300, b.regs[0x11])

    def test_stale_read_refuses_volume_change(self):
        b = Bridge()
        with patch.object(fs, 'bridge_read_reg', b.read), patch.object(fs, 'bridge_write_reg', b.write):
            with self.assertRaisesRegex(ValueError, 'changed'):
                amp_levels.apply_level('192.168.1.50', -10, {})
        self.assertEqual([], b.writes)


if __name__ == '__main__': unittest.main()
