"""Checks for the speaker console: one output, bypass bits, FIR tools and speaker list."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import amp_status
import amp_storage
import dante_return
import dante_routes
import dsp_apply
import fir_tools
import fs2105 as fs
import mixer
import presets
import server
import speakers
from test_dsp_apply import Bridge

IP = '192.168.1.50'


def gain_db(taps, hz, rate=fs.DSP_RATE):
    value = np.abs(np.exp(-2j * np.pi * hz / rate * np.arange(len(taps))) @ np.array(taps))
    return 20 * np.log10(max(value, 1e-9))


class HardwareCase(unittest.TestCase):
    def setUp(self):
        self.amp = Bridge()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for item in (patch.object(fs, 'bridge_read_reg', self.amp.read),
                     patch.object(fs, 'bridge_write_reg', self.amp.write),
                     patch.object(dsp_apply.time, 'sleep'),
                     patch.dict('os.environ', {'LOCALAPPDATA': folder.name})):
            item.start()
            self.addCleanup(item.stop)


class SingleOutputTests(unittest.TestCase):
    def test_right_path_mirrors_left_and_woofer_is_off(self):
        preset = fs.default_preset()
        preset['equalizer']['left']['bands'][0].update(type=22, fc=900, gain_db=-4, q=2)
        preset['fir']['left'] = fir_tools.design('delay', 48000, delay_tap=5)
        preset['fir']['synced'] = False
        preset['woofer']['enabled'] = True
        preset['mbdrc']['bands'][1]['thresh1'] = preset['postprocessor']['bands'][0]['thresh1'] = .125
        shaped = fs.single_output(preset)
        left, right, woofer = fs.build_rams(shaped)
        self.assertEqual(left, right)
        self.assertFalse(shaped['woofer']['enabled'])
        self.assertTrue(preset['woofer']['enabled'], 'the original must not change')

    def test_right_path_hears_the_same_input_as_left(self):
        """The chip's Right 1 is its second input, so an unequal mix has to be crossed over."""
        preset = fs.default_preset()
        preset['gain_mixer'].update(left1=0, left2=-120, signs=[1, 0, 0, 0])
        left, right, _ = fs.build_rams(fs.single_output(preset))
        self.assertEqual((left[1], left[2]), (right[2], right[1]))
        self.assertEqual(left[3:], right[3:])

    def test_stage_switches_override_band_switches(self):
        preset = fs.default_preset()
        preset['stages'] = {'dynamics': True, 'limiter': False}
        self.assertEqual({'dynamics': False, 'limiter': True}, fs.stage_bypass(preset))


class BypassTests(HardwareCase):
    def test_a_new_limiter_limits_and_a_saved_ratio_is_kept(self):
        # The chip removes this share of the overshoot: 0 is none, 1 is infinity:1.
        self.assertEqual(1.0, fs.default_preset()['postprocessor']['bands'][0]['ratio1'])
        preset = fs.default_preset()
        for stored, word in ((0.0, 0), (0.5, 0x400000), (1.0, 0x800000)):
            preset['postprocessor']['bands'][0]['ratio1'] = stored
            kept = fs.single_output(preset)['postprocessor']['bands'][0]
            self.assertEqual((stored, word), (kept['ratio1'], fs._drc_words(kept, 96000)[5]))

    def test_high_pass_presets_are_24_db_per_octave(self):
        built = {p['name']: p for p in presets.builtin_presets()}
        for hz in (80, 100, 120):
            shown = fs.response_preview(built['High-pass %d Hz' % hz], 512)
            level = lambda f: np.interp(f, shown['freq'], shown['magnitude_db'])
            self.assertAlmostEqual(-3.0, level(hz), delta=.1)
            self.assertAlmostEqual(-24.1, level(hz / 2), delta=.3)
            self.assertAlmostEqual(0.0, level(hz * 10), delta=.05)

    def test_sounds_are_targets_not_presets(self):
        targets = {t['name']: t for t in presets.sound_targets()}
        self.assertIn('Adrian House Sound v1', targets)
        self.assertFalse(set(targets) & {p['name'] for p in presets.builtin_presets()})
        for target in targets.values():
            points = np.array(target['points'])
            fs.target_response(points[:, 0], points[:, 1], target['points'])
        warm = np.array(targets['Adrian House Sound v1']['points'])
        self.assertAlmostEqual(1.5, warm[0, 1], delta=.2)
        self.assertLess(warm[-1, 1], -2.5)

    def test_bypass_bits_follow_the_request_and_level_holds(self):
        for wanted, bits in (({'dynamics': False, 'limiter': False}, 0), ({'dynamics': True, 'limiter': True}, 0x300),
                             ({'dynamics': False, 'limiter': True}, 0x100)):
            dsp_apply.apply_verified(IP, fs.default_preset(), backup_dir=self.folder, bypass=wanted)
            self.assertEqual(bits, self.amp.regs[0x40] & 0x300)
        self.assertEqual([0xAF80] * 3, [self.amp.regs[r] for r in (0x39, 0x3A, 0x3B)])


