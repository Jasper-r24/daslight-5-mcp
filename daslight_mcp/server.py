"""Daslight 5 MCP server.

Tools to read and program Daslight projects (.dvc), to see the running
Daslight (screenshot) and to control it live via OSC.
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
# Additional project folders via DASLIGHT_PROJECT_DIRS="C:\path1;C:\path2" (searched before the default folders)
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
    "Controls Daslight 5 (DMX lighting software). Projects are .dvc files. Workflow: "
    "project_overview → list_fixtures/fixture_details → create/change scenes → "
    "reload in Daslight (reload_in_daslight) → screenshot_daslight to check. "
    "Fixture references: '#3', '#3-6', '1.25' (universe.address), group name, fixture name, '*'. "
    "Values: 0-255, '50%', preset name, 'off' (remove channel). Channel keys: channel name or "
    "dimmer/red/green/blue/white/amber/uv/pan/tilt/zoom/focus/shutter/colorwheel/gobo, as well as "
    "'color' with '#RRGGBB' or a color name. Tools that write create a backup first. "
    "IMPORTANT: Daslight keeps the project in memory – first save the user's unsaved changes with "
    "save_in_daslight, and after file changes call reload_in_daslight (closes WITHOUT saving); "
    "never save over changed files from within Daslight. "
    "DEFAULTS: Scenes loop endlessly (loop=true); scenes with 'strob' in the scene/bank name become flash buttons "
    "(for other strobe scenes set flash=true yourself). When a dimmer is set, the server opens the shutter. "
    "EFFECTS: Use Daslight's effect generators first (fx_catalog, then create_fx_scene / add_fx_to_scene / "
    "update_fx): Curve FX for dimmer/color waves, breathing, strobe, custom flash curves; Color FX for color "
    "gradients across pixels; Chaser/Value FX for chase lights; Move FX (create_move_scene) for moving-head "
    "movements (smoother than steps). Use steps (create_step_scene) only for exact choreographies – the two can be "
    "combined. Only write effect IDs from fx_catalog – wrong IDs make Daslight crash on load. "
    "THEATER: cue lists with create_step_scene(go_cues=true) + press_go; real step fades with build_go_fades, "
    "instructions to build it yourself: go_fade_recipe. "
    "MIDI CONTROLLER: map_action (action numbers e.g. go=54, scene_play=107, scene_dimmer=100, bank_next=151), "
    "map_scene for scene pads/faders. Test live: trigger_scene + press_go + screenshot_daslight. "
    "Do everything through this server, do not click in Daslight with mouse/computer use."
)


def _user_rules() -> str:
    """Append personal rules from the file in DASLIGHT_USER_RULES (Markdown/text) to the instructions."""
    path = os.environ.get("DASLIGHT_USER_RULES")
    if not path:
        return ""
    try:
        txt = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ("\n\nFIXED USER RULES (take precedence, always follow without asking):\n" + txt) if txt else ""


mcp = FastMCP("daslight", instructions=BASE_INSTRUCTIONS + _user_rules())


def _is_strobe(*names: str | None) -> bool:
    return any(n and "strob" in n.lower() for n in names)


def _rule_defaults(name: str, bank: str, loop: bool | None, flash: bool | None) -> tuple[bool, bool | None, str]:
    """Defaults: scenes loop endlessly, strobes are flash buttons."""
    note = []
    if loop is None:
        loop = True
    if flash is None and _is_strobe(name, bank):
        flash = True
        note.append("Strobe detected → flash button")
    return loop, flash, ("\n" + "; ".join(note)) if note else ""


# ======================================================================= Helpers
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
        raise DvcError("No project given and no recently opened file found.")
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
        raise DvcError(f"Project name '{project}' is ambiguous: {[str(f) for f in part]}")
    raise DvcError(f"Project '{project}' not found. Use list_projects or a full path.")


def _load(project: str | None) -> Project:
    return Project(_resolve_project_path(project))


def _save(pr: Project) -> str:
    bak = pr.save(backup_dir=BACKUP_DIR)
    msg = f"Saved: {pr.path}"
    if bak:
        msg += f" (backup: {bak.name})"
    if live.daslight_pids():
        if live.project_open_in_daslight(pr.path):
            msg += ("\n⚠ Daslight has this project open. To make the change visible: "
                    "call reload_in_daslight (do NOT save in Daslight first).")
        else:
            msg += "\nℹ Daslight is running – open the project there to see the change."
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
        kinds.insert(0, "static")
    return "+".join(kinds) or "empty"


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
    # merge identical values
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
    return f"ERROR: {e}"


def _parse_spec(values: Any) -> dict:
    if values is None:
        return {}
    if isinstance(values, str):
        values = json.loads(values)
    if not isinstance(values, dict):
        raise DvcError("values must be an object: {\"<fixture/group>\": {\"<channel>\": value}}")
    return values


# Scene property "Driving mode" (PLAY_TRIGGER) – empirically confirmed in Daslight 5 (2026-11-10):
# "Beat Go" = 1: the scene duration is divided into PLAY_DIVISION equally long sections, every press of the
# GO button (top of the bar) jumps to the next section. With equally long steps and
# division = number of steps this is a cue list: GO = next step.
# Note: while the scene is in "Edit Blind" mode in Daslight, it does not react to GO.
DRIVING_MODES = {"time": "0", "off": "0", "beatgo": "1", "go": "1", "bpm": "2", "pulse": "3"}
DRIVING_NAMES = {"0": "time (Off)", "1": "beatgo (GO button)", "2": "bpm", "3": "pulse"}
GO_HOLD_S = 30 * 60   # step length for GO cue lists: so long that it never advances on its own
GO_FADE_STEP = 0.08   # (old) intermediate step grid of the earlier fade-trick variant
# GO cues WITH fade – this is also how to build it by hand in Daslight (verified live 2026-11-16):
GO_FADE_RECIPE = (
    "Scene: Driving mode Beat Go, Division = number of steps, Pause OFF (otherwise time stands still and no fade runs), "
    "play 1x + jump to the next scene as desired. Daslight step = first Wait (hold), THEN "
    "Fade time = crossfade to the NEXT step. Beat Go divides the scene into equally long sections and GO "
    "jumps to the start of a section. Therefore make every step section 30 min: Wait(step 1) = 30:00, "
    "Wait(step k) = 30:00 - Fade(step k-1); Fade(last step) = 0 (otherwise the scene gets longer, all "
    "sections shift and GO lands in the middle of / behind the fade – so shorten the Wait by the fade). Same fade time everywhere = simple: "
    "step 1 Wait 30:00, all others 30:00 minus fade (for 2 s: 29:58), copy the steps. Daslight only fades "
    "between SET values: a lamp that lights up in the next step must be set with dimmer 0 in the step before "
    "(do not leave it empty), to fade out use dimmer 0 instead of deleting; set the color in the dark step "
    "beforehand. A fade at the start of a section (fade 'into' a step) ignores Beat Go → it jumps.")


def _interp_values(a: dict, b: dict, f: float) -> dict:
    """Linearly interpolate between two scene values (uid → channel list, -1 = not set)."""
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
            raise DvcError(f"Unknown driving_mode: {driving_mode} (allowed: time, beatgo, bpm, pulse)")
        a["PLAY_TRIGGER"] = DRIVING_MODES[k]
    if beat_division is not None:
        a["PLAY_DIVISION"] = str(int(beat_division))
    return a


def _scene_attr_updates(fade_in, fade_out, speed, loop, flash, priority, color) -> dict:
    a = {}
    if fade_in is not None: a["FADE_IN"] = str(int(round(float(fade_in) * TIME_UNITS)))
    if fade_out is not None: a["FADE_OUT"] = str(int(round(float(fade_out) * TIME_UNITS)))
    if speed is not None: a["SPEED"] = str(speed)
    # Daslight: LOOP_MODE "0" = loop endlessly, "1" = play once (button shows "1↻")
    if loop is not None: a["LOOP_MODE"] = "0" if loop else "1"
    if flash is not None: a["FLASH"] = "1" if flash else "0"
    if priority is not None: a["LTPPRIORITY"] = str(int(priority))
    if color:
        c = color.lstrip("#")
        a["COLOR"] = "#ff" + c[-6:].lower()
    return a


# ======================================================================= Read
@mcp.tool()
def daslight_status() -> str:
    """Shows whether Daslight is running, which windows/projects are open, OSC settings and recently used projects."""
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
    """Lists all found Daslight project files (.dvc) with modification date."""
    import datetime as dt
    files = _all_project_files()
    rows = [{"name": f.stem, "path": str(f),
             "modified": dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M")}
            for f in files]
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return _ok(rows)


@mcp.tool()
def project_overview(project: str | None = None) -> str:
    """Overview of a project: fixtures (short), groups, banks with scenes, mappings, devices.

    project: name (e.g. "My Show") or full path; empty = most recently opened in Daslight.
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
    """Patch list: number, name, universe.address, channels. The number (#n) is the stable reference in this server."""
    try:
        pr = _load(project)
        return _ok([f"#{f.number} {f.name} | U{f.universe} {f.address}-{f.address + f.ftype.n_channels - 1} "
                    f"| {f.ftype.n_channels}ch {f.ftype.n_beams}beam | " + ", ".join(c.name for c in f.ftype.channels)
                    for f in pr.fixtures])
    except Exception as e:
        return _err(e)


