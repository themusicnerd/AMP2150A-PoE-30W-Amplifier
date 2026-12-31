"""Verified volatile preset application for the AMP2105A / FS2105SE.

Never resets the chip, writes flash, changes DAC volumes or reconfigures Dante.
The baseline is saved before coefficient writes. Failed applications restore
the baseline coefficients where possible. The output resumes only if all of
them and the hardware settings read back; otherwise it stays in HiZ.
"""
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid

from app_paths import app_data
import fs2105 as fs

LOCK = threading.RLock()
BASES = {'left': 0, 'right': 0x200, 'woofer': 0x400}
COUNTS = {'left': 308, 'right': 308, 'woofer': 38}
COMPENSATION = frozenset(range(299, 306))
HARDWARE = (0x15, 0x17, 0x18, 0x19, 0x28, 0x30, 0x39, 0x3A, 0x3B,
            0x3C, 0x5C, 0x5D, 0x5E, 0x5F, 0x60)
REGISTERS = (0, 3, 4, 5, 6, 0x0B, 0x11, 0x40, 0x41, 0x46) + HARDWARE
FAULT_MASK = 0x3D3C


def _save(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8') as out:
        json.dump(value, out, indent=2, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, path)


def _digest(ram):
    return hashlib.sha256(json.dumps(ram, sort_keys=True).encode()).hexdigest()


def _preserved(name, index):
    return name != 'woofer' and index in COMPENSATION


def has_nonunity_fir(preset):
    return any(abs(float(value) - (1.0 if i == 0 else 0.0)) > 1e-9
               for side in ('left', 'right')
               for i, value in enumerate(preset['fir']['left' if preset['fir'].get('synced') else side]))


def apply_verified(ip, preset, *, backup_dir=None, timeout=.5, allow_unverified_fir=False,
                   bypass=None):
    """Apply coefficients and enable main EQ, preserving live hardware settings.

    Existing dynamics bypass choices are retained unless `bypass` gives them,
    as {'dynamics': bool, 'limiter': bool}. Compensation words that did
    not accept writes on the tested SE device are preserved, with their stage
    bypassed. This does not support changing that seven-tap compensation filter.
    """
    address = ipaddress.IPv4Address(ip)
    if not address.is_private or address.is_loopback or address.is_multicast:
        raise ValueError('Enter a private amplifier LAN address.')
    ip = str(address)
    preset = fs.normalize_preset(preset)
    experimental_fir = has_nonunity_fir(preset)
    target = dict(zip(BASES, fs.build_rams(preset)))
    directory = Path(backup_dir) if backup_dir is not None else app_data() / 'dsp-backups'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    stem = f'{ip}-{stamp}-{uuid.uuid4().hex[:6]}'
    backup_path = directory / f'{stem}-before.json'
    result_path = directory / f'{stem}-result.json'
    result = {'ip': ip, 'preset': preset['name'], 'flash_written': False,
              'backup': str(backup_path), 'report': str(result_path),
              'verified': False, 'preserved_compensation_words': 14,
              'note': 'Live hardware, volumes and dynamics bypass selections preserved; main EQ enabled; seven-tap compensation stage bypassed.'}
    with LOCK, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        def read(reg): return fs.bridge_read_reg(sock, ip, reg)
        def write(reg, value): fs.bridge_write_reg(sock, ip, reg, value)
        def stopped():
            write(0x11, 0x100)
            for _ in range(100):
                if not read(6) & 2: return
                time.sleep(.002)
            raise RuntimeError('DAC did not enter HiZ. Coefficients were not changed.')
        def read_all():
            return {n: fs._bridge_read_block(sock, ip, b, COUNTS[n]) for n, b in BASES.items()}
        def write_word(name, index, value):
            write(0x46, BASES[name] + index)
            write(0x42, value & 0xFFFF)
            write(0x43, (value >> 16) & 0x3FF)
        def mismatches(ram):
            """Words that still differ after a stray bad write or read has been tried again."""
            live, retried = read_all(), 0
            wrong = [(n, i) for n in BASES for i, (a, b) in enumerate(zip(live[n], ram[n])) if a != (b & fs.RAM_MASK)]
            for _ in range(2):
                if not 0 < len(wrong) <= 8: break
                for name, index in wrong:
                    retried += 1
                    if not _preserved(name, index): write_word(name, index, ram[name][index])
                    live[name][index] = fs._bridge_read_block(sock, ip, BASES[name] + index, 1)[0]
                wrong = [(n, i) for n, i in wrong if live[n][i] != (ram[n][i] & fs.RAM_MASK)]
            return live, wrong, retried
        def write_all(ram):
            for name in BASES:
                for index, value in enumerate(ram[name]):
                    if not _preserved(name, index): write_word(name, index, value)
        def verify_hardware(before):
            for reg in HARDWARE:
                # I2SSET bit 0 is a live BCLK indication, not a configuration bit.
                mask = 0xFFFE if reg == 0x18 else 0xFFFF
                if read(reg) & mask != before[reg] & mask:
                    raise RuntimeError(f'Hardware setting 0x{reg:02X} changed; output held in HiZ.')

        before = {r: read(r) for r in REGISTERS}
        if before[3] != 0x2019 or before[4] != 0xFFC1:
            raise ValueError('Verified RAM Apply is currently validated for FS2105SE revision FFC1 only.')
        # FFC1 hardware accepted these RAM words, but the isolated 1 kHz LPF
        # test produced no audible change.
        # Do not mistake coefficient readback for supported processing.
        if experimental_fir and allow_unverified_fir is not True:
            raise ValueError('128-tap FIR playback is not verified on FS2105SE FFC1. Confirm the unverified FIR warning to try it in RAM.')
        if experimental_fir and any(before[r] != 0xAF80 for r in (0x39, 0x3A, 0x3B)):
            raise ValueError('Set all amp DAC output gains to -30 dB before an unverified FIR RAM test.')
        result['unverified_fir_test'] = experimental_fir
        if experimental_fir:
            result['warning'] = 'FIR coefficient storage is verified; audible FIR processing on FS2105SE remains unverified. RAM only.'
        if before[0x28] != 0xF891:
            raise ValueError('Set up and verify the AMP2105A PBTL mode before applying a preset.')
        if before[0] & FAULT_MASK:
            raise RuntimeError('The amplifier reports a protection fault; preset not applied.')
        if before[0x11] not in (0x100, 0x200, 0x300):
            raise RuntimeError('Amplifier must be in HiZ, Mute or Play before applying.')
        backup = {'ip': ip, 'utc': stamp, 'registers': {f'{r:02X}': f'{v:04X}' for r, v in before.items()},
                  'read_method': 'Re-address each coefficient halfword; no reset; volatile only'}
        _save(backup_path, backup)
        baseline = None
        ram_started = False
        success = resumed = False
        try:
            stopped()
            write(0x0B, 0x91)
            baseline = read_all()
            backup.update(ram=baseline, sha256=_digest(baseline))
            _save(backup_path, backup)
            if json.loads(backup_path.read_text(encoding='utf-8'))['sha256'] != _digest(baseline):
                raise RuntimeError('Backup verification failed; coefficients not changed.')
            for name in ('left', 'right'):
                target[name][299:306] = baseline[name][299:306]
            ram_started = True
            write_all(target)
            live, wrong, result['words_retried'] = mismatches(target)
            if wrong:
                result['mismatches'] = {n: [i for m, i in wrong if m == n] for n in BASES}
                raise RuntimeError('DSP coefficient readback failed; preset not enabled.')
            # Preserve working hardware and dynamics bypasses. Main EQ must be
            # enabled to make preset bands effective; DAC/output routing stays live.
            dspcfg = before[0x40] | 0x0004
            for name, bit in (('dynamics', 0x200), ('limiter', 0x100)):
                if bypass is not None and name in bypass:
                    dspcfg = dspcfg | bit if bypass[name] else dspcfg & ~bit
            dspctrl = before[0x41] | 0x1100
            write(0x40, dspcfg)
            write(0x41, dspctrl)
            if read(0x40) != dspcfg or read(0x41) != dspctrl:
                raise RuntimeError('DSP enable readback failed.')
            verify_hardware(before)
            write(0x46, before[0x46])
            write(0x0B, before[0x0B])
            write(0x11, before[0x11])
            for _ in range(3):
                time.sleep(.05)
                if read(0) & FAULT_MASK:
                    raise RuntimeError('Protection fault after preset application.')
            verify_hardware(before)
            if read(0x11) != before[0x11]:
                raise RuntimeError('Output power state was not restored.')
            result.update(verified=True, words_verified=sum(COUNTS.values()),
                          words_programmed=640, coefficient_sha256=_digest(live),
                          hardware_preserved=True, volumes={f'{r:02X}': f'{read(r):04X}' for r in (0x39, 0x3A, 0x3B)},
                          dsp_registers={'40': f'{dspcfg:04X}', '41': f'{dspctrl:04X}'})
            success = True
        except Exception as error:
            result['error'] = str(error)
            try:
                stopped()
                write(0x0B, 0x91)
                if ram_started and baseline is not None:
                    write_all(baseline)
                    if mismatches(baseline)[1]:
                        raise RuntimeError('Baseline RAM restoration did not verify.')
                write(0x40, before[0x40]); write(0x41, before[0x41])
                if read(0x40) != before[0x40] or read(0x41) != before[0x41]:
                    raise RuntimeError('DSP settings were not restored.')
                verify_hardware(before)
                result['rollback_verified'] = True
                if not read(0) & FAULT_MASK:
                    write(0x46, before[0x46]); write(0x0B, before[0x0B])
                    write(0x11, before[0x11])
                    resumed = read(0x11) == before[0x11] and not read(0) & FAULT_MASK
            except Exception as restore_error:
                result['rollback_error'] = str(restore_error)
            state = ('The earlier tuning is back and the output is as it was. Send again to retry.' if resumed
                     else 'The output is off. Check the speaker before pressing Play.')
            raise RuntimeError(f'{error} {state} Backup: {backup_path}') from error
        finally:
            try:
                write(0x46, before[0x46]); write(0x0B, before[0x0B])
            finally:
                if not success and not resumed: write(0x11, 0x100)
                _save(result_path, result)
    return result
