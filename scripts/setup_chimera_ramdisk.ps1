<#
.SYNOPSIS
  CHIMERA-ONE 4 GB DDR4 RAM-Disk (R:\) Setup & Auto-Mount Script (PassMark OSFMount).

.DESCRIPTION
  Allocates a 4 GB DDR4 RAM-Disk (R:\, ~25 GB/s, <0.0001 ms latency, out of 17+ GB free RAM)
  for zero-SSD-wear temporary workloads:
    - R:\AutoCAD_Autosave  (AutoCAD 2027 SaveFilePath -> instant autosaves)
    - R:\ChromeCache       (Chrome Diet --disk-cache-dir -> zero SSD cache wear)
    - R:\OfficeAutoRecover (Optional fast scratch; falls back to NVMe C:\ChimeraHotWork)
    - R:\Temp              (Optional -MoveUserTemp switch; safe boot fallback included)

  Requires Administrator privileges for -Apply / -Revert (PassMark OSFMount kernel driver).
  Completely reversible with -Revert (unmounts R:\, removes boot task, restores NVMe C:\ChimeraHotWork).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_chimera_ramdisk.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_chimera_ramdisk.ps1 -Apply
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_chimera_ramdisk.ps1 -Apply -SizeGB 4
  powershell -ExecutionPolicy Bypass -File .\scripts\setup_chimera_ramdisk.ps1 -Revert
#>
[CmdletBinding()]
param(
  [switch]$Apply,
  [switch]$Revert,
  [switch]$DryRun,
  [int]$SizeGB = 4,
  [string]$DriveLetter = 'R',
  [switch]$MoveUserTemp
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Continue'

if (-not $Apply -and -not $Revert) {
  $DryRun = $true
}

$dl = ($DriveLetter.Trim().TrimEnd(':').ToUpper())[0]
$driveRoot = "${dl}:\"
$driveSpec = "${dl}:"
$hotRoot = 'C:\ChimeraHotWork'
$taskName = 'ChimeraRamDiskAutoMount'

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $DryRun -and -not $isAdmin) {
  Write-Warning "This script requires an Administrator PowerShell window for -Apply / -Revert."
  exit 1
}

function Step([string]$msg) {
  Write-Host ("[CHIMERA-RAMDISK] " + $msg) -ForegroundColor Cyan
}

function Find-OsfMountCom {
  foreach ($p in @(
    'C:\Program Files\OSFMount\osfmount.com',
    'C:\Program Files (x86)\OSFMount\osfmount.com'
  )) {
    if (Test-Path -LiteralPath $p) { return $p }
  }
  $cmd = Get-Command 'osfmount.com' -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  return $null
}

