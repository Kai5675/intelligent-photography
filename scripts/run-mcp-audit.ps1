param([switch]$Stage53, [switch]$LiveDemo, [switch]$EmitPayload,
      [string]$SceneFile='', [string]$ExpectedBackendHash='', [string]$ExpectedLauncherHash='')
$ErrorActionPreference = 'Stop'
$remoteScriptPath = Join-Path $PSScriptRoot 'remote-mcp-audit.ps1'
$remoteScript = [System.IO.File]::ReadAllText($remoteScriptPath)
if ($Stage53) {
    # Narrow preflight for photography acceptance; no directory scan or writes.
    $remoteScript = @'
$ErrorActionPreference = 'Continue'
whoami
Write-Output 'HK_SERVICE_PORTS'
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 13854,9876 | Format-Table LocalAddress,LocalPort,OwningProcess
Write-Output 'BLENDER_PROCESSES'
Get-CimInstance Win32_Process -Filter "Name='blender.exe'" | ForEach-Object {
    $owner = Invoke-CimMethod -InputObject $_ -MethodName GetOwner
    [pscustomobject]@{PID=$_.ProcessId;Owner=$owner.User;Executable=$_.ExecutablePath;HKLauncher=($_.CommandLine -match 'Virtual_flat[\\/]hk[\\/]mcp[\\/]blender-lmh-service.py')}
} | Format-Table -AutoSize
Write-Output 'CPU_AND_MEMORY'
Get-CimInstance Win32_OperatingSystem | Select-Object FreePhysicalMemory,TotalVisibleMemorySize | Format-List
Get-CimInstance Win32_Processor | Select-Object LoadPercentage | Format-List
Write-Output 'GPU_MEMORY_MIB'
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu --format=csv }
Write-Output 'HK_SCENE'
Test-Path -LiteralPath 'D:/Virtual_flat/hk/tests/photo-20261124-24063744f9/scene.blend'
Write-Output 'HK_LAUNCHER_AND_BACKEND_HASHES'
Get-FileHash -LiteralPath 'D:/Virtual_flat/hk/mcp/blender-lmh-service.py','D:/Virtual_flat/lmh/mcp_blender/blender_mcp_tcp.py' -Algorithm SHA256 | Format-List
'@
}
if ($LiveDemo) {
    if ($SceneFile -notmatch '^D:/Virtual_flat/hk/tests/[a-zA-Z0-9-]+/scene\.blend$' -or $ExpectedBackendHash -notmatch '^[0-9a-fA-F]{64}$' -or $ExpectedLauncherHash -notmatch '^[0-9a-fA-F]{64}$') { throw 'Invalid structured audit parameters.' }
    $remoteScript = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'remote-live-demo-audit.ps1'))
    $remoteScript = $remoteScript.Replace('__SCENE_FILE__',$SceneFile).Replace('__BACKEND_HASH__',$ExpectedBackendHash).Replace('__LAUNCHER_HASH__',$ExpectedLauncherHash)
}
$buffer = [IO.MemoryStream]::new()
$gzip = [IO.Compression.GZipStream]::new($buffer, [IO.Compression.CompressionMode]::Compress, $true)
$bytes = [Text.Encoding]::UTF8.GetBytes($remoteScript)
$gzip.Write($bytes, 0, $bytes.Length)
$gzip.Dispose()
$payload = [Convert]::ToBase64String($buffer.ToArray())
$buffer.Dispose()
# The payload is one Base64 line. Read one line instead of waiting for SSH EOF.
$bootstrap = '$p=[Console]::In.ReadLine();if(-not $p){throw "Missing audit payload"};Write-Output "REMOTE_AUDIT_STARTED";$m=[IO.MemoryStream]::new([Convert]::FromBase64String($p.Trim()));$g=[IO.Compression.GZipStream]::new($m,[IO.Compression.CompressionMode]::Decompress);$r=[IO.StreamReader]::new($g);& ([scriptblock]::Create($r.ReadToEnd()));$r.Dispose()'
$encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($bootstrap))
if ($encodedCommand.Length -gt 7800) { throw 'Remote command exceeds safe Windows shell length.' }
if ($EmitPayload) {
    if (-not $LiveDemo) { throw 'EmitPayload is limited to the structured read-only audit.' }
    @{payload=$payload;encoded_command=$encodedCommand} | ConvertTo-Json -Compress
    exit 0
}
$reportDir = Join-Path (Split-Path $PSScriptRoot -Parent) 'reports'; $null = New-Item -ItemType Directory -Path $reportDir -Force
$reportPath = Join-Path $reportDir ("workstation-mcp-audit-{0}.txt" -f (Get-Date -Format 'yyyyMMdd-HHmmss'))
Write-Host 'LOCAL: SSH will request your password directly. Input is hidden; do not paste it into this script or chat.'
Write-Host 'REMOTE: Windows PowerShell will run read-only environment checks. No remote files will be created.'
Write-Host "LOCAL report: $reportPath"
'LOCAL: SSH audit requested; waiting for REMOTE_AUDIT_STARTED.' | Set-Content -LiteralPath $reportPath -Encoding UTF8
$payload | & ssh -T -o StrictHostKeyChecking=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 workstation powershell.exe -NoLogo -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand $encodedCommand 2>&1 | ForEach-Object {
    Add-Content -LiteralPath $reportPath -Value ([string]$_) -Encoding UTF8
    Write-Output $_
}
$sshExitCode = $LASTEXITCODE
Write-Host "SSH exit code: $sshExitCode"
Write-Host "Report saved locally: $reportPath"
exit $sshExitCode
