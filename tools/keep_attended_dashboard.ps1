<#
.SYNOPSIS
Keeps the PC attended dashboard (http://127.0.0.1:8012/) running: starts it when nothing listens, never stops it.

.DESCRIPTION
A watchdog for tools\start_attended_dashboard.ps1, normally started hidden at sign-in by the scheduled task from
tools\register_attended_dashboard_task.ps1 (conhost --headless: no console window). Every -CheckSeconds (30) it looks at
127.0.0.1:<Port>:
  - something listens            -> nothing to do (also when you started the dashboard yourself);
  - a dashboard process exists but does not listen (starting, or hung), or a production runner is still working
                                 -> it waits and logs once; it never starts a second copy and never stops a process;
  - nothing at all               -> it runs start_attended_dashboard.ps1 with the switches the owner chose at registration.
It never passes -Restart (so it never stops a running dashboard). Every gate stays in the
launcher and the dashboard: the Salesforce SSO sign-in and the org pin, the users file, the production create gates
(approval record, timing, duplicates), and BackOffice SSO + MFA typed by you in the automation window.
-ProductionSessions is passed only when the owner registered the task with -Mode Production.
-RemoteStart (docs/62: the VM "Onboard in production" button) is passed only when the owner registered the task with it. Before
2026-12-28 it could not be, so one automatic restart silently switched the VM button off (CO-0913).
A start that fails, or a dashboard that dies within 10 minutes, waits 1, 2, 4 ... up to 30 minutes before the next start.

Log: %LOCALAPPDATA%\SurfaceOnboarding\dashboard-watchdog.log (start attempts, the launcher's own messages, PIDs).
#>
[CmdletBinding()]
param(
    [switch]$ProductionSessions,
    [switch]$RemoteStart,
    [string]$RemoteStartOperator = '',
    [switch]$NoBrowser,
    [string]$PythonPath = '',
    [int]$Port = 8012,
    [ValidateRange(10, 600)][int]$CheckSeconds = 30,
    [string]$LogFile = (Join-Path $env:LOCALAPPDATA 'SurfaceOnboarding\dashboard-watchdog.log')
)

$ErrorActionPreference = 'Continue'
$logDir = Split-Path -Parent $LogFile
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$launcher = Join-Path $PSScriptRoot 'start_attended_dashboard.ps1'

function Write-WatchdogLog([string]$Message) {
    try {
        $line = '{0:yyyy-MM-dd HH:mm:sszzz} {1}' -f (Get-Date), $Message
        Add-Content -LiteralPath $LogFile -Value $line -ErrorAction Stop
        if ((Get-Item -LiteralPath $LogFile).Length -gt 512KB) {
            Move-Item -LiteralPath $LogFile -Destination ($LogFile + '.1') -Force -ErrorAction Stop
        }
    } catch {
        # A locked or full log must never end the watchdog.
    }
}

function Get-DashboardListener {
    $listening = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($listening) { return [int]$listening.OwningProcess }
    return $null
}

function Get-BusyProcess {
    # A dashboard that is starting (or hung) or a production runner still at work: never start a second dashboard beside it.
    $busy = Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -match 'serve_attended_open_onboardings_dashboard\.py' -or
        ($_.CommandLine -match 'attended_ce_only_playwright\.py' -and $_.CommandLine -match '--production')
    } | Select-Object -First 1
    if ($busy) {
        $what = if ($busy.CommandLine -match 'serve_attended_open_onboardings_dashboard\.py') { 'dashboard process' } else { 'production runner' }
        return "$what PID $($busy.ProcessId)"
    }
    return $null
}

$mutexCreated = $false
$mutex = New-Object System.Threading.Mutex($true, ('Local\SurfaceOnboarding-DashboardWatchdog-{0}' -f $Port), [ref]$mutexCreated)
if (-not $mutexCreated) {
    Write-WatchdogLog 'another dashboard watchdog is already running in this session; this copy exits'
    exit 0
}
if (-not (Test-Path -LiteralPath $launcher)) {
    Write-WatchdogLog "launcher not found: $launcher; watchdog stops"
    exit 2
}

$mode = if ($ProductionSessions) { 'production create path OPEN (-ProductionSessions)' } else { 'Dev only (production create path closed)' }
if ($RemoteStart -and -not ($ProductionSessions -and $RemoteStartOperator)) {
    Write-WatchdogLog '-RemoteStart needs -ProductionSessions and -RemoteStartOperator; watchdog stops'
    exit 2
}
$mode += if ($RemoteStart) { ", VM remote start ON for $RemoteStartOperator" } else { ', VM remote start off' }
Write-WatchdogLog "watchdog started (PID $PID): port $Port, $mode, browser $(if ($NoBrowser) { 'not opened' } else { 'opened on each start' })"

$backoffMinutes = 0
$nextStartAfter = Get-Date
$lastStart = $null
$waitingLogged = $null
$upPid = $null

try {
    while ($true) {
        try {
            $listener = Get-DashboardListener
            if ($listener) {
                if ($upPid -ne $listener) {
                    Write-WatchdogLog "dashboard is listening on 127.0.0.1:$Port (PID $listener)"
                    $upPid = $listener
                }
                $waitingLogged = $null
                if ($lastStart -and ((Get-Date) - $lastStart).TotalMinutes -ge 10) { $backoffMinutes = 0; $lastStart = $null }
            } else {
                if ($upPid) {
                    Write-WatchdogLog "dashboard PID $upPid no longer listens on 127.0.0.1:$Port"
                    if ($lastStart -and ((Get-Date) - $lastStart).TotalMinutes -lt 10) {
                        # It died soon after a start of ours: treat it as a failed start (back-off), not a healthy restart.
                        $backoffMinutes = [Math]::Min([Math]::Max($backoffMinutes * 2, 1), 30)
                        $nextStartAfter = (Get-Date).AddMinutes($backoffMinutes)
                        Write-WatchdogLog "it ran less than 10 minutes after the last start: next start not before $('{0:yyyy-MM-dd HH:mm:sszzz}' -f $nextStartAfter)"
                    }
                    $upPid = $null
                }
                $busy = Get-BusyProcess
                if ($busy) {
                    if ($waitingLogged -ne $busy) {
                        Write-WatchdogLog "nothing listens on $Port but $busy is running: waiting (no second copy is started, nothing is stopped)"
                        $waitingLogged = $busy
                    }
                } elseif ((Get-Date) -ge $nextStartAfter) {
                    $waitingLogged = $null
                    Write-WatchdogLog "nothing listens on 127.0.0.1:${Port}: starting the dashboard ($mode)"
                    $lastStart = Get-Date
                    $startArgs = @{ Port = $Port; ProductionSessions = [bool]$ProductionSessions; NoBrowser = [bool]$NoBrowser }
                    if ($PythonPath) { $startArgs['PythonPath'] = $PythonPath }
                    if ($RemoteStart) { $startArgs['RemoteStart'] = $true; $startArgs['RemoteStartOperator'] = $RemoteStartOperator }
                    $ok = $false
                    try {
                        & $launcher @startArgs *>&1 | ForEach-Object {
                            $text = "$_".Trim()
                            if ($text) { Write-WatchdogLog ("  launcher: {0}" -f ($text.Substring(0, [Math]::Min(400, $text.Length)))) }
                        }
                        $ok = [bool](Get-DashboardListener)
                    } catch {
                        $msg = $_.Exception.Message
                        Write-WatchdogLog ("  launcher refused or failed: {0}" -f ($msg.Substring(0, [Math]::Min(600, $msg.Length))))
                    }
                    if ($ok) {
                        $upPid = Get-DashboardListener
                        Write-WatchdogLog "dashboard started (PID $upPid); sign in at http://127.0.0.1:$Port/login (SSO; BackOffice SSO + MFA stay yours)"
                    } else {
                        $backoffMinutes = [Math]::Min([Math]::Max($backoffMinutes * 2, 1), 30)
                        $nextStartAfter = (Get-Date).AddMinutes($backoffMinutes)
                        Write-WatchdogLog "start did not bring up a listener: next try not before $('{0:yyyy-MM-dd HH:mm:sszzz}' -f $nextStartAfter)"
                    }
                }
            }
        } catch {
            Write-WatchdogLog ("watchdog error, continuing: {0}" -f $_.Exception.Message)
        }
        Start-Sleep -Seconds $CheckSeconds
    }
} finally {
    Write-WatchdogLog "watchdog stopped (PID $PID); the dashboard itself is left as it is"
    try { $mutex.ReleaseMutex() } catch { }
}