@mcp.tool()
def fixture_details(fixture: str, project: str | None = None) -> str:
    """Channels of a fixture incl. channel type and presets (DMX ranges, e.g. color wheel, gobos, shutter)."""
    try:
        pr = _load(project)
        res = []
        for f in pr.resolve_fixtures(fixture)[:1]:
            res.append({
                "fixture": _fx_label(f), "uid": f.uid, "type": f.ftype.library_name, "beams": f.ftype.n_beams,
                "channels": [{"nr": c.index + 1, "dmx": f.address + c.index, "name": c.name, "type": c.type_name,
                              "beams": c.beams or "all",
                              "presets": [p.as_dict() for p in c.presets] if len(c.presets) > 1 else None}
                             for c in f.ftype.channels],
                "same_type": [_fx_label(x) for x in pr.fixtures if x.ftype is f.ftype],
            })
        return _ok(res)
    except Exception as e:
        return _err(e)


@mcp.tool()
def list_groups(project: str | None = None) -> str:
    """Fixture groups with their members."""
    try:
        pr = _load(project)
        return _ok({g.get("NAME"): [_fx_label(f) for f in pr.group_members(g)] for g in pr.groups()})
    except Exception as e:
        return _err(e)


@mcp.tool()
def get_scene(scene: str, project: str | None = None, bank: str | None = None) -> str:
    """Contents of a scene: properties, static values per fixture, steps, effects.

    scene: name, UID or "bank.scene" (e.g. "1.3").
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
                        params = {p.get("ID"): p.get("VAL") or f"{len(p.findall('POINTS/POINT'))} curve points"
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
    """Occupancy of a DMX universe: used ranges per fixture and free gaps."""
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


# ======================================================================= Scenes
@mcp.tool()
def create_bank(name: str, project: str | None = None, color: str | None = None) -> str:
    """Create a new scene bank (column in the live window). color is optional '#RRGGBB'."""
    try:
        pr = _load(project)
        pr.add_bank(name, ("#ff" + color.lstrip("#").lower()) if color else None)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def rename_bank(bank: str, new_name: str, project: str | None = None) -> str:
    """Rename a bank (bank: name or number)."""
    try:
        pr = _load(project)
        pr.find_bank(bank).set("NAME", new_name)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def delete_bank(bank: str, project: str | None = None, confirm: bool = False) -> str:
    """Delete a bank including all its scenes. Only deletes for real with confirm=true."""
    try:
        pr = _load(project)
        b = pr.find_bank(bank)
        names = [s.get("NAME") for s in b.findall("SCENE")]
        if not confirm:
            return f"Would delete bank '{b.get('NAME')}' with {len(names)} scenes: {names}. Confirm with confirm=true."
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
    """Create a new static scene.

    values: {"<fixture/group>": {"<channel>": value, ...}, ...}
      e.g. {"Stage": {"dimmer": "80%", "focus": 200}, "Floodlight": {"color": "#ff6000", "dimmer": 255}}
    fade_in/fade_out in seconds. position = slot in the bank (1-based, empty = at the end).
    If the bank does not exist, it is created.
    User rules: loop is on by default; strobe scenes ('strob' in the name/bank) become flash buttons.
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
        return (_save(pr) + f"\nScene {bi+1}.{si+1} '{name}': "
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
    """Change a scene: add/overwrite values (replace_values=true replaces all static values),
    rename, fade (s), speed (0-1), loop, flash, LTP priority, button color.
    driving_mode: time | beatgo (GO button jumps to the next section) | bpm | pulse; beat_division = sections.
    A channel is removed from the scene with value "off", a whole fixture with {"<fixture>": "clear"}."""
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
    """Create a scene with steps (chase light / sequence / chase).
    User rules: loop is on by default; strobe scenes ('strob' in the name/bank) become flash buttons.

    go_cues=true: theater cue list – every step is a lighting change, advanced with Daslight's GO
    button (driving mode "Beat Go", division = number of cues, every cue section 30 min,
    "wait" is ignored, "fade" = crossfade time into the cue). Built according to GO_FADE_RECIPE: real
    Daslight fades, one step per cue. Start the scene, then GO = next cue.

    steps: list of {"values": {...as in create_scene...}, "wait": seconds, "fade": seconds}
    cumulative=true: every step inherits the values of the previous one and only changes what is specified.
    Chase light example: [{"values":{"#1":{"dimmer":255},"#2":{"dimmer":0}},"wait":0.5},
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
                built.append([vals, float(st.get("fade", 0))])   # fade INTO this cue, converted below
            else:
                built.append((vals, float(st.get("wait", 1)), fade))
            prev = vals
        if go_cues:
            # Real Daslight fades (see GO_FADE_RECIPE): fade(k) = crossfade to cue k+1,
            # wait(k) = 30 min - fade(k-1); fill gaps so that nothing jumps.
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
            note += (f"\nGO cue list: driving mode Beat Go, {len(steps)} cues with real step fades (pause off). "
                     "Start the scene = cue 1, every GO press = next cue (not in Edit Blind mode).")
        return _save(pr) + f"\nStep scene {bi+1}.{si+1} '{name}' created with {len(built)} steps." + note
    except Exception as e:
        return _err(e)


@mcp.tool()
def create_move_scene(bank: str, name: str, fixtures: str, shape: str, points: list | str,
                      project: str | None = None, values: dict | str | None = None, phasing: float = 0.25,
                      reverse: bool = False, duration: float = 5.0, speed: float | None = None,
                      fade_in: float | None = None, fade_out: float | None = None) -> str:
    """Moving-head movement with the effect generator (MOVE FX) – freely adjustable in Daslight afterwards.

    fixtures: e.g. "#16,#19,#18,#17" (order = phasing order) or group name.
    shape: circle | line | curve | polygon. points: pan/tilt path as [[x,y],...] with 0..1
      (circle: 4 points left, bottom, right, top; line: start, end).
    phasing: offset between the heads 0..1 (0 = all the same). duration: cycle in s.
    reverse: sets Daslight's "Symmetry" switch (heads mirrored). More options: create_fx_scene.
    values: static part (dimmer, shutter, frost …) as in create_scene – NO steps in moving-head scenes
      (proven pattern). The scene loops (default).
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
            raise DvcError(f"No fixtures for '{fixtures}'")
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
        return _save(pr) + f"\nMove scene {bi+1}.{si+1} '{name}': {shape}, {len(fx)} heads, phasing {phasing}" + note
    except Exception as e:
        return _err(e)


# ======================================================================= FX generators
def _fixture_list(pr: Project, refs: str | list) -> list:
    out = []
    for ref in (refs.split(",") if isinstance(refs, str) else refs):
        for f in pr.resolve_fixtures(str(ref).strip()):
            if f not in out:
                out.append(f)
    if not out:
        raise DvcError(f"No fixtures for '{refs}'")
    return out


def _level(v, default: float) -> float:
    """0..255 / '50%' / 0..1 decimal → 0..1."""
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
    "dimmer" = Daslight's generic dimmer feature (also the virtual dimmer for RGB lamps without a dimmer channel);
    everything else is mapped to the matching channel per fixture type (fixtures without that channel are skipped)."""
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
            notes.append(f"None of the fixtures has the feature '{key}'")
    return out, notes


def _add_effect(pr: Project, sc, spec: dict) -> str:
    gen = fxlib.GEN_ALIASES.get(fxlib.norm_key(spec.get("generator", spec.get("type", ""))))
    if not gen:
        raise DvcError(f"Unknown generator: {spec.get('generator')} (color, value, curve, chaser, move, mapping, color_map)")
    rack_type, eff_type, _ = fxlib.GENERATORS[gen]
    ids = fxlib.ids_for(gen)
    eff = fxlib.norm_key(spec.get("effect") or spec.get("shape") or next(iter(ids)))
    eff = {"sine": "sinus", "sin": "sinus", "knightrider": "knight_rider", "randomfill": "random_fill",
           "tangeant": "tangent", "kreis": "circle", "linie": "line", "kurve": "curve"}.get(eff, eff)
    if eff not in ids:
        raise DvcError(f"Effect '{eff}' does not exist for {gen}. Available: {', '.join(ids)}")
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
    # palette / values
    if gen in ("color", "color_map", "value", "mapping"):
        if gen in ("color", "color_map"):
            cols = spec.get("colors") or ["red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta"]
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
            raise DvcError("points missing (Move FX: pan/tilt path 0..1, custom curve: [[t,value],…] 0..1)")
        params.append((1, 5, [tuple(map(float, p)) for p in pts]))
    for name, pid, ptype, default in fxlib.param_schema(gen, eff):
        v = user.pop(name, default)
        if v is None:
            continue
        if ptype in (0, 1) and isinstance(v, bool):
            v = int(v)
        params.append((pid, ptype, v))
    if user:
        notes.append(f"unknown parameters ignored: {list(user)}")
    params.sort(key=lambda p: p[0])
    feats = None
    if gen in ("value", "curve", "chaser", "mapping"):
        fl = spec.get("features") or ["dimmer"]
        feats, n2 = _build_features(pr, fixtures, fl if isinstance(fl, list) else [fl])
        notes += n2
        if not feats:
            raise DvcError("No valid features – e.g. features=['dimmer'] or [{'channel':'Strobe'}]")
    mapping = fxlib.new_mapping_rect(**(spec.get("rect") or {})) if gen in ("mapping", "color_map") else None
    pr.add_fx_rack(sc, rack_type, eff_type, ids[eff], params, beams, feats, mapping,
                   int(round(float(spec.get("duration", 5)) * 1000)))
    return f"{gen}:{eff} on {len(beams)} beams" + (f" ({'; '.join(notes)})" if notes else "")


def _effects_arg(effects) -> list[dict]:
    if isinstance(effects, str):
        effects = json.loads(effects)
    if isinstance(effects, dict):
        effects = [effects]
    return effects


@mcp.tool()
def fx_catalog(generator: str | None = None) -> str:
    """All Daslight effect generators with effects, parameters (name, default) and usage tips.
    Look at this before building effect scenes. generator is optional (color, value, curve, chaser, move, mapping, color_map)."""
    tips = {
        "curve": "FIRST CHOICE for dimmer/channel movement: Sinus = breathe/pulse, Ramp/Inverse Ramp = sawtooth run, "
                 "Square = hard on/off, Strobe = flashing, Random = flicker, Pulse = short hit, custom = own curve "
                 "(points [[t,value]] – e.g. flash patterns). phasing 0..1 spreads the wave across the fixtures "
                 "(1/count = chase wave). rate = waves per cycle, size = amplitude, offset = base brightness. "
                 "Features: 'dimmer' (generic, also RGB without dimmer) or a channel e.g. {'channel':'red','min':0,'max':255}.",
        "color": "Color gradients across pixels/lamps in the given order: rainbow (color band runs through), "
                 "sweep (wipes through color by color), knight_rider (dot back and forth), sparkle (glitter), "
                 "random_fill (fills randomly), plasma/perlin (organic wobble), burst (from the center outwards). "
                 "colors = own palette (e.g. ['red','black'] for red chase lights).",
        "value": "Like Color FX, but as values (brightness) on features: values=[255,0] palette. Good for "
                 "dimmer chase lights with Knight Rider/Sweep/Sparkle on lamps whose color should stay static.",
        "chaser": "Classic chase light: pixels_on lamps on, runs across the list; fading=soft, one_way=one direction only.",
        "move": "Moving-head paths: circle (4 points), line (2), curve/polygon (any number). phasing = offset between the heads.",
        "mapping": "Like Value FX, but across the 2D plan positions (rectangle rect={x,y,sx,sy}).",
        "color_map": "Like Color FX across the 2D plan positions.",
    }
    out = {}
    for g, (rt, et, desc) in fxlib.GENERATORS.items():
        if generator and fxlib.GEN_ALIASES.get(fxlib.norm_key(generator)) != g:
            continue
        effs = {}
        for e in fxlib.ids_for(g):
            effs[e] = {n: d for n, _pid, _t, d in fxlib.param_schema(g, e)}
        out[g] = {"description": desc, "tip": tips.get(g, ""), "effects": effs}
    out["scene"] = ("Scene speed: speed (0.5 = normal, 1 = double, 0.25 = half) in create_fx_scene/update_scene. "
                    "Static values (values) + effects mix: e.g. static color, dimmer via Curve FX. "
                    "Several effects per scene are possible. For exact choreographies (flash sequences, cues) use steps.")
    return _ok(out)


@mcp.tool()
def create_fx_scene(bank: str, name: str, effects: list | dict | str, project: str | None = None,
                    values: dict | str | None = None, speed: float | None = None,
                    fade_in: float | None = None, fade_out: float | None = None,
                    flash: bool | None = None, loop: bool | None = None, position: int | None = None,
                    relative: bool = False) -> str:
    """Create a scene with Daslight effect generators (preferred over steps – runs smoothly and can be
    freely adjusted in Daslight). Look at fx_catalog first.

    effects: list of effects, each {"generator": color|value|curve|chaser|move|mapping|color_map,
      "effect": e.g. rainbow/sinus/knight_rider/circle, "fixtures": "#23-29" (order = pixel/phasing
      order, groups ok), "params": {…see fx_catalog…}, plus depending on the generator:
      "colors": ["red","#00ff00",…] (color/color_map), "values": [255,0] (value/mapping),
      "features": ["dimmer"] or [{"channel":"red","min":0,"max":255}] (value/curve/chaser/mapping),
      "points": [[x,y],…] (move; curve with effect "custom"), shorthands "phasing", "rate", "size", "offset"}.
    values: static part as in create_scene (e.g. color, shutter open), mixes with the effects.
    speed: scene speed (0.5 = normal). relative=true: "Attribute value Relative" – effects add to the
    existing values instead of replacing them. User rules: loop on, strobe names → flash button.
    Breathing example: {"generator":"curve","effect":"sinus","fixtures":"#23-29","phasing":0.14,"features":["dimmer"]}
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
        return _save(pr) + f"\nFX scene {bi+1}.{si+1} '{name}': " + "; ".join(res) + note
    except Exception as e:
        return _err(e)


@mcp.tool()
def add_fx_to_scene(scene: str, effects: list | dict | str, project: str | None = None,
                    bank: str | None = None, replace_effects: bool = False) -> str:
    """Attach effects (as in create_fx_scene) to an existing scene. replace_effects=true first removes all
    existing effect racks (steps/timeline stay)."""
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
    """Change parameters of an existing effect (effect_index = 1st, 2nd … effect rack of the scene, as get_scene
    lists them). params with names from fx_catalog, colors = new palette, remove=true deletes the effect."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        racks = [r for r in s.findall("RACKS/RACK") if r.get("TYPE") not in ("1", "9")]
        if not 1 <= effect_index <= len(racks):
            raise DvcError(f"Scene has {len(racks)} effects")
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
                raise DvcError(f"Parameter '{k}' does not exist for {name}: {list(schema)}")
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
        return _save(pr) + f"\n{name} updated."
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
    """Create a super scene (Daslight timeline): scenes and audio files on tracks, e.g. song + light show.

    blocks: list of {"scene": "<scene/bank.scene>"} or {"audio": "<path to mp3/wav>"} with optional
      "start" (s, default 0), "end" (s, default = length of the scene or audio), "fade_in"/"fade_out" (s),
      "track" (track, default: audio 0, scenes 1), "loop" (repeat block, default false).
    Audio is NOT conformed to the tempo grid (CONFORM_TO_TEMPO=0) and plays at its original tempo.
    The super scene itself loops according to the user rule (loop=true). replace=true replaces a super scene of the same name.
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
                    raise DvcError(f"Audio file not found: {p}")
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
        return (_save(pr) + f"\nSuper scene {bi+1}.{si+1} '{name}': {sum(map(len, track_list))} blocks, "
                f"{end_max:.2f} s." + note)
    except Exception as e:
        return _err(e)


@mcp.tool()
def duplicate_scene(scene: str, new_name: str, project: str | None = None, bank: str | None = None,
                    target_bank: str | None = None) -> str:
    """Copy a scene (incl. effects/steps), optionally into another bank."""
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
    """Move a scene to a (different) bank / to a position. Mappings are carried along."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        pr.move_scene(b, s, pr.find_bank(target_bank), position)
        return _save(pr)
    except Exception as e:
        return _err(e)


@mcp.tool()
def delete_scene(scene: str, project: str | None = None, bank: str | None = None, confirm: bool = False) -> str:
    """Delete a scene (incl. its mappings). Only deletes with confirm=true."""
    try:
        pr = _load(project)
        b, s = pr.find_scene(scene, bank)
        if not confirm:
            return f"Would delete scene '{s.get('NAME')}' from bank '{b.get('NAME')}'. Confirm with confirm=true."
        pr.delete_scene(b, s)
        return _save(pr)
    except Exception as e:
        return _err(e)


# ======================================================================= Groups
@mcp.tool()
def create_group(name: str, fixtures: list[str] | str, project: str | None = None) -> str:
    """Create a fixture group. fixtures: list of references, e.g. ["#1-4", "vega dusk bsw 230w"]."""
    try:
        pr = _load(project)
        refs = [fixtures] if isinstance(fixtures, str) else fixtures
        fx = []
        for r in refs:
            for f in pr.resolve_fixtures(r):
                if f not in fx:
                    fx.append(f)
        pr.add_group(name, fx)
        return _save(pr) + f"\nGroup '{name}': " + ", ".join(_fx_label(f) for f in fx)
    except Exception as e:
        return _err(e)


@mcp.tool()
def update_group(group: str, project: str | None = None, fixtures: list[str] | None = None,
                 new_name: str | None = None, delete: bool = False) -> str:
    """Change a group: replace members (fixtures), rename or delete (delete=true)."""
    try:
        pr = _load(project)
        g = next((x for x in pr.groups() if x.get("NAME", "").lower() == group.lower()), None)
        if g is None:
            raise DvcError(f"Group '{group}' not found")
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
    """Fixture types available as templates for patching (from all known projects).

    The Daslight library (ScanLibrary) is encrypted – new, never-used fixture types have to be patched
    once in Daslight itself; after that they are available here.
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
    """Patch fixtures. fixture_type: name/part from list_fixture_types. address: start address (1-512).
    count: number, addressed consecutively (gap = free channels in between). Checks address conflicts."""
    try:
        pr = _load(project)
        libs = library_types_from([pr.path] + _all_project_files())
        cand = [n for n in libs if fixture_type.lower() == n.lower()] or \
               [n for n in libs if fixture_type.lower() in n.lower()]
        if not cand:
            raise DvcError(f"Unknown type '{fixture_type}'. Use list_fixture_types.")
        if len(cand) > 1 and not any(c.lower() == fixture_type.lower() for c in cand):
            raise DvcError(f"Ambiguous type: {cand}")
        lib = libs[cand[0]]
        nm = name or Path(cand[0]).stem.lower()
        created = pr.add_fixtures(lib, nm, universe, address, count, gap)
        return _save(pr) + "\nNew: " + ", ".join(_fx_label(f) for f in created)
    except Exception as e:
        return _err(e)


@mcp.tool()
def edit_fixture(fixture: str, project: str | None = None, new_name: str | None = None,
                 address: int | None = None, universe: int | None = None) -> str:
    """Rename or re-address a fixture (exactly one fixture, e.g. '#5')."""
    try:
        pr = _load(project)
        fx = pr.resolve_fixtures(fixture)
        if len(fx) != 1 and (address is not None or universe is not None):
            raise DvcError(f"'{fixture}' matches {len(fx)} fixtures – to re-address, specify exactly one (#n).")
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
    """Remove fixture(s) from the patch (incl. values in all scenes and groups). Requires confirm=true."""
    try:
        pr = _load(project)
        fx = pr.resolve_fixtures(fixture)
        if not confirm:
            return "Would remove: " + ", ".join(_fx_label(f) for f in fx) + ". Confirm with confirm=true."
        for f in list(fx):
            pr.remove_fixture(f)
        return _save(pr)
    except Exception as e:
        return _err(e)


# ======================================================================= Mappings
@mcp.tool()
def list_mappings(project: str | None = None) -> str:
    """All keyboard/MIDI/OSC/touch assignments in the project with their target."""
    try:
        pr = _load(project)
        names = {s.get("DASUID"): f"Scene '{s.get('NAME')}'" for _, s in pr.all_scenes()}
        names.update({g.get("DASUID"): f"Group '{g.get('NAME')}'" for g in pr.groups()})
        names.update({b.get("DASUID"): f"Bank '{b.get('NAME')}'" for b in pr.banks()})
        out = []
        sc = pr.root.find("SHORTCUTS")
        if sc is not None:
            for m in sc.findall("SHORTCUT"):
                a, ev = m.find("ACTION"), m.find("EVENT")
                out.append(f"{SHORTCUT_TYPES.get(int(m.get('TYPE')), m.get('TYPE'))} '{ev.get('DATA') if ev is not None else ''}'"
                           f" → action {a.get('TYPE')} {names.get(a.get('TARGET'), a.get('TARGET') or '')}"
                           f" [{a.get('TARGETINDEX')}]")
        return _ok(out)
    except Exception as e:
        return _err(e)


@mcp.tool()
def map_scenes_to_osc(project: str | None = None, prefix: str = OSC_PREFIX) -> str:
    """Creates an OSC mapping for EVERY scene: <prefix>/<bank>/<scene> (1-based), e.g. /dl/1/3.
    Afterwards trigger_scene can switch the scenes live in Daslight (OSC input must be enabled in Daslight).
    Existing mappings with this prefix are replaced."""
    try:
        pr = _load(project)
        pr.remove_shortcuts(kind=3, prefix=prefix + "/")
        n = 0
        for bi, b in enumerate(pr.banks(), 1):
            for si, s in enumerate(b.findall("SCENE"), 1):
                pr.add_scene_shortcut(s, 3, f"{prefix}/{bi}/{si}:1")
                n += 1
        return _save(pr) + f"\n{n} OSC mappings created ({prefix}/<bank>/<scene>)."
    except Exception as e:
        return _err(e)


@mcp.tool()
def map_scene(scene: str, kind: str, event: str, project: str | None = None, bank: str | None = None) -> str:
    """Create a single mapping for a scene.

    kind: "keyboard" (event = key, e.g. "a"), "midi" (event = "status:channel:note:value:device",
    e.g. "144:0:56:127:APC mini mk2" for note-on note 56 channel 1), "osc" (event = "/address:1").
    """
    try:
        kinds = {"keyboard": 0, "tastatur": 0, "midi": 1, "osc": 3}
        k = kinds.get(kind.lower())
        if k is None:
            raise DvcError("kind must be keyboard, midi or osc")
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


# Daslight action numbers (ACTION TYPE), read from the name table in "Daslight 5.exe" (5.0.6, 2026-11-10)
# and cross-checked with existing mappings (107 Scene Play, 151 Bank Next).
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
    """Create a key/MIDI/OSC mapping with any Daslight action (replaces the same event).

    kind: keyboard | midi | osc. event: as in map_scene, MIDI "status:channel:number:value:device",
      e.g. note "144:0:56:127:APC mini mk2", fader/CC "176:0:48:1:APC mini mk2".
    action: go (GO button), scene_play, scene_dimmer, scene_next, bank_next, bpm_tap, mixer_blackout …
      (list: ACTION_TYPES) or a number. Scene actions need scene, bank actions need bank.
    fader=true: fader mode (CMODE=1, value follows the fader) – e.g. "Full" on fader 1.
    flash: key only while pressed (default: true for global actions such as GO).
    led_off/led_on: MIDI feedback (e.g. APC: "144:2:56:9" / "144:6:56:3"); the device is appended.
    """
    try:
        kinds = {"keyboard": 0, "tastatur": 0, "midi": 1, "osc": 3}
        k = kinds.get(kind.lower())
        if k is None:
            raise DvcError("kind must be keyboard, midi or osc")
        a = str(action).lower().replace(" ", "_")
        t = int(a) if a.isdigit() else ACTION_TYPES.get(a)
        if t is None:
            raise DvcError(f"Unknown action: {action}. Available: {', '.join(ACTION_TYPES)}")
        pr = _load(project)
        sc = pr.shortcuts()
        for s in list(sc.findall("SHORTCUT")):
            ev = s.find("EVENT")
            if s.get("TYPE") == str(k) and ev is not None and ev.get("DATA") == event:
                sc.remove(s)
        act = {"TYPE": str(t)}
        desc = f"action {t}"
        if t in SCENE_ACTIONS:
            if not scene:
                raise DvcError("This action needs scene")
            b, s = pr.find_scene(scene, bank)
            bi, si = pr.scene_index(s)
            act.update({"TARGET": s.get("DASUID"), "TARGETINDEX": str(bi * 1000 + si)})
            desc += f" → scene {bi+1}.{si+1} {s.get('NAME')}"
        elif t in BANK_ACTIONS:
            if not bank:
                raise DvcError("This action needs bank")
            b = pr.find_bank(bank)
            act.update({"TARGET": b.get("DASUID"), "TARGETINDEX": "0"})
            desc += f" → bank {b.get('NAME')}"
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
    """Press Daslight's GO button live (via OSC "/dl/go" → action 54). Creates the OSC mapping
    if it is missing (then reload_in_daslight is needed once). Advances running GO cue scenes."""
    try:
        pr = _load(project)
        sc = pr.root.find("SHORTCUTS")
        has = sc is not None and any(m.get("TYPE") == "3" and m.find("EVENT") is not None
                                     and m.find("EVENT").get("DATA") == f"{OSC_PREFIX}/go:1"
                                     for m in sc.findall("SHORTCUT"))
        if not has:
            return (map_action("osc", f"{OSC_PREFIX}/go:1", "go", project=project)
                    + "\nOSC GO mapping created – now reload_in_daslight, then call press_go again.")
        r = live.osc_send(f"{OSC_PREFIX}/go", 1.0)
        live.osc_send(f"{OSC_PREFIX}/go", 0.0)
        return r
    except Exception as e:
        return _err(e)


@mcp.tool()
def go_fade_recipe() -> str:
    """Instructions: build a GO cue scene WITH fades by hand in Daslight (no script) – explain it to the user."""
    return GO_FADE_RECIPE


GO_FADE_MAX_WAIT = 2   # old generated intermediate fade steps: WAITTIME <= 2 (0.08 s) and FADETIME 0
_INTENSITY_NO_DIMMER = {25, 26, 27, 31, 43, 44, 45, 46}


def _is_intensity(fx, c) -> bool:
    has_dim = bool(fx.ftype.channels_of_type(7))
    return c.type == 7 or (not has_dim and c.type in _INTENSITY_NO_DIMMER)


def _fill_for_fades(pr: Project, vals: list[dict]) -> int:
    """Daslight can only fade between SET values (not set → set jumps).
    So fill gaps between neighboring steps: brightness = 0, other channels (color, position …)
    take the value of the neighboring step (first from the previous step = clean fade-out,
    otherwise from the next = prepare the color in the dark). Returns: number of filled channels."""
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
                    cur[c.index] = src[0]          # lamp is dark here → prepare value / leave it
                elif c.type in _INTENSITY_NO_DIMMER:
                    cur[c.index] = 0               # lamp is lit, color not set = output 0
                else:
                    continue                       # e.g. position/shutter on a lit lamp: don't guess
                filled += 1
            if all(v == -1 for v in cur):
                del vals[k][uid]
    return filled


@mcp.tool()
def build_go_fades(project: str | None = None, bank: str = "Scenes", scene: str | None = None,
                   default_fade: float | None = None, fill: bool = True) -> str:
    """Align GO cue scenes (Beat Go, theater) with REAL Daslight fades – the number of steps stays the same.

    Daslight logic (verified live 2026-11-16): a step = wait (hold), then "Fade time" = crossfade
    to the NEXT step. Beat Go divides the scene into equally long sections; GO jumps to the start of a
    section. Therefore: section = 30 min, wait(k) = 30 min - fade(k-1) → every GO lands exactly at the start
    of the crossfade to the next step. Re-align after changing fade times / the number of steps;
    pure value changes need nothing. fill=true: gaps (channel set in one step, not in the neighboring
    step) are filled, because Daslight would otherwise jump. default_fade: sets this time on all steps except
    the last one that have fade 0 (only for the first rebuild). Old 0.08 s intermediate steps are removed.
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
            if had_frames:   # old layout: fade sat on the target cue → shift it forward by one
                fades = fades[1:] + [0]
            for st in all_steps:
                if st not in cues:
                    steps_el.remove(st)
            if default_fade is not None:
                fades = [f or int(round(default_fade * TIME_UNITS)) for f in fades[:-1]] + [fades[-1]]
            n_fill = 0
            if fill:
                vals = [pr.scene_values(sc, st) for st in cues]
                while True:                      # until nothing is left to fill → stable on every re-run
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
                # last step: its fade counts towards the scene duration → shorten wait, otherwise all sections shift
                st.set("WAITTIME", str(L - prev - (f if i == len(cues) - 1 else 0)))
                prev = f
            steps_el.set("NB", str(len(cues)))
            sc.set("PLAY_DIVISION", str(len(cues)))
            sc.set("PAUSE", "0")   # pause holds time at the section start → the fade would never run
            lines.append(f"{sc.get('NAME')}: {len(cues)} steps, fades {'/'.join(f'{f / TIME_UNITS:g}' for f in fades)} s"
                         + (f", {n_fill} channels filled" if n_fill else ""))
        if not lines:
            return "No Beat Go scene found."
        return _save(pr) + "\n" + "\n".join(lines)
    except Exception as e:
        return _err(e)


@mcp.tool()
def remove_mappings(project: str | None = None, kind: str | None = None, prefix: str | None = None,
                    confirm: bool = False) -> str:
    """Remove mappings, filtered by kind (keyboard/midi/touch/osc) and/or event prefix. Requires confirm=true."""
    try:
        pr = _load(project)
        kinds = {"keyboard": 0, "midi": 1, "touch": 2, "osc": 3}
        k = kinds.get(kind.lower()) if kind else None
        if not confirm:
            return "Confirm with confirm=true (removes mappings permanently, a backup is created)."
        n = pr.remove_shortcuts(k, prefix)
        return _save(pr) + f"\n{n} mappings removed."
    except Exception as e:
        return _err(e)


# ======================================================================= Live
@mcp.tool()
def screenshot_daslight(max_width: int = 1600):
    """Screenshot of the Daslight main window (brings it to the front). This is how you see what Daslight is currently showing."""
    try:
        return Image(data=live.screenshot(max_width=max_width), format="png")
    except Exception as e:
        return _err(e)


@mcp.tool()
def save_in_daslight(project: str | None = None) -> str:
    """Save the open project in Daslight (Ctrl+S) so that unsaved changes (* in the title)
    end up in the file BEFORE file changes + reload_in_daslight follow. Checks that the file was
    rewritten."""
    try:
        p = _resolve_project_path(project)
        if not live.project_open_in_daslight(p):
            return f"Daslight does not have {p.name} open – nothing saved."
        r = live.save_project(p)
        return {"saved": f"Saved in Daslight: {p}",
                "unchanged": "File not rewritten (no changes or Ctrl+S did not arrive) – check with screenshot_daslight.",
                "not_foreground": "Daslight window not in the foreground – not saved."}.get(r, r)
    except Exception as e:
        return _err(e)


@mcp.tool()
def open_in_daslight(project: str | None = None) -> str:
    """Starts Daslight with the project (if Daslight is not running)."""
    try:
        p = _resolve_project_path(project)
        if live.daslight_pids():
            return ("Daslight is already running. For a different/updated project: reload_in_daslight "
                    "(closes Daslight without saving) or File → Open in Daslight.")
        live.launch(p)
        return f"Daslight started with {p}"
    except Exception as e:
        return _err(e)


@mcp.tool()
def reload_in_daslight(project: str | None = None, confirm: bool = False) -> str:
    """Close Daslight and restart it with the project so that file changes get loaded.

    WARNING: Unsaved changes in Daslight are lost (if Daslight asks when closing, the dialog
    appears – then look at screenshot_daslight). Only with confirm=true.
    """
    try:
        p = _resolve_project_path(project)
        if not confirm:
            return f"Would close Daslight and restart it with {p}. Confirm with confirm=true."
        if live.daslight_pids():
            r = live.close_window()
            if r.startswith("dialog:") or r == "timeout":
                return (f"Daslight was not closed ({r}). Look at screenshot_daslight; "
                        "in a save dialog choose do NOT save, then call again.")
        live.launch(p)
        dlg = live.confirm_interface_dialog()
        return f"Daslight restarted with {p} (interface dialog: {dlg})"
    except Exception as e:
        return _err(e)


@mcp.tool()
def osc_send(address: str, value: float | int | str | None = 1, port: int | None = None) -> str:
    """Sends an OSC message to Daslight (default 127.0.0.1, port from the Daslight settings or 7000)."""
    try:
        args = [] if value is None else [value]
        return live.osc_send(address, *args, port=port)
    except Exception as e:
        return _err(e)


@mcp.tool()
def trigger_scene(scene: str, project: str | None = None, bank: str | None = None,
                  value: float = 1.0, prefix: str = OSC_PREFIX) -> str:
    """Switch a scene live in Daslight (via OSC). Prerequisite: map_scenes_to_osc has been run
    and the project is reloaded in Daslight; OSC input active in Daslight."""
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
            return "This scene has no OSC mapping – run map_scenes_to_osc first and reload the project."
        return live.osc_send(addr, float(value))
    except Exception as e:
        return _err(e)


# ======================================================================= Backups
@mcp.tool()
def list_backups(project: str | None = None) -> str:
    """Backups (created automatically before every change), newest first."""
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
    """Restores a backup (the current project is backed up first). Requires confirm=true."""
    try:
        src = BACKUP_DIR / backup_name
        if not src.exists():
            raise DvcError("Backup not found")
        target = _resolve_project_path(project or re.sub(r"_\d{8}-\d{6}(-\d+)?$", "", src.stem))
        if not confirm:
            return f"Would replace {target} with {src.name}. Confirm with confirm=true."
        pr = Project(src)
        pr.path = target
        bak = pr.save(target, backup_dir=BACKUP_DIR)
        return f"Restored: {target} (previous state backed up as {bak.name if bak else '-'})"
    except Exception as e:
        return _err(e)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
