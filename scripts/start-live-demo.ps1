param([string]$SceneFile='', [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $project
$python = & (Join-Path $PSScriptRoot 'project-python.ps1')
if (-not $env:DASHSCOPE_API_KEY -and (Test-Path -LiteralPath (Join-Path $project '.env'))) {
    & (Join-Path $PSScriptRoot 'load-env.ps1')
}
foreach ($name in @('DASHSCOPE_API_KEY','MCP_API_BASE','MCP_MODEL')) {
    if (-not [Environment]::GetEnvironmentVariable($name,'Process')) {
        $value = [Environment]::GetEnvironmentVariable($name,'User')
        if (-not $value) { $value = [Environment]::GetEnvironmentVariable($name,'Machine') }
        if ($value) { [Environment]::SetEnvironmentVariable($name,$value,'Process') }
        $value = $null
    }
}
$launchArguments = @('-u','-B','-X','utf8','-m','hk_agent.launch')
if ($SceneFile) { $launchArguments += @('--scene-file',$SceneFile) }
if ($NoBrowser) { $launchArguments += '--no-browser' }
& $python @launchArguments
exit $LASTEXITCODE
