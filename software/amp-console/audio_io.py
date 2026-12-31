"""Local USB audio measurement helpers for the Amplifier Console.

Uses the Windows MME waveIn/waveOut API through ctypes, so Windows needs no extra
audio package.  Other systems go through portaudio_io.  Supports separate input (for example a calibrated UMIK-2)
and output devices, exponential sine sweep measurement, microphone calibration
files, and an optional direct AES67/RTP output path.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import math
import re
import socket
import struct
import sys
import threading
import time
import wave
from contextlib import nullcontext
from pathlib import Path

import numpy as np

import fs2105
import portaudio_io


WAVE_FORMAT_PCM = 1
DEFAULT_AES67_IP = "239.69.83.67"
DEFAULT_AES67_PORT = 5004
DEFAULT_AES67_SOURCE_PORT = 6518
WAVE_FORMAT_QUERY = 0x0001
CALLBACK_NULL = 0x00000000
WHDR_DONE = 0x00000001
WAVE_MAPPER = 0xFFFFFFFF


class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("wFormatTag", wt.WORD),
        ("nChannels", wt.WORD),
        ("nSamplesPerSec", wt.DWORD),
        ("nAvgBytesPerSec", wt.DWORD),
        ("nBlockAlign", wt.WORD),
        ("wBitsPerSample", wt.WORD),
        ("cbSize", wt.WORD),
    ]


class _WAVEINCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wt.WORD),
        ("wPid", wt.WORD),
        ("vDriverVersion", wt.UINT),
        ("szPname", wt.WCHAR * 32),
        ("dwFormats", wt.DWORD),
        ("wChannels", wt.WORD),
        ("wReserved1", wt.WORD),
    ]


class _WAVEOUTCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wt.WORD),
        ("wPid", wt.WORD),
        ("vDriverVersion", wt.UINT),
        ("szPname", wt.WCHAR * 32),
        ("dwFormats", wt.DWORD),
        ("wChannels", wt.WORD),
        ("wReserved1", wt.WORD),
        ("dwSupport", wt.DWORD),
    ]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wt.DWORD),
        ("dwBytesRecorded", wt.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wt.DWORD),
        ("dwLoops", wt.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_winmm = None
if hasattr(ctypes, "WinDLL"):
    _winmm = ctypes.WinDLL("winmm")
    _winmm.waveInGetNumDevs.restype = wt.UINT
    _winmm.waveOutGetNumDevs.restype = wt.UINT
    _winmm.waveInGetDevCapsW.argtypes = [wt.UINT, ctypes.POINTER(_WAVEINCAPS), wt.UINT]
    _winmm.waveInGetDevCapsW.restype = wt.UINT
    _winmm.waveOutGetDevCapsW.argtypes = [wt.UINT, ctypes.POINTER(_WAVEOUTCAPS), wt.UINT]
    _winmm.waveOutGetDevCapsW.restype = wt.UINT
    _winmm.waveInOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT, ctypes.c_void_p,
                                  ctypes.c_size_t, ctypes.c_size_t, wt.UINT]
    _winmm.waveInOpen.restype = wt.UINT
    _winmm.waveOutOpen.argtypes = [ctypes.POINTER(ctypes.c_void_p), wt.UINT, ctypes.c_void_p,
                                   ctypes.c_size_t, ctypes.c_size_t, wt.UINT]
    _winmm.waveOutOpen.restype = wt.UINT
    for _name in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
        getattr(_winmm, _name).argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wt.UINT]
        getattr(_winmm, _name).restype = wt.UINT
    for _name in ("waveOutPrepareHeader", "waveOutUnprepareHeader", "waveOutWrite"):
        getattr(_winmm, _name).argtypes = [ctypes.c_void_p, ctypes.POINTER(_WAVEHDR), wt.UINT]
        getattr(_winmm, _name).restype = wt.UINT
    for _name in ("waveInStart", "waveInStop", "waveInReset", "waveInClose",
                  "waveOutReset", "waveOutClose"):
        getattr(_winmm, _name).argtypes = [ctypes.c_void_p]
        getattr(_winmm, _name).restype = wt.UINT
    _winmm.waveInGetErrorTextW.argtypes = [wt.UINT, wt.LPWSTR, wt.UINT]
    _winmm.waveOutGetErrorTextW.argtypes = [wt.UINT, wt.LPWSTR, wt.UINT]


def _mme_error(code: int, direction: str = "In") -> str:
    if _winmm is None:
        return f"MME error {code}"
    buf = ctypes.create_unicode_buffer(256)
    fn = _winmm.waveInGetErrorTextW if direction == "In" else _winmm.waveOutGetErrorTextW
    fn(ctypes.c_uint(code & 0xFFFFFFFF), buf, 256)
    text = buf.value.strip()
    return text or f"MME error {code}"


def list_audio_devices() -> dict:
    """List active capture and playback devices."""
    if _winmm is None:
        return portaudio_io.list_devices()
    inputs = []
    for index in range(int(_winmm.waveInGetNumDevs())):
        caps = _WAVEINCAPS()
        rc = _winmm.waveInGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))
        if rc == 0:
            inputs.append({
                "index": index,
                "name": str(caps.szPname).strip(),
                "channels": int(caps.wChannels) or 1,
            })
    outputs = []
    for index in range(int(_winmm.waveOutGetNumDevs())):
        caps = _WAVEOUTCAPS()
        rc = _winmm.waveOutGetDevCapsW(index, ctypes.byref(caps), ctypes.sizeof(caps))
        if rc == 0:
            outputs.append({
                "index": index,
                "name": str(caps.szPname).strip(),
                "channels": int(caps.wChannels) or 1,
            })
    return {"platform": "winmm", "inputs": inputs, "outputs": outputs}


def dvs_status() -> dict:
    """Report whether Dante Virtual Soundcard is installed/running."""
    if sys.platform == "darwin":
        gui = Path("/Applications/Dante Virtual Soundcard.app")
    else:
        gui = Path(r"C:\Program Files\Audinate\Dante Virtual Soundcard\dvs_gui.exe")
    manager_file = Path(r"C:\ProgramData\Audinate\Dante Virtual Soundcard\manager.json")
    installed = gui.exists()
    want_to_run = False
    error = None
    if manager_file.exists():
        try:
            data = json.loads(manager_file.read_text(encoding="utf-8", errors="replace"))
            want_to_run = bool(data.get("WantToRun", False))
        except Exception as exc:  # vendor file can be mid-write
            error = str(exc)
    endpoints = []
    try:
        for item in list_audio_devices()["outputs"]:
            if "dante" in item["name"].lower():
                endpoints.append(item)
    except Exception:
        pass
    return {
        "installed": installed,
        "want_to_run": want_to_run,
        "endpoints": endpoints,
        "gui_path": str(gui) if installed else None,
        "error": error,
    }


def _wav_bytes(samples: np.ndarray, rate: int) -> bytes:
    arr = np.asarray(samples, dtype=float)
    if arr.ndim == 1:
        arr = arr[:, None]
    pcm = np.clip(arr, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(pcm.shape[1])
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(pcm.tobytes())
    return out.getvalue()


def _open_in(device: int, rate: int, channels: int):
    if _winmm is None:
        raise RuntimeError("Windows audio input is not available on this platform.")
    handle = ctypes.c_void_p()
    fmt = _WAVEFORMATEX(WAVE_FORMAT_PCM, channels, rate, rate * channels * 2,
                        channels * 2, 16, 0)
    rc = _winmm.waveInOpen(ctypes.byref(handle), int(device), ctypes.cast(ctypes.byref(fmt), ctypes.c_void_p),
                           0, 0, CALLBACK_NULL)
    if rc:
        raise RuntimeError("Could not open input device: " + _mme_error(rc, "In"))
    return handle, fmt


def _open_out(device: int, rate: int, channels: int):
    if _winmm is None:
        raise RuntimeError("Windows audio output is not available on this platform.")
    handle = ctypes.c_void_p()
    fmt = _WAVEFORMATEX(WAVE_FORMAT_PCM, channels, rate, rate * channels * 2,
                        channels * 2, 16, 0)
    rc = _winmm.waveOutOpen(ctypes.byref(handle), int(device), ctypes.cast(ctypes.byref(fmt), ctypes.c_void_p),
                            0, 0, CALLBACK_NULL)
    if rc:
        raise RuntimeError("Could not open output device: " + _mme_error(rc, "Out"))
    return handle, fmt


def make_sweep(rate: int = 48000, duration: float = 3.0, f1: float = 20.0,
               f2: float = 20000.0, level_db: float = -12.0,
               fade_ms: float = 20.0) -> np.ndarray:
    """Exponential (logarithmic) sine sweep with short raised-cosine fades."""
    duration = max(0.2, min(30.0, float(duration)))
    f1 = max(5.0, float(f1))
    f2 = min(rate * 0.48, max(f1 * 1.05, float(f2)))
    n = max(64, int(round(rate * duration)))
    t = np.arange(n, dtype=float) / rate
    k = math.log(f2 / f1)
    phase = 2.0 * math.pi * f1 * duration / k * (np.exp(k * t / duration) - 1.0)
    sweep = np.sin(phase)
    fade = min(n // 4, max(1, int(rate * fade_ms / 1000.0)))
    if fade > 1:
        env = np.ones(n)
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, fade))
        env[:fade] = ramp
        env[-fade:] = ramp[::-1]
        sweep *= env
    sweep *= 10.0 ** (float(level_db) / 20.0)
    return sweep.astype(float)


def parse_calibration(text: str) -> dict:
    """Parse a miniDSP/REW calibration text file (freq, dB, phase)."""
    if not text or not str(text).strip():
        raise ValueError("The calibration file is empty.")
    sens = None
    freq, mag, phase = [], [], []
    for raw in str(text).splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        match = re.search(r"Sens\s*Factor\s*=\s*([-+]?[0-9]*\.?[0-9]+)\s*dB", line, re.I)
        if match:
            sens = float(match.group(1))
            continue
        parts = re.split(r"[;,\s]+", line)
        if len(parts) < 2:
            continue
        try:
            f = float(parts[0]); m = float(parts[1])
            p = float(parts[2]) if len(parts) > 2 else 0.0
        except ValueError:
            continue
        if f > 0:
            freq.append(f); mag.append(m); phase.append(p)
    if len(freq) < 2:
        raise ValueError("Calibration file needs at least two frequency/magnitude rows.")
    order = np.argsort(freq)
    f = np.asarray(freq, dtype=float)[order]
    m = np.asarray(mag, dtype=float)[order]
    p = np.asarray(phase, dtype=float)[order]
    return {"frequencies": f, "magnitude_db": m, "phase_deg": p,
            "sensitivity_db": sens, "points": int(len(f)),
            "min_hz": float(f[0]), "max_hz": float(f[-1])}


def _cal_complex(rate: int, nfft: int, cal: dict | None) -> np.ndarray:
    """Correction to multiply by. The file lists the mic's own response, so it is inverted."""
    f = np.fft.rfftfreq(nfft, 1.0 / rate)
    if cal is None:
        return np.ones(len(f), dtype=complex)
    log_cal = np.log(np.maximum(cal["frequencies"], 1.0))
    log_f = np.log(np.maximum(f, 1.0))
    # Hold the first/last calibration value outside the measured file range.
    mag = np.interp(log_f, log_cal, cal["magnitude_db"])
    phase = np.interp(log_f, log_cal, cal["phase_deg"])
    return (10.0 ** (-mag / 20.0)) * np.exp(-1j * np.deg2rad(phase))


