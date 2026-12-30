<#
.SYNOPSIS
Puts a release on the PC dashboard (127.0.0.1:8012), or takes it back, the same way the VM step scripts do on the VM.

.DESCRIPTION
Owner rule 2026-12-30: whatever is released on the VM (192.168.35.200) also runs on this PC, with the same data, and each side can go
back to the release before. The PC runs from this Git checkout, so a release here is one commit:

  -Mode Status     read-only: the commit, the release and code fingerprint on disk, the running dashboard and the rollback point.
  -Mode Activate   -Commit <release commit> -Code <fingerprint>: checks, saves the data files and the current commit, stops the
                   dashboard, moves the checkout forward to that commit (fast-forward only) and waits until the dashboard is back.
  -Mode Rollback   the same way back: saves the data files again and moves the checkout to the saved commit.
A step that fails puts the checkout back where it was, so the command can simply be run again.

Compare both sides: "Release rNN - code xxxxxxxxxxxx" at the bottom of the menu is the same on the PC and on the VM.

It stops only the dashboard of THIS checkout on 127.0.0.1:<Port>; the watchdog task (SurfaceOnboarding-Dashboard) starts it again with
the switches the owner registered. It refuses while a production run is working, while code files have uncommitted changes, while the
watchdog is not running, or when the commit is not a forward step. Local notes that are not part of the release stay as they are. It never pushes, never deletes data,
never touches Salesforce, BackOffice or the VM, and needs no password. Data copies: %USERPROFILE%\.surface-onboarding\pc-releases\
#>
[CmdletBinding()]
param(
    [ValidateSet('Status', 'Activate', 'Rollback')][string]$Mode = 'Status',
    [string]$Commit = '',
    [string]$Code = '',
    [int]$Port = 8012,
    [string]$Root = '',  # the dashboard's checkout; default: the folder this script is in (the release folder holds a copy of it)
    [string]$PythonPath = '',
    [string]$BackupRoot = (Join-Path $env:USERPROFILE '.surface-onboarding\pc-releases'),
    [string]$WatchdogTask = 'SurfaceOnboarding-Dashboard',  # '' = something else starts the dashboard again (tests)
    [ValidateRange(30, 900)][int]$WaitSeconds = 420  # after a restart less than 10 minutes ago the watchdog waits 1 to 4 minutes first
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = if ($Root) { (Resolve-Path -LiteralPath $Root).Path } else { Split-Path -Parent $PSScriptRoot }
if (-not (Test-Path -LiteralPath (Join-Path $root 'tools\serve_attended_open_onboardings_dashboard.py'))) { throw "No dashboard in $root. Pass -Root <the dashboard's checkout>." }
if (-not $PythonPath) { $PythonPath = Join-Path $root '.venv-renewal-playwright\Scripts\python.exe' }
$dashboardScript = Join-Path $root 'tools\serve_attended_open_onboardings_dashboard.py'
$codePaths = @('integration/onboarding', 'integration/tests', 'tools')
# The data this dashboard writes. Copied before every change; never moved by Git (none of it is part of a release).
$dataPaths = @(Get-ChildItem -LiteralPath (Join-Path $root 'integration') -File | Where-Object { $_.Name -match '\.jsonl?$' } |
               ForEach-Object { 'integration/' + $_.Name }) + @('integration/attended_reset_backups/production_create_approvals.set-aside.json',
               'production-create-records', 'production-scan-checks')
$pointFile = Join-Path $BackupRoot 'rollback-point.json'

# Native calls on Windows PowerShell 5.1: stderr text must not end the script; the exit code decides.
function Invoke-Git([string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    $out = @(& git -C $root @Arguments 2>$null)
    return [pscustomobject]@{ Out = (($out | ForEach-Object { [string]$_ }) -join "`n").Trim(); Exit = $LASTEXITCODE }
}

function Get-Identity {
    $ErrorActionPreference = 'Continue'
    Push-Location $root
    try { $line = [string](& $PythonPath -B -m integration.onboarding.release_identity 2>$null | Select-Object -Last 1) } finally { Pop-Location }
    if ($line -match '^(r\d+) ([0-9a-f]{12})$') { return $line }
    return 'before r54 (no release label)'
}

function Get-Dashboard {
    $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $listener) { return $null }
    return Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
}

function Test-RunActive {
    # The runner is a child process with its own command line; a create, an Edit or a scan check must never lose its code midway.
    return @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
        Where-Object { $_.CommandLine -match 'attended_ce_only_playwright\.py' -and $_.CommandLine -match '--production-' }).Count -gt 0
}

