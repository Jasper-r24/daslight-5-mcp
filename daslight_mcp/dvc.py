"""Lesen und Schreiben von Daslight-5-Projektdateien (.dvc).

Aufbau einer .dvc-Datei (reverse engineered, Daslight 5, VERSIONFILE=2):

  <DLMFILE TYPE="Daslight" VERSION="5" ...>
    <CONFIGURATION .../>
    <PATCHS DATA="..."/>        Patch: Qt-qCompress (4 Byte BE-Länge + zlib), base64.
                                Enthält <PATCH><FIXTURES><SSLLIBRARY .../> <FIXTURE .../>...
    <FIXTUREGROUPS>             Gruppen mit Fixture-UIDs
    <SCENES>
      <BANK NAME NBSCENE>       Szenen-Bänke ("Spalten" im Live-Fenster)
        <SCENE ...>
          <FIXTUREDATAS NB>     statische Werte je Fixture (siehe FixtureData)
          <RACKS>               Effekte (RACK TYPE 1/2/4/5/8) oder Steps (RACK TYPE 9)
    <SHORTCUTS>                 Mappings: TYPE 0=Tastatur 1=MIDI 2=Touch 3=OSC 5=Interface-Taste
    <TOUCH>, <DEVICES> ...

FIXTUREDATA DATA = base64(zlib, Sync-Flush) von:
  uint16 N, int16[N] DMX-Werte (-1 = Kanal nicht in der Szene),
  uint32 Beams, pro Beam 13 x float16 Attribute + 1 Byte Flag.
  Attribut-Index: 0 R, 1 G, 2 B, 5 Weiß, 8 Farbe gesetzt, 9 Pan, 10 Tilt, 11 Dimmer (-1 = leer).
  Die Attribute sind ein Cache (2D-Ansicht / virtueller Dimmer) und werden hier aus den DMX-Werten berechnet.
"""
from __future__ import annotations

import base64
import copy
import datetime as _dt
import re
import shutil
import struct
import uuid
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Kanaltypen (SSLCHANNELTYPE) – aus der Daslight-Bibliothek abgeleitet
# ---------------------------------------------------------------------------
CHANNEL_TYPES = {
    0: "generic", 1: "pan", 2: "tilt", 5: "color_wheel", 7: "dimmer", 8: "gobo",
    9: "gobo_rotation", 14: "zoom", 15: "shutter", 16: "focus", 17: "frost", 18: "speed",
    19: "prism", 20: "prism_rotation", 23: "cct", 24: "smoke", 25: "red", 26: "green",
    27: "blue", 31: "white", 37: "macro", 43: "warm_white", 44: "cold_white",
    45: "amber", 46: "uv",
}
# Alias -> Kanaltyp (für bequeme Werte-Angaben)
TYPE_ALIASES = {
    "dimmer": 7, "dim": 7, "intensity": 7, "red": 25, "r": 25, "rot": 25, "green": 26, "g": 26,
    "grün": 26, "gruen": 26, "blue": 27, "b": 27, "blau": 27, "white": 31, "w": 31, "weiß": 31,
    "weiss": 31, "amber": 45, "uv": 46, "pan": 1, "tilt": 2, "zoom": 14, "focus": 16,
    "fokus": 16, "shutter": 15, "strobe": 15, "colorwheel": 5, "color_wheel": 5, "farbrad": 5,
    "gobo": 8, "goborotation": 9, "gobo_rotation": 9, "prism": 19, "frost": 17, "speed": 18,
    "warmwhite": 43, "warm_white": 43, "coldwhite": 44, "cold_white": 44, "cct": 23,
    "smoke": 24, "nebel": 24, "macro": 37,
}
FADE_TYPES = {1, 2, 9, 14, 16, 20, 25, 26, 27, 31, 43, 44, 45, 46}  # FLAG 0x80
TIME_UNITS = 25  # Zeiten (Fade, Step-Wait) werden in 1/25 s gespeichert
SHORTCUT_TYPES = {0: "keyboard", 1: "midi", 2: "touch", 3: "osc", 5: "interface"}
ACTION_SCENE = "107"

_SCENE_DEFAULTS = {
    "ENABLE": "1", "VISIBLE": "1", "LOOP_MODE": "0", "LOOP": "0", "PLAY_DIRECTION": "1",
    "PLAY_MODE": "0", "FLASH": "0", "BOUNCE_MODE": "0", "PLAY_TRIGGER": "0", "PLAY_DIVISION": "8",
    "DIMMER": "1", "D_FEATURE": "1", "SPEED": "0.5", "PHASE": "0", "SIZE": "1", "PHASE_IN": "0",
    "PHASE_OUT": "0", "AUTO_RELEASE_END": "1", "JUMP_MODE": "-1", "RELEASE_MODE": "2",
    "RELEASE_PROTECT_MODE": "0", "FADE_IN": "0", "FADE_OUT": "0", "ATTRIBUTEVALUE_MODE": "0",
    "LTPPRIORITY": "2", "PAUSE": "0", "SAIMAGEPATH": "",
}
BANK_COLORS = ["#ffffcf08", "#fff69031", "#ffed1552", "#ff1f8fff", "#ff2fd36b", "#ffb04cff",
               "#ff00d6d6", "#ffff5ec4"]


class DvcError(Exception):
    pass


def _zinflate(data: bytes) -> bytes:
    return zlib.decompressobj().decompress(data)


def _zdeflate_sync(data: bytes) -> bytes:
    c = zlib.compressobj()
    return c.compress(data) + c.flush(zlib.Z_SYNC_FLUSH)


def new_uid() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Fixture-Typen und -Instanzen
# ---------------------------------------------------------------------------
@dataclass
class Preset:
    name: str
    start: int
    end: int
    default: int
    color: int | None = None  # 0xBBGGRR

    def as_dict(self) -> dict:
        d = {"name": self.name, "dmx": f"{self.start}-{self.end}", "default": self.default}
        if self.color is not None:
            d["color"] = rgb_hex(self.color)
        return d


@dataclass
class Channel:
    index: int
    name: str
    type: int
    beams: list[int]          # leer = gilt für alle Beams
    presets: list[Preset]
    flag: int = 0

    @property
    def type_name(self) -> str:
        return CHANNEL_TYPES.get(self.type, f"type{self.type}")

    def preset_by_name(self, name: str) -> Preset | None:
        n = name.strip().lower()
        for p in self.presets:
            if p.name.lower() == n:
                return p
        for p in self.presets:
            if n in p.name.lower():
                return p
        return None


