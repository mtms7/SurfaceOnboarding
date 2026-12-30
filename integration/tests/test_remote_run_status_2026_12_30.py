"""Live run status on the VM page (owner report 2026-12-30, CO-0920): a click that the PC refused, lost or was working on looked like
"nothing happens", and the progress bar existed only on the PC dashboard. Hermetic: no network, no browser, no real CO."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import tools.ingest_clone_push as ingest
import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import case3_followup, production_create_ui as create_ui, surface_renewal_followup
from integration.onboarding import production_approval
from integration.onboarding import remote_run_status as rrs
from integration.onboarding import remote_start as rs
from integration.tests import test_vm_snapshot_dashboard as snap
from integration.tests.test_vm_proxy_mode import OWNER, vm_env

REPO = Path(__file__).resolve().parents[2]
PATH = dashboard.REMOTE_START_PATH
NOW = datetime(2026, 12, 30, 20, 26, 8, tzinfo=timezone.utc)
KEY = bytes(range(32))
REV = "2026-10-01T10:00:00.000+0000"
NONCE = "a" * 32
CO = "CO-0920"
SURFACE = "case_1_new_surface_only"


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def running(**over):
    return {"co": CO, "state": "running", "since": stamp(NOW), "code": "", "route": SURFACE, "request": NONCE, "percent": 5,
            "steps": ["active", "pending", "pending", "pending", "pending"], "checks": [], "after": [], **over}


class StatusWordsTests(unittest.TestCase):
    def test_only_fixed_words_numbers_and_the_reference_can_cross(self):
        self.assertEqual(rrs.clean(running()), running())
        self.assertEqual(rrs.clean({**running(), "tenant": "Example Bank"}), running())  # an unknown field never travels on
        for bad in (dict(co="CO-1; x"), dict(co="Example Bank"), dict(state="ok"), dict(code="<b>x</b>"), dict(code="Two words"),
                    dict(route="a b"), dict(percent=101), dict(percent=True), dict(percent="5"), dict(steps=["done", "<i>"]),
                    dict(steps=["done"] * 13), dict(checks=[["pcr_form", "bank.example"]]), dict(checks=[["pcr_form"]]),
                    dict(after=[["bo_edit", "Example Operator"]]), dict(after="bo_edit"),
                    dict(request="xyz"), dict(since="yesterday")):
            with self.subTest(bad=bad):
                self.assertIsNone(rrs.clean(running(**bad)))
        for raw in (None, [], "x", {}):
            self.assertIsNone(rrs.clean(raw))

    def test_the_states_come_from_the_recorded_progress(self):
        def of(steps, done=False, failed=None, events=()):
            return rrs.from_progress(CO, stamp(NOW), SURFACE, {"steps": [("label", s) for s in steps], "percent": 23, "done": done,
                                                               "failed": failed}, events)
        self.assertEqual(of(["active", "pending"])["state"], "running")
        self.assertEqual(of(["failed", "pending"], failed="duplicate_in_production:name")["state"], "refused")  # nothing was sent
        self.assertEqual(of(["failed", "pending"], failed="duplicate_in_production:name")["code"], "duplicate_in_production")
        self.assertEqual(of(["done", "failed"], failed="create_not_verified")["state"], "stopped")
        self.assertEqual(of(["done", "done"], done=True)["state"], "done")
        run = of(["active"], events=[{"step": "pcr_signed_in", "outcome": "ok"}, {"step": "op_start", "outcome": "ok"},
                                     {"step": "pcr_dup_preform", "outcome": "ok_50"}, {"step": "pcr_form", "outcome": "Bad words!"}])
        self.assertEqual(run["checks"], [["pcr_signed_in", "ok"], ["pcr_dup_preform", "ok_50"], ["pcr_form", "unexpected_result"]])

    def test_an_open_status_without_news_is_silent_and_an_old_one_is_not_shown(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(rrs.load(folder, NOW))
            rrs.save(Path(folder), running(), stamp(NOW), NOW)
            self.assertNotIn(NONCE, (Path(folder) / rrs.RUN_FILE).read_text(encoding="utf-8"))
            self.assertFalse(rrs.load(folder, NOW + timedelta(minutes=2))["silent"])
            self.assertTrue(rrs.load(folder, NOW + timedelta(minutes=4))["silent"])
            self.assertIsNone(rrs.load(folder, NOW + timedelta(hours=3)))
            rrs.save(Path(folder), running(state="done", steps=["done"] * 5, percent=100), "", NOW)
            self.assertFalse(rrs.load(folder, NOW + timedelta(hours=3))["silent"])
            (Path(folder) / rrs.RUN_FILE).write_text("{broken", encoding="utf-8")
            self.assertIsNone(rrs.load(folder, NOW))

    def test_the_reporter_sends_the_later_of_the_answer_and_the_newest_run(self):
        runs = []
        reporter = rrs.Reporter(lambda: runs[-1] if runs else None)
        self.assertIsNone(reporter.current())
        self.assertFalse(reporter.is_open())
        reporter.checking(CO, NONCE, NOW)
        self.assertEqual(reporter.current()["state"], "checking")
        reporter.answered(CO, NONCE, "launched", NOW)
        self.assertEqual(reporter.current()["state"], "checking")  # until the run's own bar exists
        runs.append(running(request="", since=stamp(NOW + timedelta(seconds=50))))
        self.assertEqual((reporter.current()["state"], reporter.current()["request"]), ("running", NONCE))
        self.assertTrue(reporter.is_open())
        runs.append(running(request="", since=stamp(NOW + timedelta(seconds=50)), state="done"))
        self.assertFalse(reporter.is_open())
        reporter.answered("CO-0921", "b" * 32, "clone_stale", NOW + timedelta(minutes=30))
        self.assertEqual((reporter.current()["co"], reporter.current()["state"], reporter.current()["code"]), ("CO-0921", "refused", "clone_stale"))

        def boom():
            raise RuntimeError("no progress")
        self.assertIsNone(rrs.Reporter(boom).current())


class ChannelTests(unittest.TestCase):
    """PC process -> signed poll -> the VM's ingest program -> the VM state folder."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.vm, self.pc = Path(temp.name) / "vm", Path(temp.name) / "pc"
        self.vm.mkdir()
        self.pc.mkdir()
        (self.pc / "key").write_bytes(KEY)
        (self.pc / "push").write_text("x", encoding="utf-8")
        self.config = rs.PcConfig(OWNER, "192.0.2.1", "surface-push", str(self.pc / "push"), str(self.pc / "key"))
        self.reporter = rrs.Reporter()
        self.inbox = rs.Inbox(self.pc)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        rs._record_poll(self.vm, self.now)

    def ssh(self, argv, data):
        return 0, ingest.poll_remote_start(data, KEY, self.vm) + "\n"

    def click(self, co=CO, after=0):
        return rs.request_remote_start(self.vm, co, OWNER, self.now + timedelta(seconds=after), REV)[0]

    def tick(self, start, after=0):
        return rs.process(self.config, self.inbox, self.ssh, self.now + timedelta(seconds=after), start, self.pc, self.reporter)

    def shown(self, after=0):
        return rrs.load(self.vm, self.now + timedelta(seconds=after))

    def test_the_vm_reads_checking_while_the_pc_checks_and_then_the_refusal(self):
        during = []

        def refuse(co, operator, revision):
            during.append(self.shown())
            return "revision_changed"
        self.assertEqual(self.click(), "requested")
        self.assertEqual(self.tick(refuse), "revision_changed")
        self.assertEqual((during[0]["state"], during[0]["answers"]), ("checking", stamp(self.now)))
        self.assertEqual(self.tick(refuse, after=6), "idle")  # the next poll carries the answer
        self.assertEqual((self.shown()["state"], self.shown()["code"], self.shown()["answers"]), ("refused", "revision_changed", stamp(self.now)))
        self.assertEqual(len(during), 1)

    def test_a_refused_click_does_not_hold_its_co_back_but_a_started_one_does(self):
        self.click()
        self.tick(lambda *_a: "salesforce_unavailable")
        self.assertEqual(self.click(after=5), "too_soon")  # not answered on the VM yet
        self.tick(lambda *_a: self.fail("nothing to start"), after=6)
        self.assertEqual(self.click(after=10), "requested")
        self.tick(lambda *_a: "launched", after=12)
        self.tick(lambda *_a: self.fail("nothing to start"), after=18)
        self.assertEqual(self.click(after=20), "too_soon")
        words = [json.loads(line)["result"] for line in (self.vm / rs.REQUEST_LOG).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(words.count(rs.REFUSED_BY_PC), 1)

    def test_refused_clicks_still_count_for_the_hourly_cap(self):
        for index in range(rs.MAX_PER_HOUR):
            self.assertEqual(self.click(after=index * 20), "requested")
            self.tick(lambda *_a: "salesforce_unavailable", after=index * 20 + 2)
            self.tick(lambda *_a: "x", after=index * 20 + 8)
        self.assertEqual(self.click(after=100), "rate_limited")

    def test_a_status_for_another_request_is_not_the_answer_to_this_one(self):
        self.click()
        # "since" from this test's own clock: a refusal is shown for one hour, so a fixed time made this test fail an hour later.
        rs.receive_run(self.vm, running(request="b" * 32, state="refused", code="clone_stale", since=stamp(self.now)), self.now)
        self.assertEqual(self.shown()["answers"], "")
        self.assertEqual(self.click(after=5), "request_pending")
        rs.receive_run(self.vm, running(co="CO-1; x"), self.now)  # a damaged status changes nothing
        self.assertEqual(self.shown()["code"], "clone_stale")

    def test_a_status_only_poll_never_takes_a_request_and_an_old_poll_still_works(self):
        self.click()
        busy = rs.build_poll_bundle(KEY, datetime.now(timezone.utc), running(since=stamp(self.now)), status_only=True)
        self.assertEqual(ingest.poll_remote_start(busy, KEY, self.vm), "none")
        plain = rs.build_poll_bundle(KEY, datetime.now(timezone.utc))
        self.assertTrue(ingest.poll_remote_start(plain, KEY, self.vm).startswith("remote-start " + CO))

    def test_a_start_that_a_restart_cut_off_is_reported_once_and_never_repeated(self):
        # 2026-12-30 20:26:08: accepted, then the dashboard was restarted for a release before it answered.
        self.click()

        def killed(*_a):
            raise SystemExit
        with self.assertRaises(SystemExit):
            self.tick(killed)
        self.assertEqual(rs.pending_start(self.pc, self.now + timedelta(seconds=40)), (CO, self.inbox._load()[-1]["nonce"], self.now))
        self.assertIsNone(rs.pending_start(self.pc, self.now + timedelta(hours=2)))
        seen = []
        with patch.object(rs.threading, "Thread") as thread:
            rs.start_worker(self.config, self.pc, lambda *_a: self.fail("repeated"), self.ssh)
            loop = thread.call_args.kwargs["target"]
        with patch.object(rs.time, "sleep", side_effect=SystemExit), self.assertRaises(SystemExit):
            loop()
        seen.append(self.shown())
        self.assertEqual((seen[0]["state"], seen[0]["code"], seen[0]["answers"]), ("refused", "interrupted", stamp(self.now)))
        self.assertIsNone(rs.pending_start(self.pc, self.now + timedelta(seconds=60)))
        self.assertEqual(self.click(after=60), "requested")

    def test_an_answered_request_is_not_pending(self):
        self.assertIsNone(rs.pending_start(self.pc, self.now))
        self.click()
        self.tick(lambda *_a: "launched")
        self.assertIsNone(rs.pending_start(self.pc, self.now + timedelta(seconds=30)))

    def test_the_poll_is_faster_only_while_something_is_open(self):
        waits, answers = [], ["launched", "clone_stale"]

        def pause(seconds):  # the owner clicks after the first idle poll; the first start works, a later one is refused
            waits.append(seconds)
            if len(waits) == 1:
                self.click()
            if len(waits) == 3:
                raise SystemExit
        with patch.object(rs.threading, "Thread") as thread:
            rs.start_worker(self.config, self.pc, lambda *_a: answers.pop(0), self.ssh)
            loop = thread.call_args.kwargs["target"]
        with patch.object(rs.time, "sleep", side_effect=pause), self.assertRaises(SystemExit):
            loop()
        self.assertEqual(waits, [rs.POLL_SECONDS, rs.OPEN_POLL_SECONDS, rs.OPEN_POLL_SECONDS])


class PcStatusTests(unittest.TestCase):
    def test_the_newest_run_of_the_dashboard_is_reported_in_words(self):
        progress = {"steps": [("Signing in", "active"), ("Creating Example Bank", "pending")], "percent": 5, "current": "x", "done": False,
                    "failed": None}
        runs = {"CO-0812": {"since": "2026-12-30T10:00:00Z", "follow": None}, CO: {"since": stamp(NOW), "follow": None, "route": SURFACE}}
        with patch.object(dashboard, "PRODUCTION_RUNS", runs), \
                patch.object(dashboard, "_production_run_progress_steps", return_value=progress) as steps, \
                patch.object(dashboard.run_progress, "read_milestones", return_value=[{"step": "pcr_signed_in", "outcome": "ok"}]):
            run = dashboard._newest_run_status()
        steps.assert_called_once_with(CO)
        self.assertEqual((run["co"], run["route"], run["state"], run["checks"]), (CO, SURFACE, "running", [["pcr_signed_in", "ok"]]))
        self.assertNotIn("Example Bank", json.dumps(run))
        with patch.object(dashboard, "PRODUCTION_RUNS", {}):
            self.assertIsNone(dashboard._newest_run_status())

    def test_the_vm_has_the_labels_of_every_route(self):
        for route, labels in ((None, create_ui.PROGRESS_STEPS), ("case_2_new_ce_only", create_ui.PROGRESS_STEPS),
                              ("case_3_combined_baseline", case3_followup.PROGRESS_STEPS), (SURFACE, case3_followup.SURFACE_NEW_PROGRESS_STEPS),
                              (production_approval.SURFACE_RENEWAL_ROUTE, surface_renewal_followup.PROGRESS_STEPS)):
            self.assertEqual(dashboard._remote_run_labels(route or ""), labels)

    def test_the_release_script_waits_while_a_click_is_being_answered(self):
        script = (REPO / "tools" / "pc_release.ps1").read_text(encoding="utf-8")
        ready = script[script.index("function Assert-Ready"):script.index("function Save-Data")]
        self.assertIn("if (Test-StartPending) { throw", ready)
        stop = script[script.index("function Stop-Dashboard"):script.index("function Wait-Dashboard")]
        self.assertLess(stop.index("(Test-StartPending)"), stop.index("Stop-Process"))


class VmPageTests(snap.SnapshotDashboardCase):
    """What the owner reads on https://<vm>:8443 after the click."""

    CO = "CO-0001"

    def setUp(self):
        super().setUp()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        rs._record_poll(self.state, self.now)
        env = vm_env(SURFACE_ONBOARDING_REMOTE_START="1", SURFACE_ONBOARDING_REMOTE_START_OWNER=OWNER,
                     SURFACE_ONBOARDING_STATE_DIR=str(self.state))
        env.start()
        self.addCleanup(env.stop)

    def page(self, path="/co/CO-0001?env=prod"):
        return self.request("GET", path, {dashboard.PROXY_IDENTITY_HEADER: OWNER})[2]

    def click(self):
        return self.post(PATH, OWNER, reference=self.CO)

    def pc_says(self, minutes_ago=0, **over):
        nonce = (rs._read_request(self.state) or {"nonce": ""})["nonce"]
        run = running(**{"co": self.CO, "request": nonce, "route": "case_2_new_ce_only", "since": stamp(self.now), **over})
        rs.receive_run(self.state, run, self.now - timedelta(minutes=minutes_ago))

    def test_from_the_click_to_the_result_on_one_page_without_the_pc_address(self):
        self.assertIn(PATH, self.page())
        self.assertEqual(self.click()[0], 303)
        waiting = self.page()
        self.assertIn("Onboarding requested at", waiting)
        rs.deliver(self.state, self.now)
        self.pc_says(state="checking", steps=[])
        checking = self.page()
        self.assertIn("Checking the CO before BackOffice opens", checking)
        self.pc_says()
        sign_in = self.page()
        self.assertIn("role='progressbar'", sign_in)
        self.assertIn("sign in there with SSO and MFA", sign_in)
        self.pc_says(checks=[["pcr_signed_in", "ok"], ["pcr_dup_preform", "ok_3"]])
        working = self.page()
        self.assertIn("3 searches, no match", working)
        self.assertNotIn("sign in there with SSO and MFA", working)
        for html in (waiting, checking, sign_in, working):
            self.assertIn("http-equiv='refresh'", html)
            self.assertNotIn(PATH, html)  # no second button while it works
            self.assertNotIn("127.0.0.1", html)
        self.pc_says(state="done", steps=["done"] * 5, percent=100)
        done = self.page()
        self.assertIn("100%", done)
        self.assertNotIn("http-equiv='refresh'", done)
        self.assertNotIn(PATH, done)  # the records copy can be an hour late: the live result closes the button already
        self.assertEqual(self.click()[0], 409)

    def test_a_refusal_is_shown_with_its_reason_and_the_button_is_back(self):
        with patch.object(dashboard, "production_now", return_value=self.now - timedelta(minutes=1)):
            self.click()
        rs.deliver(self.state, self.now)
        self.pc_says(state="refused", code="revision_changed", steps=[])
        page = self.page()
        self.assertIn("The CO was changed in Salesforce after this page read it", page)
        self.assertIn("Nothing was created", page)
        self.assertIn("<code>revision_changed</code>", page)
        self.assertIn(PATH, page)
        self.assertEqual(self.click()[0], 303)  # no 15-minute wait after a refusal
        again = self.page()
        self.assertIn("Onboarding requested at", again)  # the old refusal is not shown as the answer to the new click
        self.assertNotIn("revision_changed", again)

    def test_every_answer_code_has_plain_words(self):
        for code, text in dashboard.REMOTE_RUN_ANSWER_TEXT.items():
            self.assertRegex(code, r"^[a-z_]+$")
            self.assertNotRegex(text, r"[<>]|127\.0\.0\.1")
        self.pc_says(state="refused", code="clone_stale", steps=[], request="")
        self.assertIn(dashboard.escape(create_ui.gate_text("clone_stale")), self.page())

    def test_a_stopped_or_silent_run_never_offers_the_button_again(self):
        self.pc_says(state="stopped", code="create_not_verified", steps=["done", "done", "failed", "pending", "pending"], percent=41)
        page = self.page()
        self.assertIn("Check the tenant in BackOffice first", page)
        self.assertNotIn(PATH, page)
        self.pc_says(minutes_ago=5)
        page = self.page()
        self.assertIn("No news from the onboarding PC since", page)
        self.assertNotIn("http-equiv='refresh'", page)
        self.assertNotIn(PATH, page)

    def test_another_co_cannot_start_while_one_is_working(self):
        self.pc_says(co="CO-0002", request="")
        page = self.page()
        self.assertIn("<code>onboarding_working</code>", page)
        self.assertNotIn(PATH, page)
        self.assertNotIn("role='progressbar'", page)  # the bar belongs to the CO that is running
        status, _headers, body = self.click()
        self.assertEqual(status, 409)
        self.assertIn("only one can run at a time", body)

    def test_a_switched_off_vm_shows_no_status(self):
        self.pc_says()
        with patch.object(dashboard, "vm_remote_start_enabled", return_value=False):
            self.assertNotIn("role='progressbar'", self.page())


if __name__ == "__main__":
    unittest.main()
