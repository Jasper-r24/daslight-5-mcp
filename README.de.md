**Deutsch** | [English](README.md)

# Daslight 5 MCP

MCP-Server, mit dem Claude (Claude Code / Claude Desktop) **Daslight 5** programmieren, sehen und live steuern kann:
Projekte (.dvc) lesen und ändern, Szenen, Step-Szenen, Effekte (FX-Generatoren), Superszenen mit Audio,
MIDI-/OSC-Mappings, Screenshots und Live-Trigger per OSC.

> Inoffizielles Projekt, nicht von Nicolaudie/Daslight. Das .dvc-Format wurde durch Ausprobieren ermittelt –
> vor jeder Änderung legt der Server ein Backup an. Benutzung auf eigene Verantwortung.

## Voraussetzungen
- Windows 10/11 mit **Daslight 5** (für Live-Funktionen; Dateien bearbeiten geht auch ohne laufendes Daslight)
- **Python 3.10+** (`winget install Python.Python.3.13`)
- **Claude Code** (CLI oder Desktop-App) oder ein anderer MCP-Client
- Für Live-Steuerung: in Daslight *Einstellungen → OSC* den OSC-Eingang aktivieren

## Installation
```powershell
git clone https://github.com/Jasper-r24/daslight-5-mcp.git
cd daslight-5-mcp
.\setup.ps1
```
`setup.ps1` legt eine Python-Umgebung (`.venv`) an, installiert die Pakete, meldet den Server in Claude Code für
alle Ordner an (`claude mcp add -s user daslight …`) und prüft, ob Daslight gefunden wird. Danach Claude Code neu starten.

Optionen:
| Parameter | Zweck |
|---|---|
| `-UserRules "C:\…\regeln.md"` | Eigene feste Regeln (Text/Markdown), die Claude bei jeder Nutzung des Servers bekommt |
| `-ProjectDirs "D:\Shows;E:\Licht"` | Zusätzliche Ordner mit .dvc-Projekten |
| `-DaslightDir "D:\Daslight 5"` | Daslight-Ordner, falls er nicht automatisch gefunden wird |

Aktualisieren: `.\update.ps1` (git pull + Pakete), danach Claude Code neu starten.

Manuelle Anmeldung (andere Clients), z.B. in `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "daslight": {
      "command": "C:\\…\\daslight-5-mcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\…\\daslight-5-mcp\\run_server.py"],
      "env": { "PYTHONIOENCODING": "utf-8" }
    }
  }
}
```

VS Code (GitHub Copilot): nach `setup.ps1` den Server ins Benutzerprofil importieren mit
```powershell
code --add-mcp '{\"name\":\"daslight\",\"type\":\"stdio\",\"command\":\"C:\\…\\daslight-5-mcp\\.venv\\Scripts\\python.exe\",\"args\":[\"C:\\…\\daslight-5-mcp\\run_server.py\"],\"env\":{\"PYTHONIOENCODING\":\"utf-8\"}}'
```
(oder denselben Eintrag unter `servers` in `mcp.json` ergänzen). Blockiert PowerShell das Skript: `powershell -ExecutionPolicy Bypass -File .\setup.ps1`.

