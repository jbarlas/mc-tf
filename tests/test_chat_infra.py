"""Web chat, the Terraform side (chat.tf, firestore.rules, and what vm.tf and page.tf take from
them). Text-level checks of the files, like the other .tf tests: no Terraform, no network.

What must stay true whoever edits these files later:
- with web_chat off (the default) nothing is created and the VM has no service account;
- the VM's account can do nothing but read and write documents of the one chat database;
- browsers can read two things and write nothing;
- the names the agent and the page look for are the ones in the contract."""

import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DATA_PERMISSIONS = {
    "datastore.entities.create",
    "datastore.entities.delete",
    "datastore.entities.get",
    "datastore.entities.list",
    "datastore.entities.update",
}


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def code(text):
    """The file without its // comments (and without a string's "https://" being cut)."""
    return "\n".join(re.sub(r'(?<![:"])//.*$', "", line) for line in text.splitlines())


def blocks(tf, kind="resource"):
    """{(type, name): body} for every top-level resource block of a .tf file."""
    found = {}
    for m in re.finditer(rf'^{kind} "([^"]+)" "([^"]+)" {{\n(.*?)^}}', tf, re.M | re.S):
        found[(m.group(1), m.group(2))] = m.group(3)
    return found


def all_tf():
    return {name: code(read(name)) for name in sorted(os.listdir(ROOT)) if name.endswith(".tf")}


class BehindTheFlag(unittest.TestCase):
    def setUp(self):
        self.chat = code(read("chat.tf"))
        self.res = blocks(self.chat)

    def test_off_by_default(self):
        var = read("variables.tf")
        block = var.split('variable "web_chat"')[1].split("\nvariable ")[0]
        self.assertRegex(block, r"type\s*=\s*bool")
        self.assertRegex(block, r"default\s*=\s*false")
        self.assertRegex(self.chat, r"\bchat\s*=\s*var\.web_chat\b")

    def test_every_resource_is_counted_by_the_flag(self):
        self.assertGreaterEqual(len(self.res), 10)
        for (kind, name), body in self.res.items():
            self.assertRegex(body, r"(count\s*=\s*local\.chat \? 1 : 0|for_each\s*=\s*local\.chat \? toset\(\[[^\]]*\]\) : toset\(\[\]\))",
                             f"{kind}.{name} would exist with web_chat off")
        self.assertNotRegex(self.chat, r"^data ", "a data source would be read with web_chat off")

    def test_what_the_rest_of_the_stack_gets_is_empty_when_off(self):
        self.assertRegex(self.chat, r'chat_database\s*=\s*local\.chat \? var\.chat_database_id : ""')
        self.assertRegex(self.chat, r'chat_api_key\s*=\s*local\.chat \? nonsensitive\(google_apikeys_key\.chat\[0\]\.key_string\) : ""')
        self.assertRegex(self.chat, r"chat_services\s*=\s*local\.chat \? \[[^\]]*\] : \[\]")
        self.assertIsNotNone(re.search(r"chat_vm_metadata\s*=\s*local\.chat \? \{.*?\} : \{\}", self.chat, re.S))
        main = code(read("main.tf"))
        self.assertIn("local.chat_services", main)
        for api in ("firestore", "firebaserules", "identitytoolkit", "apikeys"):
            self.assertIn(f'"{api}.googleapis.com"', self.chat)
            self.assertNotIn(f"{api}.googleapis.com", main, "this API must only be enabled with the feature")

    def test_the_database_id_is_checked_and_never_the_default_one(self):
        block = read("variables.tf").split('variable "chat_database_id"')[1].split("\nvariable ")[0]
        self.assertRegex(block, r'default\s*=\s*"mc-chat"')
        pattern = re.search(r'regex\("([^"]+)", var\.chat_database_id\)', block).group(1)
        self.assertEqual(pattern, "^[a-z][a-z0-9-]{2,61}[a-z0-9]$")
        for ok in ("mc-chat", "chat", "a" * 63):
            self.assertRegex(ok, pattern)
        for bad in ("(default)", "mc", "Mc-chat", "1chat", "mc-chat-", "mc_chat", "a" * 64, "mc-chat\n"):
            self.assertIsNone(re.fullmatch(pattern.strip("^$"), bad), bad)

    def test_identity_platform_is_a_console_step_not_a_resource(self):
        # It can never be deleted, so no flag here may pretend to manage it (see chat.tf).
        for name, tf in all_tf().items():
            self.assertNotRegex(tf, r'resource\s+"google_identity_platform_', name)
        self.assertIn("Identity Platform", read("chat.tf"))
        self.assertIn("Enable Identity Platform", " ".join(read("docs", "WEB-CHAT.md").split()))


