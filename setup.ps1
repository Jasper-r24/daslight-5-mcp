<#
.SYNOPSIS
  Richtet den Daslight-MCP-Server auf diesem PC ein und meldet ihn in Claude Code an.

.EXAMPLE
  .\setup.ps1
  .\setup.ps1 -UserRules "C:\Pfad\regeln.md" -ProjectDirs "D:\Shows;E:\Licht"

.PARAMETER UserRules
  Optional: Datei mit eigenen festen Regeln (Markdown/Text). Wird an die Server-Anweisungen angehängt.
.PARAMETER ProjectDirs
  Optional: zusätzliche Ordner mit .dvc-Projekten, getrennt durch ";".
.PARAMETER DaslightDir
  Optional: Daslight-Installationsordner, falls er nicht automatisch gefunden wird.
#>
param(
    [string]$UserRules = "",
    [string]$ProjectDirs = "",
    [string]$DaslightDir = ""
)
$ErrorActionPreference = "Stop"
$Repo = $PSScriptRoot
$Venv = Join-Path $Repo ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"

Write-Host "== Daslight MCP Setup ==" -ForegroundColor Cyan
Write-Host "Ordner: $Repo"

# 1) Python-Umgebung
if (-not (Test-Path $Py)) {
    $base = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "-3.12", "-3.11", "-3.13", "-3.10", "-3") {
            & py $v -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { $base = @("py", $v); break }
        }
    }
    if (-not $base -and (Get-Command python -ErrorAction SilentlyContinue)) { $base = @("python") }
    if (-not $base) { throw "Python 3.10+ nicht gefunden. Installieren: winget install Python.Python.3.11" }
    Write-Host "Lege Python-Umgebung an ($($base -join ' ')) ..."
    if ($base.Count -gt 1) { & $base[0] $base[1] -m venv $Venv } else { & $base[0] -m venv $Venv }
}
Write-Host "Installiere Pakete ..."
& $Py -m pip install --upgrade pip --quiet
& $Py -m pip install -r (Join-Path $Repo "requirements.txt") --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install fehlgeschlagen" }

# 2) Pfad zum Server für eigene Skripte merken
[Environment]::SetEnvironmentVariable("DASLIGHT_MCP_DIR", $Repo, "User")
$env:DASLIGHT_MCP_DIR = $Repo

# 3) In Claude Code anmelden (für alle Ordner = Scope "user")
$envArgs = @("-e", "PYTHONIOENCODING=utf-8")
if ($UserRules)   { $envArgs += @("-e", "DASLIGHT_USER_RULES=$UserRules") }
if ($ProjectDirs) { $envArgs += @("-e", "DASLIGHT_PROJECT_DIRS=$ProjectDirs") }
if ($DaslightDir) { $envArgs += @("-e", "DASLIGHT_DIR=$DaslightDir") }
$runServer = Join-Path $Repo "run_server.py"

if (Get-Command claude -ErrorAction SilentlyContinue) {
    $ErrorActionPreference = "Continue"   # claude schreibt Hinweise nach stderr
    cmd /c "claude mcp remove daslight -s user >nul 2>&1"
    & claude mcp add daslight -s user @envArgs -- $Py $runServer
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = "Stop"
    if (-not $ok) { throw "claude mcp add fehlgeschlagen" }
    Write-Host "MCP-Server 'daslight' in Claude Code angemeldet (alle Ordner)." -ForegroundColor Green
} else {
    Write-Host "Claude-Code-CLI nicht gefunden. Diesen Eintrag selbst in die MCP-Konfiguration übernehmen:" -ForegroundColor Yellow
    $envObj = [ordered]@{ PYTHONIOENCODING = "utf-8" }
    if ($UserRules)   { $envObj.DASLIGHT_USER_RULES = $UserRules }
    if ($ProjectDirs) { $envObj.DASLIGHT_PROJECT_DIRS = $ProjectDirs }
    if ($DaslightDir) { $envObj.DASLIGHT_DIR = $DaslightDir }
    @{ mcpServers = @{ daslight = @{ type = "stdio"; command = $Py; args = @($runServer); env = $envObj } } } |
        ConvertTo-Json -Depth 5 | Write-Host
}

# 4) Kurztest
& $Py -c "import sys; sys.path.insert(0, r'$Repo'); from daslight_mcp import server, live; print('Server ok - Daslight-Ordner:', live.DASLIGHT_DIR, '(gefunden)' if live.DASLIGHT_EXE.exists() else '(NICHT gefunden - Parameter -DaslightDir)')"
Write-Host "Fertig. Claude Code neu starten, damit der Server geladen wird." -ForegroundColor Cyan