class FirDesignTests(unittest.TestCase):
    def test_filters_pass_and_stop_where_expected(self):
        low = fir_tools.design('lowpass', 48000, 2000)
        high = fir_tools.design('highpass', 48000, 2000)
        band = fir_tools.design('bandpass', 48000, 2000, 6000)
        for taps in (low, high, band):
            self.assertEqual(128, len(taps))
        self.assertAlmostEqual(0, gain_db(low, 100, 48000), delta=.2)
        self.assertLess(gain_db(low, 8000, 48000), -50)
        self.assertAlmostEqual(0, gain_db(high, 12000, 48000), delta=.2)
        self.assertLess(gain_db(high, 100, 48000), -40)
        self.assertAlmostEqual(0, gain_db(band, 4000, 48000), delta=.5)
        self.assertLess(gain_db(band, 100, 48000), -40)

    def test_bad_values_are_rejected(self):
        for args in (('lowpass', 48000, 30000), ('bandpass', 48000, 5000, 1000), ('comb', 48000)):
            with self.assertRaises(ValueError):
                fir_tools.design(*args)

    def test_eq_match_keeps_used_bands_and_reports_error(self):
        preset = fs.default_preset()
        used = preset['equalizer']['left']['bands'][0]
        used.update(type=22, fc=300, gain_db=3, q=1)
        taps = [0.0] * 128
        taps[0], taps[4] = 1.0, .3
        preset['fir']['left'] = taps
        result = fir_tools.fit_eq(preset)
        self.assertEqual(300, result['bands'][0]['fc'])
        self.assertEqual(15, len(result['bands']))
        self.assertGreater(result['used'], 0)
        self.assertLess(result['rms_error_db'], 1.5)


class FirCheckTests(HardwareCase):
    def test_zeroes_only_the_taps_then_restores_everything(self):
        before, regs = dict(self.amp.ram), {r: self.amp.regs[r] for r in dsp_apply.HARDWARE + (0x11, 0x40, 0x41)}
        fir_tools.check_start(IP)
        self.addCleanup(fir_tools.check_finish, IP)
        changed = {a for a in before if before[a] != self.amp.ram[a]}
        taps = {base + i for base in (0, 0x200) for i in range(3, 131)}
        self.assertTrue(changed <= taps)
        self.assertTrue(all(self.amp.ram[a] == 0 for a in taps))
        with self.assertRaisesRegex(ValueError, 'already running'):
            fir_tools.check_start(IP)
        self.assertTrue(fir_tools.check_finish(IP)['restored'])
        self.assertEqual(before, self.amp.ram)
        self.assertEqual(regs, {r: self.amp.regs[r] for r in regs})
        self.assertFalse(fir_tools.check_finish(IP)['restored'])

    def test_refuses_above_the_test_level(self):
        self.amp.regs[0x39] = 0xFF80
        before = dict(self.amp.ram)
        with self.assertRaisesRegex(ValueError, '-30 dB'):
            fir_tools.check_start(IP)
        self.assertEqual(before, self.amp.ram)