class TheVm(unittest.TestCase):
    def setUp(self):
        self.vm = code(read("vm.tf"))
        self.chat = code(read("chat.tf"))
        self.res = blocks(self.chat)

    def test_a_service_account_only_with_the_feature(self):
        self.assertNotRegex(self.vm, r"^\s*service_account\s*{", "a plain block would always attach one")
        self.assertEqual(len(re.findall(r"service_account", self.vm)), 3)   # the dynamic block, its value, the resource it names
        block = re.search(r'dynamic "service_account" {(.*?)\n  }\n', self.vm, re.S).group(1)
        self.assertRegex(block, r"for_each\s*=\s*local\.chat \? \[google_service_account\.vm_chat\[0\]\.email\] : \[\]")
        self.assertRegex(block, r"email\s*=\s*service_account\.value")
        self.assertRegex(block, r"scopes\s*=\s*local\.chat_vm_scopes")

    def test_its_token_is_scoped_to_the_database_api_only(self):
        scopes = re.search(r"chat_vm_scopes\s*=\s*\[([^\]]*)\]", self.chat).group(1)
        self.assertEqual(re.findall(r'"([^"]+)"', scopes), ["https://www.googleapis.com/auth/datastore"])
        self.assertNotIn("cloud-platform", self.vm + self.chat)

    def test_the_agent_is_told_by_one_metadata_key(self):
        meta = re.search(r"chat_vm_metadata\s*=\s*local\.chat \? \{(.*?)\} : \{\}", self.chat, re.S).group(1)
        self.assertRegex(meta, r"mc-chat\s*=\s*jsonencode\(\{")
        self.assertRegex(meta, r"v\s*=\s*1\b")
        self.assertRegex(meta, r"project\s*=\s*var\.gcp_project")
        self.assertRegex(meta, r"database\s*=\s*var\.chat_database_id")
        self.assertEqual(sorted(re.findall(r"^\s*(\w+)\s*=", meta.split("jsonencode({")[1], re.M)), ["database", "project", "v"])
        self.assertRegex(self.vm, r"vm_metadata = merge\(\{")
        self.assertRegex(self.vm, r"\}, local\.vm_pieces, local\.chat_vm_metadata\)")
        self.assertRegex(self.vm, r"\n  metadata = local\.vm_metadata\n")
        # Terraform owns this key: the agent must follow web_chat, so it is not among the ignored ones.
        ignored = re.search(r"ignore_changes = \[([^\]]*)\]", self.vm.split('resource "google_compute_instance"')[1]).group(1)
        self.assertNotIn("mc-chat", ignored)

    def test_the_role_holds_document_permissions_and_nothing_else(self):
        role = self.res[("google_project_iam_custom_role", "chat_data")]
        perms = re.search(r"permissions\s*=\s*\[([^\]]*)\]", role).group(1)
        self.assertEqual(set(re.findall(r'"([^"]+)"', perms)), DATA_PERMISSIONS)

    def test_one_grant_and_it_names_the_database(self):
        account = "google_service_account.vm_chat"
        grants = []
        for name, tf in all_tf().items():
            for (kind, res), body in blocks(tf).items():
                if kind == "google_service_account" or account not in body:
                    continue
                if re.search(r"member\w*\s*=.*" + re.escape(account), body) or "members" in body and account in body:
                    grants.append((name, kind, res, body))
        self.assertEqual([(n, k, r) for n, k, r, _ in grants], [("chat.tf", "google_project_iam_member", "vm_chat")])
        body = grants[0][3]
        self.assertRegex(body, r"role\s*=\s*google_project_iam_custom_role\.chat_data\[0\]\.id")
        self.assertRegex(body, r'expression\s*=\s*"resource\.name == \\"\$\{local\.chat_database_resource\}\\""')
        self.assertRegex(self.chat, r'chat_database_resource\s*=\s*"projects/\$\{var\.gcp_project\}/databases/\$\{var\.chat_database_id\}"')

    def test_the_page_has_the_same_narrow_grant(self):
        body = self.res[("google_project_iam_member", "page_chat")]
        self.assertRegex(body, r"role\s*=\s*google_project_iam_custom_role\.chat_data\[0\]\.id")
        self.assertRegex(body, r'member\s*=\s*"serviceAccount:\$\{google_service_account\.page\.email\}"')
        self.assertRegex(body, r'expression\s*=\s*"resource\.name == \\"\$\{local\.chat_database_resource\}\\""')

    def test_nothing_else_for_the_vm_account(self):
        # No signing (it could mint sign-in tokens), no token creator, no logging, no ready-made role.
        for word in ("signBlob", "signJwt", "TokenCreator", "getAccessToken", "getOpenIdToken", "logging.", "roles/"):
            self.assertNotIn(word, self.chat, word)
        # The only permission outside the document five is actAs, and it is granted ON the VM's
        # account TO the page (so the page can keep setting metadata), never to the VM's account.
        others = set(re.findall(r'"([a-z]+\.[A-Za-z]+\.[A-Za-z.]+)"', self.chat)) - DATA_PERMISSIONS
        others = {p for p in others if not p.endswith(".googleapis.com")}
        self.assertEqual(others, {"iam.serviceAccounts.actAs"})
        act = self.res[("google_service_account_iam_member", "page_act_as_vm_chat")]
        self.assertRegex(act, r"service_account_id\s*=\s*google_service_account\.vm_chat\[0\]\.name")
        self.assertRegex(act, r'member\s*=\s*"serviceAccount:\$\{google_service_account\.page\.email\}"')
        self.assertRegex(act, r"role\s*=\s*google_project_iam_custom_role\.chat_vm_act_as\[0\]\.id")
        # and the page's signing grant stays on the page's own account
        sign = blocks(code(read("backup.tf")))[("google_service_account_iam_member", "page_sign_self")]
        self.assertRegex(sign, r"service_account_id\s*=\s*google_service_account\.page\.name")