def apply_calibration(ir: np.ndarray, rate: int, cal: dict | None) -> np.ndarray:
    if cal is None:
        return np.asarray(ir, dtype=float)
    nfft = 1
    need = len(ir) * 2
    while nfft < need:
        nfft *= 2
    H = np.fft.rfft(ir, nfft) * _cal_complex(rate, nfft, cal)
    return np.fft.irfft(H, nfft)[:len(ir)]


def deconvolve_sweep(recorded: np.ndarray, sweep: np.ndarray,
                     regularize: float = 1e-5) -> np.ndarray:
    """Return the impulse response from a recorded exponential sweep."""
    rec = np.asarray(recorded, dtype=float)
    sw = np.asarray(sweep, dtype=float)
    nfft = 1
    while nfft < len(rec) + len(sw):
        nfft *= 2
    S = np.fft.rfft(sw, nfft)
    X = np.fft.rfft(rec, nfft)
    power = np.abs(S) ** 2
    denom = power + regularize * float(np.max(power) or 1.0)
    H = X * np.conj(S) / denom
    return np.fft.irfft(H, nfft)


def _prepare_input_buffer(frames: int, channels: int):
    count = int(frames) * int(channels)
    buf = (ctypes.c_int16 * count)()
    hdr = _WAVEHDR()
    hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
    hdr.dwBufferLength = count * 2
    return buf, hdr


