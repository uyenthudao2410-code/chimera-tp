# Run from a user terminal. The restored application stays attached until the terminal exits.
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$taskName = 'LavitakLoopback8780'
$project = 'E:\DEV\webSK'
$python = 'C:\Program Files\Python311\python.exe'
$supervisor = 'C:\Program Files\Python311\pythonw.exe'
$arguments = '-I -B -S "E:\DEV\webSK\engine\windows_service.py"'

function Get-LoopbackListeners {
    [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -eq 8780 -and $_.Address.ToString() -in @('127.0.0.1','0.0.0.0','::') }
}

$task = Get-ScheduledTask -TaskPath '\' -TaskName $taskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Output 'The Lavitak logon task is already absent.'
    return
}
if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $supervisor -or
    $task.Actions[0].WorkingDirectory -ne $project -or $task.Actions[0].Arguments -cne $arguments) {
    throw 'The registered action differs from this rollout.'
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $project 'engine\server.py') -PathType Leaf)) {
    throw 'The foreground entry point or its interpreter is missing.'
}
if (-not $PSCmdlet.ShouldProcess($taskName, 'Return port 8780 to the foreground application and remove its logon task')) {
    return
}

# Leave the running application alone while it is serving any clients.
$deadline = (Get-Date).AddSeconds(30)
do {
    $busy = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort 8780 -State Established -ErrorAction SilentlyContinue)
    if (-not $busy.Count) { break }
    Start-Sleep -Milliseconds 300
} while ((Get-Date) -lt $deadline)
if ($busy.Count) { throw 'Port 8780 still has connected clients.' }

$foreground = $null
$removed = $false
try {
    Disable-ScheduledTask -InputObject $task | Out-Null
    Stop-ScheduledTask -InputObject $task
    $deadline = (Get-Date).AddSeconds(15)
    while (@(Get-LoopbackListeners).Count -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 150 }
    if (@(Get-LoopbackListeners).Count) { throw 'An existing listener still owns port 8780.' }

    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $python
    $start.Arguments = '-u -m engine.server --host 127.0.0.1 --port 8780'
    $start.WorkingDirectory = $project
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $foreground = [Diagnostics.Process]::Start($start)
    $deadline = (Get-Date).AddSeconds(100)
    $ready = $false
    while (-not $foreground.HasExited -and (Get-Date) -lt $deadline) {
        try {
            $health = Invoke-RestMethod 'http://127.0.0.1:8780/api/health' -TimeoutSec 2
            $owner = Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort 8780 -State Listen -ErrorAction Stop
            $ready = $health.ok -and $health.service -eq 'lavitak-engine' -and
                     $health.port -eq 8780 -and @($owner.OwningProcess) -contains $foreground.Id
        } catch {}
        if ($ready) { break }
        Start-Sleep -Milliseconds 300
    }
    if (-not $ready) { throw 'The foreground application did not acquire a healthy loopback listener.' }
    Unregister-ScheduledTask -InputObject $task -Confirm:$false
    $removed = $true
    Write-Output ("Foreground Lavitak is healthy on 127.0.0.1:8780, PID " + $foreground.Id)
    $foreground.WaitForExit()
} finally {
    if ($foreground) {
        if (-not $foreground.HasExited) { $foreground.Kill(); $foreground.WaitForExit() }
        $foreground.Dispose()
    }
    if (-not $removed) {
        Enable-ScheduledTask -TaskPath '\' -TaskName $taskName | Out-Null
        if (-not @(Get-LoopbackListeners).Count) { Start-ScheduledTask -TaskPath '\' -TaskName $taskName }
    }
}