class TheDatabase(unittest.TestCase):
    def setUp(self):
        self.res = blocks(code(read("chat.tf")))

    def test_named_native_and_really_deleted(self):
        db = self.res[("google_firestore_database", "chat")]
        self.assertRegex(db, r"name\s*=\s*var\.chat_database_id")
        self.assertRegex(db, r'type\s*=\s*"FIRESTORE_NATIVE"')
        self.assertRegex(db, r'deletion_policy\s*=\s*"DELETE"')
        self.assertRegex(db, r'delete_protection_state\s*=\s*"DELETE_PROTECTION_DISABLED"')
        self.assertRegex(db, r'point_in_time_recovery_enablement\s*=\s*"POINT_IN_TIME_RECOVERY_DISABLED"')

    def test_the_backstop_delete_covers_both_collections(self):
        ttl = self.res[("google_firestore_field", "chat_ttl")]
        self.assertRegex(ttl, r'toset\(\["lines", "out"\]\)')
        self.assertRegex(ttl, r'field\s*=\s*"expireAt"')
        self.assertRegex(ttl, r"ttl_config\s*{}")

    def test_the_rules_are_released_for_this_database(self):
        ruleset = self.res[("google_firebaserules_ruleset", "chat")]
        self.assertIn('file("${path.module}/firestore.rules")', ruleset)
        release = self.res[("google_firebaserules_release", "chat")]
        self.assertRegex(release, r'name\s*=\s*"cloud\.firestore/\$\{google_firestore_database\.chat\[0\]\.name\}"')
        self.assertRegex(release, r"replace_triggered_by\s*=\s*\[google_firebaserules_ruleset\.chat\]")

    def test_the_browser_key_is_limited_to_the_two_apis(self):
        key = self.res[("google_apikeys_key", "chat")]
        self.assertEqual(re.findall(r'service\s*=\s*"([^"]+)"', key), ["identitytoolkit.googleapis.com", "firestore.googleapis.com"])
        # No website restriction: the page sends no Referer (see the comment in chat.tf).
        self.assertNotIn("browser_key_restrictions", key)


