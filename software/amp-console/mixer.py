"""Audiocom register transport for the A408 mixer that feeds the single output."""
import math
import socket
import struct
import time

MODE = 0x0006
GAIN = 0x3000
DELAY = 0x3400
MIX_DELAY = 0x8000
MIX_ENABLED = 0x8000
MAX_GAIN = 0x6FFF
MAX_DELAY = 0xFFF
INPUTS = 8  # one row of the 8 x 8 matrix
OUTPUT_2 = GAIN + 32  # feeds the chip's second input, which older tunings add to the same speaker


def db_to_word(db):
    # −6 and −12 dB mean exactly a half and a quarter, as in the board manual, so
    # four full-scale inputs at −12 dB add up to full scale and no more.
    halves = round(db / -6.0206)
    if 0 <= halves <= 8 and abs(db + halves * 6.0206) < .025 * max(1, halves):
        return 4096 >> halves
    return round(4096 * 10 ** (db / 20))


def word_to_db(word):
    level = word & 0x7FFF
    return round(20 * math.log10(level / 4096), 2) if 0 < level <= MAX_GAIN else None


class MixerError(Exception):
    pass


class Mixer:
    def __init__(self, ip):
        self.ip = ip
        self.sequence = 0

    def _packet(self, opcode, address, word=0):
        self.sequence = (self.sequence + 1) & 0xFFFF
        return struct.pack("!6H", 0x271E, 12, self.sequence, opcode, address, word)

    def read(self, address):
        packet = self._packet(0x0201, address)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
                connection.connect((self.ip, 4440))
                connection.send(packet)
                deadline = time.monotonic() + 1.25
                while time.monotonic() < deadline:
                    connection.settimeout(max(0.001, deadline - time.monotonic()))
                    reply = connection.recv(128)
                    if len(reply) == 12 and reply[:10] == packet[:10]:
                        return int.from_bytes(reply[10:], "big")
        except OSError:
            pass
        raise MixerError(f"The board did not confirm mixer register 0x{address:04X}.")

    def write(self, address, word):
        if address != MODE and address not in range(GAIN, GAIN + INPUTS) and address not in range(OUTPUT_2, OUTPUT_2 + INPUTS) and address not in range(DELAY, DELAY + INPUTS):
            raise MixerError("Unsupported mixer register.")
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
                connection.connect((self.ip, 4440))
                connection.send(self._packet(0x0202, address, word))
        except OSError:
            raise MixerError("The mixer command could not be sent.") from None
        if self.read(address) != word:
            raise MixerError(f"The board did not apply mixer register 0x{address:04X}.")

    def snapshot(self):
        """Every input's gain (None is off) and delay into output 1."""
        gains = [self.read(GAIN + i) for i in range(INPUTS)]
        delays = [self.read(DELAY + i) for i in range(INPUTS)]
        second = [self.read(OUTPUT_2 + i) for i in range(INPUTS)]
        mode = self.read(MODE)
        return {
            "gains_db": [word_to_db(g) if g & MIX_ENABLED else None for g in gains],
            "delays": [d & MAX_DELAY for d in delays],
            "doubled": [i + 1 for i, g in enumerate(second) if g & MIX_ENABLED],
            "mix_delay": bool(mode & MIX_DELAY),
            "baseline": {"gains": gains, "delays": delays, "second": second, "mode": mode},
        }

    def apply(self, gains_db, delays, baseline):
        """Set the inputs that feed output 1. Missing or None entries are switched off."""
        if not isinstance(gains_db, list) or not 1 <= len(gains_db) <= INPUTS or any(
                g is not None and (type(g) not in (int, float) or not -60 <= g <= 16.9) for g in gains_db):
            raise MixerError("Enter input gains from −60 to +16.9 dB.")
        if not isinstance(delays, list) or len(delays) != len(gains_db) or any(type(d) is not int or not 0 <= d <= 1440 for d in delays):
            raise MixerError("Enter a whole delay value from 0 to 1440 samples for each input.")
        current = self.snapshot()
        if current["baseline"] != baseline:
            raise MixerError("The mixer changed since it was loaded. Read it again before applying.")
        if any((g & 0x7FFF) > MAX_GAIN for g in baseline["gains"] + baseline["second"]):
            raise MixerError("This board has standby routes. Mixer mode was left alone.")
        if any(delays) and not current["mix_delay"]:
            # This flag is global. Avoid switching an A408 with configured backup routes.
            for output in range(1, 8):
                for source in range(INPUTS):
                    if (self.read(GAIN + output * 32 + source) & 0x7FFF) > MAX_GAIN:
                        raise MixerError("This board has standby routes. Mixer mode was left alone.")
        changes = []
        for i in range(INPUTS):
            db, old = (gains_db + [None] * INPUTS)[i], baseline["gains"][i]
            changes.append((GAIN + i, old, old & ~MIX_ENABLED if db is None else MIX_ENABLED | db_to_word(db)))
            if i < len(delays):
                changes.append((DELAY + i, baseline["delays"][i], (baseline["delays"][i] & ~MAX_DELAY) | delays[i]))
        # The board routes Dante 2 to output 2 by default. Any chip tuning that mixes both of
        # its inputs would then play Dante 2 twice, 6 dB louder, so output 2 stays off.
        changes += [(OUTPUT_2 + i, old, old & ~MIX_ENABLED) for i, old in enumerate(baseline["second"])]
        # Turn things down before anything goes up, so the mix is never louder than either end.
        level = lambda word: word & 0x7FFF if word & MIX_ENABLED else 0
        changes.sort(key=lambda c: level(c[2]) - level(c[1]) if c[0] < DELAY else 0)
        if any(delays):
            changes.insert(0, (MODE, baseline["mode"], baseline["mode"] | MIX_DELAY))
        attempted = []
        try:
            for address, old, new in changes:
                if old != new:
                    attempted.append((address, old))
                    self.write(address, new)
            return self.snapshot()
        except MixerError as error:
            restored = True
            for address, old in reversed(attempted):
                try:
                    if self.read(address) != old:
                        self.write(address, old)
                except MixerError:
                    restored = False
            if not restored:
                raise MixerError("A mixer update failed and rollback could not be verified. Read the board settings.") from error
            raise

    def restore(self, gains_db, delays):
        """Put a kept mix back, but only over the defaults the board loads when it restarts."""
        baseline = self.snapshot()["baseline"]
        words = lambda row: [word if word & MIX_ENABLED else 0 for word in row]
        if words(baseline["gains"]) != [0x9000] + [0] * 7 or words(baseline["second"]) != [0, 0x9000] + [0] * 6:
            return False
        self.apply(gains_db, delays, baseline)
        return True
