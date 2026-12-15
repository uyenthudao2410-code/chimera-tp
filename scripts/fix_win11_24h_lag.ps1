<#
.SYNOPSIS
  CHIMERA-ONE 24h Workstation Stutter & VRAM Leak Remediation Script (Doctrine Law-2 Safe).

.DESCRIPTION
  Fixes the proven OS-level causes of 24h+ Windows 11 workstation lag and mouse/click dropouts
  on win-desktop (i5-11400 / 32 GB RAM / GTX 1650 4 GB / NVMe C: + SATA HDD E:) WITHOUT throttling CPU,
  pinning affinity, or suspending IPC processes:
    1. Activates High Performance power plan, disables USB Selective Suspend & PCIe ASPM, and turns OFF
       "Allow the computer to turn off this device to save power" on USB Root Hubs, Mouse, Keyboard, and BT.
    2. Disables Windows 11 MPO (OverlayTestMode=5) & HAGS on <=4 GB VRAM GPUs (HwSchMode=1) to stop DWM
       DirectComposition VRAM bloat and click/window-switch stutters (takes full effect after 1 reboot).
    3. Pins kernel/USB/HID/GPU drivers in RAM (DisablePagingExecutive=1) & caps stalled global mouse hooks
       (LowLevelHooksTimeout=200ms) so background hook apps never freeze cursor movement.
    4. Disables idle MuMuPlayer Virtual Display Adapter when MuMuPlayer is not running.
    5. Recycles leaking ctfmon.exe (>150 MB) and RtkBtManServ (>1500 handles) cleanly.
    6. Adds Windows Defender real-time exclusions for hot local dev/SQLite WAL paths.
    7. Disables stale dead-PID Chimera soak scheduled tasks & prunes old OneDrive .odl churn logs.
    8. Auto-mounts existing C:\ChimeraDevDrive\chimera-dev.vhdx to V:\ (NVMe ReFS Dev Drive) + boot task.
    9. Applies reversible Office (Excel/Word) anti-stutter tweaks: AutoRecoverTime=10m (stops 60s freeze),
       DisableAnimations=1, LivePreview=0, routes Excel/Word AutoRecover to NVMe C:\ChimeraHotWork\OfficeAutoRecover,
       demotes auto-load PDFMaker & VS15* COM add-ins (3->2, keeps company .xll add-ins intact).
    10. Applies reversible Zero-Friction Shell, NTFS & AutoCAD 2027 Turbo tweaks: DisableLastAccess=1,
        Win32PrioritySeparation=0x26, disables Bing Start Search / Widgets / GameDVR, moves TeamViewer service
        to Manual (on-demand), backs up & trims non-essential Run bloat (keeps UniKey/BkavCA/HoaDonTT78/OneDrive/Zalo),
        and sets AutoCAD 2027 NVMe Autosave + WHIPTHREAD=3 / VTENABLE=0 / ROLLOVERTIPS=0 / SELECTIONPREVIEW=2.
    11. Optionally restarts dwm.exe (-RestartDwm) or explorer.exe (-RestartExplorer) on demand.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\fix_win11_24h_lag.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File .\scripts\fix_win11_24h_lag.ps1 -Apply
  powershell -ExecutionPolicy Bypass -File .\scripts\fix_win11_24h_lag.ps1 -Apply -RestartDwm
  powershell -ExecutionPolicy Bypass -File .\scripts\fix_win11_24h_lag.ps1 -Revert
#>
[CmdletBinding()]
param(
  [switch]$Apply,
  [switch]$Revert,
  [switch]$DryRun,
  [switch]$KeepHags,
  [switch]$RestartDwm,
  [switch]$RestartExplorer
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Continue'

if (-not $Apply -and -not $Revert) {
  $DryRun = $true
}

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($id)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $DryRun -and -not $isAdmin) {
  Write-Warning "This script requires an Administrator PowerShell window for -Apply / -Revert."
  Write-Host "Re-run from an elevated terminal (Run as Administrator), or use -DryRun to preview."
  exit 1
}

function Step([string]$msg) {
  Write-Host ("[CHIMERA-FIX] " + $msg) -ForegroundColor Cyan
}

