"""Twice-daily production clone (Ishay Cohen, Slack 2026-12-09; from Thu 2026-12-10).

The Surface production clones (EU and US) load at 03:00 and 15:00 Israel time (Asia/Jerusalem: 01:00 / 13:00 UTC in winter,
00:00 / 12:00 UTC in summer). After the 15:00 load EU data is as of 14:00 and US data as of 12:00 Israel time; each clone is
unavailable for about 5 min between 15:00 and 15:15. The dashboard auto-refresh:

* catches up after BOTH loads, computed in Israel time (so the daylight-saving switch days are right);
* makes no collect attempt between 15:00 and 15:15 Israel time, and a failure inside that window is "window", not "failed";
* knows the expected data time per region and says it on the strip;
* changes no gate (6 h query age, 36 h data age, the create gate's 6 h).

Hermetic: fake clock and fake collector; nothing here touches Redash, Salesforce or the VM.
"""

import unittest
from datetime import datetime, timedelta, timezone
from threading import Event
from unittest import mock

import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import production_create, production_views
from tools import clone_autorefresh as auto


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


GOOD = {"result": "inventory_collected", "refreshed": True, "refresh_failed": False}


class Failure(Exception):
    def __init__(self, reason):
        super().__init__("detail that must never be kept")
        self.reason = reason


class LoadScheduleTests(unittest.TestCase):
    def test_the_zone_is_israel(self):
        self.assertIsNotNone(auto.ISRAEL)
        self.assertEqual(str(auto.ISRAEL), "Asia/Jerusalem")

    def test_load_starts_in_utc_follow_israel_daylight_saving(self):
        # (day, 03:00 load in UTC, 15:00 load in UTC); Israel summer time 2026: Fri 27 March to Sun 25 October
        table = [((2026, 3, 26), 1, 13), ((2026, 3, 27), 0, 12), ((2026, 3, 28), 0, 12), ((2026, 7, 15), 0, 12),
                 ((2026, 10, 24), 0, 12), ((2026, 10, 25), 1, 13), ((2026, 10, 26), 1, 13), ((2026, 12, 10), 1, 13)]
        for day, morning, afternoon in table:
            with self.subTest(day=day):
                self.assertEqual(auto.last_load(utc(*day, morning, 30)), utc(*day, morning))
                self.assertEqual(auto.last_load(utc(*day, afternoon, 30)), utc(*day, afternoon))
                self.assertEqual(auto.last_load(utc(*day, afternoon) - timedelta(seconds=1)), utc(*day, morning))

    def test_just_before_the_morning_load_the_last_one_is_yesterday_afternoon(self):
        self.assertEqual(auto.last_load(utc(2026, 12, 10, 0, 59)), utc(2026, 12, 9, 13))
        self.assertEqual(auto.last_load(utc(2026, 3, 27, 0, 0) - timedelta(seconds=1)), utc(2026, 3, 26, 13))  # DST night


class QuietWindowTests(unittest.TestCase):
    def test_window_edges_in_winter(self):
        self.assertFalse(auto.in_quiet_window(utc(2026, 12, 10, 12, 59, 59)))
        self.assertTrue(auto.in_quiet_window(utc(2026, 12, 10, 13, 0)))
        self.assertTrue(auto.in_quiet_window(utc(2026, 12, 10, 13, 14, 59)))
        self.assertFalse(auto.in_quiet_window(utc(2026, 12, 10, 13, 15)))

    def test_window_in_summer_and_on_the_switch_days(self):
        self.assertTrue(auto.in_quiet_window(utc(2026, 7, 15, 12, 5)))
        self.assertFalse(auto.in_quiet_window(utc(2026, 7, 15, 13, 5)))   # the winter time is not a window in summer
        self.assertTrue(auto.in_quiet_window(utc(2026, 3, 27, 12, 10)))   # summer time from 27 March
        self.assertTrue(auto.in_quiet_window(utc(2026, 10, 25, 13, 10)))  # winter time from 25 October
        self.assertFalse(auto.in_quiet_window(utc(2026, 10, 25, 12, 10)))

    def test_the_morning_load_is_not_a_window(self):
        self.assertFalse(auto.in_quiet_window(utc(2026, 12, 10, 1, 5)))