function Test-StartPending {
    # A click on the VM is answered by the dashboard itself for about a minute before the runner exists. On 2026-12-30 a release
    # restarted the dashboard in that minute and the start was lost. Accepted less than 5 minutes ago and not answered yet = wait.
    $inbox = Join-Path $root 'integration\remote-start-inbox.json'
    $log = Join-Path $root 'integration\remote-start-log.jsonl'
    if (-not (Test-Path -LiteralPath $inbox)) { return $false }
    try { $last = @((Get-Content -LiteralPath $inbox -Raw | ConvertFrom-Json).seen)[-1] } catch { return $false }
    if (-not $last) { return $false }
    $accepted = [datetime]::MinValue
    $style = [Globalization.DateTimeStyles]'AssumeUniversal, AdjustToUniversal'
    if (-not [datetime]::TryParse([string]$last.accepted_at, [Globalization.CultureInfo]::InvariantCulture, $style, [ref]$accepted)) { return $false }
    if (((Get-Date).ToUniversalTime() - $accepted).TotalMinutes -gt 5) { return $false }
    if (-not (Test-Path -LiteralPath $log)) { return $true }
    $stamp = $accepted.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")
    return @(Get-Content -LiteralPath $log -Tail 20 | Where-Object { $_.Contains($stamp) -and $_.Contains([string]$last.co_reference) }).Count -eq 0
}

