"""Live-Anbindung an das laufende Daslight 5: Prozess/Fenster, Screenshot, OSC."""
from __future__ import annotations

import configparser
import ctypes
import ctypes.wintypes as wt
import io
import os
import socket
import struct
import subprocess
import time
from pathlib import Path

def _find_daslight_dir() -> Path:
    """Daslight-Installationsordner: Umgebungsvariable DASLIGHT_DIR, sonst Registry / übliche Orte."""
    env = os.environ.get("DASLIGHT_DIR")
    if env:
        return Path(env)
    cands: list[Path] = []
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    k = winreg.OpenKey(root, key)
                except OSError:
                    continue
                for i in range(winreg.QueryInfoKey(k)[0]):
                    try:
                        sk = winreg.OpenKey(k, winreg.EnumKey(k, i))
                        if "daslight" in str(winreg.QueryValueEx(sk, "DisplayName")[0]).lower():
                            loc = winreg.QueryValueEx(sk, "InstallLocation")[0]
                            if loc:
                                cands.append(Path(loc))
                    except OSError:
                        pass
    except ImportError:
        pass
    cands += [Path(r"C:\Daslight 5\Daslight 5"), Path(r"C:\Daslight 5")]
    for var in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(var)
        if base:
            cands += [Path(base) / "Daslight 5", Path(base) / "Daslight 5" / "Daslight 5", Path(base) / "Daslight"]
    for c in cands:
        if (c / "Daslight 5.exe").exists():
            return c
    for c in cands:
        if c.exists():
            for exe in c.glob("**/Daslight 5.exe"):
                return exe.parent
    return Path(r"C:\Daslight 5\Daslight 5")


DASLIGHT_DIR = _find_daslight_dir()
DASLIGHT_EXE = DASLIGHT_DIR / "Daslight 5.exe"
GLOBAL_INI = DASLIGHT_DIR / "_global.ini"
OSC_HOST = os.environ.get("DASLIGHT_OSC_HOST", "127.0.0.1")
OSC_PORT = int(os.environ.get("DASLIGHT_OSC_PORT", "7000"))

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


# ---------------------------------------------------------------- Prozess
def daslight_pids() -> list[int]:
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Daslight 5.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, encoding="oem", errors="replace", creationflags=0x08000000).stdout
    pids = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) > 1 and parts[0].lower().startswith("daslight"):
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


def _windows_of(pids: list[int]) -> list[tuple[int, str, tuple[int, int, int, int]]]:
    res = []
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            r = wt.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            w, h = r.right - r.left, r.bottom - r.top
            if (w > 50 and h > 50) or user32.IsIconic(hwnd):   # minimiert: Rechteck winzig bei -32000
                res.append((hwnd, buf.value, (r.left, r.top, r.right, r.bottom)))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    res.sort(key=lambda x: -((x[2][2] - x[2][0]) * (x[2][3] - x[2][1])))
    return res


def daslight_windows() -> list[dict]:
    pids = daslight_pids()
    if not pids:
        return []
    return [{"hwnd": h, "title": t, "rect": r} for h, t, r in _windows_of(pids)]


def status() -> dict:
    pids = daslight_pids()
    wins = daslight_windows() if pids else []
    return {"running": bool(pids), "pids": pids, "windows": [w["title"] for w in wins],
            "exe": str(DASLIGHT_EXE), "osc": osc_settings()}


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def current_project() -> str | None:
    """Zuletzt in Daslight geöffnetes Projekt (erster Eintrag der Recent-Liste)."""
    rf = recent_files()
    return rf[0] if rf else None


def project_open_in_daslight(project_path: Path) -> bool:
    if not daslight_pids():
        return False
    cur = current_project()
    return bool(cur) and _norm(cur) == _norm(project_path)


def launch(project: Path | None = None) -> str:
    if not DASLIGHT_EXE.exists():
        raise RuntimeError(f"Daslight nicht gefunden: {DASLIGHT_EXE}")
    args = [str(DASLIGHT_EXE)] + ([str(project)] if project else [])
    subprocess.Popen(args, cwd=str(DASLIGHT_DIR))
    for _ in range(60):
        time.sleep(0.5)
        if daslight_windows():
            break
    return "gestartet"


