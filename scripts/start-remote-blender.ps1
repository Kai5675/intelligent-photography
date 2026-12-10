param([ValidateSet('legacy','lmh')][string]$Service='legacy', [ValidateRange(0,2147483647)][int]$StopPid=0,
      [string]$SceneFile='', [switch]$CpuRender,
      [ValidateRange(0,2147483647)][int]$ReplaceHKPid=0, [switch]$RefreshReviewedLauncher,
      [string]$LogDirectory='')
$ErrorActionPreference = 'Stop'
if ($CpuRender -and ($Service -ne 'lmh' -or -not $SceneFile -or $ReplaceHKPid -le 0 -or $StopPid -gt 0)) { throw 'CPU setup requires LMH, retained scene and explicit current HK PID.' }
if ($SceneFile -and $SceneFile -notmatch '^D:/Virtual_flat/hk/tests/[a-zA-Z0-9-]+/scene\.blend$') { throw 'SceneFile must be an HK test scene.blend path.' }
if ($RefreshReviewedLauncher -and ($Service -ne 'lmh' -or $CpuRender -or $StopPid -gt 0)) { throw 'Launcher refresh requires the regular LMH startup path.' }
$project = Split-Path $PSScriptRoot -Parent
$launcherName = if ($Service -eq 'lmh') { 'blender-lmh-service.py' } else { 'blender-headless-bridge.py' }
$servicePort = if ($Service -eq 'lmh') { 13854 } else { 9876 }
if ($Service -eq 'lmh' -and $StopPid -eq 0 -and -not $CpuRender) {
    $occupied = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -in @(13855,9877) })
    if ($occupied.Count) { $occupied | Format-Table LocalAddress,LocalPort,OwningProcess; throw 'Local LMH ports occupied; inspect before continuing.' }
}
$bridgeFile = Join-Path $PSScriptRoot $launcherName
$bridgeBase64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($bridgeFile))
$bridgeHash = (Get-FileHash -LiteralPath $bridgeFile -Algorithm SHA256).Hash
$cpuFile = Join-Path $PSScriptRoot 'configure-cpu-render.py'
$cpuBase64 = if ($CpuRender) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($cpuFile)) } else { '' }
$cpuHash = if ($CpuRender) { (Get-FileHash -LiteralPath $cpuFile -Algorithm SHA256).Hash } else { '' }
$remoteScript = @'
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$target = 'D:\Virtual_flat\hk\mcp\__LAUNCHER_NAME__'
if (__STOP_PID__ -gt 0) {
    $process = Get-CimInstance Win32_Process -Filter 'ProcessId=__STOP_PID__'
    if (-not $process) { throw 'Requested PID no longer exists.' }
    $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwner
    if ($process.Name -ne 'blender.exe' -or $owner.User -ine $env:USERNAME -or $owner.Domain -ine $env:COMPUTERNAME -or $process.CommandLine -notmatch [regex]::Escape($target)) { throw 'PID does not match this account and this project launcher; refusing to stop.' }
    Stop-Process -Id __STOP_PID__ -ErrorAction Stop
    Write-Output 'Stopped only verified project Blender PID __STOP_PID__.'
    exit 0
}
if ('__SERVICE__' -eq 'legacy' -and @(Get-Process blender -ErrorAction SilentlyContinue).Count -gt 0) { throw 'Blender is already running. Inspect ownership before launching another instance.' }
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq __SERVICE_PORT__)
if ('__CPU_RENDER__' -eq 'True') {
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
    $cpu = (Get-CimInstance Win32_Processor -ErrorAction Stop | Measure-Object LoadPercentage -Average).Average
    $freeMiB = [math]::Round($os.FreePhysicalMemory/1024)
    Write-Output "HK_CPU_RESOURCES load_percent=$cpu free_memory_mib=$freeMiB"
    if ($null -eq $cpu -or $cpu -gt 85 -or $freeMiB -lt 2048) { throw 'Conservative CPU/RAM preflight failed; existing HK process retained.' }
    if (-not (Test-Path -LiteralPath '__SCENE_FILE__' -PathType Leaf)) { throw 'Retained HK scene missing.' }
    if ((Get-FileHash -LiteralPath $target -Algorithm SHA256 -ErrorAction Stop).Hash -ne '__BRIDGE_HASH__') { throw 'HK launcher changed; existing process retained.' }
    $existingCpu = 'D:\Virtual_flat\hk\mcp\configure-cpu-render.py'
    if ((Test-Path -LiteralPath $existingCpu) -and (Get-FileHash -LiteralPath $existingCpu -Algorithm SHA256).Hash -ne '__CPU_HASH__') { throw 'Existing CPU setup differs; existing process retained.' }
    if ((Get-FileHash -LiteralPath 'D:\Virtual_flat\lmh\mcp_blender\blender_mcp_tcp.py' -Algorithm SHA256).Hash -ne '1838913C8DDB84C37C249596448C4246474025F4A68343423CF47176FE3EC113') { throw 'LMH source changed; existing process retained.' }
    $owners = @($listeners.OwningProcess | Sort-Object -Unique)
    if ($owners.Count -ne 1 -or $owners[0] -ne __REPLACE_PID__) { throw 'Listener PID changed; inspect before continuing.' }
    $process = Get-CimInstance Win32_Process -Filter 'ProcessId=__REPLACE_PID__'
    $owner = Invoke-CimMethod -InputObject $process -MethodName GetOwner
    if ($process.Name -ne 'blender.exe' -or $owner.User -ine $env:USERNAME -or $owner.Domain -ine $env:COMPUTERNAME -or $process.CommandLine -notmatch [regex]::Escape($target)) { throw 'Replacement PID does not match HK launcher and account.' }
    Stop-Process -Id __REPLACE_PID__ -ErrorAction Stop
    Wait-Process -Id __REPLACE_PID__ -Timeout 10 -ErrorAction SilentlyContinue
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq __SERVICE_PORT__)
}
if ($listeners.Count -gt 0) { $listeners | Format-Table LocalAddress,LocalPort,OwningProcess; throw 'Remote service port occupied; preserving existing listener.' }
Write-Output 'Remote service port __SERVICE_PORT__ is free. Existing Blender processes:'
Get-Process blender -ErrorAction SilentlyContinue | Select-Object Id,ProcessName
if ('__SERVICE__' -eq 'lmh') {
    $sourceHash = (Get-FileHash -LiteralPath 'D:\Virtual_flat\lmh\mcp_blender\blender_mcp_tcp.py' -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($sourceHash -ne '1838913C8DDB84C37C249596448C4246474025F4A68343423CF47176FE3EC113') { throw 'LMH source changed; review required.' }
}
foreach ($path in @('D:\Virtual_flat','D:\Virtual_flat\hk')) {
    $item = Get-Item -LiteralPath $path
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "Unsafe workspace path: $path" }
}
$directory = 'D:\Virtual_flat\hk\mcp'
if (Test-Path -LiteralPath $directory) {
    $item = Get-Item -LiteralPath $directory
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'mcp path is not an ordinary directory.' }
} else { $null = New-Item -ItemType Directory -Path $directory }
$target = Join-Path $directory '__LAUNCHER_NAME__'
if (Test-Path -LiteralPath $target) {
    $item = Get-Item -LiteralPath $target
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Launcher target is a link.' }
    $installedHash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    if ($installedHash -ne '__BRIDGE_HASH__') {
        if ('__REFRESH_LAUNCHER__' -ne 'True' -or $installedHash -ne '538E2B57461742AC84FA1F6B0F6289A3457C4A418F1DAD257A69F7B81DC2D59B') { throw 'Existing launcher differs; refusing to overwrite.' }
        [IO.File]::WriteAllBytes($target, [Convert]::FromBase64String('__BRIDGE_BASE64__'))
        Write-Output 'Updated only the verified previous HK launcher to the reviewed backend fingerprint.'
    }
} else { [IO.File]::WriteAllBytes($target, [Convert]::FromBase64String('__BRIDGE_BASE64__')) }
$cpuTarget = Join-Path $directory 'configure-cpu-render.py'
if ('__CPU_RENDER__' -eq 'True') {
    if (Test-Path -LiteralPath $cpuTarget) {
        $cpuItem = Get-Item -LiteralPath $cpuTarget
        if (($cpuItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or (Get-FileHash -LiteralPath $cpuTarget -Algorithm SHA256).Hash -ne '__CPU_HASH__') { throw 'Existing CPU setup differs; refusing overwrite.' }
    } else { [IO.File]::WriteAllBytes($cpuTarget, [Convert]::FromBase64String('__CPU_BASE64__')) }
}
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONUNBUFFERED = '1'
Write-Output 'Launching dedicated background Blender as:'
whoami
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    Write-Output 'Read-only GPU availability snapshot (MiB):'
    nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu --format=csv
}
Write-Output "Launcher=$target"
Write-Output 'No teammate scene opened; no render requested. Keep this SSH terminal open.'
if ('__CPU_RENDER__' -eq 'True') {
    & 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe' --background --factory-startup --disable-autoexec '__SCENE_FILE__' --threads 2 --python-exit-code 1 --python $cpuTarget --python $target
} elseif ('__SCENE_FILE__') {
    if (-not (Test-Path -LiteralPath '__SCENE_FILE__' -PathType Leaf)) { throw 'HK test scene not found.' }
    & 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe' --background --factory-startup --disable-autoexec '__SCENE_FILE__' --python-exit-code 1 --python $target
} else {
    & 'C:\Program Files\Blender Foundation\Blender 5.2\blender.exe' --background --factory-startup --disable-autoexec --python-exit-code 1 --python $target
}
exit $LASTEXITCODE
'@
$remoteScript = $remoteScript.Replace('__BRIDGE_HASH__', $bridgeHash).Replace('__BRIDGE_BASE64__', $bridgeBase64).Replace('__LAUNCHER_NAME__', $launcherName).Replace('__SERVICE__', $Service).Replace('__SERVICE_PORT__', [string]$servicePort).Replace('__STOP_PID__', [string]$StopPid)
$remoteScript = $remoteScript.Replace('__SCENE_FILE__', $SceneFile)
$remoteScript = $remoteScript.Replace('__CPU_RENDER__',[string][bool]$CpuRender).Replace('__REPLACE_PID__',[string]$ReplaceHKPid).Replace('__CPU_HASH__',$cpuHash).Replace('__CPU_BASE64__',$cpuBase64)
$remoteScript = $remoteScript.Replace('__REFRESH_LAUNCHER__',[string][bool]$RefreshReviewedLauncher)
$buffer = [IO.MemoryStream]::new()
$gzip = [IO.Compression.GZipStream]::new($buffer, [IO.Compression.CompressionMode]::Compress, $true)
$bytes = [Text.Encoding]::UTF8.GetBytes($remoteScript)
$gzip.Write($bytes, 0, $bytes.Length)
$gzip.Dispose()
$payload = [Convert]::ToBase64String($buffer.ToArray())
$buffer.Dispose()
$bootstrap = '$ErrorActionPreference="Stop";$ProgressPreference="SilentlyContinue";try{$p=[Console]::In.ReadLine();if(-not $p){throw "Missing payload"};$m=[IO.MemoryStream]::new([Convert]::FromBase64String($p.Trim()));$g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);$r=[IO.StreamReader]::new($g);& ([scriptblock]::Create($r.ReadToEnd()));$r.Dispose()}catch{[Console]::Out.WriteLine("HK_START_FAILED: "+$_.Exception.Message);exit 1}'
$encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($bootstrap))
if ($encodedCommand.Length -gt 7800) { throw 'Remote command exceeds safe Windows shell length.' }
$reports = if ($LogDirectory) { [IO.Path]::GetFullPath($LogDirectory) } else { Join-Path $project 'reports' }
if (-not $reports.StartsWith(([IO.Path]::GetFullPath((Join-Path $project 'reports')) + '\'), [StringComparison]::OrdinalIgnoreCase) -and $reports -ne (Join-Path $project 'reports')) { throw 'LogDirectory must stay under project reports.' }
$null = New-Item -ItemType Directory -Path $reports -Force
$report = Join-Path $reports ('remote-blender-start-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.txt')
Write-Host 'LOCAL: enter your SSH password at the terminal prompt. Keep the tunnel terminal open too.'
Write-Host 'REMOTE: place the approved launcher in hk\mcp, then run dedicated background Blender.'
Write-Host "LOCAL log: $report"
Write-Host "Service=$Service; remote port=$servicePort; stop PID=$StopPid (0 means start)."
Write-Host 'For LMH wait for HK_LMH_READY and note its PID. Keep this terminal open.'
# Script content travels over SSH stdin; the password is read from the console.
# This avoids the Windows command-line length limit without remote temp scripts.
# Merge native stderr in cmd before Windows PowerShell can interpret CLIXML.
# Only the Base64 bootstrap is interpolated; no password or file operation is here.
$sshCommand = 'ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 workstation powershell.exe -NoLogo -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand ' + $encodedCommand + ' 2>&1'
$payload | & cmd.exe /d /c $sshCommand | ForEach-Object { Add-Content -LiteralPath $report -Value ([string]$_) -Encoding UTF8; Write-Output $_ }
$sshExitCode = $LASTEXITCODE
Write-Host "SSH/Blender exit code: $sshExitCode"
exit $sshExitCode