def _prepare_output_buffer(samples: np.ndarray):
    pcm = np.ascontiguousarray(np.clip(samples, -1.0, 1.0) * 32767.0, dtype="<i2")
    buf = (ctypes.c_int16 * pcm.size).from_buffer_copy(pcm.tobytes())
    hdr = _WAVEHDR()
    hdr.lpData = ctypes.cast(buf, ctypes.c_void_p)
    hdr.dwBufferLength = pcm.size * 2
    return buf, hdr, pcm


def _make_output_signal(mono: np.ndarray, channels: int, channel_mode: str) -> np.ndarray:
    x = np.asarray(mono, dtype=float)
    if channels <= 1:
        return x
    out = np.zeros((len(x), channels), dtype=float)
    mode = str(channel_mode or "both").lower()
    if mode == "left":
        out[:, 0] = x
    elif mode == "right":
        out[:, min(1, channels - 1)] = x
    else:
        for c in range(channels):
            out[:, c] = x
    return out.reshape(-1)


def _start_output(handle, frames: int):
    buf, hdr, _ = _prepare_output_buffer(frames)
    rc = _winmm.waveOutPrepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
    if rc:
        raise RuntimeError("Could not prepare output buffer: " + _mme_error(rc, "Out"))
    rc = _winmm.waveOutWrite(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
    if rc:
        _winmm.waveOutUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        raise RuntimeError("Could not play output: " + _mme_error(rc, "Out"))
    return buf, hdr


def _finish_output(handle, hdr, deadline: float):
    while not (hdr.dwFlags & WHDR_DONE) and time.monotonic() < deadline:
        time.sleep(0.005)
    try:
        _winmm.waveOutReset(handle)
    except Exception:
        pass
    _winmm.waveOutUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))