def _press_enter_on(hwnd: int) -> None:
    user32.keybd_event(0x12, 0, 0, 0)
    user32.SetForegroundWindow(hwnd)
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.3)
    user32.keybd_event(0x0D, 0, 0, 0)
    user32.keybd_event(0x0D, 0, 2, 0)


def confirm_interface_dialog(wait: float = 25) -> str:
    """Nach dem Start erscheint "Connected interface – DVC GOLD" mit Knopf "Start" (Standardknopf).
    Wartet bis Daslight geladen ist und bestätigt mit Enter. Rückgabe: Liste der Fenstertitel danach."""
    # Der Dialog ist ein eigenes, rahmenloses Fenster (Titel ebenfalls "Daslight 5", ca. 750x700 px).
    # "Start" liegt mittig bei ~47,7 % der Höhe; Klick per Fenster-Nachricht (keine echte Maus).
    WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON = 0x0201, 0x0202, 0x0001
    t0 = time.time()
    while True:
        wins = daslight_windows()
        dlg = [w for w in wins if 500 < (w["rect"][2] - w["rect"][0]) < 1000
               and 500 < (w["rect"][3] - w["rect"][1]) < 900]
        if dlg:
            h = dlg[0]["hwnd"]
            l, t, r, b = dlg[0]["rect"]
            x, y = (r - l) // 2, int((b - t) * 0.477)
            lp = (y << 16) | x
            time.sleep(2)                       # Dialog erst fertig aufbauen lassen
            for _ in range(10):                 # notfalls mehrmals klicken, bis er zu ist
                user32.PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, lp)
                user32.PostMessageW(h, WM_LBUTTONUP, 0, lp)
                time.sleep(1.5)
                if not any(w["hwnd"] == h for w in daslight_windows()):
                    return "Start geklickt"
            return "Start geklickt (Dialog noch offen!)"
        if time.time() - t0 > wait:
            return "kein Interface-Dialog gefunden"
        time.sleep(1)


def close_window(confirm_quit: bool = True, timeout: float = 15) -> str:
    """Daslight beenden (ohne zu speichern). Bestätigt den Dialog "Some scenes are playing" (QUIT).
    Rückgabe: "closed", "not_running" oder "dialog:<Titel>" bei einem unbekannten Dialog."""
    wins = daslight_windows()
    if not wins:
        return "not_running"
    main = next((w for w in wins if w["title"] == "Daslight 5"), wins[0])
    WM_CLOSE = 0x0010
    user32.PostMessageW(main["hwnd"], WM_CLOSE, 0, 0)
    t0 = time.time()
    pressed = set()
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        if not daslight_pids():
            return "closed"
        for w in daslight_windows():
            if w["hwnd"] == main["hwnd"]:
                continue
            if w["title"].upper().startswith("QUIT") and confirm_quit and w["hwnd"] not in pressed:
                _press_enter_on(w["hwnd"])
                pressed.add(w["hwnd"])
            elif w["title"].upper().startswith("SAVE") and confirm_quit and w["hwnd"] not in pressed:
                # "Save modifications to project?" → NIEMALS speichern (würde Datei-Änderungen
                # überschreiben): Knopf "NO" (rechts der Mitte, unten) per Fenster-Nachricht klicken.
                l, t, r, b = w["rect"]
                x, y = int((r - l) * 0.679), int((b - t) * 0.82)
                lp = (y << 16) | x
                user32.PostMessageW(w["hwnd"], 0x0201, 0x0001, lp)
                user32.PostMessageW(w["hwnd"], 0x0202, 0, lp)
                pressed.add(w["hwnd"])
            elif not w["title"].upper().startswith(("QUIT", "SAVE")):
                return "dialog:" + w["title"]
    return "closed" if not daslight_pids() else "timeout"


def bring_to_front() -> bool:
    wins = daslight_windows()
    if not wins:
        return False
    h = wins[0]["hwnd"]
    SW_RESTORE = 9
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    # Fokus-Diebstahl-Sperre umgehen: ALT kurz drücken
    user32.keybd_event(0x12, 0, 0, 0)
    user32.SetForegroundWindow(h)
    user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.3)
    return True


