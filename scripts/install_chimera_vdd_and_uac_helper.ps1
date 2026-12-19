<#
.SYNOPSIS
    Install, verify, or uninstall the CHIMERA Windows Secure Desktop (Lock/Login/UAC) SYSTEM Helper
    + Boot-to-Logon Pre-Login Bridge and audit Virtual Display Driver (VDD) readiness.

.DESCRIPTION
    Registers Scheduled Task `ChimeraLockUacHelper` running as `NT AUTHORITY\SYSTEM` (Session 0
    supervisor -> active console session worker), enables `SoftwareSASGeneration=3` for
    Ctrl+Alt+Del (`SendSAS`), writes strict UTF-8 WITHOUT BOM configs under `%ProgramData%\Chimera`,
    locks `secure_desktop.json` ACLs to SYSTEM, Administrators, and the owning interactive user,
    and activates the Pre-Login Bridge (`127.0.0.1:9798`, zero conflict with user daemon `:9780`
    and PHANTOM `:9789`) whenever Windows is at the pre-login screen before a user signs in.

    Requires Administrator privileges ONCE for install/uninstall. `-Status` is read-only.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_chimera_vdd_and_uac_helper.ps1 -Elevate
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_chimera_vdd_and_uac_helper.ps1 -Status
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_chimera_vdd_and_uac_helper.ps1 -Uninstall
#>

[CmdletBinding()]
param(
    [switch]$Status,
    [switch]$Uninstall,
    [switch]$Elevate,
    [switch]$RotateToken,
    [int]$Port = 9799,
    [int]$PreLoginPort = 9798,
    [string]$PythonExe = "",
    [string]$ReleaseDir = "",
    [string]$OwnerUser = ""
)

$ErrorActionPreference = "Stop"

$TaskName    = "ChimeraLockUacHelper"
$ProgramData = if ($env:ProgramData) { $env:ProgramData } else { "C:\ProgramData" }
$ChimeraDir  = Join-Path $ProgramData "Chimera"
$ConfigPath  = Join-Path $ChimeraDir "secure_desktop.json"
$MetaPath    = Join-Path $ChimeraDir "launcher_meta.json"
$LauncherPy  = Join-Path $ChimeraDir "launch_secure_desktop.py"
$SasRegPath  = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
$Utf8NoBom   = New-Object System.Text.UTF8Encoding($false)

function Write-Utf8NoBom {
    param([string]$Path, [string]$Content)
    [System.IO.File]::WriteAllText($Path, $Content, $Utf8NoBom)
}

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p  = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Resolve-PythonExecutable {
    param([string]$Requested)
    if ($Requested -and (Test-Path $Requested)) {
        return (Resolve-Path $Requested).Path
    }
    $candidates = @(
        "C:\Program Files\Python311\pythonw.exe",
        "C:\Program Files\Python312\pythonw.exe",
        "C:\Program Files\Python313\pythonw.exe",
        "C:\Program Files\Python311\python.exe",
        "C:\Program Files\Python312\python.exe"
    )
    foreach ($c in $candidates) {
        if (Test-Path $c) { return $c }
    }
    $cmdPyw = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmdPyw -and $cmdPyw.Source) { return $cmdPyw.Source }
    $cmdPy = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmdPy -and $cmdPy.Source) { return $cmdPy.Source }
    throw "Could not locate pythonw.exe or python.exe. Pass -PythonExe explicitly."
}

function Resolve-PythonCliForProbe {
    param([string]$PyPath)
    if ($PyPath -match 'pythonw\.exe$') {
        $cli = $PyPath -replace 'pythonw\.exe$', 'python.exe'
        if (Test-Path $cli) { return $cli }
    }
    return $PyPath
}

