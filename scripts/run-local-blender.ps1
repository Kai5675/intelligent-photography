param([switch]$ResolveOnly, [Parameter(ValueFromRemainingArguments=$true)][string[]]$BlenderArguments)
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot -Parent
$configPath = Join-Path $project 'configs/blender.local.json'
if (-not (Test-Path -LiteralPath $configPath) -and $env:HK_LOCAL_PROJECT) {
    $configPath = Join-Path $env:HK_LOCAL_PROJECT 'configs/blender.local.json'
}
$blenderExecutable = $env:HK_BLENDER_EXE
if (-not $blenderExecutable -and (Test-Path -LiteralPath $configPath -PathType Leaf)) {
    $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($config.executable -isnot [string]) { throw 'blender.local.json requires a string executable path.' }
    $blenderExecutable = $config.executable
}
if (-not $blenderExecutable) {
    $command = Get-Command blender -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { $blenderExecutable = $command.Source }
}
if (-not $blenderExecutable) { throw 'Set HK_BLENDER_EXE or copy configs/blender.example.json to blender.local.json and fill executable.' }
if (-not [IO.Path]::IsPathRooted($blenderExecutable)) { $blenderExecutable = Join-Path (Split-Path (Split-Path $configPath -Parent) -Parent) $blenderExecutable }
if (-not (Test-Path -LiteralPath $blenderExecutable -PathType Leaf)) { throw 'Configured local Blender executable does not exist.' }
$blenderExecutable = (Resolve-Path -LiteralPath $blenderExecutable).ProviderPath
if ($ResolveOnly) { return $blenderExecutable }
if (-not $BlenderArguments.Count) { throw 'Supply Blender arguments, for example --version or --python <script>.' }
& $blenderExecutable --background --factory-startup --disable-autoexec --python-exit-code 1 @BlenderArguments
exit $LASTEXITCODE
