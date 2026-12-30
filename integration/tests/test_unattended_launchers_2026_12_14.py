"""Unattended, window-free PC launchers (owner request 2026-12-14).

1. VM tunnel loop (tools/keep_vm_tunnel.ps1): under Windows PowerShell 5.1, `ssh ... 2>$null` with ErrorActionPreference
   Stop ended the whole script at ssh's first stderr line, so a failed connect never logged "tunnel ended" and never backed
   off (task result 1, the log showed only "connecting..." lines). The loop must survive failures, log exit codes and a
   short reason, back off, and report a long outage once per period.
2. Both scheduled tasks start through `conhost.exe --headless` (Windows Terminal flashed a window for -WindowStyle Hidden).
3. The PC dashboard watchdog keeps every gate: it never passes -Restart; -ProductionSessions and (since 2026-12-28)
   -RemoteStart only from the owner's explicit registration; and it never starts a second dashboard beside a live dashboard or production runner.

Text checks, plus a PowerShell parse check when Windows PowerShell is available. Nothing is registered or started.
"""

import re
import shutil
import subprocess
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
TUNNEL = TOOLS / "keep_vm_tunnel.ps1"
TUNNEL_TASK = TOOLS / "register_vm_tunnel_task.ps1"
WATCHDOG = TOOLS / "keep_attended_dashboard.ps1"
DASHBOARD_TASK = TOOLS / "register_attended_dashboard_task.ps1"
ALL = (TUNNEL, TUNNEL_TASK, WATCHDOG, DASHBOARD_TASK)


def _code(path: Path) -> str:
    """The script without its comment-based help block and without # comments."""
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line.split(" #", 1)[0] for line in text.splitlines() if not line.lstrip().startswith("#"))


