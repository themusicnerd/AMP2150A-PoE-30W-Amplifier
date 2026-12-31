"""Explicit saved-state operations, separated from experimental RAM Apply."""
from datetime import datetime, timezone
import json
import socket
import time
import uuid
from app_paths import app_data
import fs2105 as fs
from dsp_apply import LOCK, BASES, COUNTS, HARDWARE, REGISTERS, has_nonunity_fir, _save


COLD_START_WORDS = 131   # marker, input gains and FIR: everything before the EQ


def _path(ip, suffix):
    directory = app_data() / 'dsp-backups'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    return directory / f'{ip}-{stamp}-{uuid.uuid4().hex[:6]}-{suffix}.json'


def capture_live(ip):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.5)
        before = {r: fs.bridge_read_reg(sock, ip, r) for r in REGISTERS}
    if before[3] != 0x2019 or before[4] != 0xFFC1:
        raise ValueError('Saved-state operations are validated for FS2105SE FFC1 only.')
    ram = fs.read_rams(ip)
    return {'ip': ip, 'registers': {f'{r:02X}': v for r, v in before.items()}, 'ram': ram}


def restore_live(ip, snapshot):
    """Restore a captured working state without resets or persistence writes."""
    regs = {int(k, 16): v for k, v in snapshot['registers'].items()}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.5)
        def read(r): return fs.bridge_read_reg(sock, ip, r)
        def write(r, v): fs.bridge_write_reg(sock, ip, r, v)
        success = False
        try:
            write(0x11, 0x100); time.sleep(.05)
            if read(6) & 2: raise RuntimeError('DAC did not enter HiZ for saved-state restoration.')
            write(0x0B, 0x91)
            for r in (0x39, 0x3A, 0x3B): write(r, regs[r])
            for r in HARDWARE:
                if r not in (0x39, 0x3A, 0x3B): write(r, regs[r])
            for name, base in BASES.items():
                for i, word in enumerate(snapshot['ram'][name]):
                    if name != 'woofer' and 299 <= i <= 305: continue
                    write(0x46, base + i); write(0x42, word & 65535); write(0x43, (word >> 16) & 1023)
            for name, base in BASES.items():
                if fs._bridge_read_block(sock, ip, base, COUNTS[name]) != snapshot['ram'][name]:
                    raise RuntimeError('Restored RAM did not verify; output held in HiZ.')
            write(0x40, regs[0x40]); write(0x41, regs[0x41])
            for r in HARDWARE + (0x40, 0x41):
                mask = 0xFFFE if r == 0x18 else 0xFFFF
                if read(r) & mask != regs[r] & mask: raise RuntimeError('Restored hardware readback failed.')
            write(0x46, regs[0x46]); write(0x0B, regs[0x0B]); write(0x11, regs[0x11])
            if read(0) & 0x3D3C: raise RuntimeError('Protection fault after restoration.')
            success = True
        finally:
            if not success: write(0x11, 0x100)


def saved_commands(snapshot):
    """Boot replay includes working hardware and volume; never a reset prefix."""
    regs = {int(k, 16): v for k, v in snapshot['registers'].items()}
    commands = ['w 68 11 0100', 'd 32', 'w 68 0b 0091']
    for r in (0x39, 0x3A, 0x3B): commands.append(f'w 68 {r:02x} {regs[r]:04x}')
    for r in HARDWARE:
        if r not in (0x39, 0x3A, 0x3B): commands.append(f'w 68 {r:02x} {regs[r]:04x}')
    def coefficient(name, i):
        word = snapshot['ram'][name][i]
        commands.extend((f'w 68 46 {BASES[name]+i:04x}', f'w 68 42 {word & 65535:04x}', f'w 68 43 {(word >> 16) & 1023:04x}'))
    commands.append('d 64')
    for name in BASES:
        for i in range(len(snapshot['ram'][name])):
            if name != 'woofer' and 299 <= i <= 305: continue
            coefficient(name, i)
    # After a real power cut the chip lost the first words written, including the
    # input gain, so it played silence. Write that first block again once it is awake.
    for i in range(COLD_START_WORDS): coefficient('left', i)
    commands.extend((f'w 68 40 {regs[0x40]:04x}', f'w 68 41 {regs[0x41]:04x}', 'w 68 46 0000',
                     'w 68 0b 0000', f'w 68 11 {regs[0x11]:04x}', 'd 14'))
    return '\n'.join(commands) + '\n'