function Resolve-ChimeraPaths {
    param([string]$ExplicitRelease, [string]$OwnerHomePath)
    $localApp = if ($OwnerHomePath -and (Test-Path (Join-Path $OwnerHomePath "AppData\Local"))) {
        Join-Path $OwnerHomePath "AppData\Local"
    } else {
        $env:LOCALAPPDATA
    }
    $releasesRoot = Join-Path $localApp "chimera\releases"
    $fallbackRepo = ""
    if ($PSScriptRoot) {
        $candRepo = Split-Path -Parent $PSScriptRoot
        if (Test-Path (Join-Path $candRepo "chimera_tp\platform\win_secure_desktop.py")) {
            $fallbackRepo = $candRepo
        }
    }
    $activeRelease = ""
    if ($ExplicitRelease -and (Test-Path (Join-Path $ExplicitRelease "chimera_tp\platform\win_secure_desktop.py"))) {
        $activeRelease = (Resolve-Path $ExplicitRelease).Path
    } elseif (Test-Path (Join-Path $releasesRoot "DESIRED_RELEASE.json")) {
        try {
            $des = Get-Content (Join-Path $releasesRoot "DESIRED_RELEASE.json") -Raw | ConvertFrom-Json
            if ($des.epoch) {
                $epDir = Join-Path $releasesRoot $des.epoch
                if (Test-Path (Join-Path $epDir "chimera_tp\platform\win_secure_desktop.py")) {
                    $activeRelease = $epDir
                }
            }
        } catch {}
    }
    if (-not $activeRelease) {
        $activeRelease = $fallbackRepo
    }
    if (-not $activeRelease) {
        throw "Could not find chimera_tp\platform\win_secure_desktop.py. Pass -ReleaseDir explicitly."
    }

    $userSite = ""
    $pyCli = Resolve-PythonCliForProbe (Resolve-PythonExecutable $PythonExe)
    try {
        $usOut = & $pyCli -c "import site; print(site.getusersitepackages())" 2>$null
        if ($usOut -and (Test-Path $usOut.Trim())) {
            $userSite = $usOut.Trim()
        }
    } catch {}

    return @{
        ReleasesRoot  = $releasesRoot
        ActiveRelease = $activeRelease
        FallbackRepo  = $fallbackRepo
        UserSite      = $userSite
    }
}

function Show-VddAndHelperStatus {
    Write-Host "=== CHIMERA Lock/UAC Helper & VDD Status ===" -ForegroundColor Cyan
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($t) {
        Write-Host ("Task        : {0} | State={1} | Principal={2} | RunLevel={3}" -f $TaskName, $t.State, $t.Principal.UserId, $t.Principal.RunLevel)
    } else {
        Write-Host ("Task        : {0} NOT INSTALLED" -f $TaskName) -ForegroundColor Yellow
    }

    $sasVal = $null
    try {
        $sasVal = (Get-ItemProperty -Path $SasRegPath -Name SoftwareSASGeneration -ErrorAction Stop).SoftwareSASGeneration
    } catch {}
    Write-Host ("SAS Policy  : SoftwareSASGeneration={0} (1 or 3 required for Ctrl+Alt+Del)" -f $(if ($null -ne $sasVal) { $sasVal } else { "<unset>" }))
    Write-Host ("Config File : {0} (exists={1})" -f $ConfigPath, (Test-Path $ConfigPath))

    try {
        $py = Resolve-PythonCliForProbe (Resolve-PythonExecutable $PythonExe)
        $paths = Resolve-ChimeraPaths $ReleaseDir $env:USERPROFILE
        Push-Location $paths.ActiveRelease
        try {
            $env:PYTHONPATH = $paths.ActiveRelease
            $jsonOut = & $py -m chimera_tp.platform.win_secure_desktop --status --config $ConfigPath 2>&1
            Write-Host "Live Probe  :"
            Write-Host $jsonOut
        } finally {
            Pop-Location
        }
    } catch {
        Write-Host ("Live Probe  : unavailable ({0})" -f $_.Exception.Message) -ForegroundColor Yellow
    }

    Write-Host "--- Display Adapters / VDD ---"
    $vddPattern = "virtual display|iddsampledriver|mttvdd|sudovda|parsec virtual|spacedesk|luminoncore"
    $devs = Get-PnpDevice -Class Display -ErrorAction SilentlyContinue | Select-Object Status, FriendlyName
    $hasVdd = $false
    foreach ($d in $devs) {
        $isVdd = ($d.FriendlyName -match $vddPattern)
        if ($isVdd) { $hasVdd = $true }
        Write-Host ("  [{0}] {1}{2}" -f $d.Status, $d.FriendlyName, $(if ($isVdd) { "  <-- VDD" } else { "" }))
    }
    if (-not $hasVdd) {
        Write-Host "  (No Virtual Display Driver detected; optional for headless portrait/mobile aspect)" -ForegroundColor DarkGray
    }
}

if ($Status) {
    Show-VddAndHelperStatus
    exit 0
}

