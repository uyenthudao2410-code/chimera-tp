<#
.SYNOPSIS
    CHIMERA Windows Coding-Agent Turbo Admin Pack (S2 OS-Level Fast-Path).
    Self-auditable, idempotent, Law-2 compliant (Zero-Choke).

.DESCRIPTION
    Applies the 4 UAC-gated Windows OS optimizations that unprivileged processes cannot run:
      1. Virtual VHDX ReFS Dev Drive (V:\, 16 GB dynamic) with automatic Defender Async Performance Mode
         + migrates F:\Caches\codex-runtimes (1.94 GB, 22,435 files off spinning HDD!) onto V:\codex-runtimes
         and leaves a transparent NTFS Directory Junction at F:\Caches\codex-runtimes.
      2. Elastic C:\pagefile.sys (8192 MB initial -> 16384 MB max), lifting CommitLimit from 19.94 GB -> 28-32 GB.
      3. Sets TeamViewer Windows service startup to Manual (on-demand; CHIMERA v32/v33 DXGI Remote TV replaces idle bleed).
      4. Adds surgical Windows Defender Path & Process Exclusions for Antigravity, Codex, Chimera, and rg.exe.

.PARAMETER DryRun
    Preview every planned action without modifying the OS.
.PARAMETER Rollback
    Revert pagefile to System Managed and restore TeamViewer service to Automatic (does not delete V:\ data).
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Rollback,
    [string]$DevDriveVhdx = "C:\ProgramData\Chimera\chimera_devdrive.vhdx",
    [UInt64]$DevDriveSizeGB = 55,
    [string]$DevDriveLetter = "V",
    [string]$CodexHddRuntime = "F:\Caches\codex-runtimes"
)

$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p  = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not $DryRun -and -not (Test-IsAdmin)) {
    Write-Host "[CHIMERA-ADMIN] Not elevated. Re-launch in an Administrator PowerShell or run with -DryRun." -ForegroundColor Yellow
    exit 2
}

Write-Host "[CHIMERA-ADMIN] Mode: $(if ($Rollback) {'ROLLBACK'} elseif ($DryRun) {'DRY-RUN'} else {'APPLY'})" -ForegroundColor Cyan

if ($Rollback) {
    Write-Host "  [1/2] Restoring AutomaticManagedPagefile = True..."
    if (-not $DryRun) {
        $cs = Get-CimInstance Win32_ComputerSystem
        Set-CimInstance -InputObject $cs -Property @{ AutomaticManagedPagefile = $true }
    }
    Write-Host "  [2/2] Restoring TeamViewer service to Automatic (if installed)..."
    $tv = Get-Service -Name "TeamViewer" -ErrorAction SilentlyContinue
    if ($tv -and -not $DryRun) {
        Set-Service -Name "TeamViewer" -StartupType Automatic
    }
    Write-Host "[CHIMERA-ADMIN] Rollback complete. Reboot to apply pagefile restore." -ForegroundColor Green
    exit 0
}