def write_saved(ip, preset, startup_db=-30.0):
    """Save the running tuning, hardware setup and output level for power-up.

    `startup_db` is the level the person agreed to; saving stops if the speaker
    is at any other level. The board adds each save to the older ones and
    refuses more once full, so the older saves are erased first.
    """
    preset = fs.normalize_preset(preset)
    if has_nonunity_fir(preset):
        raise ValueError('Unverified 128-tap FIR tests are RAM-only. Use unity FIR before saving flash.')
    with LOCK:
        snapshot = capture_live(ip)
        regs = snapshot['registers']
        if regs['28'] != 0xF891:
            raise ValueError('This speaker is not in its working single-output (PBTL) mode.')
        if any(abs(-.1875 * (511 - (regs[k] >> 7)) - float(startup_db)) > .01 for k in ('39', '3A', '3B')):
            raise ValueError('The output level changed. Check it, then save again.')
        if regs['11'] != 0x300:
            raise ValueError('Unmute the speaker before saving, or it would start up silent.')
        comparison = fs.compare_rams(preset, snapshot['ram'], preserve_compensation=True)
        if not comparison['match'] or not (regs['41'] & 0x1100) == 0x1100:
            raise ValueError('Apply and verify the current preset in RAM before saving it to flash.')
        backup = _path(ip, 'before-flash-write'); _save(backup, snapshot)
        cfg = saved_commands(snapshot)
        cfg_path = backup.with_suffix('.cfg'); cfg_path.write_text(cfg, encoding='utf-8')
        acd = fs.cfg_to_acd(cfg)
        fs.erase_flash(ip)
        try:
            result = fs.flash_acd(ip, acd)
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f'The older saves were erased but the new one failed: {error} '
                               'Keep the speaker powered and save again.') from error
        result.update(backup=str(backup), boot_cfg=str(cfg_path), ram_verified=True, startup_db=float(startup_db),
                      boot_replay_verified=False, warning='Flash transport acknowledged. Persistence is not verified until a deliberate reboot/readback.')
        _save(backup.with_name(backup.stem + '-result.json'), result)
        return result


def read_saved(ip):
    """Reboot to inspect saved DSP state, then restore the prior live RAM state.

    This is a decoded boot-loaded snapshot, not a raw SPI flash byte read.
    Playback must be stopped by the caller before reboot: saved startup gains
    can differ before the live -30 dB state is restored.
    """
    with LOCK:
        before = capture_live(ip)
        if any(before['registers'][k] != 0xAF80 for k in ('39', '3A', '3B')):
            raise ValueError('Set DAC levels to -30 dB before reading the saved startup configuration.')
        backup = _path(ip, 'before-read-flash'); _save(backup, before)
        reboot_started = False
        saved = None
        try:
            reboot_started = True
            reboot = fs.reboot_amp(ip)
            time.sleep(2.5)
            saved = capture_live(ip)
            saved_path = backup.with_name(backup.stem + '-saved-state.json'); _save(saved_path, saved)
        finally:
            if reboot_started: restore_live(ip, before)
        cfg = saved_commands(saved)
        acd = fs.cfg_to_acd(cfg)
        return {'ip': ip, 'live': saved['ram'], 'registers': saved['registers'], 'cfg': cfg, 'acd': acd,
                'records': (len(acd)-2)//8, 'reboot': reboot, 'live_restored': True,
                'backup': str(backup), 'saved_snapshot': str(saved_path), 'raw_flash_read': False}
