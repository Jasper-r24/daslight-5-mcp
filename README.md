[Deutsch](README.de.md) | **English**

# Daslight 5 MCP

A Model Context Protocol (MCP) server that lets Claude (Claude Code / Claude Desktop) program, inspect and live-control **Daslight 5**, the DMX lighting software, on Windows:
read and edit projects (.dvc), scenes, step scenes, effects (FX generators), super scenes with audio,
MIDI/OSC mappings, screenshots and live triggers via OSC.

The server's tool descriptions and messages are in English. German inputs (e.g. color names like `rot`/`blau`, channel aliases like `farbe`) are still accepted.

> Unofficial project, not affiliated with Nicolaudie/Daslight. The .dvc format was worked out by trial and error –
> the server creates a backup before every change. Use at your own risk.

## Requirements
- Windows 10/11 with **Daslight 5** (for the live functions; editing files also works without a running Daslight)
- **Python 3.10+** (`winget install Python.Python.3.13`)
- **Claude Code** (CLI or desktop app) or another MCP client
- For live control: enable the OSC input in Daslight under *Settings → OSC*

## Installation
```powershell
git clone https://github.com/Jasper-r24/daslight-5-mcp.git
cd daslight-5-mcp
.\setup.ps1
```
`setup.ps1` creates a Python environment (`.venv`), installs the packages, registers the server in Claude Code for
all folders (`claude mcp add -s user daslight …`) and checks whether Daslight is found. Then restart Claude Code.

Options:
| Parameter | Purpose |
|---|---|
| `-UserRules "C:\…\rules.md"` | Your own fixed rules (text/Markdown) that Claude receives every time it uses the server |
| `-ProjectDirs "D:\Shows;E:\Lighting"` | Additional folders containing .dvc projects |
| `-DaslightDir "D:\Daslight 5"` | Daslight folder, if it is not found automatically |

Update: `.\update.ps1` (git pull + packages), then restart Claude Code.

Manual registration (other clients), e.g. in `claude_desktop_config.json`:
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

VS Code (GitHub Copilot): after `setup.ps1`, import the server into your user profile with
```powershell
code --add-mcp '{\"name\":\"daslight\",\"type\":\"stdio\",\"command\":\"C:\\…\\daslight-5-mcp\\.venv\\Scripts\\python.exe\",\"args\":[\"C:\\…\\daslight-5-mcp\\run_server.py\"],\"env\":{\"PYTHONIOENCODING\":\"utf-8\"}}'
```
(or add the same entry under `servers` in `mcp.json`). If PowerShell blocks the script, run `powershell -ExecutionPolicy Bypass -File .\setup.ps1`.

