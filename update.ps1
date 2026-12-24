# Pulls the latest version of the server from GitHub and updates the Python packages.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
git pull --ff-only
& (Join-Path $PSScriptRoot ".venv\Scripts\python.exe") -m pip install -r requirements.txt --quiet
Write-Host "Updated. Restart Claude Code so the server is reloaded." -ForegroundColor Green
