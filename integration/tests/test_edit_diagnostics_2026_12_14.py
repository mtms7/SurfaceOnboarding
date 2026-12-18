"""Owner request 2026-12-14 (CO-0895): the post-create Edit Account (operator + Maximum scan Duration) has stopped on every live
run (CO-0841, CO-0844, CO-0843, CO-0839, CO-0895) and its record never said why. A stop now records the action it was on, the
exception's class name, a counts-only picture of the dialog and whether Cancel closed it. Never a label, value or page text.

Hermetic: fake pages only; nothing reaches BackOffice.
"""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace
from unittest import mock

from integration.onboarding import production_create_live as live
from integration.onboarding import production_dry_run
import tools.attended_ce_only_playwright as runner

ACCOUNT_ID = "6aeceab7dd5a84118e8a2961"
INTENDED = {"tenant_name": "Seguros Example SA de CV", "primary_domain": "example.mx"}
SECRETISH = "Seguros Example SA de CV"  # page text that must never reach the record


class Located:
    def __init__(self, n, *, visible=True, click_error=None, attr=None, on_click=None):
        self.n, self.visible, self.click_error, self.attr, self.on_click = n, visible, click_error, attr, on_click

    def count(self):
        return self.n

    @property
    def first(self):
        return self

    def nth(self, _index):
        return self

    def is_visible(self):
        return self.visible

    def is_enabled(self):
        return True

    def get_attribute(self, _name):
        return self.attr

    def click(self, timeout=None):
        if self.on_click:
            self.on_click()
        if self.click_error:
            raise self.click_error


class EditPage:
    """The Edit dialog of CO-0895 as the run saw it: the form opens, the operator list stays open, and the
    "Advanced options" click times out behind it."""

    def __init__(self, listboxes=1, advanced_error=TimeoutError("Timeout 5000ms exceeded. " + SECRETISH)):
        self.listboxes, self.advanced_error = listboxes, advanced_error
        self.keyboard = SimpleNamespace(press=lambda _key: None)

    def wait_for_timeout(self, _ms):
        pass

    def locator(self, selector):
        if selector == runner.OPERATOR_ACCOUNT_INPUT_SELECTOR:
            return Located(1, attr="true")
        return Located(0)

    def get_by_role(self, role, name=None, exact=False):
        return Located({"dialog": 1, "listbox": self.listboxes, "option": 0,
                        "button": 1}.get(role, 0))

    def get_by_text(self, text, exact=False):
        if text == production_dry_run.ADVANCED_BUTTON_TEXT:
            return Located(1, visible=False, click_error=self.advanced_error)
        if text == runner.PCR_EDIT_TITLE_PATTERN:
            return Located(1)
        return Located(0)


def run_edit(page, *, cancel_closes=False, hours=90, pick=(None, "edit_operator_not_found"), pick_diag=None):
    diag: dict[str, str] = {}

    def fake_pick(_page, _operator, d):
        d.update(pick_diag or {"option_items": "0", "option_items_all": "0", "candidate_labels": "0"})
        return pick

    with mock.patch.object(runner, "_pdr_reader", return_value=SimpleNamespace(readback=lambda _n: {})), \
            mock.patch("integration.onboarding.production_case3_edit.before_edit", return_value="ok"), \
            mock.patch.object(runner, "_open_row_action"), \
            mock.patch.object(runner, "_pcr_pick_operator", side_effect=fake_pick), \
            mock.patch.object(runner, "_pdr_advanced_text", return_value=None), \
            mock.patch.object(runner, "_spycloud_cancel", return_value=cancel_closes):
        result = runner._pcr_case3_edit(page, SimpleNamespace(), INTENDED, {}, ACCOUNT_ID, "Ana Perez Operator",
                                        lambda _r: None, diag, hours)
    return result, diag


