# Prefer an environment inside this checkout. Only share with its own main worktree.
param([switch]$MainRoot)
$root = Split-Path $PSScriptRoot -Parent
$main = $root
if (Test-Path -LiteralPath (Join-Path $root '.git') -PathType Leaf) {
    $common = & git -C $root rev-parse --path-format=absolute --git-common-dir
    if ($LASTEXITCODE -eq 0 -and (Split-Path $common -Leaf) -eq '.git') {
        $main = Split-Path $common -Parent
    }
}
if ($MainRoot) { return $main }
foreach ($base in @($root, $main)) {
    foreach ($name in @('.venv-demo', '.venv')) {
        $candidate = Join-Path $base "$name/Scripts/python.exe"
        if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
    }
}
throw 'Project Python missing. See docs/team-setup.md.'
