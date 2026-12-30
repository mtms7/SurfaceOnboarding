<#
.SYNOPSIS
Registers (or removes) the scheduled task that keeps the PC attended dashboard (127.0.0.1:8012) running, with no window.

.DESCRIPTION
The task SurfaceOnboarding-Dashboard runs tools\keep_attended_dashboard.ps1 through `conhost.exe --headless` (no console
window) at every sign-in of the current user and every 5 minutes (if the watchdog itself ever dies, the next repetition
starts it again; while it runs, MultipleInstances IgnoreNew skips the extra start). It runs only while you are signed in,
on your desktop (Interactive, not elevated), because the automation Chrome window and your SSO/MFA need the desktop.

-Mode is required and is the owner's explicit choice, baked into the task:
  Production  every automatic start passes -ProductionSessions (the guarded BackOffice production create path is open;
              each create still needs the approval record, its timing and duplicate gates, your click, and your SSO+MFA).
  DevOnly     never passes -ProductionSessions (production create path closed).
-RemoteStart -RemoteStartOperator <VM sign-in> (Production only, off unless given) keeps the VM "Onboard in production" button
working after an automatic start; the owner's explicit choice too, baked into the task (docs/62).
There is no -Restart: the watchdog never stops a running dashboard; it starts one only when nothing
listens on the port and no dashboard or production runner process is alive. The task stores no secret.

Registering again replaces the running watchdog loop, so new switches apply at once; the dashboard is left as it is.
Ending the task stops conhost only; -Remove also stops the watchdog loop (by its command line) and leaves the dashboard,
its python and Chrome processes running.
    powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Mode Production -WhatIf   # preview
    powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Mode Production           # register and start
    powershell -ExecutionPolicy Bypass -File tools/register_attended_dashboard_task.ps1 -Remove                     # unregister, stop the watchdog
#>
[CmdletBinding(SupportsShouldProcess = $true, DefaultParameterSetName = 'Register')]
param(
    [Parameter(Mandatory = $true, ParameterSetName = 'Register')]
    [ValidateSet('Production', 'DevOnly')]
    [string]$Mode,
    [Parameter(ParameterSetName = 'Register')]
    [string]$PythonPath = '',
    [Parameter(ParameterSetName = 'Register')]
    [switch]$RemoteStart,
    [Parameter(ParameterSetName = 'Register')]
    [string]$RemoteStartOperator = '',
    [Parameter(ParameterSetName = 'Register')]
    [switch]$NoBrowser,
    [Parameter(ParameterSetName = 'Register')]
    [int]$Port = 8012,
    [Parameter(Mandatory = $true, ParameterSetName = 'Remove')]
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$taskName = 'SurfaceOnboarding-Dashboard'
$projectRoot = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot 'keep_attended_dashboard.ps1'

function Stop-DashboardWatchdog {
    # Only the watchdog loop (by its command line); the dashboard, its python and Chrome are never touched here.
    $loops = @(Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object { $_.CommandLine -match '-File\s+"?[^"]*keep_attended_dashboard\.ps1' })
    foreach ($loop in $loops) { Stop-Process -Id $loop.ProcessId -Force -ErrorAction SilentlyContinue }
    return $loops.Count
}

if ($Remove) {
    if ($PSCmdlet.ShouldProcess($taskName, 'Unregister scheduled task and stop the dashboard watchdog (the dashboard keeps running)')) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
        $stopped = Stop-DashboardWatchdog
        Write-Output "Removed scheduled task $taskName and stopped $stopped watchdog loop(s). A running dashboard was left as it is."
    }
    return
}

if ($RemoteStart) {
    if ($Mode -ne 'Production') { throw '-RemoteStart needs -Mode Production.' }
    if ($RemoteStartOperator -notmatch '^([A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,80}|[a-z][a-z0-9._-]{2,31})$') {
        throw '-RemoteStart needs -RemoteStartOperator: the one VM sign-in that may ask (for example mmachados).'
    }
} elseif ($RemoteStartOperator) { throw '-RemoteStartOperator is only used with -RemoteStart.' }
foreach ($path in @($script, (Join-Path $PSScriptRoot 'start_attended_dashboard.ps1'))) {
    if (-not (Test-Path -LiteralPath $path)) { throw "Not found: $path" }
}
$conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
if (-not (Test-Path -LiteralPath $conhost)) { throw "Not found: $conhost (needed to run the watchdog without a window)." }
if ($PythonPath) {
    $resolved = if ([System.IO.Path]::IsPathRooted($PythonPath)) { $PythonPath } else { Join-Path $projectRoot $PythonPath }
    if (-not (Test-Path -LiteralPath $resolved)) { throw "Python runtime not found: $resolved" }
    $PythonPath = (Resolve-Path -LiteralPath $resolved).Path
}

$psArgs = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Port {1}' -f $script, $Port
if ($Mode -eq 'Production') { $psArgs += ' -ProductionSessions' }
if ($RemoteStart) { $psArgs += (' -RemoteStart -RemoteStartOperator {0}' -f $RemoteStartOperator) }
if ($NoBrowser) { $psArgs += ' -NoBrowser' }
if ($PythonPath) { $psArgs += (' -PythonPath "{0}"' -f $PythonPath) }

$action = New-ScheduledTaskAction -Execute $conhost -WorkingDirectory $projectRoot -Argument ('--headless powershell.exe {0}' -f $psArgs)
$logon = New-ScheduledTaskTrigger -AtLogOn -User ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME)
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -DontStopOnIdleEnd
$principal = New-ScheduledTaskPrincipal -UserId ("{0}\{1}" -f $env:USERDOMAIN, $env:USERNAME) -LogonType Interactive -RunLevel Limited

$what = "Register scheduled task: keep the PC dashboard on 127.0.0.1:$Port running, no window, mode $Mode" +
        $(if ($Mode -eq 'Production') { ' (-ProductionSessions on every automatic start)' } else { ' (production create path closed)' }) +
        $(if ($RemoteStart) { ", VM remote start ON for $RemoteStartOperator" } else { ', VM remote start off' })
if ($PSCmdlet.ShouldProcess($taskName, $what)) {
    Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $replaced = Stop-DashboardWatchdog  # an old loop would keep its old switches (and its mutex would end the new one)
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($logon, $repeat) -Settings $settings -Principal $principal `
        -Description "Keeps the attended dashboard http://127.0.0.1:$Port/ running (mode $Mode; VM remote start $(if ($RemoteStart) { 'on' } else { 'off' }); it never stops a running dashboard; no secrets in this task)." -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Output "Registered and started $taskName (mode $Mode, VM remote start $(if ($RemoteStart) { "on for $RemoteStartOperator" } else { 'off' })); replaced $replaced watchdog loop(s). A dashboard already listening on $Port is left as it is. Log: $env:LOCALAPPDATA\SurfaceOnboarding\dashboard-watchdog.log"
}
