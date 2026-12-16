param([string]$SceneFile='', [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $project
$python = & (Join-Path $PSScriptRoot 'project-python.ps1')
& (Join-Path $PSScriptRoot 'model-env.ps1')
$launchArguments = @('-u','-B','-X','utf8','-m','hk_agent.launch')
if ($SceneFile) { $launchArguments += @('--scene-file',$SceneFile) }
if ($NoBrowser) { $launchArguments += '--no-browser' }
& $python @launchArguments
exit $LASTEXITCODE
