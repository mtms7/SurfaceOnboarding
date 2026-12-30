"""2026-12-16: VM sign-in with local dashboard accounts (temporary password, changed at the first sign-in).

With SURFACE_ONBOARDING_VM_LOCAL_ACCOUNTS=1 (and an accounts folder) the VM ignores the proxy identity header and signs
people in with the encrypted local store. Only sign-in, change own password and sign-out are accepted; every other POST
stays refused for every role. Accounts are created by the VM's super admin on the Users page (owner request 2026-12-29) or on the VM
shell (tools/dashboard_accounts.py add-user).
"""
from __future__ import annotations

import argparse
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from integration.onboarding import secure_store
except ImportError:  # pragma: no cover - CI installs cryptography
    secure_store = None

import tools.dashboard_accounts as setup_cli
import tools.serve_attended_open_onboardings_dashboard as dashboard
from integration.onboarding import accounts
from integration.tests.test_vm_proxy_mode import OWNER, PUBLIC, SECRET, ServerCase, vm_env

SUPER = "mmachados"
VIEWER = "omri.haring"
OPERATOR = "john.ostrander"
GOOD = "correct-horse-battery"
TEMP = "temporary-pass-123"
NEW = "my-own-new-password-9"


def _session_cookie(headers: dict) -> str:
    raw = headers.get("Set-Cookie", "")
    return raw.split(";", 1)[0]


