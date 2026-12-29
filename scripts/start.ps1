$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path .venv\Scripts\python.exe)) {
    python -m venv .venv
    & .venv\Scripts\python.exe -m pip install -r requirements.lock
}
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
& .venv\Scripts\python.exe -m app.bot

