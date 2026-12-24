"""Daslight 5 effect generators (FX racks) – catalog and building blocks.

Everything here was learned from the real Daslight 5 (5.0.6) (2026-11-11, test show "FX Testlabor" on the desktop):
effects created in the UI, saved, and the file read back; valid effect IDs determined by load tests
(an invalid ID makes Daslight CRASH on load – so only write IDs from this catalog).

Rack structure in the .dvc:
  <RACK EXPAND_RACK TYPE=<rack>>
    <EFFECT TYPE=<effect_type> ID=<effect> DURATION=5000>
      <PARAMS NB> <PARAM TYPE=<ptype> ID=<pid> VAL/> ... </PARAMS>
    </EFFECT>
    [<PRESETS> <PRESET SSLFIXTURE SSLCHANNEL SSLPRESET MIN MAX> <BEAMS>…</BEAMS></PRESET> </PRESETS>]  ("Features")
    [<MAPPING NAME="Rectangle" … X Y SX SY ANGLE/>]                                       (mapping racks only)
    <BEAMS NB> <BEAM FIXTURE BEAMID IDSELECTION/> … </BEAMS>
  </RACK>

PARAM TYPE: 0 = integer, 1 = decimal, 2 = switch (0/1), 4 = color list (COLORS), 5 = points (POINTS),
6 = choice (Transform: 0 None, 1 Vertical symmetry).
Colors in COLORS: "R/G/B/0/0/0/0/0/1/1/1/1/0/0/0/0/0/1" (R,G,B 0..1).

Time base: DURATION is always 5000 ms (that is how Daslight saves every effect); the tempo is controlled via
"rate" (Curve FX: waves per cycle) and the scene attribute SPEED (0.5 = normal, higher = faster).
"""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from typing import Any

# --------------------------------------------------------------------------- Generators
# key: (rack TYPE, EFFECT TYPE, description)
GENERATORS = {
    "color":       (2, 2, "COLOR FX – pixel color effects across the beams (order = selection order)"),
    "chaser":      (3, 6, "CHASER FX – chaser: n pixels on, runs across the beams; drives the features"),
    "move":        (4, 4, "MOVE FX – pan/tilt paths for moving heads"),
    "color_map":   (5, 3, "COLOR MAPPINGS – color effect across the 2D positions (rectangle in the 2D plan)"),
    "mapping":     (6, 8, "MAPPINGS – value effect across the 2D positions, drives features"),
    "value":       (7, 7, "VALUE FX – pixel effects as brightness/value gradient, drives features"),
    "curve":       (8, 5, "CURVE FX – waveform (sine, ramp, strobe …) on features, phasing across beams"),
}

_PAL = ("palette", 1, 4, None)          # colors/values
_GRAY = ("grayscale", 2, 2, 0)
_TRANS = ("transform", 3, 6, 0)
_ROT = ("rotation", 4, 0, 0)

# Effect-specific parameters of the pixel effects (same for Color FX / Value FX / Mappings).
# (name, PARAM ID, PARAM TYPE, default)
PIXEL_PARAMS: dict[str, list[tuple]] = {
    "burst":        [("color_width", 10, 0, 50), ("gradient", 11, 1, 1.0)],
    "knight_rider": [("size", 10, 0, 1), ("one_way", 11, 2, 0), ("fading", 12, 2, 1), ("go_outside", 13, 2, 0),
                     ("gradient", 14, 0, 50)],
    "perlin":       [("octaves", 10, 0, 4), ("zoom", 11, 0, 75), ("direction", 12, 0, 2), ("speed", 13, 0, 1),
                     ("amplitude", 14, 0, 70)],
    "plasma":       [("size_x", 10, 0, 1), ("param_size_x", 11, 0, 2), ("size_y", 12, 0, 1), ("param_size_y", 13, 0, 2),
                     ("speed_x", 14, 0, -1), ("param_speed_x", 15, 0, 2), ("speed_y", 16, 0, 1),
                     ("param_speed_y", 17, 0, -1)],
    "rainbow":      [("color_width", 10, 1, 0.0), ("angle", 11, 0, 0), ("gradient", 12, 1, 1.0)],
    "random_fill":  [("point_width", 10, 0, 1)],
    "sparkle":      [("number", 10, 0, 5), ("lifespan", 11, 1, 0.0), ("width", 12, 0, 1)],
    "sweep":        [("direction_change", 10, 2, 0)],
}

