"""Capture a playback device and send a stereo-to-mono AES67 feed."""

from contextlib import contextmanager
import ipaddress
import queue
import socket
import struct
import sys
import threading
import time

import numpy as np
import aes67
import portaudio_io

from audio_io import (DEFAULT_AES67_IP, DEFAULT_AES67_PORT, DEFAULT_AES67_SOURCE_PORT,
                      _pcm24_payload, os_random)

RATE = 48000
PACKET_FRAMES = 48
BLOCK_FRAMES = 480


def playback_devices():
    if sys.platform != "win32":
        # Only Windows can record a playback device. Elsewhere music arrives through an input.
        try:
            return portaudio_io.capture_devices()
        except RuntimeError:
            return []
    try:
        import pyaudiowpatch as pa
    except ImportError:
        return []
    with pa.PyAudio() as audio:
        return [{"index": d["index"], "name": d["name"].removesuffix(" [Loopback]"),
                 "rate": int(d["defaultSampleRate"])}
                for d in audio.get_loopback_device_info_generator() if d["maxInputChannels"] == 2]


@contextmanager
def open_capture(index, on_data):
    """Feed stereo float32 blocks from a device to on_data(bytes) until the context ends."""
    if sys.platform != "win32":
        with portaudio_io.capture(index, RATE, BLOCK_FRAMES, on_data):
            yield
        return
    import pyaudiowpatch as pa

    def callback(data, _frames, _timing, _status):
        on_data(data)
        return None, pa.paContinue

    with pa.PyAudio() as audio, audio.open(
            format=pa.paFloat32, channels=2, rate=RATE, input=True, input_device_index=index,
            frames_per_buffer=BLOCK_FRAMES, stream_callback=callback):
        yield


def stereo_to_mono(samples, gain=1.0):
    return np.asarray(samples, dtype=np.float32).reshape(-1, 2).mean(axis=1) * gain


