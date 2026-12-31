"""FIR design helpers and the audible 128-tap FIR check.

The check answers one question: does this chip run the 128-tap stage? It copies
the live DSP state, sets every FIR tap to zero and leaves everything else alone.
If the stage is in the signal path the speaker goes silent. If audio carries on,
the coefficients are stored but unused. The copied state is then restored.
"""
import copy
import threading

import numpy as np

import amp_storage as storage
import fs2105 as fs
from dsp_apply import LOCK

CHECK_SECONDS = 45
_pending = {}


def design(kind, rate, low_hz=1000.0, high_hz=8000.0, window='hann', delay_tap=0):
    """Return 128 taps. Filters are linear phase, 127 taps plus a zero."""
    rate = float(rate)
    if kind == 'flat':
        return fs.single_tap_fir(0)
    if kind == 'delay':
        if not 0 <= int(delay_tap) < 128:
            raise ValueError('Choose a delay from 0 to 127 taps.')
        return fs.single_tap_fir(int(delay_tap))
    low, high = float(low_hz), float(high_hz)
    limit = rate * .49
    if kind not in ('lowpass', 'highpass', 'bandpass'):
        raise ValueError('Unknown FIR filter type.')
    if not 20 <= low < limit or (kind == 'bandpass' and not low < high < limit):
        raise ValueError('Choose frequencies in ascending order, from 20 Hz to below half the design rate.')
    n = np.arange(127) - 63
    shape = {'hann': np.hanning(129)[1:-1], 'blackman': np.blackman(129)[1:-1], 'none': np.ones(127)}
    if window not in shape:
        raise ValueError('Unknown FIR window.')

    def lowpass(hz):
        taps = 2 * hz / rate * np.sinc(2 * hz / rate * n) * shape[window]
        return taps / taps.sum()

    if kind == 'lowpass':
        taps = lowpass(low)
    elif kind == 'highpass':
        taps = (n == 0) - lowpass(low)
    else:
        taps = lowpass(high) - lowpass(low)
        response = np.abs(np.exp(-2j * np.pi * np.geomspace(low, high, 64)[:, None] / rate * n) @ taps)
        if response.max() > 1e-6:
            taps = taps / response.max()
    return [float(x) for x in taps] + [0.0]


def fit_eq(preset):
    """Recreate the FIR magnitude with the preset's unused EQ bands."""
    bands = preset['equalizer']['left']['bands']
    free = [i for i, band in enumerate(bands) if int(band['type']) == 13]
    if not free:
        raise ValueError('All 15 EQ bands are in use. Turn some off first.')
    rate = float(preset.get('fir_rate', fs.DSP_RATE))
    freq = np.geomspace(30, 18000, 400)
    taps = np.array(preset['fir']['left'], dtype=float)
    magnitude = np.abs(np.polynomial.polynomial.polyval(np.exp(-2j * np.pi * freq / rate), taps))
    if magnitude.max() < 1e-6:
        raise ValueError('This FIR is silent, so there is no response to match.')
    wanted = np.maximum(20 * np.log10(np.maximum(magnitude, 1e-9)), -40)
    fitted = fs.fit_peq_to_curve(freq, np.zeros_like(freq), wanted, len(free),
                                 int(preset.get('sample_rate', fs.DSP_RATE)), -24.0, 12.0)
    response = np.ones_like(freq, dtype=complex)
    for band in fitted:
        response *= fs._band_response(band, freq, fs.DSP_RATE)
    error = 20 * np.log10(np.maximum(np.abs(response), 1e-9)) - wanted
    result = copy.deepcopy(bands)
    for index, band in zip(free, fitted):
        result[index] = band
    return {'bands': result, 'used': len(fitted), 'rms_error_db': round(float(np.sqrt(np.mean(error ** 2))), 2),
            'max_error_db': round(float(np.max(np.abs(error))), 2)}


def check_start(ip):
    with LOCK:
        if ip in _pending:
            raise ValueError('A FIR check is already running on this speaker.')
        before = storage.capture_live(ip)
        regs = before['registers']
        if regs['28'] != 0xF891:
            raise ValueError('This speaker is not in its working single-output (PBTL) mode.')
        if any(regs[r] != 0xAF80 for r in ('39', '3A', '3B')):
            raise ValueError('Set the output level to -30 dB before the FIR check.')
        if regs['11'] != 0x300 or not regs['41'] & 0x1000:
            raise ValueError('Send a tuning and unmute the speaker before the FIR check.')
        backup = storage._path(ip, 'before-fir-check')
        storage._save(backup, before)
        silent = copy.deepcopy(before)
        for side in ('left', 'right'):
            silent['ram'][side][3:131] = [0] * 128
        timer = threading.Timer(CHECK_SECONDS, _expire, (ip,))
        timer.daemon = True
        _pending[ip] = (before, timer)
        try:
            storage.restore_live(ip, silent)
        except Exception:
            check_finish(ip)
            raise
        timer.start()
        return {'backup': str(backup), 'seconds': CHECK_SECONDS}


def check_finish(ip):
    """Restore the state from before the check. Safe to call more than once."""
    with LOCK:
        entry = _pending.get(ip)
        if entry:
            entry[1].cancel()
            storage.restore_live(ip, entry[0])
            _pending.pop(ip, None)
        return {'restored': bool(entry)}


def _expire(ip):
    try:
        check_finish(ip)
    except Exception as error:
        print(f'FIR check restore failed for {ip}: {error}', flush=True)


def finish_all():
    for ip in list(_pending):
        _expire(ip)