class StopDiagnosticsTests(unittest.TestCase):
    def test_co_0906_an_open_row_stop_names_the_click_and_the_counts(self):
        # Owner request 2026-12-18: CO-0906 stopped at open_row with only "TimeoutError"; the click word and counts are kept.
        error = TimeoutError("Timeout 15000ms exceeded. " + SECRETISH)
        error.row_action_stage = "menu"
        error.row_action_counts = {"rows": 2, "matching_rows": 1, "menu_buttons": 0, "name": SECRETISH}
        diag: dict[str, str] = {}
        with mock.patch.object(runner, "_pdr_reader", return_value=SimpleNamespace(readback=lambda _n: {})), \
                mock.patch("integration.onboarding.production_case3_edit.before_edit", return_value="ok"), \
                mock.patch.object(runner, "_open_row_action", side_effect=error), \
                mock.patch.object(runner, "_spycloud_cancel", return_value=False):
            result = runner._pcr_case3_edit(EditPage(), SimpleNamespace(), INTENDED, {}, ACCOUNT_ID, "Ana Perez Operator",
                                            lambda _r: None, diag, 24)
        self.assertEqual(result, "edit_form_unavailable_form_left_open")
        self.assertEqual((diag["stop_stage"], diag["stop_error"], diag["stop_row_click"]), ("open_row", "TimeoutError", "menu"))
        self.assertEqual((diag["stop_rows"], diag["stop_matching_rows"], diag["stop_menu_buttons"]), ("2", "1", "0"))
        self.assertNotIn(SECRETISH, json.dumps(diag))

    def test_an_odd_click_word_or_count_is_not_kept(self):
        error = TimeoutError("x")
        error.row_action_stage = SECRETISH
        error.row_action_counts = {"rows": "2"}
        diag: dict[str, str] = {}
        with mock.patch.object(runner, "_pdr_reader", return_value=SimpleNamespace(readback=lambda _n: {})), \
                mock.patch("integration.onboarding.production_case3_edit.before_edit", return_value="ok"), \
                mock.patch.object(runner, "_open_row_action", side_effect=error), \
                mock.patch.object(runner, "_spycloud_cancel", return_value=True):
            runner._pcr_case3_edit(EditPage(), SimpleNamespace(), INTENDED, {}, ACCOUNT_ID, None, lambda _r: None, diag, 24)
        self.assertNotIn("stop_row_click", diag)
        self.assertNotIn("stop_rows", diag)

    def test_co_0895_the_stop_names_the_advanced_click_and_the_open_list(self):
        result, diag = run_edit(EditPage())
        self.assertEqual(result, "edit_scan_control_absent_form_left_open")
        self.assertEqual(diag["stop_stage"], "advanced_click_1")
        self.assertEqual(diag["stop_error"], "TimeoutError")
        self.assertEqual(diag["stop_listboxes"], "1")
        self.assertEqual(diag["stop_operator_expanded"], "true")
        self.assertEqual(diag["stop_advanced_buttons"], "1")
        self.assertEqual(diag["stop_advanced_visible"], "false")
        self.assertEqual(diag["stop_cancel_buttons"], "1")
        self.assertEqual(diag["stop_edit_titles"], "1")
        self.assertEqual(diag["cancel"], "not_proven")
        self.assertEqual(diag["operator"], "unmatched")

    def test_a_closed_form_says_so(self):
        result, diag = run_edit(EditPage(), cancel_closes=True)
        self.assertEqual(result, "edit_scan_control_absent")
        self.assertEqual(diag["cancel"], "closed")

    def test_no_control_without_an_exception_names_the_lookup_and_no_error(self):
        page = EditPage(advanced_error=None)
        result, diag = run_edit(page)
        self.assertEqual(result, "edit_scan_control_absent_form_left_open")
        self.assertEqual(diag["stop_stage"], "scan_lookup_after_1")
        self.assertNotIn("stop_error", diag)

    def test_only_counts_and_fixed_words_never_page_text(self):
        _result, diag = run_edit(EditPage())
        text = json.dumps(diag)
        self.assertNotIn(SECRETISH, text)
        self.assertNotIn("Timeout 5000ms", text)
        for key, value in diag.items():
            self.assertRegex(key, r"^[a-z_0-9]{1,40}$")
            self.assertRegex(value, r"^([0-9]{1,2}|\?|true|false|none|[a-z_0-9]{1,40}|[A-Za-z_][A-Za-z0-9_]{0,40})$", key)

    def test_an_unreadable_page_gives_question_marks_not_a_crash(self):
        class Broken:
            def __getattr__(self, _name):
                raise RuntimeError("gone")
        snap = runner._pcr_edit_snapshot(Broken())
        self.assertTrue(snap)
        self.assertEqual(set(snap.values()), {"?"})

    def test_error_word_is_the_class_name_only(self):
        self.assertEqual(runner._pcr_error_word(TimeoutError("x " + SECRETISH)), "TimeoutError")
        weird = type("Bad Name!", (Exception,), {})
        self.assertEqual(runner._pcr_error_word(weird()), "Error")