if (-not (Test-IsAdmin)) {
    if ($Elevate) {
        $argList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"' + $PSCommandPath + '"'))
        if ($Uninstall) { $argList += "-Uninstall" }
        if ($RotateToken) { $argList += "-RotateToken" }
        if ($Port -ne 9799) { $argList += @("-Port", "$Port") }
        if ($PreLoginPort -ne 9798) { $argList += @("-PreLoginPort", "$PreLoginPort") }
        if ($PythonExe) { $argList += @("-PythonExe", ('"' + $PythonExe + '"')) }
        if ($ReleaseDir) { $argList += @("-ReleaseDir", ('"' + $ReleaseDir + '"')) }
        $effOwner = if ($OwnerUser) { $OwnerUser } else { "$env:USERDOMAIN\$env:USERNAME" }
        $argList += @("-OwnerUser", ('"' + $effOwner + '"'))
        Start-Process -FilePath "powershell.exe" -ArgumentList ($argList -join " ") -Verb RunAs -Wait
        exit $LASTEXITCODE
    }
    Write-Error "Administrator privileges are required to install/uninstall $TaskName. Re-run in an elevated PowerShell or pass -Elevate."
    exit 1
}

if ($Uninstall) {
    Write-Host "Stopping and removing $TaskName..." -ForegroundColor Yellow
    try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
    try { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue } catch {}
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match 'win_secure_desktop|launch_secure_desktop' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    foreach ($f in @($LauncherPy, $MetaPath, $ConfigPath)) {
        if (Test-Path $f) { Remove-Item -Path $f -Force -ErrorAction SilentlyContinue }
    }
    Write-Host "Uninstalled $TaskName cleanly." -ForegroundColor Green
    exit 0
}

if (-not $OwnerUser) {
    $OwnerUser = "$env:USERDOMAIN\$env:USERNAME"
}
$ownerHome = $env:USERPROFILE
$uShort = ($OwnerUser -split '\\')[-1]
$candHome = Join-Path "C:\Users" $uShort
if (Test-Path $candHome) { $ownerHome = $candHome }

$pyExe = Resolve-PythonExecutable $PythonExe
$pyCli = Resolve-PythonCliForProbe $pyExe
$paths = Resolve-ChimeraPaths $ReleaseDir $ownerHome

if (-not (Test-Path $ChimeraDir)) {
    New-Item -ItemType Directory -Path $ChimeraDir -Force | Out-Null
}

