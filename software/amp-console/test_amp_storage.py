import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import fs2105 as fs
import amp_storage as storage
from test_dsp_apply import Bridge


class StorageTests(unittest.TestCase):
    def test_boot_commands_preserve_hardware_and_use_explicit_addresses(self):
        b = Bridge()
        snapshot = {'registers': {f'{r:02X}':v for r,v in b.regs.items()},
                    'ram': {n:[b.ram[base+i] for i in range(storage.COUNTS[n])]
                            for n,base in storage.BASES.items()}}
        commands = storage.saved_commands(snapshot).splitlines()
        self.assertEqual('w 68 11 0100', commands[0])
        self.assertIn('w 68 28 f891', commands)
        for r in ('39','3a','3b'): self.assertIn(f'w 68 {r} af80', commands)
        self.assertFalse(any(c.startswith('w 68 10 ') for c in commands))
        self.assertEqual(640 + storage.COLD_START_WORDS, sum(c.startswith('w 68 42 ') for c in commands))
        self.assertIn('w 68 46 0003', commands)
        self.assertEqual('w 68 11 0300', commands[-2])

    def test_words_lost_in_a_cold_start_are_written_again(self):
        b = Bridge()
        ram = {n: [b.ram[base+i] for i in range(storage.COUNTS[n])] for n, base in storage.BASES.items()}
        commands = storage.saved_commands({'registers': {f'{r:02X}': v for r, v in b.regs.items()}, 'ram': ram}).splitlines()
        loaded, pointer, ignored = {}, 0, 131 * 3
        for command in commands:
            parts = command.split()
            if parts[0] != 'w' or parts[2] not in ('46', '42', '43'): continue
            if ignored: ignored -= 1; continue   # the chip is not listening yet
            value = int(parts[3], 16)
            if parts[2] == '46': pointer = value
            else: loaded[pointer] = loaded.get(pointer, 0) | (value if parts[2] == '42' else value << 16)
        for name, base in storage.BASES.items():
            for i, word in enumerate(ram[name]):
                if name == 'woofer' or not 299 <= i <= 305: self.assertEqual(word, loaded[base + i])
        self.assertEqual('w 68 11 0300', commands[-2])
        self.assertFalse(any(c.startswith('w 68 11 ') for c in commands[1:-2]))

    def test_persistent_fir_is_refused_before_capture(self):
        p = fs.default_preset(); p['fir']['left'][0] = .5
        with patch.object(storage, 'capture_live') as capture:
            with self.assertRaisesRegex(ValueError, 'RAM-only'):
                storage.write_saved('192.168.1.50', p)
            capture.assert_not_called()

    def test_flash_write_uses_matching_live_snapshot_without_real_transport(self):
        p = fs.default_preset(); b = Bridge(); b.regs[0x41] = 0x113F
        blocks = dict(zip(storage.BASES, fs.build_rams(p)))
        snapshot = {'registers': {f'{r:02X}':v for r,v in b.regs.items()}, 'ram': blocks}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(storage, 'capture_live', return_value=snapshot), patch.object(storage, '_path', return_value=Path(d)/'before.json'), patch.object(fs, 'erase_flash') as erase, patch.object(fs, 'flash_acd', return_value={'flash':True}) as flash:
                result = storage.write_saved('192.168.1.50', p)
                erase.assert_called_once()
                flash.assert_called_once()
                self.assertTrue(result['ram_verified'])
                self.assertFalse(result['boot_replay_verified'])
                self.assertTrue(Path(result['backup']).exists())

    def save(self, change=None, **options):
        p = fs.default_preset(); b = Bridge(); b.regs[0x41] = 0x113F
        b.regs.update(change or {})
        snapshot = {'registers': {f'{r:02X}': v for r, v in b.regs.items()}, 'ram': dict(zip(storage.BASES, fs.build_rams(p)))}
        calls = []
        with tempfile.TemporaryDirectory() as d, patch.object(storage, 'capture_live', return_value=snapshot), \
                patch.object(storage, '_path', return_value=Path(d)/'before.json'), \
                patch.object(fs, 'erase_flash', side_effect=lambda ip: calls.append('erase')), \
                patch.object(fs, 'flash_acd', side_effect=lambda ip, acd: calls.append('write') or {}):
            try: storage.write_saved('192.168.1.50', p, **options)
            except ValueError as error: calls.append(str(error))
        return calls

    def test_save_needs_the_agreed_level_and_a_playing_speaker(self):
        loud = {0x39: 0xFF80, 0x3A: 0xFF80, 0x3B: 0xFF80}
        self.assertIn('level changed', self.save(loud)[0])
        self.assertEqual(['erase', 'write'], self.save(loud, startup_db=0))
        self.assertIn('Unmute', self.save({0x11: 0x200})[0])

    def test_older_saves_are_erased_before_writing(self):
        self.assertEqual(['erase', 'write'], self.save())
        self.assertNotIn('erase', self.save({0x28: 0x0861}))

    def test_full_memory_is_reported_as_such(self):
        reply = bytes([0xAA, 0, 7, 1, 0x84, 0, 0xA0, 0])
        with patch.object(fs.socket, 'socket') as factory:
            factory.return_value.__enter__.return_value.recvfrom.return_value = (reply, None)
            with self.assertRaises(fs.FlashFull):
                fs.flash_acd('192.168.1.50', fs.cfg_to_acd('w 68 11 0100\n'))

    def test_reboot_read_failure_still_attempts_live_restore(self):
        b = Bridge(); snapshot = {'registers':{f'{r:02X}':v for r,v in b.regs.items()},'ram':{}}
        with tempfile.TemporaryDirectory() as d:
            with patch.object(storage,'capture_live',return_value=snapshot), patch.object(storage,'_path',return_value=Path(d)/'before.json'), patch.object(fs,'reboot_amp',side_effect=OSError('test failure')), patch.object(storage,'restore_live') as restore:
                with self.assertRaises(OSError): storage.read_saved('192.168.1.50')
                restore.assert_called_once_with('192.168.1.50',snapshot)


if __name__ == '__main__': unittest.main()
