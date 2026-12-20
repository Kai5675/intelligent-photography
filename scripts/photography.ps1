param(
    [ValidateSet('history','local','remote')][string]$Mode,
    [ValidateSet('basic','semantic-lite')][string]$Strategy,
    [ValidateSet('ab','ba','vase')][string]$Case,
    [ValidateSet('composition_only','keep_view','match_view')][string]$Task,
    [string]$SceneFile, [switch]$NoBrowser, [switch]$CheckOnly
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
    $n = Select-PhotoOption 'HK 智能摄影' @('历史实验展示（离线网页）','本地实时摄影（Blender 网页）','远程实时摄影（仅 Basic 网页）')
    $Mode = @('history','local','remote')[$n]
}
if ($SceneFile -and $Mode -ne 'remote') { throw 'SceneFile 仅适用于原远程模式。' }
if ($Mode -eq 'history') {
    if ($Strategy -or $Task -or $Case) { throw '历史展示直接在网页中选择实验。' }
    $page = Join-Path $root 'history/index.html'
    foreach ($file in 'index.html','style.css','view.js','records.js','images') {
        if (-not (Test-Path -LiteralPath (Join-Path $root "history/$file"))) { throw "历史展示缺少 $file" }
    }
    $index = Get-Content -LiteralPath (Join-Path $root 'history/records.js') -Raw -Encoding UTF8
    foreach ($match in [regex]::Matches($index,'images/[a-f0-9]{20}\.png')) {
        if (!(Test-Path -LiteralPath (Join-Path $root "history/$($match.Value)") -PathType Leaf)) { throw '缺少历史图片，请重新获取完整 history 目录。' }
    }
    if ($CheckOnly -or $NoBrowser) { Write-Host "HISTORY_READY $page"; return }
    # The static viewer remains available on a machine without project Python.
    try { $viewerPython = & (Join-Path $PSScriptRoot 'project-python.ps1') } catch { Invoke-Item -LiteralPath $page; return }
    $oldMovieExe = $env:HK_BLENDER_EXE
    $oldProject = $env:HK_LOCAL_PROJECT
    try {
        if (-not $env:HK_LOCAL_PROJECT) { $env:HK_LOCAL_PROJECT = & (Join-Path $PSScriptRoot 'project-python.ps1') -MainRoot }
        try { $env:HK_BLENDER_EXE = & (Join-Path $PSScriptRoot 'run-local-blender.ps1') -ResolveOnly } catch { $env:HK_BLENDER_EXE = $null }
        & $viewerPython -B (Join-Path $PSScriptRoot 'history_web.py')
    } finally {
        $env:HK_BLENDER_EXE = $oldMovieExe
        $env:HK_LOCAL_PROJECT = $oldProject
    }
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
    & $entry -SceneFile $SceneFile -NoBrowser:$NoBrowser
    exit $LASTEXITCODE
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
    if ($LASTEXITCODE -ne 0) { throw '请检查任务组合、requirements-demo.txt依赖及 local-scenes.zip，解压到仓库根目录。详见 docs/semantic-lite.md。' }
    & $python -B -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('gradio') else 1)"
    if ($LASTEXITCODE -ne 0) { throw '请先安装 requirements-demo.txt 网页依赖。' }
    if ($CheckOnly) { return }
    if ($Strategy -eq 'basic') { throw '本地网页仅开放Semantic-Lite。Basic请使用 scripts/semantic_lite.py --local --strategy basic。' }
    & (Join-Path $PSScriptRoot 'model-env.ps1')
    $webArgs = @('-u','-B','-X','utf8','-m','hk_agent.local_web','--strategy',$Strategy.ToLowerInvariant(),'--case',$Case.ToLowerInvariant(),'--mode',$Task.ToLowerInvariant())
    if ($NoBrowser) { $webArgs += '--no-browser' }
    & $python @webArgs
    exit $LASTEXITCODE
} finally {
    $env:HK_LOCAL_PROJECT = $oldArchive
    $env:HK_BLENDER_EXE = $oldBlender
}
