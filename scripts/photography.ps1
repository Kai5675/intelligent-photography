param(
    [ValidateSet('history','local','remote')][string]$Mode,
    [ValidateSet('basic','semantic-lite')][string]$Strategy,
    [ValidateSet('ab','ba','vase')][string]$Case,
    [ValidateSet('composition_only','keep_view','match_view')][string]$Task,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
function Select-PhotoOption($title, $options) {
    Write-Host "`n$title"
    for ($i=0; $i -lt $options.Count; $i++) { Write-Host "  $($i+1)  $($options[$i])" }
    $choice = Read-Host '输入编号，回车退出'
    if (-not $choice) { exit 0 }
    if ($choice -notmatch '^[1-9]$' -or [int]$choice -gt $options.Count) { throw '无效选项，未启动任务。' }
    return ([int]$choice - 1)
}
$interactive = -not $Mode
if ($interactive) {
    $n = Select-PhotoOption 'HK 智能摄影' @('历史实验展示（离线）','实时摄影')
    if ($n -eq 0) { $Mode = 'history' }
    else {
        $n = Select-PhotoOption '执行后端' @('Local 本地 Blender','Remote 远程工作站（仅 Basic）')
        $Mode = @('local','remote')[$n]
    }
}
if ($Mode -eq 'history') {
    if ($Strategy -or $Task -or $Case) { throw '历史展示直接在网页中选择实验。' }
    $page = Join-Path $root 'history/index.html'
    foreach ($file in 'index.html','style.css','view.js','records.js','images') {
        if (-not (Test-Path -LiteralPath (Join-Path $root "history/$file"))) { throw "历史展示缺少 $file" }
    }
    if ($CheckOnly) { Write-Host "HISTORY_READY $page"; return }
    Invoke-Item -LiteralPath $page
    return
}
$python = & (Join-Path $PSScriptRoot 'project-python.ps1')
if ($Mode -eq 'remote') {
    if ($Case -or ($Strategy -and $Strategy -ne 'basic') -or ($Task -and $Task -ne 'composition_only')) {
        throw 'Remote 仅支持 Basic 构图和原 HK 专用场景。Semantic-Lite 与 orbit 未远程验收。'
    }
    $entry = Join-Path $PSScriptRoot 'start-live-demo.ps1'
    foreach ($file in 'start-live-demo.ps1','start-remote-blender.ps1','start-blender-tunnel.ps1','start-lmh-bridge.py','stop-live-demo.ps1') {
        if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot $file))) { throw "远程入口缺少 $file" }
    }
    Write-Host 'Remote / Basic / 构图调整。只开放原 HK 专用场景，Semantic-Lite 未远程验收。'
    if ($CheckOnly) { Write-Host "REMOTE_ENTRY_ONLY $entry"; return }
    if ((Read-Host '将通过 workstation 连接工作站并按需启动服务。输入 REMOTE 继续') -cne 'REMOTE') { return }
    & $entry
    exit $LASTEXITCODE
}
if ($interactive) {
    $n = Select-PhotoOption '决策策略' @('Semantic-Lite','Basic')
    $Strategy = @('semantic-lite','basic')[$n]
    $n = Select-PhotoOption '场景与参考图' @('Waterspeed A → B','Waterspeed B → A','白陶静物')
    $Case = @('ab','ba','vase')[$n]
    if ($Strategy -eq 'semantic-lite') {
        $view = if ($Case -eq 'vase') { '保持观察面' } else { '匹配观察面' }
        $n = Select-PhotoOption '摄影任务' @($view,'仅调整二维构图')
        if ($n -eq 1) { $Task='composition_only' }
    }
}
if (-not $Case) { $Case='ab' }
if (-not $Strategy) { $Strategy='semantic-lite' }
if (-not $Task) {
    $Task = if ($Strategy -eq 'basic') { 'composition_only' } elseif ($Case -eq 'vase') { 'keep_view' } else { 'match_view' }
}
$archive = if ($env:HK_LOCAL_PROJECT) { (Resolve-Path -LiteralPath $env:HK_LOCAL_PROJECT).Path } else { & (Join-Path $PSScriptRoot 'project-python.ps1') -MainRoot }
$oldArchive = $env:HK_LOCAL_PROJECT
$oldBlender = $env:HK_BLENDER_EXE
try {
    $env:HK_LOCAL_PROJECT = $archive
    $env:HK_BLENDER_EXE = & (Join-Path $PSScriptRoot 'run-local-blender.ps1') -ResolveOnly
    Write-Host "Local / $Strategy / $Case / $Task"
    Write-Host "Blender  $env:HK_BLENDER_EXE"
    $arguments = @('-B','-X','utf8',(Join-Path $PSScriptRoot 'semantic_lite.py'),'--strategy',$Strategy.ToLowerInvariant(),'--case',$Case.ToLowerInvariant(),'--mode',$Task.ToLowerInvariant())
    & $python @arguments --inspect
    if ($LASTEXITCODE -ne 0) { throw '本地任务检查未通过。' }
    if ($CheckOnly) { return }
    if ((Read-Host '将产生本地渲染和 Qwen4-Max 费用。输入 LIVE 执行一次') -cne 'LIVE') { return }
    if (-not $env:DASHSCOPE_API_KEY -and (Test-Path -LiteralPath (Join-Path $root '.env'))) {
        & (Join-Path $PSScriptRoot 'load-env.ps1')
    }
    & $python @arguments --local
    if ($interactive) { [void](Read-Host '回车关闭窗口') }
    exit $LASTEXITCODE
} finally {
    $env:HK_LOCAL_PROJECT = $oldArchive
    $env:HK_BLENDER_EXE = $oldBlender
}
