# Local demonstration only. No installation or machine setting changes.
[CmdletBinding()]
param(
    [string[]] $ProjectRoots = @(
        'E:\DEV\chimera-tp',
        'E:\DEV\T-ONE',
        'E:\DEV\Chung\novel-hub',
        'E:\DEV\Chung\.ch-relay',
        'E:\DEV\HR STA\HD'
    ),
    [string[]] $Literal = @('def ', 'class '),
    [switch] $Once,
    [switch] $Json
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$python = (Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$runner = Join-Path $PSScriptRoot 'run_source_views.py'
$arguments = @('-I', '-X', 'utf8', '-B', $runner)
if ($ProjectRoots.Count -lt 1 -or $ProjectRoots.Count -gt 8) {
    throw 'Supply one to eight different local project folders.'
}
foreach ($folder in $ProjectRoots) {
    if (-not (Test-Path -LiteralPath $folder -PathType Container)) {
        throw "Project folder not found: $folder"
    }
    $arguments += (Resolve-Path -LiteralPath $folder).Path
}
foreach ($word in $Literal) {
    $arguments += "--literal=$word"
}
if (-not $Once) {
    $arguments += '--interactive'
}
if ($Json) {
    $arguments += '--json'
}

Push-Location -LiteralPath $repo
try {
    & $python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Source inspection exited with code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}
