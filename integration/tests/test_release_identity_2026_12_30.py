"""Owner rule 2026-12-30: the PC (127.0.0.1) and the VM (192.168.35.200) run the same release, and each can go back.

The release label both dashboards show, the PC release script and the VM step script of r54. Hermetic: temporary folders, text checks.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from integration.onboarding import production_approval as approval
from integration.onboarding import release_data
from integration.onboarding import release_identity as identity
import tools.serve_attended_open_onboardings_dashboard as dashboard

REPO = Path(__file__).resolve().parents[2]


class FingerprintTests(unittest.TestCase):
    def tree(self, newline=b"\n", body=b"A = 1"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for folder in identity.CODE_FOLDERS:
            (root / folder).mkdir(parents=True)
            (root / folder / "one.py").write_bytes(body + newline + b"B = 2" + newline)
        return root

    def test_windows_and_linux_copies_of_one_release_have_the_same_fingerprint(self):
        unix, windows = self.tree(), self.tree(b"\r\n")
        self.assertEqual(identity.code_fingerprint(unix), identity.code_fingerprint(windows))
        self.assertRegex(identity.code_fingerprint(unix), r"\A[0-9a-f]{12}\Z")

    def test_one_changed_added_or_missing_module_changes_it(self):
        root = self.tree()
        before = identity.code_fingerprint(root)
        self.assertNotEqual(before, identity.code_fingerprint(self.tree(body=b"A = 3")))
        (root / "tools" / "two.py").write_bytes(b"")
        self.assertNotEqual(before, identity.code_fingerprint(root))
        (root / "tools" / "two.py").unlink()
        self.assertEqual(before, identity.code_fingerprint(root))
        (root / "tools" / "notes.txt").write_text("not code")
        self.assertEqual(before, identity.code_fingerprint(root))

    def test_a_running_dashboard_with_older_code_says_restart(self):
        root = self.tree()
        loaded = identity.code_fingerprint(root)
        self.assertFalse(identity.restart_needed(loaded, root))
        (root / "tools" / "one.py").write_bytes(b"A = 9\n")
        self.assertTrue(identity.restart_needed(loaded, root))
        self.assertFalse(identity.restart_needed(identity.UNKNOWN, root))


class PageTests(unittest.TestCase):
    def shell(self, vm):
        with mock.patch.object(dashboard, "vm_mode", return_value=vm), mock.patch.object(dashboard, "snapshot_banner", return_value=""), \
                mock.patch.object(dashboard, "_session_chip", return_value=""):
            return dashboard._app_shell("x", "<p>y</p>")

    def test_both_dashboards_show_the_same_release_and_code(self):
        for vm in (False, True):
            self.assertIn(identity.label(), self.shell(vm), vm)

    def test_the_pc_page_says_when_newer_code_waits_for_a_restart(self):
        with mock.patch.object(dashboard.release_identity, "restart_needed", return_value=True):
            dashboard._release_check.clear()
            self.assertIn("Restart needed", self.shell(False))
            self.assertNotIn("Restart needed", self.shell(True))  # a VM release is a new folder: its code never changes in place
        dashboard._release_check.clear()
        self.assertNotIn("Restart needed", self.shell(False))
        dashboard._release_check.clear()


class PcScriptTests(unittest.TestCase):
    CODE = (REPO / "tools" / "pc_release.ps1").read_text(encoding="utf-8")

    def test_it_only_moves_forward_or_back_to_the_saved_commit_and_never_loses_or_sends_anything(self):
        body = self.CODE[self.CODE.index("#>"):]
        for text in ("'merge', '--ff-only'", "'reset', '--keep'", "Save-Data 'before-activate'", "Save-Data 'before-rollback'",
                     "merge-base", "Test-RunActive"):
            self.assertIn(text, body)
        for text in ("--hard", "'push'", "'clean'", "'stash'", "'checkout'", "ssh", "sf.cmd", "--force", "--production-create"):
            self.assertNotIn(text, body)

    def test_the_checks_run_before_the_first_change(self):
        for mode, change in (("if ($Mode -eq 'Activate')", "'merge', '--ff-only'"), ("# Rollback\n", "'reset', '--keep'")):
            part = self.CODE.replace("\r\n", "\n")
            part = part[part.index(mode):]
            self.assertLess(part.index("Assert-Ready"), part.index("Save-Data"))
            self.assertLess(part.index("Save-Data"), part.index(change))


class VmStepTests(unittest.TestCase):
    def test_step48_moves_only_between_r53_and_r54_and_prints_the_fingerprint(self):
        raw = (REPO / "integration" / "deployment" / "vm_pilot" / "_step48_newvm_r54.sh").read_bytes()
        self.assertNotIn(b"\r", raw)
        code = "\n".join(line for line in raw.decode("utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#"))
        for text in ('[ "$(hostname)" = surface-oi-01 ]', "NAME=__ARCHIVE_NAME__", '*__*) echo "this script was not filled in',
                     "RFROM=$OPT/app-r53-9e47c32", "RTO=$OPT/app-r54-__TREE__", '[ "$CURRENT" = "$RFROM" ] ||', '[ "$CURRENT" = "$RTO" ]',
                     "grep -q '^STAGED' \"$LOG\"", "grep -q '^OK' /tmp/r54-suite.txt", "-m integration.onboarding.release_identity"):
            self.assertIn(text, code)
        stage = code[code.index("stage_run() {"):code.index("case \"${1:-}\" in")]
        self.assertNotIn("systemctl restart", stage)
        self.assertIsNone(re.search(r"r5[0-2]|workato", code.lower()))


    def test_step49_moves_only_between_r54_and_r55_and_runs_the_status_tests(self):
        folder = REPO / "integration" / "deployment" / "vm_pilot"
        raw = (folder / "_step49_newvm_r55.sh").read_bytes()
        self.assertNotIn(b"\r", raw)
        code = "\n".join(line for line in raw.decode("utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#"))
        for text in ("RFROM=$OPT/app-r54-2c231c3", "RTO=$OPT/app-r55-__TREE__", "grep -q '^OK' /tmp/r55-suite.txt",
                     "test_remote_run_status_2026_12_30"):
            self.assertIn(text, code)
        self.assertIsNone(re.search(r"r5[0-3]|step48|workato", code.lower()))

    def test_step50_moves_only_between_r55_and_r56_and_runs_the_new_tests(self):
        raw = (REPO / "integration" / "deployment" / "vm_pilot" / "_step50_newvm_r56.sh").read_bytes()
        self.assertNotIn(b"\r", raw)
        code = "\n".join(line for line in raw.decode("utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#"))
        for text in ("RFROM=$OPT/app-r55-4065b92", "RTO=$OPT/app-r56-__TREE__", "grep -q '^OK' /tmp/r56-suite.txt",
                     "test_faster_start_and_lists_2026_12_30"):
            self.assertIn(text, code)
        self.assertIsNone(re.search(r"r5[0-4]|step49|workato", code.lower()))

    def test_the_vm_run_check_changes_nothing(self):
        code = (REPO / "integration" / "deployment" / "vm_pilot" / "_check_vm_can_run_onboardings.sh").read_bytes()
        self.assertNotIn(b"\r", code)
        self.assertIsNone(re.search(rb"sudo |install |systemctl|rm |tee |curl[^\n]*(-d|--data|-X)|>[^/&]*(etc|opt|var)", code.split(b"set -u")[1]))


class ReleaseDataTests(unittest.TestCase):
    """A rollback must not leave an approvals file the older release refuses, and no approval may be lost."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / approval.STATE_FILE_NAME
        self.side = self.path.parent / release_data.SIDE_FILE
        now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        for ref, co, route, name, day in (("PROD-CE-0701-20261221", "CO-0701", "case_2_new_ce_only", None, 9),
                                          ("PROD-SURFACE-0920-20261230", "CO-0920", "case_1_new_surface_only", "Example Bank", 0)):
            approval.issue(self.path, ref, co, route, "2026-12-01T00:00:00.000+0000", "owner", frozenset({"owner"}),
                           now - timedelta(days=day), tenant_name=name)
        self.before = json.loads(self.path.read_text(encoding="utf-8"))
        scopes = {key: value for key, value in approval.ROUTE_SCOPES.items() if key != "case_1_new_surface_only"}
        self.older = mock.patch.object(approval, "ROUTE_SCOPES", scopes)

    def test_the_older_release_refuses_the_file_until_it_is_fitted(self):
        with self.older:
            with self.assertRaises(RuntimeError):
                approval._load(self.path)
            self.assertEqual(release_data.fit_approvals(self.path, approval), (1, 1, 0))
            self.assertEqual(list(approval._load(self.path)), ["PROD-CE-0701-20261221"])
            self.assertEqual(release_data.fit_approvals(self.path, approval), (1, 0, 0))  # a second run changes nothing
        self.assertEqual(list(json.loads(self.side.read_text(encoding="utf-8"))), ["PROD-SURFACE-0920-20261230"])

    def test_the_newer_release_gets_every_approval_back_unchanged(self):
        with self.older:
            release_data.fit_approvals(self.path, approval)
        self.assertEqual(release_data.fit_approvals(self.path, approval), (2, 0, 1))
        self.assertEqual(approval._load(self.path), self.before)
        self.assertEqual(json.loads(self.side.read_text(encoding="utf-8")), {})

    def test_an_approval_that_comes_back_beside_another_live_one_is_superseded(self):
        now = datetime(2026, 12, 30, 13, tzinfo=timezone.utc)
        with self.older:
            release_data.fit_approvals(self.path, approval, now)
        approval.issue(self.path, "PROD-CE-0702-20261230", "CO-0702", "case_2_new_ce_only", "2026-12-01T00:00:00.000+0000", "owner",
                       frozenset({"owner"}), now)
        release_data.fit_approvals(self.path, approval, now)
        records = approval._load(self.path)
        self.assertEqual(records["PROD-SURFACE-0920-20261230"]["superseded_at"], "2026-12-30T13:00:00Z")
        self.assertNotIn("superseded_at", records["PROD-CE-0702-20261230"])

    def test_the_side_file_is_in_a_folder_git_already_ignores(self):
        # After a rollback the OLDER .gitignore applies, so the folder must be one that it already names.
        ignored = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("integration/" + release_data.SIDE_FILE.parent.as_posix() + "/", ignored)

    def test_a_damaged_file_is_left_alone_and_a_missing_one_is_fine(self):
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(release_data.ReleaseDataError):
            release_data.fit_approvals(self.path, approval)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")
        self.path.unlink()
        self.assertEqual(release_data.fit_approvals(self.path, approval), (0, 0, 0))

    def test_a_record_damaged_in_another_field_stays_and_keeps_the_file_refused(self):
        data = {**self.before, "PROD-CE-0701-20261221": {**self.before["PROD-CE-0701-20261221"], "issued_by": "someone else!"}}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.older:
            release_data.fit_approvals(self.path, approval)
            with self.assertRaises(RuntimeError):
                approval._load(self.path)


if __name__ == "__main__":
    unittest.main()
