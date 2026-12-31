"""SAP-advertised L24 RTP with a software-timestamped PTPv2 follower.

No clock-master election or OS clock changes. Hardware interoperability still
needs verification; software timestamps are not a hardware PTP implementation.
"""
from collections import deque
import ipaddress
import math
import secrets
import select
import socket
import statistics
import struct
import sys
import threading
import time
import zlib

RATE = 48000
FRAMES = 48
SOURCE_PORT = 6518
PTP_GROUP = "224.0.1.129"
SAP_GROUP = "239.255.255.255"
SOURCE_NAME = "Amplifier Console - Test Source"


def local_interface(peer=None, explicit=None):
    if explicit:
        address = ipaddress.IPv4Address(explicit)
        if not address.is_private or address.is_multicast or address.is_unspecified:
            raise ValueError("Choose this computer's IPv4 address on the amplifier LAN.")
        return str(address)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((str(peer or "239.69.83.67"), 5004))
        return probe.getsockname()[0]


def timestamp_ns(packet):
    return int.from_bytes(packet[34:40], "big") * 1_000_000_000 + int.from_bytes(packet[40:44], "big")


def delay_request(identity, sequence, domain=0):
    p = bytearray(44)
    p[0], p[1], p[4] = 1, 2, domain
    struct.pack_into("!H", p, 2, len(p))
    p[20:28] = identity
    struct.pack_into("!HHBB", p, 28, 1, sequence, 1, 0x7f)
    return bytes(p)


