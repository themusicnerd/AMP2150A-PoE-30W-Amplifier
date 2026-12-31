"""FS2105S DSP model, preset format and Audiocom configuration transport.

EQ sections are analogue prototypes put through the bilinear transform, with the
peaking and shelving shapes from Robert Bristow-Johnson's Audio EQ Cookbook. The
word order and number formats are what the chip expects.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import math
import re
import socket
import struct
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

# The chip runs its DSP at twice the 48 kHz input rate.
DSP_RATE = 96000
DEVICE_RATE = 48000
FIR_TAPS = 128
EQ_BANDS = 15
MAIN_WORDS = 308
WOOFER_WORDS = 38

EQ_TYPES = {
    0: "LPF-2 Butterworth", 1: "LPF-1 Butterworth", 2: "HPF-2 Butterworth",
    3: "HPF-1 Butterworth", 4: "Treble boost", 5: "Treble cut",
    6: "Bass boost", 7: "Bass cut", 8: "PEQ boost", 9: "PEQ cut",
    10: "BPF", 11: "Notch", 12: "APF", 13: "Bypass", 14: "LPF Bessel",
    15: "LPF Linkwitz-Riley", 16: "LPF Chebyshev", 17: "HPF Bessel",
    18: "HPF Linkwitz-Riley", 19: "HPF Chebyshev", 20: "High shelf",
    21: "Low shelf", 22: "Parametric EQ", 23: "Inverter", 24: "Custom",
    30: "MuteAll",
}
DEFAULT_FC = [100, 200, 400, 800, 1000, 2000, 3000, 4000, 5000, 6000,
              7000, 8000, 9000, 10000, 15000]

# Compressor and expander thresholds are stored as steps on this grid.
THRESH_MIN = -95.8125
THRESH_DELTA = 0.1875
THRESH_INDEX_DEFAULT = 447   # -12 dB compressor threshold
EXP_INDEX_DEFAULT = 127      # -72 dB expander threshold


def _fixed(value, bits):
    """A real number as an integer with this many fractional bits.

    Halves go up and negatives truncate towards zero: the words this app has always sent.
    """
    return int(value * (1 << bits) + 0.5)


def _gain_word(db, bits):
    return _fixed(10.0 ** (db / 20.0), bits)


def db_to_q22(db):
    return _gain_word(db, 22) if db > -120 else 0


def q22_to_db(value):
    return 20.0 * math.log10(value / (1 << 22)) if value > 0 else -120.0


def db_to_q26(db):
    return _gain_word(db, 26) if db > -120 else 1  # a clipper at 0 would mute


def smoothing_word(seconds, sample_rate=DSP_RATE):
    """One-pole step for a 10 to 90 % rise in this time (2.2 time constants)."""
    if seconds <= 0:
        return 0
    return _fixed(-math.expm1(-2.2 / (sample_rate * seconds)), 23)


def clamp(value, lo, hi):
    return max(lo, min(hi, value))


def threshold_index(db):
    return int(clamp(round((db - THRESH_MIN) / THRESH_DELTA), 0, 639))


def threshold_db(index):
    return THRESH_MIN + THRESH_DELTA * index


def _analogue_section(ftype, gain, q, ripple):
    """Second-order section H(s), cutoff at 1 rad/s, as (s2, s1, 1) numerator and denominator.

    `gain` is linear. The cookbook shapes use its square root, their "A".
    """
    low, high = (0.0, 0.0, gain), (gain, 0.0, 0.0)
    if ftype in (0, 14, 15):   # low-pass: the Q sets the family
        q = {14: 1 / math.sqrt(3), 15: 0.5}.get(ftype, q)
        return low, (1.0, 1 / q, 1.0)
    if ftype in (2, 17, 18):   # high-pass
        q = {17: 1 / math.sqrt(3), 18: 0.5}.get(ftype, q)
        return high, (1.0, 1 / q, 1.0)
    if ftype == 1:             # first order
        return low, (0.0, 1.0, 1.0)
    if ftype == 3:
        return (0.0, gain, 0.0), (0.0, 1.0, 1.0)
    if ftype in (16, 19):      # Chebyshev: Butterworth poles squeezed onto an ellipse
        # The ripple field counts tens of dB.
        width = math.asinh(1 / math.sqrt(10.0 ** ripple - 1.0)) / 2
        middle = math.sqrt(2) * math.sinh(width)
        end = math.cosh(2 * width) / 2
        peak = gain * 10.0 ** (-ripple / 2)
        if ftype == 16:
            return (0.0, 0.0, peak * end), (1.0, middle, end)
        return (peak * end, 0.0, 0.0), (end, middle, 1.0)
    if ftype in (4, 5, 6, 7, 20, 21):  # shelves
        a = math.sqrt(gain)
        if ftype in (4, 5, 7):  # Butterworth shelf: boost and cut are mirror images
            boost = gain if ftype == 4 else 1 / gain
            shelf, flat = (boost, math.sqrt(2 * boost), 1.0), (1.0, math.sqrt(2), 1.0)
            if ftype == 7:
                shelf = shelf[::-1]
            return (shelf, flat) if ftype == 4 else (flat, shelf)
        slope = math.sqrt(a) / (0.707 if ftype == 6 else q)
        lifted, plain = (a * a, a * slope, a), (1.0, slope, a)
        if ftype == 20:
            return lifted, plain
        return tuple(x * a for x in plain), (a, slope, 1.0)
    if ftype in (8, 22):       # peaking
        a = math.sqrt(gain)
        return (1.0, a / q, 1.0), (1.0, 1 / (a * q), 1.0)
    if ftype == 9:             # peaking cut, with Q measured on the dip
        return (1.0, 1 / q, 1.0), (1.0, 1 / (gain * q), 1.0)
    bell = (1.0, 1 / q, 1.0)
    if ftype == 10:            # band-pass, 0 dB at the centre
        return (0.0, 1 / q, 0.0), bell
    if ftype == 11:            # notch
        return (1.0, 0.0, 1.0), bell
    if ftype == 12:            # all-pass
        return (gain, -gain / q, gain), bell
    return None


def calc_eq_coefs(fc, sample_rate, gain_db, q, ftype, ripple=1.0):
    """Biquad [b0, b1, b2, a1, a2] with a0 = 1, for one of EQ_TYPES."""
    ftype = int(ftype)
    gain = 10.0 ** (gain_db / 20.0)
    if ftype == 30:
        return [0.0] * 5
    if ftype == 23:
        return [-gain, 0.0, 0.0, 0.0, 0.0]
    section = _analogue_section(ftype, gain, float(q), ripple)
    if section is None:  # bypass, custom or unknown
        return [1.0, 0.0, 0.0, 0.0, 0.0]
    fc = float(fc) if fc > 0 else 1.0
    if fc >= sample_rate / 2:
        fc = sample_rate * 0.499
    k = math.tan(math.pi * fc / sample_rate)

    # Bilinear transform: s = (1 - z) / (k (1 + z)), z being one sample of delay.
    if not section[1][0]:
        (_, b1, b0), (_, a1, a0) = section
        a = a1 + a0 * k
        return [(b1 + b0 * k) / a, (b0 * k - b1) / a, 0.0, (a0 * k - a1) / a, 0.0]

    def bilinear(poly):
        s2, s1, s0 = poly[0], poly[1] * k, poly[2] * k * k
        return s2 + s1 + s0, 2.0 * (s0 - s2), s2 - s1 + s0

    b, a = bilinear(section[0]), bilinear(section[1])
    return [b[0] / a[0], b[1] / a[0], b[2] / a[0], a[1] / a[0], a[2] / a[0]]


def default_eq_band(index):
    return {"type": 13, "fc": DEFAULT_FC[index], "gain_db": 0.0, "q": 0.707,
            "ripple": 1.0, "coefs": [1.0, 0.0, 0.0, 0.0, 0.0]}


def default_drc(band=0, makeup_at=0.001, makeup_rt=0.01):
    return {
        "enabled": False, "type1": 1, "type2": 1,
        "thresh1": THRESH_INDEX_DEFAULT, "thresh2": EXP_INDEX_DEFAULT,
        "ratio1": 0.5, "ratio2": 0.5, "makeup_gain_db": 0.0,
        "at": 0.0005, "rt": 0.3, "makeup_at": makeup_at, "makeup_rt": makeup_rt,
    }


def default_preset(name="FS2105 Mono"):
    return {
        "name": name,
        "notes": "",
        "sample_rate": DSP_RATE,
        "fir_rate": DSP_RATE,
        "gain_mixer": {"left1": -6.0, "left2": -6.0, "right1": -120.0, "right2": -120.0,
                       "signs": [0, 0, 0, 0]},
        "fir": {"synced": False, "left": [1.0] + [0.0] * 127, "right": [1.0] + [0.0] * 127},
        "equalizer": {
            "synced": False,
            "left": {"gain_db": 0.0, "bands": [default_eq_band(i) for i in range(15)]},
            "right": {"gain_db": 0.0, "bands": [default_eq_band(i) for i in range(15)]},
        },
        "mbdrc": {
            "mode": 2, "low_fc": 200.0, "high_fc": 2000.0,
            "mode_right": 2, "low_fc_right": 200.0, "high_fc_right": 2000.0,
            "bands": [default_drc(i, 0.05 if i % 3 == 0 else (0.0001 if i % 3 == 2 else 0.001),
                                  0.1 if i % 3 == 2 else (0.4 if i % 3 == 1 else 0.04))
                      for i in range(6)],
            "mix1_left_high": 0.0, "mix1_left_mid": 0.0, "mix1_left_low": 0.0,
            "mix1_right_high": 0.0, "mix1_right_mid": 0.0, "mix1_right_low": 0.0,
            "mix2_left1": 0.0, "mix2_left2": -120.0,
            "mix2_right1": 0.0, "mix2_right2": -120.0,
            "gain_left": 0.0, "gain_right": 0.0,
        },
        "postprocessor": {
            "synced": False,
            # 1.0 is infinity:1, so a new limiter limits.
            "bands": [{**default_drc(i, 0.024, 0.1), "ratio1": 1.0} for i in range(2)],
            "fir_left": [1.0, 0, 0, 0, 0, 0, 0],
            "fir_right": [1.0, 0, 0, 0, 0, 0, 0],
            "clipper_left_db": 0.0, "clipper_right_db": 0.0,
        },
        "woofer": {
            "enabled": False,
            "mix_left": -6.0, "mix_right": -6.0,
            "bands": [default_eq_band(i) for i in range(5)],
            "drc": default_drc(0, 0.05, 0.04),
            "clipper_db": 0.0,
        },
    }


def single_output(preset):
    """Shape a preset for a one-loudspeaker board.

    The chip has left, right and woofer paths, but this board bridges them into
    one PBTL output fed by the left path. Mirror the left processing to the
    right path and keep the woofer path off, so there is one tuning to edit.
    """
    preset = copy.deepcopy(normalize_preset(preset))
    for block in ("equalizer", "fir"):
        preset[block]["right"] = copy.deepcopy(preset[block]["left"])
        preset[block]["synced"] = True
    mixer = preset["gain_mixer"]
    # The chip numbers these per side: Right 1 is its second input and Right 2 its first.
    mixer["right1"], mixer["right2"] = mixer["left2"], mixer["left1"]
    mixer["signs"] = [*mixer["signs"][:2], *mixer["signs"][1::-1]]
    bands = preset["mbdrc"]
    bands["bands"][3:6] = copy.deepcopy(bands["bands"][:3])
    for key in list(bands):
        if "right" in key:
            bands[key] = bands[key.replace("_right", "") if key.startswith(("mode", "low_fc", "high_fc"))
                               else key.replace("right", "left")]
    post = preset["postprocessor"]
    post["bands"][1] = copy.deepcopy(post["bands"][0])
    post["fir_right"] = list(post["fir_left"])
    post["clipper_right_db"] = post["clipper_left_db"]
    post["synced"] = True
    preset["woofer"]["enabled"] = False
    return preset


def stage_bypass(preset):
    """Which dynamics stages the preset wants bypassed in the chip."""
    stages = preset.get("stages") or {}
    wanted = {"dynamics": any(b["enabled"] for b in preset["mbdrc"]["bands"][:3]),
              "limiter": bool(preset["postprocessor"]["bands"][0]["enabled"])}
    return {name: not bool(stages.get(name, on)) for name, on in wanted.items()}


def comparison_preset(preset, module):
    """Build a temporary A/B variant using neutral coefficients for a module."""
    neutral = default_preset()
    neutral["mbdrc"]["mode"] = neutral["mbdrc"]["mode_right"] = 0
    if module == "all":
        return {**preset, "stages": {}, **{name: neutral[name] for name in
                ("gain_mixer", "equalizer", "fir", "mbdrc", "postprocessor", "woofer")}}
    if module not in ("gain_mixer", "equalizer", "fir", "mbdrc", "postprocessor", "woofer"):
        raise ValueError("Unknown DSP module for A/B comparison.")
    stages = dict(preset.get("stages") or {})
    stages.pop({"mbdrc": "dynamics", "postprocessor": "limiter"}.get(module), None)
    return {**preset, "stages": stages, module: neutral[module]}


# ---------------------------------------------------------------------------
# Import of FS-TECHNO preset XML
# ---------------------------------------------------------------------------
def _text(element, path, default=None):
    node = element.find(path)
    if node is None or node.text is None:
        return default
    return node.text.strip()


def _num(element, path, default=0.0):
    value = _text(element, path)
    if value is None or value == "":
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _int(element, path, default=0):
    value = _text(element, path)
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except ValueError:
        return default


def _bool(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _parse_coefs(text, count, custom=False):
    if custom:
        values = [float(x) for x in re.split(r"[;,\s]+", (text or "").strip()) if x]
        if len(values) < 5:
            values += [2.0, 0.0, 0.0, 0.0, 0.0][len(values):]
        return [float(x) for x in values[:5]]
    values = [float(x) for x in re.split(r"[;,\s]+", (text or "").strip()) if x]
    if len(values) != count:
        values = ([1.0] + [0.0] * (count - 1))[:count]
    return [clamp(x, -8.0, 8.0) for x in values[:count]]


def _parse_band(node, index, custom):
    band = default_eq_band(index)
    band["type"] = _int(node, "FilterType", 13)
    band["gain_db"] = _num(node, "Gain", 0.0)
    band["q"] = _num(node, "Q", 0.707)
    band["fc"] = _num(node, "Fc", DEFAULT_FC[index] if index < len(DEFAULT_FC) else 1000.0)
    if custom:
        band["coefs"] = _parse_coefs("", 0, custom=True)
    # The XML keeps explicit coefficients for custom (type 24) bands.
    coefs = [_num(node, "CoefB0", 1.0), _num(node, "CoefB1", 0.0),
             _num(node, "CoefB2", 0.0), _num(node, "CoefA1", 0.0),
             _num(node, "CoefA2", 0.0)]
    band["_xml_coefs"] = coefs
    return band


def _parse_eq_channel(node, gain_name, custom=False):
    bands = []
    for i, band_node in enumerate(node.findall("Band")):
        bands.append(_parse_band(band_node, i, custom))
    while len(bands) < 15:
        bands.append(default_eq_band(len(bands)))
    return {"gain_db": _num(node, gain_name, 0.0), "bands": bands[:15]}


def _parse_drc(node, shift=0):
    drc = default_drc()
    drc["enabled"] = _bool(node.get("Enabled", node.findtext("Enabled", "0")))
    drc["type1"] = _int(node, "DrcTypeIndex1", 1)
    drc["type2"] = _int(node, "DrcTypeIndex2", 1)
    drc["thresh1"] = clamp(_int(node, "DrcThreshIndex1", THRESH_INDEX_DEFAULT + shift) - shift, 0, 639)
    drc["thresh2"] = clamp(_int(node, "DrcThreshIndex2", EXP_INDEX_DEFAULT + shift) - shift, 0, 639)
    drc["ratio1"] = _num(node, "DrcRatio1", 0.5)
    drc["ratio2"] = _num(node, "DrcRatio2", 0.5)
    drc["makeup_gain_db"] = _num(node, "DrcMakeupGain", 0.0)
    drc["at"] = _num(node, "DrcAt", 0.0005)
    drc["rt"] = _num(node, "DrcRt", 0.3)
    drc["makeup_at"] = _num(node, "DrcMakeupAt", 0.001)
    drc["makeup_rt"] = _num(node, "DrcMakeupRt", 0.01)
    return drc


def preset_from_xml(path):
    root = ET.parse(path).getroot()
    preset_node = root.find(".//PresetDevice")
    if preset_node is None:
        raise ValueError("No PresetDevice element in XML.")
    settings = preset_node.find("FsEffectSettings")
    if settings is None:
        raise ValueError("No FsEffectSettings element in XML.")
    # An SE project already counts its thresholds from the SE's grid.
    revision = root.findtext(".//DeviceRevId") or ""
    shift = SE_THRESH_SHIFT if revision.isdigit() and int(revision) >= SE_REVISION else 0
    preset_node_xml = root.find(".//Preset")
    preset = default_preset((preset_node_xml.get("name") if preset_node_xml is not None else None) or "Imported FS2105")

    gm = settings.find("GainMixer")
    if gm is not None:
        preset["gain_mixer"] = {
            "left1": _num(gm, "HpfLeft1", -6), "left2": _num(gm, "HpfLeft2", -6),
            "right1": _num(gm, "HpfRight1", -120), "right2": _num(gm, "HpfRight2", -120),
            "signs": [_int(gm, "HpfLeft1Sign", 0), _int(gm, "HpfLeft2Sign", 0),
                      _int(gm, "HpfRight1Sign", 0), _int(gm, "HpfRight2Sign", 0)],
        }
    fir = settings.find("FIR")
    if fir is not None:
        preset["fir"] = {
            "synced": _bool(_text(fir, "LRSynced")),
            "left": _parse_coefs(_text(fir, "LeftCoef", ""), 128),
            "right": _parse_coefs(_text(fir, "RightCoef", ""), 128),
        }
    eq = settings.find("Equalizer")
    if eq is not None:
        preset["equalizer"] = {
            "synced": _bool(_text(eq, "LRSynced")),
            "left": _parse_eq_channel(eq.find("LeftChannel"), "EqGainLeft"),
            "right": _parse_eq_channel(eq.find("RightChannel"), "EqGainRight"),
        }
    mb = settings.find("MBDRC")
    if mb is not None:
        m = preset["mbdrc"]
        m["mode"] = _int(mb, "DrcBandMode", 2)
        m["low_fc"] = _num(mb, "LowBandFc", 200.0)
        m["high_fc"] = _num(mb, "HighBandFc", 2000.0)
        m["mode_right"] = _int(mb, "DrcBandModeRight", 2)
        m["low_fc_right"] = _num(mb, "LowBandFcRight", 200.0)
        m["high_fc_right"] = _num(mb, "HighBandFcRight", 2000.0)
        bands = mb.findall("Band")
        for i in range(min(6, len(bands))):
            m["bands"][i] = _parse_drc(bands[i], shift)
        for key, xmlname in [
            ("mix1_left_high", "Mix1LeftHigh"), ("mix1_left_mid", "Mix1LeftMid"),
            ("mix1_left_low", "Mix1LeftLow"), ("mix1_right_high", "Mix1RightHigh"),
            ("mix1_right_mid", "Mix1RightMid"), ("mix1_right_low", "Mix1RightLow"),
            ("mix2_left1", "Mix2Left1"), ("mix2_left2", "Mix2Left2"),
            ("mix2_right1", "Mix2Right1"), ("mix2_right2", "Mix2Right2"),
            ("gain_left", "GainLeft"), ("gain_right", "GainRight")]:
            m[key] = _num(mb, xmlname, m[key])
    pp = settings.find("Postprocessor")
    if pp is not None:
        p = preset["postprocessor"]
        p["synced"] = _bool(_text(pp, "LRSynced"))
        bands = pp.findall("Band")
        for i in range(min(2, len(bands))):
            p["bands"][i] = _parse_drc(bands[i], shift)
        p["fir_left"] = _parse_coefs(_text(pp, "LeftCompensationFirCoef", ""), 7)
        p["fir_right"] = _parse_coefs(_text(pp, "RightCompensationFirCoef", ""), 7)
        p["clipper_left_db"] = _num(pp, "ClipperLeft", 0.0)
        p["clipper_right_db"] = _num(pp, "ClipperRight", 0.0)
    w = settings.find("Woofer")
    if w is not None:
        woo = preset["woofer"]
        woo["enabled"] = not _bool(_text(w, "Bypass", "1"))
        woo["mix_left"] = _num(w, "MixLeft", -6.0)
        woo["mix_right"] = _num(w, "MixRight", -6.0)
        eq = w.find("Equalizer")
        if eq is not None:
            bands = []
            for i, band_node in enumerate(eq.findall("Band")):
                bands.append(_parse_band(band_node, i, False))
            while len(bands) < 5:
                bands.append(default_eq_band(len(bands)))
            woo["bands"] = bands[:5]
        drc = w.find("DRC")
        if drc is not None:
            band_node = drc.find("Band")
            if band_node is not None:
                woo["drc"] = _parse_drc(band_node, shift)
        woo["clipper_db"] = _num(w, "Clipper", 0.0)
    # Remove helper XML coefficients from JSON-friendly bands.
    for side in ("left", "right"):
        for band in preset["equalizer"][side]["bands"]:
            coefs = band.pop("_xml_coefs", None)
            if int(band.get("type", 13)) == 24 and coefs:
                band["coefs"] = coefs
    for band in preset["woofer"]["bands"]:
        coefs = band.pop("_xml_coefs", None)
        if int(band.get("type", 13)) == 24 and coefs:
            band["coefs"] = coefs
    return preset


# ---------------------------------------------------------------------------
# DSP RAM builder
# ---------------------------------------------------------------------------
UNIT = 1 << 22
# Tunings keep thresholds on the THRESH_MIN grid. The FS2105SE counts the same steps
# from -125.8125 dB, 160 lower, and bit 11 marks a threshold on that grid.
SE_THRESH_SHIFT = 160
SE_THRESH_FLAG = 0x800
SE_REVISION = 0xFFA0
MIX_GAIN_RANGE = (-120.0, 18.0)


def _biquad_words(coefs):
    """The chip adds its feedback terms, so a1 and a2 are stored negated."""
    return [_fixed(c, 22) for c in (*coefs[:3], -coefs[3], -coefs[4])]


def _band_words(band, sample_rate):
    if int(band.get("type", 13)) == 24:
        # Custom coefficients are kept as the chip stores them.
        custom = band.get("coefs") or [1.0, 0.0, 0.0, 0.0, 0.0]
        return [_fixed(float(c), 22) for c in custom[:5]]
    return _biquad_words(calc_eq_coefs(
        band.get("fc", 1000), sample_rate, band.get("gain_db", 0.0),
        band.get("q", 0.707), band.get("type", 13), band.get("ripple", 1.0)))


def _drc_words(drc, sample_rate):
    drc = {**default_drc(), **drc}
    on = bool(drc["enabled"])
    # Bypassed: the compressor sits one step above the grid, the expander at its foot.
    compress_at = clamp(int(drc["thresh1"]), 0, 639) + SE_THRESH_SHIFT if int(drc["type1"]) else 800
    expand_at = clamp(int(drc["thresh2"]), 0, 639) + SE_THRESH_SHIFT if int(drc["type2"]) else 0
    compress_at, expand_at = compress_at | SE_THRESH_FLAG, expand_at | SE_THRESH_FLAG
    attack, release, gain_attack, gain_release = (
        smoothing_word(float(drc[key]), sample_rate) for key in ("at", "rt", "makeup_at", "makeup_rt"))
    return [2 if on else 0, attack, release, compress_at, expand_at,
            _fixed(float(drc["ratio1"]), 23), _fixed(float(drc["ratio2"]), 23),
            _gain_word(float(drc["makeup_gain_db"]), 19), gain_attack, gain_release]


def _dynamics_words(preset, side):
    """81 words: four crossover filter pairs, an all-pass, three DRCs, then the mix gains."""
    rate, mb = int(preset.get("sample_rate", DSP_RATE)), preset["mbdrc"]
    low_fc, high_fc = float(mb.get("low_fc", 200.0)), float(mb.get("high_fc", 2000.0))
    LOW, HIGH, THROUGH, MUTE = 0, 2, 12, 30
    # Filters in stored order: above low_fc, below low_fc, above high_fc, below high_fc.
    crossover = {0: (MUTE, THROUGH, MUTE, THROUGH),
                 1: (HIGH, LOW, THROUGH, MUTE)}.get(int(mb.get("mode", 2)), (HIGH, LOW, HIGH, LOW))
    words = []
    for ftype, fc in zip(crossover, (low_fc, low_fc, high_fc, high_fc)):
        words += 2 * _biquad_words(calc_eq_coefs(fc, rate, 0.0, 0.707, ftype))
    words += _biquad_words(calc_eq_coefs(high_fc, rate, 0.0, 0.707, THROUGH))
    for band in mb["bands"][2::-1]:
        words += _drc_words(band, rate)
    words += [db_to_q22(mb[key % side]) for key in
              ("mix1_%s_high", "mix1_%s_mid", "mix1_%s_low", "mix2_%s1", "mix2_%s2")]
    return words + [_gain_word(clamp(mb["gain_" + side], *MIX_GAIN_RANGE), 18)]


def _limiter_words(preset, side):
    """20 words: the limiter, a spare, the 7-tap filter, a spare and the clipper."""
    rate, post = int(preset.get("sample_rate", DSP_RATE)), preset["postprocessor"]
    shared = "left" if post.get("synced") else side
    taps = [float(tap) for tap in post["fir_" + shared][:7]]
    return [*_drc_words(post["bands"][side == "right"], rate), 0,
            *(_fixed(clamp(tap, -8.0, 8.0), 22) for tap in taps), 0,
            db_to_q26(float(post["clipper_%s_db" % shared])) - 1]


def _woofer_words(preset):
    """38 words: two mix gains, five EQ bands, one DRC and the clipper."""
    woofer = preset["woofer"]
    words = [db_to_q22(float(woofer.get(key, -6.0))) for key in ("mix_left", "mix_right")]
    if not woofer.get("enabled", False):
        return words + 5 * [UNIT, 0, 0, 0, 0] + 10 * [0] + [(1 << 26) - 1]
    # The woofer EQ runs at the input rate.
    rate = int(preset.get("device_rate", DEVICE_RATE))
    for band in woofer["bands"][:5]:
        words += _band_words(band, rate)
    words += _drc_words(woofer["drc"], int(preset.get("sample_rate", DSP_RATE)))
    return words + [db_to_q26(float(woofer.get("clipper_db", 0.0))) - 1]


def _channel_words(preset, side):
    """308 words: marker, input mix, 128 FIR taps, 15 EQ bands, EQ gain, dynamics, limiter."""
    rate = int(preset.get("sample_rate", DSP_RATE))
    mixer, fir, eq = preset["gain_mixer"], preset["fir"], preset["equalizer"]
    signs = mixer.get("signs", [0, 0, 0, 0])[0 if side == "left" else 2:]
    words = [0x2019]
    for number, inverted in zip("12", signs):
        gain = db_to_q22(float(mixer[side + number]))
        words.append(-gain if inverted else gain)
    words += [_fixed(clamp(float(tap), -8.0, 8.0), 23)
              for tap in fir["left" if fir.get("synced") else side][:FIR_TAPS]]
    channel = eq["left" if eq.get("synced") else side]
    for band in channel["bands"][:EQ_BANDS]:
        words += _band_words(band, rate)
    words.append(db_to_q22(float(channel.get("gain_db", 0.0))))
    words += _dynamics_words(preset, side) + _limiter_words(preset, side)
    assert len(words) == MAIN_WORDS
    return words


def build_rams(preset):
    return _channel_words(preset, "left"), _channel_words(preset, "right"), _woofer_words(preset)


# ---------------------------------------------------------------------------
# .cfg and .acd export
# ---------------------------------------------------------------------------
FIXED_PREFIX = ["w 68 10 0002", "d 0a", "w 68 11 0100", "d 0a", "w 68 46 0000"]


def cfg_commands_from_rams(left, right, woofer):
    cmds = list(FIXED_PREFIX)
    for word in left:
        cmds.append("w 68 42 %04x" % (word & 0xFFFF))
        cmds.append("w 68 43 %04x" % ((word >> 16) & 0x3FF))
    cmds.append("w 68 46 0200")
    for word in right:
        cmds.append("w 68 42 %04x" % (word & 0xFFFF))
        cmds.append("w 68 43 %04x" % ((word >> 16) & 0x3FF))
    cmds.append("w 68 46 0400")
    for word in woofer:
        cmds.append("w 68 42 %04x" % (word & 0xFFFF))
        cmds.append("w 68 43 %04x" % ((word >> 16) & 0x3FF))
    cmds += ["w 68 46 0000", "w 68 0b 0000", "w 68 11 0300", "d 14"]
    return cmds


def cfg_from_rams(left, right, woofer, preset_name="FS2105", header=True):
    cmds = cfg_commands_from_rams(left, right, woofer)
    if not header:
        return "\n".join(cmds) + "\n"
    return (
        "# File: fs2105.cfg -- Registers and DSP RAM Data for fs21xx series\n"
        "# Preset: " + preset_name + "\n"
        "# Generated by Amplifier Console FS2105 model\n"
        "# AMP_initialize\n"
        + "\n".join(cmds) + "\n"
    )


def parse_cfg_commands(text):
    commands = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        commands.append(line)
    return commands


def command_to_record(cmd):
    parts = cmd.split()
    if parts[0] == "d" and len(parts) == 2:
        ms = int(parts[1], 16) & 0xFF
        return bytes([0xFF, ms, 0, 0, 0, 0, 0, 0])
    if parts[0] == "w" and len(parts) == 4:
        dev = int(parts[1], 16)
        reg = int(parts[2], 16)
        val = int(parts[3], 16) & 0xFFFF
        if dev != 0x68:
            raise ValueError("Only I2C address 0x68 is supported for FS2105 cfg export.")
        return bytes([0xF4, 0xD0, reg & 0xFF, (val >> 8) & 0xFF, val & 0xFF, 0, 0, 0])
    raise ValueError("Unsupported cfg command: " + cmd)


def cfg_to_acd(cfg_text):
    commands = parse_cfg_commands(cfg_text)
    records = [command_to_record(cmd) for cmd in commands]
    if len(records) > 0xFFFF:
        raise ValueError("Too many commands for .acd container.")
    return struct.pack("<H", len(records)) + b"".join(records)


def acd_to_records(acd_bytes):
    if len(acd_bytes) < 2:
        raise ValueError("Empty .acd file.")
    count = struct.unpack_from("<H", acd_bytes, 0)[0]
    if len(acd_bytes) != 2 + count * 8:
        raise ValueError("Invalid .acd size.")
    return acd_bytes[2:]


def build_acd(preset):
    left, right, woofer = build_rams(preset)
    cfg = cfg_from_rams(left, right, woofer, preset.get("name", "FS2105"))
    return cfg_to_acd(cfg), cfg


# ---------------------------------------------------------------------------
# FS2105 configuration transport over the amp's UDP 19998 I2C bridge
# ---------------------------------------------------------------------------
def _unlocked_commands(records):
    """Split records into 8-byte commands and inject the FS2105 ACCKEY unlock.

    The amp's saved-flash boot replay sends raw "acombc" packets directly, so
    the unlock must live in the stored payload as well as in live pushes.
    Exported .cfg/.acd files stay byte-exact.
    """
    if not records:
        raise ValueError("No configuration commands to send.")
    if len(records) % 8:
        raise ValueError("Invalid .acd command stream length.")
    cmds = [records[i:i + 8] for i in range(0, len(records), 8)]
    unlock = bytes.fromhex("f4d00b0091000000")
    if unlock not in cmds[:10]:
        insert_at = 4 if len(cmds) >= 4 else 0
        cmds.insert(insert_at, unlock)
    return cmds


def push_acd(ip, acd_bytes, timeout=1.0, retries=3):
    """Send an .acd to the amp's UDP 19998 I2C bridge.

    IICConfigTool's Config FS2105 sends batches of up to 100 8-byte command
    records, prefixed with the 6-byte "acombc" bridge header. The amps we tested
    also need an explicit ACCKEY unlock after the initial reset/HiZ prefix; the
    unlock is injected here while keeping exported .cfg/.acd files byte-exact.
    """
    records = acd_to_records(acd_bytes)
    cmds = _unlocked_commands(records)
    packets = [cmds[i:i + 100] for i in range(0, len(cmds), 100)]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        for index, chunk in enumerate(packets):
            packet = b"acombc" + b"".join(chunk)
            response = None
            for _ in range(retries):
                sock.sendto(packet, (ip, BRIDGE_PORT))
                try:
                    reply, _ = sock.recvfrom(2048)
                except socket.timeout:
                    continue
                if len(reply) == len(packet) and reply[:6] == b"acombc":
                    response = reply
                    break
            if response is None:
                raise RuntimeError("Amplifier did not acknowledge config packet %d of %d." % (index + 1, len(packets)))
            for i in range(len(chunk)):
                status = response[6 + i * 8 + 7]
                if status not in (6, 7):
                    raise RuntimeError("FS2105 command %d failed (status 0x%02x)." % (index * 100 + i, status))
    return {"ip": ip, "bytes": len(records), "commands": len(cmds),
            "chunks": len(packets), "flag": 0x84}


# ---------------------------------------------------------------------------
# FS2105 flash persistence over the amp's UDP 9002 config transport
# ---------------------------------------------------------------------------
FLASH_PORT = 9002
FLASH_FLAG = 0x84
FLASH_ERASE_PACKET = bytes.fromhex("aa000f008400f0000014000000000041")
REBOOT_PORT = 38700
REBOOT_PACKET = bytes.fromhex(
    "ffff0024009e0000e4b97a48777b0000417564696e617465072e00900000006400010000"
)


def _flash_checksum(data):
    return sum(data) & 0xFF


class FlashFull(RuntimeError):
    """The board has no room for another saved configuration."""


def flash_acd(ip, acd_bytes, timeout=1.2, retries=4):
    """Write a configuration to the amplifier's saved flash (loaded at boot).

    This is IICConfigTool's Write Flash transport on UDP 9002. The amp's flash
    stores configurations sequentially; if it reports no space, erase it first.
    The ACCKEY unlock record is part of the stored payload because boot replay
    sends the saved records straight to the FS2105 bridge without injecting it.
    """
    payload = b"".join(_unlocked_commands(acd_to_records(acd_bytes)))
    chunk_count = (len(payload) + 255) // 256
    prepare = bytes([0xAA, 0x00, 0x0F, 0x00, FLASH_FLAG, 0x00, 0xA0])
    prepare += struct.pack(">II", len(payload), chunk_count)
    prepare += bytes([_flash_checksum(prepare)])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        reply = None
        for _ in range(retries):
            sock.sendto(prepare, (ip, FLASH_PORT))
            try:
                reply, _ = sock.recvfrom(512)
            except socket.timeout:
                continue
            if len(reply) >= 8 and reply[0] == 0xAA:
                break
        if reply is None:
            raise RuntimeError("Amplifier did not acknowledge flash prepare.")
        if len(reply) >= 8 and reply[2] not in (0x07, 0x00):
            raise RuntimeError("Flash prepare rejected: " + reply.hex())
        if len(reply) >= 4 and reply[3] != 0:
            if reply[3] == 1:
                raise FlashFull("The speaker's memory is full of older saves.")
            raise RuntimeError("Amplifier rejected the flash write (status 0x%02x)." % reply[3])
        for seq in range(chunk_count):
            chunk = payload[seq * 256:(seq + 1) * 256]
            header = bytes([0xAA]) + struct.pack(">H", len(chunk) + 9)
            header += bytes([0x00, FLASH_FLAG, 0x00, 0xA1]) + struct.pack(">H", seq)
            packet = header + chunk
            packet += bytes([_flash_checksum(packet)])
            ack = None
            for _ in range(retries):
                sock.sendto(packet, (ip, FLASH_PORT))
                try:
                    ack, _ = sock.recvfrom(512)
                except socket.timeout:
                    continue
                if len(ack) >= 10 and ack[0] == 0xAA:
                    break
            if ack is None:
                raise RuntimeError("No flash ACK for chunk %d of %d." % (seq + 1, chunk_count))
            if len(ack) >= 10 and struct.unpack_from(">H", ack, 7)[0] != (seq & 0xFFFF):
                raise RuntimeError("Flash ACK sequence mismatch at chunk %d." % (seq + 1))
    return {"ip": ip, "bytes": len(payload), "chunks": chunk_count, "flash": True}


def erase_flash(ip, timeout=1.2, retries=4):
    """Erase the saved FS2105 flash header/data area over UDP 9002."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        for _ in range(retries):
            sock.sendto(FLASH_ERASE_PACKET, (ip, FLASH_PORT))
            try:
                reply, _ = sock.recvfrom(512)
            except socket.timeout:
                continue
            if reply == FLASH_ERASE_PACKET:
                return {"ip": ip, "erased": True}
            if len(reply) >= 8 and reply[0] == 0xAA:
                raise RuntimeError("Unexpected flash erase reply: " + reply.hex())
    raise RuntimeError("Amplifier did not acknowledge flash erase.")