class TestMusic:
    def __init__(self, route_manager=None):
        self.worker = None
        self.stop_event = threading.Event()
        self.state = {"running": False, "message": ""}
        self.meter_lock = threading.Lock()
        self.meter_window = np.zeros(5)
        self.last_audio = 0.0
        self.clip_until = 0.0
        self.route_manager = route_manager
        self.transport = None
        self.last_network = None
        self.restore_ip = None

    def snapshot(self):
        with self.meter_lock:
            values = self.meter_window.copy()
            self.meter_window[:] = 0
            active = self.state["running"] and time.monotonic() - self.last_audio < 0.5
            clip = active and time.monotonic() < self.clip_until
        if not active:
            values[:] = 0
        db = lambda value: round(20 * float(np.log10(max(value, 1e-6))), 1)
        return {**self.state, "network": self.transport.snapshot() if self.transport else self.last_network,
                "restore_ip": self.restore_ip, "meters": {
            "input_left_dbfs": db(values[0]), "input_right_dbfs": db(values[1]),
            "send_peak_dbfs": db(values[2]),
            "send_rms_dbfs": db(np.sqrt(values[3] / values[4])) if values[4] else -120,
            "send_clip": bool(clip), "active": bool(active),
            "amp_input_dbfs": None, "amp_output_dbfs": None,
            "amp_gain_reduction_db": None, "amp_clip": None,
        }}

    def meter_audio(self, stereo, mono):
        samples = np.asarray(stereo).reshape(-1, 2)
        if not len(samples):
            return
        peaks = np.max(np.abs(samples), axis=0)
        peak = float(np.max(np.abs(mono)))
        with self.meter_lock:
            self.meter_window[:3] = np.maximum(self.meter_window[:3], [*peaks, peak])
            self.meter_window[3] += float(np.sum(np.square(mono)))
            self.meter_window[4] += len(mono)
            self.last_audio = time.monotonic()
            if peak >= 1:
                self.clip_until = self.last_audio + 2

    def start(self, params):
        if self.worker and self.worker.is_alive():
            raise ValueError("Stop the current test-music stream first.")
        dest = ipaddress.IPv4Address(params.get("dest_ip", DEFAULT_AES67_IP))
        port = int(params.get("port", DEFAULT_AES67_PORT))
        level = float(params.get("level_db", -18))
        if not dest.is_multicast or not 1 <= port <= 65535 or not -60 <= level <= 0:
            raise ValueError("Choose a multicast address, valid UDP port and level from −60 to 0 dB.")
        index = int(params["device"])
        device = next((d for d in playback_devices() if d["index"] == index), None)
        if device is None:
            raise ValueError("Choose a stereo device to capture from.")
        if device["rate"] != RATE:
            where = "in Audio MIDI Setup" if sys.platform == "darwin" else "as its Windows default format"
            raise ValueError(f"Set this device to stereo 48 kHz {where}.")
        auto_route = params.get("auto_route", False)
        if type(auto_route) is not bool:
            raise ValueError("Invalid automatic routing option.")
        target = params.get("target_ip") or None
        if auto_route and (not target or not self.route_manager):
            raise ValueError("Enter the target amplifier before automatic routing.")
        interface = aes67.local_interface(target, params.get("interface_ip") or None)
        self.restore_ip = None
        if target and self.route_manager:
            self.route_manager.capture(target)
            self.restore_ip = target
        self.stop_event.clear()
        with self.meter_lock:
            self.meter_window[:] = 0
            self.last_audio = self.clip_until = 0.0
        self.last_network = None
        self.state = {"running": True, "message": "Waiting for network PTP timing before advertising the test source…"}
        self.worker = threading.Thread(target=self._run, args=(device, (str(dest), port), level, interface, auto_route),
                                       daemon=True)
        self.worker.start()
        return self.state

    def stop(self):
        self.stop_event.set()
        if self.worker:
            self.worker.join(timeout=10)
        return self.state

    def _run(self, device, target, level, interface, auto_route):
        buffers = queue.Queue(maxsize=8)
        gain = 10 ** (level / 20)
        failure = None
        route_thread = None
        sent = threading.Event()

        def capture(data):
            try:
                buffers.put_nowait(data)
            except queue.Full:
                pass

        try:
            with aes67.Session(target[0], target[1], interface=interface,
                               stop=self.stop_event, allow_gaps=True) as transport:
                self.transport = transport
                try:
                    if self.restore_ip:
                        self.route_manager.arm(self.restore_ip, transport.info)

                    def route_test():
                        nonlocal failure
                        while not sent.wait(.05):
                            if self.stop_event.is_set():
                                return
                        try:
                            self.route_manager.takeover(self.restore_ip, transport.info)
                            self.state = {"running": True, "message": f"Streaming {device['name']} in mono; test route verified. Stop restores the previous source."}
                        except Exception as error:
                            failure = str(error)
                            self.stop_event.set()

                    if auto_route:
                        route_thread = threading.Thread(target=route_test, daemon=True)
                        route_thread.start()
                    with open_capture(device["index"], capture):
                        self.state = {"running": True, "message": f"Streaming {device['name']} in mono. Find '{aes67.SOURCE_NAME}' in Dante Controller."}
                        self._send(transport, buffers, gain, sent)
                finally:
                    self.stop_event.set()
                    if route_thread:
                        route_thread.join()
                    if self.restore_ip:
                        self.state = {"running": True, "message": "Restoring the saved Dante source…"}
                        try:
                            self.route_manager.restore(self.restore_ip)
                        except Exception as error:
                            failure = f"Previous source needs attention: {error}"
                    self.last_network = transport.snapshot()
        except (OSError, ValueError, RuntimeError) as error:
            if "stopped while waiting for PTP" not in str(error):
                failure = str(error)
        finally:
            self.transport = None
            if self.last_network:
                self.last_network['sap'] = False
                self.last_network['clock']['locked'] = False
            self.state = {"running": False, "message": f"Test music stopped: {failure}" if failure else "Test music stopped; saved route checked.",
                          "error": bool(failure)}

    def _send(self, transport, buffers, gain, sent):
        adapter = CaptureRateAdapter()
        while not self.stop_event.is_set() and adapter.available < BLOCK_FRAMES * 3:
            try:
                data = buffers.get(timeout=.05)
                stereo = np.frombuffer(data, dtype="<f4")
                mono = stereo_to_mono(stereo, gain)
                self.meter_audio(stereo, mono)
                adapter.feed(mono)
            except queue.Empty:
                continue
        while not self.stop_event.is_set():
            while True:
                try:
                    stereo = np.frombuffer(buffers.get_nowait(), dtype="<f4")
                    mono = stereo_to_mono(stereo, gain)
                    self.meter_audio(stereo, mono)
                    adapter.feed(mono)
                except queue.Empty:
                    break
            payload = _pcm24_payload(adapter.pull(PACKET_FRAMES), 1).tobytes()
            if not transport.send(payload):
                return
            sent.set()


class CaptureRateAdapter:
    """Small FIFO and bounded interpolation to follow PTP instead of WASAPI drift."""
    def __init__(self):
        self.samples = np.zeros(0, dtype=np.float32)
        self.position = 0.0

    @property
    def available(self):
        return len(self.samples) - self.position

    def feed(self, samples):
        self.samples = np.concatenate((self.samples, np.asarray(samples, dtype=np.float32)))
        if self.available > RATE // 4:
            self.samples = self.samples[-RATE // 10:]
            self.position = 0.0

    def pull(self, count):
        ratio = 1 + float(np.clip((self.available - BLOCK_FRAMES * 2.5) / (RATE * 10), -.0005, .0005))
        positions = self.position + np.arange(count) * ratio
        result = np.interp(positions, np.arange(len(self.samples)), self.samples, left=0, right=0) if len(self.samples) else np.zeros(count)
        self.position += count * ratio
        consumed = min(int(self.position), len(self.samples))
        self.samples = self.samples[consumed:]
        self.position = max(0, self.position - consumed) if len(self.samples) else 0.0
        return result.astype(np.float32)
