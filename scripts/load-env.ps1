param([string]$Path = (Join-Path (Split-Path $PSScriptRoot -Parent) '.env'))
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Local .env file not found. Copy .env.example and fill it locally.' }
$values = @{}
foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
    if ($line -match '^\s*(#|$)') { continue }
    if ($line -notmatch '^\s*(DASHSCOPE_API_KEY|MCP_API_BASE|MCP_MODEL)\s*=\s*(.*?)\s*$') {
        throw 'Unsupported .env entry. Only the three keys in .env.example are accepted.'
    }
    $name, $value = $Matches[1], $Matches[2]
    if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
        $value = $value.Substring(1, $value.Length - 2)
    }
    if (-not $value -or $value -eq 'YOUR_API_KEY' -or $values.ContainsKey($name)) { throw 'Empty, placeholder or duplicate .env entry. No settings applied.' }
    $values[$name] = $value
}
if (-not $values.ContainsKey('DASHSCOPE_API_KEY')) { throw 'Missing DASHSCOPE_API_KEY. No settings applied.' }
foreach ($name in $values.Keys) { [Environment]::SetEnvironmentVariable($name, $values[$name], 'Process') }
Write-Host 'Model configuration loaded into this terminal process; values are not displayed.'
