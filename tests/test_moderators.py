"""Moderators the owner adds and removes on the page (Server settings > Roles, POST /api/roles).

Stored in the instance's mc-roles metadata key, merged with moderator_emails from terraform.tfvars,
read again by the role check at least every ROLES_CACHE_SECONDS. Tests never call real GCP."""

import json
import os
import re
import unittest

from helpers import MOD_EMAIL, OWNER_EMAIL, FakeRequest, ROOT, id_token, load_main
from test_roles import KEY, Base

NEW = "Helper.Person@example.org"


class Store(Base):
    def roles(self):
        items = {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}
        return json.loads(items["mc-roles"]) if "mc-roles" in items else None

    def change(self, action, email, role="owner", headers=None):
        key, who = self.WHO[role]
        out, code, _ = self.main.page(FakeRequest("POST", "/api/roles", key, {"action": action, "email": email},
                                                  gtoken=id_token(email=who) if who else None, headers=headers))
        return code, json.loads(out)

    def role_of(self, email):
        return self.call("GET", "/api/status", KEY, email)[1]["role"]

    def test_add_takes_effect_at_once_and_is_listed(self):
        self.assertEqual(self.role_of("helper.person@example.org"), "friend")
        code, st = self.change("add", NEW)
        self.assertEqual(code, 200, st)
        self.assertEqual(st["message"], "helper.person@example.org is now a moderator.")
        self.assertEqual(self.roles()["moderators"], ["helper.person@example.org"])   # stored lowercased
        self.assertEqual(st["moderators"], [{"email": MOD_EMAIL, "tfvars": True, "mc": None, "mc_ok": False},
                                            {"email": "helper.person@example.org", "tfvars": False, "mc": None, "mc_ok": False}])
        self.assertEqual(self.role_of("helper.person@example.org"), "moderator")
        self.assertIn("world.create", self.call("GET", "/api/status", KEY, "helper.person@example.org")[1]["can"])

    def test_remove_takes_effect_at_once(self):
        self.change("add", NEW)
        self.assertEqual(self.role_of("helper.person@example.org"), "moderator")
        code, st = self.change("remove", "HELPER.person@example.org")
        self.assertEqual(code, 200, st)
        self.assertEqual(self.roles()["moderators"], [])
        self.assertEqual(self.role_of("helper.person@example.org"), "friend")

    def test_a_change_made_elsewhere_is_seen_within_a_few_seconds(self):
        # Another copy of the function (or a hand edit) removes the moderator: once the short cache
        # runs out, the next role check reads the new list.
        self.change("add", NEW)
        self.assertEqual(self.role_of("helper.person@example.org"), "moderator")
        self.api.inst["metadata"]["items"] = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-roles"]
        self.main._roles_cache[0] -= self.main.ROLES_CACHE_SECONDS + 1
        self.assertEqual(self.role_of("helper.person@example.org"), "friend")
        self.assertLessEqual(self.main.ROLES_CACHE_SECONDS, 10)

    def test_a_poll_racing_a_removal_cant_bring_the_moderator_back(self):
        import copy
        self.change("add", NEW)
        stale = copy.deepcopy(self.main.get_instance())             # a status poll read the instance here...
        self.change("remove", NEW)                                   # ...the owner removed them...
        self.main.describe(stale, "owner")                           # ...and the poll answers with its old read
        self.assertEqual(self.role_of("helper.person@example.org"), "friend")

    def test_a_slow_read_cant_overwrite_a_newer_change(self):
        # The role check's own read of the list is out when the owner removes someone: the list it
        # brings back is older than the removal, so it's dropped.
        import copy
        self.change("add", NEW)
        self.main._roles_cache[0] = 0.0                              # due for a fresh read
        real = self.main.get_instance
        owner = self

        def slow_read():
            before = copy.deepcopy(real())
            self.main.get_instance = real
            owner.change("remove", NEW)                              # finishes while the read is out
            return before
        self.main.get_instance = slow_read
        try:
            self.assertEqual(self.main.page_moderator_keys(), set())
        finally:
            self.main.get_instance = real
        self.assertEqual(self.role_of("helper.person@example.org"), "friend")

    def test_unreadable_list_fails_closed(self):
        self.change("add", NEW)
        self.main._roles_cache[0] = 0.0

        def broken(*a, **kw):
            raise self.main.ComputeError("boom")
        real = self.main.get_instance
        self.main.get_instance = broken
        try:
            self.assertEqual(self.main.page_moderator_keys(), set())
        finally:
            self.main.get_instance = real
        self.assertEqual(self.role_of(MOD_EMAIL), "moderator")   # the tfvars seed doesn't need the read

    def test_gmail_addresses_compare_like_the_sign_in(self):
        code, _ = self.change("add", "Some.Body+mc@gmail.com")
        self.assertEqual(code, 200)
        for signed_in in ("somebody@gmail.com", "some.body@gmail.com", "somebody@googlemail.com"):
            self.assertEqual(self.role_of(signed_in), "moderator", signed_in)
        self.assertEqual(self.role_of("some.body.else@gmail.com"), "friend")
        code, st = self.change("add", "somebody@googlemail.com")      # the same account: no second entry
        self.assertEqual((code, st["message"]), (200, "Already a moderator."))
        self.assertEqual(len(self.roles()["moderators"]), 1)
        self.assertEqual(self.change("remove", "s.o.m.e.b.o.d.y@gmail.com")[0], 200)
        self.assertEqual(self.role_of("somebody@gmail.com"), "friend")

    def test_email_key(self):
        k = self.main.email_key
        self.assertEqual(k("A.B+x@GMail.com"), "ab@gmail.com")
        self.assertEqual(k("ab@googlemail.com"), "ab@gmail.com")
        self.assertEqual(k("a.b+x@example.com"), "a.b+x@example.com")   # other domains: only lowercased
        self.assertNotEqual(k(" ab@gmail.com"), "ab@gmail.com")          # never trimmed in a role check

    def test_bad_addresses_are_refused(self):
        for bad in ("", "nobody", "a@b", "a b@example.com", "a@@example.com", "a..b@example.com", "a@exa..mple.com",
                    "x" * 65 + "@example.com", "a@" + "b" * 250 + ".com", "\u00e9@example.com", "a@exam\nple.com",
                    "<a@example.com>", 3, None, ["a@example.com"]):
            code, st = self.change("add", bad)
            self.assertEqual(code, 400, bad)
        self.assertIsNone(self.roles())
        self.assertEqual(self.change("rename", NEW)[0], 400)

    def test_owner_addresses_cant_be_added_or_removed(self):
        for action in ("add", "remove"):
            for email in (OWNER_EMAIL, OWNER_EMAIL.upper()):
                code, st = self.change(action, email)
                self.assertEqual(code, 400, (action, email))
                self.assertIn("owner", st["error"])
        self.assertIsNone(self.roles())

    def test_tfvars_moderators_stay_until_tfvars_changes(self):
        code, st = self.change("remove", MOD_EMAIL)
        self.assertEqual(code, 409)
        self.assertIn("terraform.tfvars", st["error"])
        self.assertEqual(self.change("add", MOD_EMAIL)[0], 409)
        self.assertEqual(self.role_of(MOD_EMAIL), "moderator")
        self.assertIsNone(self.roles())

    def test_removing_someone_not_listed(self):
        self.assertEqual(self.change("remove", "nobody@example.org")[0], 404)

    def test_at_most_twenty_with_the_seed(self):
        for i in range(19):   # 1 from tfvars + 19 here
            self.assertEqual(self.change("add", f"m{i}@example.org")[0], 200)
        code, st = self.change("add", "one-more@example.org")
        self.assertEqual(code, 409)
        self.assertIn("maximum of 20", st["error"])
        self.assertEqual(len(self.roles()["moderators"]), 19)

    def test_changes_are_recorded_for_the_owner_only(self):
        self.change("add", NEW)
        self.change("remove", NEW)
        owner = self.as_role("owner", "GET", "/api/status")[1]
        self.assertEqual([(c["op"], c["email"]) for c in owner["role_changes"]],
                         [("remove", "helper.person@example.org"), ("add", "helper.person@example.org")])
        for role in ("moderator", "friend"):
            st = self.as_role(role, "GET", "/api/status")[1]
            self.assertNotIn("role_changes", st)
            self.assertNotIn("moderators", st)
            self.assertNotIn("example.org", json.dumps(st))

    def test_history_is_capped(self):
        for i in range(12):
            self.change("add", f"h{i}@example.org")
            self.change("remove", f"h{i}@example.org")
        self.assertEqual(len(self.roles()["history"]), self.main.ROLE_HISTORY)
        self.assertEqual(self.roles()["history"][0]["email"], "h11@example.org")

    def test_only_the_owner_and_only_from_the_page(self):
        for role in ("moderator", "friend"):
            code, st = self.change("add", NEW, role=role)
            self.assertEqual(code, 403, role)
        # Another site's page can't make the call (the same check as every other action).
        code, _ = self.change("add", NEW, headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 404)
        # No key: nothing answers.
        out, code, _ = self.main.page(FakeRequest("POST", "/api/roles", None, {"action": "add", "email": NEW},
                                                  gtoken=id_token(email=OWNER_EMAIL)))
        self.assertEqual(code, 404)
        self.assertIsNone(self.roles())

    def test_stored_list_is_checked_again_when_read(self):
        self.api.inst["metadata"]["items"].append({"key": "mc-roles", "value": json.dumps({"v": 1, "moderators": [
            OWNER_EMAIL, "not an address", "ok@example.org", "OK@example.org", 7], "history": [{"op": "drop", "email": "x@example.org", "at": 1}]})})
        r = self.main.page_roles(self.main.get_instance())
        self.assertEqual(r, {"moderators": ["ok@example.org"], "history": [], "names": {}, "chat_off": False})
        self.assertEqual(self.role_of(OWNER_EMAIL), "owner")
        self.api.inst["metadata"]["items"][-1]["value"] = "{not json"
        self.assertEqual(self.main.page_roles(self.main.get_instance()),
                         {"moderators": [], "history": [], "names": {}, "chat_off": False})

    def test_without_sign_in_nobody_is_added(self):
        main = load_main(GOOGLE_CLIENT_ID="")
        self.addCleanup(os.environ.pop, "GOOGLE_CLIENT_ID", None)
        self.assertEqual(main.page_moderator_keys(), set())