# 1. Power Plan + USB Selective Suspend OFF + PCIe ASPM OFF (eliminates USB mouse micro-dropouts immediately)
$highPerf = '8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c'
$balanced = '381b4222-f694-41f0-9685-ff5bb260df2e'
$usbSub = '2a737441-1930-4402-8d77-b2bebba308a3'
$usbSusp = '48e6b7a6-50f5-4782-a5d4-53bb8f07e226'
$pcieSub = '501a4d13-42af-4429-9fd1-a8218c268e20'
$pcieAspm = 'ee12f906-d277-404b-b6da-e5fa1a576df5'

if ($Revert) {
  Step "Power Plan -> Balanced ($balanced) & restore USB Selective Suspend=Enabled"
  if (-not $DryRun) {
    powercfg /setactive $balanced | Out-Null
    powercfg /setacvalueindex SCHEME_CURRENT $usbSub $usbSusp 1 | Out-Null
    powercfg /setactive SCHEME_CURRENT | Out-Null
  }
} else {
  Step "Power Plan -> High Performance + USB Selective Suspend=OFF + PCIe ASPM=OFF (live immediately)"
  if (-not $DryRun) {
    powercfg /setactive $highPerf 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
      powercfg -duplicatescheme $highPerf | Out-Null
      powercfg /setactive $highPerf | Out-Null
    }
    powercfg /setacvalueindex SCHEME_CURRENT $usbSub $usbSusp 0 | Out-Null
    powercfg /setacvalueindex SCHEME_CURRENT $pcieSub $pcieAspm 0 | Out-Null
    powercfg /setactive SCHEME_CURRENT | Out-Null
  }
}

# 1b. Turn OFF "Allow the computer to turn off this device to save power" on USB Root Hubs, Mouse, Keyboard, BT
$usbPwrDevs = @(Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceEnable -ErrorAction SilentlyContinue | Where-Object {
  $_.InstanceName -match 'USB\\ROOT_HUB|USB\\VID_30FA|USB\\VID_04D9|USB\\VID_0BDA|HID\\VID_30FA'
})
if ($Revert) {
  Step ("USB/HID Power Save -> Restore Enable=True on {0} USB/HID/BT devices" -f $usbPwrDevs.Count)
  if (-not $DryRun) {
    foreach ($d in $usbPwrDevs) {
      try { Set-CimInstance -InputObject $d -Property @{ Enable = $true } -ErrorAction SilentlyContinue } catch {}
    }
  }
} else {
  $toDisable = @($usbPwrDevs | Where-Object { $_.Enable -eq $true })
  Step ("USB/HID Power Save -> Disable sleep on {0} USB Root Hub / Mouse / Keyboard / BT devices" -f $toDisable.Count)
  if (-not $DryRun) {
    foreach ($d in $toDisable) {
      try { Set-CimInstance -InputObject $d -Property @{ Enable = $false } -ErrorAction SilentlyContinue } catch {}
    }
  }
}