class StatusTests(HardwareCase):
    def test_status_and_mute(self):
        with patch.object(amp_status, '_quick_read', self.amp.read):
            status = amp_status.read_status(IP)
            self.assertEqual(('play', -30.0, True, []), (status['power'], status['output_db'], status['clock_ok'], status['faults']))
            self.assertFalse(any(reg == 5 for reg, _ in self.amp.writes))
            self.assertEqual('mute', amp_status.set_power(IP, 'mute')['power'])
            self.assertEqual([(0x11, 0x200)], self.amp.writes)

    def test_restarted_speaker_is_set_up_at_the_test_level(self):
        self.amp.regs.update({0x28: 0x0861, 0x39: 0xFF80, 0x3A: 0xFF80, 0x3B: 0xFF80, 0x18: 0x110B, 0x40: 0x8000, 0x41: 0x053F})
        with patch.object(amp_status, '_quick_read', self.amp.read):
            self.assertFalse(amp_status.read_status(IP)['ready'])
            amp_status.prepare(IP)
            status = amp_status.read_status(IP)
        self.assertEqual((True, -30.0, 'standby'), (status['ready'], status['output_db'], status['power']))
        self.assertEqual((0x11, 0x100), self.amp.writes[0])
        dsp_apply.apply_verified(IP, fs.default_preset(), backup_dir=self.folder)

    def test_offline_and_fault(self):
        with patch.object(amp_status, '_quick_read', side_effect=OSError):
            self.assertEqual([{'ip': IP, 'online': False}], amp_status.read_many([IP, IP]))
        self.amp.regs[0] = 0x0046
        with patch.object(amp_status, '_quick_read', self.amp.read):
            self.assertEqual(['Overtemperature'], amp_status.read_status(IP)['faults'])
            self.amp.regs[0] = 0x1940
            status = amp_status.read_status(IP)
        self.assertEqual((True, True, False, ['Output overcurrent', 'DC protection']),
                         (status['hot'], status['clock_ok'], status['pll_ok'], status['faults']))