# Effect IDs per generator (verified by load test against Daslight 5.0.6 – other IDs crash Daslight)
COLOR_IDS = {"burst": 121, "knight_rider": 127, "perlin": 128, "plasma": 129, "rainbow": 130,
             "random_fill": 131, "sparkle": 133, "sweep": 134}
# Value FX: valid 621–628 in the order of the Daslight list (621 = Rainbow verified)
VALUE_IDS = {"rainbow": 621, "burst": 622, "plasma": 623, "knight_rider": 624, "sweep": 625, "sparkle": 626,
             "random_fill": 627, "perlin": 628}
CURVE_IDS = {"inverse_ramp": 3, "pulse": 4, "ramp": 5, "random": 6, "sinus": 7, "sinus3": 8, "square": 9,
             "strobe": 10, "tangent": 11, "triangle": 12, "custom": 13}
CHASER_IDS = {"chaser1": 321, "chaser2": 322, "chaser3": 323, "chaser4": 324, "chaser_random": 325}
MOVE_IDS = {"circle": 221, "curve": 222, "line": 223, "polygon": 224}
MAPPING_IDS = {"rainbow": 521}
COLOR_MAP_IDS = {"rainbow": 36}

CURVE_PARAMS = [("rate", 1, 0, 2), ("size", 2, 1, 1.0), ("phase", 3, 1, 0.0), ("offset", 4, 1, 0.0),
                ("phasing", 5, 1, 0.0)]
CHASER_PARAMS = [("one_way", 10, 2, 1), ("fading", 11, 2, 0), ("pixels_on", 12, 0, 1)]
# Chaser #2 only has "Fading" (ID 10), Random has its own parameters (saved from Daslight, 2026-11-11).
# Caution: wrong parameter IDs (e.g. #1 parameters on #2) make Daslight crash on load.
CHASER_EFFECT_PARAMS = {
    "chaser2": [("fading", 10, 2, 1)],
    "chaser_random": [("fading", 11, 2, 0), ("pixels_on", 12, 0, 1), ("flash", 13, 1, 100.0),
                      ("random_sequence", 14, 0, 0), ("cycles", 15, 0, 1)],
}

# Generic features (PRESET SSLFIXTURE="" SSLCHANNEL="-1" SSLPRESET=<code>) – apply to every fixture
# that has the attribute. Codes learned from Daslight.
# (Daslight UI "Live Edit" → FX button on the GENERIC features, saved and read back 2026-11-11)
GENERIC_FEATURES = {"dimmer": 4, "intensity": 4, "pan": 63, "tilt": 64, "red": 65, "green": 66, "blue": 67,
                    "hue": 72, "saturation": 73}
# Default range per generic feature (Daslight creates Hue/Sat with MIN -1)
GENERIC_RANGE = {72: (-1.0, 1.0), 73: (-1.0, 1.0)}


def _color_val(rgb: tuple[float, float, float]) -> str:
    r, g, b = rgb
    return f"{r:.6g}/{g:.6g}/{b:.6g}/0/0/0/0/0/1/1/1/1/0/0/0/0/0/1"


def _fmt(v: Any, ptype: int) -> str:
    if ptype == 0:
        return str(int(round(float(v))))
    if ptype == 2:
        return "1" if (v is True or (not isinstance(v, bool) and float(v) != 0)) else "0"
    if ptype == 6:
        if isinstance(v, str):
            return {"none": "0", "vertical": "1", "vertical_symmetry": "1", "symmetry": "1"}.get(v.lower(), "0")
        return str(int(v))
    return f"{float(v):.6g}"