### Umgebungsvariablen
| Variable | Standard | Bedeutung |
|---|---|---|
| `DASLIGHT_DIR` | automatisch (Registry, `C:\Daslight 5\…`, Programme) | Daslight-Installationsordner (`Daslight 5.exe`, `_global.ini`) |
| `DASLIGHT_PROJECT_DIRS` | – | Zusätzliche Projektordner (`;`-getrennt). Immer durchsucht: Dokumente\Daslight 5, Desktop (auch OneDrive) und Daslights „zuletzt geöffnet“ |
| `DASLIGHT_USER_RULES` | – | Datei mit eigenen Regeln, wird an die Server-Anweisungen angehängt |
| `DASLIGHT_BACKUP_DIR` | `backups\` im Repo | Ablage der automatischen Backups |
| `DASLIGHT_OSC_HOST` / `DASLIGHT_OSC_PORT` | `127.0.0.1` / aus `_global.ini` | OSC-Ziel |

## Was er kann

| Bereich | Tools |
|---|---|
| Überblick | `daslight_status`, `list_projects`, `project_overview`, `list_fixtures`, `fixture_details`, `list_groups`, `get_scene`, `dmx_address_map` |
| Szenen | `create_bank`, `rename_bank`, `delete_bank`, `create_scene`, `update_scene`, `create_step_scene`, `duplicate_scene`, `move_scene`, `delete_scene` |
| Effekte | `fx_catalog`, `create_fx_scene`, `add_fx_to_scene`, `update_fx`, `create_move_scene` (Move FX für Moving Heads) |
| Shows | `create_super_scene` (Timeline mit Szenen-Blöcken und Audio) |
| Theater | `create_step_scene(go_cues=true)`, `press_go`, `build_go_fades`, `go_fade_recipe` |
| Gruppen / Patch | `create_group`, `update_group`, `list_fixture_types`, `add_fixtures`, `edit_fixture`, `remove_fixture` |
| Mappings | `list_mappings`, `map_scenes_to_osc`, `map_scene` (Tastatur/MIDI/OSC), `map_action` (GO, BPM-Tap, Scene Dimmer …), `remove_mappings` |
| Live | `screenshot_daslight`, `open_in_daslight`, `reload_in_daslight`, `save_in_daslight`, `trigger_scene`, `osc_send` |
| Sicherheit | `list_backups`, `restore_backup` – vor jeder Änderung wird automatisch ein Backup angelegt |

Werte-Angaben (z. B. bei `create_scene`):

```json
{
  "Bühne":        {"dimmer": "80%"},
  "Fluter":       {"color": "orange", "dimmer": 255},
  "#16-19":       {"pan": 128, "tilt": 60, "Color Wheel": "Red", "gobo": "Gobo 3"},
  "1.217":        {"white": 255}
}
```

- Fixture-Referenz: `#3`, `#3-6`, `1.25` (Universum.Adresse), Gruppenname, Fixture-Name, `*`
- Kanal: Kanalname aus Daslight oder Alias (`dimmer`, `red`, `green`, `blue`, `white`, `amber`, `uv`, `pan`, `tilt`, `zoom`, `focus`, `shutter`, `colorwheel`, `gobo`, …) oder `color` mit `#RRGGBB`/Farbname
- Wert: `0–255`, `"50%"`, Presetname (`"Shutter open"`, `"Red"`), `"off"` = Kanal aus der Szene nehmen
- Wird ein Dimmer gesetzt, öffnet der Server den Shutter automatisch (sonst bleiben Spots/Moving Heads dunkel)
- Standards: Szenen loopen endlos; Szenen mit „strob“ im Szenen- oder Banknamen werden Flash-Buttons

## Ablauf

1. Ungespeicherte Änderungen in Daslight mit `save_in_daslight` sichern.
2. Projekt per Tools ändern (Datei wird direkt bearbeitet, Backup wird angelegt).
3. `reload_in_daslight` (schließt Daslight **ohne zu speichern** und öffnet das Projekt neu).
4. `screenshot_daslight` zum Kontrollieren, `trigger_scene` zum Live-Schalten.

> Daslight hält das Projekt im Speicher. Wird nach einer Dateiänderung in Daslight gespeichert, überschreibt es
> die Änderungen. Darum nach Änderungen immer neu laden statt in Daslight zu speichern.

## Live-Steuerung per OSC

`map_scenes_to_osc` legt für jede Szene ein OSC-Mapping `/dl/<Bank>/<Szene>` an. Daslight empfängt OSC auf dem
Port aus *Einstellungen → OSC* (aus `_global.ini` gelesen). `trigger_scene` schickt die passende Nachricht.
Szenen in derselben Bank schließen sich gegenseitig aus (Daslight-Verhalten).

## Dateiformat (reverse engineered)

- `.dvc` = XML. Patch (`<PATCHS DATA>`) = base64 + Qt-qCompress (4 Byte Länge + zlib) mit eingebetteter Fixture-Bibliothek.
- `FIXTUREDATA` = base64(zlib) aus `uint16 N, int16[N] DMX (-1 = leer), uint32 Beams, je Beam 13×float16 + 1 Byte`.
- Zeiten (Fade, Step-Wartezeit) in **1/25 s**, Effekt- und Timeline-Zeiten in ms. `TARGETINDEX` einer Szenen-Aktion = Bank×1000 + Szene.
- Mapping-Typen: 0 Tastatur, 1 MIDI (`status:kanal:note:wert:Gerät`), 2 Touch, 3 OSC (`/adresse:wert`), 5 Interface-Taste.
- Effekt-Racks: 2 Color FX, 3 Chaser, 4 Move FX, 5 Color Mappings, 6 Mappings, 7 Value FX, 8 Curve FX – IDs und Parameter in `daslight_mcp/fx.py`.
  **Falsche Effekt-IDs lassen Daslight beim Laden abstürzen** – nur Einträge aus `fx_catalog` verwenden.
- Die Daslight-Bibliothek (`ScanLibrary/*.ssl2`) ist verschlüsselt. Neue Gerätetypen einmal in Daslight patchen,
  danach kann der Server sie (aus jedem Projekt) weiterverwenden.

## Tests

`tests/check_roundtrip.py` (alle gefundenen Projekte verlustfrei neu schreiben, nur in einen Temp-Ordner),
`tests/check_codec.py`, `tests/mcp_handshake.py` (startet den Server wie Claude Code). Aus dem Repo-Ordner starten:
`.venv\Scripts\python tests\mcp_handshake.py`

## Lizenz

MIT