class DanteInputTests(unittest.TestCase):
    """Four Dante channels mixed on the board into the one speaker."""

    def setUp(self):
        self.regs = {mixer.GAIN + i: 0x9000 if i == 0 else 0x1000 for i in range(8)}
        self.regs.update({mixer.DELAY + i: 0 for i in range(8)})
        self.regs.update({mixer.OUTPUT_2 + i: 0x9000 if i == 1 else 0x1000 for i in range(8)})
        self.regs[mixer.MODE] = 0x8000
        self.writes, self.count, self.down = [], '1', 0

        def write(_, address, word):
            self.writes.append((address, word))
            self.regs[address] = word

        def read(board, section):
            if self.down:
                self.down -= 1
                raise server.DeviceError('restarting')
            options = [{'value': str(i), 'label': str(n)} for i, n in enumerate((0, 1, 2, 4, 8, 16, 32))]
            return {'sRX': {'type': 'select', 'value': self.count, 'options': options}}

        def apply(board, section, values, baseline):
            self.writes.append(('sRX', values['sRX']))
            self.count, self.down = values['sRX'], self.restart
            if self.reset:
                self.regs.update({mixer.GAIN + i: 0x9000 if i == 0 else 0x1000 for i in range(8)})
                self.regs.update({mixer.OUTPUT_2 + i: 0x9000 if i == 1 else 0x1000 for i in range(8)})

        self.restart, self.reset = 0, False
        for item in (patch.object(mixer.Mixer, 'read', lambda _, a: self.regs[a]), patch.object(mixer.Mixer, 'write', write),
                     patch.object(server.Board, 'read', read), patch.object(server.Board, 'apply', apply), patch.object(server.time, 'sleep')):
            item.start()
            self.addCleanup(item.stop)
        self.board = server.Board.__new__(server.Board)
        self.board.ip = IP

    def test_minus_twelve_is_a_quarter_so_four_inputs_cannot_clip(self):
        self.assertEqual([mixer.db_to_word(db) for db in (0, -6, -12)], [4096, 2048, 1024])
        self.assertEqual(mixer.db_to_word(-12.1), round(4096 * 10 ** (-12.1 / 20)))

    def test_four_inputs_are_mixed_before_the_count_changes(self):
        self.restart = 3
        start = self.board.read_inputs()
        self.assertEqual((start['count'], start['offered'], start['gains_db'][:2]), (1, [1, 2, 4, 8], [0.0, None]))
        result = self.board.apply_inputs({'gains_db': [-12] * 4, 'delays': [96, 0, 48, 1440]}, start['baseline'])
        self.assertEqual([self.regs[mixer.GAIN + i] for i in range(5)], [0x8400] * 4 + [0x1000])
        self.assertEqual([self.regs[mixer.DELAY + i] for i in range(5)], [96, 0, 48, 1440, 0])
        self.assertEqual(self.writes[-1], ('sRX', '3'))
        self.assertLess(self.writes.index((mixer.GAIN, 0x8400)), self.writes.index((mixer.GAIN + 1, 0x8400)))
        self.assertIn('restarted', result['message'])

    def test_the_mix_is_set_again_when_the_board_resets_it(self):
        """Seen on 192.168.1.50: the count changed to 4 and inputs 2 to 4 went off again."""
        self.restart, self.reset = 2, True
        self.board.apply_inputs({'gains_db': [0] * 4, 'delays': [0] * 4}, self.board.read_inputs()['baseline'])
        self.assertEqual([self.regs[mixer.GAIN + i] for i in range(5)], [0x9000] * 4 + [0x1000])
        self.assertEqual(self.board.read_inputs()['doubled'], [])

    def test_dante_2_is_not_played_twice(self):
        """Heard on 192.168.1.50: Dante 2 was louder because board output 2 also reaches the speaker."""
        start = self.board.read_inputs()
        self.assertEqual(start['doubled'], [2])
        self.board.apply_inputs({'gains_db': [0] * 4, 'delays': [0] * 4}, start['baseline'])
        self.assertEqual([self.regs[mixer.OUTPUT_2 + i] & 0x8000 for i in range(8)], [0] * 8)

    def test_going_back_to_one_input_switches_the_others_off(self):
        self.board.apply_inputs({'gains_db': [-12] * 4, 'delays': [0] * 4}, self.board.read_inputs()['baseline'])
        self.board.apply_inputs({'gains_db': [0], 'delays': [0]}, self.board.read_inputs()['baseline'])
        self.assertEqual([self.regs[mixer.GAIN + i] & 0x8000 for i in range(4)], [0x8000, 0, 0, 0])
        self.assertEqual((self.regs[mixer.GAIN], self.count), (0x9000, '1'))

    def test_a_kept_mix_only_replaces_the_boards_restart_defaults(self):
        board = mixer.Mixer(IP)
        self.assertTrue(board.restore([0, -6], [0, 48]))
        self.assertEqual((self.regs[mixer.GAIN + 1], self.regs[mixer.DELAY + 1], self.regs[mixer.OUTPUT_2 + 1]), (0x8800, 48, 0x1000))
        self.writes.clear()
        self.assertFalse(board.restore([0, 0], [0, 0]))
        self.assertEqual(self.writes, [])

    def test_bad_values_and_stale_reads_change_nothing(self):
        base = self.board.read_inputs()['baseline']
        for gains in ([-12] * 3, [20], ['x'], []):
            with self.assertRaises((server.DeviceError, mixer.MixerError)):
                self.board.apply_inputs({'gains_db': gains, 'delays': [0] * len(gains)}, base)
        with self.assertRaises(mixer.MixerError):
            self.board.apply_inputs({'gains_db': [0], 'delays': [0]}, {**base, 'mode': 0})
        self.assertEqual(self.writes, [])

    def test_every_receive_channel_source_is_read(self):
        import struct
        names = b'01\0Left\0Mac\0'
        base = 12 + 40
        reply = bytes(12) + b''.join(struct.pack('!10H', n, 0, 0, s, d, base, 0, 0, 0, 0) for n, s, d in ((1, base + 3, base + 8), (2, 0, 0))) + names
        self.assertEqual(dante_routes.parse_sources(reply, 2), [
            {'channel': 1, 'source_channel': 'Left', 'source_device': 'Mac'}, {'channel': 2, 'source_channel': '', 'source_device': ''}])


