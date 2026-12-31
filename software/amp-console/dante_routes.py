"""Narrow, readback-verified ARC routing for single-RX test amplifiers.

Wire layouts reference NetAudio (Unlicense). No device security is bypassed.
"""
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import threading
import time

from app_paths import app_data


class RouteError(RuntimeError):
    pass


def private_ip(ip):
    address = ipaddress.IPv4Address(ip)
    if not address.is_private or address.is_multicast or address.is_unspecified or address.is_loopback:
        raise ValueError("Enter the amplifier's private LAN IPv4 address.")
    return str(address)


def packet(opcode, payload=b"\0\0", sequence=None):
    return struct.pack("!4H", 0x2729, 8 + len(payload),
                       secrets.randbelow(65536) if sequence is None else sequence, opcode) + payload


def exchange(ip, request, timeout=1.5):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((private_ip(ip), 4440))
        for _ in range(2):
            s.send(request)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                s.settimeout(max(.001, deadline - time.monotonic()))
                try:
                    reply = s.recv(8192)
                except socket.timeout:
                    break
                if len(reply) < 10 or reply[4:8] != request[4:8]:
                    continue
                if struct.unpack_from("!H", reply, 2)[0] != len(reply):
                    raise RouteError("Malformed Dante control reply.")
                if struct.unpack_from("!H", reply, 8)[0] != 1:
                    raise RouteError(f"Amp rejected Dante command 0x{int.from_bytes(request[6:8], 'big'):04X}.")
                return reply
    raise RouteError("No matching Dante control response from this amplifier.")


def label(reply, offset):
    if not offset:
        return ""
    if offset >= len(reply):
        raise RouteError("Invalid channel-label pointer in receiver reply.")
    end = reply.find(b"\0", offset)
    if end < 0:
        raise RouteError("Unterminated channel label in receiver reply.")
    return reply[offset:end].decode("utf-8", errors="strict")


def parse_receiver(reply):
    if len(reply) < 32:
        raise RouteError("Receiver channel 1 was not returned.")
    number, _, _, channel_pointer, device_pointer, name_pointer, state, substate = struct.unpack_from("!8H", reply, 12)
    if number != 1:
        raise RouteError("Expected receiver channel 1.")
    return {"channel": number, "name": label(reply, name_pointer),
            "source_channel": label(reply, channel_pointer),
            "source_device": label(reply, device_pointer),
            "state": state, "subscription_state": substate}


def parse_sources(reply, channels):
    """Source of every receive channel. Records are 20 bytes; test routing uses channel 1 only."""
    sources = []
    for index in range(channels):
        at = 12 + index * 20
        if at + 16 > len(reply) or struct.unpack_from("!H", reply, at)[0] != index + 1:
            break
        channel, device = struct.unpack_from("!2H", reply, at + 6)
        sources.append({"channel": index + 1, "source_channel": label(reply, channel), "source_device": label(reply, device)})
    return sources


def parse_flows(reply):
    """Parse legacy 0x3200 pointer tables, including external-flow ownership."""
    if len(reply) < 14:
        raise RouteError("Truncated receiver-flow reply.")
    maximum, count = reply[10:12]
    if not 1 <= maximum <= 32 or count > maximum or 12 + maximum * 2 > len(reply):
        raise RouteError("Invalid receiver-flow table.")
    pointers = [struct.unpack_from("!H", reply, 12 + i * 2)[0] for i in range(maximum)]
    pointers = [x for x in pointers if x]
    if len(pointers) != count or pointers != sorted(set(pointers)):
        raise RouteError("Invalid receiver-flow pointers.")
    flows = []
    for i, start in enumerate(pointers):
        end = pointers[i + 1] if i + 1 < len(pointers) else len(reply)
        if start < 12 + maximum * 2 or start + 18 > end:
            raise RouteError("Truncated receiver-flow record.")
        number, flags, rate, encoding, interfaces, slots, words = struct.unpack_from("!HHIIHHH", reply, start)
        if not 1 <= interfaces <= 2 or not 1 <= slots <= 64 or not 1 <= words <= 4:
            raise RouteError("Unsupported receiver-flow layout.")
        table_end = start + 18 + 2 * (interfaces + slots + 1)
        if table_end > end:
            raise RouteError("Truncated flow pointer table.")

        def ptr(index, length):
            at = struct.unpack_from("!H", reply, start + 18 + index * 2)[0]
            if at < table_end or at + length > end:
                raise RouteError("Invalid receiver-flow descriptor.")
            return at

        destinations = []
        for index in range(interfaces):
            at = ptr(index, 4)
            size, family, port = struct.unpack_from("!BBH", reply, at)
            if size not in (4, 8) or family != 2 or at + size > end:
                raise RouteError("Unsupported receiver-flow destination.")
            destinations.append({"port": port, "ip": socket.inet_ntoa(reply[at + 4:at + 8]) if size == 8 else None})
        mapping = []
        for slot in range(slots):
            at = ptr(interfaces + slot, words * 2)
            channels = []
            for word_index in range(words):
                bits = struct.unpack_from("!H", reply, at + word_index * 2)[0]
                channels.extend(word_index * 16 + bit + 1 for bit in range(16) if bits & (1 << bit))
            mapping.append(channels)
        status = ptr(interfaces + slots, 16)
        transport, identity_pointer = struct.unpack_from("!HH", reply, status + 12)
        identity = None
        if transport == 3:
            at = identity_pointer
            if at < table_end or at + 28 > end or reply[at] != 14:
                raise RouteError("Invalid external-flow identity.")
            mask = struct.unpack_from("!H", reply, at + 2)[0]
            if mask & 3 != 3:
                raise RouteError("External flow has no complete source identity.")
            identity = {"origin_ip": socket.inet_ntoa(reply[at + 4:at + 8]),
                        "session_id": struct.unpack_from("!Q", reply, at + 8)[0],
                        "clock_offset": struct.unpack_from("!I", reply, at + 24)[0]}
        flows.append({"number": number, "flags": flags, "rate": rate, "encoding": encoding,
                      "destinations": destinations, "mapping": mapping, "identity": identity})
    return flows


