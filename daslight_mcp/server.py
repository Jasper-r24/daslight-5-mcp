"""Daslight-5-MCP-Server.

Werkzeuge, um Daslight-Projekte (.dvc) zu lesen und zu programmieren, sowie das laufende
Daslight zu sehen (Screenshot) und live per OSC zu steuern.
"""
from __future__ import annotations

import glob
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

from . import live
from . import fx as fxlib
from .dvc import (TIME_UNITS, CHANNEL_TYPES, SHORTCUT_TYPES, ACTION_SCENE, DvcError, Project,
                  decode_fixture_data, library_types_from, parse_color)

HOME = Path(os.environ.get("USERPROFILE", str(Path.home())))
# Zusätzliche Projektordner per DASLIGHT_PROJECT_DIRS="C:\Pfad1;C:\Pfad2" (werden vor den Standardordnern durchsucht)
PROJECT_DIRS = [Path(p) for p in os.environ.get("DASLIGHT_PROJECT_DIRS", "").split(";") if p] + [
    HOME / "Documents" / "Daslight 5",
    HOME / "OneDrive" / "Documents" / "Daslight 5",
    HOME / "OneDrive" / "Dokumente" / "Daslight 5",
    HOME / "Desktop",
    HOME / "OneDrive" / "Desktop",
]
BACKUP_DIR = Path(os.environ.get("DASLIGHT_BACKUP_DIR", str(Path(__file__).resolve().parent.parent / "backups")))
OSC_PREFIX = "/dl"

BASE_INSTRUCTIONS = (
    "Steuert Daslight 5 (DMX-Lichtsoftware). Projekte sind .dvc-Dateien. Ablauf: "
    "project_overview → list_fixtures/fixture_details → Szenen anlegen/ändern → "
    "in Daslight neu laden (reload_in_daslight) → screenshot_daslight zum Prüfen. "
    "Fixture-Referenzen: '#3', '#3-6', '1.25' (Universum.Adresse), Gruppenname, Fixture-Name, '*'. "
    "Werte: 0-255, '50%', Presetname, 'off' (Kanal entfernen). Kanal-Schlüssel: Kanalname oder "
    "dimmer/red/green/blue/white/amber/uv/pan/tilt/zoom/focus/shutter/colorwheel/gobo, sowie "
    "'color' mit '#RRGGBB' oder Farbname. Schreibende Tools legen vorher ein Backup an. "
    "WICHTIG: Daslight hält das Projekt im Speicher – ungespeicherte Änderungen des Nutzers vorher mit "
    "save_in_daslight sichern, nach Dateiänderungen reload_in_daslight (schließt OHNE zu speichern); "
    "nie in Daslight über geänderte Dateien drüberspeichern. "
    "STANDARDS: Szenen loopen endlos (loop=true); Szenen mit 'strob' im Szenen-/Banknamen werden Flash-Buttons "
    "(bei anderen Strobe-Szenen flash=true selbst setzen). Wird ein Dimmer gesetzt, öffnet der Server den Shutter. "
    "EFFEKTE: Zuerst Daslights Effektgeneratoren nutzen (fx_catalog, dann create_fx_scene / add_fx_to_scene / "
    "update_fx): Curve FX für Dimmer-/Farb-Wellen, Atmen, Strobe, eigene Blitzkurven; Color FX für Farbverläufe "
    "über Pixel; Chaser/Value FX für Lauflichter; Move FX (create_move_scene) für Moving-Head-Fahrten (flüssiger "
    "als Steps). Steps (create_step_scene) nur für exakte Choreografien – beides ist kombinierbar. Nur Effekt-IDs "
    "aus fx_catalog schreiben – falsche IDs lassen Daslight beim Laden abstürzen. "
    "THEATER: Cue-Listen mit create_step_scene(go_cues=true) + press_go; echte Step-Fades mit build_go_fades, "
    "Anleitung zum Selberbauen: go_fade_recipe. "
    "MIDI-CONTROLLER: map_action (Aktionsnummern z.B. go=54, scene_play=107, scene_dimmer=100, bank_next=151), "
    "map_scene für Szenen-Pads/-Fader. Live testen: trigger_scene + press_go + screenshot_daslight. "
    "Alles über diesen Server erledigen, nicht per Maus/Computer-Use in Daslight klicken."
)


def _user_rules() -> str:
    """Persönliche Regeln aus der Datei in DASLIGHT_USER_RULES (Markdown/Text) an die Anweisungen hängen."""
    path = os.environ.get("DASLIGHT_USER_RULES")
    if not path:
        return ""
    try:
        txt = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ("\n\nFESTE REGELN DES NUTZERS (haben Vorrang, immer ohne Nachfrage einhalten):\n" + txt) if txt else ""


mcp = FastMCP("daslight", instructions=BASE_INSTRUCTIONS + _user_rules())


def _is_strobe(*names: str | None) -> bool:
    return any(n and "strob" in n.lower() for n in names)


def _rule_defaults(name: str, bank: str, loop: bool | None, flash: bool | None) -> tuple[bool, bool | None, str]:
    """Standards: Szenen loopen endlos, Strobes sind Flash-Buttons."""
    note = []
    if loop is None:
        loop = True
    if flash is None and _is_strobe(name, bank):
        flash = True
        note.append("Strobe erkannt → Flash-Button")
    return loop, flash, ("\n" + "; ".join(note)) if note else ""


# ======================================================================= Hilfen
def _all_project_files() -> list[Path]:
    seen, out = set(), []
    for f in live.recent_files():
        p = Path(f)
        if p.suffix.lower() == ".dvc" and p.exists() and str(p).lower() not in seen:
            seen.add(str(p).lower()); out.append(p)
    for d in PROJECT_DIRS:
        for f in glob.glob(str(d / "**" / "*.dvc"), recursive=True):
            p = Path(f)
            if str(p).lower() not in seen:
                seen.add(str(p).lower()); out.append(p)
    return out


def _resolve_project_path(project: str | None) -> Path:
    if not project:
        for f in live.recent_files():
            if Path(f).exists():
                return Path(f)
        raise DvcError("Kein Projekt angegeben und keine zuletzt geöffnete Datei gefunden.")
    p = Path(project)
    if p.suffix.lower() != ".dvc":
        p = p.with_suffix(p.suffix + ".dvc") if p.suffix else Path(str(p) + ".dvc")
    if p.is_absolute() and p.exists():
        return p
    name = Path(project).stem.lower() if Path(project).suffix.lower() == ".dvc" else Path(project).name.lower()
    files = _all_project_files()
    exact = [f for f in files if f.stem.lower() == name]
    if exact:
        return exact[0]
    part = [f for f in files if name in f.stem.lower()]
    if len(part) == 1:
        return part[0]
    if len(part) > 1:
        raise DvcError(f"Projektname '{project}' mehrdeutig: {[str(f) for f in part]}")
    raise DvcError(f"Projekt '{project}' nicht gefunden. Nutze list_projects oder einen vollen Pfad.")


def _load(project: str | None) -> Project:
    return Project(_resolve_project_path(project))


def _save(pr: Project) -> str:
    bak = pr.save(backup_dir=BACKUP_DIR)
    msg = f"Gespeichert: {pr.path}"
    if bak:
        msg += f" (Backup: {bak.name})"
    if live.daslight_pids():
        if live.project_open_in_daslight(pr.path):
            msg += ("\n⚠ Daslight hat dieses Projekt geöffnet. Damit die Änderung sichtbar wird: "
                    "reload_in_daslight aufrufen (Daslight NICHT vorher speichern).")
        else:
            msg += "\nℹ Daslight läuft – das Projekt dort öffnen, um die Änderung zu sehen."
    return msg


def _fx_label(f) -> str:
    return f"#{f.number} {f.name} @{f.universe}.{f.address}"


def _channel_value_str(ch, v: int) -> Any:
    if v == -1:
        return None
    if v < -1 or v > 255:
        return f"raw({v})"
    if len(ch.presets) > 1:
        for p in ch.presets:
            if p.start <= v <= p.end:
                return f"{v} ({p.name})"
    return v


def _scene_kind(sc) -> str:
    racks = sc.find("RACKS")
    kinds = []
    if racks is not None:
        for r in racks.findall("RACK"):
            t = r.get("TYPE")
            if t in ("9", "1"):
                kinds.append("steps" if t == "9" else "timeline")
            else:
                ef = r.find("EFFECT")
                kinds.append("fx " + (fxlib.effect_name(t, ef.get("ID")) if ef is not None else t))
    if sc.find("FIXTUREDATAS") is not None and sc.find("FIXTUREDATAS").findall("FIXTUREDATA"):
        kinds.insert(0, "statisch")
    return "+".join(kinds) or "leer"


def _values_readable(pr: Project, values: dict[str, list[int]]) -> dict:
    out = {}
    for uid, vals in values.items():
        f = pr.by_uid.get(uid)
        if not f:
            out[uid] = vals
            continue
        d = {}
        for c in f.ftype.channels:
            v = _channel_value_str(c, vals[c.index])
            if v is not None:
                d[c.name] = v
        out[_fx_label(f)] = d
    # gleiche Werte zusammenfassen
    groups: dict[str, list[str]] = {}
    for k, v in out.items():
        groups.setdefault(json.dumps(v, ensure_ascii=False, sort_keys=True), []).append(k)
    compact = {}
    for js, names in groups.items():
        key = names[0] if len(names) == 1 else f"{len(names)}x: " + ", ".join(n.split(" @")[0] for n in names)
        compact[key] = json.loads(js)
    return compact


def _ok(data: Any) -> str:
    return data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=1)


def _err(e: Exception) -> str:
    return f"FEHLER: {e}"


def _parse_spec(values: Any) -> dict:
    if values is None:
        return {}
    if isinstance(values, str):
        values = json.loads(values)
    if not isinstance(values, dict):
        raise DvcError("values muss ein Objekt sein: {\"<Fixture/Gruppe>\": {\"<Kanal>\": Wert}}")
    return values