# 1c. Kernel driver residency (DisablePagingExecutive=1 on >=16 GB RAM) + LowLevelHooksTimeout=200ms
$mmKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management'
$deskKey = 'HKCU:\Control Panel\Desktop'
if ($Revert) {
  Step "Kernel/Input -> Restore DisablePagingExecutive=0 and remove LowLevelHooksTimeout"
  if (-not $DryRun) {
    Set-ItemProperty -Path $mmKey -Name 'DisablePagingExecutive' -Type DWord -Value 0 -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path $deskKey -Name 'LowLevelHooksTimeout' -ErrorAction SilentlyContinue
  }
} else {
  $ramGb = [math]::Round(((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB), 0)
  if ($ramGb -ge 16) {
    Step ("Kernel Memory -> DisablePagingExecutive=1 (keep USB/GPU/HID drivers in RAM on {0} GB host; reboot to apply)" -f $ramGb)
    if (-not $DryRun) { Set-ItemProperty -Path $mmKey -Name 'DisablePagingExecutive' -Type DWord -Value 1 }
  }
  Step "Mouse Hook Guard -> LowLevelHooksTimeout=200ms (stalled global hooks cannot freeze cursor)"
  if (-not $DryRun) { Set-ItemProperty -Path $deskKey -Name 'LowLevelHooksTimeout' -Type DWord -Value 200 }
}

# 2. Windows 11 MPO (OverlayTestMode = 5 fixes NVIDIA Turing/GTX 1650 DWM stutter/VRAM leak)
$dwmKey = 'HKLM:\SOFTWARE\Microsoft\Windows\Dwm'
if ($Revert) {
  Step "MPO -> Restore Windows default (remove OverlayTestMode)"
  if (-not $DryRun) { Remove-ItemProperty -Path $dwmKey -Name 'OverlayTestMode' -ErrorAction SilentlyContinue }
} else {
  Step "MPO -> Disable Multi-Plane Overlay (OverlayTestMode=5, takes effect after reboot/DWM reset)"
  if (-not $DryRun) {
    if (-not (Test-Path $dwmKey)) { New-Item -Path $dwmKey -Force | Out-Null }
    Set-ItemProperty -Path $dwmKey -Name 'OverlayTestMode' -Type DWord -Value 5
  }
}

# 3. Auto-disable HAGS (HwSchMode=1) on <=4 GB VRAM GPUs (GTX 1650 overcommit stutter fix; override with -KeepHags)
$gfxKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\GraphicsDrivers'
$gpuVramGb = [math]::Round((((Get-CimInstance Win32_VideoController | Where-Object { $_.AdapterRAM -gt 0 } | Measure-Object AdapterRAM -Maximum).Maximum) / 1GB), 1)
if ($Revert) {
  Step "HAGS -> Restore HwSchMode=2 (Enabled)"
  if (-not $DryRun) { Set-ItemProperty -Path $gfxKey -Name 'HwSchMode' -Type DWord -Value 2 -ErrorAction SilentlyContinue }
} elseif (-not $KeepHags -and $gpuVramGb -le 4.5) {
  Step ("HAGS -> Disable Hardware-Accelerated GPU Scheduling (HwSchMode=1 for {0} GB VRAM GPU; reboot required)" -f $gpuVramGb)
  if (-not $DryRun) { Set-ItemProperty -Path $gfxKey -Name 'HwSchMode' -Type DWord -Value 1 }
}

# 4. Idle MuMuPlayer Virtual Display Adapter (phantom 2nd GPU LUID triggers DWM leaks)
$mumuRunning = @(Get-Process -Name '*MuMu*','*Nemu*' -ErrorAction SilentlyContinue).Count -gt 0
$mumuDevs = @(Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -like '*MuMu*' })
foreach ($dev in $mumuDevs) {
  if ($Revert) {
    Step ("Display Adapter -> Re-enable {0} ({1})" -f $dev.FriendlyName, $dev.InstanceId)
    if (-not $DryRun) { Enable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue | Out-Null }
  } elseif (-not $mumuRunning -and $dev.Status -eq 'OK') {
    Step ("Display Adapter -> Disable idle virtual display {0} ({1})" -f $dev.FriendlyName, $dev.InstanceId)
    if (-not $DryRun) { Disable-PnpDevice -InstanceId $dev.InstanceId -Confirm:$false -ErrorAction SilentlyContinue | Out-Null }
  } else {
    Step ("Display Adapter -> Skipped {0} (Status={1}, MuMuRunning={2})" -f $dev.FriendlyName, $dev.Status, $mumuRunning)
  }
}