def rgb_hex(c: int) -> str:
    r, g, b = c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF
    return f"#{r:02x}{g:02x}{b:02x}"


def parse_color(s: str) -> tuple[int, int, int]:
    named = {
        "rot": "#ff0000", "red": "#ff0000", "grün": "#00ff00", "gruen": "#00ff00",
        "green": "#00ff00", "blau": "#0000ff", "blue": "#0000ff", "weiß": "#ffffff",
        "weiss": "#ffffff", "white": "#ffffff", "gelb": "#ffff00", "yellow": "#ffff00",
        "orange": "#ff8000", "lila": "#8000ff", "purple": "#8000ff", "violett": "#8000ff",
        "pink": "#ff00c0", "magenta": "#ff00ff", "cyan": "#00ffff", "türkis": "#00ffc0",
        "warmweiß": "#ffc080", "warmweiss": "#ffc080", "schwarz": "#000000", "black": "#000000",
    }
    s = named.get(s.strip().lower(), s.strip())
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", s)
    if not m:
        raise DvcError(f"Unbekannte Farbe '{s}' (erwartet #RRGGBB oder Name wie rot/blau/orange)")
    v = int(m.group(1), 16)
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


@dataclass
class FixtureType:
    library_name: str            # z.B. "Eurolite/LED THA-250F COB Theater Spot.ssl2"
    uid: str                     # SSLFIXUID
    channels: list[Channel]
    n_beams: int
    element: ET.Element          # <SSLLIBRARY>

    @property
    def n_channels(self) -> int:
        return len(self.channels)

    def channels_of_type(self, t: int) -> list[Channel]:
        return [c for c in self.channels if c.type == t]

    def beam_channels(self, beam: int) -> list[Channel]:
        return [c for c in self.channels if not c.beams or beam in c.beams]


def _parse_fixture_type(lib: ET.Element) -> FixtureType:
    mode = lib.find(".//SSLMODE")
    chans: list[Channel] = []
    if mode is not None:
        for i, c in enumerate(mode.findall("SSLCHANNEL")):
            presets = []
            for p in c.findall("SSLPRESETS/SSLPRESET"):
                col = p.get("SSLPRESETCOLOR")
                presets.append(Preset(
                    p.get("SSLPRESETNAME", ""), int(p.get("SSLPRESETDMXSTART", "0")),
                    int(p.get("SSLPRESETDMXEND", "255")), int(p.get("SSLPRESETDMXDEFAULT", "0")),
                    int(col) if col not in (None, "") and p.get("SSLPRESETTYPE") == "1" else None))
            beams = [int(b.get("SSLBEAMINDEX")) for b in c.findall("SSLBEAMS/SSLBEAM")]
            chans.append(Channel(i, c.get("SSLCHANNELNAME", f"Ch{i+1}"),
                                 int(c.get("SSLCHANNELTYPE", "0")), beams, presets))
    nb = lib.find("SSLPROPERTIES/SSLBEAMS")
    n_beams = int(nb.get("SSLNBBEAM", "1")) if nb is not None else 1
    return FixtureType(lib.get("SSLNAME", "?"), lib.get("SSLFIXUID", ""), chans, max(n_beams, 1), lib)


@dataclass
class Fixture:
    uid: str
    name: str
    address: int        # 1-basiert
    universe: int       # 1-basiert
    ftype: FixtureType
    element: ET.Element
    number: int = 0     # laufende Nummer (sortiert nach Universum/Adresse), 1-basiert

    @property
    def ref(self) -> str:
        return f"#{self.number}"

    def as_dict(self) -> dict:
        return {
            "nr": self.number, "uid": self.uid, "name": self.name,
            "universe": self.universe, "address": self.address,
            "address_end": self.address + self.ftype.n_channels - 1,
            "type": self.ftype.library_name,
            "channels": [c.name for c in self.ftype.channels],
        }


# ---------------------------------------------------------------------------
# FIXTUREDATA-Codec
# ---------------------------------------------------------------------------
def decode_fixture_data(data_b64: str) -> list[int]:
    raw = _zinflate(base64.b64decode(data_b64))
    n = struct.unpack(">H", raw[:2])[0]
    return list(struct.unpack(f">{n}h", raw[2:2 + 2 * n]))


def _norm16(vals: list[int]) -> float | None:
    vals = [v for v in vals if 0 <= v <= 255]
    if not vals:
        return None
    if len(vals) >= 2:
        return (vals[0] * 256 + vals[1]) / 65535.0
    return vals[0] / 255.0


def encode_fixture_data(ftype: FixtureType, values: list[int]) -> str:
    n = ftype.n_channels
    if len(values) != n:
        raise DvcError(f"{ftype.library_name}: {len(values)} Werte statt {n}")
    out = struct.pack(">H", n) + struct.pack(f">{n}h", *values)
    out += struct.pack(">I", ftype.n_beams)
    has_dimmer_channel = bool(ftype.channels_of_type(7))
    for beam in range(ftype.n_beams):
        attrs = [-1.0] * 13
        by_type: dict[int, list[int]] = {}
        for c in ftype.beam_channels(beam):
            v = values[c.index]
            if v != -1:
                by_type.setdefault(c.type, []).append(v)
        colour_set = False
        for t, idx in ((25, 0), (26, 1), (27, 2), (43, 3), (44, 4), (31, 5)):
            if t in by_type:
                attrs[idx] = by_type[t][0] / 255.0
                colour_set = True
        if 5 in by_type and not colour_set:
            wheel = ftype.channels_of_type(5)[0]
            v = by_type[5][0]
            for p in wheel.presets:
                if p.start <= v <= p.end and p.color is not None:
                    attrs[0] = (p.color & 0xFF) / 255.0
                    attrs[1] = ((p.color >> 8) & 0xFF) / 255.0
                    attrs[2] = ((p.color >> 16) & 0xFF) / 255.0
                    colour_set = True
                    break
        if colour_set:
            attrs[8] = 1.0
        if 1 in by_type and len(by_type[1]) >= 2:
            attrs[9] = _norm16(by_type[1])
        if 2 in by_type and len(by_type[2]) >= 2:
            attrs[10] = _norm16(by_type[2])
        if 7 in by_type:
            attrs[11] = _norm16(by_type[7])
        elif not has_dimmer_channel and colour_set:
            attrs[11] = max(by_type.get(t, [0])[0] for t in (25, 26, 27, 31)) / 255.0
        flag = 0  # UI-Zustand, von Daslight selbst nicht konsistent gesetzt
        attrs = [-1.0 if a is None else float(a) for a in attrs]
        out += struct.pack(">13e", *attrs) + bytes([flag])
    return base64.b64encode(_zdeflate_sync(out)).decode()


