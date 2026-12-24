<#
.SYNOPSIS
  Sets up the Daslight MCP server on this PC and registers it with Claude Code.

.EXAMPLE
  .\setup.ps1
  .\setup.ps1 -UserRules "C:\Path\rules.md" -ProjectDirs "D:\Shows;E:\Lighting"

.PARAMETER UserRules
  Optional: file with your own fixed rules (Markdown/text). Appended to the server instructions.
.PARAMETER ProjectDirs
  Optional: additional folders containing .dvc projects, separated by ";".
.PARAMETER DaslightDir
  Optional: Daslight installation folder, in case it is not found automatically.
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
Write-Host "Folder: $Repo"

# 1) Python environment
if (-not (Test-Path $Py)) {
    $base = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in "-3.13", "-3.12", "-3.11", "-3.10", "-3") {
            & py $v -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { $base = @("py", $v); break }
        }
    }
    if (-not $base -and (Get-Command python -ErrorAction SilentlyContinue)) { $base = @("python") }
    if (-not $base) { throw "Python 3.10+ not found. Install it with: winget install Python.Python.3.13" }
    Write-Host "Creating Python environment ($($base -join ' ')) ..."
    if ($base.Count -gt 1) { & $base[0] $base[1] -m venv $Venv } else { & $base[0] -m venv $Venv }
}
Write-Host "Installing packages ..."
& $Py -m pip install --upgrade pip --quiet
& $Py -m pip install -r (Join-Path $Repo "requirements.txt") --quiet
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# 2) Remember the server path for your own scripts
[Environment]::SetEnvironmentVariable("DASLIGHT_MCP_DIR", $Repo, "User")
$env:DASLIGHT_MCP_DIR = $Repo

# 3) Register with Claude Code (for all folders = scope "user")
$envArgs = @("-e", "PYTHONIOENCODING=utf-8")
if ($UserRules)   { $envArgs += @("-e", "DASLIGHT_USER_RULES=$UserRules") }
if ($ProjectDirs) { $envArgs += @("-e", "DASLIGHT_PROJECT_DIRS=$ProjectDirs") }
if ($DaslightDir) { $envArgs += @("-e", "DASLIGHT_DIR=$DaslightDir") }
$runServer = Join-Path $Repo "run_server.py"

if (Get-Command claude -ErrorAction SilentlyContinue) {
    $ErrorActionPreference = "Continue"   # claude writes notices to stderr
    cmd /c "claude mcp remove daslight -s user >nul 2>&1"
    & claude mcp add daslight -s user @envArgs -- $Py $runServer
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = "Stop"
    if (-not $ok) { throw "claude mcp add failed" }
    Write-Host "MCP server 'daslight' registered in Claude Code (all folders)." -ForegroundColor Green
} else {
    Write-Host "Claude Code CLI not found. Copy this entry into your MCP configuration yourself:" -ForegroundColor Yellow
    $envObj = [ordered]@{ PYTHONIOENCODING = "utf-8" }
    if ($UserRules)   { $envObj.DASLIGHT_USER_RULES = $UserRules }
    if ($ProjectDirs) { $envObj.DASLIGHT_PROJECT_DIRS = $ProjectDirs }
    if ($DaslightDir) { $envObj.DASLIGHT_DIR = $DaslightDir }
    @{ mcpServers = @{ daslight = @{ type = "stdio"; command = $Py; args = @($runServer); env = $envObj } } } |
        ConvertTo-Json -Depth 5 | Write-Host
}

# 4) Quick test
& $Py -c "import sys; sys.path.insert(0, r'$Repo'); from daslight_mcp import server, live; print('Server ok - Daslight folder:', live.DASLIGHT_DIR, '(found)' if live.DASLIGHT_EXE.exists() else '(NOT found - use the -DaslightDir parameter)')"
Write-Host "Done. Restart Claude Code so the server is loaded." -ForegroundColor Cyan