class OperatorPickDiagnosticsTests(unittest.TestCase):
    """The operator pick now says how many options showed at all (before the "operator" filter) and whether its list closed."""

    class PickPage:
        def __init__(self, option_texts, title_count=1, blur_closes=False, title_closes=True):
            """``blur_closes`` / ``title_closes``: whether a blur of the search input / a title click closes the list
            (``aria-expanded`` then reads "false"); no blur support at all when ``blur_closes`` is None."""
            self.option_texts, self.title_count = option_texts, title_count
            self.blur_closes, self.title_closes = blur_closes, title_closes
            self.closed, self.blurs = False, 0
            self.keyboard = SimpleNamespace(press=lambda _k: None)

        def wait_for_timeout(self, _ms):
            pass

        def locator(self, selector):
            page = self

            class Control(Located):
                def fill(self, _text, timeout=None):
                    page.closed = False  # typing opens the list again

                def get_attribute(self, name):
                    return ("false" if page.closed else "true") if name == "aria-expanded" else None

                def evaluate(self, script):
                    if page.blur_closes is None:
                        raise AttributeError("no blur")
                    assert script == "el => el.blur()"
                    page.blurs += 1
                    if page.blur_closes:
                        page.closed = True
            return Control(1) if selector == runner.OPERATOR_ACCOUNT_INPUT_SELECTOR else Located(0)

        def get_by_role(self, role, name=None, exact=False):
            if role == "option":
                return SimpleNamespace(all_inner_texts=lambda: list(self.option_texts), count=lambda: len(self.option_texts))
            if role == "listbox":
                return Located(0 if self.closed else 1)
            return Located(0)

        def get_by_text(self, text, exact=False):
            if text is runner.PCR_EDIT_TITLE_PATTERN:
                return Located(self.title_count,
                               on_click=lambda: setattr(self, "closed", self.closed or self.title_closes))
            return Located(0)

    def pick(self, page):
        diag: dict[str, str] = {}
        with mock.patch.object(runner, "_verify_operator_account_empty", return_value=None), \
                mock.patch.object(runner, "PCR_EDIT_OPTION_POLLS", 1):
            out = runner._pcr_pick_operator(page, "Ana Perez Operator", diag)
        return out, diag

    def test_co_0895_no_operator_account_the_blur_closes_the_list(self):
        # Owner 2026-12-14: the Technical Advisor has no BackOffice operator account, so no option matched (correct); the
        # list then stayed open and covered "Advanced options". A blur closes it; no title click is needed.
        page = self.PickPage(["Mexico", "Spain", "Peru"], blur_closes=True)
        out, diag = self.pick(page)
        self.assertEqual(out, (None, "edit_operator_not_found"))
        self.assertEqual(diag["option_items"], "0")
        self.assertEqual(diag["option_items_all"], "3")
        self.assertEqual((diag["menu_close"], diag["menu_after_close"]), ("blurred", "false"))
        self.assertEqual(diag["listboxes_after_close"], "0")
        self.assertEqual(page.blurs, 1)
        self.assertNotIn("Mexico", json.dumps(diag))

    def test_the_title_matched_in_any_case_closes_it_when_the_blur_does_not(self):
        out, diag = self.pick(self.PickPage([], blur_closes=False))
        self.assertEqual(out, (None, "edit_operator_not_found"))
        self.assertEqual((diag["menu_close"], diag["menu_after_close"]), ("blurred_title_clicked", "false"))
        self.assertEqual(diag["search_terms"], "2")  # full name, then the first name
        self.assertTrue(runner.PCR_EDIT_TITLE_PATTERN.fullmatch("Edit Account"))
        self.assertTrue(runner.PCR_EDIT_TITLE_PATTERN.fullmatch("EDIT ACCOUNT"))
        self.assertFalse(runner.PCR_EDIT_TITLE_PATTERN.fullmatch("Edit"))

    def test_a_list_proven_still_open_stops_the_pick(self):
        out, diag = self.pick(self.PickPage([], title_count=0, blur_closes=False))
        self.assertEqual(out, (None, "edit_operator_menu_open"))
        self.assertEqual((diag["menu_close"], diag["menu_after_close"]), ("blurred_titles_0", "true"))

    def test_an_unreadable_state_still_tries_the_title_and_goes_on(self):
        page = self.PickPage([], blur_closes=None, title_closes=True)
        out, diag = self.pick(page)
        self.assertEqual(out, (None, "edit_operator_not_found"))
        self.assertEqual(diag["menu_close"], "blur_failed_AttributeError_title_clicked")