# 1. Virtual VHDX ReFS Dev Drive (V:\) + Codex HDD -> SSD ReFS Junction Migration
# Uses native diskpart.exe + Storage Mount-DiskImage (works on all Windows 10/11 SKUs without Hyper-V!)
# Note: Windows 11 ReFS Dev Drive requires >= 50 GB logical cap; expandable VHDX only uses actual data (~2 GB).
Write-Host "`n[1/4] ReFS Dev Drive ($($DevDriveLetter):\) & Codex Runtime HDD Exile" -ForegroundColor Cyan
$driveExists = Test-Path "$($DevDriveLetter):\"
if ($driveExists) {
    Write-Host "  - $($DevDriveLetter):\ already mounted."
} else {
    Write-Host "  - Plan: Create expandable VHDX ($($DevDriveSizeGB) GB logical cap, ~50 MB initial) via diskpart at $DevDriveVhdx, mount via Mount-DiskImage, format ReFS DevDrive as $($DevDriveLetter):\"
    if (-not $DryRun) {
        $vhdxDir = Split-Path -Parent $DevDriveVhdx
        if (-not (Test-Path $vhdxDir)) { New-Item -ItemType Directory -Path $vhdxDir -Force | Out-Null }
        if (-not (Test-Path $DevDriveVhdx)) {
            $maxMB = [UInt64]($DevDriveSizeGB * 1024)
            $dpFile = Join-Path $env:TEMP "chimera_create_vhdx.txt"
            @(
                "create vdisk file=""$DevDriveVhdx"" maximum=$maxMB type=expandable"
                "exit"
            ) | Set-Content -Path $dpFile -Encoding ASCII
            $dpOut = & diskpart.exe /s $dpFile 2>&1
            Remove-Item $dpFile -Force -ErrorAction SilentlyContinue
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path $DevDriveVhdx)) {
                throw "diskpart create vdisk failed (rc=$LASTEXITCODE): $($dpOut -join ' | ')"
            }
        }
        $img = Get-DiskImage -ImagePath $DevDriveVhdx -ErrorAction SilentlyContinue
        if (-not $img -or -not $img.Attached) {
            Mount-DiskImage -ImagePath $DevDriveVhdx -StorageType VHDX | Out-Null
            Start-Sleep -Milliseconds 600
            $img = Get-DiskImage -ImagePath $DevDriveVhdx
        }
        $disk = $img | Get-Disk
        if ($disk.IsOffline) { Set-Disk -Number $disk.Number -IsOffline $false }
        if ($disk.IsReadOnly) { Set-Disk -Number $disk.Number -IsReadOnly $false }
        if ($disk.PartitionStyle -eq "RAW") {
            Initialize-Disk -Number $disk.Number -PartitionStyle GPT | Out-Null
            $part = New-Partition -DiskNumber $disk.Number -UseMaximumSize -DriveLetter $DevDriveLetter
            try {
                Format-Volume -Partition $part -FileSystem ReFS -DevDrive -NewFileSystemLabel "ChimeraDevDrive" -Confirm:$false | Out-Null
                Write-Host "  - Formatted $($DevDriveLetter):\ as ReFS Dev Drive (Defender Async Performance Mode active)." -ForegroundColor Green
            } catch {
                Write-Host "  - ReFS DevDrive unavailable ($($_.Exception.Message)); falling back to 64K-cluster NTFS + Defender exclusion..." -ForegroundColor Yellow
                Format-Volume -Partition $part -FileSystem NTFS -AllocationUnitSize 65536 -NewFileSystemLabel "ChimeraDevDrive" -Confirm:$false | Out-Null
            }
        } else {
            $part = Get-Partition -DiskNumber $disk.Number | Where-Object { $_.Type -eq "Basic" } | Select-Object -First 1
            if ($part -and -not $part.DriveLetter) {
                Set-Partition -InputObject $part -NewDriveLetter $DevDriveLetter
            }
        }
        # Persist auto-mount at boot via native Mount-DiskImage (no Hyper-V needed)
        $act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -Command `"Mount-DiskImage -ImagePath '$DevDriveVhdx' -StorageType VHDX -ErrorAction SilentlyContinue`""
        $trg = New-ScheduledTaskTrigger -AtStartup
        $prn = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName "ChimeraMountDevDriveV" -Action $act -Trigger $trg -Principal $prn -Force | Out-Null
    }
}

