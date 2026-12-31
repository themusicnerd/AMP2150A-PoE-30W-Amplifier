"""Where the app keeps speakers, presets, backups and its log on each system."""
import os
from pathlib import Path
import sys


def app_data():
    """Read at call time, so tests can point LOCALAPPDATA at a scratch folder."""
    base = os.environ.get('LOCALAPPDATA')
    if not base:
        base = Path.home() / ('Library/Application Support' if sys.platform == 'darwin' else '.local/share')
    return Path(base) / 'StartWebcast' / 'AmpConsole'