# 1) Create or preserve authenticated loopback IPC secret (strict UTF-8 WITHOUT BOM, ACL-restricted)
$token = ""
if ((Test-Path $ConfigPath) -and (-not $RotateToken)) {
    try {
        $existing = Get-Content $ConfigPath -Raw | ConvertFrom-Json
        if ($existing.token -and $existing.token.Length -ge 32) {
            $token = [string]$existing.token
        }
    } catch {}
}
if (-not $token) {
    $rng = New-Object System.Security.Cryptography.RNGCryptoServiceProvider
    $bytes = New-Object byte[] 32
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $token = ([BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
}

$cfgObj = @{
    schema            = "chimera.secure_desktop.v1"
    host              = "127.0.0.1"
    port              = $Port
    prelogin_port     = $PreLoginPort
    daemon_port       = 9780
    prelogin_bridge   = $true
    token             = $token
    owner_user        = $OwnerUser
    owner_home        = $ownerHome
    owner_chimera_dir = (Join-Path $ownerHome ".chimera")
    owner_ops_dir     = (Join-Path $ownerHome ".chimera_ops")
    updated_at        = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
}
Write-Utf8NoBom -Path $ConfigPath -Content ($cfgObj | ConvertTo-Json -Depth 4)

# Lock down secret file ACL: SYSTEM (Full), Administrators (Full), OwnerUser (Read), strip Users/Everyone
& icacls.exe $ConfigPath /inheritance:r /grant:r "NT AUTHORITY\SYSTEM:(F)" /grant:r "BUILTIN\Administrators:(F)" /grant:r "${OwnerUser}:(R)" | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Warning "icacls returned exit code $LASTEXITCODE for $ConfigPath (verify OwnerUser '$OwnerUser')"
}

# 2) Write dynamic release bootstrapper (strict UTF-8 WITHOUT BOM so Python json.loads never fails!)
$metaObj = @{
    releases_root      = $paths.ReleasesRoot
    active_release     = $paths.ActiveRelease
    fallback_repo      = $paths.FallbackRepo
    user_site_packages = $paths.UserSite
    python_exe         = $pyExe
    owner_home         = $ownerHome
    updated_at         = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
}
Write-Utf8NoBom -Path $MetaPath -Content ($metaObj | ConvertTo-Json -Depth 4)

$launcherCode = @'
"""Dynamic release bootstrapper for ChimeraLockUacHelper (NT AUTHORITY\SYSTEM)."""
import json
import os
from pathlib import Path
import sys
import time
import traceback

def _log_boot(msg: str) -> None:
    try:
        lp = Path(__file__).with_name("helper_boot.log")
        with open(lp, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] pid={os.getpid()} {msg}\n")
    except Exception:
        pass

def _bootstrap_paths() -> None:
    meta_path = Path(__file__).with_name("launcher_meta.json")
    candidates = []
    user_site = ""
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig", errors="ignore"))
            rel_root = Path(str(meta.get("releases_root") or ""))
            desired = rel_root / "DESIRED_RELEASE.json"
            if desired.is_file():
                try:
                    epoch = str(json.loads(desired.read_text(encoding="utf-8-sig", errors="ignore")).get("epoch") or "").strip()
                    if epoch:
                        ep_dir = rel_root / epoch
                        if (ep_dir / "chimera_tp" / "platform" / "win_secure_desktop.py").is_file():
                            candidates.append(str(ep_dir))
                except Exception:
                    pass
            for key in ("active_release", "fallback_repo"):
                val = str(meta.get(key) or "").strip()
                if val and (Path(val) / "chimera_tp" / "platform" / "win_secure_desktop.py").is_file():
                    candidates.append(val)
            user_site = str(meta.get("user_site_packages") or "").strip()
        except Exception as exc:
            _log_boot(f"meta_load_error: {exc}")
    for p in reversed(candidates):
        if p and p not in sys.path:
            sys.path.insert(0, p)
    if user_site and os.path.isdir(user_site) and user_site not in sys.path:
        sys.path.append(user_site)

if __name__ == "__main__":
    try:
        _bootstrap_paths()
        from chimera_tp.platform.win_secure_desktop import main
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        _log_boot("fatal:\n" + traceback.format_exc())
        raise
'@
Write-Utf8NoBom -Path $LauncherPy -Content $launcherCode

# 3) Enable Windows SoftwareSASGeneration=3 so SYSTEM helper can invoke sas.dll!SendSAS (Ctrl+Alt+Del)
if (-not (Test-Path $SasRegPath)) {
    New-Item -Path $SasRegPath -Force | Out-Null
}
New-ItemProperty -Path $SasRegPath -Name "SoftwareSASGeneration" -PropertyType DWord -Value 3 -Force | Out-Null

# 4) Stop any old helper processes & register Scheduled Task as NT AUTHORITY\SYSTEM
try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'win_secure_desktop|launch_secure_desktop' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 300

$taskArgs = ('"{0}" --supervisor --launcher "{0}" --config "{1}" --python "{2}"' -f $LauncherPy, $ConfigPath, $pyExe)
$action    = New-ScheduledTaskAction -Execute $pyExe -Argument $taskArgs
$trigger   = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings  = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "CHIMERA Secure Desktop (Lock/Login/UAC/SAS) & Pre-Login Bridge SYSTEM Helper" `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName

# 5) Wait up to 8s and verify live authenticated loopback IPC
$liveOk = $false
Push-Location $paths.ActiveRelease
try {
    $env:PYTHONPATH = $paths.ActiveRelease
    for ($i = 0; $i -lt 16; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $probeRaw = & $pyCli -m chimera_tp.platform.win_secure_desktop --status --config $ConfigPath 2>$null
            if ($probeRaw) {
                $probe = $probeRaw | ConvertFrom-Json
                if ($probe.helper_live -eq $true) {
                    $liveOk = $true
                    break
                }
            }
        } catch {}
    }
} finally {
    Pop-Location
}

Write-Host ""
if ($liveOk) {
    Write-Host "SUCCESS: $TaskName is LIVE as NT AUTHORITY\SYSTEM on 127.0.0.1:$Port (Pre-Login Bridge :$PreLoginPort)!" -ForegroundColor Green
} else {
    Write-Warning "$TaskName was registered and started, but loopback probe did not respond yet. Check status below."
}
Show-VddAndHelperStatus
