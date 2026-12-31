"""Checks for the parts that differ between Windows and macOS."""
import ctypes
import errno
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch

import numpy as np

import aes67
import app_paths
import audio_io
import phone_mic
import portaudio_io


class PathTests(unittest.TestCase):
    def test_each_system_uses_its_own_folder(self):
        with patch.dict('os.environ', {'LOCALAPPDATA': 'base'}):
            self.assertEqual(Path('base/StartWebcast/AmpConsole'), app_paths.app_data())
        with patch.dict('os.environ', {'LOCALAPPDATA': ''}), patch.object(sys, 'platform', 'darwin'):
            self.assertEqual(Path.home() / 'Library/Application Support/StartWebcast/AmpConsole', app_paths.app_data())


class Stream:
    """Drives a sounddevice callback in 64-frame blocks. Input hears a ramp."""
    def __init__(self, kind, options, sent):
        self.kind, self.options, self.sent, self.stop = kind, options, sent, threading.Event()

    def start(self):
        self.worker = threading.Thread(target=self.run)
        self.worker.start()

    def run(self):
        first = 0
        while not self.stop.wait(.001):
            if self.kind == 'Stream':
                heard = np.repeat(np.arange(first, first + 64, dtype=np.float32)[:, None], self.options['channels'][0], 1)
                block = np.zeros((64, self.options['channels'][1]), np.float32)
                self.options['callback'](heard, block, 64, None, None)
                self.sent.append(block)
                first += 64
                continue
            block = np.zeros((64, self.options['channels']), np.float32)
            if self.kind == 'InputStream':
                block[:, 0], block[:, 1] = np.arange(first, first + 64), -1
                self.options['callback'](block, 64, None, None)
            else:
                try:
                    self.options['callback'](block, 64, None, None)
                    self.sent.append(block)
                except StopIteration:
                    self.sent.append(block)
                    self.options['finished_callback']()
                    return
            first += 64

    def close(self):
        self.stop.set()
        self.worker.join()


class PortAudioTests(unittest.TestCase):
    def setUp(self):
        self.sent, self.refreshed = [], []
        found = [{'name': 'UMIK-2', 'max_input_channels': 2, 'max_output_channels': 0, 'default_samplerate': 48000.0},
                 {'name': 'Speakers', 'max_input_channels': 0, 'max_output_channels': 2, 'default_samplerate': 48000.0}]
        fake = SimpleNamespace(
            PortAudioError=type('PortAudioError', (Exception,), {}), CallbackStop=StopIteration,
            _terminate=lambda: self.refreshed.append(1), _initialize=lambda: None, query_devices=lambda: found,
            Stream=lambda **o: Stream('Stream', o, self.sent),
            InputStream=lambda **o: Stream('InputStream', o, self.sent),
            OutputStream=lambda **o: Stream('OutputStream', o, self.sent))
        for item in (patch.object(portaudio_io, '_sd', lambda: fake), patch.object(audio_io, '_winmm', None)):
            item.start()
            self.addCleanup(item.stop)

    def test_devices_keep_their_index_and_channels(self):
        devices = audio_io.list_audio_devices()
        self.assertEqual([{'index': 0, 'name': 'UMIK-2', 'channels': 2}], devices['inputs'])
        self.assertEqual([{'index': 1, 'name': 'Speakers', 'channels': 2}], devices['outputs'])

    def test_sweep_plays_whole_signal_while_recording_the_chosen_channel(self):
        playback = np.linspace(.1, .5, 1000)
        heard, info = audio_io.capture_playback(0, 2, 0, 1, 2, 'left', playback, 48000, .02, .05)
        np.testing.assert_array_equal(np.arange(info['frames']), heard)
        sent = np.concatenate(self.sent)
        np.testing.assert_allclose(playback, sent[:1000, 0], atol=1e-6)
        self.assertFalse(sent[1000:].any() or sent[:, 1].any())
        self.assertEqual(0, portaudio_io._open_streams)

    def test_one_device_for_both_uses_a_single_stream(self):
        playback = np.linspace(.1, .5, 1000)
        heard, info = audio_io.capture_playback(3, 2, 0, 3, 2, 'both', playback, 48000, .02, .05)
        np.testing.assert_array_equal(np.arange(info['frames']), heard)
        sent = np.concatenate(self.sent)[:, 1]
        np.testing.assert_allclose(playback, sent[960:1960], atol=1e-6)
        self.assertFalse(sent[:960].any() or sent[1960:].any())

    def test_list_is_not_refreshed_under_a_running_stream(self):
        with portaudio_io.playing(1, np.zeros((64000, 2)), 48000):
            audio_io.list_audio_devices()
            self.assertEqual([], self.refreshed)
        audio_io.list_audio_devices()
        self.assertEqual([1], self.refreshed)


