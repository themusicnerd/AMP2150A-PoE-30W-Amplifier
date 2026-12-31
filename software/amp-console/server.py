"""Local web console for Audiocom A408 boards."""
import argparse
import atexit
import http.cookiejar
import ipaddress
import base64
import errno
import json
import re
import subprocess
import sys
import tempfile
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPCookieProcessor, ProxyHandler, Request, build_opener
from chip import read_chip_id
from discovery import Discovery
from mixer import Mixer, MixerError
from dante_return import NAMES, read_return, set_return
from dsp_apply import apply_verified
from amp_levels import read_levels, apply_level
from amp_storage import write_saved, read_saved
from amp_status import prepare, read_many, set_power
import fir_tools
from speakers import STORE
from fs2105 import (analyze_measurement, build_acd, build_rams, cfg_from_rams,
                    compare_rams, comparison_preset, erase_flash, flash_acd, normalize_preset,
                    preset_from_xml, push_acd, read_flash, read_rams,
                    reboot_amp, response_preview, single_output, stage_bypass)
import audio_io
from aes67 import stream_info
from network_output import SOURCE, stream_settings
from phone_mic import PhoneLink
from test_music import TestMusic, playback_devices
from dante_routes import (ROUTES, RouteError, connected_inputs, name_transmit,
                          private_ip, read_route, transmit_names)
from presets import (builtin_presets, delete_profile, list_profiles,
                     load_profile, resolve_preset, save_profile, sound_targets)

HERE = Path(__file__).resolve().parent
music_player = TestMusic(route_manager=ROUTES)
phone = PhoneLink()
atexit.register(SOURCE.stop)                     # withdraw the source from Dante Controller
PAGES = {
    "audio": ("gigabit.shtml", "/gigabitCfg.cgi", "POST"),
    "network": ("network.shtml", "/networkSet.cgi", "POST"),
    "aes67": ("dolby.shtml", "/PtpConnect.cgi", "GET"),
}
FIELDS = {
    "audio": {"sRX", "sTX", "sMCLK", "sTDM", "sTdmClockType", "sSampleAlig", "sAudioStart"},
    "network": {"txtHostname", "ipCfg", "txtIpAddress", "txtNetmask", "txtGateway"},
    "aes67": {"cRxEnable", "cTxEnable", "PtpDoamainNum", "destMultIP", "sreUdpPort", "PtpDestUdpPort"},
}
LAN = tuple(ipaddress.IPv4Network(block) for block in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
))


class DeviceError(Exception):
    pass


def network_hint(error):
    """macOS reports a refused Local Network permission as an unreachable host."""
    error = getattr(error, "reason", error)
    if sys.platform == "darwin" and getattr(error, "errno", None) == errno.EHOSTUNREACH:
        return " Allow Amp Console under System Settings > Privacy & Security > Local Network."
    return ""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class DeviceForm(HTMLParser):
    def __init__(self, action, allowed):
        super().__init__()
        self.action = action
        self.allowed = allowed
        self.active = False
        self.fields = {}
        self.select = None
        self.option = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.active = attrs.get("action") == self.action
        if not self.active:
            return
        name = attrs.get("name")
        if tag == "select" and name in self.allowed:
            self.select = self.fields[name] = {"type": "select", "options": [], "value": None}
        elif tag == "option" and self.select is not None:
            value = attrs.get("value", "")
            self.option = {"value": value, "label": ""}
            self.select["options"].append(self.option)
            if self.select["value"] is None or "selected" in attrs:
                self.select["value"] = value
        elif tag == "input" and name in self.allowed:
            kind = attrs.get("type", "text").lower()
            value = attrs.get("value", "")
            field = self.fields.setdefault(name, {"type": kind, "value": "", "options": []})
            if kind == "radio":
                field["options"].append({"value": value, "label": value})
                if "checked" in attrs:
                    field["value"] = value
            elif kind == "checkbox":
                field["token"] = value
                field["value"] = "checked" in attrs
            else:
                field["value"] = value

    def handle_data(self, text):
        if self.option is not None:
            self.option["label"] += text

    def handle_endtag(self, tag):
        if tag in ("option", "select", "form"):
            self.option = None
        if tag in ("select", "form"):
            self.select = None
        if tag == "form":
            self.active = False