class WaitingForLoadTests(unittest.TestCase):
    @staticmethod
    def age(now, newest):
        return int((now - newest).total_seconds())

    def test_catch_up_after_the_afternoon_load_in_winter(self):
        morning_data = utc(2026, 12, 10, 0, 2)      # newest change of the 03:00 load
        afternoon_data = utc(2026, 12, 10, 11, 58)  # newest change of the 15:00 load (EU as of 14:00 Israel)
        self.assertFalse(auto.waiting_for_load(utc(2026, 12, 10, 13, 10), self.age(utc(2026, 12, 10, 13, 10), morning_data)))
        at = utc(2026, 12, 10, 13, 15)
        self.assertTrue(auto.waiting_for_load(at, self.age(at, morning_data)))
        self.assertFalse(auto.waiting_for_load(at, self.age(at, afternoon_data)))

    def test_catch_up_after_the_morning_load_in_winter(self):
        at = utc(2026, 12, 10, 1, 20)
        self.assertTrue(auto.waiting_for_load(at, self.age(at, utc(2026, 12, 9, 11, 58))))  # yesterday afternoon's data
        self.assertFalse(auto.waiting_for_load(at, self.age(at, utc(2026, 12, 10, 0, 2))))

    def test_us_afternoon_data_as_of_12_israel_counts_as_in(self):
        at = utc(2026, 12, 10, 13, 20)
        self.assertFalse(auto.waiting_for_load(at, self.age(at, utc(2026, 12, 10, 9, 59))))  # US: 12:00 Israel = 10:00 UTC

    def test_summer_times(self):
        at = utc(2026, 7, 15, 12, 20)
        self.assertTrue(auto.waiting_for_load(at, self.age(at, utc(2026, 7, 14, 23, 0))))
        self.assertFalse(auto.waiting_for_load(at, self.age(at, utc(2026, 7, 15, 10, 59))))
        early = utc(2026, 7, 15, 12, 5)  # summer: the 15:00 load started at 12:00 UTC, catch-up from 12:15
        self.assertFalse(auto.waiting_for_load(early, self.age(early, utc(2026, 7, 14, 23, 0))))

    def test_daylight_saving_start_night(self):
        # 27 March: the 03:00 load is the first in summer time (00:00 UTC); the one before was 13:00 UTC the day before
        at = utc(2026, 3, 27, 0, 20)
        self.assertTrue(auto.waiting_for_load(at, self.age(at, utc(2026, 3, 26, 12, 0))))
        self.assertFalse(auto.waiting_for_load(utc(2026, 3, 27, 0, 10), self.age(at, utc(2026, 3, 26, 12, 0))))

    def test_daylight_saving_end_night(self):
        # 25 October 00:20 UTC is 02:20 Israel winter time: the 03:00 load (01:00 UTC) has not started yet
        at = utc(2026, 10, 25, 0, 20)
        self.assertFalse(auto.waiting_for_load(at, self.age(at, utc(2026, 10, 24, 9, 59))))  # yesterday 15:00 load is in
        at = utc(2026, 10, 25, 1, 20)
        self.assertTrue(auto.waiting_for_load(at, self.age(at, utc(2026, 10, 24, 9, 59))))
        self.assertFalse(auto.waiting_for_load(at, self.age(at, utc(2026, 10, 24, 23, 0))))

    def test_no_catch_up_in_the_first_15_min_of_a_load(self):
        stale = utc(2026, 12, 9, 0, 0)
        for minutes in range(15):
            at = utc(2026, 12, 10, 13, minutes)
            self.assertFalse(auto.waiting_for_load(at, self.age(at, stale)), minutes)

    def test_unknown_data_age_is_no_reason(self):
        for unknown in (None, -1, True, "x", 1.5):
            self.assertFalse(auto.waiting_for_load(utc(2026, 12, 10, 13, 20), unknown), unknown)