class CeOnlyScanFieldTests(unittest.TestCase):
    """Owner request 2026-12-18: the CE-only Edit form has no Maximum scan Duration (its own value is 24), so a CE-only edit
    never clicks "Advanced options"; Case 3 (90 h) still does."""

    def run_until_record(self, hours, advanced_error):
        diag: dict[str, str] = {}
        records = []

        def record(result):
            records.append(result)
            raise OSError("stop here: nothing is saved in this test")

        page = EditPage(advanced_error=advanced_error)
        with mock.patch.object(runner, "_pdr_reader", return_value=SimpleNamespace(readback=lambda _n: {})), \
                mock.patch("integration.onboarding.production_case3_edit.before_edit", return_value="ok"), \
                mock.patch.object(runner, "_open_row_action"), \
                mock.patch.object(runner, "_pcr_pick_operator", return_value=(None, "edit_operator_not_found")), \
                mock.patch.object(runner, "_pdr_advanced_text", return_value=None), \
                mock.patch.object(runner, "_pcr_selected_operators", return_value=[]), \
                mock.patch.object(runner, "_spycloud_cancel", return_value=True):
            result = runner._pcr_case3_edit(page, SimpleNamespace(), INTENDED, {}, ACCOUNT_ID, "Ana Perez Operator",
                                            record, diag, hours)
        return result, diag, records

    def test_ce_only_never_clicks_advanced_options_and_reaches_the_save_step(self):
        result, diag, records = self.run_until_record(24, AssertionError("Advanced options must not be clicked"))
        self.assertEqual(diag["scan_control"], "absent_form_default")
        self.assertEqual(records, ["write_started"])  # got past the scan step to the one Confirm (stopped there by the test)
        self.assertEqual(result, "edit_record_failed")

    def test_case3_still_opens_advanced_options_and_stops_without_the_field(self):
        result, diag, records = self.run_until_record(90, None)
        self.assertEqual(result, "edit_scan_control_absent")
        self.assertEqual(diag["stop_stage"], "scan_lookup_after_1")
        self.assertEqual(records, [])


class MenuOpenStopsTheEditTests(unittest.TestCase):
    def test_an_open_list_stops_before_advanced_options_is_clicked(self):
        page = EditPage(advanced_error=AssertionError("Advanced options must not be clicked"))
        result, diag = run_edit(page, pick=(None, "edit_operator_menu_open"), pick_diag={"menu_after_close": "true"})
        self.assertEqual(result, "edit_operator_menu_open_form_left_open")
        self.assertEqual(diag["stop_stage"], "operator")
        self.assertNotIn("stop_error", diag)


if __name__ == "__main__":
    unittest.main()