class Board:
    def __init__(self, ip, username, password):
        try:
            address = ipaddress.IPv4Address(ip)
        except ValueError:
            raise DeviceError("Enter the board's IPv4 address.") from None
        if not any(address in block for block in LAN):
            raise DeviceError("Enter an address on your private amplifier LAN.")
        self.url = f"http://{address}"
        self.ip = str(address)
        self.opener = build_opener(ProxyHandler({}), NoRedirect(),
                                   HTTPCookieProcessor(http.cookiejar.CookieJar()))
        page = self.request("/sysLogin.cgi", {
            "username": username, "password": password, "Login": "Login",
        })
        if "root.shtml" not in page or "gigabit.shtml" not in page:
            raise DeviceError("The board did not accept the login or uses a different web interface.")

    def request(self, path, body=None):
        data = None if body is None else urlencode(body).encode()
        request = Request(self.url + path, data=data)
        try:
            with self.opener.open(request, timeout=7) as response:
                return response.read(256_000).decode("gb18030", errors="replace")
        except OSError as error:
            raise DeviceError("The board did not respond. Check its address and LAN connection." + network_hint(error)) from None

    def read(self, section):
        path, action, _ = PAGES[section]
        parser = DeviceForm(action, FIELDS[section])
        parser.feed(self.request("/" + path))
        if set(parser.fields) != FIELDS[section]:
            raise DeviceError(f"The board returned an unfamiliar {section} form.")
        return parser.fields

    def read_dsp_status(self):
        # Mirrors the native FPGA page's Read button. This request only reads register 0x06.
        page = self.request("/ReadReg.cgi", {"RegAddr": "0006", "RegValue": "0000"})
        parser = DeviceForm("/WriteReg.cgi", {"RegAddr", "RegValue"})
        parser.feed(page)
        address = parser.fields.get("RegAddr", {}).get("value", "")
        value = parser.fields.get("RegValue", {}).get("value", "")
        if address != "0006" or not re.fullmatch(r"[0-9A-Fa-f]{4}", value):
            raise DeviceError("This board did not return the expected FPGA register readback.")
        chip = read_chip_id(self.ip)
        return {
            "hostname": self.read("network")["txtHostname"]["value"],
            "register": f"0x{value.upper()}",
            "mix_delay_bit": bool(int(value, 16) & 0x8000),
            "chip_id": f"0x{chip:04X}" if chip is not None else None,
            "chip_family": "FourSemi FS2105S" if chip is not None and chip >> 8 == 0x20 else None,
        }

    @staticmethod
    def receive_options(audio):
        """Dante receive counts this app can mix, as {count: form value}."""
        counts = {}
        for option in audio["sRX"]["options"]:
            label = option["label"].strip()
            if label in ("1", "2", "4", "8"):
                counts[int(label)] = option["value"]
        return counts

    def read_inputs(self):
        audio = self.read("audio")
        counts = self.receive_options(audio)
        count = next((n for n, value in counts.items() if value == audio["sRX"]["value"]), None)
        if count is None:
            raise DeviceError("Input controls need the board set to receive 1, 2, 4 or 8 Dante channels.")
        return {"count": count, "offered": sorted(counts), **Mixer(self.ip).snapshot()}

    def apply_inputs(self, values, baseline):
        """Set the Dante receive count and the mix of those channels into the speaker."""
        if not isinstance(values, dict) or set(values) != {"gains_db", "delays"}:
            raise DeviceError("Enter a gain and delay for each input before applying.")
        gains, audio = values["gains_db"], self.read("audio")
        counts = self.receive_options(audio)
        if not isinstance(gains, list) or len(gains) not in counts:
            raise DeviceError("Choose a number of Dante inputs that the board offers.")
        mixer = Mixer(self.ip)
        # The mix goes first, so extra channels never arrive at full level.
        result = mixer.apply(gains, values["delays"], baseline)
        message, target = "Applied and read back.", counts[len(gains)]
        if audio["sRX"]["value"] != target:
            wanted = result["baseline"]
            fields = {name: field["value"] for name, field in audio.items()}
            self.apply("audio", {**fields, "sRX": target}, fields)
            result, dropped = self.settle("sRX", target, gains, values["delays"], wanted)
            message = "Applied and read back. If Dante Controller still shows the old channels, press F5 there, then check the sources."
            if dropped:
                message += " The board stopped answering for a moment and may have restarted, so check the output level."
        return {**result, "count": len(gains), "offered": sorted(counts), "message": message}

    def settle(self, field, target, gains, delays, wanted):
        """Hold the mix while the board changes a channel count.

        A count change resets the board's mixer a few seconds later, so set it again
        until the wanted mix has been read back three times in a row.
        """
        mixer = Mixer(self.ip)
        deadline, dropped, steady, last = time.monotonic() + 45, False, 0, None
        while steady < 3:
            time.sleep(1)
            try:
                now, result = self.read("audio")[field]["value"], mixer.snapshot()
                if now == target and result["baseline"] == wanted:
                    steady += 1
                    continue
                steady = 0
                if now == target:
                    mixer.apply(gains, delays, result["baseline"])
            except (DeviceError, MixerError) as error:
                dropped, steady, last = True, 0, error
            if time.monotonic() > deadline:
                raise DeviceError("The board did not settle after changing its Dante channels%s Read the inputs again, and check the output level before plugging in the speaker." % (f": {last}" if last else ".")) from None
        return result, dropped

    @staticmethod
    def _transmit(audio):
        """Current transmit count and the form value for each count the board offers."""
        options = {int(o["label"]): o["value"] for o in audio["sTX"]["options"] if o["label"].strip().isdigit()}
        return next((n for n, value in options.items() if value == audio["sTX"]["value"]), 0), options

    def read_outputs(self):
        count, options = self._transmit(self.read("audio"))
        return {"on": read_return(self.ip) and count >= 2, "count": count, "available": 2 in options}

    def apply_outputs(self, on):
        """Send the clean mix and the processed signal to Dante transmit 1 and 2, or stop."""
        audio = self.read("audio")
        count, options = self._transmit(audio)
        target = max(count, 2) if on else 0
        if target not in options:
            raise DeviceError("This board does not offer two Dante transmit channels.")
        inputs, dropped = self.read_inputs(), False
        gains, delays = inputs["gains_db"][:inputs["count"]], inputs["delays"][:inputs["count"]]
        if not on:
            set_return(self.ip, False)
        if target != count:
            # Applying the present mix first also switches off the board's second output.
            wanted = Mixer(self.ip).apply(gains, delays, inputs["baseline"])["baseline"]
            fields = {name: field["value"] for name, field in audio.items()}
            self.apply("audio", {**fields, "sTX": options[target]}, fields)
            _, dropped = self.settle("sTX", options[target], gains, delays, wanted)
        # A restart reloads the chip's saved settings, so its side goes last.
        if on:
            set_return(self.ip, True)
            named = False
            try:
                for channel, name in enumerate(NAMES, 1):
                    name_transmit(self.ip, channel, name)
                named = transmit_names(self.ip, 2) == list(NAMES)
            except (RouteError, OSError):
                pass
        message = ("Dante outputs are on. In Dante Controller, press F5 to see them." if on else "Dante outputs are off.")
        if on and not named:
            message += " The board did not take their names, so rename output 1 to %s and output 2 to %s there." % NAMES
        if dropped:
            message += " The board stopped answering for a moment and may have restarted, so check the output level."
        return {**self.read_outputs(), "message": message}

    def apply(self, section, values, baseline):
        fields = self.read(section)
        if baseline != {name: field["value"] for name, field in fields.items()}:
            raise DeviceError("The board settings changed. Reconnect to reload them before applying.")
        if not isinstance(values, dict) or set(values) != set(fields):
            raise DeviceError("The form is incomplete. Reconnect and try again.")
        payload = {}
        for name, field in fields.items():
            value = values[name]
            if field["type"] in ("radio", "select"):
                if value not in [option["value"] for option in field["options"]]:
                    raise DeviceError("Select a value offered by the board.")
            elif field["type"] == "checkbox":
                if type(value) is not bool:
                    raise DeviceError("Invalid checkbox value.")
                if value:
                    payload[name] = field["token"]
                continue
            elif not isinstance(value, str) or len(value) > 64:
                raise DeviceError("Enter a valid text value.")
            payload[name] = value
        validate(section, values)
        if values == baseline:
            return {"message": "These settings already match the board.", "fields": fields}
        _, action, method = PAGES[section]
        # The board can drop the connection while it changes over, after taking the settings.
        # So a lost reply is not a failure: only what it reads back afterwards decides.
        lost = None
        try:
            if method == "GET":
                self.request(action + "?" + urlencode(payload))
            else:
                self.request(action, payload)
        except DeviceError as error:
            lost = error
        if section == "network":
            return {"message": "Network settings sent. The board may restart. Reconnect using its current IP."}
        started, updated, verified = time.monotonic(), None, False
        while not verified and time.monotonic() - started < (45 if lost or updated is None else 8):
            if updated or lost:
                time.sleep(1)
            try:
                updated = self.read(section)
                verified = values == {name: field["value"] for name, field in updated.items()}
            except DeviceError as error:
                lost = error
        if updated is None:
            raise DeviceError("The settings were sent, but the board has not answered since. Wait a moment, then read it again.")
        message = "Settings applied and read back." if verified else "The board kept some of its old settings. The values shown are what it holds now."
        return {"message": message, "fields": updated}