def save_project(project_path: Path, timeout: float = 15) -> str:
    """Projekt in Daslight speichern (Strg+S an das Hauptfenster) und warten, bis die Datei neu geschrieben ist.
    Rückgabe: "saved", "unchanged" (Datei nicht neu geschrieben – evtl. nichts zu speichern) oder "dialog:<Titel>"."""
    if not daslight_windows():
        return "not_running"
    before = project_path.stat().st_mtime if project_path.exists() else 0
    bring_to_front()
    main = next((w for w in daslight_windows() if w["title"] == "Daslight 5"), None)
    if main and user32.GetForegroundWindow() != main["hwnd"]:
        return "not_foreground"
    VK_CONTROL, VK_S, KEYUP = 0x11, 0x53, 2
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_S, 0, 0, 0)
    user32.keybd_event(VK_S, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(0.5)
        if project_path.exists() and project_path.stat().st_mtime != before:
            time.sleep(1.0)   # fertig schreiben lassen
            return "saved"
        others = [w for w in daslight_windows() if w["title"] != "Daslight 5"]
        if others:
            return "dialog:" + others[0]["title"]
    return "unchanged"


def screenshot(max_width: int = 1600, front: bool = True, window_index: int = 0) -> bytes:
    from PIL import ImageGrab
    wins = daslight_windows()
    if not wins:
        raise RuntimeError("Daslight läuft nicht oder hat kein sichtbares Fenster.")
    if front:
        bring_to_front()
        wins = daslight_windows()
    w = wins[min(window_index, len(wins) - 1)]
    l, t, r, b = w["rect"]
    img = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
    if img.width > max_width:
        img = img.resize((max_width, int(img.height * max_width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------- Einstellungen
def _read_ini() -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str
    try:
        cp.read_string(GLOBAL_INI.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        pass
    return cp


def recent_files() -> list[str]:
    cp = _read_ini()
    raw = cp.get("files", "recentFileList", fallback="")
    return [p.strip().replace("\\\\", "\\") for p in raw.split(",") if p.strip()]


def osc_settings() -> dict:
    cp = _read_ini()
    sec = cp["OSC"] if cp.has_section("OSC") else {}
    return {
        "input_mode": sec.get("OSCIntput", "?") if sec else "?",
        "incoming_port": int(sec.get("IncomingPort", OSC_PORT)) if sec else OSC_PORT,
        "send_to": f"{OSC_HOST}:{int(sec.get('IncomingPort', OSC_PORT)) if sec else OSC_PORT}",
    }


# ---------------------------------------------------------------- OSC
def _osc_str(s: str) -> bytes:
    b = s.encode("utf-8") + b"\x00"
    return b + b"\x00" * ((4 - len(b) % 4) % 4)


def osc_message(address: str, *args) -> bytes:
    tags = ","
    payload = b""
    for a in args:
        if isinstance(a, bool):
            tags += "T" if a else "F"
        elif isinstance(a, int):
            tags += "i"; payload += struct.pack(">i", a)
        elif isinstance(a, float):
            tags += "f"; payload += struct.pack(">f", a)
        else:
            tags += "s"; payload += _osc_str(str(a))
    return _osc_str(address) + _osc_str(tags) + payload


def osc_send(address: str, *args, host: str | None = None, port: int | None = None) -> str:
    port = port or osc_settings()["incoming_port"]
    host = host or OSC_HOST
    pkt = osc_message(address, *args)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(pkt, (host, port))
    return f"OSC {address} {list(args)} -> {host}:{port}"


def udp_ports_of_daslight() -> list[int]:
    pids = daslight_pids()
    if not pids:
        return []
    out = subprocess.run(["netstat", "-ano", "-p", "UDP"], capture_output=True, text=True, encoding="oem", errors="replace",
                         creationflags=0x08000000).stdout
    ports = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0] == "UDP" and parts[-1].isdigit() and int(parts[-1]) in pids:
            try:
                ports.add(int(parts[1].rsplit(":", 1)[1]))
            except ValueError:
                pass
    return sorted(ports)