### Environment variables
| Variable | Default | Meaning |
|---|---|---|
| `DASLIGHT_DIR` | automatic (registry, `C:\Daslight 5\…`, Program Files) | Daslight installation folder (`Daslight 5.exe`, `_global.ini`) |
| `DASLIGHT_PROJECT_DIRS` | – | Additional project folders (`;`-separated). Always searched: Documents\Daslight 5, Desktop (including OneDrive) and Daslight's "recently opened" list |
| `DASLIGHT_USER_RULES` | – | File with your own rules, appended to the server instructions |
| `DASLIGHT_BACKUP_DIR` | `backups\` in the repo | Location of the automatic backups |
| `DASLIGHT_OSC_HOST` / `DASLIGHT_OSC_PORT` | `127.0.0.1` / from `_global.ini` | OSC target |

## What it can do

| Area | Tools |
|---|---|
| Overview | `daslight_status`, `list_projects`, `project_overview`, `list_fixtures`, `fixture_details`, `list_groups`, `get_scene`, `dmx_address_map` |
| Scenes | `create_bank`, `rename_bank`, `delete_bank`, `create_scene`, `update_scene`, `create_step_scene`, `duplicate_scene`, `move_scene`, `delete_scene` |
| Effects | `fx_catalog`, `create_fx_scene`, `add_fx_to_scene`, `update_fx`, `create_move_scene` (Move FX for moving heads) |
| Shows | `create_super_scene` (timeline with scene blocks and audio) |
| Theater | `create_step_scene(go_cues=true)`, `press_go`, `build_go_fades`, `go_fade_recipe` |
| Groups / patch | `create_group`, `update_group`, `list_fixture_types`, `add_fixtures`, `edit_fixture`, `remove_fixture` |
| Mappings | `list_mappings`, `map_scenes_to_osc`, `map_scene` (keyboard/MIDI/OSC), `map_action` (GO, BPM tap, Scene Dimmer …), `remove_mappings` |
| Live | `screenshot_daslight`, `open_in_daslight`, `reload_in_daslight`, `save_in_daslight`, `trigger_scene`, `osc_send` |
| Safety | `list_backups`, `restore_backup` – a backup is created automatically before every change |

Value specifications (e.g. for `create_scene`):

```json
{
  "Stage":        {"dimmer": "80%"},
  "Floodlight":   {"color": "orange", "dimmer": 255},
  "#16-19":       {"pan": 128, "tilt": 60, "Color Wheel": "Red", "gobo": "Gobo 3"},
  "1.217":        {"white": 255}
}
```

- Fixture reference: `#3`, `#3-6`, `1.25` (universe.address), group name, fixture name, `*`
- Channel: channel name from Daslight or an alias (`dimmer`, `red`, `green`, `blue`, `white`, `amber`, `uv`, `pan`, `tilt`, `zoom`, `focus`, `shutter`, `colorwheel`, `gobo`, …) or `color` with `#RRGGBB`/color name
- Value: `0–255`, `"50%"`, preset name (`"Shutter open"`, `"Red"`), `"off"` = remove the channel from the scene
- When a dimmer is set, the server opens the shutter automatically (otherwise spots/moving heads stay dark)
- Defaults: scenes loop endlessly; scenes with "strob" in the scene or bank name (e.g. "strobe") become flash buttons

## Workflow

1. Save any unsaved changes in Daslight with `save_in_daslight`.
2. Change the project using the tools (the file is edited directly, a backup is created).
3. `reload_in_daslight` (closes Daslight **without saving** and reopens the project).
4. `screenshot_daslight` to check the result, `trigger_scene` to switch scenes live.

> Daslight keeps the project in memory. If you save in Daslight after a file change, it overwrites
> the changes. So always reload after making changes instead of saving in Daslight.

## Live control via OSC

`map_scenes_to_osc` creates an OSC mapping `/dl/<Bank>/<Scene>` for every scene. Daslight receives OSC on the
port from *Settings → OSC* (read from `_global.ini`). `trigger_scene` sends the matching message.
Scenes in the same bank are mutually exclusive (Daslight behavior).

## File format (reverse engineered)

- `.dvc` = XML. The patch (`<PATCHS DATA>`) = base64 + Qt qCompress (4-byte length + zlib) with an embedded fixture library.
- `FIXTUREDATA` = base64(zlib) of `uint16 N, int16[N] DMX (-1 = empty), uint32 beams, per beam 13×float16 + 1 byte`.
- Times (fade, step wait time) are in **1/25 s**, effect and timeline times in ms. The `TARGETINDEX` of a scene action = bank×1000 + scene.
- Mapping types: 0 keyboard, 1 MIDI (`status:channel:note:value:device`), 2 touch, 3 OSC (`/address:value`), 5 interface button.
- Effect racks: 2 Color FX, 3 Chaser, 4 Move FX, 5 Color Mappings, 6 Mappings, 7 Value FX, 8 Curve FX – IDs and parameters in `daslight_mcp/fx.py`.
  **Wrong effect IDs make Daslight crash on load** – only use entries from `fx_catalog`.
- Daslight's library (`ScanLibrary/*.ssl2`) is encrypted. Patch new fixture types in Daslight once,
  after which the server can reuse them (from any project).

## Tests

`tests/check_roundtrip.py` (rewrites all projects found without loss, only into a temp folder),
`tests/check_codec.py`, `tests/mcp_handshake.py` (starts the server the way Claude Code does). Run from the repo folder:
`.venv\Scripts\python tests\mcp_handshake.py`

## License

MIT