class PtpFollower:
    def __init__(self, interface, domain=0):
        self.interface, self.domain = interface, int(domain)
        self.identity = bytes([2]) + secrets.token_bytes(7)
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.sockets = []
        self.worker = None
        self.error = None
        self.master = None
        self.grandmaster = None
        self.master_ip = None
        self.syncs = {}
        self.requests = {}
        self.offsets = deque(maxlen=9)
        self.offset = None
        self.last_sync = None
        self.last_reply = 0
        self.path_delay = None

    def open(self, timeout=12, cancel=None):
        try:
            for port in (319, 320):
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                self.sockets.append(s)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if sys.platform == "win32":
                    s.bind((self.interface, port))
                else:
                    # Elsewhere a socket bound to one address gets no multicast, and macOS only
                    # opens ports below 1024 without root on the wildcard address. The
                    # membership below still limits what arrives to the chosen interface.
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    s.bind(("", port))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.interface))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(PTP_GROUP) + socket.inet_aton(self.interface))
            self.worker = threading.Thread(target=self._run, daemon=True)
            self.worker.start()
            deadline = time.monotonic() + timeout
            while not self.ready.wait(.1):
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("Test source stopped while waiting for PTP.")
                if self.error:
                    raise RuntimeError(self.error)
                if time.monotonic() >= deadline:
                    raise RuntimeError("No verified PTPv2 timing: need Sync/Follow_Up and Delay_Resp on domain 0. Check the selected LAN interface and PTP leader.")
            return self
        except Exception:
            self.close()
            raise

    def close(self):
        self.stop_event.set()
        self.ready.clear()
        if self.worker:
            self.worker.join(timeout=1)
        for s in self.sockets:
            s.close()
        self.sockets.clear()

    def snapshot(self):
        with self.lock:
            age = (time.perf_counter_ns() - self.last_reply) / 1e9 if self.last_reply else None
            return {"locked": self.ready.is_set() and age is not None and age < 3.5,
                    "domain": self.domain, "leader_ip": self.master_ip,
                    "grandmaster_id": (self.grandmaster or self.master or b"").hex("-"),
                    "path_delay_us": round(self.path_delay / 1000, 1) if self.path_delay is not None else None,
                    "timing": "software timestamps", "error": self.error}

    def now_ns(self):
        with self.lock:
            if not self.ready.is_set() or time.perf_counter_ns() - self.last_reply > 3_500_000_000:
                raise RuntimeError("PTP timing was lost; transmission stopped.")
            return time.perf_counter_ns() + self.offset

    def _sync(self, t1, t2):
        with self.lock:
            self.last_sync = (t1, t2)

    def _receive(self, p, address, received):
        if len(p) < 34 or p[1] & 15 != 2 or p[4] != self.domain:
            return
        length = struct.unpack_from("!H", p, 2)[0]
        if length > len(p):
            return
        identity, kind = p[20:28], p[0] & 15
        if identity == self.identity:
            return
        seq = struct.unpack_from("!H", p, 30)[0]
        correction = struct.unpack_from("!q", p, 8)[0] // 65536
        if kind == 11 and len(p) >= 64:
            if self.master is None or identity == self.master:
                self.grandmaster = p[53:61]
            return
        if kind == 0 and len(p) >= 44:
            if self.master is None:
                self.master, self.master_ip = identity, address[0]
            if identity != self.master:
                return
            self.syncs[(identity, seq)] = (received, correction)
            if not struct.unpack_from("!H", p, 6)[0] & 0x0200:
                self._sync(timestamp_ns(p) + correction, received)
            if len(self.syncs) > 64:
                self.syncs.pop(next(iter(self.syncs)))
        elif kind == 8 and len(p) >= 44 and identity == self.master:
            item = self.syncs.pop((identity, seq), None)
            if item:
                self._sync(timestamp_ns(p) + correction + item[1], item[0])
        elif kind == 9 and len(p) >= 54 and identity == self.master and p[44:52] == self.identity:
            t3 = self.requests.pop(seq, None)
            with self.lock:
                pair = self.last_sync
                if t3 is None or pair is None:
                    return
                t1, t2 = pair
                t4 = timestamp_ns(p) - correction
                path = ((t2 - t1) + (t4 - t3)) // 2
                offset = ((t1 - t2) + (t4 - t3)) // 2
                if not -1_000_000 <= path <= 20_000_000:
                    return
                if self.offset is not None and abs(offset - self.offset) > 5_000_000:
                    self.error = "PTP clock stepped by more than 5 ms; restart the test source."
                    self.ready.clear()
                    return
                self.offsets.append(offset)
                target = int(statistics.median(self.offsets))
                self.offset = target if self.offset is None else self.offset + (target - self.offset) // 4
                self.path_delay, self.last_reply = path, received
                if len(self.offsets) >= 3:
                    self.ready.set()

    def _run(self):
        sequence = secrets.randbelow(65536)
        next_request = 0
        try:
            while not self.stop_event.is_set():
                for s in select.select(self.sockets, [], [], .05)[0]:
                    p, address = s.recvfrom(2048)
                    self._receive(p, address, time.perf_counter_ns())
                if self.master and self.last_sync and time.monotonic() >= next_request:
                    sequence = (sequence + 1) & 65535
                    self.requests[sequence] = time.perf_counter_ns()
                    self.sockets[0].sendto(delay_request(self.identity, sequence, self.domain), (PTP_GROUP, 319))
                    if len(self.requests) > 8:
                        self.requests.pop(next(iter(self.requests)))
                    next_request = time.monotonic() + .5
        except OSError as error:
            if not self.stop_event.is_set():
                self.error = f"PTP transport: {error}"
                self.ready.clear()


def stream_info(interface, group, port, channels=1, grandmaster=""):
    identity = f"{interface}|{group}|{port}|{channels}"
    return {"name": SOURCE_NAME, "origin_ip": interface, "multicast_addr": group,
            "port": int(port), "source_port": SOURCE_PORT, "channels": channels,
            "session_id": zlib.crc32(identity.encode()) & 0x7fffffff,
            "codec": f"L24/{RATE}/{channels}", "payload_type": 96,
            "grandmaster_id": grandmaster, "domain": 0}


def make_sdp(info):
    return ("\r\n".join([
        "v=0", f"o=- {info['session_id']} 1 IN IP4 {info['origin_ip']}",
        f"s={info['name']}", "i=Mono" if info['channels'] == 1 else "i=Left Right",
        f"c=IN IP4 {info['multicast_addr']}/32", "t=0 0",
        f"m=audio {info['port']} RTP/AVP {info['payload_type']}",
        f"a=rtpmap:{info['payload_type']} {info['codec']}",
        "a=ptime:1", "a=maxptime:1", "a=sendonly",
        f"a=source-filter: incl IN IP4 {info['multicast_addr']} {info['origin_ip']}",
        f"a=ts-refclk:ptp=IEEE1588-2008:{info['grandmaster_id']}:0",
        "a=mediaclk:direct=0", "a=clock-domain:PTPv2 0",
    ]) + "\r\n").encode("utf-8")


