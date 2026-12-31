"""Checks for the phone microphone: pairing, certificate and recording verdicts."""
import json
import ssl
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

import phone_mic as pm


def heard(rate=48000, gain=.3, late=.8, noise=1e-4):
    """The test signal as an honest phone would record it."""
    signal = np.concatenate([np.zeros(int(late * rate)), pm.test_signal(rate), np.zeros(rate // 2)]) * gain
    return signal + np.random.default_rng(1).normal(0, noise, len(signal))


OFF = {'echoCancellation': False, 'noiseSuppression': False, 'autoGainControl': False}


def states(result):
    return {item['name']: item['state'] for item in result['checks']}


class AnalysisTest(unittest.TestCase):
    def test_clean_recording_passes_at_both_phone_rates(self):
        for rate in (44100, 48000):
            result = pm.analyse(heard(rate), rate, 0, OFF)
            self.assertEqual(result['verdict'], 'good', result['checks'])
            band = [db for hz, db in zip(result['frequencies'], result['magnitude_db']) if 300 < hz < 16000]
            self.assertLess(max(band) - min(band), 1)

    def test_automatic_gain_is_caught(self):
        rate, sound = 48000, heard()
        quiet = slice(int(.8 * rate), int(2.75 * rate))     # up to the end of the quiet tone
        sound[quiet] *= 2.5
        self.assertEqual(states(pm.analyse(sound, rate, 0, OFF))['Volume processing'], 'bad')

    def test_noise_reduction_is_caught(self):
        rate, sound = 48000, heard()
        first = int(2.8 * rate)
        count = int(pm.TONE_SECONDS * rate)
        sound[first:first + count] *= np.linspace(1, .4, count)
        self.assertEqual(states(pm.analyse(sound, rate, 0, OFF))['Noise reduction'], 'bad')

    def test_other_faults(self):
        self.assertEqual(pm.analyse(np.zeros(48000 * 8), 48000)['verdict'], 'bad')
        noise = np.random.default_rng(2).normal(0, .05, 48000 * 9)
        self.assertEqual(states(pm.analyse(noise, 48000)), {'Sound': 'bad'})
        self.assertEqual(states(pm.analyse(np.clip(heard(gain=8), -1, 1), 48000, 0, OFF))['Level'], 'bad')
        self.assertEqual(states(pm.analyse(heard(), 48000, 480, OFF))['Dropouts'], 'bad')
        self.assertEqual(states(pm.analyse(heard(), 48000, 0, {**OFF, 'autoGainControl': True}))['Browser settings'], 'bad')
        self.assertEqual(states(pm.analyse(heard(), 48000))['Browser settings'], 'warn')


class PairingTest(unittest.TestCase):
    def test_one_phone_per_code(self):
        mic = pm.PhoneMic()
        self.assertFalse(mic.allow('wrong', 'phone-one'))
        self.assertTrue(mic.allow(mic.token, 'phone-one'))
        self.assertFalse(mic.allow(mic.token, 'phone-two'))
        old = mic.token
        mic.new_code()
        self.assertFalse(mic.allow(old, 'phone-one'))
        mic.made -= pm.CODE_SECONDS + 1
        self.assertFalse(mic.allow(mic.token, 'phone-one'))

    def test_a_lost_phone_ends_the_test(self):
        mic = pm.PhoneMic()
        mic.allow(mic.token, 'phone-one')
        mic.start()
        mic.seen -= pm.QUIET_SECONDS + 1
        self.assertEqual(mic.snapshot()['phase'], 'failed')

    def test_a_stalled_test_ends(self):
        mic = pm.PhoneMic()
        mic.allow(mic.token, 'phone-one')
        mic.start()
        self.assertEqual(mic.snapshot()['phase'], 'starting')
        mic.began -= pm.MAX_SECONDS + 11
        self.assertEqual(mic.snapshot()['phase'], 'failed')


class ServerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.mic = pm.PhoneMic()
        self.server = pm.PhoneServer(self.mic, 0, self.folder)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f'https://{self.server.addresses[0]}:{self.server.server_port}'
        # Trusting only this certificate also proves that it covers the address.
        trust = ssl.create_default_context(cadata=(self.folder / 'certificate.pem').read_text().split('-----END PRIVATE KEY-----')[1])
        trust.verify_flags &= ~ssl.VERIFY_X509_STRICT
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=trust))

    def post(self, path, data, **headers):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        request = urllib.request.Request(self.base + path, body, {
            'Origin': self.base, 'X-Code': self.mic.token, 'X-Phone': 'phone-one', **headers})
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def test_record_and_send(self):
        self.assertEqual(self.post('/hello', {'name': 'Test', 'settings': {**OFF, 'deviceId': 'secret'}})[0], 200)
        self.assertNotIn('deviceId', self.mic.phone['settings'])
        self.mic.start()
        self.assertEqual(self.post('/status', {'level': -20})[1]['command'], 'record')
        self.post('/status', {'level': -20, 'recording': 1})
        self.assertEqual(self.mic.phase, 'recording')
        self.mic.stop()
        raw = heard().astype('<f4').tobytes()
        self.assertEqual(self.post('/recording?id=1&rate=48000&gaps=0', raw)[0], 200)
        self.assertEqual(self.mic.snapshot()['result']['verdict'], 'good')
        self.assertEqual(self.post('/recording?id=1&rate=48000&gaps=0', raw)[0], 400)

    def test_refusals(self):
        self.assertEqual(self.post('/hello', {}, **{'X-Code': 'wrong'})[0], 403)
        self.assertEqual(self.post('/hello', {}, Origin='https://example.com')[0], 403)
        self.assertEqual(self.post('/start', {})[0], 404)          # computer-only action
        self.assertEqual(self.post('/hello', [1])[0], 400)

    def test_certificate_is_kept_until_the_address_changes(self):
        first = pm.certificate(self.folder, self.server.addresses).read_bytes()
        self.assertEqual(pm.certificate(self.folder, self.server.addresses).read_bytes(), first)
        self.assertNotEqual(pm.certificate(self.folder, ['10.9.8.7']).read_bytes(), first)


if __name__ == '__main__':
    unittest.main()