def keep_connection(data):
    """Leave routing alone when the speaker is already connected to the test stream by hand."""
    ip = data.get("target_ip")
    if ip and not data.get("auto_route"):
        group, port, interface = stream_settings(data)
        if connected_inputs(read_route(ip), stream_info(interface, group, port)):
            return {**data, "target_ip": None, "interface_ip": interface}
    return data


def validate(section, values):
    if section == "network":
        name = values["txtHostname"]
        if not name or len(name) > 32 or not all(c.isascii() and (c.isalnum() or c == "-") for c in name):
            raise DeviceError("Use up to 32 letters, digits or hyphens for the hostname.")
        try:
            ipaddress.IPv4Address(values["txtIpAddress"])
            ipaddress.IPv4Address(values["txtGateway"])
            ipaddress.IPv4Network("0.0.0.0/" + values["txtNetmask"])
        except ValueError:
            raise DeviceError("Enter a valid IPv4 address, netmask and gateway.") from None
    if section == "aes67":
        if values["cRxEnable"] and values["cTxEnable"]:
            raise DeviceError("This firmware allows Dolby receive or transmit mode at one time.")
        try:
            domain = int(values["PtpDoamainNum"])
            ports = [int(values[name]) for name in ("sreUdpPort", "PtpDestUdpPort")]
            address = ipaddress.IPv4Address(values["destMultIP"])
        except ValueError:
            raise DeviceError("Enter a valid PTP domain, multicast IPv4 address and UDP ports.") from None
        if not (0 <= domain <= 127 and address.is_multicast and all(1 <= port <= 65535 for port in ports)):
            raise DeviceError("Use a PTP domain from 0 to 127, a multicast address and ports from 1 to 65535.")


