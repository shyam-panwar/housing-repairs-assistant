# Start the Housing Repairs Assistant on http://localhost:8765
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) {
    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}

if (-not $env:ANTHROPIC_API_KEY -and $env:TRIAGE_ENGINE -ne "rules") {
    Write-Host "ANTHROPIC_API_KEY is not set, so the app will use the offline rules engine." -ForegroundColor Yellow
    Write-Host "To use Claude: `$env:ANTHROPIC_API_KEY = 'sk-ant-...'  then run this script again." -ForegroundColor Yellow
}

Write-Host "Open http://localhost:8765  (tenant chat)  and  http://localhost:8765/#dashboard  (staff view)" -ForegroundColor Cyan
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8765
