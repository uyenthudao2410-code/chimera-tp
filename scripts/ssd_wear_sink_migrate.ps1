<#
.SYNOPSIS
    CHIMERA S9 SSD Wear-Sink Migrator (PNY CS900 240GB -> F:\ChimeraWearSink infinite-TBW HDD).
.DESCRIPTION
    Idempotently migrates hot Electron (Antigravity) and Chrome cache directories off C: SSD onto
    F:\ChimeraWearSink via unprivileged NTFS Junctions (cmd /c mklink /J).
    Uses atomic rename-first lock probing: any directory held open by running Antigravity.exe or
    chrome.exe is safely skipped with zero corruption. Supports -DryRun, -Apply, and -Rollback.
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File E:\Github\chimera-tp\scripts\ssd_wear_sink_migrate.ps1 -DryRun
    powershell -NoProfile -ExecutionPolicy Bypass -File E:\Github\chimera-tp\scripts\ssd_wear_sink_migrate.ps1 -Apply
    powershell -NoProfile -ExecutionPolicy Bypass -File E:\Github\chimera-tp\scripts\ssd_wear_sink_migrate.ps1 -Rollback
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Apply,
    [switch]$Rollback,
    [string]$SinkRoot = "F:\ChimeraWearSink",
    [switch]$SkipChrome,
    [switch]$ForceRunning
)

$ErrorActionPreference = "Stop"

if (-not $DryRun -and -not $Apply -and -not $Rollback) {
    $DryRun = $true
}

$ManifestPath = Join-Path $env:USERPROFILE ".chimera\ssd_wear_mirage_manifest.json"
$Mode = if ($Rollback) { "ROLLBACK" } elseif ($Apply) { "APPLY" } else { "DRY-RUN" }
Write-Host "[CHIMERA-S9-WEAR-SINK] Mode=$Mode SinkRoot=$SinkRoot"

function Test-IsReparsePoint([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($null -eq $item) { return $false }
    return [bool]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)
}

function Get-DirSizeMB([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return 0.0 }
    $sum = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $sum) { return 0.0 }
    return [math]::Round($sum / 1MB, 2)
}