def _flags_for(ftype: FixtureType) -> tuple[str, str]:
    outmode = bytes(ftype.n_channels)
    flags = bytes(0xC0 if c.type == 7 else 0x80 if c.type in FADE_TYPES else 0 for c in ftype.channels)
    return _zdeflate_sync(outmode).hex(), _zdeflate_sync(flags).hex()


# ---------------------------------------------------------------------------
# Projekt
# ---------------------------------------------------------------------------
class Project:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if not self.path.exists():
            raise DvcError(f"Datei nicht gefunden: {self.path}")
        text = self.path.read_text(encoding="utf-8")
        self._leading = text[: len(text) - len(text.lstrip())]
        self.root = ET.fromstring(text.strip())
        if self.root.tag != "DLMFILE":
            raise DvcError("Keine Daslight-Projektdatei (DLMFILE fehlt)")
        self._patch_dirty = False
        self._load_patch()

    # ---------------- Patch ----------------
    def _load_patch(self) -> None:
        pe = self.root.find("PATCHS")
        self.fixtures: list[Fixture] = []
        self.fixture_types: dict[str, FixtureType] = {}
        if pe is None or not pe.get("DATA"):
            self.patch = ET.Element("PATCH", {"NBFIXTURE": "0"})
            return
        raw = base64.b64decode(pe.get("DATA"))
        self.patch = ET.fromstring(zlib.decompress(raw[4:]).decode("utf-8"))
        for grp in self.patch.findall("FIXTURES"):
            lib = grp.find("SSLLIBRARY")
            if lib is None:
                continue
            ft = _parse_fixture_type(lib)
            self.fixture_types[ft.library_name] = ft
            for f in grp.findall("FIXTURE"):
                self.fixtures.append(Fixture(
                    f.get("DASUID"), f.get("NAME", ""), int(f.get("ADDRESS", "1")),
                    int(f.get("UNIVERS", "1")), ft, f))
        self._number_fixtures()

    def _number_fixtures(self) -> None:
        self.fixtures.sort(key=lambda f: (f.universe, f.address))
        for i, f in enumerate(self.fixtures, 1):
            f.number = i
        self.by_uid = {f.uid: f for f in self.fixtures}

    def _store_patch(self) -> None:
        self.patch.set("NBFIXTURE", str(len(self.fixtures)))
        xml = ET.tostring(self.patch, encoding="unicode").encode("utf-8")
        blob = struct.pack(">I", len(xml)) + zlib.compress(xml)
        pe = self.root.find("PATCHS")
        if pe is None:
            pe = ET.Element("PATCHS")
            self.root.insert(1, pe)
        pe.set("DATA", base64.b64encode(blob).decode())

    # ---------------- Gruppen ----------------
    def groups(self) -> list[ET.Element]:
        g = self.root.find("FIXTUREGROUPS")
        return [] if g is None else g.findall("FIXTUREGROUP")

    def group_members(self, grp: ET.Element) -> list[Fixture]:
        return [self.by_uid[f.get("DASUID")] for f in grp.findall("FIXTURES/FIXTURE")
                if f.get("DASUID") in self.by_uid]

    # ---------------- Fixture-Auflösung ----------------
    def resolve_fixtures(self, ref: str) -> list[Fixture]:
        """Fixture-Referenz auflösen.

        "#3" = Fixture Nr. 3, "#3-6" = Bereich, "1.25"/"@25" = Universum.Adresse,
        UID, Gruppenname, Fixture-Name (alle gleichnamigen), "*"/"alle" = alle.
        """
        r = ref.strip()
        if r.lower() in ("*", "all", "alle"):
            return list(self.fixtures)
        m = re.fullmatch(r"#(\d+)(?:\s*-\s*#?(\d+))?", r)
        if m:
            a = int(m.group(1)); b = int(m.group(2) or a)
            res = [f for f in self.fixtures if a <= f.number <= b]
            if res:
                return res
        m = re.fullmatch(r"@?(?:(\d+)\.)?(\d+)", r)
        if m and (r.startswith("@") or m.group(1)):
            u = int(m.group(1) or 1); a = int(m.group(2))
            res = [f for f in self.fixtures if f.universe == u and f.address == a]
            if res:
                return res
        if r in self.by_uid:
            return [self.by_uid[r]]
        low = r.lower()
        for g in self.groups():
            if g.get("NAME", "").lower() == low:
                return self.group_members(g)
        res = [f for f in self.fixtures if f.name.lower() == low]
        if res:
            return res
        res = [f for f in self.fixtures if low in f.name.lower()]
        if res:
            return res
        raise DvcError(f"Keine Fixture/Gruppe gefunden für '{ref}'. Nutze list_fixtures/list_groups.")

    # ---------------- Bänke & Szenen ----------------
    def scenes_root(self) -> ET.Element:
        s = self.root.find("SCENES")
        if s is None:
            s = ET.SubElement(self.root, "SCENES")
        return s

    def banks(self) -> list[ET.Element]:
        return self.scenes_root().findall("BANK")

    def find_bank(self, ref: str | int) -> ET.Element:
        banks = self.banks()
        if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
            i = int(ref)
            if 1 <= i <= len(banks):
                return banks[i - 1]
        for b in banks:
            if b.get("NAME", "").lower() == str(ref).strip().lower() or b.get("DASUID") == ref:
                return b
        raise DvcError(f"Bank '{ref}' nicht gefunden. Vorhanden: {[b.get('NAME') for b in banks]}")

    def all_scenes(self) -> list[tuple[ET.Element, ET.Element]]:
        return [(b, s) for b in self.banks() for s in b.findall("SCENE")]

    def find_scene(self, ref: str, bank: str | None = None) -> tuple[ET.Element, ET.Element]:
        r = ref.strip()
        cands = self.all_scenes()
        if bank:
            bk = self.find_bank(bank)
            cands = [(b, s) for b, s in cands if b is bk]
        m = re.fullmatch(r"(\d+)\.(\d+)", r)
        if m:
            bk = self.find_bank(int(m.group(1)))
            sc = bk.findall("SCENE")
            i = int(m.group(2))
            if 1 <= i <= len(sc):
                return bk, sc[i - 1]
        for b, s in cands:
            if s.get("DASUID") == r:
                return b, s
        exact = [(b, s) for b, s in cands if s.get("NAME", "").lower() == r.lower()]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise DvcError(f"Szenenname '{ref}' ist mehrdeutig – Bank angeben oder 'Bank.Szene' (z.B. 2.3) nutzen.")
        part = [(b, s) for b, s in cands if r.lower() in s.get("NAME", "").lower()]
        if len(part) == 1:
            return part[0]
        raise DvcError(f"Szene '{ref}' nicht gefunden" + (" (mehrdeutig)" if part else ""))

    def scene_index(self, scene: ET.Element) -> tuple[int, int]:
        for bi, b in enumerate(self.banks()):
            for si, s in enumerate(b.findall("SCENE")):
                if s is scene:
                    return bi, si
        raise DvcError("Szene nicht im Projekt")

    def _fix_bank_counts(self) -> None:
        for b in self.banks():
            b.set("NBSCENE", str(len(b.findall("SCENE"))))
        self._reindex_shortcuts()

    def _reindex_shortcuts(self) -> None:
        """TARGETINDEX = Bank*1000 + Szene für alle Szenen-Aktionen neu berechnen."""
        idx = {}
        for bi, b in enumerate(self.banks()):
            for si, s in enumerate(b.findall("SCENE")):
                idx[s.get("DASUID")] = bi * 1000 + si
        sc = self.root.find("SHORTCUTS")
        if sc is None:
            return
        for short in list(sc.findall("SHORTCUT")):
            act = short.find("ACTION")
            if act is None or act.get("TYPE") != ACTION_SCENE:
                continue
            t = act.get("TARGET")
            if t in idx:
                act.set("TARGETINDEX", str(idx[t]))
            elif t:
                sc.remove(short)  # Szene gelöscht -> Mapping entfernen

    # ---------------- Szenenwerte ----------------
    def scene_values(self, scene: ET.Element, step: ET.Element | None = None) -> dict[str, list[int]]:
        holder = step if step is not None else scene
        fds = holder.find("FIXTUREDATAS")
        res = {}
        if fds is None:
            return res
        for fd in fds.findall("FIXTUREDATA"):
            res[fd.get("FIXTURE")] = decode_fixture_data(fd.get("DATA"))
        return res

    def write_values(self, holder: ET.Element, values: dict[str, list[int]]) -> None:
        fds = holder.find("FIXTUREDATAS")
        if fds is None:
            fds = ET.Element("FIXTUREDATAS")
            holder.insert(0, fds)
        previous = {fd.get("FIXTURE"): fd.get("DATA") for fd in fds.findall("FIXTUREDATA")}
        for child in list(fds):
            fds.remove(child)
        for uid, vals in values.items():
            if all(v == -1 for v in vals):
                continue
            f = self.by_uid[uid]
            old = previous.get(uid)
            if old is not None and decode_fixture_data(old) == list(vals):
                data = old  # unverändert -> Originaldaten (inkl. Farbwähler-Zustand) behalten
            else:
                data = encode_fixture_data(f.ftype, vals)
            ET.SubElement(fds, "FIXTUREDATA", {"FIXTURE": uid, "DATA": data})
        fds.set("NB", str(len(fds)))

    def apply_spec(self, base: dict[str, list[int]], spec: dict[str, dict[str, Any]]) -> dict[str, list[int]]:
        """Werte-Spezifikation anwenden.

        spec = {"Bühne": {"dimmer": "100%", "color": "#ff8800"}, "#3": {"Focus": 200}, ...}
        Schlüssel: Kanalname, Kanaltyp-Alias (dimmer, red, pan, zoom, ...), "color"/"farbe",
        "preset:<Kanal>" oder Kanalname mit Presetname als Wert (z.B. "Color Wheel": "Red").
        Werte: 0-255, "50%", Presetname, null/"off"/-1 = Kanal aus der Szene entfernen.
        """
        out = {k: list(v) for k, v in base.items()}
        for ref, chans in spec.items():
            for fx in self.resolve_fixtures(ref):
                vals = out.setdefault(fx.uid, [-1] * fx.ftype.n_channels)
                if chans in (None, "clear", "remove"):
                    out[fx.uid] = [-1] * fx.ftype.n_channels
                    continue
                for key, val in chans.items():
                    self._apply_one(fx, vals, key, val)
                self._auto_open_shutter(fx, vals)
        return out

    @staticmethod
    def open_preset(c: Channel) -> Preset | None:
        for words in (("shutter open", "open"), ("strobe off", "nofunction", "no function")):
            for p in c.presets:
                if p.name.strip().lower() in words:
                    return p
        return None

    def _auto_open_shutter(self, fx: Fixture, vals: list[int]) -> None:
        """Wird ein Dimmer > 0 gesetzt und ist der Shutter der Fixture in der Szene noch leer,
        den Shutter auf "offen" stellen (sonst bleiben z.B. Theaterspots/Moving Heads dunkel)."""
        ft = fx.ftype
        dims = ft.channels_of_type(7)
        lit = any(vals[c.index] > 0 for c in dims)
        if not dims:
            lit = any(vals[c.index] > 0 for t in (25, 26, 27, 31, 43, 44, 45, 46) for c in ft.channels_of_type(t))
        if not lit:
            return
        for c in ft.channels_of_type(15):
            if vals[c.index] == -1:
                p = self.open_preset(c)
                if p is not None:
                    # "Strobe off"-Bereiche immer mit dem kleinsten Wert (z.B. Vorhang-Pars: 0-10,
                    # Default 10 strobt am echten Gerät schon)
                    off = p.name.strip().lower() in ("strobe off", "nofunction", "no function")
                    vals[c.index] = p.start if off else p.default

    def _apply_one(self, fx: Fixture, vals: list[int], key: str, val: Any) -> None:
        ft = fx.ftype
        k = key.strip().lower()
        if k in ("color", "farbe", "colour", "rgb"):
            r, g, b = parse_color(str(val))
            done = False
            for t, v in ((25, r), (26, g), (27, b)):
                for c in ft.channels_of_type(t):
                    vals[c.index] = v
                    done = True
            if done:
                # Weiß-Kanäle nur bei echtem Weiß nutzen
                for c in ft.channels_of_type(31):
                    vals[c.index] = min(r, g, b) if (r == g == b) else 0
                for t in (45, 46):
                    for c in ft.channels_of_type(t):
                        vals[c.index] = 0
                return
            wheels = ft.channels_of_type(5)
            if wheels:
                best = None
                for p in wheels[0].presets:
                    if p.color is None:
                        continue
                    pr, pg, pb = p.color & 0xFF, (p.color >> 8) & 0xFF, (p.color >> 16) & 0xFF
                    d = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
                    if best is None or d < best[0]:
                        best = (d, p)
                if best:
                    vals[wheels[0].index] = best[1].default
                    return
            ww, cw = ft.channels_of_type(43), ft.channels_of_type(44)
            if ww or cw:  # nur Weißtöne – grob nach Wärme
                warm = 255 if r >= b else int(255 * r / max(b, 1))
                cold = 255 if b >= r else int(255 * b / max(r, 1))
                for c in ww: vals[c.index] = warm
                for c in cw: vals[c.index] = cold
                return
            return  # Fixture ohne Farbe -> ignorieren
        targets: list[Channel] = [c for c in ft.channels if c.name.lower() == k]
        if not targets and k in TYPE_ALIASES:
            targets = ft.channels_of_type(TYPE_ALIASES[k])
            if TYPE_ALIASES[k] in (1, 2, 7) and len(targets) == 2 and isinstance(val, (int, float, str)):
                # 16-bit: grob+fein
                v = self._parse_value(targets[0], val)
                if v == -1:
                    vals[targets[0].index] = vals[targets[1].index] = -1
                else:
                    vals[targets[0].index] = v
                    vals[targets[1].index] = 0
                return
        if not targets:
            targets = [c for c in ft.channels if k in c.name.lower()]
        if not targets:
            return  # Kanal gibt es bei dieser Fixture nicht -> still ignorieren (Gruppen!)
        for c in targets:
            vals[c.index] = self._parse_value(c, val)

    @staticmethod
    def _parse_value(c: Channel, val: Any) -> int:
        if val is None:
            return -1
        if isinstance(val, bool):
            return 255 if val else 0
        if isinstance(val, (int, float)):
            v = int(round(val))
            if v == -1:
                return -1
            return max(0, min(255, v))
        s = str(val).strip()
        if s.lower() in ("off", "aus", "none", "clear", "-1", ""):
            return -1
        if s.lower() in ("full", "voll", "on", "an"):
            return 255
        m = re.fullmatch(r"(-?\d+(?:[.,]\d+)?)\s*%", s)
        if m:
            return max(0, min(255, int(round(float(m.group(1).replace(",", ".")) * 2.55))))
        if re.fullmatch(r"\d+", s):
            return max(0, min(255, int(s)))
        p = c.preset_by_name(s)
        if p:
            return p.default
        raise DvcError(f"Wert '{val}' für Kanal '{c.name}' unbekannt. Presets: {[p.name for p in c.presets]}")

    # ---------------- Szenen anlegen / ändern ----------------
    def add_bank(self, name: str, color: str | None = None) -> ET.Element:
        n = len(self.banks())
        b = ET.SubElement(self.scenes_root(), "BANK", {
            "DASUID": new_uid(), "NAME": name, "COLOR": color or BANK_COLORS[n % len(BANK_COLORS)],
            "COLLAPSED": "0", "PAUSED": "0", "HIDDEN": "0", "NBSCENE": "0"})
        # DAS_SELECTIONS muss am Ende von SCENES bleiben
        sel = self.scenes_root().find("DAS_SELECTIONS")
        if sel is not None:
            self.scenes_root().remove(sel)
            self.scenes_root().append(sel)
        return b

    def add_scene(self, bank: ET.Element, name: str, values: dict[str, list[int]] | None = None,
                  attrs: dict[str, str] | None = None, position: int | None = None) -> ET.Element:
        a = {"DASUID": new_uid(), "NAME": name, "COLOR": bank.get("COLOR", "#ffffcf08")}
        a.update(_SCENE_DEFAULTS)
        if attrs:
            a.update({k: str(v) for k, v in attrs.items()})
        sc = ET.Element("SCENE", a)
        ET.SubElement(sc, "FIXTUREDATAS", {"NB": "0"})
        ET.SubElement(sc, "RACKS")
        existing = bank.findall("SCENE")
        if position is None or position > len(existing):
            pos = (list(bank).index(existing[-1]) + 1) if existing else len(bank)
        else:
            pos = list(bank).index(existing[max(position - 1, 0)])
        bank.insert(pos, sc)
        if values:
            self.write_values(sc, values)
        self._fix_bank_counts()
        return sc

    def set_steps(self, scene: ET.Element, steps: list[tuple[dict[str, list[int]], float, float]]) -> None:
        """Steps setzen: Liste von (Werte, Wartezeit s, Überblendzeit s). Einheit in der Datei: 1/25 s."""
        racks = scene.find("RACKS")
        if racks is None:
            racks = ET.SubElement(scene, "RACKS")
        for r in list(racks):
            if r.get("TYPE") == "9":
                racks.remove(r)
        rack = ET.Element("RACK", {"TYPE": "9"})
        racks.insert(0, rack)
        st = ET.SubElement(rack, "STEPS", {"NB": str(len(steps))})
        for vals, wait, fade in steps:
            s = ET.SubElement(st, "STEP", {"WAITTIME": str(int(round(wait * TIME_UNITS))),
                                            "FADETIME": str(int(round(fade * TIME_UNITS)))})
            self.write_values(s, vals)
        fds = scene.find("FIXTUREDATAS")
        if fds is not None:
            for c in list(fds):
                fds.remove(c)
            fds.set("NB", "0")

    MOVE_SHAPES = {"circle": "221", "curve": "222", "line": "223", "polygon": "224"}

    def add_move_effect(self, scene: ET.Element, fixtures: list[Fixture], shape: str,
                        points: list[tuple[float, float]], phasing: float = 0.0, reverse: bool = False,
                        duration_ms: int = 5000) -> ET.Element:
        """Move FX (Effektgenerator "MOVE FX") an eine Szene hängen – Format wie von Daslight selbst gespeichert:
        RACK TYPE=4 > EFFECT TYPE=4 ID=<Form> DURATION > PARAMS: ID1 Punkte (Pan/Tilt 0..1), ID2 Phasing (0..1),
        ID3 Richtung (0/1) > BEAMS in Phasing-Reihenfolge (IDSELECTION 1..n).
        Kreis: 4 Punkte (links, unten, rechts, oben); Linie: 2 Punkte; Kurve/Polygon: beliebig viele."""
        sid = self.MOVE_SHAPES.get(shape, shape)
        racks = scene.find("RACKS")
        if racks is None:
            racks = ET.SubElement(scene, "RACKS")
        rack = ET.SubElement(racks, "RACK", {"EXPAND_RACK": "1", "TYPE": "4"})
        eff = ET.SubElement(rack, "EFFECT", {"TYPE": "4", "ID": sid, "DURATION": str(int(duration_ms))})
        params = ET.SubElement(eff, "PARAMS", {"NB": "3"})
        p = ET.SubElement(params, "PARAM", {"TYPE": "5", "ID": "1"})
        pts = ET.SubElement(p, "POINTS", {"NB": str(len(points))})
        for x, y in points:
            ET.SubElement(pts, "POINT", {"X": f"{min(max(x, 0), 1):.6g}", "Y": f"{min(max(y, 0), 1):.6g}"})
        ET.SubElement(params, "PARAM", {"TYPE": "1", "ID": "2", "VAL": f"{phasing:.4g}"})
        ET.SubElement(params, "PARAM", {"TYPE": "2", "ID": "3", "VAL": "1" if reverse else "0"})
        beams = ET.SubElement(rack, "BEAMS", {"NB": str(len(fixtures))})
        for i, fx in enumerate(fixtures, 1):
            ET.SubElement(beams, "BEAM", {"FIXTURE": fx.uid, "BEAMID": "0", "IDSELECTION": str(i)})
        return rack

    def beam_list(self, fixtures: list[Fixture], beams: str | None = None) -> list[tuple[Fixture, int]]:
        """(Fixture, Beam-Index) in Effekt-Reihenfolge. Multi-Beam-Geräte (CLS-4, Quad …) liefern jeden Beam
        als eigenes Pixel. beams="first" = nur Beam 0 je Gerät."""
        out = []
        for f in fixtures:
            n = 1 if beams == "first" else f.ftype.n_beams
            out.extend((f, b) for b in range(n))
        return out

    def add_fx_rack(self, scene: ET.Element, rack_type: int, effect_type: int, effect_id: int,
                    params: list[tuple[int, int, Any]], beams: list[tuple[Fixture, int]],
                    features: list[dict] | None = None, mapping: dict | None = None,
                    duration_ms: int = 5000, expand: bool = True) -> ET.Element:
        """Allgemeines FX-Rack anlegen (siehe fx.py). params: (PARAM-ID, PARAM-TYPE, Wert).
        features: [{"fixture_type": <SSLFIXUID>|"", "channel": idx|-1, "preset": n, "min": 0..1, "max": 0..1,
                    "beams": [(Fixture, beam), …]}]"""
        from . import fx as _fx
        racks = scene.find("RACKS")
        if racks is None:
            racks = ET.SubElement(scene, "RACKS")
        rack = ET.SubElement(racks, "RACK", {"EXPAND_RACK": "1" if expand else "0", "TYPE": str(rack_type)})
        eff = ET.SubElement(rack, "EFFECT", {"TYPE": str(effect_type), "ID": str(effect_id),
                                              "DURATION": str(int(duration_ms))})
        ps = ET.SubElement(eff, "PARAMS", {"NB": str(len(params))})
        for pid, ptype, val in params:
            _fx.add_param(ps, pid, ptype, val)
        if features:
            pre = ET.SubElement(rack, "PRESETS")
            for ft in features:
                p = ET.SubElement(pre, "PRESET", {
                    "SSLFIXTURE": ft.get("fixture_type", ""), "SSLCHANNEL": str(ft.get("channel", -1)),
                    "SSLPRESET": str(ft.get("preset", 0)), "MIN": f"{float(ft.get('min', 0)):.6g}",
                    "MAX": f"{float(ft.get('max', 1)):.6g}"})
                bl = ET.SubElement(p, "BEAMS")
                for f, b in ft.get("beams", []):
                    ET.SubElement(bl, "BEAM", {"FIXTURE": f.uid, "BEAMID": str(b)})
        if mapping is not None:
            ET.SubElement(rack, "MAPPING", mapping)
            ET.SubElement(rack, "BEAMS", {"NB": "0"})
        else:
            bl = ET.SubElement(rack, "BEAMS", {"NB": str(len(beams))})
            for i, (f, b) in enumerate(beams, 1):
                ET.SubElement(bl, "BEAM", {"FIXTURE": f.uid, "BEAMID": str(b), "IDSELECTION": str(i)})
        return rack

    def scene_duration(self, scene: ET.Element) -> float:
        """Inhaltsdauer einer Szene in s (Step-Szene: Summe WAIT+FADE, Superszene: DURATION, statisch: 0)."""
        tl = scene.find("RACKS/RACK[@TYPE='1']")
        if tl is not None:
            return int(tl.get("DURATION", "0")) / TIME_UNITS
        steps = scene.findall("RACKS/RACK[@TYPE='9']/STEPS/STEP")
        return sum(int(s.get("WAITTIME", "0")) + int(s.get("FADETIME", "0")) for s in steps) / TIME_UNITS

    def set_timeline(self, scene: ET.Element, tracks: list[list[dict]], duration: float,
                     grid_bpm: float = 120, grid_offset: int = 0) -> None:
        """Superszene: Timeline-Rack (TYPE 1) setzen. Format aus einer in Daslight 5 gespeicherten Superszene:
        RACK TYPE=1 DURATION (1/25 s) > TIMELINES > TIMELINE (je Spur) > BLOCKS > BLOCK.
        BLOCK TYPE 1 = Szene (SCENEUUID), TYPE 2 = Audio (DASTLMEDIAPATH). START/END/FADEIN/FADEOUT in ms,
        POSITION = Startversatz im Inhalt (ms).
        tracks: je Spur Liste von Blöcken {"kind": "scene"|"audio", "name", "start", "end", "fade_in",
        "fade_out", "scene_uid" | "path", "bpm", "loop", "conform"} (Zeiten in s)."""
        racks = scene.find("RACKS")
        if racks is None:
            racks = ET.SubElement(scene, "RACKS")
        for r in list(racks):
            racks.remove(r)
        rack = ET.SubElement(racks, "RACK", {"TYPE": "1", "DURATION": str(int(round(duration * TIME_UNITS))),
                                             "DISPLAY_MODE": "0", "GRID_BPM": f"{grid_bpm:g}",
                                             "GRID_OFFSET": str(grid_offset)})
        tls = ET.SubElement(rack, "TIMELINES")
        ms = lambda s: str(int(round(float(s) * 1000)))  # noqa: E731
        for i, blocks in enumerate(list(tracks) + [[]]):     # Daslight hängt immer eine leere Spur an
            tl = ET.SubElement(tls, "TIMELINE", {"DASUID": new_uid(), "NAME": str(i), "INDEX": str(i),
                                                 "DASTLLOCKED": "0", "DASTLMUTED": "0", "DASTLFOLDED": "1"})
            bl = ET.SubElement(tl, "BLOCKS")
            for b in blocks:
                a = {"TYPE": "2" if b["kind"] == "audio" else "1", "DASUID": new_uid(), "NAME": b["name"],
                     "START": ms(b["start"]), "END": ms(b["end"]), "POSITION": ms(b.get("position", 0)),
                     "FADEIN": ms(b.get("fade_in", 0)), "FADEOUT": ms(b.get("fade_out", 0))}
                if b["kind"] == "audio":
                    a.update({"DASTLMEDIAPATH": str(b["path"]).replace("\\", "/"), "DASTLHEIGHT": "1",
                              "BPM": f"{b.get('bpm', grid_bpm):g}"})
                else:
                    a["SPEED"] = "1"
                a.update({"ALLOWLOOP": "1" if b.get("loop", False) else "0",
                          "CONFORM_TO_TEMPO": "1" if b.get("conform", False) else "0"})
                if b["kind"] != "audio":
                    a["SCENEUUID"] = b["scene_uid"]
                blk = ET.SubElement(bl, "BLOCK", a)
                ET.SubElement(blk, "DASTLSUBLINES", {"DASTLNB": "0"})
        fds = scene.find("FIXTUREDATAS")
        if fds is not None:
            for c in list(fds):
                fds.remove(c)
            fds.set("NB", "0")

    def duplicate_scene(self, bank: ET.Element, scene: ET.Element, new_name: str,
                        target_bank: ET.Element | None = None) -> ET.Element:
        tb = target_bank or bank
        sc = copy.deepcopy(scene)
        sc.set("DASUID", new_uid())
        sc.set("NAME", new_name)
        existing = tb.findall("SCENE")
        pos = (list(tb).index(existing[-1]) + 1) if existing else len(tb)
        tb.insert(pos, sc)
        self._fix_bank_counts()
        return sc

    def delete_scene(self, bank: ET.Element, scene: ET.Element) -> None:
        bank.remove(scene)
        uid = scene.get("DASUID")
        for sel in self.root.iter("SELECTED_LIVE_SCENES"):
            if sel.get("DASUID") == uid:
                sel.set("DASUID", "")
        self._fix_bank_counts()

    def delete_bank(self, bank: ET.Element) -> None:
        self.scenes_root().remove(bank)
        self._fix_bank_counts()

    def move_scene(self, bank: ET.Element, scene: ET.Element, target_bank: ET.Element, position: int | None) -> None:
        bank.remove(scene)
        existing = target_bank.findall("SCENE")
        if position is None or position > len(existing):
            pos = (list(target_bank).index(existing[-1]) + 1) if existing else len(target_bank)
        else:
            pos = list(target_bank).index(existing[max(position - 1, 0)])
        target_bank.insert(pos, scene)
        scene.set("COLOR", target_bank.get("COLOR", scene.get("COLOR")))
        self._fix_bank_counts()

    # ---------------- Gruppen ----------------
    def add_group(self, name: str, fixtures: list[Fixture]) -> ET.Element:
        root = self.root.find("FIXTUREGROUPS")
        if root is None:
            root = ET.Element("FIXTUREGROUPS")
            self.root.insert(2, root)
        for g in root.findall("FIXTUREGROUP"):
            if g.get("NAME", "").lower() == name.lower():
                raise DvcError(f"Gruppe '{name}' existiert schon")
        g = ET.SubElement(root, "FIXTUREGROUP", {
            "DASUID": new_uid(), "NAME": name, "TOGGLE_BLACKOUT": "0", "TOGGLE_STROBE": "0",
            "TOGGLE_FULL": "0", "TOGGLE_EXCLUSIVE_FULL": "0", "TOGGLE_FLASH": "0",
            "TOGGLE_EXCLUSIVE_FLASH": "0"})
        fx = ET.SubElement(g, "FIXTURES")
        for f in fixtures:
            ET.SubElement(fx, "FIXTURE", {"DASUID": f.uid})
        ET.SubElement(g, "BEAMSELECTION")
        return g

    def set_group_members(self, grp: ET.Element, fixtures: list[Fixture]) -> None:
        fx = grp.find("FIXTURES")
        if fx is None:
            fx = ET.Element("FIXTURES"); grp.insert(0, fx)
        for c in list(fx):
            fx.remove(c)
        for f in fixtures:
            ET.SubElement(fx, "FIXTURE", {"DASUID": f.uid})

    # ---------------- Patch ändern ----------------
    def add_fixtures(self, ftype_lib: ET.Element, name: str, universe: int, address: int,
                     count: int = 1, gap: int = 0) -> list[Fixture]:
        ft = _parse_fixture_type(ftype_lib)
        grp = None
        for g in self.patch.findall("FIXTURES"):
            lib = g.find("SSLLIBRARY")
            if lib is not None and lib.get("SSLNAME") == ft.library_name:
                grp = g
                ft = self.fixture_types[ft.library_name]
                break
        if grp is None:
            grp = ET.SubElement(self.patch, "FIXTURES")
            grp.append(copy.deepcopy(ftype_lib))
            ft = _parse_fixture_type(grp.find("SSLLIBRARY"))
            self.fixture_types[ft.library_name] = ft
        outmode, flags = _flags_for(ft)
        nxt_index = max([int(f.element.get("INDEX", "0")) for f in self.fixtures] + [0]) + 1
        created = []
        addr = address
        maxx = max([int(f.element.get("POSX", "0")) for f in self.fixtures] + [0])
        for i in range(count):
            end = addr + ft.n_channels - 1
            if end > 512:
                raise DvcError(f"Adresse {addr}+{ft.n_channels} passt nicht ins Universum")
            for f in self.fixtures:
                if f.universe == universe and not (end < f.address or addr > f.address + f.ftype.n_channels - 1):
                    raise DvcError(f"Adresskonflikt: {universe}.{addr}-{end} überschneidet '{f.name}' {f.universe}.{f.address}")
            uid = new_uid()
            x, y = maxx + 60 + i * 40, 600
            el = ET.SubElement(grp, "FIXTURE", {
                "TYPE": "0", "DASUID": uid, "NAME": name, "INDEX": str(nxt_index + i), "SHAPE": "1",
                "SIZE": "30", "POSX": str(x), "POSY": str(y), "ANGLE": "0", "ADDRESS": str(addr),
                "UNIVERS": str(universe), "OUTMODE": outmode, "FLAG": flags})
            for b in range(ft.n_beams):
                ET.SubElement(el, "BEAM", {"INDEX": str(b), "POSX": str(x + 30 * b), "POSY": str(y)})
            fx = Fixture(uid, name, addr, universe, ft, el)
            self.fixtures.append(fx)
            created.append(fx)
            addr = end + 1 + gap
        self._number_fixtures()
        self._patch_dirty = True
        return created

    def readdress_fixture(self, fx: Fixture, universe: int, address: int) -> None:
        end = address + fx.ftype.n_channels - 1
        if end > 512 or address < 1:
            raise DvcError("Adresse außerhalb 1-512")
        for f in self.fixtures:
            if f is fx or f.universe != universe:
                continue
            if not (end < f.address or address > f.address + f.ftype.n_channels - 1):
                raise DvcError(f"Adresskonflikt mit '{f.name}' {f.universe}.{f.address}")
        fx.element.set("ADDRESS", str(address))
        fx.element.set("UNIVERS", str(universe))
        fx.address, fx.universe = address, universe
        self._number_fixtures()
        self._patch_dirty = True

    def rename_fixture(self, fx: Fixture, name: str) -> None:
        fx.element.set("NAME", name)
        fx.name = name
        self._patch_dirty = True

    def remove_fixture(self, fx: Fixture) -> None:
        for g in self.patch.findall("FIXTURES"):
            if fx.element in list(g):
                g.remove(fx.element)
                if not g.findall("FIXTURE"):
                    self.patch.remove(g)
        self.fixtures.remove(fx)
        uid = fx.uid
        for grp in self.groups():
            for f in list(grp.findall("FIXTURES/FIXTURE")):
                if f.get("DASUID") == uid:
                    grp.find("FIXTURES").remove(f)
        for fds in self.root.iter("FIXTUREDATAS"):
            for fd in list(fds.findall("FIXTUREDATA")):
                if fd.get("FIXTURE") == uid:
                    fds.remove(fd)
            fds.set("NB", str(len(fds.findall("FIXTUREDATA"))))
        for beams in self.root.iter("BEAMS"):
            for bm in list(beams.findall("BEAM")):
                if bm.get("FIXTURE") == uid:
                    beams.remove(bm)
            if beams.get("NB") is not None:
                beams.set("NB", str(len(beams.findall("BEAM"))))
        self._number_fixtures()
        self._patch_dirty = True

    # ---------------- Mappings ----------------
    def shortcuts(self) -> ET.Element:
        sc = self.root.find("SHORTCUTS")
        if sc is None:
            sc = ET.Element("SHORTCUTS")
            touch = self.root.find("TOUCH")
            idx = list(self.root).index(touch) if touch is not None else len(self.root)
            self.root.insert(idx, sc)
        return sc

    def add_scene_shortcut(self, scene: ET.Element, kind: int, event: str, extra_settings: dict | None = None) -> None:
        sc = self.shortcuts()
        uid = scene.get("DASUID")
        for s in list(sc.findall("SHORTCUT")):
            act, ev = s.find("ACTION"), s.find("EVENT")
            if s.get("TYPE") == str(kind) and ev is not None and ev.get("DATA") == event:
                sc.remove(s)  # gleiches Event neu belegen
        bi, si = self.scene_index(scene)
        s = ET.SubElement(sc, "SHORTCUT", {"TYPE": str(kind)})
        ET.SubElement(s, "EVENT", {"DATA": event})
        ET.SubElement(s, "ACTION", {"TYPE": ACTION_SCENE, "TARGET": uid, "TARGETINDEX": str(bi * 1000 + si)})
        settings = {"SMODE": "0", "CMODE": "0", "TMODE": "0", "MIN": "0", "MAX": "1", "INC": "0.001",
                    "LOOP": "0", "FLASH": "0", "INV": "0"}
        if kind == 0:
            settings["XY"] = "0"
        if extra_settings:
            settings.update(extra_settings)
        ET.SubElement(s, "SETTINGS", settings)

    def remove_shortcuts(self, kind: int | None = None, prefix: str | None = None) -> int:
        sc = self.root.find("SHORTCUTS")
        if sc is None:
            return 0
        n = 0
        for s in list(sc.findall("SHORTCUT")):
            ev = s.find("EVENT")
            if kind is not None and s.get("TYPE") != str(kind):
                continue
            if prefix and not (ev is not None and ev.get("DATA", "").startswith(prefix)):
                continue
            sc.remove(s); n += 1
        return n

    # ---------------- Speichern ----------------
    def save(self, path: str | Path | None = None, backup_dir: str | Path | None = None) -> Path | None:
        target = Path(path) if path else self.path
        bak = None
        if backup_dir and target.exists():
            bd = Path(backup_dir)
            bd.mkdir(parents=True, exist_ok=True)
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            bak = bd / f"{target.stem}_{stamp}{target.suffix}"
            n = 2
            while bak.exists():
                bak = bd / f"{target.stem}_{stamp}-{n}{target.suffix}"
                n += 1
            shutil.copy2(target, bak)
        if self._patch_dirty:
            self._store_patch()
            self._patch_dirty = False
        ET.indent(self.root, space="    ")
        text = "\n" + ET.tostring(self.root, encoding="unicode") + "\n"
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        # Selbsttest: neu einlesen, bevor die Originaldatei ersetzt wird
        Project(tmp)
        tmp.replace(target)
        self.path = target
        return bak


def library_types_from(paths: Iterable[Path]) -> dict[str, ET.Element]:
    """Sammelt alle eingebetteten Fixture-Typen (SSLLIBRARY) aus Projektdateien."""
    found: dict[str, ET.Element] = {}
    for p in paths:
        try:
            pr = Project(p)
        except Exception:
            continue
        for g in pr.patch.findall("FIXTURES"):
            lib = g.find("SSLLIBRARY")
            if lib is not None and lib.get("SSLNAME") not in found:
                found[lib.get("SSLNAME")] = lib
    return found