class ExpectedDataTests(unittest.TestCase):
    def test_after_the_afternoon_load(self):
        self.assertEqual(auto.expected_data_as_of(utc(2026, 12, 10, 13, 20), "EU"), utc(2026, 12, 10, 12))
        self.assertEqual(auto.expected_data_as_of(utc(2026, 12, 10, 13, 20), "US"), utc(2026, 12, 10, 10))
        self.assertEqual(auto.expected_data_as_of(utc(2026, 7, 15, 12, 20), "EU"), utc(2026, 7, 15, 11))
        self.assertEqual(auto.expected_data_as_of(utc(2026, 7, 15, 12, 20), "US"), utc(2026, 7, 15, 9))

    def test_after_the_morning_load(self):
        self.assertEqual(auto.expected_data_as_of(utc(2026, 12, 10, 1, 20), "EU"), utc(2026, 12, 10, 0))
        self.assertIsNone(auto.expected_data_as_of(utc(2026, 12, 10, 1, 20), "US"))  # not known: never guessed
        self.assertIsNone(auto.expected_data_as_of(utc(2026, 12, 10, 13, 20), "IL"))

    def test_strip_words(self):
        self.assertEqual(auto.catchup_note(utc(2026, 12, 10, 13, 20), "EU"),
                         "The 15:00 Israel clone load (13:00 UTC) is not in this data yet; EU data is expected as of about "
                         "14:00 Israel (12:00 UTC)")
        self.assertEqual(auto.catchup_note(utc(2026, 12, 10, 13, 20), "US"),
                         "The 15:00 Israel US clone load (13:00 UTC) is not in this data yet; US data is expected as of about "
                         "12:00 Israel (10:00 UTC)")
        self.assertEqual(auto.catchup_note(utc(2026, 12, 10, 1, 20), "US"),
                         "The 03:00 Israel US clone load (01:00 UTC) is not in this data yet")
        self.assertEqual(auto.window_note(utc(2026, 12, 10, 13, 5)),
                         "Redash reloads the clone between 15:00 and 15:15 Israel time (13:00-13:15 UTC today); it is "
                         "unavailable for about 5 min of it")
        self.assertIn("(12:00-12:15 UTC today)", auto.window_note(utc(2026, 7, 15, 12, 5)))
        self.assertEqual(auto.window_note(utc(2026, 12, 10, 13, 15)), "")