# Szenen-Eigenschaft "Driving mode" (PLAY_TRIGGER) – in Daslight 5 empirisch bestätigt (2026-11-10):
# "Beat Go" = 1: Szenendauer wird in PLAY_DIVISION gleich lange Abschnitte geteilt, jeder Druck auf den
# GO-Knopf (oben in der Leiste) springt zum nächsten Abschnitt. Bei gleich langen Steps und
# Division = Anzahl Steps ist das eine Cue-Liste: GO = nächster Step.
# Achtung: Solange die Szene in Daslight im "Edit Blind"-Modus ist, reagiert sie nicht auf GO.
DRIVING_MODES = {"time": "0", "off": "0", "beatgo": "1", "go": "1", "bpm": "2", "pulse": "3"}
DRIVING_NAMES = {"0": "time (Off)", "1": "beatgo (GO-Knopf)", "2": "bpm", "3": "pulse"}
GO_HOLD_S = 30 * 60   # Step-Länge bei GO-Cue-Listen: so lang, dass nie von selbst weitergeschaltet wird
GO_FADE_STEP = 0.08   # (alt) Zwischen-Step-Raster der früheren Fade-Trick-Variante
# GO-Cues MIT Fade – so baut man es auch von Hand in Daslight (live geprüft 2026-11-16):
GO_FADE_RECIPE = (
    "Szene: Driving mode Beat Go, Division = Anzahl Steps, Pause AUS (sonst steht die Zeit und kein Fade läuft), "
    "1x durchlaufen + Sprung zur nächsten Szene nach Wunsch. Daslight-Step = erst Wait (halten), DANACH "
    "Fade time = Überblenden zum NÄCHSTEN Step. Beat Go teilt die Szene in gleich lange Abschnitte und GO "
    "springt an den Abschnittsanfang. Darum jeder Step-Abschnitt 30 min: Wait(Step 1) = 30:00, "
    "Wait(Step k) = 30:00 - Fade(Step k-1); Fade(letzter Step) = 0 (sonst wird die Szene länger, alle "
    "Abschnitte verschieben sich und GO landet mitten im/hinter dem Fade – sonst dessen Wait um den Fade kürzen). Gleiche Fade-Zeit überall = einfach: "
    "Step 1 Wait 30:00, alle anderen 30:00 minus Fade (bei 2 s: 29:58), Steps kopieren. Daslight blendet "
    "nur zwischen GESETZTEN Werten: Lampe, die im nächsten Step leuchtet, im Step davor mit Dimmer 0 "
    "setzen (nicht leer lassen), zum Ausblenden Dimmer 0 statt löschen; Farbe im dunklen Step vorher "
    "schon einstellen. Fade am Abschnittsanfang (Fade 'in' einen Step) ignoriert Beat Go → springt.")


def _interp_values(a: dict, b: dict, f: float) -> dict:
    """Linear zwischen zwei Szenenwerten (uid → Kanal-Liste, -1 = nicht gesetzt) interpolieren."""
    out = {}
    for uid in set(a) | set(b):
        va, vb = a.get(uid), b.get(uid)
        if va is None or vb is None:
            out[uid] = list(vb if vb is not None else va)
            continue
        out[uid] = [y if (x == -1 or y == -1) else int(round(x + (y - x) * f)) for x, y in zip(va, vb)]
    return out


def _driving_attrs(driving_mode, beat_division) -> dict:
    a = {}
    if driving_mode is not None:
        k = str(driving_mode).lower().replace(" ", "").replace("_", "")
        if k not in DRIVING_MODES:
            raise DvcError(f"driving_mode unbekannt: {driving_mode} (erlaubt: time, beatgo, bpm, pulse)")
        a["PLAY_TRIGGER"] = DRIVING_MODES[k]
    if beat_division is not None:
        a["PLAY_DIVISION"] = str(int(beat_division))
    return a


def _scene_attr_updates(fade_in, fade_out, speed, loop, flash, priority, color) -> dict:
    a = {}
    if fade_in is not None: a["FADE_IN"] = str(int(round(float(fade_in) * TIME_UNITS)))
    if fade_out is not None: a["FADE_OUT"] = str(int(round(float(fade_out) * TIME_UNITS)))
    if speed is not None: a["SPEED"] = str(speed)
    # Daslight: LOOP_MODE "0" = endlos loopen, "1" = einmal abspielen (Button zeigt "1↻")
    if loop is not None: a["LOOP_MODE"] = "0" if loop else "1"
    if flash is not None: a["FLASH"] = "1" if flash else "0"
    if priority is not None: a["LTPPRIORITY"] = str(int(priority))
    if color:
        c = color.lstrip("#")
        a["COLOR"] = "#ff" + c[-6:].lower()
    return a


# ======================================================================= Lesen
@mcp.tool()
def daslight_status() -> str:
    """Zeigt, ob Daslight läuft, welche Fenster/Projekte offen sind, OSC-Einstellungen und zuletzt genutzte Projekte."""
    try:
        st = live.status()
        st["recent_files"] = live.recent_files()[:8]
        st["udp_ports_daslight"] = live.udp_ports_of_daslight()
        st["backup_dir"] = str(BACKUP_DIR)
        return _ok(st)
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_projects() -> str:
    """Listet alle gefundenen Daslight-Projektdateien (.dvc) mit Änderungsdatum."""
    import datetime as dt
    files = _all_project_files()
    rows = [{"name": f.stem, "path": str(f),
             "modified": dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}
            for f in files]
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return _ok(rows)


@mcp.tool()
def project_overview(project: str | None = None) -> str:
    """Überblick über ein Projekt: Fixtures (kurz), Gruppen, Bänke mit Szenen, Mappings, Geräte.

    project: Name (z.B. "Meine Show") oder voller Pfad; leer = zuletzt in Daslight geöffnet.
    """
    try:
        pr = _load(project)
        banks = []
        for bi, b in enumerate(pr.banks(), 1):
            scenes = []
            for si, s in enumerate(b.findall("SCENE"), 1):
                n_fx = len(s.findall("FIXTUREDATAS/FIXTUREDATA"))
                scenes.append(f"{bi}.{si} {s.get('NAME')} [{_scene_kind(s)}, {n_fx} Fx, "
                              f"Fade {int(s.get('FADE_IN', '0'))/TIME_UNITS:g}/{int(s.get('FADE_OUT', '0'))/TIME_UNITS:g}s]")
            banks.append({"bank": f"{bi} {b.get('NAME')}", "scenes": scenes})
        types = {}
        for f in pr.fixtures:
            types.setdefault(f.ftype.library_name, []).append(f"#{f.number}@{f.universe}.{f.address}")
        sc = pr.root.find("SHORTCUTS")
        mapping_counts = {}
        if sc is not None:
            for s in sc.findall("SHORTCUT"):
                k = SHORTCUT_TYPES.get(int(s.get("TYPE", "-1")), s.get("TYPE"))
                mapping_counts[k] = mapping_counts.get(k, 0) + 1
        devs = [d.get("DASTLNAME") for d in pr.root.iter("DASTLDEVICE")]
        return _ok({
            "path": str(pr.path), "fixtures": len(pr.fixtures), "fixture_types": types,
            "groups": {g.get("NAME"): len(g.findall("FIXTURES/FIXTURE")) for g in pr.groups()},
            "banks": banks, "mappings": mapping_counts, "interfaces": devs,
        })
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_fixtures(project: str | None = None) -> str:
    """Patch-Liste: Nr, Name, Universum.Adresse, Kanäle. Die Nr (#n) ist die stabile Referenz in diesem Server."""
    try:
        pr = _load(project)
        return _ok([f"#{f.number} {f.name} | U{f.universe} {f.address}-{f.address + f.ftype.n_channels - 1} "
                    f"| {f.ftype.n_channels}ch {f.ftype.n_beams}beam | " + ", ".join(c.name for c in f.ftype.channels)
                    for f in pr.fixtures])
    except Exception as e:
        return _err(e)