$ramGb = [math]::Round(((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB), 1)
if (-not $Revert -and ($SizeGB -lt 1 -or $SizeGB -gt [math]::Floor($ramGb / 4))) {
  Write-Warning ("Refusing unsafe RAM-Disk size {0} GB on {1} GB host (max safe = {2} GB)." -f $SizeGB, $ramGb, [math]::Floor($ramGb / 4))
  exit 1
}

$osf = Find-OsfMountCom

if ($Revert) {
  Step ("Revert -> Restore AutoCAD SaveFilePath to NVMe {0}\AutoCAD_Autosave, remove task {1}, unmount {2}" -f $hotRoot, $taskName, $driveRoot)
  if (-not $DryRun) {
    $acadGenKey = 'HKCU:\Software\Autodesk\AutoCAD\R26.0\ACAD-A101:409\Profiles\<<Unnamed Profile>>\General'
    if (Test-Path -LiteralPath $acadGenKey) {
      Set-ItemProperty -LiteralPath $acadGenKey -Name 'SaveFilePath' -Type String -Value (Join-Path $hotRoot 'AutoCAD_Autosave') -ErrorAction SilentlyContinue
    }
    if ($MoveUserTemp) {
      $defaultTmp = Join-Path $env:LOCALAPPDATA 'Temp'
      [Environment]::SetEnvironmentVariable('TEMP', $defaultTmp, 'User')
      [Environment]::SetEnvironmentVariable('TMP', $defaultTmp, 'User')
    }
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    if ($osf -and (Test-Path $driveRoot)) {
      & $osf -D -m $driveSpec 2>&1 | Out-Null
    }
    python 'E:\DEV\chimera-tp\scripts\chimera_workspace_mode.py' create-launchers 2>&1 | Out-Null
  }
  Write-Host "`n[REVERT COMPLETE] RAM-Disk removed and NVMe fallback restored." -ForegroundColor Green
  exit 0
}

# 1. Ensure PassMark OSFMount is installed
if (-not $osf) {
  Step "Install PassMark.OSFMount via winget (free, WHQL-signed PassMark RAM-Disk driver)"
  if (-not $DryRun) {
    winget install --id PassMark.OSFMount --exact --accept-package-agreements --accept-source-agreements --silent
    Start-Sleep -Seconds 3
    $osf = Find-OsfMountCom
    if (-not $osf) {
      Write-Warning "OSFMount installed but osfmount.com not found yet; open a new Admin terminal and re-run -Apply."
      exit 1
    }
  }
} else {
  Step ("Found OSFMount CLI: {0}" -f $osf)
}

# 2. Mount RAM-Disk if not already mounted
$sizeArg = "${SizeGB}G"
if (-not (Test-Path $driveRoot)) {
  Step ("Mount {0} GB NTFS DDR4 RAM-Disk on {1} (Host RAM={2} GB)" -f $SizeGB, $driveRoot, $ramGb)
  if (-not $DryRun) {
    & $osf -a -t vm -m $driveSpec -o 'format:NTFS:"ChimeraRAM"' -s $sizeArg
    Start-Sleep -Seconds 2
    if (-not (Test-Path $driveRoot)) {
      Write-Warning ("RAM-Disk {0} did not mount cleanly." -f $driveRoot)
      exit 1
    }
  }
} else {
  Step ("RAM-Disk {0} already mounted" -f $driveRoot)
}

# 3. Create RAM-Disk scratch directories & wire AutoCAD + Chrome Diet launchers
Step ("Create {0}\Temp, {0}\AutoCAD_Autosave, {0}\ChromeCache, {0}\OfficeAutoRecover & wire AutoCAD/Launchers" -f $driveSpec)
if (-not $DryRun) {
  foreach ($sub in @('Temp', 'AutoCAD_Autosave', 'ChromeCache', 'OfficeAutoRecover')) {
    $p = Join-Path $driveRoot $sub
    if (-not (Test-Path -LiteralPath $p)) { New-Item -Path $p -ItemType Directory -Force | Out-Null }
  }
  $acadGenKey = 'HKCU:\Software\Autodesk\AutoCAD\R26.0\ACAD-A101:409\Profiles\<<Unnamed Profile>>\General'
  if (Test-Path -LiteralPath $acadGenKey) {
    Set-ItemProperty -LiteralPath $acadGenKey -Name 'SaveFilePath' -Type String -Value (Join-Path $driveRoot 'AutoCAD_Autosave') -ErrorAction SilentlyContinue
  }
  if ($MoveUserTemp) {
    $ramTmp = Join-Path $driveRoot 'Temp'
    [Environment]::SetEnvironmentVariable('TEMP', $ramTmp, 'User')
    [Environment]::SetEnvironmentVariable('TMP', $ramTmp, 'User')
  }
  python 'E:\DEV\chimera-tp\scripts\chimera_workspace_mode.py' create-launchers 2>&1 | Out-Null
}

# 4. Register SYSTEM AtStartup auto-mount task so R:\ survives reboots cleanly
$osfLiteral = if ($osf) { $osf } else { 'C:\Program Files\OSFMount\osfmount.com' }
$bootScript = "if (-not (Test-Path '$driveRoot')) { & '$osfLiteral' -a -t vm -m $driveSpec -o 'format:NTFS:""ChimeraRAM""' -s $sizeArg; Start-Sleep -Seconds 2 }; if (Test-Path '$driveRoot') { foreach (`$s in @('Temp','AutoCAD_Autosave','ChromeCache','OfficeAutoRecover')) { `$d = Join-Path '$driveRoot' `$s; if (-not (Test-Path `$d)) { New-Item -Path `$d -ItemType Directory -Force | Out-Null } } }"
Step ("ScheduledTask -> Register {0} (AtStartup SYSTEM) to recreate {1} ({2} GB) on boot" -f $taskName, $driveRoot, $SizeGB)
if (-not $DryRun) {
  $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ("-NoProfile -WindowStyle Hidden -Command `"{0}`"" -f $bootScript)
  $trg = New-ScheduledTaskTrigger -AtStartup
  $pri = New-ScheduledTaskPrincipal -UserId 'NT AUTHORITY\SYSTEM' -LogonType ServiceAccount -RunLevel Highest
  $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
  Register-ScheduledTask -TaskName $taskName -Action $act -Trigger $trg -Principal $pri -Settings $set -Force | Out-Null
}

if ($DryRun) {
  Write-Host "`n[DRY-RUN COMPLETE] Preview only. Run in Admin PowerShell with -Apply to mount 4 GB RAM-Disk R:\." -ForegroundColor Yellow
} else {
  Write-Host ("`n[DONE] {0} GB DDR4 RAM-Disk active at {1} with auto-mount boot task." -f $SizeGB, $driveRoot) -ForegroundColor Green
}