class TunnelLoopTests(unittest.TestCase):
    def setUp(self):
        self.text = TUNNEL.read_text(encoding="utf-8")
        self.code = _code(TUNNEL)

    def test_native_stderr_can_no_longer_end_the_loop(self):
        self.assertIn("$ErrorActionPreference = 'Continue'", self.code)
        self.assertNotIn("$ErrorActionPreference = 'Stop'", self.code)
        self.assertNotIn("2>$null", self.code)
        self.assertIn("-RedirectStandardError $sshErrFile", self.code)
        self.assertRegex(self.code, r"while \(\$true\) \{\s*try \{")
        self.assertIn("loop error, retrying", self.code)

    def test_exit_code_reason_and_back_off_are_logged(self):
        self.assertIn("tunnel ended (exit $code) after ${ranFor}s: $reason", self.code)
        self.assertIn("[Math]::Min($delay * 2, $MaxDelaySeconds)", self.code)
        self.assertIn("$null = $ssh.Handle", self.code)
        self.assertIn("ExitCode", self.code)

    def test_a_long_outage_is_reported_once_per_period_not_every_attempt(self):
        self.assertIn("VM unreachable since", self.code)
        self.assertIn("$UnreachableReportMinutes", self.code)
        self.assertIn("the VM had been unreachable since", self.code)

    def test_ssh_output_is_reduced_to_a_fixed_reason(self):
        # Never ssh's raw text in the log: only the fixed strings from Get-SshReason.
        self.assertIn("function Get-SshReason", self.code)
        self.assertNotRegex(self.code, r"Write-TunnelLog[^\n]*\$errText")

    def test_one_loop_per_session_and_no_prompts(self):
        self.assertIn("System.Threading.Mutex", self.code)
        for option in ("BatchMode=yes", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes", "ExitOnForwardFailure=yes", "'-n'"):
            self.assertIn(option, self.code)

    def test_the_tunnel_stays_on_loopback(self):
        self.assertIn("'{0}:127.0.0.1:8443' -f $LocalPort", self.code)
        self.assertNotRegex(self.code, r"0\.0\.0\.0|GatewayPorts|-g\b")


class HiddenTaskTests(unittest.TestCase):
    def test_both_tasks_start_through_headless_conhost(self):
        for path in (TUNNEL_TASK, DASHBOARD_TASK):
            code = _code(path)
            self.assertIn("System32\\conhost.exe", code, path.name)
            self.assertIn("'--headless powershell.exe {0}'", code, path.name)
            self.assertNotIn("-WindowStyle Hidden", code, path.name)

    def test_tasks_are_single_instance_without_time_limit_and_interactive(self):
        for path in (TUNNEL_TASK, DASHBOARD_TASK):
            code = _code(path)
            self.assertIn("-MultipleInstances IgnoreNew", code, path.name)
            self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", code, path.name)
            self.assertIn("-RestartCount 999", code, path.name)
            self.assertIn("-AtLogOn", code, path.name)
            self.assertIn("-LogonType Interactive -RunLevel Limited", code, path.name)
            self.assertIn("SupportsShouldProcess = $true", code, path.name)
            self.assertIn("[switch]$Remove", code, path.name)

    def test_tunnel_key_check_no_longer_throws_on_ssh_stderr_and_whatif_contacts_nothing(self):
        code = _code(TUNNEL_TASK)
        self.assertIn("if (-not $WhatIfPreference)", code)
        self.assertLess(code.index("$ErrorActionPreference = 'Continue'"), code.index("& ssh.exe"))
        self.assertIn("Permission denied|Host key verification failed", code)


class DashboardWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.watchdog = _code(WATCHDOG)
        self.register = _code(DASHBOARD_TASK)

    def test_the_watchdog_never_restarts(self):
        for code in (self.watchdog, self.register):
            self.assertNotRegex(code, r"-Restart(?!Count|Interval)")
            self.assertNotIn("Restart =", code)
        self.assertIn("start_attended_dashboard.ps1", self.watchdog)
        self.assertNotIn("Stop-Process", self.watchdog)

    def test_production_sessions_only_from_the_owners_explicit_mode(self):
        self.assertRegex(self.register, r"\[Parameter\(Mandatory = \$true, ParameterSetName = 'Register'\)\]\s*\[ValidateSet\('Production', 'DevOnly'\)\]\s*\[string\]\$Mode")
        self.assertIn("if ($Mode -eq 'Production') { $psArgs += ' -ProductionSessions' }", self.register)
        self.assertEqual(self.register.count("-ProductionSessions'"), 1)
        self.assertIn("ProductionSessions = [bool]$ProductionSessions", self.watchdog)

    def test_remote_start_survives_an_automatic_restart_only_when_the_owner_registered_it(self):
        # Owner report 2026-12-28 (CO-0913): the watchdog restarted the dashboard without -RemoteStart, so the VM button did nothing.
        self.assertIn("if ($RemoteStart) { $startArgs['RemoteStart'] = $true; $startArgs['RemoteStartOperator'] = $RemoteStartOperator }",
                      self.watchdog)
        self.assertIn("if ($RemoteStart -and -not ($ProductionSessions -and $RemoteStartOperator))", self.watchdog)
        self.assertIn("if ($RemoteStart) { $psArgs += (' -RemoteStart -RemoteStartOperator {0}' -f $RemoteStartOperator) }", self.register)
        self.assertEqual(self.register.count("' -RemoteStart -RemoteStartOperator"), 1)
        self.assertIn("if ($Mode -ne 'Production') { throw", self.register)

    @unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell is not available")
    def test_the_register_preview_accepts_a_valid_remote_start_and_refuses_the_rest(self):
        def preview(*extra):
            done = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(DASHBOARD_TASK), *extra, "-WhatIf"],
                                  capture_output=True, text=True, timeout=60)
            return done.returncode, done.stdout + done.stderr
        code, text = preview("-Mode", "Production", "-RemoteStart", "-RemoteStartOperator", "owner1")
        self.assertEqual(code, 0, text)
        self.assertIn("VM remote start ON for owner1", re.sub(r"\s+", " ", text))
        for bad in (("-Mode", "DevOnly", "-RemoteStart", "-RemoteStartOperator", "owner1"), ("-Mode", "Production", "-RemoteStart"),
                    ("-Mode", "Production", "-RemoteStart", "-RemoteStartOperator", "x -Restart"),
                    ("-Mode", "Production", "-RemoteStartOperator", "owner1")):
            self.assertNotEqual(preview(*bad)[0], 0, bad)

    def test_a_new_registration_replaces_the_old_watchdog_loop(self):
        body = self.register[self.register.index("if ($PSCmdlet.ShouldProcess($taskName, $what))"):]
        self.assertLess(body.index("Stop-DashboardWatchdog"), body.index("Register-ScheduledTask"))
        self.assertLess(body.index("Register-ScheduledTask"), body.index("Start-ScheduledTask"))

    def test_no_second_dashboard_beside_a_live_dashboard_or_production_runner(self):
        self.assertIn("serve_attended_open_onboardings_dashboard\\.py", self.watchdog)
        self.assertIn("attended_ce_only_playwright\\.py", self.watchdog)
        busy = self.watchdog.index("$busy = Get-BusyProcess")
        self.assertLess(busy, self.watchdog.index("& $launcher @startArgs"))
        self.assertLess(self.watchdog.index("$listener = Get-DashboardListener"), busy)

    def test_failed_starts_back_off(self):
        self.assertIn("[Math]::Min([Math]::Max($backoffMinutes * 2, 1), 30)", self.watchdog)
        self.assertIn("$nextStartAfter", self.watchdog)

    def test_remove_stops_only_the_watchdog_loop(self):
        self.assertIn("keep_attended_dashboard\\.ps1", self.register)
        self.assertNotIn("serve_attended_open_onboardings_dashboard", self.register)
        self.assertNotRegex(self.register, r"Name\s*=\s*'(python|chrome)\.exe'")


class NoSecretsTests(unittest.TestCase):
    def test_scripts_hold_no_secrets(self):
        for path in ALL:
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)password\s*=|Bearer\s+[A-Za-z0-9]|BEGIN (OPENSSH|RSA) PRIVATE", path.name)
            self.assertNotIn("SURFACE_DASHBOARD_ACCOUNTS_KEY =", text, path.name)


@unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell is not available")
class PowerShellParseTests(unittest.TestCase):
    def test_scripts_parse_without_errors(self):
        # Caught in development: "127.0.0.1:$Port: starting" is a parse error (drive-qualified variable).
        files = ", ".join("'" + str(p) + "'" for p in ALL)
        command = (
            "$bad = 0; foreach ($f in @(" + files + ")) { $t = $null; $e = $null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$t, [ref]$e); "
            "foreach ($x in $e) { Write-Output ($f + ': ' + $x.Message); $bad++ } }; exit $bad"
        )
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True, text=True, timeout=120, check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
