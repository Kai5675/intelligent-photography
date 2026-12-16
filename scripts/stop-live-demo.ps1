$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $project
$python = & (Join-Path $PSScriptRoot 'project-python.ps1')
& $python -B -X utf8 -m hk_agent.launch --stop
exit $LASTEXITCODE
