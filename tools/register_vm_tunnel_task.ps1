<#
.SYNOPSIS
Registers (or removes) the Windows scheduled task that keeps the VM dashboard tunnel open.

.DESCRIPTION
The task runs tools\keep_vm_tunnel.ps1 at every sign-in of the current user and every 5 minutes (a watchdog: while the
loop runs, MultipleInstances IgnoreNew skips the extra start), with no time limit. It stores no secret (the key file path
is only read by ssh). Needs the key from tools\setup_vm_tunnel_key.ps1 and the VM step _step15c to be done first.

2026-12-14: the action is `conhost.exe --headless powershell.exe ...`, so no console window opens at all. (Before, the
action was powershell.exe -WindowStyle Hidden: Windows Terminal, the default console host, showed a window before
PowerShell could hide it, so a window flashed every 5 minutes.) conhost --headless always ends with code 0, so the task's
"Last Run Result" no longer reports the loop's failures: read the log %LOCALAPPDATA%\SurfaceOnboarding\vm-tunnel.log.

The key check before registering refuses a key the VM rejects (Permission denied, host key). A VM that does not answer
at all (time-out, no route) only warns: the loop connects by itself once the VM is back. -WhatIf contacts nothing.
    powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1 -WhatIf   # preview
    powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1           # register (replaces) and start
    powershell -ExecutionPolicy Bypass -File tools/register_vm_tunnel_task.ps1 -Remove   # unregister, stop the loop and its ssh
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$VmHost = '192.168.35.200',  # the new VM surface-oi-01 since 2026-12-17 (old VM: -VmHost 172.26.37.20 -User workato)
    [string]$User = 'surface-push',
    [string]$KeyFile = (Join-Path $env:USERPROFILE '.surface-onboarding\vm_tunnel_ed25519'),
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$taskName = 'SurfaceOnboarding-VmTunnel'
$script = Join-Path $PSScriptRoot 'keep_vm_tunnel.ps1'

function Stop-TunnelLoop {
    # Ending the task ends only conhost; the loop and its ssh would keep running. Stop exactly those (by command line).
    $all = @(Get-CimInstance Win32_Process)
    $loops = @($all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -match '-File\s+"?[^"]*keep_vm_tunnel\.ps1' })
    foreach ($loop in $loops) {
        foreach ($child in @($all | Where-Object { $_.ParentProcessId -eq $loop.ProcessId -and $_.Name -eq 'ssh.exe' })) {
            Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue
        }
        Stop-Process -Id $loop.ProcessId -Force -ErrorAction SilentlyContinue
    }
    return $loops.Count
}

if ($Remove) {
    if ($PSCmdlet.ShouldProcess($taskName, 'Unregister scheduled task and stop the tunnel loop')) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
        $stopped = Stop-TunnelLoop
        Write-Output "Removed scheduled task $taskName and stopped $stopped tunnel loop(s)."
    }
    return
}

if (-not (Test-Path -LiteralPath $script)) { throw "Not found: $script" }
if (-not (Test-Path -LiteralPath $KeyFile)) { throw "No tunnel key. Run tools\setup_vm_tunnel_key.ps1 first." }
$conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
if (-not (Test-Path -LiteralPath $conhost)) { throw "Not found: $conhost (needed to run the loop without a window)." }

# Prove the key works (forwarding-only key: a test that returns status 0 or the forced-command refusal both mean it was
# accepted). Skipped under -WhatIf: a preview must not contact the VM. ssh's stderr must not trip 'Stop' (PowerShell 5.1).
if (-not $WhatIfPreference) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = (& ssh.exe -i $KeyFile -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15 "$User@$VmHost" 'true' 2>&1 |
            ForEach-Object { "$_" }) -join "`n"
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($out -match 'Permission denied|Host key verification failed|REMOTE HOST IDENTIFICATION') {
        throw "The key was not accepted ($(($out -split "`n") | Select-Object -First 1)). Run VM step 15C first, or accept the host key once with a normal ssh login. No task was registered."
    }
    if ($out -match 'timed out|Connection refused|No route|unreachable') {
        Write-Warning "The VM $VmHost does not answer now ($(($out -split "`n") | Select-Object -First 1)). The task is registered anyway; the loop connects once the VM is back (see the log)."
    }
}

$psArgs = '-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $script
$action = New-ScheduledTaskAction -Execute $conhost -WorkingDirectory (Split-Path -Parent $PSScriptRoot) `
    -Argument ('--headless powershell.exe {0}' -f $psArgs)
# At sign-in AND every 5 minutes: if the loop ever dies (sleep/resume, a crash), the next repetition starts it again;
# while it is still running, MultipleInstances IgnoreNew skips the duplicate start (and the loop's own mutex refuses a copy).
$logon = New-ScheduledTaskTrigger -AtLogOn -User ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME)
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$trigger = @($logon, $repeat)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -DontStopOnIdleEnd
$principal = New-ScheduledTaskPrincipal -UserId ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME) -LogonType Interactive -RunLevel Limited

if ($PSCmdlet.ShouldProcess($taskName, 'Register scheduled task: keep the VM dashboard tunnel open, no window (conhost --headless)')) {
    # A loop started by the old task (powershell -WindowStyle Hidden) keeps its mutex: stop it so the new hidden one takes over.
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $stopped = Stop-TunnelLoop
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
        -Description 'Keeps the SSH tunnel https://localhost:8443 -> VM dashboard open, hidden (tunnel-only key, no secrets in this task).' -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Output "Registered and started $taskName (replaced $stopped running loop(s)). Browse https://localhost:8443/ about 15 seconds after the VM answers. Log: $env:LOCALAPPDATA\SurfaceOnboarding\vm-tunnel.log"
}