@unittest.skipIf(secure_store is None, "cryptography is not installed")
class VmLocalAccountsCase(ServerCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        env = vm_env(**{dashboard.ACCOUNTS_DIR_ENV: str(self.folder), dashboard.VM_LOCAL_ACCOUNTS_ENV: "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(dashboard.ACCOUNTS_KEY_ENV, None)
        dashboard._store_cache.clear()
        self.addCleanup(dashboard._store_cache.clear)
        self.store = dashboard.account_store()
        document = {"version": 1, "accounts": {}}
        accounts.create_superadmin(document, SUPER, GOOD)
        accounts.add_account(document, VIEWER, "viewer", TEMP)  # must_change stays True, as for a new user
        accounts.add_account(document, OPERATOR, "operator", TEMP)
        document["accounts"][OPERATOR]["must_change"] = False
        self.store.save_accounts(document)
        patcher = patch.object(dashboard, "render_onboard_queue", return_value="<html>QUEUE-OK</html>")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._drop_sessions)

    @staticmethod
    def _drop_sessions():
        with dashboard._login_lock:
            dashboard._dashboard_sessions.clear()

    def form_post(self, path, body: bytes, cookie: str = "", email: str | None = None):
        headers = {"Origin": PUBLIC, "Referer": PUBLIC + "/login"}
        if cookie:
            headers["Cookie"] = cookie
        if email:
            headers[dashboard.PROXY_IDENTITY_HEADER] = email
        return self.request("POST", path, headers, body)

    def get(self, path, cookie: str = "", email: str | None = None):
        headers = {"Cookie": cookie} if cookie else {}
        if email:
            headers[dashboard.PROXY_IDENTITY_HEADER] = email
        return self.request("GET", path, headers)

    def sign_in(self, name: str, password: str):
        return self.form_post(dashboard.LOCAL_LOGIN_PATH, ("username=" + name + "&password=" + password).encode())


class SwitchTests(unittest.TestCase):
    def test_on_only_in_vm_mode_with_the_switch_and_a_folder(self):
        cases = [
            ({"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "1", dashboard.ACCOUNTS_DIR_ENV: "x"}, True),
            ({"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "", dashboard.ACCOUNTS_DIR_ENV: "x"}, False),
            ({"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "true", dashboard.ACCOUNTS_DIR_ENV: "x"},
             False),
            ({"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "1", dashboard.ACCOUNTS_DIR_ENV: ""}, False),
            ({"SURFACE_ONBOARDING_RUNTIME": "desktop", dashboard.VM_LOCAL_ACCOUNTS_ENV: "1", dashboard.ACCOUNTS_DIR_ENV: "x"},
             False),
        ]
        for env, expected in cases:
            with patch.dict(os.environ, env):
                self.assertEqual(dashboard.vm_local_accounts_mode(), expected, env)
                # The desktop's own local-accounts mode never turns on in VM mode.
                if env["SURFACE_ONBOARDING_RUNTIME"] == "vm":
                    self.assertFalse(dashboard.local_accounts_mode())


class SwitchOffKeepsTheProxyTests(ServerCase):
    def test_without_the_switch_the_vm_still_uses_the_proxy_identity(self):
        patcher = patch.object(dashboard, "render_onboard_queue", return_value="<html>QUEUE-OK</html>")
        patcher.start()
        self.addCleanup(patcher.stop)
        with vm_env(**{dashboard.ACCOUNTS_DIR_ENV: tempfile.gettempdir(), dashboard.VM_LOCAL_ACCOUNTS_ENV: ""}):
            status, _, body = self.request("GET", "/", {dashboard.PROXY_IDENTITY_HEADER: OWNER})
            self.assertEqual(status, 200)
            self.assertIn("QUEUE-OK", body)
            status, _, _ = self.request("GET", "/login", {dashboard.PROXY_IDENTITY_HEADER: OWNER})
            self.assertEqual(status, 503)


class VmLocalSignInTests(VmLocalAccountsCase):
    def test_not_signed_in_goes_to_the_username_form(self):
        status, headers, body = self.get("/")
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertNotIn("QUEUE-OK", body)
        status, _, page = self.get("/login")
        self.assertEqual(status, 200)
        self.assertIn("name='username'", page)
        self.assertIn("temporary password", page)
        self.assertIn("read-only", page)

    def test_the_proxy_header_is_ignored(self):
        status, headers, body = self.get("/", email=OWNER)
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertNotIn("QUEUE-OK", body)

    def test_new_user_must_change_the_temporary_password_first(self):
        status, headers, _ = self.sign_in(VIEWER, TEMP)
        self.assertEqual((status, headers.get("Location")), (303, dashboard.ACCOUNT_PASSWORD_PATH))
        self.assertIn("Secure", headers.get("Set-Cookie", ""))
        self.assertIn("HttpOnly", headers.get("Set-Cookie", ""))
        cookie = _session_cookie(headers)
        status, headers, body = self.get("/", cookie)
        self.assertEqual((status, headers.get("Location")), (303, dashboard.ACCOUNT_PASSWORD_PATH))
        self.assertNotIn("QUEUE-OK", body)
        status, _, page = self.get(dashboard.ACCOUNT_PASSWORD_PATH, cookie)
        self.assertEqual(status, 200)
        self.assertIn("temporary", page)
        status, headers, _ = self.form_post(dashboard.ACCOUNT_PASSWORD_PATH,
                                            ("current=" + TEMP + "&new=" + NEW + "&confirm=" + NEW).encode(), cookie)
        self.assertEqual((status, headers.get("Location")), (303, "/"))
        self.assertFalse(self.store.load_accounts()["accounts"][VIEWER]["must_change"])
        status, _, body = self.get("/", cookie)
        self.assertEqual(status, 200)
        self.assertIn("Onboarding overview", body)  # docs/72: a viewer gets the viewer page, not the queue
        # The temporary password no longer works; the new one does.
        self.assertIn("reason=invalid", self.sign_in(VIEWER, TEMP)[1].get("Location", ""))
        self.assertEqual(self.sign_in(VIEWER, NEW)[1].get("Location"), "/")
        for path in self.folder.iterdir():
            for secret in (TEMP, NEW, GOOD):
                self.assertNotIn(secret.encode(), path.read_bytes())

    def test_only_requests_through_nginx_are_served(self):
        # Without the shared secret (a local shell user hitting 127.0.0.1:8000 directly) nothing is served or accepted.
        status, _, body = self.request("GET", "/login", secret=None)
        self.assertEqual(status, 403)
        self.assertNotIn("name='username'", body)
        status, _, _ = self.request("GET", "/login", secret="wrong-secret-value-0123456789abcdef-x")
        self.assertEqual(status, 403)
        status, headers, _ = self.request("POST", dashboard.LOCAL_LOGIN_PATH,
                                          {"Origin": PUBLIC, "Referer": PUBLIC + "/login"},
                                          ("username=" + SUPER + "&password=" + GOOD).encode(), secret=None)
        self.assertEqual(status, 403)
        self.assertNotIn("Set-Cookie", headers)
        cookie = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        status, _, body = self.request("GET", "/", {"Cookie": cookie}, secret=None)
        self.assertEqual(status, 403)
        self.assertNotIn("QUEUE-OK", body)

    def test_wrong_password_is_refused_and_audited(self):
        status, headers, _ = self.sign_in(VIEWER, "wrong-password-xx")
        self.assertEqual((status, headers.get("Location")), (303, "/login?reason=invalid"))
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.store.read_audit(1)[0]["kind"], "sign_in_failed")

    def test_no_action_is_possible_for_any_role(self):
        operator = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        document = self.store.load_accounts()
        document["accounts"][VIEWER]["must_change"] = False
        self.store.save_accounts(document)
        reader = _session_cookie(self.sign_in(VIEWER, TEMP)[1])
        admin = _session_cookie(self.sign_in(SUPER, GOOD)[1])
        before = self.store.load_accounts()
        for cookie in (operator, reader, admin):
            # The super admin's account changes are the one exception (VmUsersPageTests).
            for path in ("/attended/validate", "/login/start", "/no/such/route",
                         *((dashboard.ADMIN_USERS_CHANGE_PATH,) if cookie != admin else ())):
                status, _, body = self.form_post(path, b"action=add&username=evil.user&role=operator", cookie)
                self.assertIn(status, (403, 503), (cookie, path))
                self.assertNotIn("QUEUE-OK", body)
        self.assertEqual(self.store.load_accounts()["accounts"].keys(), before["accounts"].keys())

    def test_a_disabled_account_is_signed_out_at_once(self):
        cookie = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        self.assertEqual(self.get("/", cookie)[0], 200)
        document = self.store.load_accounts()
        accounts.set_disabled(document, OPERATOR, True)
        self.store.save_accounts(document)
        status, headers, body = self.get("/", cookie)
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertNotIn("QUEUE-OK", body)
        with dashboard._login_lock:
            self.assertNotIn(OPERATOR, [who for _expiry, who in dashboard._dashboard_sessions.values()])

    def test_sign_out_ends_the_session_and_is_audited(self):
        cookie = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        status, headers, _ = self.form_post("/logout", b"", cookie)
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertIn("Max-Age=0", headers.get("Set-Cookie", ""))
        self.assertEqual(self.get("/", cookie)[1].get("Location"), "/login")
        self.assertEqual(self.store.read_audit(1)[0]["kind"], "sign_out")

    def test_password_change_without_a_session_goes_to_sign_in(self):
        status, headers, _ = self.form_post(dashboard.ACCOUNT_PASSWORD_PATH,
                                            ("current=" + TEMP + "&new=" + NEW + "&confirm=" + NEW).encode())
        self.assertEqual((status, headers.get("Location")), (303, "/login"))
        self.assertTrue(self.store.load_accounts()["accounts"][VIEWER]["must_change"])

    def test_the_password_page_shows_the_form_on_the_vm(self):
        # Owner report 2026-12-16 (r46): the VM's read-only filter removed the Change password form, so a new user saw
        # "Choose your own password" with nothing to type into. The form must survive; other POST forms must not.
        cookie = _session_cookie(self.sign_in(VIEWER, TEMP)[1])
        status, _, page = self.get(dashboard.ACCOUNT_PASSWORD_PATH, cookie)
        self.assertEqual(status, 200)
        self.assertIn("<form method='post' action='" + dashboard.ACCOUNT_PASSWORD_PATH + "' class='stack-form'>", page)
        for field in ("name='current'", "name='new'", "name='confirm'", "type='password'", "Save password"):
            self.assertIn(field, page)
        self.assertNotIn("value=", page.split("class='stack-form'>", 1)[1].split("</form>", 1)[0])

    def test_the_account_panel_offers_change_password_sign_out_and_the_role(self):
        document = self.store.load_accounts()
        document["accounts"][VIEWER]["must_change"] = False
        self.store.save_accounts(document)
        for name, password, role in ((VIEWER, TEMP, "Viewer"), (SUPER, GOOD, "Super admin")):
            cookie = _session_cookie(self.sign_in(name, password)[1])
            page = self.get(dashboard.ACCOUNT_PASSWORD_PATH, cookie)[2]
            panel = page.split("aria-label='Your account'", 1)[1]
            self.assertIn("href='" + dashboard.ACCOUNT_PASSWORD_PATH + "'", panel)
            self.assertIn("<form method='post' action='/logout'>", panel)
            self.assertIn("<b>" + role + "</b>", panel)
            self.assertNotIn("through your SSH tunnel", panel)


class VmUsersPageTests(VmLocalAccountsCase):
    """Owner request 2026-12-29: the VM's super admin creates and manages dashboard accounts on the Users page."""

    NEW_USER = "new.reviewer"

    def setUp(self):
        super().setUp()
        self.admin = _session_cookie(self.sign_in(SUPER, GOOD)[1])

    def change(self, cookie, **fields):
        from urllib.parse import urlencode
        return self.form_post(dashboard.ADMIN_USERS_CHANGE_PATH, urlencode(fields).encode(), cookie)

    def accounts(self):
        return self.store.load_accounts()["accounts"]

    def test_the_super_admin_sees_the_page_its_forms_and_the_menu_item(self):
        status, _, page = self.get(dashboard.ADMIN_USERS_PATH, self.admin)
        self.assertEqual(status, 200)
        for text in ("Add a user", "name='temporary_password'", "<option value='viewer' selected>viewer</option>"
                     "<option value='operator'>operator</option>", "href='/admin/users' class='active'", VIEWER, "Protected"):
            self.assertIn(text, page)
        self.assertNotIn("value='superadmin'", page)  # a second super admin cannot be made here
        self.assertNotIn("/connection", page)
        for secret in (GOOD, TEMP, "scrypt$"):
            self.assertNotIn(secret, page)
        self.assertIn("href='/admin/users'", self.get(dashboard.ACCOUNT_PASSWORD_PATH, self.admin)[2])

    def test_a_new_viewer_signs_in_changes_the_password_and_gets_the_viewer_pages(self):
        status, headers, _ = self.change(self.admin, action="add", username=self.NEW_USER, role="viewer", temporary_password=TEMP)
        self.assertEqual((status, headers.get("Location")), (303, "/admin/users?result=saved"))
        self.assertEqual((self.accounts()[self.NEW_USER]["role"], self.accounts()[self.NEW_USER]["must_change"]), ("viewer", True))
        entry = self.store.read_audit(1)[0]
        self.assertEqual((entry["kind"], entry["user"], entry["role"], entry["action"], entry["target"], entry["result"]),
                         ("account", SUPER, "superadmin", "add", self.NEW_USER, "saved role=viewer"))
        cookie = _session_cookie(self.sign_in(self.NEW_USER, TEMP)[1])
        self.assertEqual(self.get("/", cookie)[1].get("Location"), dashboard.ACCOUNT_PASSWORD_PATH)
        self.form_post(dashboard.ACCOUNT_PASSWORD_PATH, ("current=" + TEMP + "&new=" + NEW + "&confirm=" + NEW).encode(), cookie)
        self.assertEqual(self.store.read_audit(1)[0]["role"], "viewer")
        page = self.get("/", cookie)[2]
        for text in ("Onboarding overview", "href='/prod/tenants'", "href='/prod/approvals'"):
            self.assertIn(text, page)
        self.assertNotIn(dashboard.ADMIN_USERS_PATH, page)
        for path in self.folder.iterdir():
            self.assertNotIn(TEMP.encode(), path.read_bytes())

    def test_nobody_else_can_open_or_use_it(self):
        document = self.store.load_accounts()
        document["accounts"][VIEWER]["must_change"] = False
        self.store.save_accounts(document)
        before = self.accounts()
        for name, status in ((OPERATOR, 403), (VIEWER, 404)):
            cookie = _session_cookie(self.sign_in(name, TEMP)[1])
            got, _, page = self.get(dashboard.ADMIN_USERS_PATH, cookie)
            self.assertEqual(got, status, name)
            self.assertNotIn("Add a user", page)
            self.assertNotIn("href='/admin/users'", self.get(dashboard.ACCOUNT_PASSWORD_PATH, cookie)[2])
            for fields in ({"action": "add", "username": "evil.user", "role": "operator", "temporary_password": TEMP},
                           {"action": "role", "username": name, "role": "operator"}, {"action": "remove", "username": VIEWER}):
                self.assertEqual(self.change(cookie, **fields)[0], 403, (name, fields))
        self.assertEqual(self.get(dashboard.ADMIN_USERS_PATH)[1].get("Location"), "/login")
        self.assertEqual(self.change("", action="remove", username=VIEWER)[1].get("Location"), "/login")
        self.assertEqual({k: v["role"] for k, v in self.accounts().items()}, {k: v["role"] for k, v in before.items()})

    def test_another_site_and_a_direct_request_are_refused(self):
        body = ("action=add&username=evil.user&role=operator&temporary_password=" + TEMP).encode()
        for headers in ({"Origin": "https://evil.example", "Referer": "https://evil.example/"},):
            self.assertEqual(self.request("POST", dashboard.ADMIN_USERS_CHANGE_PATH, {**headers, "Cookie": self.admin}, body)[0], 403)
        self.assertEqual(self.request("POST", dashboard.ADMIN_USERS_CHANGE_PATH, {"Origin": PUBLIC, "Cookie": self.admin}, body,
                                      secret=None)[0], 403)
        self.assertNotIn("evil.user", self.accounts())

    def test_the_super_admin_role_is_protected_both_ways(self):
        for fields in ({"action": "add", "username": self.NEW_USER, "role": "superadmin", "temporary_password": TEMP},
                       {"action": "role", "username": OPERATOR, "role": "superadmin"}):
            self.assertIn("invalid_role", self.change(self.admin, **fields)[1]["Location"])
        for fields in ({"action": "role", "role": "viewer"}, {"action": "remove"}, {"action": "disable"},
                       {"action": "reset", "temporary_password": TEMP}):
            self.assertIn("superadmin_protected", self.change(self.admin, username=SUPER, **fields)[1]["Location"])
        self.assertEqual([name for name, account in self.accounts().items() if account["role"] == "superadmin"], [SUPER])

    def test_reset_and_disable_sign_the_person_out(self):
        for fields in ({"action": "reset", "temporary_password": NEW}, {"action": "disable"}):
            cookie = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
            self.assertEqual(self.get("/", cookie)[0], 200)
            self.change(self.admin, username=OPERATOR, **fields)
            self.assertEqual(self.get("/", cookie)[1].get("Location"), "/login", fields)
            document = self.store.load_accounts()
            accounts.remove_account(document, OPERATOR)
            accounts.add_account(document, OPERATOR, "operator", TEMP)
            document["accounts"][OPERATOR]["must_change"] = False
            self.store.save_accounts(document)

    def test_an_unknown_action_text_is_not_logged(self):
        self.change(self.admin, action="typed secret", username=VIEWER)
        self.assertEqual(self.store.read_audit(1)[0]["action"], "(unknown)")


class VmLocalRemoteStartTests(VmLocalAccountsCase):
    """Owner report 2026-12-17 (CO-0906): with VM sign-in the owner is the username, and the VM onboarding button must work."""

    def setUp(self):
        super().setUp()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.state = Path(state.name)
        row = {"Name": "CO-0906", "Onboarding_Approval_Status__c": "Approved", "LastModifiedDate": "2026-12-17T21:50:00.000+0000"}
        for target, value in (("detail_row", row), ("remote_start_problem", None)):
            patcher = patch.object(dashboard, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def switched_on(self, owner=SUPER):
        from integration.onboarding import remote_start
        remote_start._record_poll(self.state, dashboard.production_now())  # the PC is polling
        return patch.dict(os.environ, {remote_start.ENABLE_ENV: "1", remote_start.OWNER_ENV: owner,
                                       "SURFACE_ONBOARDING_STATE_DIR": str(self.state)})

    def ask(self, cookie):
        return self.form_post(dashboard.REMOTE_START_PATH, b"reference=CO-0906", cookie)

    def request_file(self):
        from integration.onboarding import remote_start
        return self.state / remote_start.REQUEST_FILE

    def test_the_super_admin_username_can_ask_and_the_request_names_that_account(self):
        import json
        admin = _session_cookie(self.sign_in(SUPER, GOOD)[1])
        with self.switched_on():
            self.assertTrue(dashboard.vm_remote_start_enabled())
            status, headers, _ = self.ask(admin)
        self.assertEqual(status, 303, headers)
        self.assertIn("/co/CO-0906", headers.get("Location", ""))
        request = json.loads(self.request_file().read_text(encoding="utf-8"))
        self.assertEqual((request["co_reference"], request["requested_by"]), ("CO-0906", SUPER))

    def test_other_accounts_and_the_switch_off_cannot_ask(self):
        operator = _session_cookie(self.sign_in(OPERATOR, TEMP)[1])
        with self.switched_on():
            status, _, body = self.ask(operator)
        self.assertEqual(status, 403)
        self.assertIn("not_the_owner", body)
        admin = _session_cookie(self.sign_in(SUPER, GOOD)[1])
        self.assertEqual(self.ask(admin)[0], 403)  # switch off: the POST stays refused
        self.assertFalse(self.request_file().exists())


class VmStripKeepsOnlyTheAccountFormTests(unittest.TestCase):
    PAGE = ("<form method='post' action='/attended/validate'><button>Validate</button></form>"
            "<form method='post' action='" + dashboard.ACCOUNT_PASSWORD_PATH + "' class='stack-form'>"
            "<input type='password' name='new'><button type='submit'>Save password</button></form>"
            "<form method='post' action='" + dashboard.ADMIN_USERS_CHANGE_PATH + "'><button>Add</button></form>")

    def test_with_vm_sign_in_on_only_the_password_form_stays(self):
        with patch.dict(os.environ, {"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "1",
                                     dashboard.ACCOUNTS_DIR_ENV: "x"}):
            html = dashboard.vm_strip_actions(self.PAGE)
        self.assertIn("name='new'", html)
        self.assertNotIn("/attended/validate", html)
        self.assertNotIn(dashboard.ADMIN_USERS_CHANGE_PATH, html)

    def test_with_vm_sign_in_off_every_post_form_still_goes(self):
        with patch.dict(os.environ, {"SURFACE_ONBOARDING_RUNTIME": "vm", dashboard.VM_LOCAL_ACCOUNTS_ENV: "",
                                     dashboard.ACCOUNTS_DIR_ENV: "x"}):
            html = dashboard.vm_strip_actions(self.PAGE)
        self.assertNotIn("<form", html)


@unittest.skipIf(secure_store is None, "cryptography is not installed")
class AddUserCommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = secure_store.SecureStore(self.folder)

    def args(self, command, **extra):
        return argparse.Namespace(dir=str(self.folder), key=None, command=command, **extra)

    def with_superadmin(self):
        document = self.store.load_accounts()
        accounts.create_superadmin(document, SUPER, GOOD)
        self.store.save_accounts(document)

    def run_cli(self, command, prompts=(), **extra):
        answers = iter(prompts)
        asked = []

        def prompt(text):
            asked.append(text)
            return next(answers)
        with patch("builtins.print"):
            code = setup_cli.manage_user(self.args(command, **extra), prompt=prompt)
        return code, asked

    def test_add_user_needs_the_super_admin_first(self):
        code, asked = self.run_cli("add-user", (TEMP, TEMP), username=VIEWER, role="viewer")
        self.assertEqual((code, asked), (1, []))

    def test_add_viewer_with_a_temporary_password(self):
        self.with_superadmin()
        code, _ = self.run_cli("add-user", ("short", "short", TEMP, TEMP), username="Omri.Haring", role="viewer")
        self.assertEqual(code, 0)
        account = self.store.load_accounts()["accounts"][VIEWER]
        self.assertEqual((account["role"], account["must_change"]), ("viewer", True))
        entry = self.store.read_audit(1)[0]
        self.assertEqual((entry["action"], entry["target"], entry["result"]), ("add", VIEWER, "saved role=viewer"))
        for path in self.folder.iterdir():
            self.assertNotIn(TEMP.encode(), path.read_bytes())

    def test_refusals_happen_before_any_prompt(self):
        self.with_superadmin()
        self.assertEqual(self.run_cli("add-user", (TEMP, TEMP), username=VIEWER, role="viewer")[0], 0)
        self.assertEqual(self.run_cli("add-user", (), username=VIEWER, role="viewer"), (1, []))  # already exists
        self.assertEqual(self.run_cli("add-user", (), username="x", role="viewer"), (1, []))  # invalid name
        self.assertEqual(self.run_cli("reset-password", (), username="nobody.here"), (1, []))
        self.assertEqual(self.run_cli("reset-password", (), username=SUPER), (1, []))  # protected
        self.assertEqual(self.run_cli("remove", (), username=SUPER), (1, []))

    def test_three_bad_prompts_change_nothing(self):
        self.with_superadmin()
        code, _ = self.run_cli("add-user", ("a", "a", TEMP, "other-temp-pass-1", "short", "short"),
                               username=VIEWER, role="viewer")
        self.assertEqual(code, 1)
        self.assertNotIn(VIEWER, self.store.load_accounts()["accounts"])

    def test_reset_disable_enable_remove(self):
        self.with_superadmin()
        self.run_cli("add-user", (TEMP, TEMP), username=OPERATOR, role="operator")
        document = self.store.load_accounts()
        document["accounts"][OPERATOR]["must_change"] = False
        self.store.save_accounts(document)
        self.assertEqual(self.run_cli("reset-password", (NEW, NEW), username=OPERATOR)[0], 0)
        self.assertTrue(self.store.load_accounts()["accounts"][OPERATOR]["must_change"])
        self.assertEqual(self.run_cli("disable", (), username=OPERATOR)[0], 0)
        self.assertTrue(self.store.load_accounts()["accounts"][OPERATOR]["disabled"])
        self.assertEqual(self.run_cli("enable", (), username=OPERATOR)[0], 0)
        self.assertFalse(self.store.load_accounts()["accounts"][OPERATOR]["disabled"])
        self.assertEqual(self.run_cli("remove", (), username=OPERATOR)[0], 0)
        self.assertNotIn(OPERATOR, self.store.load_accounts()["accounts"])
        self.assertEqual([entry["action"] for entry in self.store.read_audit(4)], ["remove", "enable", "disable", "reset"])
        self.assertTrue(self.store.verify_audit().ok)

    def test_cli_wiring(self):
        with patch.object(setup_cli, "manage_user", return_value=0) as manage:
            self.assertEqual(setup_cli.main(["--dir", str(self.folder), "add-user", "--username", VIEWER, "--role",
                                             "viewer"]), 0)
        self.assertEqual(manage.call_args[0][0].role, "viewer")
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            setup_cli.main(["--dir", str(self.folder), "add-user", "--username", VIEWER, "--role", "superadmin"])


VM_PILOT = Path(__file__).resolve().parents[1] / "deployment" / "vm_pilot"


class DeploymentArtifactTests(unittest.TestCase):
    """Step 37 (r46): the LAN site for local accounts keeps every network control and changes only the reviewed lines."""

    def setUp(self):
        self.old = (VM_PILOT / "nginx-surface-onboarding-lan.conf.template").read_text(encoding="utf-8")
        self.new = (VM_PILOT / "nginx-surface-onboarding-lan-accounts.conf.template").read_text(encoding="utf-8")

    @staticmethod
    def _directives(text: str) -> list[str]:
        return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]

    def test_lan_site_keeps_the_network_controls_and_drops_only_basic_auth(self):
        old, new = self._directives(self.old), self._directives(self.new)
        for kept in ("include /etc/nginx/surface-onboarding/lan-allow.conf;",
                     "include /etc/nginx/surface-onboarding-proxy-secret.conf;",
                     "listen 172.26.37.20:8443 ssl;", "limit_req zone=surface_onboarding_lan burst=40 nodelay;",
                     "proxy_set_header X-Surface-Proxy-Secret   $surface_proxy_secret;",
                     'proxy_set_header Host              "localhost:8443";', "client_max_body_size 64k;"):
            self.assertIn(kept, old)
            self.assertIn(kept, new)
        self.assertFalse([line for line in new if line.startswith("auth_basic")])
        self.assertNotIn("$remote_user", self.new)
        self.assertIn('proxy_set_header X-Forwarded-Email        "";', new)
        removed = set(old) - set(new)
        self.assertEqual(removed, {'auth_basic "Surface onboarding";',
                                   "auth_basic_user_file /etc/nginx/surface-onboarding/htpasswd;",
                                   "proxy_set_header X-Forwarded-Email        $remote_user;"})

    def test_only_the_sites_own_origin_is_translated(self):
        self.assertIn('"https://172.26.37.20:8443"  "https://localhost:8443";', self.new)
        self.assertIn("default                      $http_origin;", self.new)
        self.assertIn("default                                   $http_referer;", self.new)
        self.assertIn('"~^https://172\\.26\\.37\\.20:8443(?<surface_lan_path>/.*)?$"', self.new)
        self.assertEqual(self.new.count("map $http_origin"), 1)
        self.assertNotIn("\r", self.new)

    def test_step_scripts_never_take_a_password_argument_and_refuse_an_unfilled_build(self):
        for name in ("_step37a_vm_python_cryptography.sh", "_step37b_vm_stage_r46.sh", "_step37c_vm_activate_r46.sh",
                     "_step37d_vm_local_accounts.sh", "_step38_vm_r47_account_form.sh"):
            text = (VM_PILOT / name).read_text(encoding="utf-8")
            self.assertNotIn("\r", text, name)
            self.assertNotIn("--password", text, name)
            self.assertTrue(text.startswith("#!/bin/sh\n"), name)
        stage = (VM_PILOT / "_step37b_vm_stage_r46.sh").read_text(encoding="utf-8")
        self.assertIn('case "$NAME$EXPECTED" in *__*)', stage)
        r47 = (VM_PILOT / "_step38_vm_r47_account_form.sh").read_text(encoding="utf-8")
        self.assertIn('case "$NAME$EXPECTED" in *__*)', r47)
        self.assertIn("NAME=__ARCHIVE_NAME__", r47)  # filled only in the uploaded copy, after the build
        crypto = (VM_PILOT / "_step37a_vm_python_cryptography.sh").read_text(encoding="utf-8")
        self.assertIn("--no-index", crypto)
        self.assertIn("--require-hashes", crypto)


if __name__ == "__main__":
    unittest.main()