function Test-OwnDashboard($Process) { return $Process.CommandLine -and $Process.CommandLine.Replace('/', '\').ToLowerInvariant().Contains($dashboardScript.ToLowerInvariant()) }

function Assert-Ready {
    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) { throw "Python was not found at $PythonPath. Pass -PythonPath. Nothing was changed." }
    if (Test-RunActive) { throw 'A production run is working. Wait until it ends, then run this again. Nothing was changed.' }
    if (Test-StartPending) { throw 'An onboarding that was clicked on the VM is being started right now. Try again in 5 minutes. Nothing was changed.' }
    $dirty = Invoke-Git (@('status', '--porcelain', '--') + $codePaths)
    if ($dirty.Exit -ne 0) { throw 'Git could not read the checkout. Nothing was changed.' }
    if ($dirty.Out) { throw "Code files have uncommitted changes, so this is not a release. Nothing was changed:`n$($dirty.Out)" }
    $process = Get-Dashboard
    if ($process -and -not (Test-OwnDashboard $process)) {
        throw "Port $Port belongs to another program or to the dashboard of another folder (PID $($process.ProcessId)). Nothing was changed."
    }
    if ($WatchdogTask) {
        $task = Get-ScheduledTask -TaskName $WatchdogTask -ErrorAction SilentlyContinue
        if (-not $task -or [string]$task.State -ne 'Running') { throw "The task $WatchdogTask is not running, so nothing would start the dashboard again. Nothing was changed." }
    }
}

function Save-Data([string]$Reason) {
    $folder = Join-Path $BackupRoot ('{0:yyyyMMdd-HHmmss}-{1}' -f (Get-Date), $Reason)
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    foreach ($item in $dataPaths) {
        $source = Join-Path $root $item
        if (-not (Test-Path -LiteralPath $source)) { continue }
        $target = Join-Path $folder $item
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target -Recurse -Force
    }
    Write-Host "Data copied to $folder"
    return $folder
}

# An older release refuses the whole approvals file when it holds an approval of a route it does not know. The release now on disk
# says which routes it knows: the others wait in a side file and come back with the next release that knows them. The helper is kept
# next to the data copies, because a rollback takes it out of the checkout.
$fitScript = Join-Path $BackupRoot 'release_data.py'
function Save-FitScript {
    $source = Join-Path $root 'integration\onboarding\release_data.py'
    if (Test-Path -LiteralPath $source) {
        New-Item -ItemType Directory -Force -Path $BackupRoot | Out-Null
        Copy-Item -LiteralPath $source -Destination $fitScript -Force
    }
}

function Update-Approvals {
    # True when the approvals file fits the code that is on disk now. The helper prints one line; anything else is a failure.
    $ErrorActionPreference = 'Continue'
    $line = [string](& $PythonPath -B $fitScript $root 2>$null | Select-Object -Last 1)
    Write-Host $(if ($line) { $line } else { 'approvals: the check did not run' })
    return $line -match '^approvals: \d+ kept'
}

function Stop-Dashboard {
    # Stopped before the code moves: no run can start on half-changed code, and nothing writes an approval in between.
    $old = Get-Dashboard
    if (-not $old) { return }
    if (-not (Test-OwnDashboard $old)) { throw "Port $Port changed hands (PID $($old.ProcessId)). Nothing was changed." }
    if ((Test-RunActive) -or (Test-StartPending)) { throw 'A production run has just started. Wait until it ends, then run this again. Nothing was changed.' }
    Stop-Process -Id $old.ProcessId -Confirm:$false
    Write-Host "Dashboard PID $($old.ProcessId) stopped; the watchdog starts it again (up to $WaitSeconds s)."
}

function Wait-Dashboard([datetime]$ReadyAt) {
    # A dashboard that the watchdog started before the code was in place may have loaded the old code: it is stopped once more.
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        $new = Get-Dashboard
        if ($new -and $new.CreationDate -ge $ReadyAt) {
            Write-Host "Dashboard PID $($new.ProcessId) listens on 127.0.0.1:$Port."
            return $true
        }
        if ($new -and (Test-OwnDashboard $new) -and -not (Test-RunActive)) { Stop-Process -Id $new.ProcessId -Confirm:$false }
        Start-Sleep -Seconds 2
    }
    Write-Warning ('The dashboard has not started again yet. After two restarts within 10 minutes the watchdog waits up to 4 minutes: ' +
                   'check with -Mode Status. If it stays down, run tools\start_attended_dashboard.ps1 with your usual switches.')
    return $false
}

function Show-Status {
    $process = Get-Dashboard
    Write-Host ("Folder         : " + $root)
    Write-Host ("Commit on disk : " + (Invoke-Git @('log', '-1', '--format=%h %s')).Out)
    Write-Host ("Code on disk   : " + (Get-Identity))
    if ($process) { Write-Host "Dashboard      : PID $($process.ProcessId), started $($process.CreationDate)" } else { Write-Host 'Dashboard      : not running' }
    Write-Host ("Run active     : " + (Test-RunActive))
    if (Test-Path -LiteralPath $pointFile) {
        $point = Get-Content -LiteralPath $pointFile -Raw | ConvertFrom-Json
        Write-Host "Rollback to    : $($point.commit) (saved $($point.saved_at), data copy $($point.data))"
    } else { Write-Host 'Rollback to    : no release was activated with this script yet' }
}

if ($Mode -eq 'Status') { Show-Status; return }

$head = (Invoke-Git @('rev-parse', 'HEAD')).Out
if ($head -notmatch '^[0-9a-f]{40}$') { throw 'Git could not read the current commit. Nothing was changed.' }

