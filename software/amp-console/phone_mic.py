"""Use a phone as a microphone over the local network, paired by QR code.

Phone browsers only open the microphone on an HTTPS page, so this computer makes its
own certificate and the phone shows a warning once. The phone gets a server of
its own that can only pair and send audio. The PC page stays on 127.0.0.1.

Run this file for the stand-alone phone check. It plays a test signal through
the computer's normal sound output and never contacts an amplifier.
"""
import argparse
import datetime
import hmac
import io
import ipaddress
import json
import math
import os
import secrets
import socket
import ssl
import sys
import threading
import time
import wave
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

import numpy as np
import segno
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app_paths import app_data
import audio_io

HERE = Path(__file__).parent
PORT = 8741
CODE_SECONDS = 600
QUIET_SECONDS = 4        # a phone that says nothing for this long is gone
MAX_UPLOAD = 16_000_000
MAX_SECONDS = 40
TONE_HZ = 1000.0
TONES_DB = (-24.0, -12.0)
SWEEP_DB = -12.0
SWEEP_SECONDS = 3.0
# Seconds from the start of the signal.
TONE_AT = (0.5, 2.0)
TONE_SECONDS = 1.4
SWEEP_AT = 4.0
SIGNAL_SECONDS = SWEEP_AT + SWEEP_SECONDS + 0.2


def data_folder():
    return app_data() / 'phone-mic'


def mac_addresses():
    """Ask each interface. Looking up a Mac's own name can wait 35 seconds for a DNS server."""
    import fcntl
    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as query:
        for _, name in socket.if_nameindex():
            try:
                reply = fcntl.ioctl(query, 0xC0206921, name.encode().ljust(32, b'\0'))      # SIOCGIFADDR
            except OSError:
                continue                         # no IPv4 address
            found.append(socket.inet_ntoa(reply[20:24]))
    return found


def local_addresses():
    """Private IPv4 addresses of this computer, the one used for the internet first."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))      # picks a route, sends nothing
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        if sys.platform == 'darwin':
            found += mac_addresses()
        else:
            found += [item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    usable = []
    for text in dict.fromkeys(found):
        address = ipaddress.ip_address(text)
        if address.is_private and not (address.is_loopback or address.is_link_local or address.is_unspecified):
            usable.append(text)
    return usable


def certificate(folder, addresses):
    """Return a self-signed certificate and key, made on this computer.

    The same one is kept while it still covers every address, so a phone that
    accepted it is not asked again.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'certificate.pem'
    now = datetime.datetime.now(datetime.timezone.utc)
    wanted = {ipaddress.ip_address(item) for item in addresses}
    covered = set()
    try:
        old = x509.load_pem_x509_certificate(path.read_bytes())
        names = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        covered = set(names.get_values_for_type(x509.IPAddress))
        if wanted <= covered and old.not_valid_after_utc > now + datetime.timedelta(days=30):
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path)
            return path
    except (OSError, ValueError, x509.ExtensionNotFound):
        pass                                     # missing or damaged: make a new one
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Amp Console on this computer')])
    usage = {item: item == 'digital_signature' for item in (
        'digital_signature', 'content_commitment', 'key_encipherment', 'data_encipherment', 'key_agreement',
        'key_cert_sign', 'crl_sign', 'encipher_only', 'decipher_only')}
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=396))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(item) for item in sorted(wanted)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(**usage), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()) + made.public_bytes(serialization.Encoding.PEM)
    fresh = path.with_suffix('.new')
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as file:
        file.write(pem)
    fresh.replace(path)
    return path


def test_signal(rate):
    """Two steady tones 12 dB apart, then the sweep the app measures with."""
    out = np.zeros(int(round(SIGNAL_SECONDS * rate)))
    for start, level in zip(TONE_AT, TONES_DB):
        count = int(TONE_SECONDS * rate)
        ramp = np.clip(np.minimum(np.arange(count), np.arange(count)[::-1]) / (rate * .02), 0, 1)
        first = int(round(start * rate))
        out[first:first + count] = np.sin(2 * np.pi * TONE_HZ * np.arange(count) / rate) * ramp * 10 ** (level / 20)
    sweep = sweep_at(rate)
    first = int(round(SWEEP_AT * rate))
    out[first:first + len(sweep)] = sweep
    return out