def _http_up(ip, timeout=0.35):
    try:
        with socket.create_connection((ip, 80), timeout=timeout):
            return True
    except OSError:
        return False


def reboot_amp(ip, timeout=45.0):
    """Reboot the amp with the Fdt_Factory Reboot UDP packet on port 38700.

    The amp's web server goes down briefly, then the MCU replays its saved flash
    config into the FS2105 before HTTP returns.
    """
    was_up = _http_up(ip)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(REBOOT_PACKET, (ip, REBOOT_PORT))
    started = time.time()
    down = not was_up
    while was_up and time.time() - started < 8.0:
        if not _http_up(ip):
            down = True
            break
        time.sleep(0.1)
    if not down:
        raise RuntimeError("Amplifier did not go down after reboot command.")
    deadline = started + timeout
    while time.time() < deadline:
        if _http_up(ip):
            time.sleep(0.5)
            return {"ip": ip, "rebooted": True, "seconds": round(time.time() - started, 1)}
        time.sleep(0.25)
    raise RuntimeError("Amplifier did not return after reboot.")


def read_flash(ip):
    """Read the saved flash configuration via reboot + live DSP RAM readback.

    The MCU has no flash-read opcode on UDP 9002; at boot it replays saved flash
    into the FS2105. Rebooting loads that saved state, then read_rams captures it.
    """
    reboot = reboot_amp(ip)
    # HTTP returns before the MCU's ~0.7 s multicast flash replay finishes.
    time.sleep(2.5)
    live = None
    last_error = None
    for _ in range(4):
        try:
            live = read_rams(ip)
            break
        except (OSError, RuntimeError) as error:
            last_error = error
            time.sleep(0.5)
    if live is None:
        raise RuntimeError("Amplifier rebooted but live RAM readback failed: %s" % last_error)
    cfg = cfg_from_rams(live["left"], live["right"], live["woofer"], "FS2105 flash @ " + ip)
    acd = cfg_to_acd(cfg)
    return {"ip": ip, "reboot": reboot, "live": live, "cfg": cfg, "acd": acd,
            "records": (len(acd) - 2) // 8}


# ---------------------------------------------------------------------------
# Live FS2105 RAM readback through the Audiocom UDP 19998 I2C bridge
# ---------------------------------------------------------------------------
BRIDGE_PORT = 19998
REG_DIGSTAT = 0x06
REG_ACCKEY = 0x0B
REG_SYSCTRL = 0x11
REG_DACEQWL = 0x42
REG_DACEQWH = 0x43
REG_DACEQRL = 0x44
REG_DACEQRH = 0x45
REG_DACEQA = 0x46
ACCKEY_UNLOCK = 0x0091
SYSCTRL_HIZ = 0x0100
DACEQA_CAM = 0x8000
RAM_MASK = 0x3FFFFFF


def _bridge_exchange(sock, ip, payload, valid, retries=3, timeout=0.5):
    last_error = None
    for _ in range(retries):
        try:
            sock.sendto(payload, (ip, BRIDGE_PORT))
            response = sock.recv(128)
            if valid(response):
                return response
            last_error = OSError("Unexpected bridge response: " + response.hex())
        except OSError as error:
            last_error = error
    raise OSError(str(last_error) if last_error else "FS2105 bridge is not responding.")


def bridge_read_reg(sock, ip, reg):
    payload = b"acombc" + bytes([0xF0, 0xD0, reg & 0xFF]) + b"\x00" * 5 + bytes([0xF3, 0xD1]) + b"\x00" * 6
    response = _bridge_exchange(sock, ip, payload, lambda r: len(r) >= 18 and r[:9] == payload[:9])
    return int.from_bytes(response[16:18], "big")


def bridge_write_reg(sock, ip, reg, value):
    payload = b"acombc" + bytes([0xF4, 0xD0, reg & 0xFF]) + int(value & 0xFFFF).to_bytes(2, "big") + b"\x00" * 3
    response = _bridge_exchange(sock, ip, payload, lambda r: len(r) >= 14 and r[:9] == payload[:9])
    if response[-1] != 0x07:
        raise OSError("FS2105 bridge write failed (status 0x%02x)." % response[-1])


def _bridge_read_block(sock, ip, base, count):
    # The UDP bridge performs separate 16-bit I2C transactions, and a low-half
    # read advances the internal position before the following high-half
    # transaction. Re-address BOTH halves; otherwise words can combine halves from adjacent coefficients.
    words = []
    for address in range(base, base + count):
        bridge_write_reg(sock, ip, REG_DACEQA, address)
        low = bridge_read_reg(sock, ip, REG_DACEQRL)
        bridge_write_reg(sock, ip, REG_DACEQA, address)
        high = bridge_read_reg(sock, ip, REG_DACEQRH)
        words.append((low | ((high & 0x3FF) << 16)) & RAM_MASK)
    return words


def read_rams(ip, timeout=0.5):
    """Read the live left/right/woofer FS2105 RAM over UDP 19998.

    The bridge unlocks the chip and puts the output in HiZ while the RAM is
    read.
    Restore the original system control, access key and coefficient pointer.
    """
    sysctrl = None
    access_key = None
    ram_address = None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sysctrl = bridge_read_reg(sock, ip, REG_SYSCTRL)
        access_key = bridge_read_reg(sock, ip, REG_ACCKEY)
        ram_address = bridge_read_reg(sock, ip, REG_DACEQA)
        try:
            bridge_write_reg(sock, ip, REG_ACCKEY, ACCKEY_UNLOCK)
            bridge_write_reg(sock, ip, REG_SYSCTRL, SYSCTRL_HIZ)
            for _ in range(200):
                if (bridge_read_reg(sock, ip, REG_DIGSTAT) & 0x0002) == 0:
                    break
                time.sleep(0.001)
            else:
                raise OSError("FS2105 DAC did not stop for coefficient RAM readback.")
            left = _bridge_read_block(sock, ip, 0x0000, MAIN_WORDS)
            right = _bridge_read_block(sock, ip, 0x0200, MAIN_WORDS)
            woofer = _bridge_read_block(sock, ip, 0x0400, 38)
        finally:
            try:
                bridge_write_reg(sock, ip, REG_DACEQA, ram_address)
            except OSError:
                pass
            if sysctrl is not None:
                try:
                    bridge_write_reg(sock, ip, REG_SYSCTRL, sysctrl)
                except OSError:
                    pass
            try:
                bridge_write_reg(sock, ip, REG_ACCKEY, access_key)
            except OSError:
                pass
    return {"left": left, "right": right, "woofer": woofer}


def compare_rams(preset, live, *, preserve_compensation=False):
    expected_left, expected_right, expected_woofer = build_rams(preset)
    report = {}
    for name, expected in (("left", expected_left), ("right", expected_right), ("woofer", expected_woofer)):
        got = live.get(name, [])
        diffs = []
        preserved = list(range(299, 306)) if preserve_compensation and name != 'woofer' else []
        for i, exp in enumerate(expected):
            if i in preserved:
                continue
            want = exp & RAM_MASK
            have = (got[i] & RAM_MASK) if i < len(got) else None
            if have != want:
                diffs.append({"index": i, "expected": want, "live": have})
        report[name] = {
            "total": len(expected) - len(preserved), "mismatches": len(diffs),
            "preserved_indices": preserved,
            "match": not diffs, "diffs": diffs[:40],
            "live": [int(x) & RAM_MASK for x in got],
        }
    total = sum(report[n]["total"] for n in report)
    mismatches = sum(report[n]["mismatches"] for n in report)
    return {"match": mismatches == 0, "words": total,
            "matches": total - mismatches, "mismatches": mismatches,
            "blocks": report}


# ---------------------------------------------------------------------------
# Frequency response preview and FIR design helpers
# ---------------------------------------------------------------------------
def _biquad_response(coefs, freq, fs):
    b0, b1, b2, a1, a2 = [float(x) for x in coefs]
    # calc_eq_coefs returns standard biquad coefficients where denominator is
    # (1 + a1 z^-1 + a2 z^-2). Hardware stores -a1/-a2; custom XML stores the
    # stored values directly, so custom coefs are already negated.
    z = np.exp(-1j * 2 * np.pi * freq / fs)
    return (b0 + b1 * z + b2 * z * z) / (1.0 + a1 * z + a2 * z * z)


def _band_response(band, freq, fs):
    ftype = int(band.get("type", 13))
    if ftype == 24:
        b0, b1, b2, na1, na2 = [float(x) for x in (band.get("coefs") or [1, 0, 0, 0, 0])[:5]]
        z = np.exp(-1j * 2 * np.pi * freq / fs)
        return (b0 + b1 * z + b2 * z * z) / (1.0 + na1 * z + na2 * z * z)
    coefs = calc_eq_coefs(band.get("fc", 1000), fs, band.get("gain_db", 0.0),
                          band.get("q", 0.707), ftype, band.get("ripple", 1.0))
    return _biquad_response(coefs, freq, fs)


def response_preview(preset, points=256, *, path="main"):
    if path not in ("main", "woofer"):
        raise ValueError("Unknown response path.")
    fs = int(preset.get("device_rate", DEVICE_RATE) if path == "woofer"
             else preset.get("sample_rate", DSP_RATE))
    eq = preset["equalizer"]
    # Unwrap on a dense grid before sampling for display. Long FIR delays can
    # rotate by more than 180 degrees between adjacent display points.
    count = max(4096, points)
    freq = np.geomspace(20.0, min(20000.0, fs * 0.48), count)
    h = np.ones(count, dtype=complex)
    bands = preset["woofer"]["bands"] if path == "woofer" else eq["left"]["bands"]
    for band in bands:
        h *= _band_response(band, freq, fs)
    if path == "main":
        gain_db = float(eq["left"].get("gain_db", 0.0))
        gm = preset["gain_mixer"]
        signs = gm.get("signs", [0, 0, 0, 0])
        mixer = sum((-1 if signs[i] else 1) * 10.0 ** (float(gm[key]) / 20.0)
                    for i, key in enumerate(("left1", "left2")))
        fir = np.array(preset["fir"]["left"][:128], dtype=float)
        fir_fs = float(preset.get("fir_rate", DSP_RATE))
        z = np.exp(-1j * 2 * np.pi * freq / fir_fs)
        h *= 10.0 ** (gain_db / 20.0) * mixer * np.polynomial.polynomial.polyval(z, fir)
    mag_db = 20.0 * np.log10(np.maximum(np.abs(h), 1e-12))
    phase = np.degrees(np.unwrap(np.angle(h)))
    rows = np.linspace(0, count - 1, points, dtype=int)
    return {
        "path": path,
        "freq": [round(float(x), 2) for x in freq[rows]],
        "magnitude_db": [round(float(x), 3) for x in mag_db[rows]],
        "phase_deg": [round(float(x), 3) if abs(response) > 1e-9 else None
                      for x, response in zip(phase[rows], h[rows])],
    }


def design_windowed_sinc(taps, rate, cutoff_hz, kind="lowpass", center_tap=None, window="hann"):
    n = np.arange(taps) - (taps - 1) / 2.0
    fc = min(max(cutoff_hz, 1.0), rate * 0.49) / rate
    h = 2 * fc * np.sinc(2 * fc * n)
    if kind == "highpass":
        h = (1.0 if abs(n[0]) < 1e-12 else 0.0) - h if taps % 2 else -h
    if window == "hann":
        w = np.hanning(taps)
    elif window == "blackman":
        w = np.blackman(taps)
    else:
        w = np.ones(taps)
    h = h * w
    h /= max(np.sum(h), 1e-12)
    if center_tap is not None:
        shifted = np.zeros(taps)
        # align maximum tap to requested zero-based index
        peak = int(np.argmax(np.abs(h)))
        delta = int(center_tap) - peak
        for i, val in enumerate(h):
            j = (i + delta) % taps
            shifted[j] = val
        h = shifted
    return h.tolist()


def single_tap_fir(tap_index, taps=128, value=1.0):
    out = [0.0] * taps
    out[int(tap_index) % taps] = float(value)
    return out


def gated_impulse_spectrum(samples, rate, gate_ms, minimum_fft):
    """Window the impulse and place its peak at time zero for phase analysis."""
    x = np.asarray(samples, dtype=float)
    if x.ndim > 1:
        x = x[:, 0]
    if not x.size or not np.any(x):
        raise ValueError("Measurement is silent or empty.")
    peak = int(np.argmax(np.abs(x)))
    gate_n = max(64, int(rate * gate_ms / 1000.0))
    pre = min(peak, int(rate * 0.002), gate_n // 3)
    segment = x[peak - pre:peak - pre + gate_n]
    segment = np.pad(segment, (0, gate_n - len(segment)))
    # Taper either side of the peak without attenuating the direct arrival.
    taper = np.r_[np.sin(np.linspace(0, np.pi / 2, pre, endpoint=False)) ** 2,
                  np.cos(np.linspace(0, np.pi / 2, gate_n - pre)) ** 2]
    nfft = 1 << (max(gate_n * 4, minimum_fft) - 1).bit_length()
    response = np.fft.rfft(segment * taper, nfft)
    frequency = np.fft.rfftfreq(nfft, 1.0 / rate)
    return peak, frequency, response * np.exp(2j * np.pi * frequency * pre / rate)


def target_response(frequency, measured_db, points, tilt_db_per_oct=0):
    """Return a relative target aligned to the measured midband."""
    frequency = np.asarray(frequency)
    target = -float(tilt_db_per_oct) * np.log2(np.maximum(frequency, 1) / 1000)
    if points:
        curve = np.asarray(points, dtype=float)
        if (curve.ndim != 2 or curve.shape[1] != 2 or not 2 <= len(curve) <= 2048
                or not np.isfinite(curve).all() or np.any(np.diff(curve[:, 0]) <= 0)
                or curve[0, 0] < 20 or curve[-1, 0] > 24000 or np.max(np.abs(curve[:, 1])) > 60):
            raise ValueError("The target needs 2–2048 increasing frequency and dB points.")
        target += np.interp(np.log(np.maximum(frequency, 1)), np.log(curve[:, 0]), curve[:, 1])
    reference = (frequency >= 500) & (frequency <= 2000)
    if not np.any(reference):
        reference = np.ones(len(frequency), dtype=bool)
    return target + float(np.median(np.asarray(measured_db)[reference] - target[reference]))


def fir_from_measurement(samples, measured_rate, design_rate=96000, taps=128,
                         min_hz=350.0, max_hz=16000.0, gate_ms=10.0,
                         max_boost_db=6.0, max_cut_db=12.0, smoothing_oct=1 / 6,
                         center_tap=32, tilt_db_per_oct=0.0, floor_db=-40.0,
                         window="hann", target_points=None):
    """Create a short, band-limited inverse FIR from a measured impulse."""
    _, f_meas, H = gated_impulse_spectrum(samples, measured_rate, gate_ms, 8192)
    f_design = np.linspace(0.0, design_rate / 2.0, taps * 4 + 1)
    # Interpolate complex response (real/imag separately) on log frequency.
    fmin = max(5.0, min_hz * 0.5)
    fmax = min(measured_rate * 0.48, max_hz * 1.25)
    valid = (f_meas >= fmin) & (f_meas <= fmax)
    fv = np.clip(f_meas[valid], fmin, fmax)
    logf = np.log(fv)
    Hr = np.interp(np.log(np.clip(f_design, fmin, fmax)), logf, H[valid].real)
    Hi = np.interp(np.log(np.clip(f_design, fmin, fmax)), logf, H[valid].imag)
    Hd = Hr + 1j * Hi
    mag = np.abs(Hd)
    ref = np.max(mag[(f_design >= min_hz) & (f_design <= max_hz)]) if np.any((f_design >= min_hz) & (f_design <= max_hz)) else np.max(mag)
    if ref <= 0:
        ref = 1.0
    mag_db = 20.0 * np.log10(np.maximum(mag / ref, 1e-9))
    # Smooth magnitude in log-frequency.
    if smoothing_oct > 0 and len(f_design) > 5:
        logstep = np.log(f_design[1] / f_design[0]) if f_design[0] > 0 else 0.0
        # f_design starts at 0; use positive slice
        pos = f_design > 0
        lp = np.log(np.clip(f_design[pos], 1e-3, None))
        step = lp[1] - lp[0]
        sigma = max(1.0, smoothing_oct * math.log(2.0) / step / 2.0)
        radius = int(min(len(lp) // 4, max(1, sigma * 3)))
        k = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
        k /= np.sum(k)
        smoothed = np.convolve(mag_db[pos], k, mode="same")
        mag_db[pos] = smoothed
    target_db = target_response(f_design, mag_db, target_points, tilt_db_per_oct)
    corr_db = np.clip(target_db - mag_db, -max_cut_db, max_boost_db)
    in_band = (f_design >= min_hz) & (f_design <= max_hz)
    # Smooth band edges to avoid ringing.
    edge = np.ones_like(f_design)
    edge[f_design < min_hz] = 0.0
    edge[f_design > max_hz] = 0.0
    edge = np.convolve(edge, np.hanning(31) / np.hanning(31).sum(), mode="same")
    corr_db *= edge
    corr_mag = 10.0 ** (corr_db / 20.0)
    # Invert measured phase in-band; outside band use unity phase.
    phase = np.angle(Hd)
    corr_complex = corr_mag * np.exp(-1j * phase)
    # Outside the usable band: unity mag, zero phase correction.
    corr_complex[~in_band] = 1.0 + 0.0j
    corr_complex[0] = 1.0
    # Design on dense grid then inverse FFT and truncate.
    nfft2 = 1
    while nfft2 < taps * 8:
        nfft2 *= 2
    grid = np.fft.rfftfreq(nfft2, 1.0 / design_rate)
    Cr = np.interp(grid, f_design, corr_complex.real)
    Ci = np.interp(grid, f_design, corr_complex.imag)
    C = Cr + 1j * Ci
    impulse = np.fft.irfft(C, nfft2)
    # Circular shift to centre the filter, then take the requested taps.
    centre = center_tap if center_tap is not None else taps // 2
    # Extract a window around zero time.
    half = taps // 2
    raw = np.concatenate((impulse[-half:], impulse[:taps - half]))
    if len(raw) != taps:
        raw = (raw[:taps] if len(raw) > taps else np.pad(raw, (0, taps - len(raw))))
    if window == "hann":
        raw *= np.hanning(taps)
    elif window == "blackman":
        raw *= np.blackman(taps)
    else:
        raw *= np.hamming(taps)
    # Shift to requested causal tap centre (zero-based).
    peak_idx = int(np.argmax(np.abs(raw)))
    shift = int(centre) - peak_idx
    out = np.zeros(taps)
    for i, val in enumerate(raw):
        out[(i + shift) % taps] = val
    # Normalise mid-band gain close to unity, keeping peak under FIR range.
    out = np.real(out).astype(float)
    peak_abs = float(np.max(np.abs(out)))
    if peak_abs > 8.0:
        out *= 8.0 / peak_abs
    # Report achieved magnitude correction (frequency-domain smoothed) for UI.
    z = np.exp(-1j * 2 * np.pi * f_design[in_band] / design_rate)
    Hf = np.zeros(len(z), dtype=complex)
    for i, tap in enumerate(out):
        if tap:
            Hf += tap * z ** i
    achieved_db = 20.0 * np.log10(np.maximum(np.abs(Hf), 1e-9))
    return {
        "fir": [round(float(x), 8) for x in out],
        "frequencies": [round(float(x), 2) for x in f_design[in_band][::max(1, len(f_design[in_band]) // 128)]],
        "correction_db": [round(float(x), 3) for x in achieved_db[::max(1, len(achieved_db) // 128)]],
        "peak": round(float(np.max(np.abs(out))), 5),
        "peak_tap": int(np.argmax(np.abs(out))),
    }


def fit_peq_to_curve(freq, mag_db, target_db=None, max_bands=15, fs=DSP_RATE,
                     min_gain=-12.0, max_gain=6.0, limits=None):
    """Greedy PEQ fit for a measured magnitude curve. Returns FS2105 bands.

    With limits=(low_hz, high_hz) the finished EQ also stays within the gain
    limits and settles to within 0.5 dB half an octave outside them, so a
    speaker is not pushed where it cannot play.
    """
    freq = np.asarray(freq, dtype=float)
    mag_db = np.asarray(mag_db, dtype=float)
    if target_db is None:
        target_db = np.zeros_like(mag_db)
    desired = np.asarray(target_db) - mag_db
    current = np.zeros_like(desired)
    bands = []
    grid = np.geomspace(max(30.0, freq.min()), min(fs * 0.45, freq.max()), 160)
    desired_g = np.interp(np.log(grid), np.log(freq), desired)
    current_g = np.zeros_like(desired_g)
    usable = np.ones(len(grid), dtype=bool)
    if limits:
        desired_g = np.clip(desired_g, min_gain, max_gain)
        wide = np.geomspace(20.0, min(20000.0, fs * 0.45), 400)
        wide_db = np.zeros_like(wide)
        octaves = np.maximum(np.log2(limits[0] / wide), np.log2(wide / limits[1]))
        most = np.interp(octaves, [0.0, 0.5], [max_gain + 0.5, 0.5])
        least = np.interp(octaves, [0.0, 0.5], [min_gain - 0.5, -0.5])
    while len(bands) < max_bands and usable.any():
        residual = desired_g - current_g
        idx = int(np.argmax(np.abs(residual) * usable))
        gain = float(clamp(residual[idx], min_gain, max_gain))
        if abs(gain) < 0.35:
            break
        fc = float(grid[idx])
        # Estimate Q from the half-gain width around the peak.
        half = abs(gain) / 2.0
        left = idx
        while left > 0 and np.sign(residual[left]) == np.sign(gain) and abs(residual[left]) >= half:
            left -= 1
        right = idx
        while right < len(residual) - 1 and np.sign(residual[right]) == np.sign(gain) and abs(residual[right]) >= half:
            right += 1
        bw_oct = max(0.05, math.log2(grid[min(len(grid) - 1, max(right, idx + 1))] / grid[max(0, min(left, idx - 1))]))
        q = clamp(1.0 / bw_oct, 0.3, 8.0)
        band = {"type": 22, "fc": round(fc, 2), "gain_db": round(gain, 2),
                "q": round(q, 2), "ripple": 1.0,
                "coefs": [1.0, 0.0, 0.0, 0.0, 0.0]}
        if limits:
            # Narrow the band, then turn it down, until the whole EQ fits.
            while True:
                band_db = 20.0 * np.log10(np.maximum(np.abs(_band_response(band, wide, fs)), 1e-9))
                total = wide_db + band_db
                moved = np.abs(band_db) > 0.01
                if np.all((total <= most + 1e-6) & (total >= least - 1e-6) | ~moved):
                    break
                if band["q"] < 8.0:
                    band["q"] = round(min(8.0, band["q"] * 1.3), 2)
                else:
                    band["gain_db"] = round(band["gain_db"] * 0.8, 2)
                    if abs(band["gain_db"]) < 0.35:
                        break
            if abs(band["gain_db"]) < 0.35:
                usable[idx] = False
                continue
            wide_db = total
        h = _band_response(band, grid, fs)
        current_g += 20.0 * np.log10(np.maximum(np.abs(h), 1e-9))
        bands.append(band)
    return bands


def suggest_eq(freq, mag_db, options, sample_rate):
    """EQ towards the target, only between the correction limits. Returns bands and target.

    Two of the 15 bands stay free for the quiet-listening bass lift.
    """
    low, high = float(options.get("min_hz", 350)), float(options.get("max_hz", 16000))
    if not 20 <= low < high <= 20000:
        raise ValueError("The correction range must run from low to high, within 20 Hz to 20 kHz.")
    freq, mag_db = np.asarray(freq, dtype=float), np.asarray(mag_db, dtype=float)
    target = target_response(freq, mag_db, options.get("target_points"), float(options.get("tilt_db_per_oct", 0)))
    chosen = (freq >= low) & (freq <= high)
    if chosen.sum() < 4:
        raise ValueError("The measurement has too few points inside the correction range.")
    bands = fit_peq_to_curve(freq[chosen], mag_db[chosen], target[chosen], 13, sample_rate,
                             -float(options.get("max_cut_db", 12)), float(options.get("max_boost_db", 6)),
                             limits=(low, high))
    return bands, target


def decode_wav_base64(data_b64):
    raw = base64.b64decode(data_b64)
    with wave.open(io.BytesIO(raw), "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        frames = w.readframes(w.getnframes())
    if width == 2:
        samples = np.frombuffer(frames, dtype="<i2").astype(float) / 32768.0
    elif width == 4:
        samples = np.frombuffer(frames, dtype="<i4").astype(float) / 2147483648.0
    elif width == 1:
        samples = (np.frombuffer(frames, dtype=np.uint8).astype(float) - 128.0) / 128.0
    else:
        raise ValueError("Unsupported WAV sample width.")
    if channels > 1:
        samples = samples.reshape(-1, channels)
    return samples, rate


def parse_measurement_csv(text):
    freq, mag, phase = [], [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[;,\s]+", line)
        if len(parts) < 2:
            continue
        try:
            f = float(parts[0])
            m = float(parts[1])
            p = float(parts[2]) if len(parts) > 2 else 0.0
        except ValueError:
            continue
        if f > 0:
            freq.append(f); mag.append(m); phase.append(p)
    if len(freq) < 4:
        raise ValueError("CSV needs at least four frequency, magnitude rows.")
    return np.array(freq), np.array(mag), np.array(phase)


def analyze_measurement(preset, filename, data_b64, options):
    name = (filename or "").lower()
    if name.endswith(".csv") or (not name.endswith(".wav") and not data_b64.startswith("UklGR")):
        import base64 as _b64
        text = _b64.b64decode(data_b64).decode("utf-8", errors="replace")
        freq, mag, phase = parse_measurement_csv(text)
        design_rate = int(options.get("design_rate", preset.get("fir_rate", DSP_RATE)))
        min_hz = float(options.get("min_hz", 350))
        max_hz = float(options.get("max_hz", 16000))
        # Build a synthetic impulse from magnitude/phase so the same FIR
        # design and PEQ fitting code works for REW CSV exports too.
        sim_rate = design_rate * 2
        n = 8192
        fgrid = np.fft.rfftfreq(n, 1.0 / sim_rate)
        m = np.interp(np.log(np.maximum(fgrid, 1.0)), np.log(freq), mag)
        ph = np.degrees(np.interp(np.log(np.maximum(fgrid, 1.0)), np.log(freq), np.unwrap(np.radians(phase))))
        H = 10.0 ** (m / 20.0) * np.exp(1j * np.radians(ph))
        H[0] = 1.0
        impulse = np.roll(np.fft.irfft(H, n), n // 2)
        fir_fit = fir_from_measurement(
            impulse, sim_rate, design_rate=design_rate,
            taps=int(options.get("taps", 128)), min_hz=min_hz, max_hz=max_hz,
            gate_ms=float(options.get("gate_ms", 10)),
            max_boost_db=float(options.get("max_boost_db", 6)),
            max_cut_db=float(options.get("max_cut_db", 12)),
            smoothing_oct=float(options.get("smoothing_oct", 1 / 6)),
            center_tap=int(options.get("center_tap", 32)),
            tilt_db_per_oct=float(options.get("tilt_db_per_oct", 0)),
            window=options.get("window", "hann"),
            target_points=options.get("target_points"))
        fit, _ = suggest_eq(freq, mag, options, int(preset.get("sample_rate", DSP_RATE)))
        return {"fir": fir_fit["fir"], "peak": fir_fit["peak"],
                "peak_tap": fir_fit["peak_tap"], "bands": fit}
    samples, rate = decode_wav_base64(data_b64)
    fit = fir_from_measurement(
        samples, rate,
        design_rate=int(options.get("design_rate", preset.get("fir_rate", DSP_RATE))),
        taps=int(options.get("taps", 128)),
        min_hz=float(options.get("min_hz", 350)),
        max_hz=float(options.get("max_hz", 16000)),
        gate_ms=float(options.get("gate_ms", 10)),
        max_boost_db=float(options.get("max_boost_db", 6)),
        max_cut_db=float(options.get("max_cut_db", 12)),
        smoothing_oct=float(options.get("smoothing_oct", 1 / 6)),
        center_tap=int(options.get("center_tap", 32)),
        tilt_db_per_oct=float(options.get("tilt_db_per_oct", 0)),
        window=options.get("window", "hann"),
        target_points=options.get("target_points"),
    )
    # Also suggest PEQ bands from the measurement's magnitude response.
    x = np.asarray(samples, dtype=float)
    if x.ndim > 1:
        x = x[:, 0]
    n = 16384
    H = np.fft.rfft(x, n)
    f = np.fft.rfftfreq(n, 1.0 / rate)
    sel = (f >= 20.0) & (f <= min(rate * 0.45, 20000.0))
    mag_db = 20.0 * np.log10(np.maximum(np.abs(H[sel]), 1e-9))
    bands, _ = suggest_eq(f[sel], mag_db, options, int(preset.get("sample_rate", DSP_RATE)))
    return {"fir": fit["fir"], "peak": fit["peak"], "peak_tap": fit["peak_tap"],
            "bands": bands}


def normalize_preset(data):
    base = default_preset(data.get("name", "FS2105"))
    def merge(dst, src):
        for key, val in (src or {}).items():
            if isinstance(val, dict) and isinstance(dst.get(key), dict) and key not in ("bands",):
                merge(dst[key], val)
            else:
                dst[key] = val
    merge(base, data)
    # Ensure list lengths and band defaults.
    for side in ("left", "right"):
        bands = base["equalizer"][side].get("bands", [])
        while len(bands) < 15:
            bands.append(default_eq_band(len(bands)))
        base["equalizer"][side]["bands"] = bands[:15]
        fir = base["fir"].get(side, [])
        if len(fir) != 128:
            fir = (list(fir) + [0.0] * 128)[:128]
        base["fir"][side] = [float(x) for x in fir]
    woo_bands = base["woofer"].get("bands", [])
    while len(woo_bands) < 5:
        woo_bands.append(default_eq_band(len(woo_bands)))
    base["woofer"]["bands"] = woo_bands[:5]
    while len(base["mbdrc"].get("bands", [])) < 6:
        base["mbdrc"]["bands"].append(default_drc(len(base["mbdrc"].get("bands", []))))
    base["mbdrc"]["bands"] = base["mbdrc"]["bands"][:6]
    while len(base["postprocessor"].get("bands", [])) < 2:
        base["postprocessor"]["bands"].append(default_drc(len(base["postprocessor"].get("bands", []))))
    base["postprocessor"]["bands"] = base["postprocessor"]["bands"][:2]
    for key in ("fir_left", "fir_right"):
        vals = base["postprocessor"].get(key, [])
        base["postprocessor"][key] = ([float(x) for x in vals] + [0.0] * 7)[:7]
    return base


if __name__ == "__main__":
    import argparse
    from pathlib import Path as _Path

    def load_cli_preset(args):
        if getattr(args, "preset", None):
            import presets
            return normalize_preset(presets.resolve_preset(args.preset))
        if getattr(args, "xml", None):
            return normalize_preset(preset_from_xml(args.xml))
        if getattr(args, "preset_json", None):
            return normalize_preset(json.loads(_Path(args.preset_json).read_text(encoding="utf-8")))
        raise SystemExit("Give --preset NAME, --xml FILE.xml or a preset JSON file.")

    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="cmd", required=True)
    exp = sub.add_parser("export", help="Export a preset as .cfg and .acd")
    exp.add_argument("preset_json", nargs="?")
    exp.add_argument("--preset")
    exp.add_argument("--xml")
    exp.add_argument("--out", default="out", help="Output directory")
    exp.add_argument("--cfg", help="Explicit .cfg output path")
    exp.add_argument("--acd", help="Explicit .acd output path")
    app = sub.add_parser("apply", help="Send a preset to an amplifier over UDP 19998")
    app.add_argument("preset_json", nargs="?")
    app.add_argument("--preset")
    app.add_argument("--xml")
    app.add_argument("--ip", required=True)
    fl = sub.add_parser("flash", help="Write a preset to the amplifier's saved flash over UDP 9002")
    fl.add_argument("preset_json", nargs="?")
    fl.add_argument("--preset")
    fl.add_argument("--xml")
    fl.add_argument("--ip", required=True)
    er = sub.add_parser("erase", help="Erase the amplifier's saved FS2105 flash over UDP 9002")
    er.add_argument("--ip", required=True)
    rf = sub.add_parser("read-flash", help="Reboot the amp and read its saved flash config")
    rf.add_argument("--ip", required=True)
    rf.add_argument("--out", help="Write the read .cfg and .acd into this directory")
    rb = sub.add_parser("readback", help="Read live DSP RAM and compare with a preset")
    rb.add_argument("preset_json", nargs="?")
    rb.add_argument("--preset")
    rb.add_argument("--xml")
    rb.add_argument("--ip", required=True)
    rb.add_argument("--out", help="Write live RAM values as JSON")
    args = cli.parse_args()

    if args.cmd == "erase":
        print(json.dumps(erase_flash(args.ip)))
        raise SystemExit(0)
    if args.cmd == "read-flash":
        result = read_flash(args.ip)
        if args.out:
            out_dir = _Path(args.out)
            out_dir.mkdir(parents=True, exist_ok=True)
            cfg_path = out_dir / "fs2105-flash.cfg"
            acd_path = out_dir / "fs2105-flash.acd"
            cfg_path.write_text(result["cfg"], encoding="utf-8")
            acd_path.write_bytes(result["acd"])
            print("read flash from %s: %d records; wrote %s and %s (%d byte acd)" % (
                args.ip, result["records"], cfg_path, acd_path, len(result["acd"])))
        else:
            print(result["cfg"], end="")
        raise SystemExit(0)

    preset = load_cli_preset(args)
    acd, cfg = build_acd(preset)
    if args.cmd == "export":
        out_dir = _Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in preset.get("name", "fs2105")).strip("_") or "fs2105"
        cfg_path = _Path(args.cfg) if args.cfg else out_dir / (stem + ".cfg")
        acd_path = _Path(args.acd) if args.acd else out_dir / (stem + ".acd")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        acd_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(cfg, encoding="utf-8")
        acd_path.write_bytes(acd)
        print("wrote", cfg_path, "and", acd_path, "(%d byte acd)" % len(acd))
    elif args.cmd == "apply":
        from dsp_apply import apply_verified
        print(json.dumps(apply_verified(args.ip, preset)))
    elif args.cmd == "flash":
        print(json.dumps(flash_acd(args.ip, acd)))
    elif args.cmd == "readback":
        live = read_rams(args.ip)
        report = compare_rams(preset, live)
        print("match %d/%d words (%d mismatches)" % (report["matches"], report["words"], report["mismatches"]))
        for name in ("left", "right", "woofer"):
            block = report["blocks"][name]
            print("%s: %d/%d match" % (name, block["total"] - block["mismatches"], block["total"]))
            for diff in block["diffs"][:20]:
                have = "missing" if diff["live"] is None else "0x%07x" % diff["live"]
                print("  [%d] expected 0x%07x live %s" % (diff["index"], diff["expected"], have))
        if args.out:
            _Path(args.out).write_text(json.dumps(live, indent=2), encoding="utf-8")
            print("wrote", args.out)
