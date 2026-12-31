"""Listen for Audiocom A408 discovery announcements on the local LAN."""
import ipaddress
import re
import socket
from threading import Lock, Thread
from time import monotonic, sleep

ANNOUNCEMENT_PORT = 9887
EXPIRES_AFTER = 35


def parse_announcement(packet, sender):
    if len(packet) < 59 or packet[:2] != b"\xab\x10":
        return None
    ip, port = sender
    address = ipaddress.IPv4Address(ip)
    if port != 9880 or not address.is_private or packet[21:25] != address.packed:
        return None
    device_length = packet[39]
    end = 40 + device_length
    if not 1 <= device_length <= 40 or end > len(packet):
        return None
    device = packet[40:end].decode("ascii", errors="replace")
    if not re.fullmatch(r"Audiocom-a408-[0-9a-f]{4}", device, flags=re.I):
        return None
    mac = packet[25:31].hex(":")
    # Some firmware adds a six-digit FPGA build before its human-readable name.
    hostname = ""
    if re.fullmatch(rb"[0-9]{6} ", packet[end:end + 7]):
        name = packet[end + 7:end + 39].split(b"\0", 1)[0]
        if name and name.isascii() and all(32 <= char < 127 for char in name):
            hostname = name.decode("ascii")
    return {"ip": ip, "id": device, "hostname": hostname, "mac": mac}


class Discovery:
    def __init__(self):
        self.devices = {}
        self.error = None
        self.lock = Lock()

    def start(self):
        Thread(target=self._listen, daemon=True).start()

    def _listen(self):
        while True:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
                    listener.bind(("", ANNOUNCEMENT_PORT))
                    with self.lock:
                        self.error = None
                    while True:
                        packet, sender = listener.recvfrom(2048)
                        device = parse_announcement(packet, sender)
                        if device:
                            with self.lock:
                                self.devices[device["mac"]] = (monotonic(), device)
            except OSError:
                with self.lock:
                    self.error = "Discovery cannot listen on UDP 9887. A vendor utility may already be using it."
                sleep(3)

    def snapshot(self):
        with self.lock:
            now = monotonic()
            self.devices = {mac: entry for mac, entry in self.devices.items() if now - entry[0] <= EXPIRES_AFTER}
            devices = sorted((entry[1] for entry in self.devices.values()),
                             key=lambda device: (device["hostname"] or device["id"], device["ip"]))
            return {"devices": devices, "discovery_error": self.error}