if ($Rollback) {
    if (-not (Test-Path -LiteralPath $ManifestPath)) {
        Write-Host "  No manifest found at $ManifestPath. Nothing to roll back."
        exit 0
    }
    $entries = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
    foreach ($e in $entries) {
        $src = $e.src
        $dst = $e.dst
        if ((Test-IsReparsePoint $src) -and (Test-Path -LiteralPath $dst)) {
            Write-Host "  Restoring junction $src <- $dst ..."
            cmd.exe /c "rmdir `"$src`"" | Out-Null
            Copy-Item -LiteralPath $dst -Destination $src -Recurse -Force
            Write-Host "    Restored $src (backup kept at $dst)"
        }
    }
    Write-Host "[CHIMERA-S9-WEAR-SINK] Rollback complete."
    exit 0
}

$sinkDrive = Split-Path -Qualifier $SinkRoot
if (-not (Test-Path -LiteralPath "$sinkDrive\")) {
    Write-Error "Sink drive $sinkDrive not mounted. Specify -SinkRoot on an available drive."
    exit 1
}

function Test-FileLocked([string]$FilePath) {
    if (-not (Test-Path -LiteralPath $FilePath)) { return $false }
    try {
        $fs = [System.IO.File]::Open($FilePath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $fs.Close()
        return $false
    } catch {
        return $true
    }
}

$agyProcs = @(Get-Process -Name "Antigravity" -ErrorAction SilentlyContinue).Count
$chrProcs = @(Get-Process -Name "chrome" -ErrorAction SilentlyContinue).Count
Write-Host "  Running processes: Antigravity=$agyProcs, Chrome=$chrProcs (active apps/profiles auto-protected)"

$candidates = New-Object System.Collections.Generic.List[object]

$agyBase = Join-Path $env:APPDATA "Antigravity"
foreach ($sub in @("Partitions", "Cache", "Code Cache", "GrShaderCache", "GPUCache", "DawnWebGPUCache", "DawnGraphiteCache", "ShaderCache", "logs")) {
    $p = Join-Path $agyBase $sub
    if (Test-Path -LiteralPath $p) {
        $id = "antigravity_" + ($sub.ToLower() -replace ' ', '_')
        $candidates.Add([PSCustomObject]@{ Id = $id; Group = "antigravity"; Path = $p; ProfileDir = "" })
    }
}

$gemBase = Join-Path $env:USERPROFILE ".gemini\antigravity"
foreach ($sub in @("browser_recordings")) {
    $p = Join-Path $gemBase $sub
    if (Test-Path -LiteralPath $p) {
        $candidates.Add([PSCustomObject]@{ Id = "gemini_$sub"; Group = "antigravity_aux"; Path = $p; ProfileDir = "" })
    }
}

if (-not $SkipChrome) {
    $chrBase = Join-Path $env:LOCALAPPDATA "Google\Chrome\User Data"
    if (Test-Path -LiteralPath $chrBase) {
        Get-ChildItem -LiteralPath $chrBase -Directory -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -eq "Default" -or $_.Name -like "Profile *"
        } | ForEach-Object {
            $prof = $_
            foreach ($sub in @("Cache", "Code Cache", "Service Worker", "GPUCache")) {
                $p = Join-Path $prof.FullName $sub
                if (Test-Path -LiteralPath $p) {
                    $id = "chrome_" + ($prof.Name.ToLower() -replace ' ', '_') + "_" + ($sub.ToLower() -replace ' ', '_')
                    $candidates.Add([PSCustomObject]@{ Id = $id; Group = "chrome"; Path = $p; ProfileDir = $prof.FullName })
                }
            }
        }
    }
}

if ($Apply -and -not (Test-Path -LiteralPath $SinkRoot)) {
    New-Item -ItemType Directory -Path $SinkRoot -Force | Out-Null
}

$manifest = @()
if (Test-Path -LiteralPath $ManifestPath) {
    try {
        $prev = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
        if ($prev -is [System.Array]) { $manifest = @($prev) } elseif ($null -ne $prev) { $manifest = @($prev) }
    } catch {}
}

$totalMovedMB = 0.0
$movedCount = 0
$skippedLocked = 0
$alreadyShielded = 0

foreach ($c in $candidates) {
    if (Test-IsReparsePoint $c.Path) {
        $alreadyShielded++
        Write-Host "  [SHIELDED] $($c.Id) -> already a Junction"
        continue
    }
    $szMB = Get-DirSizeMB $c.Path
    $dst = Join-Path $SinkRoot $c.Id

    if ($DryRun) {
        $activeNote = ""
        if (-not $ForceRunning -and $c.Group -eq "antigravity" -and $agyProcs -gt 0) { $activeNote = " [APP-RUNNING: close Antigravity]" }
        if (-not $ForceRunning -and $c.Group -eq "chrome" -and $chrProcs -gt 0 -and (Test-FileLocked (Join-Path $c.ProfileDir "History"))) { $activeNote = " [PROFILE-OPEN: close Chrome]" }
        Write-Host ("  [PLAN] {0,-42} {1,8:N2} MB -> {2}{3}" -f $c.Id, $szMB, $dst, $activeNote)
        continue
    }

    if (-not $ForceRunning -and $c.Group -eq "antigravity" -and $agyProcs -gt 0) {
        $skippedLocked++
        Write-Host ("  [APP-RUNNING-SKIP] {0,-30} {1,8:N2} MB (close Antigravity & re-run -Apply)" -f $c.Id, $szMB)
        continue
    }
    if (-not $ForceRunning -and $c.Group -eq "chrome" -and $chrProcs -gt 0 -and (Test-FileLocked (Join-Path $c.ProfileDir "History"))) {
        $skippedLocked++
        Write-Host ("  [PROFILE-OPEN-SKIP] {0,-29} {1,8:N2} MB (close Chrome & re-run -Apply)" -f $c.Id, $szMB)
        continue
    }

    $staging = "$($c.Path).chimera_staging_$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
    try {
        [System.IO.Directory]::Move($c.Path, $staging)
    } catch {
        $skippedLocked++
        Write-Host ("  [LOCKED-SKIP] {0,-35} {1,8:N2} MB (close app & re-run -Apply)" -f $c.Id, $szMB)
        continue
    }

    try {
        if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
        Copy-Item -LiteralPath $staging -Destination $dst -Recurse -Force
        $mk = cmd.exe /c "mklink /J `"$($c.Path)`" `"$dst`"" 2>&1
        if ($LASTEXITCODE -ne 0 -or -not (Test-IsReparsePoint $c.Path)) {
            throw "mklink failed: $mk"
        }
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        $totalMovedMB += $szMB
        $movedCount++
        $manifest += [PSCustomObject]@{
            id = $c.Id
            src = $c.Path
            dst = $dst
            size_mb = $szMB
            ts = (Get-Date).ToString("o")
        }
        Write-Host ("  [MIGRATED] {0,-38} {1,8:N2} MB -> {2}" -f $c.Id, $szMB, $dst)
    } catch {
        Write-Warning "  [ROLLBACK] $($c.Id): $($_.Exception.Message)"
        if (Test-IsReparsePoint $c.Path) { cmd.exe /c "rmdir `"$($c.Path)`"" | Out-Null }
        if ((Test-Path -LiteralPath $staging) -and -not (Test-Path -LiteralPath $c.Path)) {
            [System.IO.Directory]::Move($staging, $c.Path)
        }
    }
}

if ($Apply) {
    $mDir = Split-Path -Parent $ManifestPath
    if (-not (Test-Path -LiteralPath $mDir)) { New-Item -ItemType Directory -Path $mDir -Force | Out-Null }
    $manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $ManifestPath -Encoding UTF8
}

Write-Host "[CHIMERA-S9-WEAR-SINK] Summary: shielded=$alreadyShielded migrated=$movedCount (${totalMovedMB} MB) locked_skipped=$skippedLocked"
if ($skippedLocked -gt 0) {
    Write-Host "  TIP: Close Antigravity/Chrome and re-run with -Apply to offload remaining locked caches onto $SinkRoot."
}
exit 0