class Rules(unittest.TestCase):
    def setUp(self):
        self.rules = code(read("firestore.rules"))

    def test_nobody_writes_from_a_browser(self):
        for word in ("write", "create", "update", "delete"):
            self.assertNotRegex(self.rules, rf"allow[^;]*\b{word}\b", word)

    def test_two_reads_and_nothing_else(self):
        self.assertRegex(self.rules, r"rules_version = '2';")
        allows = re.findall(r"match (\S+) \{\s*allow ([a-z, ]+): if ([^;]+);\s*\}", self.rules)
        self.assertEqual(allows, [
            ("/meta/current", "get", "viewer()"),
            ("/sessions/{sid}/lines/{line}", "read", "viewer()"),
        ])
        self.assertEqual(len(re.findall(r"\ballow\b", self.rules)), 2)
        self.assertEqual(re.findall(r"match (\S+)", self.rules),
                         ["/databases/{database}/documents", "/meta/current", "/sessions/{sid}/lines/{line}"])
        self.assertNotIn("{document=**}", self.rules)           # no catch-all
        self.assertNotIn("/out", self.rules)                    # waiting web messages: never readable
        self.assertNotRegex(self.rules, r"if\s+true")

    def test_a_viewer_is_the_pages_token_and_it_runs_out(self):
        viewer = re.search(r"function viewer\(\) \{(.*?)\}", self.rules, re.S).group(1)
        self.assertEqual(" ".join(viewer.split()),
                         "return request.auth != null && request.auth.token.mc_chat == true "
                         "&& request.time.toMillis() < request.auth.token.until;")


class ThePage(unittest.TestCase):
    def test_the_function_is_told_the_database_and_the_key(self):
        page = code(read("page.tf"))
        self.assertRegex(page, r"CHAT_DATABASE\s*=\s*local\.chat_database\b")
        self.assertRegex(page, r"CHAT_API_KEY\s*=\s*local\.chat_api_key\b")
        deps = re.search(r"depends_on = \[([^\]]*)\]", page.split('resource "google_cloudfunctions2_function" "page"')[1]).group(1)
        self.assertIn("google_project_iam_member.page_chat", deps)
        self.assertIn("google_service_account_iam_member.page_act_as_vm_chat", deps)

    def test_no_output_gives_away_more_than_the_name(self):
        out = read("outputs.tf").split('output "web_chat"')[1].split("\n}\n")[0]
        self.assertNotIn("key", out)
        self.assertIn("local.chat_database", out)


class Docs(unittest.TestCase):
    def test_the_trade_off_is_written_down(self):
        doc = read("docs", "WEB-CHAT.md")
        for heading in ("## Turning it on", "## The security trade-off", "## Alternatives that were considered",
                        "## Cost", "### Worst case: a token is misused", "## Checks after the first apply",
                        "## Troubleshooting", "## Turning it off"):
            self.assertIn(heading, doc)
        self.assertIn("mc-vm-chat", doc)
        self.assertIn("## 18. Web chat: the VM gets one narrow identity", read("docs", "DECISIONS.md"))
        for name in ("README.md", os.path.join("docs", "ARCHITECTURE.md"), os.path.join("docs", "CONFIGURATION.md"),
                     os.path.join("docs", "OPERATIONS.md"), os.path.join("docs", "UPGRADING.md")):
            self.assertIn("WEB-CHAT.md", read(name), name)
        example = read("terraform.tfvars.example")
        self.assertRegex(example, r"(?m)^# web_chat\s*=\s*true")       # shown, and commented out

    def test_the_privacy_note_covers_it_and_the_page_is_rebuilt(self):
        md, page = read("PRIVACY.md"), read("functions", "privacy.html")
        self.assertIn("## Game chat on the page", md)
        self.assertIn("<h2>Game chat on the page</h2>", page)
        for words in ("only to the owner and moderators who have signed in", "Players are told so in the game when they join",
                      "what the server announces and what commands answer",
                      "deleted when it stops",
                      "No email address reaches the game, other browsers or Firebase"):
            self.assertIn(words, md)
            self.assertIn(words, page)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "make-privacy.py"), "--check"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