def add_param(params: ET.Element, pid: int, ptype: int, value: Any) -> ET.Element:
    if ptype == 4:
        p = ET.SubElement(params, "PARAM", {"TYPE": "4", "ID": str(pid)})
        cols = ET.SubElement(p, "COLORS", {"NB": str(len(value))})
        for c in value:
            ET.SubElement(cols, "COLOR", {"VAL": _color_val(c)})
        return p
    if ptype == 5:
        p = ET.SubElement(params, "PARAM", {"TYPE": "5", "ID": str(pid)})
        pts = ET.SubElement(p, "POINTS", {"NB": str(len(value))})
        for x, y in value:
            ET.SubElement(pts, "POINT", {"X": f"{min(max(float(x), 0), 1):.6g}", "Y": f"{min(max(float(y), 0), 1):.6g}"})
        return p
    return ET.SubElement(params, "PARAM", {"TYPE": str(ptype), "ID": str(pid), "VAL": _fmt(value, ptype)})


GEN_ALIASES = {
    "color": "color", "colour": "color", "farbe": "color", "color_fx": "color", "pixel": "color",
    "value": "value", "wert": "value", "value_fx": "value", "dimmer_pixel": "value",
    "curve": "curve", "kurve": "curve", "curve_fx": "curve", "welle": "curve",
    "chaser": "chaser", "lauflicht": "chaser", "chaser_fx": "chaser", "chase": "chaser",
    "move": "move", "bewegung": "move", "move_fx": "move", "position": "move",
    "mapping": "mapping", "mappings": "mapping", "color_map": "color_map", "color_mapping": "color_map",
    "color_mappings": "color_map", "farb_mapping": "color_map",
}


def ids_for(gen: str) -> dict[str, int]:
    return {"color": COLOR_IDS, "value": VALUE_IDS, "curve": CURVE_IDS, "chaser": CHASER_IDS, "move": MOVE_IDS,
            "mapping": MAPPING_IDS, "color_map": COLOR_MAP_IDS}[gen]


def norm_key(s: str) -> str:
    return str(s).strip().lower().replace(" ", "_").replace("-", "_").replace("#", "")


def effect_name(rack_type: str | int, effect_id: str | int) -> str:
    rt, eid = int(rack_type), int(effect_id)
    for g, (r, _e, _d) in GENERATORS.items():
        if r == rt:
            for n, i in ids_for(g).items():
                if i == eid:
                    return f"{g}:{n}"
            return f"{g}:id{eid}"
    return f"rack{rt}:id{eid}"


def param_schema(gen: str, effect: str) -> list[tuple]:
    """(name, PARAM ID, PARAM TYPE, default) – without palette/points."""
    if gen in ("color", "color_map"):
        base = [_GRAY, _TRANS] + ([_ROT] if gen == "color_map" else [])
        return base + PIXEL_PARAMS.get(effect, [])
    if gen in ("value", "mapping"):
        return [_TRANS] + ([_ROT] if gen == "mapping" else []) + PIXEL_PARAMS.get(effect, [])
    if gen == "curve":
        return [("phasing", 2, 1, 0.0)] if effect == "custom" else CURVE_PARAMS
    if gen == "chaser":
        return CHASER_EFFECT_PARAMS.get(effect, CHASER_PARAMS)
    if gen == "move":
        return [("phasing", 2, 1, 0.0), ("symmetry", 3, 2, 0)]   # ID 3 is called "Symmetry" in Daslight
    return []


def new_mapping_rect(x=-30, y=-60, sx=1060, sy=590, angle=0) -> dict:
    return {"NAME": "Rectangle", "DASUID": str(uuid.uuid4()), "TYPE": "0", "X": str(int(x)), "Y": str(int(y)),
            "SX": str(int(sx)), "SY": str(int(sy)), "ANGLE": str(int(angle)), "LOCKED": "0"}
