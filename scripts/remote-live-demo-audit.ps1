# Read-only structured counterpart of the existing stage-5.3 audit.
$ErrorActionPreference = 'Stop'
$scene = '__SCENE_FILE__'
$launcher = 'D:\Virtual_flat\hk\mcp\blender-lmh-service.py'
$backend = 'D:\Virtual_flat\lmh\mcp_blender\blender_mcp_tcp.py'
$os = Get-CimInstance Win32_OperatingSystem
$cpu = (Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average
$listeners = @(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 13854)
$processes = @()
foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='blender.exe'")) {
    $owner = Invoke-CimMethod -InputObject $p -MethodName GetOwner
    $cmd = ([string]$p.CommandLine).Replace('\','/')
    $own = $owner.ReturnValue -eq 0 -and $owner.User -ieq $env:USERNAME -and $owner.Domain -ieq $env:COMPUTERNAME
    $hk = $cmd -match [regex]::Escape($launcher.Replace('\','/')) -and $cmd -match '--background'
    $correctScene = $cmd -match ('(?:\s|"|^)' + [regex]::Escape($scene) + '(?:\s|"|$)')
    $processes += @{pid=$p.ProcessId;owner=$owner.User;hk=[bool]$hk;owned=[bool]$own;scene_matches=[bool]$correctScene;started=$p.CreationDate.ToUniversalTime().ToString('o')}
}
$gpu = @()
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $raw = & nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits
    if ($LASTEXITCODE -eq 0) {
        foreach ($line in $raw) { $gpu += [int]([string]$line).Trim() }
    }
}
$launcherHash = if (Test-Path -LiteralPath $launcher -PathType Leaf) { (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash } else { '' }
$backendHash = if (Test-Path -LiteralPath $backend -PathType Leaf) { (Get-FileHash -LiteralPath $backend -Algorithm SHA256).Hash } else { '' }
$result = @{schema='hk-live-audit-v1';user=$env:USERNAME;scene_exists=[bool](Test-Path -LiteralPath $scene -PathType Leaf);
    cpu_percent=$cpu;free_memory_mib=[math]::Round($os.FreePhysicalMemory/1024);gpu_free_mib=$gpu;
    launcher_matches=($launcherHash -eq '__LAUNCHER_HASH__');backend_matches=($backendHash -eq '__BACKEND_HASH__');
    listeners=@($listeners | ForEach-Object { @{pid=$_.OwningProcess;address=$_.LocalAddress} });blender_processes=$processes}
Write-Output ('HK_LIVE_AUDIT_JSON=' + ($result | ConvertTo-Json -Depth 6 -Compress))
