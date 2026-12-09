param([ValidateRange(1024,65535)][int]$LocalPort=9876, [ValidateRange(1024,65535)][int]$RemotePort=9876)
$ErrorActionPreference = 'Stop'
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue)
if ($listeners.Count -gt 0) {
    $listeners | Select-Object LocalAddress,LocalPort,OwningProcess | Format-Table -AutoSize
    throw 'Local port is already occupied. Do not stop the owner; inspect it first or select another local port.'
}
Write-Host "LOCAL: forwarding 127.0.0.1:${LocalPort} to workstation 127.0.0.1:${RemotePort}."
Write-Host 'Enter the SSH password at the terminal prompt. Keep this terminal open.'
Write-Host 'A listening local port alone does not prove the remote Blender addon responds.'
Write-Host 'Ctrl+C closes this tunnel only.'
& ssh -T -N -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o ConnectTimeout=15 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L "127.0.0.1:${LocalPort}:127.0.0.1:${RemotePort}" workstation
exit $LASTEXITCODE
