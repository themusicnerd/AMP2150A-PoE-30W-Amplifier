"""Speaker list and per-speaker tuning storage for the console.

One AMP2105A board drives one loudspeaker, so the console works in speakers.
Each entry keeps a friendly name, the board address and the tuning being edited.
Nothing here writes to an amplifier.
"""
import json
import os
from pathlib import Path
import threading
import uuid

from app_paths import app_data
from dante_routes import private_ip
from fs2105 import normalize_preset

FIELDS = ('name', 'ip', 'mac', 'hostname', 'sent', 'sent_at', 'saved', 'saved_at', 'saved_db', 'fir_check', 'inputs', 'outputs')


class SpeakerStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else app_data() / 'speakers.json'
        self.lock = threading.RLock()

    def list(self):
        with self.lock:
            if not self.path.exists():
                return []
            try:
                return json.loads(self.path.read_text('utf-8'))['speakers']
            except (ValueError, KeyError, TypeError):
                # Keep an unreadable list for recovery instead of overwriting it.
                os.replace(self.path, self.path.with_suffix('.damaged.json'))
                return []

    def _write(self, speakers):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        with temporary.open('w', encoding='utf-8') as out:
            json.dump({'version': 1, 'speakers': speakers}, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, self.path)

    def save(self, data):
        """Create or update one speaker. Only supplied fields change."""
        with self.lock:
            speakers = self.list()
            entry = next((s for s in speakers if s['id'] == data.get('id')), None)
            changes = {key: data[key] for key in FIELDS if key in data}
            if 'ip' in changes:
                changes['ip'] = private_ip(str(changes['ip']).strip())
                if any(s['ip'] == changes['ip'] and s is not entry for s in speakers):
                    raise ValueError('That address is already in the speaker list.')
            if 'name' in changes:
                changes['name'] = str(changes['name']).strip()[:48]
            if data.get('tuning') is not None:
                changes['tuning'] = normalize_preset(data['tuning'])
            if entry is None:
                if data.get('id'):
                    raise ValueError('That speaker is no longer in the list.')
                if 'ip' not in changes:
                    raise ValueError('Enter the speaker address.')
                entry = {'id': uuid.uuid4().hex[:12], 'name': '', 'mac': '', 'hostname': '',
                         'tuning': None, 'sent': None, 'sent_at': None, 'saved': None, 'saved_at': None, 'saved_db': None, 'fir_check': None, 'inputs': None, 'outputs': None}
                speakers.append(entry)
            entry.update(changes)
            if not entry['name']:
                entry['name'] = entry['hostname'] or 'Speaker ' + entry['ip'].rsplit('.', 1)[1]
            self._write(speakers)
            return entry

    def remove(self, identity):
        with self.lock:
            speakers = self.list()
            remaining = [s for s in speakers if s['id'] != identity]
            if len(remaining) == len(speakers):
                raise ValueError('That speaker is no longer in the list.')
            self._write(remaining)


STORE = SpeakerStore()
