# Holt die neueste Version des Servers von GitHub und aktualisiert die Python-Pakete.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
git pull --ff-only
& (Join-Path $PSScriptRoot ".venv\Scripts\python.exe") -m pip install -r requirements.txt --quiet
Write-Host "Aktualisiert. Claude Code neu starten, damit der Server neu geladen wird." -ForegroundColor Green
