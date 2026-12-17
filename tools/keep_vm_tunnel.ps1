<#
.SYNOPSIS
Keeps the SSH tunnel to the VM dashboard open all the time (reconnects by itself, no password).

.DESCRIPTION
Runs `ssh -N -L 8443:127.0.0.1:8443` with the dedicated tunnel-only key, and starts it again whenever it ends
(sleep, VPN or Wi-Fi drop, VM reboot). Waits 5 s, then doubles the wait up to -MaxDelaySeconds (60 s) while the VM is
unreachable. It never prompts: BatchMode refuses password questions, and the host key must already be known.

Log (%LOCALAPPDATA%\SurfaceOnboarding\vm-tunnel.log): times, exit codes and a short reason only (never ssh's raw output).
While the VM stays unreachable the loop does not log every attempt: one line when it goes down, one line per
-UnreachableReportMinutes (60) "VM unreachable since ...", a line when the reason changes, and "tunnel up" when it is back.

2026-12-14 fix: under Windows PowerShell 5.1, `ssh ... 2>$null` with ErrorActionPreference Stop turned ssh's first stderr
line into a terminating error, so every failed connect ended the whole script (task result 1) without "tunnel ended" and
without back-off; the task's 5-minute trigger relaunched it. ssh now runs as its own process with stderr in a file, each
loop pass is wrapped in try/catch, and a named mutex keeps one loop per Windows session.

Normally started hidden by the scheduled task from tools\register_vm_tunnel_task.ps1 (conhost --headless: no window).
To run it by hand:
    powershell -ExecutionPolicy Bypass -File tools/keep_vm_tunnel.ps1
Then browse https://localhost:8443/ (accept the self-signed certificate). Stop with Ctrl+C or by ending the task.
#>
[CmdletBinding()]
param(
    [string]$VmHost = '192.168.35.200',  # the new VM surface-oi-01 since 2026-12-17 (old VM: -VmHost 172.26.37.20 -User workato)
    [string]$User = 'surface-push',
    [int]$LocalPort = 8443,
    [string]$KeyFile = (Join-Path $env:USERPROFILE '.surface-onboarding\vm_tunnel_ed25519'),
    [ValidateRange(5, 600)][int]$MaxDelaySeconds = 60,
    [ValidateRange(5, 1440)][int]$UnreachableReportMinutes = 60,
    [string]$LogFile = (Join-Path $env:LOCALAPPDATA 'SurfaceOnboarding\vm-tunnel.log')
)

# Never 'Stop' here: a native program's stderr must not end the loop (see the 2026-12-14 fix above).
$ErrorActionPreference = 'Continue'
$logDir = Split-Path -Parent $LogFile
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$sshErrFile = Join-Path $logDir ('vm-tunnel-ssh-{0}.err' -f $PID)

function Write-TunnelLog([string]$Message) {
    try {
        $line = '{0:yyyy-MM-dd HH:mm:sszzz} {1}' -f (Get-Date), $Message
        Add-Content -LiteralPath $LogFile -Value $line -ErrorAction Stop
        if ((Get-Item -LiteralPath $LogFile).Length -gt 512KB) {
            Move-Item -LiteralPath $LogFile -Destination ($LogFile + '.1') -Force -ErrorAction Stop
        }
    } catch {
        # A locked or full log must never end the tunnel loop.
    }
}

function Get-PortOwner {
    $listening = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $LocalPort -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($listening) { return [int]$listening.OwningProcess }
    return $null
}

function Get-SshReason([string]$Text) {
    # A short, fixed reason for the log; ssh's own text is not logged.
    switch -Regex ($Text) {
        'Connection timed out|Operation timed out|timed out' { return 'connect timed out (VM down or not reachable)' }
        'Connection refused' { return 'connection refused (host answers, sshd does not)' }
        'No route to host|Network is unreachable|unreachable' { return 'no route to host (VPN down?)' }
        'Could not resolve|Name or service not known' { return 'host name not resolved' }
        'Permission denied' { return 'key refused by the VM' }
        'Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED' { return 'host key unknown or changed' }
        'Address already in use|cannot listen|forwarding failed|port forwarding failed' { return "local port $LocalPort busy or forward refused" }
        'Connection closed|Connection reset|Broken pipe|Timeout, server|Disconnected' { return 'connection dropped' }
    }
    if ([string]::IsNullOrWhiteSpace($Text)) { return 'no ssh message' }
    return 'other ssh error'
}

$mutexCreated = $false
$mutex = New-Object System.Threading.Mutex($true, ('Local\SurfaceOnboarding-VmTunnel-{0}' -f $LocalPort), [ref]$mutexCreated)
if (-not $mutexCreated) {
    Write-TunnelLog 'another tunnel loop is already running in this session; this copy exits'
    exit 0
}

$sshArgs = @(
    '-N', '-n', '-i', ('"{0}"' -f $KeyFile),
    '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'StrictHostKeyChecking=yes',
    '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=15',
    '-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3',
    '-L', ('{0}:127.0.0.1:8443' -f $LocalPort), ('{0}@{1}' -f $User, $VmHost)
) -join ' '

Write-TunnelLog "tunnel loop started (PID $PID): local $LocalPort -> $User@${VmHost} 127.0.0.1:8443"
$delay = 5
$downSince = $null      # first failed attempt of the current outage
$failedAttempts = 0
$lastReason = ''
$lastReport = $null
$keyMissingLogged = $false
$portOwnerLogged = $null
$ssh = $null

try {
    while ($true) {
        try {
            $owner = Get-PortOwner
            if ($owner) {
                # Something (a manual tunnel, or a copy from before this loop) already serves the port: do not fight it.
                if ($portOwnerLogged -ne $owner) {
                    Write-TunnelLog "port $LocalPort is already served by PID $owner; waiting until it is free"
                    $portOwnerLogged = $owner
                }
                Start-Sleep -Seconds 30
                continue
            }
            $portOwnerLogged = $null

            if (-not (Test-Path -LiteralPath $KeyFile)) {
                if (-not $keyMissingLogged) {
                    Write-TunnelLog "no tunnel key at $KeyFile - run tools\setup_vm_tunnel_key.ps1; checking again every 5 minutes"
                    $keyMissingLogged = $true
                }
                Start-Sleep -Seconds 300
                continue
            }
            $keyMissingLogged = $false

            if (-not $downSince) { Write-TunnelLog "connecting to $User@${VmHost}: local $LocalPort -> VM 127.0.0.1:8443" }
            $started = Get-Date
            Remove-Item -LiteralPath $sshErrFile -Force -ErrorAction SilentlyContinue
            $ssh = Start-Process -FilePath 'ssh.exe' -ArgumentList $sshArgs -NoNewWindow -PassThru -RedirectStandardError $sshErrFile
            $null = $ssh.Handle   # keeps the exit code readable after the process ends
            $up = $false
            while (-not $ssh.WaitForExit(5000)) {
                if (-not $up -and (Get-PortOwner) -eq $ssh.Id) {
                    $up = $true
                    if ($downSince) {
                        Write-TunnelLog ("tunnel up (ssh PID {0}); the VM had been unreachable since {1:yyyy-MM-dd HH:mm:sszzz} ({2} failed attempts)" -f $ssh.Id, $downSince, $failedAttempts)
                    } else {
                        Write-TunnelLog "tunnel up (ssh PID $($ssh.Id))"
                    }
                    $downSince = $null; $failedAttempts = 0; $lastReason = ''; $lastReport = $null
                }
            }
            $ssh.WaitForExit()
            $code = $ssh.ExitCode
            $ssh = $null
            $ranFor = [int]((Get-Date) - $started).TotalSeconds
            $errText = if (Test-Path -LiteralPath $sshErrFile) { Get-Content -LiteralPath $sshErrFile -Raw -ErrorAction SilentlyContinue } else { '' }
            Remove-Item -LiteralPath $sshErrFile -Force -ErrorAction SilentlyContinue
            $reason = Get-SshReason ([string]$errText)

            if ($up) {
                Write-TunnelLog "tunnel ended (exit $code) after ${ranFor}s: $reason"
                # A tunnel that lived a while reconnects quickly; one that died at once backs off.
                if ($ranFor -gt 120) { $delay = 5 } else { $delay = [Math]::Min($delay * 2, $MaxDelaySeconds) }
            } else {
                $failedAttempts++
                $now = Get-Date
                if (-not $downSince) {
                    $downSince = $started
                    $lastReport = $now
                    Write-TunnelLog "tunnel ended (exit $code) after ${ranFor}s: $reason; retrying with back-off up to ${MaxDelaySeconds}s"
                } elseif ($reason -ne $lastReason) {
                    $lastReport = $now
                    Write-TunnelLog ("still no tunnel (exit {0}): {1} (unreachable since {2:yyyy-MM-dd HH:mm:sszzz}, {3} failed attempts)" -f $code, $reason, $downSince, $failedAttempts)
                } elseif (($now - $lastReport).TotalMinutes -ge $UnreachableReportMinutes) {
                    $lastReport = $now
                    Write-TunnelLog ("VM unreachable since {0:yyyy-MM-dd HH:mm:sszzz} ({1} failed attempts, last: {2}, exit {3})" -f $downSince, $failedAttempts, $reason, $code)
                }
                $lastReason = $reason
                $delay = [Math]::Min($delay * 2, $MaxDelaySeconds)
            }
        } catch {
            Write-TunnelLog ("loop error, retrying: {0}" -f $_.Exception.Message)
            $delay = [Math]::Min($delay * 2, $MaxDelaySeconds)
        }
        Start-Sleep -Seconds $delay
    }
} finally {
    if ($ssh -and -not $ssh.HasExited) { try { $ssh.Kill() } catch { } }
    Remove-Item -LiteralPath $sshErrFile -Force -ErrorAction SilentlyContinue
    Write-TunnelLog "tunnel loop stopped (PID $PID)"
    try { $mutex.ReleaseMutex() } catch { }
}