def make_sap(info, delete=False):
    return (struct.pack("!BBH", 0x24 if delete else 0x20, 0, info['session_id'] & 65535)
            + socket.inet_aton(info['origin_ip']) + b"application/sdp\0" + make_sdp(info))


class Session:
    def __init__(self, group="239.69.83.67", port=5004, channels=1, interface=None,
                 peer=None, stop=None, allow_gaps=False):
        group_ip = ipaddress.IPv4Address(group)
        if not group_ip.is_multicast or not 1 <= int(port) <= 65535 or channels not in (1, 2):
            raise ValueError("Choose a multicast address, valid port and one or two channels.")
        self.interface = local_interface(peer, interface)
        self.info = stream_info(self.interface, str(group_ip), int(port), channels)
        self.clock = PtpFollower(self.interface)
        self.stop = stop or threading.Event()
        self.allow_gaps = allow_gaps
        self.packet_socket = self.sap_socket = self.sap_worker = None
        self.sap_stop = threading.Event()
        self.next_sample = None
        self.seq, self.ssrc = secrets.randbelow(65536), secrets.randbits(32)
        self.packets = self.gaps = 0
        self.max_late_us = 0

    def __enter__(self):
        try:
            self.clock.open(cancel=self.stop)
            self.info['grandmaster_id'] = self.clock.snapshot()['grandmaster_id']
            self.packet_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.packet_socket.bind((self.interface, SOURCE_PORT))
            self.packet_socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.interface))
            self.packet_socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 32)
            self.sap_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sap_socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.interface))
            self.sap_socket.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 32)
            self._announce()
            self.sap_worker = threading.Thread(target=self._sap_loop, daemon=True)
            self.sap_worker.start()
            return self
        except Exception:
            self.__exit__(None, None, None)
            raise

    def _announce(self, delete=False):
        self.sap_socket.sendto(make_sap(self.info, delete), (SAP_GROUP, 9875))

    def _sap_loop(self):
        while not self.sap_stop.wait(2):
            try:
                self._announce()
            except OSError:
                return

    def send(self, payload):
        if len(payload) != FRAMES * self.info['channels'] * 3:
            raise ValueError("AES67 packet must contain exactly 48 L24 samples per channel.")
        if self.next_sample is None:
            self.next_sample = math.ceil((self.clock.now_ns() + 2_000_000) / 1_000_000) * FRAMES
        deadline = self.next_sample * 1_000_000_000 // RATE
        while not self.stop.is_set():
            delay = deadline - self.clock.now_ns()
            if delay <= 0:
                break
            if delay > 250_000:
                time.sleep((delay - 150_000) / 1e9)
        if self.stop.is_set():
            return False
        late = max(0, self.clock.now_ns() - deadline)
        self.max_late_us = max(self.max_late_us, late // 1000)
        if late > 10_000_000:
            if not self.allow_gaps:
                raise RuntimeError("AES67 scheduling missed 10 ms; measurement stopped. Retry or use a supported soundcard output.")
            self.gaps += 1
            self.next_sample = self.clock.now_ns() * RATE // 1_000_000_000
        header = struct.pack("!BBHII", 0x80, self.info['payload_type'], self.seq,
                             self.next_sample & 0xffffffff, self.ssrc)
        self.packet_socket.sendto(header + payload, (self.info['multicast_addr'], self.info['port']))
        self.seq = (self.seq + 1) & 65535
        self.next_sample += FRAMES
        self.packets += 1
        return True

    def snapshot(self):
        return {**self.info, "clock": self.clock.snapshot(), "packets": self.packets,
                "schedule_gaps": self.gaps, "max_late_us": self.max_late_us,
                "sap": self.sap_socket is not None}

    def __exit__(self, *_):
        self.sap_stop.set()
        if self.sap_worker:
            self.sap_worker.join(timeout=1)
        if self.sap_socket:
            try:
                self._announce(delete=True)
            except OSError:
                pass
            self.sap_socket.close()
            self.sap_socket = None
        if self.packet_socket:
            self.packet_socket.close()
            self.packet_socket = None
        self.clock.close()