def sweep_at(rate):
    return audio_io.make_sweep(rate, SWEEP_SECONDS, 20.0, 20000.0, SWEEP_DB)


def _tone_db(block, rate):
    """Level of the 1 kHz tone in a block, in short pieces so a clock error can't matter."""
    size = int(rate * .05)
    pieces = block[:len(block) // size * size].reshape(-1, size) * np.hanning(size)
    wave_ = np.exp(-2j * np.pi * TONE_HZ * np.arange(size) / rate)
    level = np.sqrt(np.mean(np.abs(pieces @ wave_) ** 2)) * 4 / size
    return 20 * math.log10(max(level, 1e-9))


PROCESSING = {'echoCancellation': 'echo cancellation', 'noiseSuppression': 'noise reduction', 'autoGainControl': 'automatic gain'}


def kept_on(settings):
    """Voice processing that the phone says is still running."""
    return [text for key, text in PROCESSING.items() if settings.get(key) not in (None, False)]


def resample(samples, rate, wanted):
    """Band-limited conversion of a whole recording to another sample rate."""
    if rate == wanted:
        return np.asarray(samples, dtype=float)
    count = round(len(samples) * wanted / rate)
    spectrum = np.fft.rfft(samples)
    out = np.zeros(count // 2 + 1, dtype=complex)
    keep = min(len(out), len(spectrum))
    out[:keep] = spectrum[:keep]
    return np.fft.irfft(out, count) * (count / len(samples))


def analyse(recorded, rate, gap_frames=0, settings=None):
    """Judge whether a phone recording is fit for measuring."""
    recorded = np.asarray(recorded, dtype=float)
    settings = settings or {}
    peak = float(np.max(np.abs(recorded))) if len(recorded) else 0.0
    checks = []

    def check(name, state, text):
        checks.append({'name': name, 'state': state, 'text': text})

    if peak < 1e-5:
        check('Sound', 'bad', 'The recording is silent. Another app may be using the microphone.')
        return {'checks': checks, 'verdict': 'bad', 'rate': rate}
    impulse = audio_io.deconvolve_sweep(recorded, sweep_at(rate))
    start = int(np.argmax(np.abs(impulse[:len(recorded)])))
    origin = start - int(round(SWEEP_AT * rate))
    near = np.abs(impulse[max(0, start - int(rate * .25)):start + int(rate * .25)])
    clear = 20 * math.log10(float(near.max()) / max(float(np.median(near)), 1e-12))
    # The whole signal has to be inside the recording, and the sweep has to stand out.
    if clear < 30 or origin + int(TONE_AT[0] * rate) < 0 or start + int(SWEEP_SECONDS * rate) > len(recorded) + rate // 100:
        check('Sound', 'bad', 'The test sound was not found in the recording. Turn the computer up, move the phone closer and try again.')
        return {'checks': checks, 'verdict': 'bad', 'rate': rate, 'peak_db': round(20 * math.log10(peak), 1)}

    def section(first, seconds):
        begin = max(0, origin + int(first * rate))
        return recorded[begin:begin + int(seconds * rate)]

    tones = [(_tone_db(section(at + .15, .3), rate), _tone_db(section(at + TONE_SECONDS - .4, .3), rate)) for at in TONE_AT]
    noise = _tone_db(section(TONE_AT[0] - .4, .3), rate)
    quiet_margin = tones[0][1] - noise
    if peak >= .985:
        check('Level', 'bad', 'The phone overloaded. Turn the computer down and try again.')
    elif quiet_margin < 15:
        check('Level', 'warn', f'The quiet tone is only {max(quiet_margin, 0):.0f} dB above the room noise. Turn the computer up.')
    else:
        check('Level', 'good', f'Peak {20 * math.log10(peak):.0f} dBFS, quiet tone {quiet_margin:.0f} dB above the room noise.')

    step, wanted = tones[1][1] - tones[0][1], TONES_DB[1] - TONES_DB[0]
    if quiet_margin < 15:
        check('Volume processing', 'warn', 'Too much room noise to tell.')
    elif abs(step - wanted) > 1.5:
        check('Volume processing', 'bad', f'A {wanted:.0f} dB louder tone was recorded {step:.1f} dB louder, so something is changing the level.')
    else:
        check('Volume processing', 'good', f'A {wanted:.0f} dB louder tone was recorded {step:.1f} dB louder.')
    fade = max((first - last for first, last in tones), key=abs)
    if quiet_margin < 15:
        check('Noise reduction', 'warn', 'Too much room noise to tell.')
    elif abs(fade) > 1.5:
        check('Noise reduction', 'bad', f'A steady tone changed by {abs(fade):.1f} dB while it played.')
    else:
        check('Noise reduction', 'good', f'A steady tone held within {abs(fade):.1f} dB.')

    still_on = kept_on(settings)
    unknown = [text for key, text in PROCESSING.items() if settings.get(key) is None]
    if still_on:
        check('Browser settings', 'bad', 'The phone kept this on: ' + ', '.join(still_on) + '.')
    elif unknown:
        check('Browser settings', 'warn', 'The phone does not say whether this is off: ' + ', '.join(unknown) + '.')
    else:
        check('Browser settings', 'good', 'Echo cancellation, noise reduction and automatic gain are reported off.')
    if gap_frames:
        check('Dropouts', 'bad', f'The phone lost {1000 * gap_frames / rate:.0f} ms of sound while recording.')
    else:
        check('Dropouts', 'good', 'No sound was lost while recording.')

    response = audio_io._spectrum_from_impulse(np.roll(impulse, int(rate * .01) - start)[:int(rate * .2)], rate, 10, 100, 20000, None)
    states = [item['state'] for item in checks]
    return {'checks': checks, 'verdict': 'bad' if 'bad' in states else 'warn' if 'warn' in states else 'good',
            'rate': rate, 'peak_db': round(20 * math.log10(peak), 1),
            'frequencies': [round(float(x), 1) for x in response['frequencies']],
            'magnitude_db': [round(float(x), 2) for x in response['magnitude_db']]}


class PhoneMic:
    """Pairing and recording state shared by the phone server and the PC page."""

    def __init__(self):
        self.lock = threading.RLock()
        self.new_code()

    def new_code(self):
        with self.lock:
            self.token = secrets.token_urlsafe(18)
            self.made = time.monotonic()
            self.client = None
            self.phone = {}
            self.seen = 0.0
            self.level = None
            self.recording = getattr(self, 'recording', 0)     # numbers are never reused
            self.raw = False
            self.take = None
            self.command = None
            self.phase = 'idle'                  # idle, starting, recording, sending, checking, done, failed
            self.message = ''
            self.result = None

    def connected(self):
        return bool(self.client) and time.monotonic() - self.seen < QUIET_SECONDS

    def allow(self, token, client):
        """True when this phone holds the current code and no other phone has taken it."""
        with self.lock:
            if not hmac.compare_digest(str(token or '').encode(), self.token.encode()) or not 8 <= len(client or '') <= 64:
                return False
            if self.client is None:
                if time.monotonic() - self.made > CODE_SECONDS:
                    return False
                self.client = client
            if self.client != client:
                return False
            self.seen = time.monotonic()
            return True

    def hello(self, data):
        settings = data.get('settings') if isinstance(data.get('settings'), dict) else {}
        with self.lock:
            self.phone = {'id': self.client, 'name': str(data.get('name') or 'Phone')[:60], 'browser': str(data.get('browser') or '')[:200],
                          'settings': {str(key)[:40]: value if type(value) in (bool, int, float) else str(value)[:40]
                                       for key, value in list(settings.items())[:30] if 'Id' not in str(key)}}

    def status(self, data):
        with self.lock:
            level = data.get('level')
            self.level = float(level) if type(level) in (int, float) and math.isfinite(level) else None
            problem = data.get('problem')
            if problem and self.phase in ('starting', 'recording', 'sending'):
                self.fail(str(problem)[:200])
            elif data.get('recording') == self.recording and self.phase == 'starting':
                self.phase = 'recording'
            return {'command': self.command, 'id': self.recording}

    def start(self, raw=False):
        with self.lock:
            if not self.connected():
                raise ValueError('Connect a phone first.')
            if self.phase in ('starting', 'recording', 'sending', 'checking'):
                raise ValueError('A test is already running.')
            self.recording += 1
            self.raw, self.take = raw, None
            self.began = time.monotonic()
            self.command, self.phase, self.message, self.result = 'record', 'starting', '', None

    def stop(self):
        with self.lock:
            if self.phase == 'recording':
                self.command, self.phase = 'send', 'sending'

    def fail(self, message):
        with self.lock:
            self.command, self.phase, self.message = 'cancel', 'failed', message

    def receive(self, number, rate, gaps, raw):
        with self.lock:
            if self.phase != 'sending' or number != self.recording:
                raise ValueError('That recording is no longer needed.')
            if not 8000 <= rate <= 192000 or not 0 <= gaps <= rate * MAX_SECONDS:
                raise ValueError('The phone sent an unusable recording.')
            samples = np.frombuffer(raw, dtype='<f4') if len(raw) % 4 == 0 else np.zeros(0)
            if not rate <= len(samples) <= rate * MAX_SECONDS or not np.isfinite(samples).all():
                raise ValueError('The phone sent an incomplete recording.')
            self.command = None
            if self.raw:
                self.take, self.phase = (np.clip(samples, -1, 1).astype(float), rate, gaps), 'done'
                return
            self.phase = 'checking'
            settings = self.phone.get('settings')
        try:
            result = analyse(np.clip(samples, -1, 1), rate, gaps, settings)
        except Exception as error:
            print(f'Phone recording could not be checked: {error}', flush=True)
            if self.recording == number:
                self.fail('The recording could not be checked. Try again.')
            return
        with self.lock:
            if self.recording == number and self.phase == 'checking':
                self.result, self.phase = result, 'done'

    def _wait(self, phase, seconds, late):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            now = self.snapshot()
            if now['phase'] == phase:
                return
            if now['phase'] not in ('starting', 'recording', 'sending'):
                raise ValueError(now['message'] or 'The phone recording was stopped.')
            time.sleep(.03)
        raise ValueError(late)

    def capture(self, _device, _channels, _channel, output_device, output_channels, output_channel,
                playback, rate, pre_roll=.15, tail=.6, aes67=None):
        """Record with the phone while playback runs. Same contract as audio_io.capture_playback."""
        network = str(output_device).lower() == 'aes67'
        self.start(raw=True)
        try:
            self._wait('recording', 8, 'The phone did not start recording. Check that its page is open.')
            time.sleep(pre_roll + .2)
            if network:
                played = audio_io.send_aes67(playback, rate, aes67.get('dest_ip', audio_io.DEFAULT_AES67_IP),
                                             int(aes67.get('port', audio_io.DEFAULT_AES67_PORT)), config=aes67)
            else:
                played = audio_io.play_samples(int(output_device), playback, rate, output_channels, output_channel)
            time.sleep(tail + .3)
            self.stop()
            self._wait('done', 25, 'The phone did not send its recording. Check the Wi-Fi and try again.')
        except Exception:
            self.fail('The sweep was stopped.')
            raise
        with self.lock:
            (samples, phone_rate, gaps), phone = self.take, self.phone
            self.take = None
        if gaps:
            raise ValueError(f'The phone lost {1000 * gaps / phone_rate:.0f} ms of sound. Close its other apps and run the sweep again.')
        still_on = kept_on(phone.get('settings', {}))
        return resample(samples, phone_rate, rate), {
            'frames': len(samples), 'rate': rate, 'phone_rate': phone_rate, 'phone': phone.get('name'), 'output': played,
            'warnings': ['The phone kept this on, so the result may be wrong: ' + ', '.join(still_on) + '.'] if still_on else []}

    def snapshot(self):
        with self.lock:
            connected = self.connected()
            if not connected and self.phase in ('starting', 'recording', 'sending'):
                self.fail('The phone disconnected. Keep its page open and the screen on.')
            elif self.phase in ('starting', 'recording', 'sending') and time.monotonic() - self.began > MAX_SECONDS + 10:
                self.fail('The test took too long. Try again.')
            return {'connected': connected, 'paired': self.client is not None, 'phone': self.phone,
                    'level': self.level if connected else None, 'phase': self.phase, 'message': self.message,
                    'result': self.result, 'recording': self.recording, 'code': int(self.made * 1000),
                    'expired': self.client is None and time.monotonic() - self.made > CODE_SECONDS}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 20
    taken = False

    def parse_request(self):
        self.taken = False                       # one handler serves several requests
        return super().parse_request()

    def log_message(self, *_):
        pass

    def send(self, body, mime='application/json', status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def refuse(self, status, message):
        self.close_connection = True
        if not self.taken:                       # closing on unread data would lose this answer
            try:
                self.rfile.read(max(0, min(int(self.headers.get('Content-Length') or 0), 1_000_000)))
            except (ValueError, OSError):
                pass
        self.send({'error': message}, status=status)

    def body(self, limit):
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError:
            length = -1
        if not 0 <= length <= limit:
            raise ValueError('That request is too large.')
        self.taken = True
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError('The connection dropped.')
        return data

    def object(self):
        data = json.loads(self.body(20_000) or b'{}')
        if not isinstance(data, dict):
            raise ValueError('Invalid request.')
        return data


class PhoneHandler(_Handler):
    """All that a phone, or anyone else on the network, can reach."""

    def do_GET(self):
        if urlsplit(self.path).path != '/':
            return self.refuse(404, 'Not found.')
        self.send((HERE / 'phone-mic.html').read_bytes(), 'text/html; charset=utf-8')

    def do_POST(self):
        mic, url = self.server.mic, urlsplit(self.path)
        if self.headers.get('Origin') != 'https://' + self.headers.get('Host', ''):
            return self.refuse(403, 'Open the page from the QR code.')
        if not mic.allow(self.headers.get('X-Code'), self.headers.get('X-Phone')):
            return self.refuse(403, 'This code has expired or is in use by another phone. Scan the code on the computer again.')
        try:
            if url.path == '/hello':
                mic.hello(self.object())
                return self.send({'ok': True})
            if url.path == '/status':
                return self.send(mic.status(self.object()))
            if url.path == '/recording':
                query = {key: int(value[0]) for key, value in parse_qs(url.query).items()}
                mic.receive(query['id'], query['rate'], query.get('gaps', 0), self.body(MAX_UPLOAD))
                return self.send({'ok': True})
        except (ValueError, KeyError) as error:
            return self.refuse(400, str(error) if type(error) is ValueError else 'Invalid request.')
        self.refuse(404, 'Not found.')


class DeskHandler(_Handler):
    """The page on this computer. Same local-only checks as Amp Console."""

    def local(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.local():
            return self.refuse(403, 'Open this page on the computer itself.')
        if path == '/':
            return self.send((HERE / 'phone-test.html').read_bytes(), 'text/html; charset=utf-8')
        if path == '/state':
            links = self.server.links()
            return self.send({**self.server.mic.snapshot(), 'links': links})
        if path == '/signal.wav':
            pcm = (np.clip(test_signal(48000), -1, 1) * 32767).astype('<i2')
            out = io.BytesIO()
            with wave.open(out, 'wb') as file:
                file.setnchannels(1)
                file.setsampwidth(2)
                file.setframerate(48000)
                file.writeframes(pcm.tobytes())
            return self.send(out.getvalue(), 'audio/wav')
        self.refuse(404, 'Not found.')

    def do_POST(self):
        if not self.local() or self.headers.get('Origin') != f'http://127.0.0.1:{self.server.server_port}':
            return self.refuse(403, 'Open this page on the computer itself.')
        mic = self.server.mic
        try:
            data = self.object()
            if self.path == '/start':
                mic.start()
            elif self.path == '/stop':
                mic.stop()
            elif self.path == '/cancel':
                mic.fail(str(data.get('message') or 'Stopped.')[:200])
            elif self.path == '/new-code':
                mic.new_code()
            else:
                return self.refuse(404, 'Not found.')
        except ValueError as error:
            return self.refuse(400, str(error))
        self.send({'ok': True})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != 'nt'        # on Windows this would share a port in use

    def server_bind(self):
        # HTTPServer looks up this computer's name here, which can take seconds on a Mac.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *_):
        if not isinstance(sys.exc_info()[1], (OSError, ssl.SSLError)):
            super().handle_error(*_)             # phones drop connections all the time


class PhoneServer(_Server):
    def __init__(self, mic, port=PORT, folder=None):
        self.mic = mic
        self.addresses = local_addresses()
        if not self.addresses:
            raise RuntimeError('This computer is not on a local network. Connect it and start again.')
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(certificate(folder or data_folder(), self.addresses))
        try:
            super().__init__(('0.0.0.0', port), PhoneHandler)
        except OSError:
            super().__init__(('0.0.0.0', 0), PhoneHandler)

    def finish_request(self, request, address):
        # Runs in the connection's own thread, so a stalled phone holds up nobody else.
        request.settimeout(PhoneHandler.timeout)
        with self.tls.wrap_socket(request, server_side=True) as secure:
            self.RequestHandlerClass(secure, address, self)

    def url(self, address):
        return f'https://{address}:{self.server_port}/'

    def code(self, address):
        # The code sits after the #, which browsers never put in a request line or a log.
        with self.mic.lock:
            return segno.make(self.url(address) + '#' + self.mic.token, error='m', micro=False)

    def links(self):
        return [{'address': item, 'url': self.url(item),
                 'qr': self.code(item).svg_data_uri(scale=8, border=4, dark='#000', light='#fff')} for item in self.addresses]


class PhoneLink:
    """Phone microphone for Amp Console. Nothing listens on the network until it is opened."""

    def __init__(self):
        self.mic = PhoneMic()
        self.server = None

    def open(self):
        if self.server and self.server.addresses != local_addresses():
            self.close()                         # the computer changed networks
        if not self.server:
            self.mic.new_code()
            self.server = PhoneServer(self.mic)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.state()

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.mic.new_code()

    def state(self):
        links = [{'address': item, 'url': self.server.url(item)} for item in self.server.addresses] if self.server else []
        return {**self.mic.snapshot(), 'open': bool(self.server), 'links': links}

    def qr(self, address):
        if not self.server or address not in self.server.addresses:
            raise ValueError('Open the phone microphone first.')
        out = io.BytesIO()
        self.server.code(address).save(out, kind='svg', scale=8, border=4, dark='#000', light='#fff')
        return out.getvalue()


class DeskServer(_Server):
    def __init__(self, mic, phones, port=0):
        self.mic, self.links = mic, phones.links
        super().__init__(('127.0.0.1', port), DeskHandler)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', type=int, default=PORT, help='port the phone connects to')
    parser.add_argument('--no-browser', action='store_true')
    options = parser.parse_args()
    mic = PhoneMic()
    with PhoneServer(mic, options.port) as phones, DeskServer(mic, phones) as desk:
        threading.Thread(target=phones.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{desk.server_port}/'
        print(f'Phone microphone test: {url}\nClose this window to stop.', flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        try:
            desk.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            phones.shutdown()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'\nThe phone microphone test could not start: {error}', flush=True)
        if sys.stdin and sys.stdin.isatty():
            input('Press Enter to close.')
        raise SystemExit(1)