class KeepAfterRestartTests(unittest.TestCase):
    def test_only_what_was_lost_is_put_back(self):
        handler, sent = server.Handler.__new__(server.Handler), []
        handler.path, handler.json = '/api/speakers/inputs', lambda data, code=200: sent.append(data)
        want = {'ip': IP, 'inputs': {'gains_db': [0], 'delays': [0]}, 'outputs': True}
        with patch.object(mixer.Mixer, 'restore', side_effect=[True, False]), \
                patch.object(server, 'read_return', side_effect=[False, True]), patch.object(server, 'set_return') as switch:
            handler.handle_speakers(want)
            handler.handle_speakers(want)
            handler.handle_speakers({'ip': IP, 'inputs': None, 'outputs': False})
        self.assertEqual([item['restored'] for item in sent], [['input mix', 'Dante outputs'], [], []])
        switch.assert_called_once_with(IP, True)


class BoardApplyTests(unittest.TestCase):
    """The board can drop its reply although it took the settings (seen when setting 2 transmit channels)."""

    def run_apply(self, takes, silent=3):
        held, calls, clock = {'sTX': '0'}, {'down': 0}, [0.0]
        field = lambda: {'sTX': {'type': 'text', 'value': held['sTX'], 'options': []}}

        def read(board, section):
            if calls['down'] > 0:
                calls['down'] -= 1
                raise server.DeviceError('no answer')
            return field()

        def request(board, path, body=None):
            if takes:
                held.update(body)
            calls['down'] = silent
            raise server.DeviceError('no answer')

        def sleep(seconds):
            clock[0] += seconds

        board = server.Board.__new__(server.Board)
        with patch.object(server.Board, 'read', read), patch.object(server.Board, 'request', request), \
                patch.object(server.time, 'sleep', sleep), patch.object(server.time, 'monotonic', lambda: clock[0]):
            return board.apply('audio', {'sTX': '2'}, {'sTX': '0'})

    def test_lost_reply_is_checked_before_reporting(self):
        self.assertEqual(self.run_apply(True)['message'], 'Settings applied and read back.')
        self.assertIn('kept some of its old settings', self.run_apply(False)['message'])

    def test_silent_board_is_reported(self):
        with self.assertRaisesRegex(server.DeviceError, 'has not answered since'):
            self.run_apply(True, silent=500)