@mcp.tool()
def fixture_details(fixture: str, project: str | None = None) -> str:
    """Kanäle einer Fixture inkl. Kanaltyp und Presets (DMX-Bereiche, z.B. Farbrad, Gobos, Shutter)."""
    try:
        pr = _load(project)
        res = []
        for f in pr.resolve_fixtures(fixture)[:1]:
            res.append({
                "fixture": _fx_label(f), "uid": f.uid, "type": f.ftype.library_name, "beams": f.ftype.n_beams,
                "channels": [{"nr": c.index + 1, "dmx": f.address + c.index, "name": c.name, "type": c.type_name,
                              "beams": c.beams or "alle",
                              "presets": [p.as_dict() for p in c.presets] if len(c.presets) > 1 else None}
                             for c in f.ftype.channels],
                "same_type": [_fx_label(x) for x in pr.fixtures if x.ftype is f.ftype],
            })
        return _ok(res)
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_groups(project: str | None = None) -> str:
    """Fixture-Gruppen mit Mitgliedern."""
    try:
        pr = _load(project)
        return _ok({g.get("NAME"): [_fx_label(f) for f in pr.group_members(g)] for g in pr.groups()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_scene(scene: str, project: str | None = None, bank: str | None = None) -> str:
    """Inhalt einer Szene: Eigenschaften, statische Werte je Fixture, Steps, Effekte.

    scene: Name, UID oder "Bank.Szene" (z.B. "1.3").
    """
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        bi, si = pr.scene_index(s)
        res: dict[str, Any] = {
            "scene": f"{bi+1}.{si+1} {s.get('NAME')}", "bank": b.get("NAME"), "uid": s.get("DASUID"),
            "kind": _scene_kind(s),
            "fade_in_s": int(s.get("FADE_IN", "0")) / TIME_UNITS, "fade_out_s": int(s.get("FADE_OUT", "0")) / TIME_UNITS,
            "speed": s.get("SPEED"), "loop": s.get("LOOP_MODE", "0") != "1", "flash": s.get("FLASH") == "1",
            "ltp_priority": s.get("LTPPRIORITY"), "release_mode": s.get("RELEASE_MODE"),
            "driving_mode": DRIVING_NAMES.get(s.get("PLAY_TRIGGER", "0"), s.get("PLAY_TRIGGER")),
            "beat_division": s.get("PLAY_DIVISION"),
            "values": _values_readable(pr, pr.scene_values(s)),
        }
        racks = s.find("RACKS")
        if racks is not None:
            for r in racks.findall("RACK"):
                if r.get("TYPE") == "9":
                    res["steps"] = [{
                        "wait_s": int(st.get("WAITTIME", "0")) / TIME_UNITS, "fade_s": int(st.get("FADETIME", "0")) / TIME_UNITS,
                        "values": _values_readable(pr, pr.scene_values(s, st))}
                        for st in r.findall("STEPS/STEP")]
                else:
                    effs = []
                    for ef in r.findall("EFFECT"):
                        params = {p.get("ID"): p.get("VAL") or f"{len(p.findall('POINTS/POINT'))} Kurvenpunkte"
                                  for p in ef.findall("PARAMS/PARAM")}
                        effs.append({"effect": fxlib.effect_name(r.get("TYPE"), ef.get("ID")),
                                     "effect_type": ef.get("TYPE"), "id": ef.get("ID"),
                                     "duration_ms": ef.get("DURATION"), "params": params})
                    presets = []
                    for p in r.findall("PRESETS/PRESET"):
                        presets.append({"channel_index": p.get("SSLCHANNEL"), "preset": p.get("SSLPRESET"),
                                        "range": [p.get("MIN"), p.get("MAX")],
                                        "beams": len(p.findall("BEAMS/BEAM"))})
                    res.setdefault("effects", []).append({"rack_type": r.get("TYPE"), "effects": effs,
                                                          "targets": presets,
                                                          "beams": len(r.findall("BEAMS/BEAM"))})
        maps = []
        sc = pr.root.find("SHORTCUTS")
        if sc is not None:
            for m in sc.findall("SHORTCUT"):
                a = m.find("ACTION")
                if a is not None and a.get("TARGET") == s.get("DASUID"):
                    maps.append(f"{SHORTCUT_TYPES.get(int(m.get('TYPE')), m.get('TYPE'))}: {m.find('EVENT').get('DATA')}")
        res["mappings"] = maps
        return _ok(res)
    except Exception as e:
        return _err(e)


@mcp.tool()
def dmx_address_map(project: str | None = None, universe: int = 1) -> str:
    """Belegung eines DMX-Universums: belegte Bereiche je Fixture und freie Lücken."""
    try:
        pr = _load(project)
        used = sorted((f.address, f.address + f.ftype.n_channels - 1, _fx_label(f))
                      for f in pr.fixtures if f.universe == universe)
        free, cur = [], 1
        for a, e, _ in used:
            if a > cur:
                free.append(f"{cur}-{a-1}")
            cur = max(cur, e + 1)
        if cur <= 512:
            free.append(f"{cur}-512")
        return _ok({"used": [f"{a}-{e}: {n}" for a, e, n in used], "free": free})
    except Exception as e:
        return _err(e)


# ======================================================================= Szenen
@mcp.tool()
def create_bank(name: str, project: str | None = None, color: str | None = None) -> str:
    """Neue Szenen-Bank (Spalte im Live-Fenster) anlegen. color optional '#RRGGBB'."""
    try:
        pr = _load(project)
        pr.add_bank(name, ("#ff" + color.lstrip("#").lower()) if color else None)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def rename_bank(bank: str, new_name: str, project: str | None = None) -> str:
    """Bank umbenennen (bank: Name oder Nummer)."""
    try:
        pr = _load(project)
        pr.find_bank(bank).set("NAME", new_name)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def delete_bank(bank: str, project: str | None = None, confirm: bool = False) -> str:
    """Bank inkl. aller Szenen löschen. Erst mit confirm=true wird wirklich gelöscht."""
    try:
        pr = _load(project)
        b = pr.find_bank(bank)
        names = [s.get("NAME") for s in b.findall("SCENE")]
        if not confirm:
            return f"Würde Bank '{b.get('NAME')}' mit {len(names)} Szenen löschen: {names}. Mit confirm=true bestätigen."
        pr.delete_bank(b)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def create_scene(bank: str, name: str, values: dict | str, project: str | None = None,
                 fade_in: float | None = None, fade_out: float | None = None,
                 position: int | None = None, flash: bool | None = None,
                 ltp_priority: int | None = None, color: str | None = None,
                 loop: bool | None = None) -> str:
    """Neue statische Szene anlegen.

    values: {"<Fixture/Gruppe>": {"<Kanal>": Wert, ...}, ...}
      z.B. {"Bühne": {"dimmer": "80%", "focus": 200}, "Fluter": {"color": "#ff6000", "dimmer": 255}}
    fade_in/fade_out in Sekunden. position = Platz in der Bank (1-basiert, leer = ans Ende).
    Wenn die Bank nicht existiert, wird sie angelegt.
    Nutzerregeln: loop ist standardmäßig an; Strobe-Szenen ('strob' im Namen/Bank) werden Flash-Buttons.
    """
    try:
        pr = _load(project)
        try:
            b = pr.find_bank(bank)
        except DvcError:
            b = pr.add_bank(bank)
        loop, flash, note = _rule_defaults(name, bank, loop, flash)
        vals = pr.apply_spec({}, _parse_spec(values))
        attrs = _scene_attr_updates(fade_in, fade_out, None, loop, flash, ltp_priority, color)
        sc = pr.add_scene(b, name, vals, attrs, position)
        bi, si = pr.scene_index(sc)
        return (_save(pr) + f"\nSzene {bi+1}.{si+1} '{name}': "
                + _ok(_values_readable(pr, pr.scene_values(sc))) + note)
    except Exception as e:
        return _err(e)


@mcp.tool()
def update_scene(scene: str, project: str | None = None, bank: str | None = None,
                 values: dict | str | None = None, replace_values: bool = False,
                 new_name: str | None = None, fade_in: float | None = None, fade_out: float | None = None,
                 speed: float | None = None, loop: bool | None = None, flash: bool | None = None,
                 ltp_priority: int | None = None, color: str | None = None,
                 driving_mode: str | None = None, beat_division: int | None = None) -> str:
    """Szene ändern: Werte ergänzen/überschreiben (replace_values=true ersetzt alle statischen Werte),
    umbenennen, Fade (s), Speed (0-1), Loop, Flash, LTP-Priorität, Farbe des Buttons.
    driving_mode: time | beatgo (GO-Knopf springt zum nächsten Abschnitt) | bpm | pulse; beat_division = Abschnitte.
    Ein Kanal wird mit Wert "off" aus der Szene entfernt, eine Fixture komplett mit {"<Fixture>": "clear"}."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        if values is not None:
            base = {} if replace_values else pr.scene_values(s)
            pr.write_values(s, pr.apply_spec(base, _parse_spec(values)))
        if new_name:
            s.set("NAME", new_name)
        attrs = _scene_attr_updates(fade_in, fade_out, speed, loop, flash, ltp_priority, color)
        attrs.update(_driving_attrs(driving_mode, beat_division))
        for k, v in attrs.items():
            s.set(k, v)
        return _save(pr) + "\n" + _ok(_values_readable(pr, pr.scene_values(s)))
    except Exception as e:
        return _err(e)


@mcp.tool()
def create_step_scene(bank: str, name: str, steps: list | str, project: str | None = None,
                      loop: bool = True, fade_in: float | None = None, fade_out: float | None = None,
                      cumulative: bool = True, flash: bool | None = None, go_cues: bool = False) -> str:
    """Szene mit Steps (Lauflicht / Sequenz / Chase) anlegen.
    Nutzerregeln: loop ist standardmäßig an; Strobe-Szenen ('strob' im Namen/Bank) werden Flash-Buttons.

    go_cues=true: Theater-Cue-Liste – jeder Step ist ein Lichtwechsel, weitergeschaltet mit dem GO-Knopf
    von Daslight (Driving mode "Beat Go", Division = Anzahl Cues, jeder Cue-Abschnitt 30 min,
    "wait" wird ignoriert, "fade" = Überblendzeit in den Cue). Gebaut nach GO_FADE_RECIPE: echte
    Daslight-Fades, ein Step pro Cue. Szene starten, dann GO = nächster Cue.

    steps: Liste von {"values": {...wie create_scene...}, "wait": Sekunden, "fade": Sekunden}
    cumulative=true: jeder Step übernimmt die Werte des vorherigen und ändert nur das Angegebene.
    Beispiel Lauflicht: [{"values":{"#1":{"dimmer":255},"#2":{"dimmer":0}},"wait":0.5},
                         {"values":{"#1":{"dimmer":0},"#2":{"dimmer":255}},"wait":0.5}]
    """
    try:
        pr = _load(project)
        if isinstance(steps, str):
            steps = json.loads(steps)
        try:
            b = pr.find_bank(bank)
        except DvcError:
            b = pr.add_bank(bank)
        loop, flash, note = _rule_defaults(name, bank, loop, flash)
        attrs = _scene_attr_updates(fade_in, fade_out, None, loop, flash, None, None)
        if go_cues:
            attrs.update(_driving_attrs("beatgo", len(steps)))
        sc = pr.add_scene(b, name, None, attrs)
        built, prev = [], {}
        for i, st in enumerate(steps):
            vals = pr.apply_spec(prev if cumulative else {}, _parse_spec(st.get("values")))
            fade = float(st.get("fade", 0))
            if go_cues:
                built.append([vals, float(st.get("fade", 0))])   # Fade IN diesen Cue, unten umgerechnet
            else:
                built.append((vals, float(st.get("wait", 1)), fade))
            prev = vals
        if go_cues:
            # Echte Daslight-Fades (siehe GO_FADE_RECIPE): Fade(k) = Überblendung zu Cue k+1,
            # Wait(k) = 30 min - Fade(k-1), Lücken auffüllen damit nichts springt.
            vals = [v for v, _ in built]
            while _fill_for_fades(pr, vals):
                pass
            fin = [b2 for _, b2 in built[1:]] + [0.0]
            built, prevf = [], 0.0
            for v, f in zip(vals, fin):
                built.append((v, GO_HOLD_S - prevf, f))
                prevf = f
            sc.set("PAUSE", "0")
        pr.set_steps(sc, built)
        bi, si = pr.scene_index(sc)
        if go_cues:
            note += (f"\nGO-Cue-Liste: Driving mode Beat Go, {len(steps)} Cues mit echten Step-Fades (Pause aus). "
                     "Szene starten = Cue 1, jeder GO-Druck = nächster Cue (nicht im Edit-Blind-Modus).")
        return _save(pr) + f"\nStep-Szene {bi+1}.{si+1} '{name}' mit {len(built)} Steps angelegt." + note
    except Exception as e:
        return _err(e)


@mcp.tool()
def create_move_scene(bank: str, name: str, fixtures: str, shape: str, points: list | str,
                      project: str | None = None, values: dict | str | None = None, phasing: float = 0.25,
                      reverse: bool = False, duration: float = 5.0, speed: float | None = None,
                      fade_in: float | None = None, fade_out: float | None = None) -> str:
    """Moving-Head-Fahrt mit dem Effektgenerator (MOVE FX) – in Daslight später frei anpassbar.

    fixtures: z.B. "#16,#19,#18,#17" (Reihenfolge = Phasing-Reihenfolge) oder Gruppenname.
    shape: circle | line | curve | polygon. points: Pan/Tilt-Bahn als [[x,y],...] mit 0..1
      (Kreis: 4 Punkte links, unten, rechts, oben; Linie: Start, Ende).
    phasing: Versatz zwischen den Köpfen 0..1 (0 = alle gleich). duration: Zyklus in s.
    reverse: setzt den Daslight-Schalter "Symmetry" (Köpfe gespiegelt). Mehr Möglichkeiten: create_fx_scene.
    values: statischer Teil (Dimmer, Shutter, Frost …) wie bei create_scene – KEINE Steps in MH-Szenen
      (bewährtes Muster). Szene loopt (Standard).
    """
    try:
        pr = _load(project)
        if isinstance(points, str):
            points = json.loads(points)
        if isinstance(values, str):
            values = json.loads(values)
        fx = []
        for ref in fixtures.split(","):
            for f in pr.resolve_fixtures(ref.strip()):
                if f not in fx:
                    fx.append(f)
        if not fx:
            raise DvcError(f"Keine Fixtures für '{fixtures}'")
        try:
            b = pr.find_bank(bank)
        except DvcError:
            b = pr.add_bank(bank)
        loop, flash, note = _rule_defaults(name, bank, None, None)
        vals = pr.apply_spec({}, _parse_spec(values)) if values else None
        sc = pr.add_scene(b, name, vals, _scene_attr_updates(fade_in, fade_out, speed, loop, flash, None, None))
        pr.add_move_effect(sc, fx, shape, [tuple(map(float, p)) for p in points], phasing, reverse,
                           int(round(duration * 1000)))
        bi, si = pr.scene_index(sc)
        return _save(pr) + f"\nMove-Szene {bi+1}.{si+1} '{name}': {shape}, {len(fx)} Köpfe, Phasing {phasing}" + note
    except Exception as e:
        return _err(e)


# ======================================================================= FX-Generatoren
def _fixture_list(pr: Project, refs: str | list) -> list:
    out = []
    for ref in (refs.split(",") if isinstance(refs, str) else refs):
        for f in pr.resolve_fixtures(str(ref).strip()):
            if f not in out:
                out.append(f)
    if not out:
        raise DvcError(f"Keine Fixtures für '{refs}'")
    return out


def _level(v, default: float) -> float:
    """0..255 / '50%' / 0..1-Kommazahl → 0..1."""
    if v is None:
        return default
    if isinstance(v, str):
        s = v.strip()
        if s.endswith("%"):
            return max(0.0, min(1.0, float(s[:-1].replace(",", ".")) / 100))
        v = float(s.replace(",", "."))
    v = float(v)
    return max(0.0, min(1.0, v / 255 if v > 1 else v))


def _channel_for(ft, key: str):
    from .dvc import TYPE_ALIASES
    k = key.strip().lower()
    for c in ft.channels:
        if c.name.lower() == k:
            return c
    if k in TYPE_ALIASES:
        cs = ft.channels_of_type(TYPE_ALIASES[k])
        if cs:
            return cs[0]
    for c in ft.channels:
        if k in c.name.lower():
            return c
    return None


def _build_features(pr: Project, fixtures: list, feats: list) -> tuple[list[dict], list[str]]:
    """features: ["dimmer", "red", {"channel": "Strobe", "min": 0, "max": 255, "preset": "..."} …].
    "dimmer" = Daslights generisches Dimmer-Feature (auch virtueller Dimmer bei RGB-Lampen ohne Dimmerkanal);
    alles andere wird pro Gerätetyp auf den passenden Kanal gelegt (Geräte ohne den Kanal werden übersprungen)."""
    out, notes = [], []
    for f in feats:
        d = {"channel": f} if isinstance(f, str) else dict(f)
        key = str(d.get("channel") or d.get("feature") or "").strip()
        lo, hi = _level(d.get("min"), 0.0), _level(d.get("max"), 1.0)
        gen = fxlib.GENERIC_FEATURES.get(key.lower()) if not d.get("specific") else None
        if gen is not None:
            if gen in fxlib.GENERIC_RANGE and d.get("min") is None and d.get("max") is None:
                lo, hi = fxlib.GENERIC_RANGE[gen]
            beams = [(fx, b) for fx in fixtures for b in range(fx.ftype.n_beams)]
            out.append({"fixture_type": "", "channel": -1, "preset": gen, "min": lo, "max": hi, "beams": beams})
            continue
        by_type: dict[str, list] = {}
        for fx in fixtures:
            by_type.setdefault(fx.ftype.uid, []).append(fx)
        hit = False
        for uid, fxs in by_type.items():
            ft = fxs[0].ftype
            ch = _channel_for(ft, key)
            if ch is None:
                continue
            hit = True
            pidx = 0
            if d.get("preset") is not None and ch.presets:
                p = ch.preset_by_name(str(d["preset"]))
                if p is not None:
                    pidx = ch.presets.index(p)
            beams = [(fx, b) for fx in fxs for b in (ch.beams or [0])]
            out.append({"fixture_type": uid, "channel": ch.index, "preset": pidx, "min": lo, "max": hi,
                        "beams": beams})
        if not hit:
            notes.append(f"Feature '{key}' gibt es bei keiner der Fixtures")
    return out, notes


def _add_effect(pr: Project, sc, spec: dict) -> str:
    gen = fxlib.GEN_ALIASES.get(fxlib.norm_key(spec.get("generator", spec.get("type", ""))))
    if not gen:
        raise DvcError(f"generator unbekannt: {spec.get('generator')} (color, value, curve, chaser, move, mapping, color_map)")
    rack_type, eff_type, _ = fxlib.GENERATORS[gen]
    ids = fxlib.ids_for(gen)
    eff = fxlib.norm_key(spec.get("effect") or spec.get("shape") or next(iter(ids)))
    eff = {"sine": "sinus", "sin": "sinus", "knightrider": "knight_rider", "randomfill": "random_fill",
           "tangeant": "tangent", "kreis": "circle", "linie": "line", "kurve": "curve"}.get(eff, eff)
    if eff not in ids:
        raise DvcError(f"Effekt '{eff}' gibt es bei {gen} nicht. Möglich: {', '.join(ids)}")
    fixtures = _fixture_list(pr, spec.get("fixtures", "*"))
    beams = pr.beam_list(fixtures, "first" if gen == "move" or spec.get("beams") == "first" else None)
    params: list[tuple] = []
    user = {fxlib.norm_key(k): v for k, v in (spec.get("params") or {}).items()}
    if "reverse" in user and "symmetry" not in user:
        user["symmetry"] = user.pop("reverse")
    for k in ("phasing", "rate", "size", "phase", "offset", "symmetry", "transform", "grayscale", "rotation"):
        if k in spec and k not in user:
            user[k] = spec[k]
    if "reverse" in spec and "symmetry" not in user:
        user["symmetry"] = spec["reverse"]
    notes = []
    # Palette / Werte
    if gen in ("color", "color_map", "value", "mapping"):
        if gen in ("color", "color_map"):
            cols = spec.get("colors") or ["rot", "orange", "gelb", "grün", "cyan", "blau", "violett", "magenta"]
            pal = [tuple(c / 255 for c in parse_color(str(c))) for c in cols]
        else:
            vals = spec.get("values") or [255, 128, 0]
            pal = [(_level(v, 0),) * 3 for v in vals]
        params.append((1, 4, pal))
    if gen == "move" or (gen == "curve" and eff == "custom"):
        pts = spec.get("points")
        if isinstance(pts, str):
            pts = json.loads(pts)
        if not pts:
            raise DvcError("points fehlt (Move FX: Pan/Tilt-Bahn 0..1, Custom Curve: [[t,wert],…] 0..1)")
        params.append((1, 5, [tuple(map(float, p)) for p in pts]))
    for name, pid, ptype, default in fxlib.param_schema(gen, eff):
        v = user.pop(name, default)
        if v is None:
            continue
        if ptype in (0, 1) and isinstance(v, bool):
            v = int(v)
        params.append((pid, ptype, v))
    if user:
        notes.append(f"unbekannte Parameter ignoriert: {list(user)}")
    params.sort(key=lambda p: p[0])
    feats = None
    if gen in ("value", "curve", "chaser", "mapping"):
        fl = spec.get("features") or ["dimmer"]
        feats, n2 = _build_features(pr, fixtures, fl if isinstance(fl, list) else [fl])
        notes += n2
        if not feats:
            raise DvcError("Keine gültigen Features – z.B. features=['dimmer'] oder [{'channel':'Strobe'}]")
    mapping = fxlib.new_mapping_rect(**(spec.get("rect") or {})) if gen in ("mapping", "color_map") else None
    pr.add_fx_rack(sc, rack_type, eff_type, ids[eff], params, beams, feats, mapping,
                   int(round(float(spec.get("duration", 5)) * 1000)))
    return f"{gen}:{eff} auf {len(beams)} Beams" + (f" ({'; '.join(notes)})" if notes else "")


def _effects_arg(effects) -> list[dict]:
    if isinstance(effects, str):
        effects = json.loads(effects)
    if isinstance(effects, dict):
        effects = [effects]
    return effects


@mcp.tool()
def fx_catalog(generator: str | None = None) -> str:
    """Alle Daslight-Effektgeneratoren mit Effekten, Parametern (Name, Standard) und Einsatz-Tipps.
    Vor dem Bauen von Effekt-Szenen ansehen. generator optional (color, value, curve, chaser, move, mapping, color_map)."""
    tips = {
        "curve": "ERSTE WAHL für Dimmer-/Kanal-Bewegung: Sinus = atmen/pulsen, Ramp/Inverse Ramp = Sägezahn-Lauf, "
                 "Square = hart an/aus, Strobe = Blitzen, Random = Flackern, Pulse = kurzer Schlag, custom = eigene Kurve "
                 "(points [[t,wert]] – z.B. Blitzmuster). phasing 0..1 verteilt die Welle über die Fixtures "
                 "(1/Anzahl = Lauflicht-Welle). rate = Wellen pro Zyklus, size = Hub, offset = Grundhelligkeit. "
                 "Features: 'dimmer' (generisch, auch RGB ohne Dimmer) oder Kanal z.B. {'channel':'red','min':0,'max':255}.",
        "color": "Farbverläufe über Pixel/Lampen in der angegebenen Reihenfolge: rainbow (Farbband läuft durch), "
                 "sweep (Farbe für Farbe wischt durch), knight_rider (Punkt hin/her), sparkle (Glitzern), "
                 "random_fill (füllt zufällig), plasma/perlin (organisch wabernd), burst (von der Mitte nach außen). "
                 "colors = eigene Palette (z.B. ['rot','schwarz'] für rote Lauflichter).",
        "value": "Wie Color FX, aber als Werte (Helligkeit) auf Features: values=[255,0] Palette. Gut für "
                 "Dimmer-Lauflichter mit Knight Rider/Sweep/Sparkle bei Lampen, deren Farbe statisch bleiben soll.",
        "chaser": "Klassisches Lauflicht: pixels_on Lampen an, läuft über die Liste; fading=weich, one_way=nur eine Richtung.",
        "move": "Moving-Head-Bahnen: circle (4 Punkte), line (2), curve/polygon (beliebig). phasing = Versatz der Köpfe.",
        "mapping": "Wie Value FX, aber über die 2D-Plan-Positionen (Rechteck rect={x,y,sx,sy}).",
        "color_map": "Wie Color FX über die 2D-Plan-Positionen.",
    }
    out = {}
    for g, (rt, et, desc) in fxlib.GENERATORS.items():
        if generator and fxlib.GEN_ALIASES.get(fxlib.norm_key(generator)) != g:
            continue
        effs = {}
        for e in fxlib.ids_for(g):
            effs[e] = {n: d for n, _pid, _t, d in fxlib.param_schema(g, e)}
        out[g] = {"beschreibung": desc, "tipp": tips.get(g, ""), "effekte": effs}
    out["szene"] = ("Szenen-Tempo: speed (0.5 = normal, 1 = doppelt, 0.25 = halb) bei create_fx_scene/update_scene. "
                    "Statische Werte (values) + Effekte mischen sich: z.B. Farbe statisch, Dimmer per Curve FX. "
                    "Mehrere Effekte pro Szene sind möglich. Für exakte Choreografien (Blitzfolgen, Cues) Steps nutzen.")
    return _ok(out)


@mcp.tool()
def create_fx_scene(bank: str, name: str, effects: list | dict | str, project: str | None = None,
                    values: dict | str | None = None, speed: float | None = None,
                    fade_in: float | None = None, fade_out: float | None = None,
                    flash: bool | None = None, loop: bool | None = None, position: int | None = None,
                    relative: bool = False) -> str:
    """Szene mit Daslight-Effektgeneratoren anlegen (bevorzugt vor Steps – läuft flüssig und ist in Daslight
    frei anpassbar). Erst fx_catalog ansehen.

    effects: Liste von Effekten, je {"generator": color|value|curve|chaser|move|mapping|color_map,
      "effect": z.B. rainbow/sinus/knight_rider/circle, "fixtures": "#23-29" (Reihenfolge = Pixel-/Phasing-
      Reihenfolge, Gruppen ok), "params": {…siehe fx_catalog…}, sowie je nach Generator:
      "colors": ["rot","#00ff00",…] (color/color_map), "values": [255,0] (value/mapping),
      "features": ["dimmer"] oder [{"channel":"red","min":0,"max":255}] (value/curve/chaser/mapping),
      "points": [[x,y],…] (move; curve mit effect "custom"), Kurzformen "phasing", "rate", "size", "offset"}.
    values: statischer Teil wie create_scene (z.B. Farbe, Shutter offen), mischt sich mit den Effekten.
    speed: Szenen-Tempo (0.5 = normal). relative=true: "Attribute value Relative" – Effekte addieren sich zu den
    vorhandenen Werten statt sie zu ersetzen. Nutzerregeln: loop an, Strobe-Namen → Flash-Button.
    Beispiel Atmen: {"generator":"curve","effect":"sinus","fixtures":"#23-29","phasing":0.14,"features":["dimmer"]}
    """
    try:
        pr = _load(project)
        try:
            b = pr.find_bank(bank)
        except DvcError:
            b = pr.add_bank(bank)
        loop, flash, note = _rule_defaults(name, bank, loop, flash)
        vals = pr.apply_spec({}, _parse_spec(values)) if values else None
        attrs = _scene_attr_updates(fade_in, fade_out, speed, loop, flash, None, None)
        if relative:
            attrs["ATTRIBUTEVALUE_MODE"] = "1"
        sc = pr.add_scene(b, name, vals, attrs, position)
        res = [_add_effect(pr, sc, e) for e in _effects_arg(effects)]
        bi, si = pr.scene_index(sc)
        return _save(pr) + f"\nFX-Szene {bi+1}.{si+1} '{name}': " + "; ".join(res) + note
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_fx_to_scene(scene: str, effects: list | dict | str, project: str | None = None,
                    bank: str | None = None, replace_effects: bool = False) -> str:
    """Effekte (wie create_fx_scene) an eine bestehende Szene hängen. replace_effects=true entfernt vorher alle
    vorhandenen Effekt-Racks (Steps/Timeline bleiben)."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        if replace_effects:
            racks = s.find("RACKS")
            for r in list(racks if racks is not None else []):
                if r.get("TYPE") not in ("1", "9"):
                    racks.remove(r)
        res = [_add_effect(pr, s, e) for e in _effects_arg(effects)]
        return _save(pr) + f"\n'{s.get('NAME')}': " + "; ".join(res)
    except Exception as e:
        return _err(e)


@mcp.tool()
def update_fx(scene: str, effect_index: int = 1, project: str | None = None, bank: str | None = None,
              params: dict | str | None = None, colors: list | None = None, remove: bool = False) -> str:
    """Parameter eines vorhandenen Effekts ändern (effect_index = 1. 2. … Effekt-Rack der Szene, wie get_scene
    sie listet). params mit Namen aus fx_catalog, colors = neue Palette, remove=true löscht den Effekt."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        racks = [r for r in s.findall("RACKS/RACK") if r.get("TYPE") not in ("1", "9")]
        if not 1 <= effect_index <= len(racks):
            raise DvcError(f"Szene hat {len(racks)} Effekte")
        r = racks[effect_index - 1]
        if remove:
            s.find("RACKS").remove(r)
            return _save(pr)
        ef = r.find("EFFECT")
        name = fxlib.effect_name(r.get("TYPE"), ef.get("ID"))
        gen, eff = name.split(":")
        schema = {n: (pid, t) for n, pid, t, _ in fxlib.param_schema(gen, eff)}
        ps = ef.find("PARAMS")
        if isinstance(params, str):
            params = json.loads(params)
        for k, v in (params or {}).items():
            k = fxlib.norm_key(k)
            if k not in schema:
                raise DvcError(f"Parameter '{k}' gibt es bei {name} nicht: {list(schema)}")
            pid, t = schema[k]
            old = next((p for p in ps.findall("PARAM") if p.get("ID") == str(pid)), None)
            if old is not None:
                ps.remove(old)
            fxlib.add_param(ps, pid, t, v)
        if colors:
            old = next((p for p in ps.findall("PARAM") if p.get("ID") == "1"), None)
            if old is not None:
                ps.remove(old)
            fxlib.add_param(ps, 1, 4, [tuple(c / 255 for c in parse_color(str(c))) for c in colors])
        items = sorted(ps.findall("PARAM"), key=lambda p: int(p.get("ID")))
        for p in list(ps):
            ps.remove(p)
        ps.extend(items)
        ps.set("NB", str(len(items)))
        return _save(pr) + f"\n{name} aktualisiert."
    except Exception as e:
        return _err(e)


def _audio_duration(path: str) -> float:
    import subprocess
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


@mcp.tool()
def create_super_scene(bank: str, name: str, blocks: list | str, project: str | None = None,
                       grid_bpm: float = 120, loop: bool = True, replace: bool = True) -> str:
    """Superszene (Daslight-Timeline) anlegen: Szenen und Audiodateien auf Spuren, z.B. Song + Lichtshow.

    blocks: Liste von {"scene": "<Szene/Bank.Szene>"} oder {"audio": "<Pfad zur mp3/wav>"} mit optional
      "start" (s, Standard 0), "end" (s, Standard = Länge der Szene bzw. des Audios), "fade_in"/"fade_out" (s),
      "track" (Spur, Standard: Audio 0, Szenen 1), "loop" (Block wiederholen, Standard false).
    Audio wird NICHT ans Tempo-Raster angepasst (CONFORM_TO_TEMPO=0) und spielt in Originaltempo.
    Die Superszene selbst loopt nach Nutzerregel (loop=true). replace=true ersetzt gleichnamige Superszene.
    """
    try:
        pr = _load(project)
        if isinstance(blocks, str):
            blocks = json.loads(blocks)
        try:
            b = pr.find_bank(bank)
        except DvcError:
            b = pr.add_bank(bank)
        if replace:
            for s in list(b.findall("SCENE")):
                if s.get("NAME") == name:
                    pr.delete_scene(b, s)
        tracks: dict[int, list[dict]] = {}
        end_max = 0.0
        for blk in blocks:
            start = float(blk.get("start", 0))
            if "audio" in blk:
                p = blk["audio"]
                if not Path(p).exists():
                    raise DvcError(f"Audiodatei nicht gefunden: {p}")
                end = float(blk["end"]) if "end" in blk else start + _audio_duration(p)
                d = {"kind": "audio", "name": Path(p).stem, "path": p, "bpm": blk.get("bpm", grid_bpm)}
                tr = int(blk.get("track", 0))
            else:
                _, sc = pr.find_scene(str(blk["scene"]), blk.get("bank"))
                length = pr.scene_duration(sc)
                end = float(blk["end"]) if "end" in blk else start + (length or 10.0)
                d = {"kind": "scene", "name": sc.get("NAME"), "scene_uid": sc.get("DASUID")}
                tr = int(blk.get("track", 1))
            d.update({"start": start, "end": end, "fade_in": blk.get("fade_in", 0),
                      "fade_out": blk.get("fade_out", 0), "loop": blk.get("loop", False)})
            tracks.setdefault(tr, []).append(d)
            end_max = max(end_max, end)
        n = max(tracks) + 1 if tracks else 0
        track_list = [sorted(tracks.get(i, []), key=lambda x: x["start"]) for i in range(n)]
        loop, _, note = _rule_defaults(name, bank, loop, False)
        sc = pr.add_scene(b, name, None, _scene_attr_updates(0, 0, None, loop, False, None, None))
        pr.set_timeline(sc, track_list, end_max, grid_bpm)
        bi, si = pr.scene_index(sc)
        return (_save(pr) + f"\nSuperszene {bi+1}.{si+1} '{name}': {sum(map(len, track_list))} Blöcke, "
                f"{end_max:.2f} s." + note)
    except Exception as e:
        return _err(e)


@mcp.tool()
def duplicate_scene(scene: str, new_name: str, project: str | None = None, bank: str | None = None,
                    target_bank: str | None = None) -> str:
    """Szene kopieren (inkl. Effekte/Steps), optional in eine andere Bank."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        tb = pr.find_bank(target_bank) if target_bank else None
        pr.duplicate_scene(b, s, new_name, tb)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def move_scene(scene: str, target_bank: str, project: str | None = None, bank: str | None = None,
               position: int | None = None) -> str:
    """Szene in eine (andere) Bank / an eine Position verschieben. Mappings werden mitgeführt."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        pr.move_scene(b, s, pr.find_bank(target_bank), position)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def delete_scene(scene: str, project: str | None = None, bank: str | None = None, confirm: bool = False) -> str:
    """Szene löschen (inkl. ihrer Mappings). Erst mit confirm=true wird gelöscht."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        if not confirm:
            return f"Würde Szene '{s.get('NAME')}' aus Bank '{b.get('NAME')}' löschen. Mit confirm=true bestätigen."
        pr.delete_scene(b, s)
        return _save(pr)
    except Exception as e:
        return _err(e)


# ======================================================================= Gruppen
@mcp.tool()
def create_group(name: str, fixtures: list[str] | str, project: str | None = None) -> str:
    """Fixture-Gruppe anlegen. fixtures: Liste von Referenzen, z.B. ["#1-4", "vega dusk bsw 230w"]."""
    try:
        pr = _load(project)
        refs = [fixtures] if isinstance(fixtures, str) else fixtures
        fx = []
        for r in refs:
            for f in pr.resolve_fixtures(r):
                if f not in fx:
                    fx.append(f)
        pr.add_group(name, fx)
        return _save(pr) + f"\nGruppe '{name}': " + ", ".join(_fx_label(f) for f in fx)
    except Exception as e:
        return _err(e)


@mcp.tool()
def update_group(group: str, project: str | None = None, fixtures: list[str] | None = None,
                 new_name: str | None = None, delete: bool = False) -> str:
    """Gruppe ändern: Mitglieder ersetzen (fixtures), umbenennen oder löschen (delete=true)."""
    try:
        pr = _load(project)
        g = next((x for x in pr.groups() if x.get("NAME", "").lower() == group.lower()), None)
        if g is None:
            raise DvcError(f"Gruppe '{group}' nicht gefunden")
        if delete:
            pr.root.find("FIXTUREGROUPS").remove(g)
            return _save(pr)
        if fixtures is not None:
            fx = []
            for r in fixtures:
                for f in pr.resolve_fixtures(r):
                    if f not in fx:
                        fx.append(f)
            pr.set_group_members(g, fx)
        if new_name:
            g.set("NAME", new_name)
        return _save(pr)
    except Exception as e:
        return _err(e)


# ======================================================================= Patch
@mcp.tool()
def list_fixture_types(search: str | None = None) -> str:
    """Fixture-Typen, die als Vorlage zum Patchen verfügbar sind (aus allen bekannten Projekten).

    Die Daslight-Bibliothek (ScanLibrary) ist verschlüsselt – neue, noch nie benutzte Gerätetypen müssen
    einmal in Daslight selbst gepatcht werden; danach stehen sie hier zur Verfügung.
    """
    try:
        libs = library_types_from(_all_project_files())
        out = []
        for name, lib in sorted(libs.items()):
            if search and search.lower() not in name.lower():
                continue
            mode = lib.find(".//SSLMODE")
            chans = [c.get("SSLCHANNELNAME") for c in mode.findall("SSLCHANNEL")] if mode is not None else []
            out.append(f"{name} ({len(chans)}ch): {', '.join(chans)}")
        return _ok(out)
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_fixtures(fixture_type: str, address: int, project: str | None = None, universe: int = 1,
                 count: int = 1, name: str | None = None, gap: int = 0) -> str:
    """Fixtures patchen. fixture_type: Name/Teil aus list_fixture_types. address: Startadresse (1-512).
    count: Anzahl, fortlaufend adressiert (gap = freie Kanäle dazwischen). Prüft Adresskonflikte."""
    try:
        pr = _load(project)
        libs = library_types_from([pr.path] + _all_project_files())
        cand = [n for n in libs if fixture_type.lower() == n.lower()] or \
               [n for n in libs if fixture_type.lower() in n.lower()]
        if not cand:
            raise DvcError(f"Typ '{fixture_type}' unbekannt. list_fixture_types nutzen.")
        if len(cand) > 1 and not any(c.lower() == fixture_type.lower() for c in cand):
            raise DvcError(f"Typ mehrdeutig: {cand}")
        lib = libs[cand[0]]
        nm = name or Path(cand[0]).stem.lower()
        created = pr.add_fixtures(lib, nm, universe, address, count, gap)
        return _save(pr) + "\nNeu: " + ", ".join(_fx_label(f) for f in created)
    except Exception as e:
        return _err(e)


@mcp.tool()
def edit_fixture(fixture: str, project: str | None = None, new_name: str | None = None,
                 address: int | None = None, universe: int | None = None) -> str:
    """Fixture umbenennen oder umadressieren (genau eine Fixture, z.B. '#5')."""
    try:
        pr = _load(project)
        fx = pr.resolve_fixtures(fixture)
        if len(fx) != 1 and (address is not None or universe is not None):
            raise DvcError(f"'{fixture}' trifft {len(fx)} Fixtures – zum Umadressieren genau eine angeben (#n).")
        for f in fx:
            if new_name:
                pr.rename_fixture(f, new_name)
            if address is not None or universe is not None:
                pr.readdress_fixture(f, universe or f.universe, address or f.address)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def remove_fixture(fixture: str, project: str | None = None, confirm: bool = False) -> str:
    """Fixture(s) aus dem Patch entfernen (inkl. Werte in allen Szenen und Gruppen). confirm=true nötig."""
    try:
        pr = _load(project)
        fx = pr.resolve_fixtures(fixture)
        if not confirm:
            return "Würde entfernen: " + ", ".join(_fx_label(f) for f in fx) + ". Mit confirm=true bestätigen."
        for f in list(fx):
            pr.remove_fixture(f)
        return _save(pr)
    except Exception as e:
        return _err(e)


# ======================================================================= Mappings
@mcp.tool()
def list_mappings(project: str | None = None) -> str:
    """Alle Tastatur-/MIDI-/OSC-/Touch-Zuordnungen im Projekt mit Ziel."""
    try:
        pr = _load(project)
        names = {s.get("DASUID"): f"Szene '{s.get('NAME')}'" for _, s in pr.all_scenes()}
        names.update({g.get("DASUID"): f"Gruppe '{g.get('NAME')}'" for g in pr.groups()})
        names.update({b.get("DASUID"): f"Bank '{b.get('NAME')}'" for b in pr.banks()})
        out = []
        sc = pr.root.find("SHORTCUTS")
        if sc is not None:
            for m in sc.findall("SHORTCUT"):
                a, ev = m.find("ACTION"), m.find("EVENT")
                out.append(f"{SHORTCUT_TYPES.get(int(m.get('TYPE')), m.get('TYPE'))} '{ev.get('DATA') if ev is not None else ''}'"
                           f" → Aktion {a.get('TYPE')} {names.get(a.get('TARGET'), a.get('TARGET') or '')}"
                           f" [{a.get('TARGETINDEX')}]")
        return _ok(out)
    except Exception as e:
        return _err(e)


@mcp.tool()
def map_scenes_to_osc(project: str | None = None, prefix: str = OSC_PREFIX) -> str:
    """Legt für JEDE Szene ein OSC-Mapping an: <prefix>/<Bank>/<Szene> (1-basiert), z.B. /dl/1/3.
    Danach kann trigger_scene die Szenen live in Daslight schalten (OSC-Eingang muss in Daslight aktiv sein).
    Vorhandene Mappings mit diesem Prefix werden ersetzt."""
    try:
        pr = _load(project)
        pr.remove_shortcuts(kind=3, prefix=prefix + "/")
        n = 0
        for bi, b in enumerate(pr.banks(), 1):
            for si, s in enumerate(b.findall("SCENE"), 1):
                pr.add_scene_shortcut(s, 3, f"{prefix}/{bi}/{si}:1")
                n += 1
        return _save(pr) + f"\n{n} OSC-Mappings angelegt ({prefix}/<bank>/<szene>)."
    except Exception as e:
        return _err(e)


@mcp.tool()
def map_scene(scene: str, kind: str, event: str, project: str | None = None, bank: str | None = None) -> str:
    """Einzelnes Mapping für eine Szene anlegen.

    kind: "keyboard" (event = Taste, z.B. "a"), "midi" (event = "status:kanal:note:wert:Gerät",
    z.B. "144:0:56:127:APC mini mk2" für Note-On Note 56 Kanal 1), "osc" (event = "/adresse:1").
    """
    try:
        kinds = {"keyboard": 0, "tastatur": 0, "midi": 1, "osc": 3}
        k = kinds.get(kind.lower())
        if k is None:
            raise DvcError("kind muss keyboard, midi oder osc sein")
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        extra = None
        if k == 1:
            parts = event.split(":")
            if len(parts) >= 5:
                extra = {"PRECISION": "0", "DEVICEOUT": parts[4]}
        pr.add_scene_shortcut(s, k, event, extra)
        return _save(pr)
    except Exception as e:
        return _err(e)


# Daslight-Aktionsnummern (ACTION TYPE), ausgelesen aus der Namens-Tabelle in "Daslight 5.exe" (5.0.6, 2026-11-10)
# und gegengeprüft mit vorhandenen Mappings (107 Scene Play, 151 Bank Next).
ACTION_TYPES = {
    "turn_beam_off": 19, "turn_beam_on": 20, "center_beam": 21, "reset_all_fixtures": 22,
    "reset_selected_fixtures": 23, "master_speed": 50, "master_show_next": 51, "master_show_previous": 52,
    "master_show_pause": 53, "go": 54, "bpm_tap": 55, "pulse_threshold": 56, "master_show_stop": 57,
    "scene_dimmer": 100, "scene_speed": 101, "scene_phase": 102, "scene_size": 103, "scene_progress": 104,
    "scene_next": 105, "scene_previous": 106, "scene_play": 107, "scene_play_forwards": 108,
    "scene_play_backwards": 110, "scene_play_back_forth": 111, "fade_speed": 112,
    "bank_pause": 150, "bank_next": 151, "bank_previous": 152,
    "mixer_reset": 230, "mixer_dimmer": 231, "mixer_blackout": 235, "mixer_strobe": 236, "mixer_full": 237,
    "mixer_flash": 239,
}
SCENE_ACTIONS = {100, 101, 102, 103, 104, 105, 106, 107, 108, 110, 111}
BANK_ACTIONS = {150, 151, 152}


@mcp.tool()
def map_action(kind: str, event: str, action: str, project: str | None = None,
               scene: str | None = None, bank: str | None = None, fader: bool = False,
               flash: bool | None = None, led_off: str | None = None, led_on: str | None = None) -> str:
    """Taste/MIDI/OSC-Mapping mit beliebiger Daslight-Aktion anlegen (ersetzt gleiches Event).

    kind: keyboard | midi | osc. event: wie map_scene, MIDI "status:kanal:nr:wert:Gerät",
      z.B. Note "144:0:56:127:APC mini mk2", Fader/CC "176:0:48:1:APC mini mk2".
    action: go (GO-Knopf), scene_play, scene_dimmer, scene_next, bank_next, bpm_tap, mixer_blackout …
      (Liste: ACTION_TYPES) oder Zahl. Szenen-Aktionen brauchen scene, Bank-Aktionen bank.
    fader=true: Regler-Modus (CMODE=1, Wert folgt dem Fader) – z.B. "Full" auf Fader 1.
    flash: Taste nur solange gedrückt (Standard: true bei globalen Aktionen wie GO).
    led_off/led_on: MIDI-Rückmeldung (z.B. APC: "144:2:56:9" / "144:6:56:3"); Gerät wird ergänzt.
    """
    try:
        kinds = {"keyboard": 0, "tastatur": 0, "midi": 1, "osc": 3}
        k = kinds.get(kind.lower())
        if k is None:
            raise DvcError("kind muss keyboard, midi oder osc sein")
        a = str(action).lower().replace(" ", "_")
        t = int(a) if a.isdigit() else ACTION_TYPES.get(a)
        if t is None:
            raise DvcError(f"Aktion unbekannt: {action}. Möglich: {', '.join(ACTION_TYPES)}")
        pr = _load(project)
        sc = pr.shortcuts()
        for s in list(sc.findall("SHORTCUT")):
            ev = s.find("EVENT")
            if s.get("TYPE") == str(k) and ev is not None and ev.get("DATA") == event:
                sc.remove(s)
        act = {"TYPE": str(t)}
        desc = f"Aktion {t}"
        if t in SCENE_ACTIONS:
            if not scene:
                raise DvcError("Diese Aktion braucht scene")
            b, s = pr.find_scene(scene, bank)
            bi, si = pr.scene_index(s)
            act.update({"TARGET": s.get("DASUID"), "TARGETINDEX": str(bi * 1000 + si)})
            desc += f" → Szene {bi+1}.{si+1} {s.get('NAME')}"
        elif t in BANK_ACTIONS:
            if not bank:
                raise DvcError("Diese Aktion braucht bank")
            b = pr.find_bank(bank)
            act.update({"TARGET": b.get("DASUID"), "TARGETINDEX": "0"})
            desc += f" → Bank {b.get('NAME')}"
        else:
            act["TARGETINDEX"] = "-1"
        if flash is None:
            flash = t not in SCENE_ACTIONS and not fader
        settings = {"SMODE": "1" if fader and t != 107 else "0", "CMODE": "1" if fader else "0",
                    "TMODE": "0", "MIN": "0", "MAX": "1", "INC": "0.001", "LOOP": "0",
                    "FLASH": "1" if flash else "0", "INV": "0"}
        if k == 0:
            settings["XY"] = "0"
        if k == 1:
            dev = event.split(":")[4] if len(event.split(":")) >= 5 else "All"
            settings.update({"PRECISION": "0", "DEVICEOUT": dev})
            if led_off:
                settings["OUT"] = led_off if led_off.count(":") >= 4 else f"{led_off}:{dev}"
            if led_on:
                settings["OUT1"] = led_on if led_on.count(":") >= 4 else f"{led_on}:{dev}"
        sh = ET.SubElement(sc, "SHORTCUT", {"TYPE": str(k)})
        ET.SubElement(sh, "EVENT", {"DATA": event})
        ET.SubElement(sh, "ACTION", act)
        ET.SubElement(sh, "SETTINGS", settings)
        return _save(pr) + f"\nMapping {kind} '{event}': {desc}"
    except Exception as e:
        return _err(e)


@mcp.tool()
def press_go(project: str | None = None) -> str:
    """GO-Knopf von Daslight live drücken (per OSC "/dl/go" → Aktion 54). Legt das OSC-Mapping an,
    falls es fehlt (dann einmal reload_in_daslight nötig). Schaltet laufende GO-Cue-Szenen weiter."""
    try:
        pr = _load(project)
        sc = pr.root.find("SHORTCUTS")
        has = sc is not None and any(m.get("TYPE") == "3" and m.find("EVENT") is not None
                                     and m.find("EVENT").get("DATA") == f"{OSC_PREFIX}/go:1"
                                     for m in sc.findall("SHORTCUT"))
        if not has:
            return (map_action("osc", f"{OSC_PREFIX}/go:1", "go", project=project)
                    + "\nOSC-GO angelegt – jetzt reload_in_daslight, dann press_go erneut.")
        r = live.osc_send(f"{OSC_PREFIX}/go", 1.0)
        live.osc_send(f"{OSC_PREFIX}/go", 0.0)
        return r
    except Exception as e:
        return _err(e)


@mcp.tool()
def go_fade_recipe() -> str:
    """Anleitung: GO-Cue-Szene MIT Fade von Hand in Daslight bauen (ohne Skript) – für den Nutzer erklären."""
    return GO_FADE_RECIPE


GO_FADE_MAX_WAIT = 2   # alte generierte Fade-Zwischen-Steps: WAITTIME <= 2 (0,08 s) und FADETIME 0
_INTENSITY_NO_DIMMER = {25, 26, 27, 31, 43, 44, 45, 46}


def _is_intensity(fx, c) -> bool:
    has_dim = bool(fx.ftype.channels_of_type(7))
    return c.type == 7 or (not has_dim and c.type in _INTENSITY_NO_DIMMER)


def _fill_for_fades(pr: Project, vals: list[dict]) -> int:
    """Daslight kann nur zwischen GESETZTEN Werten blenden (nicht gesetzt → gesetzt springt).
    Darum Lücken zwischen Nachbar-Steps auffüllen: Helligkeit = 0, andere Kanäle (Farbe, Position …)
    übernehmen den Wert des Nachbar-Steps (zuerst vom vorigen Step = sauberes Ausblenden,
    sonst vom nächsten = Farbe im Dunkeln vorbereiten). Rückgabe: Anzahl gefüllter Kanäle."""
    orig = [{u: list(v) for u, v in d.items()} for d in vals]
    filled = 0
    for k in range(len(vals)):
        neigh = [j for j in (k - 1, k + 1) if 0 <= j < len(vals)]
        uids = set().union(*(orig[j].keys() for j in neigh)) if neigh else set()
        for uid in uids:
            fx = pr.by_uid[uid]
            n = fx.ftype.n_channels
            cur = vals[k].setdefault(uid, [-1] * n)
            mine = orig[k].get(uid, [-1] * n)
            dark = all(mine[c.index] in (-1, 0) for c in fx.ftype.channels if _is_intensity(fx, c))
            for c in fx.ftype.channels:
                if orig[k].get(uid, [-1] * n)[c.index] != -1:
                    continue
                src = [orig[j][uid][c.index] for j in neigh if uid in orig[j] and orig[j][uid][c.index] != -1]
                if not src:
                    continue
                if _is_intensity(fx, c):
                    cur[c.index] = 0
                elif dark:
                    cur[c.index] = src[0]          # Lampe ist hier dunkel → Wert vorbereiten / stehen lassen
                elif c.type in _INTENSITY_NO_DIMMER:
                    cur[c.index] = 0               # Lampe leuchtet, Farbe nicht gesetzt = Ausgabe 0
                else:
                    continue                       # z.B. Position/Shutter bei leuchtender Lampe: nicht raten
                filled += 1
            if all(v == -1 for v in cur):
                del vals[k][uid]
    return filled


@mcp.tool()
def build_go_fades(project: str | None = None, bank: str = "Szenen", scene: str | None = None,
                   default_fade: float | None = None, fill: bool = True) -> str:
    """GO-Cue-Szenen (Beat Go, Theater) mit ECHTEN Daslight-Fades ausrichten – Step-Anzahl bleibt gleich.

    Daslight-Logik (live geprüft 2026-11-16): ein Step = Wait (Halten), danach "Fade time" = Überblenden
    zum NÄCHSTEN Step. Beat Go teilt die Szene in gleich lange Abschnitte; GO springt an den Abschnitts-
    anfang. Darum: Abschnitt = 30 min, Wait(k) = 30 min - Fade(k-1) → jeder GO landet genau am Anfang
    der Überblendung zum nächsten Step. Nach Änderung von Fade-Zeiten / Step-Anzahl neu ausrichten;
    reine Werte-Änderungen brauchen nichts. fill=true: Lücken (Kanal in einem Step gesetzt, im Nachbar-
    Step nicht) werden aufgefüllt, weil Daslight sonst springt. default_fade: setzt bei allen Steps außer
    dem letzten mit Fade 0 diese Zeit (nur beim ersten Umbau). Alte 0,08-s-Zwischen-Steps werden entfernt.
    """
    try:
        pr = _load(project)
        b = pr.find_bank(bank)
        L = GO_HOLD_S * TIME_UNITS
        lines = []
        for sc in b.findall(".//SCENE"):
            if scene and sc.get("NAME") != scene:
                continue
            if sc.get("PLAY_TRIGGER") != "1":
                continue
            steps_el = sc.find("RACKS/RACK[@TYPE='9']/STEPS")
            if steps_el is None:
                continue
            all_steps = steps_el.findall("STEP")
            cues = [st for st in all_steps
                    if not (int(st.get("WAITTIME", "0")) <= GO_FADE_MAX_WAIT and st.get("FADETIME", "0") == "0")]
            if not cues:
                continue
            had_frames = len(cues) != len(all_steps)
            fades = [int(st.get("FADETIME", "0")) for st in cues]
            if had_frames:   # alter Aufbau: Fade stand am Ziel-Cue → eins nach vorne schieben
                fades = fades[1:] + [0]
            for st in all_steps:
                if st not in cues:
                    steps_el.remove(st)
            if default_fade is not None:
                fades = [f or int(round(default_fade * TIME_UNITS)) for f in fades[:-1]] + [fades[-1]]
            n_fill = 0
            if fill:
                vals = [pr.scene_values(sc, st) for st in cues]
                while True:                      # bis nichts mehr aufzufüllen ist → stabil bei jedem Neulauf
                    k = _fill_for_fades(pr, vals)
                    n_fill += k
                    if not k:
                        break
                for st, v in zip(cues, vals):
                    pr.write_values(st, v)
            prev = 0
            for i, (st, f) in enumerate(zip(cues, fades)):
                f = min(f, L // 2)
                st.set("FADETIME", str(f))
                # letzter Step: sein Fade zählt zur Szenendauer → Wait kürzen, sonst verschieben sich alle Abschnitte
                st.set("WAITTIME", str(L - prev - (f if i == len(cues) - 1 else 0)))
                prev = f
            steps_el.set("NB", str(len(cues)))
            sc.set("PLAY_DIVISION", str(len(cues)))
            sc.set("PAUSE", "0")   # Pause hält die Zeit am Abschnittsanfang an → Fade würde nie laufen
            lines.append(f"{sc.get('NAME')}: {len(cues)} Steps, Fades {'/'.join(f'{f / TIME_UNITS:g}' for f in fades)} s"
                         + (f", {n_fill} Kanäle aufgefüllt" if n_fill else ""))
        if not lines:
            return "Keine Beat-Go-Szene gefunden."
        return _save(pr) + "\n" + "\n".join(lines)
    except Exception as e:
        return _err(e)


@mcp.tool()
def remove_mappings(project: str | None = None, kind: str | None = None, prefix: str | None = None,
                    confirm: bool = False) -> str:
    """Mappings entfernen, gefiltert nach kind (keyboard/midi/touch/osc) und/oder Event-Prefix. confirm=true nötig."""
    try:
        pr = _load(project)
        kinds = {"keyboard": 0, "midi": 1, "touch": 2, "osc": 3}
        k = kinds.get(kind.lower()) if kind else None
        if not confirm:
            return "Mit confirm=true bestätigen (entfernt Mappings dauerhaft, Backup wird angelegt)."
        n = pr.remove_shortcuts(k, prefix)
        return _save(pr) + f"\n{n} Mappings entfernt."
    except Exception as e:
        return _err(e)


# ======================================================================= Live
@mcp.tool()
def screenshot_daslight(max_width: int = 1600):
    """Screenshot des Daslight-Hauptfensters (holt es nach vorne). So siehst du, was Daslight gerade anzeigt."""
    try:
        return Image(data=live.screenshot(max_width=max_width), format="png")
    except Exception as e:
        return _err(e)


@mcp.tool()
def save_in_daslight(project: str | None = None) -> str:
    """Offenes Projekt in Daslight speichern (Strg+S), damit ungespeicherte Änderungen (* im Titel)
    in der Datei landen, BEVOR Dateiänderungen + reload_in_daslight folgen. Prüft, dass die Datei neu
    geschrieben wurde."""
    try:
        p = _resolve_project_path(project)
        if not live.project_open_in_daslight(p):
            return f"Daslight hat {p.name} nicht offen – nichts gespeichert."
        r = live.save_project(p)
        return {"saved": f"Gespeichert in Daslight: {p}",
                "unchanged": "Datei nicht neu geschrieben (keine Änderungen oder Strg+S kam nicht an) – screenshot_daslight prüfen.",
                "not_foreground": "Daslight-Fenster nicht im Vordergrund – nicht gespeichert."}.get(r, r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def open_in_daslight(project: str | None = None) -> str:
    """Startet Daslight mit dem Projekt (falls Daslight nicht läuft)."""
    try:
        p = _resolve_project_path(project)
        if live.daslight_pids():
            return ("Daslight läuft bereits. Für ein anderes/aktualisiertes Projekt: reload_in_daslight "
                    "(schließt Daslight ohne zu speichern) oder in Daslight Datei → Öffnen.")
        live.launch(p)
        return f"Daslight gestartet mit {p}"
    except Exception as e:
        return _err(e)


@mcp.tool()
def reload_in_daslight(project: str | None = None, confirm: bool = False) -> str:
    """Daslight schließen und mit dem Projekt neu starten, damit Dateiänderungen geladen werden.

    ACHTUNG: Ungespeicherte Änderungen in Daslight gehen verloren (falls Daslight beim Schließen fragt,
    erscheint der Dialog – dann screenshot_daslight ansehen). Erst mit confirm=true.
    """
    try:
        p = _resolve_project_path(project)
        if not confirm:
            return f"Würde Daslight schließen und mit {p} neu starten. Mit confirm=true bestätigen."
        if live.daslight_pids():
            r = live.close_window()
            if r.startswith("dialog:") or r == "timeout":
                return (f"Daslight wurde nicht beendet ({r}). screenshot_daslight ansehen; "
                        "in einem Speichern-Dialog NICHT speichern wählen, dann erneut aufrufen.")
        live.launch(p)
        dlg = live.confirm_interface_dialog()
        return f"Daslight neu gestartet mit {p} (Interface-Dialog: {dlg})"
    except Exception as e:
        return _err(e)


@mcp.tool()
def osc_send(address: str, value: float | int | str | None = 1, port: int | None = None) -> str:
    """Sendet eine OSC-Nachricht an Daslight (Standard 127.0.0.1, Port aus Daslight-Einstellungen bzw. 7000)."""
    try:
        args = [] if value is None else [value]
        return live.osc_send(address, *args, port=port)
    except Exception as e:
        return _err(e)


@mcp.tool()
def trigger_scene(scene: str, project: str | None = None, bank: str | None = None,
                  value: float = 1.0, prefix: str = OSC_PREFIX) -> str:
    """Szene live in Daslight umschalten (per OSC). Voraussetzung: map_scenes_to_osc wurde ausgeführt
    und das Projekt ist in Daslight neu geladen; OSC-Eingang in Daslight aktiv."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        sc = pr.root.find("SHORTCUTS")
        addr = None
        if sc is not None:
            for m in sc.findall("SHORTCUT"):
                a = m.find("ACTION")
                if m.get("TYPE") == "3" and a is not None and a.get("TARGET") == s.get("DASUID"):
                    addr = m.find("EVENT").get("DATA").rsplit(":", 1)[0]
                    break
        if not addr:
            return "Diese Szene hat kein OSC-Mapping – zuerst map_scenes_to_osc ausführen und Projekt neu laden."
        return live.osc_send(addr, float(value))
    except Exception as e:
        return _err(e)


# ======================================================================= Backups
@mcp.tool()
def list_backups(project: str | None = None) -> str:
    """Backups (automatisch vor jeder Änderung angelegt), neueste zuerst."""
    try:
        files = sorted(BACKUP_DIR.glob("*.dvc"), key=lambda p: p.stat().st_mtime, reverse=True)
        if project:
            stem = _resolve_project_path(project).stem
            files = [f for f in files if f.name.startswith(stem + "_")]
        return _ok([f.name for f in files[:50]])
    except Exception as e:
        return _err(e)


@mcp.tool()
def restore_backup(backup_name: str, project: str | None = None, confirm: bool = False) -> str:
    """Stellt ein Backup wieder her (das aktuelle Projekt wird vorher selbst gesichert). confirm=true nötig."""
    try:
        src = BACKUP_DIR / backup_name
        if not src.exists():
            raise DvcError("Backup nicht gefunden")
        target = _resolve_project_path(project or re.sub(r"_\d{8}-\d{6}(-\d+)?$", "", src.stem))
        if not confirm:
            return f"Würde {target} durch {src.name} ersetzen. Mit confirm=true bestätigen."
        pr = Project(src)
        pr.path = target
        bak = pr.save(target, backup_dir=BACKUP_DIR)
        return f"Wiederhergestellt: {target} (vorheriger Stand gesichert als {bak.name if bak else '-'})"
    except Exception as e:
        return _err(e)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