def read_route(ip):
    ip = private_ip(ip)
    count = exchange(ip, packet(0x1000))
    channels = struct.unpack_from("!H", count, 14)[0] if len(count) >= 16 else 0
    if not 1 <= channels <= 8:
        raise RouteError("Reading sources needs an amp set to receive 1 to 8 Dante channels. Use Dante Controller for this device.")
    receivers = exchange(ip, packet(0x3000, bytes.fromhex("0000000100010000")))
    flows = exchange(ip, packet(0x3200, bytes.fromhex("0000000100010000")))
    return {"ip": ip, **parse_receiver(receivers), "sources": parse_sources(receivers, channels), "flows": parse_flows(flows),
            "receiver_hex": receivers.hex(), "flows_hex": flows.hex()}


def transmit_names(ip, channels):
    """Names of the first transmit channels as Dante Controller shows them. Blank means the default."""
    reply = exchange(ip, packet(0x2010, bytes.fromhex("0000000100010000")))
    names = {}
    for index in range(channels):
        if 18 + index * 6 > len(reply):
            break
        _, number, offset = struct.unpack_from("!3H", reply, 12 + index * 6)
        names[number] = label(reply, offset)
    return [names.get(n + 1, "") for n in range(channels)]


def name_transmit(ip, channel, name):
    encoded = name.encode("ascii")
    if not 1 <= len(encoded) <= 31:
        raise RouteError("Use a channel name of 1 to 31 characters.")
    exchange(ip, packet(0x2013, struct.pack("!8H", 0, 0x0201, 0, channel, 24, 0, 0, 0) + encoded + b"\0"))


def native_subscription(channel, device=None, source=None):
    body = bytearray(44)
    struct.pack_into("!HHH", body, 0, 0, 0x0201, channel)
    if device and source:
        strings = []
        for value in (source, device):
            encoded = value.encode("utf-8")
            if not encoded or len(encoded) > 255 or b"\0" in encoded:
                raise RouteError("Invalid saved source name.")
            strings.append(encoded + b"\0")
        struct.pack_into("!HH", body, 6, 52, 52 + len(strings[0]))
        body.extend(b"".join(strings))
    return packet(0x3010, body)


def external_subscription(info, active=True):
    """SW/NetAudio's bitmap form, scoped to RX1 and stream slot 1."""
    body = bytearray(24)
    struct.pack_into("!H", body, 2, 0x0202)
    struct.pack_into("!5H", body, 12, 1, int(info['channels']), 1, 24, 60)
    if int(info['channels']) != 1:
        raise RouteError("Automatic test routing currently uses one mono source channel.")
    body.extend(struct.pack("!BBH", 8, 2, int(info['port'])) + socket.inet_aton(info['multicast_addr']))
    body.extend(struct.pack("!HH", 0x0e00, 0x000b) + socket.inet_aton(info['origin_ip'])
                + struct.pack("!Q", int(info['session_id'])) + b"\0" * 8
                + struct.pack("!I", int(info.get('clock_offset', 0))))
    body.extend(struct.pack("!H", 1 if active else 0))
    return packet(0x3201, body)


def owned_flow(route, info):
    for flow in route['flows']:
        identity = flow['identity']
        if identity and identity['origin_ip'] == info['origin_ip'] and identity['session_id'] == info['session_id']:
            if flow['mapping'] and 1 in flow['mapping'][0] and any(
                    d['ip'] == info['multicast_addr'] and d['port'] == info['port'] for d in flow['destinations']):
                return True
    return False