class DanteOutputTests(HardwareCase):
    """The speaker's processed signal and its clean mix, sent back over Dante."""

    def setUp(self):
        super().setUp()
        self.amp.regs.update({0x17: 0x900B, 0x18: 0x110B})
        self.mix = {mixer.GAIN + i: 0x9000 if i < 4 else 0x1000 for i in range(8)}
        self.mix.update({mixer.DELAY + i: 0 for i in range(8)})
        self.mix.update({mixer.OUTPUT_2 + i: 0x1000 for i in range(8)})
        self.mix[mixer.MODE] = 0x8000
        self.count = {'sRX': '3', 'sTX': '0'}
        options = [{'value': str(i), 'label': str(n)} for i, n in enumerate((0, 1, 2, 4, 8, 16, 32))]

        def apply(board, section, values, baseline):
            # As seen for the receive count: the mixer goes back to its defaults.
            self.count.update(values)
            self.mix.update({mixer.GAIN + i: 0x9000 if i == 0 else 0x1000 for i in range(8)})
            self.mix[mixer.OUTPUT_2 + 1] = 0x9000

        for item in (patch.object(mixer.Mixer, 'read', lambda _, a: self.mix[a]),
                     patch.object(mixer.Mixer, 'write', lambda _, a, w: self.mix.update({a: w})),
                     patch.object(server.Board, 'read', lambda *_: {k: {'type': 'select', 'value': v, 'options': options} for k, v in self.count.items()}),
                     patch.object(server.Board, 'apply', apply), patch.object(server.time, 'sleep'),
                     patch.object(dante_routes, 'exchange', self.exchange)):
            item.start()
            self.addCleanup(item.stop)
        self.names = {}
        self.board = server.Board.__new__(server.Board)
        self.board.ip = IP

    def exchange(self, ip, request, timeout=1.5):
        if request[6:8] == b'\x20\x13':
            self.names[request[15]] = request[24:-1]
            return bytes(10)
        one, two = self.names[1] + b'\0', self.names[2] + b'\0'
        return bytes(12) + bytes([0, 1, 0, 1, 0, 24, 0, 2, 0, 2, 0, 24 + len(one)]) + one + two

    def test_on_and_off_leave_the_speaker_alone(self):
        before = dict(self.amp.regs)
        result = self.board.apply_outputs(True)
        self.assertEqual((result['on'], result['count'], self.count['sRX']), (True, 2, '3'))
        self.assertEqual((self.amp.regs[0x17], self.amp.regs[0x18]), (0x980B, 0xB70B))
        self.assertEqual(self.names, {1: b'MIXER OUT', 2: b'SPEAKER OUT'})
        self.assertNotIn('rename', result['message'])
        self.assertEqual([self.mix[mixer.GAIN + i] for i in range(5)], [0x9000] * 4 + [0x1000])
        self.assertEqual(self.mix[mixer.OUTPUT_2 + 1], 0x1000)
        self.assertEqual({0x17, 0x18}, {r for r, _ in self.amp.writes})
        self.assertFalse(self.board.apply_outputs(False)['on'])
        self.assertEqual((before, self.count['sTX']), (self.amp.regs, '0'))

    def test_other_chips_are_refused(self):
        self.amp.regs[4] = 0
        with self.assertRaises(ValueError):
            dante_return.set_return(IP, True)
        self.assertEqual([], self.amp.writes)


class SpeakerStoreTests(unittest.TestCase):
    def test_round_trip_and_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            store = speakers.SpeakerStore(Path(folder) / 'speakers.json')
            first = store.save({'ip': IP, 'name': 'House left'})
            store.save({'id': first['id'], 'tuning': fs.default_preset()})
            again = speakers.SpeakerStore(store.path).list()[0]
            self.assertEqual('House left', again['name'])
            self.assertEqual(15, len(again['tuning']['equalizer']['left']['bands']))
            for bad in ({'ip': IP}, {'ip': '8.8.8.8'}, {'name': 'x'}, {'id': 'gone', 'name': 'x'}):
                with self.assertRaises(ValueError):
                    store.save(bad)
            store.remove(first['id'])
            self.assertEqual([], store.list())

    def test_damaged_list_is_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            store = speakers.SpeakerStore(Path(folder) / 'speakers.json')
            store.path.write_text('{broken')
            self.assertEqual([], store.list())
            self.assertEqual('{broken', store.path.with_suffix('.damaged.json').read_text())


if __name__ == '__main__':
    unittest.main()