def play_samples(output_device: int, samples: np.ndarray, rate: int,
                 out_channels: int = 2, out_channel: str = "both") -> dict:
    if _winmm is None:
        signal = _make_output_signal(samples, out_channels, out_channel)
        portaudio_io.play(output_device, signal.reshape(-1, max(1, out_channels)), rate)
        return {"frames": int(len(samples)), "rate": rate}
    handle, _fmt = _open_out(output_device, rate, out_channels)
    try:
        signal = _make_output_signal(samples, out_channels, out_channel)
        buf, hdr = _start_output(handle, signal)
        deadline = time.monotonic() + len(samples) / rate + 2.0
        _finish_output(handle, hdr, deadline)
        return {"frames": int(len(samples)), "rate": rate}
    finally:
        _winmm.waveOutClose(handle)


def _pick_channel(recorded: np.ndarray, channel: int) -> np.ndarray:
    return recorded[:, max(0, min(recorded.shape[1] - 1, int(channel)))]


def _record_mme(device: int, channels: int, rate: int, frames: int, pre_roll: float, begin) -> np.ndarray:
    """Record frames x channels. begin() runs after the pre-roll to start playback."""
    handle, _fmt = _open_in(device, rate, channels)
    try:
        buf, hdr = _prepare_input_buffer(frames, channels)
        rc = _winmm.waveInPrepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        if rc:
            raise RuntimeError("Could not prepare input buffer: " + _mme_error(rc, "In"))
        rc = _winmm.waveInAddBuffer(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        if rc:
            raise RuntimeError("Could not add input buffer: " + _mme_error(rc, "In"))
        rc = _winmm.waveInStart(handle)
        if rc:
            raise RuntimeError("Could not start recording: " + _mme_error(rc, "In"))
        time.sleep(pre_roll)
        begin()
        deadline = time.monotonic() + frames / rate + 2.0
        while not (hdr.dwFlags & WHDR_DONE) and time.monotonic() < deadline:
            time.sleep(0.005)
        _winmm.waveInStop(handle)
        _winmm.waveInReset(handle)
        _winmm.waveInUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        return (np.frombuffer(bytes(buf), dtype="<i2").astype(float) / 32768.0).reshape(-1, channels)
    finally:
        _winmm.waveInClose(handle)


def _capture_playback_mme(input_device: int, input_channels: int, input_channel: int,
                          output_device: int, output_channels: int, output_channel: str,
                          playback: np.ndarray, rate: int, pre_roll: float,
                          tail: float) -> tuple[np.ndarray, dict]:
    if _winmm is None:
        frames = max(1, int(math.ceil((pre_roll + len(playback) / rate + tail) * rate)))
        signal = _make_output_signal(playback, output_channels, output_channel)
        recorded = portaudio_io.capture_playback(input_device, input_channels, output_device,
                                                 signal.reshape(-1, max(1, output_channels)), rate, frames, pre_roll)
        return _pick_channel(recorded, input_channel), {
            "frames": frames, "rate": rate, "input_channels": input_channels, "output_channels": output_channels}
    handle_in, _fi = _open_in(input_device, rate, input_channels)
    handle_out, _fo = _open_out(output_device, rate, output_channels)
    try:
        total = pre_roll + len(playback) / rate + tail
        frames = max(1, int(math.ceil(total * rate)))
        buf, hdr = _prepare_input_buffer(frames, input_channels)
        rc = _winmm.waveInPrepareHeader(handle_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
        if rc:
            raise RuntimeError("Could not prepare input buffer: " + _mme_error(rc, "In"))
        rc = _winmm.waveInAddBuffer(handle_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
        if rc:
            _winmm.waveInUnprepareHeader(handle_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
            raise RuntimeError("Could not add input buffer: " + _mme_error(rc, "In"))
        rc = _winmm.waveInStart(handle_in)
        if rc:
            raise RuntimeError("Could not start recording: " + _mme_error(rc, "In"))
        time.sleep(pre_roll)
        signal = _make_output_signal(playback, output_channels, output_channel)
        out_buf, out_hdr = _start_output(handle_out, signal)
        deadline = time.monotonic() + total + 2.0
        while not (hdr.dwFlags & WHDR_DONE) and time.monotonic() < deadline:
            time.sleep(0.005)
        _winmm.waveInStop(handle_in)
        _winmm.waveInReset(handle_in)
        _finish_output(handle_out, out_hdr, deadline)
        _winmm.waveInUnprepareHeader(handle_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
        recorded = np.frombuffer(bytes(buf), dtype="<i2").astype(float) / 32768.0
        recorded = recorded.reshape(-1, input_channels)
        selected = recorded[:, max(0, min(input_channels - 1, int(input_channel)))]
        return selected, {"frames": int(len(recorded)), "rate": rate,
                          "input_channels": input_channels, "output_channels": output_channels}
    finally:
        try:
            _winmm.waveInClose(handle_in)
        except Exception:
            pass
        try:
            _winmm.waveOutClose(handle_out)
        except Exception:
            pass


def _pcm24_payload(mono: np.ndarray, channels: int) -> np.ndarray:
    x = np.asarray(mono, dtype=float)
    if channels > 1:
        x = np.repeat(x[:, None], channels, axis=1).reshape(-1)
    vals = np.clip(np.round(x * (2 ** 23 - 1)), -(2 ** 23), 2 ** 23 - 1).astype(np.int64)
    u = vals & 0xFFFFFF
    out = np.empty((len(u), 3), dtype=np.uint8)
    out[:, 0] = (u >> 16) & 0xFF
    out[:, 1] = (u >> 8) & 0xFF
    out[:, 2] = u & 0xFF
    return out


def send_aes67(samples: np.ndarray, rate: int, dest_ip: str, dest_port: int,
               channels: int = 1, packet_ms: float = 1.0, ttl: int = 32,
               *, config=None, _session=None, _warmup=None) -> dict:
    """Send PTP-referenced L24 RTP and advertise it through SAP/SDP."""
    from network_output import prepared
    if rate != 48000 or float(packet_ms) != 1:
        raise ValueError("The clocked AES67 sender currently requires 48 kHz and 1 ms packets.")
    packet_samples = 48
    pcm = _pcm24_payload(samples, channels)
    bytes_per_sample = 3 * channels
    cfg = {**(config or {}), 'dest_ip': dest_ip, 'port': dest_port}
    context = nullcontext((_session, _warmup)) if _session else prepared(cfg, channels)
    with context as (session, warm):
        warm.close()
        if warm.error:
            raise RuntimeError(f"AES67 timing failed during preparation: {warm.error}")
        gaps = session.gaps
        try:
            count = 0
            for first in range(0, len(pcm), packet_samples * bytes_per_sample):
                body = pcm[first:first + packet_samples * bytes_per_sample].tobytes()
                body = body.ljust(packet_samples * bytes_per_sample, b'\0')
                session.send(body)
                count += 1
            if session.gaps > gaps or session.stop.is_set():
                raise RuntimeError("The network stream was interrupted. Run it again.")
            return {**session.snapshot(), "packets": count, "packet_samples": packet_samples,
                    "channels": channels, "dest_ip": str(dest_ip), "dest_port": int(dest_port)}
        finally:
            warm.start()


def os_random(count: int) -> bytes:
    try:
        import os
        return os.urandom(count)
    except Exception:
        return bytes((int(time.time() * 1000) + i * 37) & 0xFF for i in range(count))


def capture_playback(input_device: int, input_channels: int, input_channel: int,
                     output_device, output_channels: int, output_channel: str,
                     playback: np.ndarray, rate: int, pre_roll: float = 0.15,
                     tail: float = 0.6, aes67: dict | None = None) -> tuple[np.ndarray, dict]:
    """Record one channel while playing playback through a local device or AES67."""
    if str(output_device).lower() == "aes67":
        cfg = aes67 or {}
        if rate != 48000 or float(cfg.get('packet_ms', 1)) != 1:
            raise ValueError("The clocked AES67 measurement path requires 48 kHz and 1 ms packets.")
        from network_output import prepared
        preparation = prepared(cfg, int(cfg.get('channels', 1)))
        transport, warmup = preparation.__enter__()
        result = {}

        def sender():
            try:
                result.update(send_aes67(playback, rate,
                                         cfg.get("dest_ip", DEFAULT_AES67_IP),
                                         int(cfg.get("port", DEFAULT_AES67_PORT)),
                                         int(cfg.get("channels", 1)),
                                         float(cfg.get("packet_ms", 1.0)),
                                         _session=transport, _warmup=warmup))
            except Exception as exc:
                result["error"] = str(exc)

        thread = threading.Thread(target=sender, daemon=True)
        try:
            frames = max(1, int(math.ceil((pre_roll + len(playback) / rate + tail) * rate)))
            record = _record_mme if _winmm is not None else portaudio_io.record
            recorded = record(int(input_device), input_channels, rate, frames, pre_roll, thread.start)
            thread.join(timeout=3.0)
            if result.get("error"):
                raise RuntimeError("AES67 send failed: " + result["error"])
            return _pick_channel(recorded, input_channel), {
                "frames": int(len(recorded)), "rate": rate, "input_channels": input_channels,
                "output": "aes67", "aes67": result}
        finally:
            if thread.is_alive():
                transport.stop.set()
                thread.join(timeout=2)
            preparation.__exit__(None, None, None)
    return _capture_playback_mme(int(input_device), input_channels, input_channel,
                                 int(output_device), output_channels, output_channel,
                                 playback, rate, pre_roll, tail)


def _spectrum_from_impulse(ir: np.ndarray, rate: int, gate_ms: float,
                           min_hz: float, max_hz: float, cal: dict | None) -> dict:
    peak, f, H = fs2105.gated_impulse_spectrum(ir, rate, gate_ms, 16384)
    if cal is not None:
        H = H * _cal_complex(rate, nfft, cal)
    mag = np.abs(H)
    sel = (f >= max(10.0, min_hz * 0.5)) & (f <= min(rate * 0.48, max_hz * 1.5))
    if np.any(sel):
        ref = float(np.max(mag[sel]))
        if ref <= 0:
            ref = 1.0
    else:
        ref = float(np.max(mag) or 1.0)
    mag_db = 20.0 * np.log10(np.maximum(mag / ref, 1e-9))
    phase = np.angle(H)
    display_f = np.geomspace(max(20.0, min_hz), min(rate * 0.45, max_hz), 180)
    log_source = np.log(np.maximum(f, 1.0))
    mag_plot = np.interp(np.log(display_f), log_source, mag_db)
    phase_plot = np.rad2deg(np.interp(np.log(display_f), log_source, np.unwrap(phase)))
    return {"peak_index": peak, "frequencies": display_f, "magnitude_db": mag_plot,
            "phase_deg": phase_plot,
            "fit_frequencies": f, "fit_magnitude_db": mag_db,
            "fit_phase_deg": np.rad2deg(phase)}


def analyze_live_impulse(preset: dict, ir: np.ndarray, rate: int,
                         options: dict | None = None, cal: dict | None = None) -> dict:
    options = options or {}
    min_hz = float(options.get("min_hz", 350))
    max_hz = float(options.get("max_hz", 16000))
    gate_ms = float(options.get("gate_ms", 10))
    if not 20 <= min_hz < max_hz <= min(20000, rate * 0.45):
        raise ValueError("Choose an increasing FIR fit range within the measurement bandwidth.")
    if not 1 <= gate_ms <= 100:
        raise ValueError("Use a measurement gate from 1 to 100 ms.")
    design_rate = int(options.get("design_rate", preset.get("fir_rate", fs2105.DSP_RATE)))
    calibrated = apply_calibration(ir, rate, cal)
    points = options.get("target_points")
    tilt = float(options.get("tilt_db_per_oct", 0))
    fit = fs2105.fir_from_measurement(
        calibrated, rate, design_rate=design_rate,
        taps=int(options.get("taps", 128)),
        min_hz=min_hz, max_hz=max_hz, gate_ms=gate_ms,
        max_boost_db=float(options.get("max_boost_db", 6)),
        max_cut_db=float(options.get("max_cut_db", 12)),
        smoothing_oct=float(options.get("smoothing_oct", 1 / 6)),
        center_tap=int(options.get("center_tap", 32)),
        tilt_db_per_oct=tilt,
        window=options.get("window", "hann"),
        target_points=points,
    )
    spectrum = _spectrum_from_impulse(calibrated, rate, gate_ms, min_hz, max_hz, None)
    freq = spectrum["fit_frequencies"]
    mag_db = spectrum["fit_magnitude_db"]
    bands, fit_target = fs2105.suggest_eq(freq, mag_db, options, int(preset.get("sample_rate", fs2105.DSP_RATE)))
    # The whole sweep, so the graph shows where the speaker's own range ends.
    wide = np.geomspace(20.0, min(rate * 0.45, 20000.0), 240)
    return {"fir": fit["fir"], "peak": fit["peak"], "peak_tap": fit["peak_tap"],
            "bands": bands,
            "wide": {"frequencies": [round(float(x), 2) for x in wide],
                     "magnitude_db": [round(float(x), 3) for x in np.interp(np.log(wide), np.log(np.maximum(freq, 1.0)), mag_db)],
                     "phase_deg": [round(float(x), 2) for x in np.rad2deg(np.interp(
                         np.log(wide), np.log(np.maximum(freq, 1.0)), np.unwrap(np.deg2rad(spectrum["fit_phase_deg"]))))]},
            "frequencies": [round(float(x), 2) for x in spectrum["frequencies"]],
            "target_db": [round(float(x), 3) for x in
                          np.interp(spectrum["frequencies"], freq, fit_target)],
            "magnitude_db": [round(float(x), 3) for x in spectrum["magnitude_db"]],
            "phase_deg": [round(float(x), 2) for x in spectrum["phase_deg"]]}


def sweep_clarity(ir: np.ndarray, rate: int, frames: int) -> float:
    """How far the impulse stands above what surrounds it, in dB. Noise alone gives about 16."""
    size = np.abs(ir[:frames])
    peak = int(np.argmax(size))
    around = size[max(0, peak - rate // 4):peak + rate // 4]
    return 20 * math.log10(float(size[peak]) / max(float(np.median(around)), 1e-12))


def measure_live(preset: dict, params: dict, capture=None) -> dict:
    """Run a local sweep measurement and return the same correction shape as /dsp/measure."""
    params = params or {}
    rate = int(params.get("sample_rate", 48000))
    if rate not in (44100, 48000, 96000):
        raise ValueError("Use 44100, 48000 or 96000 Hz.")
    input_device = params["input_device"] if capture else int(params["input_device"])
    input_channels = int(params.get("input_channels", 2))
    input_channel = int(params.get("input_channel", 0))
    output_device = params["output_device"]
    output_channels = int(params.get("output_channels", 2))
    output_channel = str(params.get("output_channel", "both"))
    duration = float(params.get("duration", 3.0))
    f1 = float(params.get("start_hz", 20.0))
    f2 = float(params.get("end_hz", 20000.0))
    level_db = float(params.get("level_db", -12.0))
    pre_roll = float(params.get("pre_roll", 0.15))
    tail = float(params.get("tail", 0.6))
    sweep = make_sweep(rate, duration, f1, f2, level_db)
    cal = None
    cal_info = None
    cal_text = params.get("cal_text")
    if cal_text:
        cal = parse_calibration(cal_text)
        cal_info = {"name": params.get("cal_name") or "Microphone calibration",
                    "points": cal["points"], "min_hz": cal["min_hz"],
                    "max_hz": cal["max_hz"], "sensitivity_db": cal["sensitivity_db"]}
    recorded, io_meta = (capture or capture_playback)(
        input_device, input_channels, input_channel,
        output_device, output_channels, output_channel,
        sweep, rate, pre_roll=pre_roll, tail=tail,
        aes67=params.get("aes67") or {},
    )
    peak_in = float(np.max(np.abs(recorded))) if len(recorded) else 0.0
    if peak_in < 1e-5:
        hint = (" Also allow Amp Console under System Settings > Privacy & Security > Microphone."
                if sys.platform == "darwin" else "")
        raise ValueError("The input captured silence. Check the selected input device/channel and raise playback level." + hint)
    ir = deconvolve_sweep(recorded, sweep)
    if sweep_clarity(ir, rate, len(recorded)) < 24:
        raise ValueError("The microphone did not hear the sweep. Check that it plays from the right speaker, then turn it up or move the microphone closer.")
    options = dict(params.get("options") or {})
    calibrated = apply_calibration(ir, rate, cal)
    result = analyze_live_impulse(preset, calibrated, rate, options)
    peak = int(np.argmax(np.abs(calibrated)))
    section = calibrated[max(0, peak - int(rate * 0.002)):peak + int(rate * 0.1)]
    result["refit_impulse"] = base64.b64encode(np.asarray(section, dtype="<f4").tobytes()).decode("ascii")
    result["capture_wav_base64"] = base64.b64encode(_wav_bytes(recorded, rate)).decode("ascii")
    result["io"] = io_meta
    result["warnings"] = io_meta.get("warnings", []) + (
        ["The microphone overloaded. Turn the sweep down and run it again."] if peak_in >= .985 else [])
    result["calibration"] = cal_info
    result["input_peak_db"] = round(20.0 * math.log10(max(peak_in, 1e-9)), 2)
    result["impulse_peak_ms"] = round(1000.0 * int(np.argmax(np.abs(ir))) / rate, 2)
    result["sweep"] = {"duration": duration, "start_hz": f1, "end_hz": f2,
                       "level_db": level_db, "rate": rate}
    return result


def refit_live(preset, data):
    rate = int(data["rate"])
    if rate not in (44100, 48000, 96000):
        raise ValueError("Use a recorded sweep at 44.1, 48 or 96 kHz.")
    raw = base64.b64decode(data["impulse"], validate=True)
    if len(raw) > rate * 4 * 0.103 or len(raw) % 4:
        raise ValueError("Invalid saved sweep impulse.")
    impulse = np.frombuffer(raw, dtype="<f4")
    if not impulse.size or not np.isfinite(impulse).all():
        raise ValueError("Invalid saved sweep impulse.")
    return analyze_live_impulse(preset, impulse, rate, data.get("options"))


def play_tone(output_device, params: dict) -> dict:
    rate = int(params.get("sample_rate", 48000))
    freq = float(params.get("freq", 1000.0))
    duration = float(params.get("duration", 1.0))
    level_db = float(params.get("level_db", -18.0))
    n = max(1, int(rate * duration))
    t = np.arange(n, dtype=float) / rate
    tone = np.sin(2.0 * math.pi * freq * t) * 10.0 ** (level_db / 20.0)
    fade = min(n // 4, int(rate * 0.02))
    if fade > 1:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, math.pi, fade))
        tone[:fade] *= ramp; tone[-fade:] *= ramp[::-1]
    if str(output_device).lower() == "aes67":
        cfg = params.get("aes67") or {}
        info = send_aes67(tone, rate, cfg.get("dest_ip", DEFAULT_AES67_IP),
                          int(cfg.get("port", DEFAULT_AES67_PORT)), int(cfg.get("channels", 1)),
                          float(cfg.get("packet_ms", 1.0)), config=cfg)
        return {"message": "AES67 test tone sent.", "aes67": info}
    play_samples(int(output_device), tone, rate,
                 int(params.get("output_channels", 2)),
                 str(params.get("output_channel", "both")))
    return {"message": "Test tone played."}