class Page(unittest.TestCase):
    def test_roles_form_and_record(self):
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            html = f.read()
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            js = f.read()
        pane = html[html.index('id="pane-roles"'):html.index("</section>", html.index('id="pane-roles"'))]
        self.assertIn('<form class="addrow gap-above" id="modForm" novalidate data-can="roles.manage">', pane)
        self.assertIn('type="email" maxlength="254"', pane)
        self.assertIn("Test users", pane)                    # still needed while the Google app is in Testing
        self.assertIn('<div data-can="roles.view">', html)  # the record in Activity: owner only
        self.assertIn('call("POST", "/api/roles", { action, email })', js)
        self.assertIn('askPlayer(li, x, m.email + " stops being a moderator at once. Remove?", "REMOVE", "stop"', js)
        fn = js[js.index("function renderRoles()"):js.index("async function roleAction(")]
        self.assertNotIn("innerHTML", fn)


class RemovedTab(unittest.TestCase):
    def test_a_removed_moderators_open_tab_goes_back_to_the_title(self):
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            js = f.read()
        fn = js[js.index("function render() {"):js.index("function renderRoles()")]
        self.assertIn('if (st && wasStaff && !staff() && st.signin && st.signin.state === "denied") {', fn)
        self.assertIn('if ($("ownerScreen").classList.contains("on")) showScreen("titleScreen");', fn)
        self.assertIn("say(\"Your account isn't a moderator here any more.\");", fn)
        self.assertIn("if (st) wasStaff = staff();", fn)


class Terraform(unittest.TestCase):
    def test_terraform_leaves_the_key_alone(self):
        with open(os.path.join(ROOT, "vm.tf")) as f:
            tf = f.read()
        line = next(ln for ln in tf.splitlines() if "ignore_changes" in ln and "mc-config" in ln)
        self.assertIn('metadata["mc-roles"]', line)

    def test_variable_text_says_the_page_can_add_more(self):
        with open(os.path.join(ROOT, "variables.tf")) as f:
            tf = f.read()
        desc = re.search(r'variable "moderator_emails" \{\s*description = "([^"]*)"', tf).group(1)
        self.assertIn("Server settings", desc)


if __name__ == "__main__":
    unittest.main()