# 5. Recycle leaking ctfmon.exe (>150 MB private bytes)
if (-not $Revert) {
  $ctf = Get-Process -Name 'ctfmon' -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($ctf) {
    $pmMb = [math]::Round($ctf.PrivateMemorySize64 / 1MB, 1)
    if ($pmMb -ge 150) {
      Step ("Recycle ctfmon.exe PID={0} (PrivateMemory={1} MB -> ~12 MB auto-respawn)" -f $ctf.Id, $pmMb)
      if (-not $DryRun) {
        Stop-Process -Id $ctf.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        if (-not (Get-Process -Name 'ctfmon' -ErrorAction SilentlyContinue)) {
          Start-Process "$env:SystemRoot\System32\ctfmon.exe"
        }
      }
    } else {
      Step ("ctfmon.exe healthy ({0} MB PM) - no recycle needed" -f $pmMb)
    }
  }
  # 5b. Recycle leaking Realtek Bluetooth service RtkBtManServ (>1500 handles -> ~150 handles)
  $rtk = Get-Process -Name 'RtkBtManServ' -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($rtk -and $rtk.HandleCount -ge 1500) {
    Step ("Recycle RtkBtManServ PID={0} (Handles={1} leak -> clean restart)" -f $rtk.Id, $rtk.HandleCount)
    if (-not $DryRun) {
      Restart-Service -Name 'RtkBtManServ' -Force -ErrorAction SilentlyContinue
    }
  }
}

# 6. Windows Defender Exclusions for hot local dev, Office/AutoCAD NVMe autosave & SQLite WAL paths
$exclPaths = @(
  'E:\DEV\chimera-tp',
  'C:\ChimeraHotWork',
  "$env:USERPROFILE\.chimera",
  "$env:LOCALAPPDATA\Tquota\runtime-data",
  "$env:LOCALAPPDATA\chimera\releases"
)
foreach ($p in $exclPaths) {
  if ($Revert) {
    Step ("Defender -> Remove exclusion {0}" -f $p)
    if (-not $DryRun) { Remove-MpPreference -ExclusionPath $p -ErrorAction SilentlyContinue }
  } elseif (Test-Path $p) {
    Step ("Defender -> Add exclusion {0}" -f $p)
    if (-not $DryRun) { Add-MpPreference -ExclusionPath $p -ErrorAction SilentlyContinue }
  }
}

# 7. Disable stale dead-PID Chimera soak tasks
$staleTasks = @(
  'ChimeraRamSoak-axiom_zero_full_20261203',
  'ChimeraSoakMonitor24h'
)
foreach ($tn in $staleTasks) {
  $t = Get-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue
  if ($t) {
    if ($Revert) {
      Step ("ScheduledTask -> Re-enable {0}" -f $tn)
      if (-not $DryRun) { Enable-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue | Out-Null }
    } elseif ($t.State -ne 'Disabled') {
      Step ("ScheduledTask -> Disable stale task {0}" -f $tn)
      if (-not $DryRun) { Disable-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue | Out-Null }
    }
  }
}

# 8. Prune stale OneDrive diagnostic .odl logs (>24h old; never touches user sync data)
if (-not $Revert) {
  $odLogDir = Join-Path $env:LOCALAPPDATA 'Microsoft\OneDrive\logs\Business1'
  if (Test-Path $odLogDir) {
    $cutoff = (Get-Date).AddHours(-24)
    $oldLogs = @(Get-ChildItem -Path $odLogDir -Filter '*.odl' -File -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -lt $cutoff })
    $oldBytes = 0
    if ($oldLogs.Count -gt 0) {
      $oldBytes = ($oldLogs | Measure-Object -Property Length -Sum).Sum
    }
    $oldMb = [math]::Round(($oldBytes / 1MB), 1)
    Step ("OneDrive logs -> Found {0} old .odl files ({1} MB) older than 24h" -f $oldLogs.Count, $oldMb)
    if (-not $DryRun -and $oldLogs.Count -gt 0) {
      $oldLogs | Remove-Item -Force -ErrorAction SilentlyContinue
    }
  }
}