class Handler(BaseHTTPRequestHandler):
    def respond(self, data, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def json(self, data, status=200):
        self.respond(json.dumps(data).encode(), "application/json", status)

    def valid_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if self.valid_host() and self.path == "/api/discover":
            return self.json(self.server.discovery.snapshot())
        if self.valid_host() and self.path == "/api/dsp/presets":
            return self.json({
                "builtins": [{"name": p["name"], "notes": p.get("notes", "")} for p in builtin_presets()],
                "profiles": list_profiles(),
                "targets": sound_targets(),
            })
        if self.valid_host() and self.path == "/api/audio/music":
            return self.json(music_player.snapshot())
        if self.valid_host() and self.path == "/api/audio/devices":
            try:
                devices = audio_io.list_audio_devices()
            except Exception as error:
                devices = {"platform": "error", "inputs": [], "outputs": [], "error": str(error)}
            try:
                music_devices = playback_devices()
            except (OSError, ValueError):
                music_devices = []
            return self.json({"devices": devices, "dvs": audio_io.dvs_status(),
                              "music_devices": music_devices})
        if self.valid_host() and self.path == "/api/audio/source":
            return self.json(SOURCE.snapshot())
        if self.valid_host() and self.path == "/api/phone":
            return self.json(phone.state())
        if self.valid_host() and self.path.startswith("/api/phone/qr/"):
            try:
                return self.respond(phone.qr(self.path.split("/")[4]), "image/svg+xml")
            except ValueError as error:
                return self.json({"error": str(error)}, 404)
        if self.valid_host() and self.path == "/api/speakers":
            return self.json({"speakers": STORE.list()})
        files = {
            "/": ("index.html", "text/html"),
            "/device.js": ("device.js", "application/javascript"),
            "/measure.js": ("measure.js", "application/javascript"),
            "/phone.js": ("phone.js", "application/javascript"),
            "/app.js": ("app.js", "application/javascript"),
            "/dsp-graphs.js": ("dsp-graphs.js", "application/javascript"),
            "/style.css": ("style.css", "text/css"),
            "/amp-console.ico": ("amp-console.ico", "image/x-icon"),
        }
        if not self.valid_host() or self.path not in files:
            return self.json({"error": "Page unavailable."}, 404)
        name, mime = files[self.path]
        self.respond((HERE / name).read_bytes(), mime + "; charset=utf-8")

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if not self.valid_host() or self.headers.get("Origin") != origin:
            return self.json({"error": "Open the console using its local address."}, 403)
        dsp_paths = {"/api/dsp/preset", "/api/dsp/preview", "/api/dsp/measure",
                     "/api/dsp/apply", "/api/dsp/flash", "/api/dsp/flash/erase",
                     "/api/dsp/flash/read", "/api/dsp/reboot", "/api/dsp/readback",
                     "/api/dsp/export", "/api/dsp/save", "/api/dsp/delete",
                     "/api/dsp/import", "/api/audio/measure", "/api/audio/refit", "/api/audio/tone",
                     "/api/audio/dvs/open", "/api/audio/music/start", "/api/audio/music/stop"}
        dsp_paths.update({"/api/audio/route/read", "/api/audio/route/use-test", "/api/audio/route/restore"})
        dsp_paths.update({"/api/audio/source/start", "/api/audio/source/stop", "/api/audio/source/check"})
        dsp_paths.update({"/api/phone/open", "/api/phone/close", "/api/phone/new-code"})
        dsp_paths.update({"/api/dsp/fir/design", "/api/dsp/fir/to-eq", "/api/dsp/fir/check", "/api/dsp/fir/restore"})
        dsp_paths.update({"/api/speakers/save", "/api/speakers/remove", "/api/speakers/status", "/api/speakers/power", "/api/speakers/prepare", "/api/speakers/inputs"})
        dsp_paths.update({'/api/dsp/output-levels', '/api/dsp/output-levels/apply'})
        if self.path not in ("/api/read", "/api/apply") and self.path not in dsp_paths:
            return self.json({"error": "Page unavailable."}, 404)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            limit = 8_000_000 if self.path == "/api/dsp/measure" else 2_000_000
            if not 0 < length <= limit or self.headers.get_content_type() != "application/json":
                raise DeviceError("Invalid request.")
            data = json.loads(self.rfile.read(length))
            if self.path.startswith("/api/speakers/"):
                return self.handle_speakers(data)
            if self.path.startswith("/api/dsp/"):
                return self.handle_dsp(data)
            if self.path == "/api/phone/open":
                return self.json(phone.open())
            if self.path.startswith("/api/phone/"):
                phone.close() if self.path == "/api/phone/close" else phone.mic.new_code()
                return self.json(phone.state())
            if self.path.startswith("/api/audio/"):
                return self.handle_audio(data)
            ip, username, password = (data[key] for key in ("ip", "username", "password"))
            if any(not isinstance(item, str) or not 1 <= len(item) <= 16 for item in (ip, username, password)):
                raise DeviceError("Enter the board address, username and password.")
            section = data["section"]
            if section == "dsp":
                board = Board(ip, username, password)
                if self.path == "/api/apply":
                    return self.json({"mixer": board.apply_inputs(data["values"], data["baseline"])})
                diagnostics = board.read_dsp_status()
                try:
                    return self.json({"diagnostics": diagnostics, "mixer": board.read_inputs()})
                except (DeviceError, MixerError) as error:
                    return self.json({"diagnostics": diagnostics, "mixer_error": str(error)})
            if section == "outputs":
                board = Board(ip, username, password)
                if self.path == "/api/read":
                    return self.json({"outputs": board.read_outputs()})
                if type(data.get("on")) is not bool:
                    raise DeviceError("Choose on or off.")
                return self.json({"outputs": board.apply_outputs(data["on"])})
            if section not in PAGES:
                raise DeviceError("Unknown settings section.")
            board = Board(ip, username, password)
            if self.path == "/api/read":
                return self.json({"fields": board.read(section)})
            return self.json(board.apply(section, data["values"], data["baseline"]))
        except (DeviceError, MixerError) as error:
            return self.json({"error": str(error)}, 400)
        except (KeyError, ValueError, TypeError) as error:
            return self.json({"error": str(error) or "Invalid request."}, 400)
        except (OSError, RuntimeError) as error:
            return self.json({"error": str(error) + network_hint(error)}, 400)
        except Exception as error:
            return self.json({"error": str(error)}, 500)

    def handle_speakers(self, data):
        if self.path == "/api/speakers/save":
            return self.json({"speaker": STORE.save(data)})
        if self.path == "/api/speakers/remove":
            STORE.remove(data["id"])
            return self.json({"speakers": STORE.list()})
        if self.path == "/api/speakers/prepare":
            preset = single_output(data["preset"])
            prepare(data["ip"])
            apply_verified(private_ip(data["ip"]), preset, bypass=stage_bypass(preset), allow_unverified_fir=True)
            return self.json({"status": set_power(data["ip"], "play")})
        if self.path == "/api/speakers/inputs":
            ip, inputs, restored = private_ip(data["ip"]), data.get("inputs"), []
            if inputs and Mixer(ip).restore(inputs["gains_db"], inputs["delays"]):
                restored.append("input mix")
            if data.get("outputs") is True and not read_return(ip):
                set_return(ip, True)
                restored.append("Dante outputs")
            return self.json({"restored": restored})
        if self.path == "/api/speakers/power":
            return self.json({"status": set_power(data["ip"], data["state"])})
        return self.json({"status": read_many(data["ips"])})

    def handle_dsp(self, data):
        if self.path == "/api/dsp/fir/design":
            return self.json({"taps": fir_tools.design(
                data["kind"], data.get("rate", 96000), data.get("low_hz", 1000), data.get("high_hz", 8000),
                data.get("window", "hann"), data.get("delay_tap", 0))})
        if self.path == "/api/dsp/fir/to-eq":
            return self.json(fir_tools.fit_eq(normalize_preset(data["preset"])))
        if self.path == "/api/dsp/fir/check":
            return self.json(fir_tools.check_start(private_ip(data["ip"])))
        if self.path == "/api/dsp/fir/restore":
            return self.json(fir_tools.check_finish(private_ip(data["ip"])))
        if self.path == '/api/dsp/output-levels':
            return self.json({'output_levels': read_levels(private_ip(data['ip']))})
        if self.path == '/api/dsp/output-levels/apply':
            return self.json({'output_levels': apply_level(private_ip(data['ip']), data['gain_db'], data['baseline']),
                              'message': 'Amp DAC output gain applied and read back. RAM only.'})
        if self.path in ('/api/dsp/flash/erase', '/api/dsp/reboot'):
            raise ValueError('Use the separate confirmed flash read/write controls. Direct erase/reboot is disabled during commissioning.')
        if self.path == "/api/dsp/preset":
            if isinstance(data.get("preset"), dict):
                return self.json({"preset": normalize_preset(data["preset"])})
            return self.json({"preset": resolve_preset(data.get("name"))})
        if self.path == "/api/dsp/preview":
            preset = normalize_preset(data["preset"])
            points = int(data.get("points", 256))
            points = max(32, min(1024, points))
            return self.json(response_preview(preset, points, path=data.get("path", "main")))
        if self.path == "/api/dsp/measure":
            preset = normalize_preset(data.get("preset") or {})
            if not data.get("filename") or not data.get("data_base64"):
                raise ValueError("Choose a WAV or CSV measurement file.")
            result = analyze_measurement(preset, data["filename"], data["data_base64"],
                                         data.get("options") or {})
            return self.json(result)
        if self.path == "/api/dsp/save":
            preset = normalize_preset(data["preset"])
            if not preset.get("name"):
                raise ValueError("Enter a profile name.")
            name = save_profile(preset)
            preset["name"] = name
            return self.json({"message": "Profile saved.", "name": name,
                              "profiles": list_profiles()})
        if self.path == "/api/dsp/delete":
            name = str(data.get("name", ""))
            if not delete_profile(name):
                raise ValueError("Profile not found.")
            return self.json({"message": "Profile deleted.", "profiles": list_profiles()})
        if self.path == "/api/dsp/import":
            name = data.get("filename", "preset.xml")
            content = data.get("content_base64")
            if not content:
                return self.json({"error": "Choose an FS-TECHNO XML preset."}, 400)
            raw = base64.b64decode(content)
            with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as handle:
                handle.write(raw)
                temp_path = Path(handle.name)
            try:
                preset = preset_from_xml(temp_path)
            finally:
                temp_path.unlink(missing_ok=True)
            return self.json({"preset": normalize_preset(preset)})
        if self.path == "/api/dsp/export":
            preset = single_output(data["preset"])
            fmt = str(data.get("format", "cfg")).lower()
            left, right, woofer = build_rams(preset)
            cfg = cfg_from_rams(left, right, woofer, preset.get("name", "FS2105"))
            if fmt == "cfg":
                return self.json({"filename": "fs2105.cfg", "content": cfg})
            if fmt == "acd":
                acd, _ = build_acd(preset)
                return self.json({"filename": "fs2105.acd",
                                  "content_base64": base64.b64encode(acd).decode()})
            if fmt == "json":
                return self.json({"filename": "fs2105.json",
                                  "content": json.dumps(preset, indent=2)})
            if fmt in ("fir", "fir_left"):
                coefs = preset["fir"]["left"]
                return self.json({"filename": "fir_left_128.txt",
                                  "content": ";".join("%.10g" % float(x) for x in coefs) + "\n"})
            if fmt == "fir_csv":
                coefs = preset["fir"]["left"]
                return self.json({"filename": "fir_left_128.csv",
                                  "content": "tap,coefficient\n" + "\n".join(
                                      "%d,%.10g" % (i, float(x)) for i, x in enumerate(coefs)) + "\n"})
            raise ValueError("Unknown export format.")
        if self.path == "/api/dsp/apply":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            preset = normalize_preset(data["preset"])
            if data.get("bypass"):
                preset = comparison_preset(preset, data["bypass"])
            preset = single_output(preset)
            result = apply_verified(ip, preset, bypass=stage_bypass(preset), allow_unverified_fir=data.get('allow_unverified_fir') is True)
            return self.json({"message": "RAM preset verified: 654 words checked. Amp settings and DAC volumes preserved; no flash written.",
                              "result": result, 'output_levels': read_levels(ip)})
        if self.path == "/api/dsp/flash":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            if data.get('confirm_flash_write') is not True:
                raise ValueError('Confirm the separate persistent flash-write warning first.')
            preset = single_output(data["preset"])
            result = write_saved(private_ip(ip), preset, float(data["startup_db"]))
            return self.json({"message": "Tuning, hardware setup and output level saved for the next power-up.",
                              "result": result})
        if self.path == "/api/dsp/flash/erase":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            result = erase_flash(ip)
            return self.json({"message": "FS2105 flash erased. Write a new configuration before rebooting the amp.",
                              "result": result})
        if self.path == "/api/dsp/reboot":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            result = reboot_amp(ip)
            return self.json({"message": "Amplifier rebooted in %.1f s and reloaded its saved flash config." % result["seconds"],
                              "result": result})
        if self.path == "/api/dsp/flash/read":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            if data.get('confirm_flash_read') is not True:
                raise ValueError('Confirm the flash-read reboot warning and stop playback first.')
            result = read_saved(private_ip(ip))
            payload = {
                "message": "Read boot-loaded saved DSP state from %s: %d records. Amp rebooted, then the prior live RAM state and -30 dB levels were restored. This is not a raw SPI flash dump." % (ip, result["records"]),
                "result": {"reboot": result["reboot"], "records": result["records"],
                           "acd_base64": base64.b64encode(result["acd"]).decode(),
                           'live_restored': result['live_restored'], 'backup': result['backup'],
                           'saved_snapshot': result['saved_snapshot'], 'raw_flash_read': False},
                "cfg": result["cfg"],
                "live": result["live"],
            }
            if isinstance(data.get("preset"), dict):
                preset = single_output(data["preset"])
                comparison = compare_rams(preset, result["live"], preserve_compensation=True)
                payload["comparison"] = comparison
                payload["message"] += " Flash config matches current preset in %d/%d words." % (
                    comparison["matches"], comparison["words"])
            return self.json(payload)
        if self.path == "/api/dsp/readback":
            ip = str(data.get("ip", ""))
            if not re.fullmatch(r"[0-9.]{7,15}", ip):
                raise ValueError("Enter the amplifier IP address.")
            preset = single_output(data["preset"])
            live = read_rams(ip)
            comparison = compare_rams(preset, live, preserve_compensation=True)
            if comparison["match"]:
                message = "Live RAM matches the preset (%d/%d words)." % (comparison["matches"], comparison["words"])
            else:
                message = "Live RAM differs in %d of %d words (%d match)." % (
                    comparison["mismatches"], comparison["words"], comparison["matches"])
            message += " The 14 preserved compensation words are excluded from the preset comparison."
            return self.json({"message": message, "result": comparison, "live": live,
                              'output_levels': read_levels(ip)})
        raise ValueError("Unknown DSP request.")

    def handle_audio(self, data):
        if self.path == "/api/audio/route/read":
            ip = private_ip(data['ip'])
            if data.get('save'):
                ROUTES.capture(ip)
            return self.json(ROUTES.status(ip))
        if self.path == "/api/audio/route/use-test":
            ip = private_ip(data['ip'])
            transport = music_player.transport
            if not transport or not music_player.state['running'] or not transport.clock.snapshot()['locked']:
                raise ValueError("Start the clocked test-music source before routing to it.")
            if music_player.restore_ip and music_player.restore_ip != ip:
                raise ValueError("Stop this test before selecting a different amplifier.")
            if not music_player.restore_ip:
                ROUTES.capture(ip)
            music_player.restore_ip = ip
            ROUTES.arm(ip, transport.info)
            return self.json(ROUTES.takeover(ip, transport.info))
        if self.path == "/api/audio/route/restore":
            return self.json(ROUTES.restore(private_ip(data['ip'])))
        if self.path == "/api/audio/source/start":
            if music_player.state["running"]:
                raise ValueError("Stop test music first.")
            return self.json(SOURCE.start(data))
        if self.path == "/api/audio/source/stop":
            SOURCE.stop()
            return self.json(SOURCE.snapshot())
        if self.path == "/api/audio/source/check":
            return self.json({**SOURCE.snapshot(), **SOURCE.check(private_ip(data["ip"]))})
        if self.path == "/api/audio/music/start":
            SOURCE.stop()                        # both send the same network stream
            return self.json(music_player.start(keep_connection(data)))
        if self.path == "/api/audio/music/stop":
            return self.json(music_player.stop())
        if self.path == "/api/audio/refit":
            return self.json(audio_io.refit_live(normalize_preset(data["preset"]), data))
        if self.path in ("/api/audio/measure", "/api/audio/tone") and music_player.state["running"]:
            raise ValueError("Stop test music before running a sweep or tone.")
        if self.path == "/api/audio/measure":
            if not isinstance(data.get("preset"), dict):
                raise ValueError("Load a DSP preset before measuring.")
            preset = normalize_preset(data["preset"])
            params = dict(data.get("params") or {})
            result = audio_io.measure_live(preset, params, phone.mic.capture if params.get("input_device") == "phone" else None)
            return self.json(result)
        if self.path == "/api/audio/tone":
            result = audio_io.play_tone(data.get("output_device", 0), data.get("params") or data)
            return self.json(result)
        if self.path == "/api/audio/dvs/open":
            status = audio_io.dvs_status()
            path = status.get("gui_path")
            if not path or not Path(path).exists():
                raise ValueError("Dante Virtual Soundcard is not installed at the expected location.")
            if sys.platform == "darwin":
                subprocess.Popen(["/usr/bin/open", path])
            else:
                subprocess.Popen([path], cwd=str(Path(path).parent),
                                 creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
            return self.json({"message": "Dante Virtual Soundcard opened. Press Start there to make it available as an output device."})
        raise ValueError("Unknown audio request.")

if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=8730)
    opts = cli.parse_args()
    # Serialize requests because the board's embedded web server has limited concurrency.
    with HTTPServer(("127.0.0.1", opts.port), Handler) as server:
        server.discovery = Discovery()
        server.discovery.start()
        print(f"Amplifier Console is running at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
