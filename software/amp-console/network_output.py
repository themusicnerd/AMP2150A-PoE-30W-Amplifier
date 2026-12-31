"""Keep a clocked test flow alive around finite tones and measurement capture."""
from contextlib import contextmanager
import threading

from aes67 import Session, FRAMES, SOURCE_NAME, local_interface, stream_info
from dante_routes import ROUTES, connected_inputs, read_route


class Silence:
    def __init__(self, session):
        self.session = session
        self.worker = None
        self.stop = threading.Event()
        self.sent = threading.Event()
        self.error = None

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        self.stop.clear()
        self.sent.clear()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def _run(self):
        try:
            payload = bytes(FRAMES * self.session.info['channels'] * 3)
            while not self.stop.is_set() and not self.session.stop.is_set():
                self.session.send(payload)
                self.sent.set()
        except Exception as error:
            self.error = error
            self.sent.set()

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=2)
            if self.worker.is_alive():
                raise RuntimeError("Network warm-up sender did not stop.")


def stream_settings(config):
    target = config.get('target_ip') or None
    return (config.get('dest_ip') or '239.69.83.67', int(config.get('port') or 5004),
            local_interface(target, config.get('interface_ip') or None))


class TestSource:
    """One mono network source that stays on, silent between sweeps.

    A stream that only exists while a sweep plays can't be connected in Dante
    Controller. This one can be connected once, to any input. It never changes
    a speaker's routing.
    """
    def __init__(self):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.worker = self.settings = self.session = self.warm = self.info = None
        self.state, self.message = 'off', ''

    def start(self, config):
        settings = stream_settings(config)
        with self.lock:
            if self.worker and self.worker.is_alive():
                if settings == self.settings and not self.stop_event.is_set():
                    return self.snapshot()
                self.stop()
            self.settings = settings
            self.info = stream_info(settings[2], settings[0], settings[1])
            self.stop_event = threading.Event()
            self.state, self.message = 'waiting', ''
            self.worker = threading.Thread(target=self._run, args=(settings, self.stop_event), daemon=True)
            self.worker.start()
            return self.snapshot()

    def stop(self):
        self.stop_event.set()
        if self.worker:
            self.worker.join(timeout=5)

    def _run(self, settings, stop):
        problem = ''
        try:
            with Session(settings[0], settings[1], interface=settings[2], stop=stop, allow_gaps=True) as session:
                warm = Silence(session)
                warm.start()
                try:
                    if not warm.sent.wait(3) or warm.error:
                        raise RuntimeError(warm.error or 'No sound could be sent to the network.')
                    self.session, self.warm, self.state = session, warm, 'on'
                    while not stop.wait(.2):
                        if warm.error:
                            raise RuntimeError(warm.error)
                finally:
                    self.session = self.warm = None
                    warm.close()
        except Exception as error:
            if not stop.is_set():
                problem = str(error)
        self.state, self.message = ('failed', problem) if problem else ('off', '')

    def snapshot(self):
        return {'state': self.state, 'message': self.message, 'name': SOURCE_NAME}

    def check(self, ip):
        """Which inputs of a speaker this source feeds, and what else feeds it. Reads only."""
        route = read_route(ip)
        ours = connected_inputs(route, self.info) if self.info else []
        return {'inputs': ours, 'channels': len(route['sources']),
                'others': [item for item in route['sources'] if item['source_device'] and item['channel'] not in ours],
                'taken': sorted({channel for flow in route['flows'] for slot in flow['mapping'] for channel in slot})}

    def serving(self, config, channels):
        with self.lock:
            session, warm = self.session, self.warm
            if session and channels == 1 and stream_settings(config) == self.settings:
                return session, warm


SOURCE = TestSource()


@contextmanager
def prepared(config, channels=1):
    config = config or {}
    serving = SOURCE.serving(config, channels)
    if serving:
        yield serving
        return
    target = config.get('target_ip') or None
    auto = config.get('auto_route', False)
    if type(auto) is not bool or auto and not target:
        raise ValueError("Choose an amplifier before automatic test routing.")
    if auto and channels != 1:
        raise ValueError("Automatic test routing currently requires mono AES67 output.")
    if target:
        ROUTES.capture(target)
    try:
        with Session(config.get('dest_ip', '239.69.83.67'), int(config.get('port', 5004)),
                     channels=channels, interface=config.get('interface_ip') or None,
                     peer=target) as session:
            warm = Silence(session)
            try:
                if target:
                    ROUTES.arm(target, session.info)
                warm.start()
                if not warm.sent.wait(3) or warm.error:
                    raise RuntimeError(f"AES67 warm-up failed: {warm.error or 'no packets'}")
                if auto:
                    ROUTES.takeover(target, session.info)
                yield session, warm
            finally:
                # Restore before withdrawing SAP or stopping clocked silence.
                try:
                    if target:
                        ROUTES.restore(target)
                finally:
                    warm.close()
    except Exception:
        # Startup may fail before entering Session; no routing write occurred.
        raise