if (Test-Path $CodexHddRuntime) {
    $item = Get-Item $CodexHddRuntime -Force
    $isReparse = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
    $targetV = "$($DevDriveLetter):\codex-runtimes"
    if ($isReparse) {
        Write-Host "  - $CodexHddRuntime is already a junction/symlink -> OK."
    } else {
        Write-Host "  - Plan: Mirror $CodexHddRuntime (HDD) -> $targetV (ReFS DevDrive) + transparent NTFS Junction"
        if (-not $DryRun -and (Test-Path "$($DevDriveLetter):\")) {
            New-Item -ItemType Directory -Path $targetV -Force | Out-Null
            robocopy $CodexHddRuntime $targetV /MIR /MT:8 /NFL /NDL /NJH /NJS | Out-Null
            if ($LASTEXITCODE -le 3) {
                try {
                    $backup = "${CodexHddRuntime}.hdd_bak"
                    if (Test-Path $backup) { Remove-Item $backup -Recurse -Force }
                    Rename-Item -Path $CodexHddRuntime -NewName (Split-Path -Leaf $backup) -ErrorAction Stop
                    cmd /c mklink /J "$CodexHddRuntime" "$targetV" | Out-Null
                    Write-Host "  - Migrated Codex runtime off HDD F:\ -> $targetV (backup kept at $backup)." -ForegroundColor Green
                } catch {
                    Write-Host "  - Mirrored to $targetV OK, but $CodexHddRuntime is locked by a running Codex process. Close Codex and re-run to flip junction; continuing steps 2-4..." -ForegroundColor Yellow
                }
            }
        }
    }
}

# 2. Elastic Pagefile (8192 MB -> 16384 MB)
Write-Host "`n[2/4] Elastic Pagefile on C:\ (8192 MB -> 16384 MB)" -ForegroundColor Cyan
Write-Host "  - Plan: Lift CommitLimit from ~19.94 GB -> ~28-32 GB to eliminate OOM-kill cliff."
if (-not $DryRun) {
    $cs = Get-CimInstance Win32_ComputerSystem
    if ($cs.AutomaticManagedPagefile) {
        Set-CimInstance -InputObject $cs -Property @{ AutomaticManagedPagefile = $false }
    }
    $pf = Get-CimInstance Win32_PageFileSetting -Filter "Name='C:\\pagefile.sys'" -ErrorAction SilentlyContinue
    if ($pf) {
        Set-CimInstance -InputObject $pf -Property @{ InitialSize = 8192; MaximumSize = 16384 }
    } else {
        New-CimInstance -ClassName Win32_PageFileSetting -Property @{ Name = "C:\pagefile.sys"; InitialSize = 8192; MaximumSize = 16384 } | Out-Null
    }
    Write-Host "  - Elastic pagefile configured (takes full effect after next reboot)." -ForegroundColor Green
}

# 3. TeamViewer Service -> Manual (replaced by CHIMERA v32/v33 DXGI Remote TV Pro)
Write-Host "`n[3/4] TeamViewer Service -> On-Demand Manual" -ForegroundColor Cyan
$tvSvc = Get-Service -Name "TeamViewer" -ErrorAction SilentlyContinue
if ($tvSvc) {
    Write-Host "  - Found TeamViewer service (Status=$($tvSvc.Status), StartType=$($tvSvc.StartType)) -> Plan: Set Manual"
    if (-not $DryRun) {
        Set-Service -Name "TeamViewer" -StartupType Manual
        Write-Host "  - TeamViewer set to Manual (use Start-Service TeamViewer anytime if needed)." -ForegroundColor Green
    }
} else {
    Write-Host "  - TeamViewer service not found; skipping."
}

# 4. Windows Defender Surgical Agent Exclusions
Write-Host "`n[4/4] Windows Defender Surgical Dev Path & Process Exclusions" -ForegroundColor Cyan
$exclPaths = @(
    "E:\Github\chimera-tp",
    "$($DevDriveLetter):\",
    "$env:LOCALAPPDATA\chimera",
    "$env:USERPROFILE\.chimera",
    "$env:USERPROFILE\.codex\.tmp"
)
$exclProcs = @(
    "language_server_windows_x64.exe",
    "Antigravity.exe",
    "chimera-hook.exe",
    "rg.exe"
)
Write-Host "  - Paths: $($exclPaths -join ', ')"
Write-Host "  - Procs: $($exclProcs -join ', ')"
if (-not $DryRun) {
    foreach ($p in $exclPaths) {
        Add-MpPreference -ExclusionPath $p -ErrorAction SilentlyContinue
    }
    foreach ($pr in $exclProcs) {
        Add-MpPreference -ExclusionProcess $pr -ErrorAction SilentlyContinue
    }
    Write-Host "  - Defender exclusions applied." -ForegroundColor Green
}

Write-Host "`n[CHIMERA-ADMIN] Done." -ForegroundColor Green