if ($Mode -eq 'Activate') {
    if ($Commit -notmatch '^[0-9a-f]{7,40}$' -or $Code -notmatch '^[0-9a-f]{12}$') { throw 'Activate needs -Commit and -Code from the release notes.' }
    $target = (Invoke-Git @('rev-parse', '--verify', "$Commit^{commit}")).Out
    if ($target -notmatch '^[0-9a-f]{40}$') { throw "Commit $Commit is not in this checkout. Nothing was changed." }
    Assert-Ready
    Write-Host "Folder: $root"
    $moved = $target -ne $head
    if ($moved) {
        if ((Invoke-Git @('merge-base', '--is-ancestor', $head, $target)).Exit -ne 0) { throw 'That commit is not a forward step from the current one. Nothing was changed.' }
        $data = @(Save-Data 'before-activate')[-1]
    } else { Write-Host 'The checkout is already on this release: only the dashboard is restarted.' }
    Stop-Dashboard
    if ($moved) {
        @{ commit = $head; release_commit = $target; saved_at = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'); data = $data } |
            ConvertTo-Json | Set-Content -LiteralPath $pointFile -Encoding utf8
        if ((Invoke-Git @('merge', '--ff-only', $target)).Exit -ne 0) {
            Remove-Item -LiteralPath $pointFile -Force
            throw 'Git refused the update (a local file would be overwritten). Nothing was changed; the dashboard starts again as it was.'
        }
    }
    $identity = Get-Identity
    if ($identity -notmatch (' ' + $Code + '$')) {
        if (-not $moved) { throw "The code on disk is '$identity', expected $Code. Nothing was changed; the dashboard starts again." }
        if ((Invoke-Git @('reset', '--keep', $head)).Exit -ne 0) { throw "The code on disk is '$identity', expected $Code, and Git refused to go back. Run -Mode Rollback." }
        Remove-Item -LiteralPath $pointFile -Force
        throw "The code of that commit is '$identity', expected $Code. The checkout is back on the earlier commit; the dashboard starts again as it was."
    }
    Save-FitScript
    if (-not (Update-Approvals)) { Write-Warning 'Approvals that were set aside earlier were not brought back. Run this command again.' }
    $started = Wait-Dashboard (Get-Date)
    Show-Status
    if (-not $started) { exit 1 }
    Write-Host 'Undo: tools\pc_release.ps1 -Mode Rollback'
    return
}

# Rollback
if (-not (Test-Path -LiteralPath $pointFile)) { throw 'No release was activated with this script, so there is nothing to go back to.' }
$point = Get-Content -LiteralPath $pointFile -Raw | ConvertFrom-Json
if ([string]$point.commit -notmatch '^[0-9a-f]{40}$') { throw 'The rollback point cannot be read. Nothing was changed.' }
if ($head -ne [string]$point.release_commit) { throw "The checkout is not on the release this point belongs to (it is on $head). Nothing was changed." }
Assert-Ready
Write-Host "Folder: $root"
$null = Save-Data 'before-rollback'
Save-FitScript
Stop-Dashboard
# --keep: moves the checkout back and keeps local notes; Git refuses if one of them would be lost. The release commit stays on its branch.
if ((Invoke-Git @('reset', '--keep', [string]$point.commit)).Exit -ne 0) { throw 'Git refused to go back (a local file would be overwritten). Nothing was changed; the dashboard starts again as it was.' }
if (-not (Update-Approvals)) {
    # The older release would refuse every approval: stay on the release instead, so this command can be run again.
    if ((Invoke-Git @('reset', '--keep', $head)).Exit -ne 0) { throw 'The approvals file could not be adjusted, and Git refused to return to the release. Do not start an onboarding; ask for help.' }
    throw 'The approvals file could not be adjusted, so the checkout stays on the release. Wait a minute and run this again.'
}
Remove-Item -LiteralPath $pointFile -Force
$started = Wait-Dashboard (Get-Date)
Show-Status
if (-not $started) { exit 1 }
Write-Host 'Rolled back. Send the records to the VM once (task SurfaceOnboarding-CloneToVm), then roll the VM back too.'