@unittest.skipUnless(sys.platform == 'darwin', 'Core Audio only.')
class CoreAudioTests(unittest.TestCase):
    def test_real_streams_open_in_every_way_the_app_uses(self):
        """Plays silence. Whether anything is recorded depends on the Microphone permission."""
        devices = audio_io.list_audio_devices()
        if not devices['inputs'] or not devices['outputs']:
            self.skipTest('No audio devices.')
        for output in devices['outputs']:
            with self.subTest(play=output['name']):
                audio_io.play_samples(output['index'], np.zeros(9600), 48000, output['channels'])
        pairs = [(source, output) for source in devices['inputs'] for output in devices['outputs']]
        for source, output in pairs:
            for rate in (44100, 48000):
                with self.subTest(record=source['name'], play=output['name'], rate=rate):
                    heard, _ = audio_io.capture_playback(source['index'], source['channels'], 0, output['index'],
                                                         output['channels'], 'both', np.zeros(rate // 5), rate, .1, .1)
                    self.assertEqual(rate * 2 // 5, len(heard))
        for source in portaudio_io.capture_devices():
            with self.subTest(music=source['name']):
                blocks, full = [], threading.Event()

                def on_data(data):
                    blocks.append(len(data))
                    if len(blocks) >= 5:
                        full.set()

                with portaudio_io.capture(source['index'], 48000, 480, on_data):
                    self.assertTrue(full.wait(5))
                self.assertEqual({480 * 2 * 4}, set(blocks))


class WindowsRecordingTests(unittest.TestCase):
    def test_recording_starts_playback_and_closes_the_device(self):
        calls = []

        class Winmm:
            def __getattr__(self, name):
                def call(*args):
                    calls.append(name)
                    if name == 'waveInAddBuffer':
                        header = args[1]._obj
                        ctypes.memmove(header.lpData, np.arange(200, dtype='<i2').tobytes(), 400)
                        header.dwFlags |= audio_io.WHDR_DONE
                    return 0
                return call

        with patch.object(audio_io, '_winmm', Winmm()):
            heard = audio_io._record_mme(0, 2, 48000, 100, 0, lambda: calls.append('begin'))
        np.testing.assert_allclose(np.arange(200).reshape(-1, 2) / 32768, heard)
        self.assertLess(calls.index('waveInStart'), calls.index('begin'))
        self.assertEqual('waveInClose', calls[-1])


@unittest.skipUnless(sys.platform == 'darwin', 'macOS only.')
class AddressTests(unittest.TestCase):
    def test_interfaces_are_read_without_a_name_lookup(self):
        with patch.object(socket, 'getaddrinfo', side_effect=AssertionError):
            self.assertIn('127.0.0.1', phone_mic.mac_addresses())
            self.assertIn(aes67.local_interface('192.0.2.1'), phone_mic.local_addresses())


class PtpSocketTests(unittest.TestCase):
    def test_follower_hears_multicast_on_the_ptp_ports(self):
        """Real sockets: binding differs on each system, and a wrong one hears nothing."""
        try:
            interface = aes67.local_interface('192.168.1.50')
        except OSError:
            self.skipTest('No network.')
        follower = aes67.PtpFollower(interface)
        heard, cancel, blocked = set(), threading.Event(), []

        def receive(packet, _address, _at):
            if packet not in (b'port 319', b'port 320'):
                return   # a real clock on this network
            heard.add(packet)
            if len(heard) == 2:
                cancel.set()

        def send():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                    sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
                    for _ in range(40):
                        for port in (319, 320):
                            sender.sendto(b'port %d' % port, (aes67.PTP_GROUP, port))
                        if cancel.wait(.05):
                            return
            except OSError as error:
                blocked.append(error)
            finally:
                cancel.set()

        follower._receive = receive
        worker = threading.Thread(target=send)
        worker.start()
        try:
            with self.assertRaisesRegex(RuntimeError, 'stopped while waiting'):
                follower.open(cancel=cancel)
        except PermissionError:
            if sys.platform in ('darwin', 'win32'):
                raise
            self.skipTest('Linux keeps these ports for root.')
        finally:
            cancel.set()
            worker.join()
        if blocked and blocked[0].errno == errno.EHOSTUNREACH:
            self.skipTest('The ports opened, but macOS has not given this program local network access.')
        self.assertEqual([], blocked)
        self.assertEqual({b'port 319', b'port 320'}, heard)


if __name__ == '__main__':
    unittest.main()