def connected_inputs(route, info):
    """Every receive channel that this computer's network source feeds."""
    found = set()
    for flow in route['flows']:
        identity = flow['identity']
        if identity and identity['origin_ip'] == info['origin_ip'] and identity['session_id'] == info['session_id']:
            found.update(channel for slot in flow['mapping'] for channel in slot)
    return sorted(found)


def same_native(a, b):
    matches = (a['source_device'], a['source_channel']) == (b['source_device'], b['source_channel'])
    return matches and (bool(b['source_device']) or not any(1 in sum(f['mapping'], []) for f in a['flows']))


class RouteManager:
    def __init__(self, folder=None):
        self.folder = Path(folder) if folder else app_data() / 'route-backups'
        self.lock = threading.RLock()

    def _path(self, ip):
        return self.folder / (private_ip(ip).replace('.', '-') + '.json')

    def _load(self, ip):
        path = self._path(ip)
        return json.loads(path.read_text('utf-8')) if path.exists() else None

    def _save(self, journal):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(journal['original']['ip'])
        temp = path.with_suffix('.tmp')
        with temp.open('w', encoding='utf-8') as f:
            json.dump(journal, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)

    def status(self, ip):
        with self.lock:
            current, saved = read_route(ip), self._load(ip)
            return {'current': current, 'backup': saved, 'backup_file': str(self._path(ip)) if saved else None}

    def capture(self, ip):
        with self.lock:
            current, saved = read_route(ip), self._load(ip)
            if saved and saved['state'] in ('switching', 'testing', 'restore_failed'):
                raise RouteError("A previous test route still needs restoring. Use Restore previous source first.")
            if not current['source_device'] and any(f['identity'] and 1 in sum(f['mapping'], []) for f in current['flows']):
                raise RouteError("The original source is an external AES67 flow. Automatic backup/restore currently requires a native Dante source or an unsubscribed channel.")
            saved = {'version': 1, 'state': 'captured', 'saved_at': time.time(), 'original': current, 'test': None}
            self._save(saved)
            return saved

    def takeover(self, ip, info):
        raise RouteError("Automatic AES67 takeover is disabled pending A408 compatibility verification. The source is advertised for manual routing in Dante Controller; the original route backup is preserved.")
        # Retain the staged implementation for protocol verification against a
        # known-good A408 request before enabling writes from the application.
        with self.lock:
            saved = self._load(ip)
            if not saved or saved['state'] != 'captured':
                raise RouteError("Read and save the original route before switching to the test source.")
            current = read_route(ip)
            if not same_native(current, saved['original']):
                raise RouteError("The amp's source changed after backup; read and save it again before testing.")
            saved.update(state='switching', test=info)
            self._save(saved)  # durable BEFORE sending any route mutation
            try:
                exchange(ip, external_subscription(info))
                for _ in range(16):
                    current = read_route(ip)
                    if owned_flow(current, info) and current['state'] == 0x0101:
                        saved['state'] = 'testing'
                        self._save(saved)
                        return self.status(ip)
                    time.sleep(.2)
                raise RouteError("The amp did not establish the test flow. Its standard Dante AES67 mode may need enabling in Dante Controller.")
            except Exception as error:
                try:
                    self.restore(ip)
                except Exception as restore_error:
                    raise RouteError(f"Test routing failed: {error}. Restore also needs attention: {restore_error}") from error
                raise RouteError(f"Test routing failed; original source restored. {error}") from error

    def arm(self, ip, info):
        """Remember source identity for manual routing through Dante Controller."""
        with self.lock:
            saved = self._load(ip)
            if not saved or saved['state'] != 'captured':
                raise RouteError("Save the original route before starting this test.")
            saved['test'] = info
            self._save(saved)

    def restore(self, ip):
        with self.lock:
            saved = self._load(ip)
            if not saved:
                raise RouteError("There is no saved source for this amp.")
            current, original = read_route(ip), saved['original']
            if same_native(current, original) and not (saved.get('test') and owned_flow(current, saved['test'])):
                saved['state'] = 'restored'
                self._save(saved)
                return self.status(ip)
            if not saved.get('test') or not owned_flow(current, saved['test']):
                raise RouteError("The amp is using a different source now. Restore was skipped to preserve that change.")
            try:
                # Clear only RX1's test subscription, then restore its saved names.
                exchange(ip, native_subscription(1))
                if original['source_device']:
                    exchange(ip, native_subscription(1, original['source_device'], original['source_channel']))
                for _ in range(12):
                    current = read_route(ip)
                    if same_native(current, original) and not owned_flow(current, saved['test']):
                        if original['source_device'] and current['state'] != 0x0101:
                            time.sleep(.2)
                            continue
                        saved['state'] = 'restored'
                        self._save(saved)
                        return self.status(ip)
                    time.sleep(.2)
                raise RouteError("Original source names were sent but restoration was not confirmed. Check Dante Controller.")
            except Exception:
                saved['state'] = 'restore_failed'
                self._save(saved)
                raise


ROUTES = RouteManager()
