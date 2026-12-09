$ErrorActionPreference = 'Continue'
function Section([string]$s) { Write-Output "`n=== $s ===" }
Section 'Identity and interactive sessions'
whoami
query user 2>&1
Section 'Blender and candidate MCP processes (no command-line arguments)'
$processes = @(Get-CimInstance Win32_Process)
$targets = @($processes | Where-Object { $_.Name -match 'blender|mcp|python|uvx?' })
foreach ($p in $targets) {
    $owner = Invoke-CimMethod -InputObject $p -MethodName GetOwner -ErrorAction SilentlyContinue
    [pscustomobject]@{Name=$p.Name;PID=$p.ProcessId;Session=$p.SessionId;Owner="$($owner.Domain)\$($owner.User)";Executable=$p.ExecutablePath} | Format-List
}
Section 'Listening ports for those processes and port 9876'
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -eq 9876 -or $_.OwningProcess -in $targets.ProcessId })
$listeners | Select-Object LocalAddress,LocalPort,OwningProcess | Format-Table -AutoSize
if (-not ($listeners | Where-Object LocalPort -eq 9876)) { Write-Output 'No 9876 listener found; netstat cross-check:'; netstat -ano -p tcp | Select-String ':9876\s' }
Section 'Read-only bounded candidate search'
$roots = @((Join-Path $env:APPDATA 'Blender Foundation'), 'C:\Program Files\Blender Foundation\Blender 5.2', 'D:\Virtual_flat', 'D:\vision', 'C:\Users\admin\AppData\Roaming\Blender Foundation\Blender')
foreach ($name in @('Desktop','Documents','Downloads','.local','.config')) { $roots += Join-Path $env:USERPROFILE $name }
foreach ($name in @('BLENDER_USER_SCRIPTS','BLENDER_SYSTEM_SCRIPTS','BLENDER_USER_EXTENSIONS')) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value) { $roots += $value }
}
$queue = New-Object System.Collections.Queue
foreach ($root in ($roots | Sort-Object -Unique)) {
    if (Test-Path -LiteralPath $root -PathType Container) { Write-Output "SEARCH_ROOT=$root"; $queue.Enqueue(@{Path=$root;Depth=0}) } else { Write-Output "MISSING_OR_INACCESSIBLE=$root" }
}
$files = @(); $count = 0; $candidateCount = 0
while ($queue.Count -gt 0 -and $count -lt 12000) {
    $node = $queue.Dequeue()
    foreach ($item in @(Get-ChildItem -LiteralPath $node.Path -Force -ErrorAction SilentlyContinue)) {
        $count++
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($item.PSIsContainer) {
            if ($item.Name -in @('.git','node_modules','__pycache__','.venv','venv','cache','Cache')) { continue }
            if ($item.Name -match 'mcp|blender' -and $candidateCount -lt 120) { Write-Output "DIRECTORY=$($item.FullName)"; $candidateCount++ }
            if ($node.Depth -lt 5) { $queue.Enqueue(@{Path=$item.FullName;Depth=$node.Depth+1}) }
        } elseif ($item.Extension -in @('.py','.toml','.md','.json') -and $item.Length -lt 600000) {
            if ($item.FullName -match 'mcp|blender' -or $item.Name -eq 'addon.py') { $files += $item }
        }
        if ($count -ge 12000) { break }
    }
}
Write-Output "Visited entries=$count; candidate source/config files=$($files.Count); pending directories=$($queue.Count)"
$matched = @()
foreach ($file in ($files | Sort-Object FullName -Unique)) {
    if ($file.Extension -eq '.py') {
        $hits = @(Select-String -LiteralPath $file.FullName -Pattern 'BlenderMCP|blendermcp|blender_mcp|ADDON_PROTOCOL_VERSION|EXPECTED_ADDON_PROTOCOL_VERSION' -List -ErrorAction SilentlyContinue)
        if ($hits.Count -gt 0 -or $file.Name -match 'blender_mcp') { $matched += $file }
    } elseif ($file.Name -eq 'pyproject.toml' -and $file.FullName -match 'mcp') {
        Write-Output "PACKAGE_METADATA=$($file.FullName)"
        Select-String -LiteralPath $file.FullName -Pattern '^\s*(name|version|requires-python)\s*=' | ForEach-Object { $_.Line }
    }
}
Section 'Existing MCP Python file fingerprints and relevant declarations (no execution)'
foreach ($file in ($matched | Select-Object -First 30)) {
    Write-Output "FILE=$($file.FullName)"
    Write-Output "SHA256=$((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash)"
    Write-Output "SIZE=$($file.Length)"
    Select-String -LiteralPath $file.FullName -Pattern '^\s*["'']?(name|version|blender)["'']?\s*[:=]|^\s*(ADDON_PROTOCOL_VERSION|EXPECTED_ADDON_PROTOCOL_VERSION|DEFAULT_HOST|DEFAULT_PORT|PORT|HTTP_HOST|HTTP_PORT|BACKEND)\s*=|^\s*def\s+(__init__|get_scene_info|get_object_info|get_addon_info|start_server)\b|\.bind\(|HTTPServer\(\(|BLENDER_HOST|BLENDER_PORT' | Select-Object -First 24 | ForEach-Object { '{0}: {1}' -f $_.LineNumber,$_.Line.Trim() }
}
if ($matched.Count -eq 0) { Write-Output 'No matching MCP Python files found in this bounded search.' }
Section 'Completion'
Write-Output 'Bounded search only. No files changed, code executed, Blender launched or socket commands sent. Addon enablement unverified.'