class TickTests(unittest.TestCase):
    def setUp(self):
        auto.reset()
        self.addCleanup(auto.reset)
        self.calls = 0

    def collect(self, outcome=GOOD):
        def run():
            self.calls += 1
            if isinstance(outcome, Exception):
                raise outcome
            return dict(outcome)
        return run

    def test_no_attempt_inside_the_window_even_forced(self):
        for at in (utc(2026, 12, 10, 13, 0), utc(2026, 12, 10, 13, 14, 59)):
            self.assertEqual(auto.tick(at, age_seconds=lambda: None, collect_once=self.collect(), force=True), "skipped_window")
            self.assertEqual(auto.tick(at, age_seconds=lambda: None, collect_once=self.collect()), "skipped_window")
        self.assertEqual(self.calls, 0)
        self.assertEqual(auto.status()["state"], "never")
        self.assertEqual(auto.tick(utc(2026, 12, 10, 13, 15), age_seconds=lambda: None, collect_once=self.collect()),
                         "refreshed")
        self.assertEqual(self.calls, 1)

    def test_the_us_clone_also_waits(self):
        self.assertEqual(auto.tick(utc(2026, 12, 10, 13, 5), age_seconds=lambda: None, collect_once=self.collect(),
                                   refresher=auto.US), "skipped_window")
        self.assertEqual(self.calls, 0)

    def test_a_failure_that_ends_inside_the_window_is_expected(self):
        start, end = utc(2026, 12, 10, 12, 59, 30), utc(2026, 12, 10, 13, 0, 30)
        result = auto.tick(start, age_seconds=lambda: None, collect_once=self.collect(Failure("redash_unreachable")),
                           clock=lambda: end)
        self.assertEqual(result, "window_failed")
        self.assertEqual(auto.status(), {"state": "window", "at": "2026-12-10T12:59:30Z", "reason": "redash_unreachable"})
        words = auto.describe()
        self.assertIn("met the clone reload (15:00-15:15 Israel time, redash_unreachable)", words)
        self.assertIn("expected, not a failure", words)
        self.assertNotIn("failed", words)
        self.assertNotIn("detail", words)
        # the backoff still applies after the window; the next pass after 15:15 collects
        self.assertEqual(auto.tick(utc(2026, 12, 10, 13, 15), age_seconds=lambda: None, collect_once=self.collect()),
                         "refreshed")

    def test_a_failure_outside_the_window_is_still_a_failure(self):
        at = utc(2026, 12, 10, 12, 30)
        result = auto.tick(at, age_seconds=lambda: None, collect_once=self.collect(Failure("redash_unreachable")),
                           clock=lambda: at + timedelta(minutes=1))
        self.assertEqual(result, "failed")
        self.assertIn("auto-refresh failed at 12:30 UTC", auto.describe())

    def test_an_unreadable_end_clock_judges_by_the_start(self):
        def broken():
            raise OSError("clock")
        result = auto.tick(utc(2026, 12, 10, 12, 30), age_seconds=lambda: None,
                           collect_once=self.collect(Failure("redash_unreachable")), clock=broken)
        self.assertEqual(result, "failed")

    def test_catch_up_runs_after_the_afternoon_load(self):
        morning = utc(2026, 12, 10, 0, 2)

        def tick(at):
            return auto.tick(at, age_seconds=lambda: 20 * 60, collect_once=self.collect(),
                             data_age_seconds=lambda: int((at - morning).total_seconds()))
        self.assertEqual(tick(utc(2026, 12, 10, 12, 50)), "skipped_fresh")  # before the load: 45-min rule
        self.assertEqual(tick(utc(2026, 12, 10, 13, 10)), "skipped_window")
        self.assertEqual(tick(utc(2026, 12, 10, 13, 15)), "refreshed")      # catch-up: the 45-min rule would skip
        self.assertEqual(tick(utc(2026, 12, 10, 13, 20)), "skipped_fresh")
        self.assertEqual(tick(utc(2026, 12, 10, 13, 30)), "refreshed")
        self.assertEqual(self.calls, 2)


class RunLoopTests(unittest.TestCase):
    def setUp(self):
        auto.reset()
        self.addCleanup(auto.reset)

    def test_a_start_inside_the_window_collects_right_after_it(self):
        times = [utc(2026, 12, 10, 13, 5), utc(2026, 12, 10, 13, 10), utc(2026, 12, 10, 13, 15)]
        stop, calls = Event(), []

        def clock():
            if len(times) > 1:
                return times.pop(0)
            stop.set()
            return times[0]

        def collect():
            calls.append(1)
            return dict(GOOD)
        # the clone looks fresh: only the kept forced pass collects at 13:15
        auto.run_loop(stop, clock=clock, age_seconds=lambda: 60, collect_once=collect, wait_seconds=0,
                      data_age_seconds=lambda: 60)
        self.assertEqual(calls, [1])

    def test_outside_the_window_the_force_is_used_once(self):
        times = [utc(2026, 12, 10, 12, 0), utc(2026, 12, 10, 12, 1), utc(2026, 12, 10, 12, 2)]
        stop, calls = Event(), []

        def clock():
            if len(times) > 1:
                return times.pop(0)
            stop.set()
            return times[0]
        auto.run_loop(stop, clock=clock, age_seconds=lambda: 60, collect_once=lambda: calls.append(1) or dict(GOOD),
                      wait_seconds=0, data_age_seconds=lambda: 60)
        self.assertEqual(calls, [1])


