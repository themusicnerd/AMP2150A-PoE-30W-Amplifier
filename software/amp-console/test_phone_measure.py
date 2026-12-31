"""Checks for sweeping through the network source with a phone as the microphone."""
import threading
import time
import unittest
from unittest import mock

import numpy as np

import audio_io
import dante_routes
import network_output
import phone_mic as pm


class FakeSession:
    """Paces packets by this computer's clock and keeps what was sent."""
    def __init__(self, group, port, channels=1, interface=None, peer=None, stop=None, allow_gaps=False):
        self.info = {'channels': channels}
        self.stop, self.gaps, self.packets = stop or threading.Event(), 0, []

    def __enter__(self):
        self.next = time.perf_counter()
        return self

    def __exit__(self, *_):
        pass

    def send(self, payload):
        self.next += .001
        time.sleep(max(0, self.next - time.perf_counter()))
        self.packets.append(payload)
        return True

    def snapshot(self):
        return {}


CONFIG = {'interface_ip': '192.168.1.5', 'target_ip': '192.168.1.9'}


def flow(origin, session, *slots):
    return {'identity': {'origin_ip': origin, 'session_id': session}, 'mapping': [list(slot) for slot in slots]}


class NetworkSourceTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(network_output, 'Session', FakeSession)
        patch.start()
        self.addCleanup(patch.stop)
        self.source = network_output.TestSource()
        patch = mock.patch.object(network_output, 'SOURCE', self.source)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.source.stop)

    def start(self):
        self.source.start(CONFIG)
        for _ in range(100):
            if self.source.state != 'waiting':
                break
            time.sleep(.02)
        self.assertEqual(self.source.state, 'on')

    def test_a_sweep_uses_the_running_source_and_leaves_routing_alone(self):
        self.start()
        session = self.source.session
        sound = np.full(480, .5)
        with mock.patch.object(network_output.ROUTES, 'capture', side_effect=AssertionError('routing touched')):
            audio_io.send_aes67(sound, 48000, '239.69.83.67', 5004, config=CONFIG)
        wanted = audio_io._pcm24_payload(sound, 1).tobytes()
        self.assertIn(wanted, b''.join(session.packets))
        time.sleep(.05)
        self.assertEqual(self.source.state, 'on')
        self.assertEqual(session.packets[-1], bytes(144))      # silent again, still connected

    def test_an_interrupted_stream_fails_the_sweep(self):
        self.start()
        session = self.source.session
        send = session.send

        def slip(payload):
            session.gaps += 1
            return send(payload)
        with mock.patch.object(session, 'send', slip), self.assertRaisesRegex(RuntimeError, 'interrupted'):
            audio_io.send_aes67(np.zeros(480), 48000, '239.69.83.67', 5004, config=CONFIG)

    def test_which_inputs_it_reaches(self):
        self.start()
        ours = self.source.info
        route = {'flows': [flow(ours['origin_ip'], ours['session_id'], [3, 5]), flow('192.168.1.7', 1, [2])],
                 'sources': [{'channel': i, 'source_channel': 'Left' if i == 1 else '', 'source_device': 'Mac' if i == 1 else ''} for i in range(1, 9)]}
        self.assertEqual(dante_routes.connected_inputs(route, ours), [3, 5])
        with mock.patch.object(network_output, 'read_route', return_value=route):
            found = self.source.check('192.168.1.9')
        self.assertEqual((found['inputs'], found['channels'], found['taken']), ([3, 5], 8, [2, 3, 5]))
        self.assertEqual([item['channel'] for item in found['others']], [1])


class PhoneCaptureTest(unittest.TestCase):
    def phone(self, mic, rate, sound):
        """A phone that follows commands and records what it is given."""
        def run():
            client, recording = 'phone-one', 0
            while not self.done.is_set():
                mic.allow(mic.token, client)
                reply = mic.status({'level': -20, 'recording': recording})
                if reply['command'] == 'record':
                    recording = reply['id']
                elif reply['command'] == 'send' and recording:
                    mic.receive(recording, rate, 0, sound.astype('<f4').tobytes())
                    recording = 0
                time.sleep(.02)
        self.done = threading.Event()
        mic.allow(mic.token, 'phone-one')
        mic.hello({'name': 'Test phone', 'settings': {'echoCancellation': False, 'autoGainControl': True}})
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.done.set)

    def sweep(self, sound, rate):
        mic = pm.PhoneMic()
        self.phone(mic, rate, sound)
        params = {'input_device': 'phone', 'output_device': 0, 'duration': .5, 'options': {'min_hz': 350, 'max_hz': 16000}}
        import fs2105
        with mock.patch.object(audio_io, 'play_samples', return_value={}):
            return audio_io.measure_live(fs2105.default_preset(), params, mic.capture)

    def test_a_44100_phone_measures_a_flat_speaker_flat(self):
        rate = 44100
        sweep = audio_io.make_sweep(rate, .5, 20, 20000, -12) * .2
        result = self.sweep(np.concatenate([np.zeros(rate // 2), sweep, np.zeros(rate // 2)]), rate)
        self.assertLess(max(result['magnitude_db']) - min(result['magnitude_db']), 1)
        self.assertEqual(result['io']['phone_rate'], rate)
        self.assertIn('automatic gain', result['warnings'][0])

    def test_noise_is_not_reported_as_a_measurement(self):
        noise = np.random.default_rng(3).normal(0, .05, 48000 * 2)
        with self.assertRaisesRegex(ValueError, 'did not hear'):
            self.sweep(noise, 48000)

    def test_a_missing_phone_is_reported(self):
        with self.assertRaisesRegex(ValueError, 'Connect a phone'):
            pm.PhoneMic().capture('phone', 1, 0, 0, 2, 'both', np.zeros(10), 48000)


class LinkTest(unittest.TestCase):
    def test_nothing_listens_until_opened(self):
        link = pm.PhoneLink()
        self.assertFalse(link.state()['open'])
        with self.assertRaises(ValueError):
            link.qr('192.168.1.5')


if __name__ == '__main__':
    unittest.main()
