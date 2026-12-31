"""Core Audio devices through PortAudio, for systems without the Windows MME API.

audio_io and test_music call this module on macOS. The sounddevice package
carries its own PortAudio library, so nothing else has to be installed.
"""
from contextlib import contextmanager
import threading
import time

import numpy as np

_lock = threading.RLock()
_open_streams = 0


def _sd():
    try:
        import sounddevice
    except (ImportError, OSError) as error:
        raise RuntimeError("Audio devices need the sounddevice package: python3 -m pip install sounddevice") from error
    return sounddevice


@contextmanager
def _stream(kind, **options):
    """Open and start a stream. The device list is not refreshed while one is open."""
    global _open_streams
    sd = _sd()
    with _lock:
        try:
            stream = getattr(sd, kind)(**options)
        except (sd.PortAudioError, ValueError) as error:
            which = {"Stream": "audio", "OutputStream": "output"}.get(kind, "input")
            raise RuntimeError(f"Could not open {which} device: {error}") from error
        _open_streams += 1
    try:
        try:
            stream.start()
        except sd.PortAudioError as error:
            raise RuntimeError(f"Could not start the audio device: {error}") from error
        yield stream
    finally:
        with _lock:
            try:
                stream.close()
            finally:
                _open_streams -= 1


def _devices():
    sd = _sd()
    with _lock:
        if not _open_streams:
            # PortAudio lists devices once, so start it again to see what was plugged in since.
            sd._terminate()
            sd._initialize()
        return list(sd.query_devices())


def list_devices():
    inputs, outputs = [], []
    for index, device in enumerate(_devices()):
        for found, key in ((inputs, "max_input_channels"), (outputs, "max_output_channels")):
            if device[key]:
                found.append({"index": index, "name": device["name"], "channels": int(device[key])})
    return {"platform": "coreaudio", "inputs": inputs, "outputs": outputs}


def capture_devices():
    """Inputs that can feed test music, such as a line input or a BlackHole virtual device."""
    return [{"index": index, "name": device["name"], "rate": int(device["default_samplerate"])}
            for index, device in enumerate(_devices()) if device["max_input_channels"] >= 2]


@contextmanager
def capture(device, rate, block, on_data):
    """Pass stereo float32 blocks to on_data(bytes) until the context ends."""
    def callback(data, _frames, _time, _status):
        on_data(bytes(data))

    with _stream("RawInputStream", device=device, channels=2, samplerate=rate, blocksize=block,
                 dtype="float32", callback=callback):
        yield


@contextmanager
def playing(device, signal, rate):
    """Play a frames x channels signal. Yields an event that is set once it has been heard."""
    signal = np.ascontiguousarray(np.clip(signal, -1.0, 1.0), dtype=np.float32)
    done, position = threading.Event(), 0

    def callback(out, frames, _time, _status):
        nonlocal position
        block = signal[position:position + frames]
        out[:len(block)] = block
        out[len(block):] = 0
        position += frames
        if position >= len(signal):
            raise _sd().CallbackStop

    with _stream("OutputStream", device=device, channels=signal.shape[1], samplerate=rate,
                 dtype="float32", callback=callback, finished_callback=done.set):
        yield done


def play(device, signal, rate):
    with playing(device, signal, rate) as done:
        if not done.wait(len(signal) / rate + 2.0):
            raise RuntimeError("The output device stopped before the sound finished.")


def record(device, channels, rate, frames, pre_roll, begin):
    """Record frames x channels. begin() runs after the pre-roll to start playback."""
    recorded = np.zeros((frames, channels), dtype=np.float32)
    full, position = threading.Event(), 0

    def callback(data, count, _time, _status):
        nonlocal position
        take = min(count, frames - position)
        recorded[position:position + take] = data[:take]
        position += take
        if position >= frames:
            full.set()

    with _stream("InputStream", device=device, channels=channels, samplerate=rate,
                 dtype="float32", callback=callback):
        time.sleep(pre_roll)
        begin()
        if not full.wait(frames / rate + 2.0):
            raise RuntimeError("The input device stopped before the recording finished.")
    return recorded.astype(float)


def _duplex(device, channels, signal, rate, frames, pre_roll):
    """Core Audio can refuse to record from a device that a second stream plays to, so use one."""
    recorded = np.zeros((frames, channels), dtype=np.float32)
    played = np.zeros((frames, signal.shape[1]), dtype=np.float32)
    first = int(pre_roll * rate)
    part = signal[:max(0, frames - first)]
    played[first:first + len(part)] = np.clip(part, -1.0, 1.0)
    full, position = threading.Event(), 0

    def callback(data, out, count, _time, _status):
        nonlocal position
        take = min(count, frames - position)
        recorded[position:position + take] = data[:take]
        out[:take] = played[position:position + take]
        out[take:] = 0
        position += take
        if position >= frames:
            full.set()

    with _stream("Stream", device=(device, device), channels=(channels, signal.shape[1]), samplerate=rate,
                 dtype="float32", callback=callback):
        if not full.wait(frames / rate + 2.0):
            raise RuntimeError("The audio device stopped before the recording finished.")
    return recorded.astype(float)


def capture_playback(input_device, input_channels, output_device, signal, rate, frames, pre_roll):
    """Record while playing signal, which is frames x output channels."""
    if input_device == output_device:
        return _duplex(input_device, input_channels, signal, rate, frames, pre_roll)
    player = playing(output_device, signal, rate)
    started = False

    def begin():
        nonlocal started
        player.__enter__()
        started = True

    try:
        return record(input_device, input_channels, rate, frames, pre_roll, begin)
    finally:
        if started:
            player.__exit__(None, None, None)