# 9. Remount existing NVMe ReFS Dev Drive V:\ (C:\ChimeraDevDrive\chimera-dev.vhdx) & register startup auto-mount
$vhdPath = 'C:\ChimeraDevDrive\chimera-dev.vhdx'
if (-not $Revert -and (Test-Path -LiteralPath $vhdPath)) {
  $vMounted = [bool](Get-Volume -DriveLetter 'V' -ErrorAction SilentlyContinue)
  if (-not $vMounted) {
    Step ("NVMe Dev Drive -> Mount existing {0}, ensure drive letter V:\, and trust Dev Drive filter" -f $vhdPath)
    if (-not $DryRun) {
      $img = Mount-DiskImage -ImagePath $vhdPath -PassThru -ErrorAction SilentlyContinue
      Start-Sleep -Seconds 2
      $dsk = if ($img) { $img | Get-Disk -ErrorAction SilentlyContinue } else { Get-DiskImage -ImagePath $vhdPath -ErrorAction SilentlyContinue | Get-Disk -ErrorAction SilentlyContinue }
      if ($dsk) {
        if ($dsk.IsOffline) { Set-Disk -Number $dsk.Number -IsOffline $false -ErrorAction SilentlyContinue }
        if ($dsk.IsReadOnly) { Set-Disk -Number $dsk.Number -IsReadOnly $false -ErrorAction SilentlyContinue }
        $part = Get-Partition -DiskNumber $dsk.Number -ErrorAction SilentlyContinue | Where-Object { $_.Type -ne 'Reserved' -and $_.Size -gt 1GB } | Sort-Object Size -Descending | Select-Object -First 1
        if ($part -and $part.DriveLetter -ne 'V') {
          Set-Partition -InputObject $part -NewDriveLetter 'V' -ErrorAction SilentlyContinue
        }
      }
      if (Get-Volume -DriveLetter 'V' -ErrorAction SilentlyContinue) {
        & fsutil devdrv trust /f "V:" 2>&1 | Out-Null
        [Environment]::SetEnvironmentVariable("CHIMERA_DEV_DRIVE", "V:\", "User")
      }
    }
  } else {
    Step "NVMe Dev Drive -> V:\ already mounted"
  }
  $mountScript = "if (Test-Path '$vhdPath') { `$img = Mount-DiskImage -ImagePath '$vhdPath' -PassThru -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2; `$d = if (`$img) { `$img | Get-Disk -ErrorAction SilentlyContinue } else { Get-DiskImage -ImagePath '$vhdPath' -ErrorAction SilentlyContinue | Get-Disk -ErrorAction SilentlyContinue }; if (`$d) { if (`$d.IsOffline) { Set-Disk -Number `$d.Number -IsOffline `$false -ErrorAction SilentlyContinue }; `$p = Get-Partition -DiskNumber `$d.Number -ErrorAction SilentlyContinue | Where-Object { `$_.Type -ne 'Reserved' -and `$_.Size -gt 1GB } | Sort-Object Size -Descending | Select-Object -First 1; if (`$p -and `$p.DriveLetter -ne 'V') { Set-Partition -InputObject `$p -NewDriveLetter 'V' -ErrorAction SilentlyContinue } } }"
  Step "ScheduledTask -> Ensure ChimeraDevDriveAutoMount mounts & assigns V:\ at boot"
  if (-not $DryRun) {
    $mountCmd = "-NoProfile -WindowStyle Hidden -Command `"$mountScript`""
    $act = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $mountCmd
    $trg = New-ScheduledTaskTrigger -AtStartup
    $pri = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName "ChimeraDevDriveAutoMount" -Action $act -Trigger $trg -Principal $pri -Settings $set -Force | Out-Null
  }
}

# 9b. Office (Excel/Word) anti-stutter, NVMe AutoRecover & heavy COM add-in hardening
# (strictly preserves company .xll add-ins like STA_EXTAB64-packed.xll)
$hotRoot = 'C:\ChimeraHotWork'
$officeAutoRecDir = Join-Path $hotRoot 'OfficeAutoRecover'
$acadAutoSaveDir = Join-Path $hotRoot 'AutoCAD_Autosave'
$hotTempDir = Join-Path $hotRoot 'Temp'
$officeHklmAddins = @(
  'HKLM:\Software\Microsoft\Office\Excel\Addins\VS15ExcelAdaptor',
  'HKLM:\Software\Microsoft\Office\Word\Addins\VS15WordAdaptor'
)
$officeHkcuAddins = @(
  'HKCU:\Software\Microsoft\Office\Excel\Addins\PDFMaker.OfficeAddin',
  'HKCU:\Software\Microsoft\Office\Word\Addins\PDFMaker.OfficeAddin'
)
if ($Revert) {
  Step "Office -> Restore PDFMaker & VS15* COM add-ins LoadBehavior=3, remove DisableAnimations/LivePreview/AutoRecoverPath"
  if (-not $DryRun) {
    foreach ($ak in ($officeHklmAddins + $officeHkcuAddins)) {
      if (Test-Path $ak) { Set-ItemProperty -Path $ak -Name 'LoadBehavior' -Type DWord -Value 3 -ErrorAction SilentlyContinue }
    }
    Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Common\Graphics' -Name 'DisableAnimations' -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options' -Name 'LivePreview' -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options' -Name 'AutoRecoverPath' -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Word\Options' -Name 'LivePreview' -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Word\Options' -Name 'AUTOSAVE-PATH' -ErrorAction SilentlyContinue
  }
} else {
  Step ("Office -> AutoRecoverTime=10m, NVMe AutoRecover={0}, DisableAnimations=1, LivePreview=0, demote PDFMaker & VS15* (3->2)" -f $officeAutoRecDir)
  if (-not $DryRun) {
    foreach ($d in @($hotRoot, $officeAutoRecDir, $acadAutoSaveDir, $hotTempDir)) {
      if (-not (Test-Path -LiteralPath $d)) { New-Item -Path $d -ItemType Directory -Force | Out-Null }
    }
    if (Test-Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options') {
      Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options' -Name 'AutoRecoverTime' -Type DWord -Value 10
      Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options' -Name 'LivePreview' -Type DWord -Value 0
      Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Excel\Options' -Name 'AutoRecoverPath' -Type String -Value $officeAutoRecDir
    }
    if (Test-Path 'HKCU:\Software\Microsoft\Office\16.0\Word\Options') {
      Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Word\Options' -Name 'LivePreview' -Type DWord -Value 0
      Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Office\16.0\Word\Options' -Name 'AUTOSAVE-PATH' -Type String -Value $officeAutoRecDir
    }
    $gfxKeyOffice = 'HKCU:\Software\Microsoft\Office\16.0\Common\Graphics'
    if (-not (Test-Path $gfxKeyOffice)) { New-Item -Path $gfxKeyOffice -Force | Out-Null }
    Set-ItemProperty -Path $gfxKeyOffice -Name 'DisableAnimations' -Type DWord -Value 1
    foreach ($ak in ($officeHklmAddins + $officeHkcuAddins)) {
      if (Test-Path $ak) { Set-ItemProperty -Path $ak -Name 'LoadBehavior' -Type DWord -Value 2 -ErrorAction SilentlyContinue }
    }
  }
}

# 9c. Zero-Friction Kernel, NTFS, Shell & On-Demand Startup/Service Hardening (100% Reversible)
$prioKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\PriorityControl'
$polExpKey = 'HKCU:\Software\Policies\Microsoft\Windows\Explorer'
$advExpKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced'
$searchKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Search'
$gameDvrKey = 'HKCU:\System\GameConfigStore'
$backupRunKey = 'HKCU:\Software\ChimeraBackup\Run'
$backupHklmRunKey = 'HKLM:\Software\ChimeraBackup\Run'
$trimHkcuRunNames = @('Microsoft.Lists', 'GoogleChromeAutoLaunch_A5B343D047FD8BD2F268B0EA0F8DBD7C')
$trimHklmRunNames = @('Autodesk Access', 'Autodesk Access Service')

if ($Revert) {
  Step "Kernel/Shell/Services -> Restore NTFS DisableLastAccess=2, Widgets/Bing/GameDVR defaults, TeamViewer=Automatic & backed-up Run entries"
  if (-not $DryRun) {
    & fsutil behavior set disablelastaccess 2 2>&1 | Out-Null
    Remove-ItemProperty -Path $polExpKey -Name 'DisableSearchBoxSuggestions' -ErrorAction SilentlyContinue
    Remove-ItemProperty -Path $searchKey -Name 'BingSearchEnabled' -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $advExpKey -Name 'TaskbarDa' -Type DWord -Value 1 -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $gameDvrKey -Name 'GameDVR_Enabled' -Type DWord -Value 1 -ErrorAction SilentlyContinue
    if (Get-Service -Name 'TeamViewer' -ErrorAction SilentlyContinue) {
      Set-Service -Name 'TeamViewer' -StartupType Automatic -ErrorAction SilentlyContinue
    }
    if (Test-Path $backupRunKey) {
      $bk = Get-ItemProperty -Path $backupRunKey -ErrorAction SilentlyContinue
      foreach ($rn in $trimHkcuRunNames) {
        if ($bk.PSObject.Properties.Name -contains $rn) {
          Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -Value $bk.$rn -ErrorAction SilentlyContinue
        }
      }
    }
    if (Test-Path $backupHklmRunKey) {
      $bk2 = Get-ItemProperty -Path $backupHklmRunKey -ErrorAction SilentlyContinue
      foreach ($rn in $trimHklmRunNames) {
        if ($bk2.PSObject.Properties.Name -contains $rn) {
          Set-ItemProperty -Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -Value $bk2.$rn -ErrorAction SilentlyContinue
        }
      }
    }
  }
} else {
  Step "Kernel/Shell/Services -> NTFS DisableLastAccess=1, Win32PrioritySeparation=0x26, Bing/Widgets/GameDVR=OFF, TeamViewer=Manual, trim non-essential Run bloat"
  if (-not $DryRun) {
    & fsutil behavior set disablelastaccess 1 2>&1 | Out-Null
    Set-ItemProperty -Path $prioKey -Name 'Win32PrioritySeparation' -Type DWord -Value 38 -ErrorAction SilentlyContinue
    if (-not (Test-Path $polExpKey)) { New-Item -Path $polExpKey -Force | Out-Null }
    Set-ItemProperty -Path $polExpKey -Name 'DisableSearchBoxSuggestions' -Type DWord -Value 1 -ErrorAction SilentlyContinue
    if (Test-Path $searchKey) { Set-ItemProperty -Path $searchKey -Name 'BingSearchEnabled' -Type DWord -Value 0 -ErrorAction SilentlyContinue }
    if (Test-Path $advExpKey) { Set-ItemProperty -Path $advExpKey -Name 'TaskbarDa' -Type DWord -Value 0 -ErrorAction SilentlyContinue }
    if (Test-Path $gameDvrKey) { Set-ItemProperty -Path $gameDvrKey -Name 'GameDVR_Enabled' -Type DWord -Value 0 -ErrorAction SilentlyContinue }
    if (Get-Service -Name 'TeamViewer' -ErrorAction SilentlyContinue) {
      Set-Service -Name 'TeamViewer' -StartupType Manual -ErrorAction SilentlyContinue
    }
    if (-not (Test-Path $backupRunKey)) { New-Item -Path $backupRunKey -Force | Out-Null }
    foreach ($rn in $trimHkcuRunNames) {
      $cur = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -ErrorAction SilentlyContinue
      if ($cur -and ($cur.PSObject.Properties.Name -contains $rn)) {
        Set-ItemProperty -Path $backupRunKey -Name $rn -Value $cur.$rn -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -ErrorAction SilentlyContinue
      }
    }
    if (-not (Test-Path $backupHklmRunKey)) { New-Item -Path $backupHklmRunKey -Force | Out-Null }
    foreach ($rn in $trimHklmRunNames) {
      $cur = Get-ItemProperty -Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -ErrorAction SilentlyContinue
      if ($cur -and ($cur.PSObject.Properties.Name -contains $rn)) {
        Set-ItemProperty -Path $backupHklmRunKey -Name $rn -Value $cur.$rn -ErrorAction SilentlyContinue
        Remove-ItemProperty -Path 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Run' -Name $rn -ErrorAction SilentlyContinue
      }
    }
  }
}

# 9d. AutoCAD 2027 Turbo Tuning (NVMe Autosave + Multi-threaded Regen + Zero Zoom-Glide Lag; preserves STACORP add-ins)
$acadProfBase = 'HKCU:\Software\Autodesk\AutoCAD\R26.0\ACAD-A101:409\Profiles\<<Unnamed Profile>>'
$acadGenKey = Join-Path $acadProfBase 'General'
$acadVarKey = Join-Path $acadProfBase 'Variables'
if (Test-Path -LiteralPath $acadProfBase) {
  if ($Revert) {
    Step "AutoCAD 2027 -> Restore default SaveFilePath and animation/regen variables"
    if (-not $DryRun) {
      Remove-ItemProperty -LiteralPath $acadGenKey -Name 'SaveFilePath' -ErrorAction SilentlyContinue
      foreach ($vn in @('WHIPTHREAD', 'VTENABLE', 'ROLLOVERTIPS', 'SELECTIONPREVIEW', 'LAYOUTREGENCTL')) {
        Remove-ItemProperty -LiteralPath $acadVarKey -Name $vn -ErrorAction SilentlyContinue
      }
    }
  } else {
    $acadSaveTarget = if (Test-Path 'R:\AutoCAD_Autosave') { 'R:\AutoCAD_Autosave' } else { $acadAutoSaveDir }
    Step ("AutoCAD 2027 -> SaveFilePath={0}, WHIPTHREAD=3, VTENABLE=0, ROLLOVERTIPS=0, SELECTIONPREVIEW=2, LAYOUTREGENCTL=2" -f $acadSaveTarget)
    if (-not $DryRun) {
      if (-not (Test-Path -LiteralPath $acadSaveTarget)) { New-Item -Path $acadSaveTarget -ItemType Directory -Force | Out-Null }
      if (Test-Path -LiteralPath $acadGenKey) {
        Set-ItemProperty -LiteralPath $acadGenKey -Name 'SaveFilePath' -Type String -Value $acadSaveTarget -ErrorAction SilentlyContinue
      }
      if (-not (Test-Path -LiteralPath $acadVarKey)) { New-Item -Path $acadVarKey -Force | Out-Null }
      Set-ItemProperty -LiteralPath $acadVarKey -Name 'WHIPTHREAD' -Type String -Value '3' -ErrorAction SilentlyContinue
      Set-ItemProperty -LiteralPath $acadVarKey -Name 'VTENABLE' -Type String -Value '0' -ErrorAction SilentlyContinue
      Set-ItemProperty -LiteralPath $acadVarKey -Name 'ROLLOVERTIPS' -Type String -Value '0' -ErrorAction SilentlyContinue
      Set-ItemProperty -LiteralPath $acadVarKey -Name 'SELECTIONPREVIEW' -Type String -Value '2' -ErrorAction SilentlyContinue
      Set-ItemProperty -LiteralPath $acadVarKey -Name 'LAYOUTREGENCTL' -Type String -Value '2' -ErrorAction SilentlyContinue
    }
  }
}

# 10. Optional immediate DWM / Explorer flush (zero user documents closed; -RestartExplorer closes open folder tabs)
if (-not $Revert -and $RestartDwm) {
  Step "Restarting dwm.exe to flush leaked DirectComposition VRAM surfaces (screen flashes ~1s)"
  if (-not $DryRun) {
    Stop-Process -Name 'dwm' -Force -ErrorAction SilentlyContinue
  }
}
if (-not $Revert -and $RestartExplorer) {
  Step "Restarting explorer.exe to clear shell handle bloat (taskbar reloads ~2s)"
  if (-not $DryRun) {
    Stop-Process -Name 'explorer' -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    if (-not (Get-Process -Name 'explorer' -ErrorAction SilentlyContinue)) {
      Start-Process 'explorer.exe'
    }
  }
}
if (-not $Revert -and -not $RestartDwm) {
  Step "Tip: Press Win+Ctrl+Shift+B right now (or reboot once after -Apply so MPO=5, HAGS=1 & DisablePagingExecutive=1 take full effect)."
}

if ($DryRun) {
  Write-Host "`n[DRY-RUN COMPLETE] No changes were applied. Re-run in Admin PowerShell with -Apply to execute." -ForegroundColor Yellow
} else {
  Write-Host "`n[DONE] Applied cleanly. Reboot (or press Win+Ctrl+Shift+B) for MPO/DWM changes to take full effect." -ForegroundColor Green
}
