$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $project
$python = Join-Path $project '.venv-demo/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $project '.venv/Scripts/python.exe' }
if (-not (Test-Path -LiteralPath $python)) { throw 'Project Python missing; keep the controller open and use Ctrl+C there.' }
& $python -B -X utf8 -m hk_agent.launch --stop
exit $LASTEXITCODE
