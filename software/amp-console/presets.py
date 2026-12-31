"""Built-in FS2105 voicing presets and profile storage."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

from app_paths import app_data
from fs2105 import default_preset, normalize_preset, response_preview

if getattr(sys, "frozen", False):
    PROFILES_DIR = app_data() / "profiles"
else:
    PROFILES_DIR = Path(__file__).resolve().parent / "profiles"


def _band(preset, index, ftype, fc, gain=-12.0, q=0.707, side="left"):
    bands = preset["equalizer"][side]["bands"]
    bands[index].update({"type": int(ftype), "fc": float(fc), "gain_db": float(gain),
                         "q": float(q), "ripple": 1.0,
                         "coefs": [1.0, 0.0, 0.0, 0.0, 0.0]})


def _make(name, notes, bands):
    preset = default_preset(name)
    preset["notes"] = notes
    # One Dante channel into one loudspeaker, as verified on a real board.
    preset["gain_mixer"].update({"left1": 0.0, "left2": -120.0,
                                 "right1": -120.0, "right2": -120.0})
    for item in bands:
        _band(preset, *item)
    return normalize_preset(preset)


def _high_pass(fc):
    """Two 12 dB sections that together make a 24 dB Butterworth."""
    return [(0, 2, fc, 0.0, 0.5412), (1, 2, fc, 0.0, 1.3066)]


# Sounds to aim a measured speaker at. Measure fits EQ and FIR towards these.
SOUND_TARGETS = [
    (
        "Adrian House Sound v1",
        "Shared house voicing from the tuning workbook: warm lows, controlled presence, gentle air cut.",
        [
            (0, 21, 80.0, 1.5, 0.7),
            (1, 22, 1500.0, -1.0, 1.2),
            (2, 22, 3500.0, -2.5, 1.2),
            (3, 20, 10000.0, -3.5, 0.7),
        ],
    ),
    (
        "D&B Style Target",
        "Starting target in the D&B house style: tight lows, clean low-mid, forward presence and controlled top.",
        [
            (0, 2, 45.0, 0.0, 0.707),
            (1, 21, 75.0, 1.8, 0.7),
            (2, 22, 260.0, -1.5, 1.3),
            (3, 22, 3000.0, 1.0, 1.2),
            (4, 20, 11000.0, -1.0, 0.7),
        ],
    ),
    (
        "L-Acoustics Style Target",
        "Starting target in the L-Acoustics house style: balanced natural midrange, smooth upper presence, open top.",
        [
            (0, 21, 85.0, 1.0, 0.7),
            (1, 22, 250.0, -1.0, 1.2),
            (2, 22, 3200.0, -1.5, 1.2),
            (3, 20, 11000.0, 0.8, 0.7),
        ],
    ),
    (
        "Funktion-One Style Target",
        "Starting target in the Funktion-One house style: punchy bottom, forward mid, crisp top.",
        [
            (0, 21, 75.0, 2.0, 0.7),
            (1, 22, 180.0, -1.5, 1.0),
            (2, 22, 900.0, 0.8, 1.0),
            (3, 22, 3800.0, 0.5, 1.0),
            (4, 20, 10000.0, 1.5, 0.7),
        ],
    ),
    (
        "Nexo Style Target",
        "Starting target in the Nexo house style: warm low-mid weight with a polite top end.",
        [
            (0, 21, 70.0, 1.8, 0.7),
            (1, 22, 300.0, -1.0, 1.2),
            (2, 22, 2500.0, -0.8, 1.2),
            (3, 20, 9000.0, -1.0, 0.7),
        ],
    ),
    (
        "RCF Style Target",
        "Starting target in the RCF house style: modern low/high lift with a controlled mid scoop.",
        [
            (0, 21, 60.0, 2.0, 0.7),
            (1, 22, 400.0, -1.5, 1.4),
            (2, 22, 1500.0, 0.8, 1.0),
            (3, 20, 11000.0, 1.5, 0.7),
        ],
    ),
]


def sound_targets():
    curves = []
    for name, notes, bands in SOUND_TARGETS:
        shown = response_preview(_make(name, notes, bands), 121)
        curves.append({"name": name, "notes": notes, "points": list(zip(shown["freq"], shown["magnitude_db"]))})
    return curves


def builtin_presets():
    """FLAT is a whole tuning. The rest are EQ, and the app changes nothing else when loading them."""
    return [
        _make(
            "FLAT",
            "Neutral starting point. Dante channel 1 at 0 dB, no EQ, FIR flat, dynamics off.",
            [],
        ),
        _make(
            "High-pass 80 Hz",
            "24 dB per octave below 80 Hz. For full-range speakers with a subwoofer.",
            _high_pass(80.0),
        ),
        _make(
            "High-pass 100 Hz",
            "24 dB per octave below 100 Hz. For small speakers, or above a subwoofer.",
            _high_pass(100.0),
        ),
        _make(
            "High-pass 120 Hz",
            "24 dB per octave below 120 Hz. For very small speakers and speech.",
            _high_pass(120.0),
        ),
        _make(
            "Vocal clarity",
            "Singing and speech forward in a mix: less rumble and mud, more presence and air.",
            _high_pass(100.0) + [
                (2, 22, 300.0, -3.0, 1.0),
                (3, 22, 3000.0, 2.0, 0.9),
                (4, 20, 10000.0, 1.0, 0.7),
            ],
        ),
        _make(
            "Speech only",
            "Announcements and talks. Little bass, clear consonants, softer hiss.",
            _high_pass(120.0) + [
                (2, 22, 250.0, -3.0, 1.0),
                (3, 22, 2500.0, 2.5, 0.9),
                (4, 20, 9000.0, -2.0, 0.7),
            ],
        ),
        _make(
            "Background music",
            "Relaxed at low level: a little more bass and top, less forward mid.",
            [
                (0, 21, 90.0, 2.0, 0.7),
                (1, 22, 1800.0, -2.0, 0.8),
                (2, 20, 9000.0, 1.0, 0.7),
            ],
        ),
        _make(
            "Less boom",
            "For a speaker in a corner or a boomy room. Cuts only.",
            [
                (0, 22, 125.0, -4.0, 1.0),
                (1, 22, 250.0, -2.0, 1.2),
            ],
        ),
        _make(
            "Less harsh",
            "For a bright horn or a hard room. Cuts only.",
            [
                (0, 22, 3200.0, -3.0, 1.0),
                (1, 20, 8000.0, -1.5, 0.7),
            ],
        ),
    ]


def list_profiles():
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    names = []
    for path in sorted(PROFILES_DIR.glob("*.json")):
        names.append(path.stem)
    return names


def _safe_name(name):
    keep = "".join(c if c.isalnum() or c in " -_" else "_" for c in str(name)).strip()
    return keep[:64] or "FS2105"


def save_profile(preset):
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_name(preset.get("name", "FS2105"))
    preset = normalize_preset(preset)
    preset["name"] = name
    path = PROFILES_DIR / (name + ".json")
    path.write_text(json.dumps(preset, indent=2), encoding="utf-8")
    return name


def load_profile(name):
    safe = _safe_name(name)
    path = PROFILES_DIR / (safe + ".json")
    if not path.exists():
        raise FileNotFoundError("Profile not found.")
    return normalize_preset(json.loads(path.read_text(encoding="utf-8")))


def delete_profile(name):
    path = PROFILES_DIR / (_safe_name(name) + ".json")
    if path.exists():
        path.unlink()
        return True
    return False


def resolve_preset(name_or_data):
    if isinstance(name_or_data, dict):
        return normalize_preset(name_or_data)
    name = str(name_or_data)
    try:
        return load_profile(name)
    except FileNotFoundError:
        pass
    for preset in builtin_presets():
        if preset["name"] == name:
            return copy.deepcopy(preset)
    raise ValueError("Unknown preset: " + name)