class WithoutZoneTests(unittest.TestCase):
    """No Israel zone data: no catch-up and no window skip, only the 45-min rule (fail closed: gates are unchanged)."""

    def setUp(self):
        auto.reset()
        self.addCleanup(auto.reset)
        patcher = mock.patch.object(auto, "ISRAEL", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_everything_schedule_based_is_off(self):
        at = utc(2026, 12, 10, 13, 5)
        self.assertIsNone(auto.last_load(at))
        self.assertFalse(auto.in_quiet_window(at))
        self.assertFalse(auto.waiting_for_load(utc(2026, 12, 10, 13, 20), 10 ** 6))
        self.assertIsNone(auto.expected_data_as_of(at, "EU"))
        self.assertEqual(auto.catchup_note(at, "EU"), "")
        self.assertEqual(auto.window_note(at), "")

    def test_the_45_min_rule_still_collects(self):
        calls = []
        at = utc(2026, 12, 10, 13, 5)
        self.assertEqual(auto.tick(at, age_seconds=lambda: None, collect_once=lambda: calls.append(1) or dict(GOOD)),
                         "refreshed")
        self.assertEqual(auto.tick(at + timedelta(minutes=1), age_seconds=lambda: 60,
                                   collect_once=lambda: calls.append(1) or dict(GOOD), data_age_seconds=lambda: 10 ** 6),
                         "skipped_fresh")
        self.assertEqual(calls, [1])


class StripTests(unittest.TestCase):
    INFO = {"state": "fresh", "age_seconds": 600, "limit_seconds": 21600, "reason": ""}

    def notes(self, at, newest, region="EU", vm=False, state="fresh"):
        clock = type("Clock", (datetime,), {"now": classmethod(lambda cls, tz=None: at if tz is None else at.astimezone(tz))})
        info = {**self.INFO, "state": state, "data_age_seconds": int((at - newest).total_seconds())}
        with mock.patch.object(dashboard, "datetime", clock), mock.patch.object(dashboard, "vm_mode", return_value=vm), \
                mock.patch.object(auto, "enabled", return_value=True):
            return dashboard._clone_load_notes(info, region)

    def test_window_note_on_the_eu_strip_only(self):
        at = utc(2026, 12, 10, 13, 5)
        html = self.notes(at, utc(2026, 12, 10, 0, 2))
        self.assertIn("Redash reloads the clone between 15:00 and 15:15 Israel time (13:00-13:15 UTC today); it is "
                      "unavailable for about 5 min of it; no auto-refresh is tried until 15:15.", html)
        self.assertNotIn("not in this data yet", html)  # catch-up starts at 15:15
        self.assertEqual(self.notes(at, utc(2026, 12, 10, 0, 2), region="US"), "")
        self.assertNotIn("no auto-refresh", self.notes(at, utc(2026, 12, 10, 0, 2), vm=True))

    def test_us_catch_up_note(self):
        html = self.notes(utc(2026, 12, 10, 13, 20), utc(2026, 12, 10, 0, 0), region="US")
        self.assertIn("The 15:00 Israel US clone load (13:00 UTC) is not in this data yet; US data is expected as of about "
                      "12:00 Israel (10:00 UTC); the dashboard reads Redash every 15 min until it arrives.", html)

    def test_no_catch_up_note_on_an_unusable_clone(self):
        self.assertEqual(self.notes(utc(2026, 12, 10, 13, 20), utc(2026, 12, 10, 0, 0), state="unusable"), "")


class GatesUnchangedTests(unittest.TestCase):
    def test_every_gate_keeps_its_value(self):
        self.assertEqual(production_views.DATA_LIMIT_SECONDS, 36 * 3600)
        self.assertEqual(production_views.CLONE_LIMIT_SECONDS, 6 * 3600)
        self.assertEqual(production_create.CLONE_MAX_AGE, timedelta(hours=6))


if __name__ == "__main__":
    unittest.main()
