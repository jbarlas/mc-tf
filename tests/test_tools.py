"""The tools screens (Owner tools, Moderator tools, Worlds): their words and small decisions
(functions/static/tools.js, run here with node) and how the page uses them."""

import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import FakeRequest, ROOT, load_main

STATIC = os.path.join(ROOT, "functions", "static")
NOW = 1798156800  # 2026-12-25 00:00:00 UTC


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


def js(expr, *files):
    """Evaluate `expr` with tools.js (and title.js) loaded; the result comes back through JSON. Times are UTC."""
    script = """
const vm = require("vm"), fs = require("fs");
const ctx = { NOW: %d * 1000 }; vm.createContext(ctx);
for (const f of JSON.parse(process.argv[1])) vm.runInContext(fs.readFileSync(f, "utf8"), ctx);
console.log(JSON.stringify(vm.runInContext(process.argv[2], ctx)));
""" % NOW
    paths = [os.path.join(STATIC, f) for f in (files or ("title.js", "tools.js"))]
    out = subprocess.run(["node", "-e", script, json.dumps(paths), expr], capture_output=True, text=True, check=True,
                         timeout=30, env=dict(os.environ, TZ="UTC")).stdout
    return json.loads(out)


def section(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


class Wiring(unittest.TestCase):
    def test_served_and_loaded_before_the_page_script(self):
        html = read("index.html")
        self.assertIn('<script src="/static/tools.js" defer></script>', html)
        self.assertLess(html.index("/static/tools.js"), html.index("/static/app.js"))
        _, code, h = load_main().page(FakeRequest("GET", "/static/tools.js"))
        self.assertEqual((code, h["Content-Type"]), (200, "text/javascript; charset=utf-8"))
        tools = read("tools.js")
        for banned in ("innerHTML", "document.", "fetch(", "eval(", "localStorage", "sessionStorage"):
            self.assertNotIn(banned, tools)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class LastWorldReport(unittest.TestCase):
    """#8: while the server is off, the last report with its time; never a false "never played"."""
    W = {"name": "world", "mode": "survival", "difficulty": "hard", "hardcore": False, "seed": "", "mb": None, "played": None}

    def test_no_report_says_nothing_false(self):
        got = js("[worldMeta(%s, true, false, NOW), worldMeta(%s, false, false, NOW), worldsNote(null, NOW), diskText(null)]"
                 % (json.dumps(self.W), json.dumps(self.W)))
        # (no folder name: a world is known by its display name)
        self.assertEqual(got, ["survival \u00b7 hard", "",
                               "Last played and sizes show while the server is running.", "shows while the server is running"])
        for text in got:
            self.assertNotIn("never played", text)
            self.assertNotIn("unknown", text)

    def test_kept_report_shows_its_figures_and_time(self):
        w = dict(self.W, mb=1800, played=NOW - 3600)
        meta, note, disk = js("[worldMeta(%s, true, true, NOW), worldsNote({at: %d, live: false}, NOW), diskText({used_mb: 6100, total_mb: 20000})]"
                              % (json.dumps(w), NOW - 2700))
        self.assertEqual(meta, "survival \u00b7 hard \u00b7 played today \u00b7 1.8 GB")
        # the one place a folder shows: a folder found on the disk has no other name yet (owner only)
        self.assertEqual(js("worldMeta(%s, true, true, NOW)" % json.dumps(dict(w, found_on_disk=True))),
                         "survival \u00b7 hard \u00b7 played today \u00b7 1.8 GB \u00b7 folder world")
        self.assertRegex(note, r"^Last played and sizes as of yesterday 11:15( |\u202f)?PM \(the server is off\)\.$")
        self.assertEqual(disk, "6.1 GB of 20 GB")

    def test_live_report_needs_no_note_and_a_new_world_is_not_played_yet(self):
        self.assertEqual(js("[worldsNote({at: 5, live: true}, NOW), fmtAgo(null, true, NOW), fmtAsOf(%d, NOW).slice(0, 6)]" % (NOW + 60)),
                         ["", "not played yet", "today "])

    def test_page_draws_it(self):
        app, html = read("app.js"), read("index.html")
        fn = section(app, "function renderWorlds()", "\n}\n")
        self.assertIn("st.worlds_report", fn)
        self.assertIn('setText($("worldsNote"), st ? worldsNote(report) : "");', fn)
        self.assertIn('<p class="small asof" id="worldsNote"></p>', html)
        self.assertNotIn("never played", app + read("tools.js"))
        self.assertNotIn("size unknown", app + read("tools.js"))


class WorldsStatusLine(unittest.TestCase):
    """#5: what a delete or rename did is said in the Worlds pane, not on the Players tab."""

    def test_the_pane_has_its_own_status_line_under_the_buttons(self):
        pane = section(read("index.html"), 'id="pane-worlds"', 'id="pane-create"')
        self.assertIn('<p class="toast pane-say" id="wToast" role="status"></p>', pane)
        self.assertLess(pane.index('id="delBtn"'), pane.index('id="wToast"'))
        self.assertLess(pane.index('id="wToast"'), pane.index('id="delBox"'))   # above the boxes, so it shows while one is open

    def test_delete_and_rename_report_there_and_failures_stay(self):
        app = read("app.js")
        worlds = section(app, "let wSayTimer", "// ---------------------------------------------------------------- create")
        self.assertNotRegex(worlds, r"\btoast\(")                      # the Players pane's line is never used here
        self.assertIn('wSay(st.message || "Deleted.")', worlds)
        self.assertIn('wSay(st.message || "Renamed.")', worlds)
        self.assertIn("catch (e) { wSay(e.message, true); $(\"delConfirm\").disabled = !delTyped(); }", worlds)
        say = section(worlds, "function wSay(", "\n}\n")
        self.assertIn("if (msg && !isErr) wSayTimer = setTimeout(", say)   # only a success times out
        self.assertGreaterEqual(worlds.count('wSay("")'), 4)              # cleared by the next action: pick, play, rename, delete


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class WorldsList(unittest.TestCase):
    """#16: the rows say they are for picking, and the main button keeps one verb."""

    def test_one_verb_whatever_the_state(self):
        got = js('[playButton("Creative Build", false, true), playButton("Creative Build", false, false), '
                 'playButton("World", true, false), playButton("World", true, true)]')
        self.assertEqual(got, [{"text": "PLAY CREATIVE BUILD", "off": False}, {"text": "PLAY CREATIVE BUILD", "off": False},
                               {"text": "PLAY WORLD", "off": False}, {"text": "WORLD IS RUNNING", "off": True}])   # all capitals, like the rest of the button
        app = read("app.js")
        for old in ("PLAYING NOW", "START IT", "SWITCH & START", '"SWITCH"'):
            self.assertNotIn(old, app)

    def test_rows_are_marked_as_choices(self):
        app, html, css = read("app.js"), read("index.html"), read("app.css")
        self.assertIn('<p class="muted lead" id="worldsLead">Pick a world, then press the button.</p>', html)
        self.assertIn('<ul class="worlds" id="worldList" role="listbox" aria-labelledby="worldsLead">', html)
        fn = section(app, "function renderWorlds()", "\n}\n")
        self.assertIn('li.setAttribute("role", "option");', fn)
        self.assertIn('b.textContent = "FOUND ON DISK";', fn)
        # chosen = a filled mark and the yellow frame, not only a brighter border
        self.assertIn('.world.pick .wn::before {', css)
        self.assertIn('.world.pick[aria-selected="true"] .wn::before {', css)
        self.assertIn(".world:focus-visible { outline:", css)

    def test_disabled_delete_says_why_and_a_single_tab_has_no_tab_bar(self):
        app, html = read("app.js"), read("index.html")
        self.assertIn('<p class="small hide" id="delNote" data-can="world.delete">Switch to another world before deleting this one.</p>', html)
        self.assertIn('setCls($("delNote"), "hide", !(st && isCur));', app)
        self.assertIn('setCls(document.querySelector(".tabs"), "hide", tabs.length < 2);', app)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Confirmations(unittest.TestCase):
    """#6: stopping with people online, removing a player, making an operator and creating a
    world over a running one all ask first."""

    def test_the_questions(self):
        got = js('[stopWarning(2), stopWarning(1), switchWarning(2, "World"), removeWarning("RetroRita"), opWarning("BlockFan_42")]')
        self.assertEqual(got, [
            "2 players are online. Stopping saves the world and disconnects them.",
            "1 player is online. Stopping saves the world and disconnects them.",
            "2 players are online on World. They get a 30-second warning in chat, then the world is saved and they're disconnected.",
            "Remove RetroRita? They won't be able to join until someone adds them again.",
            "Make BlockFan_42 an operator? Operators can do anything in the game, including stopping the server."])

    def test_stop_asks_only_when_someone_is_playing(self):
        app, html = read("app.js"), read("index.html")
        stop = section(app, '$("stopBtn").onclick = () => {', "\n};\n")
        self.assertIn("if (!n) { doStop(); return; }", stop)               # nobody online: as before, at once
        self.assertIn('openScreen("confirmScreen"); $("confirmNo").focus(', stop)
        self.assertNotIn('call("POST"', stop)                              # the press itself sends nothing
        self.assertIn('$("confirmYes").onclick = () => { closeScreen(); doStop(); };', app)
        self.assertIn('const onlineNow = () => (st && st.status === "RUNNING" && st.ready ? (st.online || 0) : 0);', app)
        box = section(html, 'id="confirmScreen"', "</section>")
        self.assertIn('role="alertdialog" aria-modal="true"', html[html.index('id="confirmScreen"') - 80:html.index('id="confirmScreen"') + 120])
        self.assertIn(">STOP ANYWAY</button>", box)
        self.assertIn(">CANCEL</button>", box)
        # the title screen's own markup is untouched: the question is a screen of its own
        title = section(html, 'id="titleScreen"', "</main>")
        self.assertNotIn("confirm", title)

    def test_remove_and_make_operator_ask_in_the_row(self):
        app = read("app.js")
        fn = section(app, "function renderPlayers()", "\n}\n")
        self.assertIn('x.onclick = () => askPlayer(li, x, removeWarning(p.name), "REMOVE", "stop", () => playerAction("remove", p.name));', fn)
        self.assertIn('askPlayer(li, op, opWarning(p.name), "MAKE OPERATOR", "warn", () => playerAction("op", p.name))', fn)
        self.assertIn('p.op ? playerAction("deop", p.name) :', fn)        # taking rights away needs no question
        self.assertEqual(len(re.findall(r"playerAction\(\"(?:remove|op)\"", fn)), 2)   # and only inside the confirmed callbacks
        ask = section(app, "function askPlayer(", "\n}\n")
        self.assertIn("ok.onclick = () => { closeAsk(); run(); };", ask)
        self.assertIn("no.focus();", ask)
        self.assertNotIn("innerHTML", ask)

    def test_create_over_a_running_server_asks(self):
        app, html = read("app.js"), read("index.html")
        fn = section(app, "function submitCreate(confirmed) {", "\n}\n")
        ask = "if (!confirmed && (off || stopping || onlineNow() > 0)) {"
        self.assertIn(ask, fn)
        self.assertLess(fn.index(ask), fn.index("sendCreate(body, title);"))
        self.assertIn('"CREATE ANYWAY"', fn)
        self.assertIn('$("createConfirm").onclick = () => submitCreate(true);', app)
        self.assertIn('$("createForm").onsubmit = (e) => { e.preventDefault(); submitCreate(false); };', app)
        self.assertIn(">CREATE ANYWAY</button>", section(html, 'id="createWarn"', 'id="createBtn"'))

    def test_touch_targets(self):
        css = read("app.css")
        rule = section(css, "@media (pointer: coarse), (max-width: 520px) {\n  .player .btn", "\n}\n")
        self.assertIn(".player .btn { min-width: 40px; min-height: 40px; }", rule)
        self.assertIn(".warnbox .btn, .confirm-screen .btn { min-height: 40px; }", rule)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class DownloadWorld(unittest.TestCase):
    """#13: the .zip is of the current world, not of the backup picked in the list."""

    def test_its_own_block_away_from_the_backup_buttons(self):
        pane = section(read("index.html"), 'id="pane-backups"', 'id="pane-budget"')
        row = section(pane, '<div class="row-actions gap-below">', "</div>")
        self.assertNotIn("bZip", row)                                       # not beside BACK UP NOW / RESTORE
        block = section(pane, '<div class="block" data-can="backup.export">', "</div>")
        self.assertIn("<h3>DOWNLOAD THE CURRENT WORLD</h3>", block)
        self.assertIn('<button class="btn" id="bZip" type="button" disabled>', block)
        self.assertLess(pane.index('id="backupList"'), pane.index('id="bZip"'))
        self.assertEqual(pane.count(".zip"), 0)                             # nothing about it left for moderators, who can't make one
        self.assertEqual(pane.count("(.ZIP)"), 1)

    def test_says_what_it_is_and_why_it_is_off(self):
        run = {"status": "RUNNING", "agent": True, "running_world": "world"}
        got = js("[zipLine('World'), zipWhy(null), zipWhy({status: 'TERMINATED'}), zipWhy({status: 'RUNNING', agent: false}), zipWhy(%s)]"
                 % json.dumps(run))
        # Off, or still starting: it can be asked for (it is queued and the server started). See Queued below.
        self.assertEqual(got, ["A .zip of World as it is right now (not a backup). It is made on the server.",
                               "Waiting for the server's status.", "", "", ""])
        self.assertEqual(js("[zipWhy({status: 'STOPPING'}), zipWhy({status: 'TERMINATED', restoring: true})]"),
                         ["The server is stopping. Try again in a minute.", "A backup is being restored. Try again when that is done."])
        app = read("app.js")
        self.assertIn('setDis($("bZip"), zipBusy || !!zipId || !!why || !can("backup.export"));', app)
        self.assertNotIn('$("bZip").disabled', app)                         # one place decides


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class NewWorld(unittest.TestCase):
    """#15: no greyed-out block for a feature that doesn't exist; the name rule is there from the start."""

    def test_no_coming_soon_controls(self):
        pane = section(read("index.html"), 'id="pane-create"', 'id="pane-players"')
        for gone in ("COMING SOON", "fieldset", "VANILLA", "NEOFORGE", "MODRINTH", "(server version)"):
            self.assertNotIn(gone, pane)
        self.assertNotIn("fieldset.soon", read("app.css"))
        self.assertNotIn("coming later", read("app.js"))
        self.assertIn('id="profileNote"', pane)
        self.assertEqual(js('[newWorldLine("Forge 1.20.1"), newWorldLine("")]'),
                         ["New worlds use this server's Minecraft: Forge 1.20.1.", "New worlds use this server's Minecraft."])
        self.assertIn('setText($("profileNote"), newWorldLine(st && st.profile));', read("app.js"))

    def test_the_form_asks_for_a_name_and_never_a_folder(self):
        pane = section(read("index.html"), 'id="pane-create"', 'id="pane-players"')
        self.assertNotIn("wName", pane)
        self.assertNotRegex(pane, r"(?i)folder")
        self.assertIn('<span>WORLD NAME</span><input class="inp" id="wTitle"', pane)
        self.assertIn('aria-describedby="wTitleHint wTitleErr"', pane)
        self.assertLess(pane.index('id="wTitle"'), pane.index('id="wTitleHint"'))   # the rule is shown before a failed submit
        self.assertNotIn("nameProblem", read("tools.js") + read("app.js"))
        fn = section(read("app.js"), "function submitCreate(confirmed) {", "\n}\n")
        self.assertIn('!title ? "Give the world a name."', fn)
        self.assertNotIn("name:", section(read("app.js"), "function createFields() {", "\n}\n"))   # no folder is sent


class PlayersPane(unittest.TestCase):
    """#21: a refusal is said once, and an empty list says what that means."""

    def test_an_error_is_shown_once(self):
        app = read("app.js")
        fn = section(app, "async function playerAction(", "\n}\n")
        self.assertNotIn("toast(e.message", fn)                             # not on the green line as well
        self.assertIn('catch (e) { $("pToast").textContent = ""; $("pErr").textContent = e.message; return false; }', fn)
        self.assertIn('$("pErr").textContent = ""; render(); toast(st.message || "Saved.");', fn)

    def test_empty_list_and_plain_checkbox_wording(self):
        app, pane = read("app.js"), section(read("index.html"), 'id="pane-players"', 'id="pane-backups"')
        self.assertIn('const NO_PLAYERS = "Nobody is on the list yet, so nobody can join. Add a Minecraft username below.";', read("tools.js"))
        self.assertIn("if (st && Array.isArray(st.players) && !players.length) {", section(app, "function renderPlayers()", "\n}\n"))
        self.assertIn("Check that this Minecraft account exists</label>", pane)
        self.assertNotIn("Mojang", pane)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class EmptyStates(unittest.TestCase):
    """#22: Activity and Budget with nothing to show don't read like lost data."""

    def test_budget_without_a_figure(self):
        got = js('[budgetSpent({amount: 15, currency: "USD", spent_cents: null}), budgetSpent({amount: 15, currency: "USD", spent_cents: 450}), '
                 'budgetSpent({amount: 20, currency: "EUR", spent_cents: 0})]')
        self.assertEqual(got, ["No figure yet \u00b7 limit $15.00", "$4.50 of $15.00", "EUR 0.00 of EUR 20.00"])
        self.assertNotIn('"?"', read("app.js") + read("tools.js"))

    def test_activity_without_a_report(self):
        self.assertEqual(js("[activityEmpty(false), activityEmpty(true), HOURS_NOTE]"), [
            "Play history shows here while the server is running.",
            "No report from the server yet. Activity shows up about a minute after the server starts.",
            "Hours are a little lower than Google's bill (start-up time isn't counted)."])
        fn = section(read("app.js"), "function renderActivity()", "\n}\n")
        self.assertIn('$("aNote").textContent = activityEmpty(running());', fn)
        self.assertIn("!a && running()", fn)                                # redrawn when the server starts or stops
        self.assertNotIn("end of each boot", fn)


class RolesPane(unittest.TestCase):
    """#23: what moderators can and can't do is two short lists, and they agree with the server's table."""
    CAN = {"players": "add players", "stop": "stop the server", "world.switch": "switch, create and rename worlds",
           "world.create": "create", "world.rename": "rename", "backup.now": "take a backup",
           "backup.export": "download the current world", "logs": "Logs", "activity": "Activity",
           "waypoints.add": "drop pins on the map", "waypoints.edit": "change or remove any waypoint",
           "waypoints.remove": "remove any waypoint"}
    CANT = {"players.ops": "operators", "world.delete": "delete worlds",
            "backup.restore": "restore a backup", "budget.view": "see the budget",
            "budget.override": "start past the budget limit", "roles.view": "see or change this list",
            "roles.manage": "change this list", "queue.cancel.any": "cancel what someone else queued",
            "waypoints.presets.set": "change a world's waypoint presets",
            "map.spoilers.set": "change the map's settings", "map.positions.set": "change the map's settings"}

    def test_two_lists_that_match_what_the_server_allows(self):
        pane = section(read("index.html"), 'id="pane-roles"', "</section>")
        can = section(pane, "<h4>MODERATORS CAN</h4>", "</ul>")
        cant = section(pane, "<h4>MODERATORS CAN'T</h4>", "</ul>")
        main = load_main()
        for perm, words in self.CAN.items():
            self.assertTrue(main.may("moderator", perm), perm)
            self.assertIn(words, can)
        for perm, words in self.CANT.items():
            self.assertFalse(main.may("moderator", perm), perm)
            self.assertIn(words, cant)
        # every permission a moderator lacks is in the second list (a new owner-only one must be added here)
        self.assertEqual({p for p in main.PERMS if not main.may("moderator", p)} - {"world.adopt", "worlds.detail", "dns.error", "errors.detail", "chat.off"},
                         set(self.CANT))
        for li in re.findall(r"<li>(.*?)</li>", can + cant):
            self.assertLess(len(li.split()), 14, li)                        # short lines, not one 60-word sentence

    def test_setup_line_names_the_real_steps(self):
        pane = section(read("index.html"), 'id="pane-roles"', "</section>")
        for text in ("<code>moderator_emails</code>", "<code>terraform.tfvars</code>", "Test users", "<code>./scripts/tf.sh apply</code>",
                     "press <b>Sign in</b> (the G in the top-right corner)"):
            self.assertIn(text, pane)
        self.assertNotIn("Moderator sign-in", pane)                         # that button is gone (one link, Google decides the role)
        self.assertNotIn("test user of the Google sign-in app", pane)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PlainWords(unittest.TestCase):
    """#14: words a new moderator or owner doesn't have to guess at."""

    def test_tools_text(self):
        html = read("index.html")
        tools = section(html, 'id="ownerScreen"', "</section>")
        for old in ("allowlist", "OP = operator commands", "Snapshots of the whole world disk", "UNLOCKED", ">AGENT<",
                    "settings agent", "and an apply", "whole world disk"):
            self.assertNotIn(old, tools)
        for new in ("Only these players can join (Minecraft calls this the whitelist).",
                    "<b>OP</b> makes someone an operator: they can use every command.",
                    "Copies of all your worlds. One is made only when something changed.",
                    'data-src="agent" aria-pressed="false">SETTINGS</button>',
                    "Settings: what the server did with changes made on this page",
                    "raise <code>world_disk_gb</code> in <code>terraform.tfvars</code> and run <code>./scripts/tf.sh apply</code>"):
            self.assertIn(new, tools)

    def test_rows_chips_and_setup_hints(self):
        got = js('[backupMeta({mb: 2200, live: true, ready: true}, "World"), backupMeta({mb: null, live: false, ready: false}, ""), '
                 "budgetChip(false), budgetChip(true), BUDGET_FULL, BUDGET_REOPEN, friendsNote(false), friendsNote(true)]")
        self.assertEqual(got, [
            "world: World \u00b7 2.2 GB \u00b7 made while the server was running",
            "made while the server was off \u00b7 still saving...",
            "OPEN", "CLOSED (BUDGET)",
            "At 100% the server stops and friends see RESTING until next month.",
            "To reopen for everyone: raise budget_amount in terraform.tfvars and run ./scripts/tf.sh apply.",
            "Friends can start the current world only. To let them switch worlds: set friends_can_switch_worlds = true "
            "in terraform.tfvars and run ./scripts/tf.sh apply.",
            "Friends can also switch worlds (friends_can_switch_worlds = true in terraform.tfvars)."])
        app = read("app.js")
        for old in ("the page closes", "Raise budget_amount and apply", "taken while off (exact)", '"UNLOCKED"',
                    "(friends_can_switch_worlds = false)"):
            self.assertNotIn(old, app)

    def test_only_the_owner_is_pointed_at_logs(self):
        main = load_main()
        main.print = lambda *a, **k: None   # _backup_fail logs what it was given
        self.assertEqual(main.with_detail("It broke.", "apply_failed", "owner"), "It broke. Details: journalctl -u mc-agent on the VM.")
        self.assertEqual(main.with_detail("It broke.", "apply_failed", "moderator"), "It broke. Tell the owner.")
        self.assertEqual(main.with_detail("Later.", "players_later", "moderator"), "Later.")   # nothing to look up: unchanged
        code, body = main._backup_fail(main.BackupError("x", "failed"), "moderator")
        self.assertEqual((code, body["error"]), (502, "The backup service couldn't do that. Tell the owner."))
        self.assertEqual(main._backup_fail(main.BackupError("x", "failed"), "owner")[1]["error"],
                         "The backup service couldn't do that. Check the mc-backup function's logs.")
        self.assertEqual(main._backup_fail(main.BackupError("x", "too_soon"), "moderator")[1]["error"], main.BACKUP_ERRORS["too_soon"])
        for text in list(main.AGENT_ERRORS.values()) + list(main.BACKUP_ERRORS.values()):
            self.assertNotRegex(text, r"journalctl|function's logs")           # never in what everyone gets


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class WhichMinecraft(unittest.TestCase):
    """#7: the version and the mod loader come from the configuration and are named in How to join."""

    def test_label_and_step(self):
        forge = {"mc": {"type": "FORGE", "version": "1.20.1"}}
        cases = [forge, dict(forge, version="Minecraft 1.20.1", status="RUNNING"), {"mc": {"type": "VANILLA", "version": "1.21.4"}},
                 {"mc": {"type": "PAPER", "version": "1.21.4"}}, {"mc": {"type": "FABRIC", "version": ""}, "version": "Minecraft 1.21"},
                 {"mc": {"type": "VANILLA", "version": ""}}, {"mc": {"type": "<b>", "version": "1.20.1<img>"}}, {}]
        got = js("JSON.parse(%s).map((s) => [mcLabel(s), mcStepNote(s)])" % json.dumps(json.dumps(cases)))
        forge_step = " 1.20.1 (this server uses Forge: install Forge 1.20.1, and ask the owner which mods you need)"
        self.assertEqual(got, [
            ["Minecraft 1.20.1 \u00b7 Forge", forge_step],
            ["Minecraft 1.20.1 \u00b7 Forge", forge_step],                       # the same once it runs: Forge doesn't vanish
            ["Minecraft 1.21.4", ", version 1.21.4"],
            ["Minecraft 1.21.4", ", version 1.21.4"],                          # Paper takes a plain game
            ["Minecraft 1.21 \u00b7 Fabric", " 1.21 (this server uses Fabric: install Fabric 1.21, and ask the owner which mods you need)"],
            ["Minecraft", ""], ["Minecraft", ""], ["Minecraft", ""]])
        self.assertEqual(js("mcLabel(null)"), "")

    def test_server_sends_it_to_everyone_from_the_configuration(self):
        from helpers import FRIEND, FakeCompute
        main = load_main()
        main.ping_cached = lambda host, port: None
        main._api = FakeCompute(main)
        out, code, _ = main.page(FakeRequest("GET", "/api/status", FRIEND))
        self.assertEqual((code, json.loads(out)["mc"]), (200, {"type": "FORGE", "version": "1.20.1"}))
        odd = load_main(MC_TYPE="forge; rm", MC_VERSION="LATEST")
        self.assertEqual(odd.MC_NEEDS, {"type": "", "version": ""})

    def test_page_uses_it(self):
        app, html = read("app.js"), read("index.html")
        self.assertIn('setText($("versionText"), mcLabel(st));', app)
        self.assertNotIn("st.version || st.profile", app)
        help_ = section(html, 'id="helpScreen"', "</section>")
        self.assertEqual(help_.count('Open Minecraft <b>Java Edition</b><span class="mcNeed"></span>. Go to <b>Multiplayer</b>.'), 2)
        self.assertNotIn("bottom left", help_)
        self.assertIn('"mc"', re.search(r"const SNAP_KEYS = \[(.*?)\];", app, re.S).group(1))   # drawn at once on a reload too


class YourCharacter(unittest.TestCase):
    """#17: USE says whether the skin was found, once the lookup has answered."""

    def test_the_answer_waits_for_the_lookup(self):
        with open(os.path.join(ROOT, "design", "v2-character", "live", "post.js"), encoding="utf-8") as f:
            post = f.read()
        self.assertNotIn("If your skin can be shown", post + read("character.js"))
        self.assertIn('return found ? "Found " + name + "\'s skin. Press DONE to see it."', post)
        self.assertIn("so you're still the explorer. Check the spelling", post)
        handler = section(post, 'el("meForm").addEventListener("submit"', "\n});")
        self.assertIn("Promise.resolve(entry && entry.done).then(() => { if (asked === meAsked)", handler)   # a later USE wins
        self.assertIn('el("meNote").textContent = "Looking for " + n + "\'s skin...";', handler)
        with open(os.path.join(ROOT, "design", "v2-character", "src", "actors.js"), encoding="utf-8") as f:
            self.assertIn("e.done = loadSkin(key);", f.read())
        self.assertIn("meResult(n, !!(entry && entry.parts))", read("character.js"))   # the built file has it

    def test_scene_labels_read_at_once(self):
        scene = section(read("index.html"), 'id="sceneScreen"', "</section>")
        self.assertIn('<span>MOVEMENT</span><div class="opts" data-key="motion">', scene)
        self.assertIn('<button class="btn" data-v="animate">ON</button><button class="btn" data-v="reduced">LESS</button>', scene)
        self.assertIn('<span>WALKING CHARACTER</span><div class="opts" data-key="character">', scene)
        for old in ("ANIMATE", "REDUCED", "WALK AROUND"):
            self.assertNotIn(old, scene)


class HowToJoinFirstTimers(unittest.TestCase):
    """#19: the two most common first-time failures are answered in both variants."""

    def test_both_variants_cover_them(self):
        help_ = section(read("index.html"), 'id="helpScreen"', "</section>")
        for cls in ("ip-only", "name-only"):
            steps = re.findall(r"<li>(.*?)</li>", section(help_, '<ol class="%s">' % cls, "</ol>"))
            self.assertEqual(steps[0], "You need <b>Minecraft: Java Edition</b> on a computer, with your own account.", cls)
            self.assertIn("press <b>Start server</b>", steps[1])
        tip = re.search(r'<p class="tipbox"><b>Can\'t connect.*?</p>', help_).group(0)   # no variant class: everyone sees it
        self.assertIn("The server sleeps when nobody is playing. Come back to this page, press <b>Start server</b> and wait for <b>READY</b>.", tip)
        self.assertIn("body.has-name .name-only.inline { display: inline; }", read("app.css"))

    def test_operator_commands_start_closed_for_everyone(self):
        app = read("app.js")
        self.assertIn('$("helpBtn").onclick = () => { $("opsBox").open = false; openScreen("helpScreen"); };', app)
        self.assertNotIn('$("opsBox").open = staff()', app)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class SigninRunsOut(unittest.TestCase):
    """#20: when the hour is up the tools don't just vanish, and signing in again returns to them."""

    def test_expired_only_when_this_tab_had_the_tools(self):
        owner, friend = {"role": "owner", "signin": {"state": "ok"}}, {"role": "friend", "signin": {"state": "invalid"}}
        steps = [("fresh", None, friend), ("had", {"staff": True, "expired": False}, friend),
                 ("still", {"staff": True, "expired": True}, friend), ("back", {"staff": True, "expired": True}, owner),
                 # the real-life order: the cookie is gone before the token is judged invalid, so the server says "needed"
                 ("cookie gone", {"staff": True, "expired": False}, {"role": "friend", "signin": {"state": "needed"}}),
                 ("wrong account", {"staff": True, "expired": False}, {"role": "friend", "signin": {"state": "denied"}}),
                 ("moderator", {"staff": False, "expired": False}, {"role": "moderator", "signin": {"state": "ok"}})]
        got = js("JSON.parse(%s).map((c) => signinWatch(c[1], c[2]))" % json.dumps(json.dumps(steps)))
        self.assertEqual(got, [{"staff": False, "expired": False}, {"staff": True, "expired": True}, {"staff": True, "expired": True},
                               {"staff": True, "expired": False}, {"staff": True, "expired": True},
                               {"staff": False, "expired": False}, {"staff": True, "expired": False}])
        # a friend who never had the tools sees "needed" all day: never "expired"
        self.assertEqual(js('signinWatch({staff:false,expired:false}, {role:"friend",signin:{state:"needed"}})'), {"staff": False, "expired": False})
        # SIGN OUT is told apart by resetting the state itself, before the server answers "needed"
        out = section(read("app.js"), '$("signOutBtn").onclick', "refresh();")
        self.assertIn("signedOut = { staff: false, expired: false }; signingOut = true;", out)
        self.assertLess(out.index("signingOut = true"), out.index('call("POST", "/api/signout"'))
        watch = section(read("app.js"), "function watchSignin()", "\n}\n")
        # a status answer from before the sign-out can't bring the notice up; and the notice goes once signed in again
        self.assertIn("if (signingOut) { signedOut = { staff: false, expired: false }; if (!staff()) signingOut = false; }", watch)
        self.assertIn('if (before && !signedOut.expired && $("msgLine").textContent === SIGNED_OUT_TEXT) say("");', watch)
        self.assertEqual(js("SIGNED_OUT_TEXT"), "Signed out after an hour. Sign in again to get your tools back.")

    def test_the_user_stays_where_they_are(self):
        app, html, css = read("app.js"), read("index.html"), read("app.css")
        render = section(app, "function render() {", "function renderRoles")
        self.assertIn('setCls(document.body, "expired", signedOut.expired);', render)
        self.assertIn("&& !signedOut.expired) document.querySelector('.tabs .btn[data-tab=\"worlds\"]').click();", render)   # not thrown back to Worlds
        self.assertIn("if (signedOut.expired && !before && !seq) say(SIGNED_OUT_TEXT, true);", app)                       # said on the sign, once
        box = section(html, 'id="expiredBox"', "</div>")
        self.assertIn("Signed out after an hour. Sign in again to get your tools back.", box)
        self.assertIn('<button class="btn go" id="expiredSignin" type="button">SIGN IN AGAIN</button>', box)
        self.assertIn('$("expiredSignin").onclick = () => $("gSignBtn").click();', app)   # still the one way to Google, on a press
        self.assertLess(html.index('id="ownerScreen"'), html.index('id="expiredBox"'))
        self.assertIn('setCls($("ownerBtn"), "hide", !(staff() || signedOut.expired));', render)                           # the tools button doesn't vanish
        self.assertNotIn("body.expired .owner-only", css)
        self.assertIn("body.expired #ownerScreen .tabs, body.expired #ownerScreen .pane { display: none !important; }", css)
        self.assertIn("#expiredBox", css)
        self.assertNotIn("id=\"expiredBox\" class", html)
        # hidden unless expired: .warnbox is display none until .on, and only body.expired shows this one
        self.assertIn('<div class="warnbox calm" id="expiredBox" role="alert">', html)

    def test_back_from_google_reopens_the_tools_tab(self):
        app = read("app.js")
        go = section(app, "async function goSignin()", "\n}\n")
        self.assertLess(go.index("hideKey()"), go.index("keepPlace();"))
        self.assertLess(go.index("keepPlace();"), go.index("location.assign(r.url);"))
        keep = section(app, "function keepPlace()", "\n}\n")
        self.assertIn('sessionStorage.setItem("mc-back", tab.dataset.tab)', keep)      # a tab name only, this tab only
        self.assertNotRegex(keep, r"\bKEY\b|localStorage")
        back = section(app, "function resumeTools()", "\n}\n")
        self.assertIn('sessionStorage.removeItem("mc-back");', back)                   # once
        self.assertIn("if (!tab || !staff()) return;", back)
        self.assertIn("(!b.dataset.can || can(b.dataset.can))", back)                  # only a tab this account may use
        self.assertIn("signedOut = { staff: false, expired: false }; signingOut = true;", section(app, '$("signOutBtn").onclick', "refresh();"))


class TouchTargets(unittest.TestCase):
    """#24: on touch screens nothing tappable in the menu screens is under 40 px (measured in a
    headless phone-size browser; this pins the rule that does it)."""

    def test_menu_screens_have_a_40px_floor_on_touch(self):
        css = read("app.css")
        rule = css[css.index("/* ---------- touch targets (UX #24)"):]
        self.assertIn("@media (pointer: coarse), (max-width: 520px) {", rule)
        floor = section(rule, ".menu-screen .btn,", "}")
        for sel in (".menu-screen .btn", ".menu-screen .minibtn", ".menu-screen .linkbtn", ".menu-screen .inp",
                    ".menu-screen summary", ".menu-screen .check"):
            self.assertIn(sel, floor)
        self.assertIn("min-height: 40px;", floor)
        # only the menu screens: the title screen and its sign are laid out elsewhere
        self.assertNotRegex(rule, r"\.title-screen|\.plaque|\.corner|\.loading-screen")

    def test_log_search_placeholder_fits_a_phone(self):
        self.assertIn('placeholder="Search" aria-label="Search these log lines"', read("index.html"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Keyboard(unittest.TestCase):
    """#25: the scene is not the first Tab stop, the tools tabs are real tabs, Tab stays in an open menu."""

    def test_scene_comes_after_the_menu_and_shows_its_focus(self):
        html, css = read("index.html"), read("app.css")
        self.assertLess(html.index('id="titleScreen"'), html.index('<canvas id="scene" tabindex="0"'))
        self.assertLess(html.index('id="confirmScreen"'), html.index('<canvas id="scene" tabindex="0"'))   # after every screen
        self.assertIn("canvas#scene:focus-visible { outline: 3px solid #fff3b0;", css)
        # it still paints behind the screens: they have a z-index, the canvas has none
        self.assertRegex(css, r"\.screen \{ position: fixed; inset: 0; display: none; z-index: 5; \}")
        self.assertNotRegex(re.search(r"canvas#scene \{[^}]*\}", css).group(0), r"z-index")

    def test_tools_tabs_are_tabs(self):
        html, app, css = read("index.html"), read("app.js"), read("app.css")
        bar = section(html, '<div class="tabs" role="tablist" aria-label="Tools">', "</div>")
        self.assertEqual((bar.count('role="tab"'), bar.count('aria-selected="true"'), bar.count('aria-selected="false" tabindex="-1"')), (9, 1, 8))
        self.assertNotIn("aria-pressed", bar)
        self.assertIn('x.setAttribute("aria-selected", x === t ? "true" : "false"); x.tabIndex = x === t ? 0 : -1;', app)
        self.assertIn('pane.setAttribute("role", "tabpanel"); pane.setAttribute("aria-labelledby", t.id);', app)
        self.assertIn('.btn[aria-pressed="true"], .btn[aria-selected="true"] {', css)   # the chosen tab looks as before
        got = js('[nextTab("ArrowRight", 0, 8), nextTab("ArrowRight", 7, 8), nextTab("ArrowLeft", 0, 8), nextTab("Home", 5, 8), '
                 'nextTab("End", 2, 8), nextTab("a", 2, 8), nextTab("ArrowRight", -1, 8), nextTab("ArrowRight", 0, 1)]')
        self.assertEqual(got, [1, 0, 7, 0, 7, -1, -1, 0])

    def test_tab_stays_inside_an_open_menu(self):
        app = read("app.js")
        trap = section(app, "// Tab stays inside an open menu screen", "\n});")
        self.assertIn('document.querySelector(".menu-screen.on, .map-screen.on")', trap)
        self.assertIn("const inside = scr.contains(at) || chat.contains(at);", trap)   # the chat bar is part of the round
        self.assertIn("if (!inside || (!e.shiftKey && at === last)) { e.preventDefault(); first.focus(); }", trap)
        self.assertIn("else if (e.shiftKey && at === first) { e.preventDefault(); last.focus(); }", trap)
        self.assertIn("el.tabIndex >= 0 && el.getClientRects().length", trap)   # only what can take focus and is shown


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class RememberedKey(unittest.TestCase):
    """The page key is remembered per device once it has worked: the bare address then opens the
    page, with the key put back in the fragment. Run against tools.js's keyKeeper with a fake
    browser: two storages and an address whose fragment can be replaced."""

    SIM = """
(() => {
  const store = () => { const m = {}; return { m, get: (k) => m[k] || "", set: (k, v) => { m[k] = v; }, del: (k) => { delete m[k]; } }; };
  const device = store();                                   // survives every visit below
  let tab = store(), fragment = "", log = [];
  // One page load: `link` is the key in the address ("" for the bare address); `sameTab` keeps the tab's storage.
  const visit = (link, sameTab) => {
    if (!sameTab) tab = store();
    fragment = link ? "#k=" + link : "";
    const k = keyKeeper({ link, tab, device, setFragment: (f) => { fragment = f; } });
    return k;
  };
  const snap = (k) => ({ key: k.key, from: k.from, fragment, device: device.m["mc-key"] || "", remembered: k.remembered() });
  const out = {};
  %s
  return out;
})()
"""

    def sim(self, body):
        return js(self.SIM % body)

    def test_first_visit_keeps_the_key_only_once_it_has_worked(self):
        got = self.sim("""
  let k = visit("good-key"); out.before = snap(k);
  k.accepted(); out.after = snap(k);
""")
        self.assertEqual(got["before"], {"key": "good-key", "from": "link", "fragment": "#k=good-key", "device": "", "remembered": False})
        self.assertEqual(got["after"], {"key": "good-key", "from": "link", "fragment": "#k=good-key", "device": "good-key", "remembered": True})

    def test_bare_address_revisit_uses_it_and_puts_it_back_in_the_fragment(self):
        got = self.sim("""
  visit("good-key").accepted();
  let k = visit(""); out.revisit = snap(k);                 // a new tab, the address without #k
  out.nothing = snap((() => { delete device.m["mc-key"]; return visit(""); })());
""")
        self.assertEqual(got["revisit"], {"key": "good-key", "from": "device", "fragment": "#k=good-key", "device": "good-key", "remembered": True})
        self.assertEqual(got["nothing"], {"key": "", "from": "", "fragment": "", "device": "", "remembered": False})   # never visited: NO KEY, as before

    def test_a_rejected_stored_key_is_cleared(self):
        got = self.sim("""
  visit("old-key").accepted();
  let k = visit(""); k.rejected(); out.stored = snap(k);    // the server answers 404 for the kept key
  out.next = snap(visit(""));
  visit("good-key").accepted();
  k = visit("typo-key"); k.rejected(); out.typo = snap(k);  // a wrong link doesn't cost the device its good key
  k = visit("new-key"); k.accepted(); out.renewed = snap(k);   // a renewed link replaces the kept one
""")
        self.assertEqual(got["stored"], {"key": "old-key", "from": "device", "fragment": "", "device": "", "remembered": False})
        self.assertEqual(got["next"]["key"], "")
        self.assertEqual((got["typo"]["device"], got["typo"]["fragment"]), ("good-key", "#k=typo-key"))
        self.assertEqual(got["renewed"]["device"], "new-key")
        app = read("app.js")
        bad = section(app, "function badLink()", "\n}\n")
        self.assertIn("KEYS.rejected();", bad)
        self.assertIn('setText($("statusText"), "LINK NOT VALID");', bad)
        self.assertIn("if (e.status === 404) { badLink(); return; }", app)

    def test_google_round_trip_still_works(self):
        got = self.sim("""
  let k = visit("good-key"); k.accepted();
  // hideKey() in app.js, on the way to Google: the tab keeps the key and the address is stripped
  tab.set("mc-k", k.key); fragment = "";
  out.away = { fragment, tab: tab.m["mc-k"] };
  k = visit("", true); out.back = snap(k);                   // Google sends the browser back to the bare address
  delete device.m["mc-key"];
  out.backWithoutDevice = snap(visit("", true));            // (a browser that keeps nothing per device: the tab's copy is enough)
""")
        self.assertEqual(got["away"], {"fragment": "", "tab": "good-key"})
        self.assertEqual(got["back"], {"key": "good-key", "from": "tab", "fragment": "#k=good-key", "device": "good-key", "remembered": True})
        self.assertEqual((got["backWithoutDevice"]["key"], got["backWithoutDevice"]["from"]), ("good-key", "tab"))
        # app.js: hideKey is as it was (strip the address, keep it for the tab, check both), and it runs before leaving
        app = read("app.js")
        hide = section(app, "function hideKey()", "\n}\n")
        self.assertIn('sessionStorage.setItem("mc-k", KEY)', hide)
        self.assertIn('history.replaceState(null, "", location.pathname)', hide)
        self.assertIn('return location.hash === "" && location.search === "" && !location.href.includes(KEY);', hide)

    def test_forget_this_link_on_this_device(self):
        got = self.sim("""
  let k = visit("good-key"); k.accepted(); k.forget(); out.forgot = snap(k);
  k.accepted(); out.stillForgotten = snap(k);               // the next poll in this tab doesn't put it back
  out.sameTabReload = (() => { const r = visit("good-key", true); r.accepted(); return snap(r); })();
  out.later = snap(visit(""));
""")
        self.assertEqual(got["forgot"], {"key": "good-key", "from": "link", "fragment": "#k=good-key", "device": "", "remembered": False})
        self.assertEqual(got["stillForgotten"]["device"], "")
        self.assertEqual(got["sameTabReload"]["device"], "")
        self.assertEqual(got["later"]["key"], "")                 # the bare address needs the full link again
        scene = section(read("index.html"), 'id="sceneScreen"', "</section>")
        self.assertIn('<button class="linkbtn" id="forgetKeyBtn" type="button">FORGET THIS LINK ON THIS DEVICE</button>', scene)
        self.assertIn('$("forgetKeyBtn").onclick = () => { KEYS.forget();', read("app.js"))

    def test_never_in_a_query_string_never_logged_and_bounded(self):
        app, tools = read("app.js"), read("tools.js")
        keeper = section(tools, "function keyKeeper(env)", "\n}\n")
        self.assertIn('env.setFragment("#k=" + encodeURIComponent(key));', keeper)
        self.assertNotIn("?", keeper.replace("? \"link\"", "").replace("? \"tab\"", "").replace("? \"device\"", "").replace("? k : \"\"", ""))
        self.assertIn("history.replaceState(null, \"\", location.pathname + location.search + f)", app)   # only ever appended as the fragment
        self.assertNotRegex(app + tools, r"console\.(log|info|warn|error|debug)")
        self.assertNotRegex(app, r"[?&]k=")
        long = "x" * 257
        got = self.sim('out.k = snap(visit(%s)); device.m["mc-key"] = %s; out.d = snap(visit(""));' % (json.dumps(long), json.dumps(long)))
        self.assertEqual((got["k"]["key"], got["d"]["key"]), ("", ""))  # the server refuses longer keys anyway; nothing oversized is used or restored
        # the key goes to the server only in the X-Key header of same-origin requests
        self.assertEqual(len(re.findall(r'"X-Key": KEY', app)), 2)
        snap = section(app, "function saveSnap", "function loadSnap")
        self.assertNotRegex(snap, r"\bKEYS?\b")


class PastedLink(unittest.TestCase):
    def test_a_different_link_pasted_into_an_open_tab_is_used(self):
        app = read("app.js")
        on = section(app, 'addEventListener("hashchange"', "});")
        self.assertIn('const k = new URLSearchParams(location.hash.slice(1)).get("k") || "";', on)
        self.assertIn("if (k && k !== KEY) location.reload();", on)       # only for another key; the page's own replaceState fires no hashchange


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Names(unittest.TestCase):
    """A world is known by its display name: unique, and what is typed to confirm."""
    WORLDS = [{"name": "world", "title": "World"}, {"name": "2026-12-24-ice-run", "title": "Ice Run"}]

    def test_taken_whatever_the_capitals_and_spaces(self):
        got = js("[%s].map((t) => nameTaken(%s, t))" % (", ".join(json.dumps(t) for t in ("Ice Run", " ice  RUN ", "Ice", "World", "")),
                                                        json.dumps(self.WORLDS)))
        self.assertEqual(got, [True, True, False, True, False])
        self.assertEqual(js("nameTaken(%s, 'ice run', '2026-12-24-ice-run')" % json.dumps(self.WORLDS)), False)   # its own name
        self.assertEqual(js("NAME_TAKEN"), "Another world is already called that. Pick a different name.")
        self.assertEqual(js("NAME_TAKEN"), load_main().TITLE_TAKEN)

    def test_typed_to_confirm(self):
        got = js("[typedName('Ice Run', 'Ice Run'), typedName(' ice run ', 'Ice Run'), typedName('2026-12-24-ice-run', 'Ice Run'), "
                 "typedName('Ice', 'Ice Run'), typedName('', ''), typedName('', 'Ice Run')]")
        self.assertEqual(got, [True, True, False, False, False, False])

    def test_lookalikes_are_the_same_name_here_as_on_the_server(self):
        main = load_main()
        pairs = [("Spring Build", "\uff33\uff50\uff52\uff49\uff4e\uff47 Build"), ("fire", "\ufb01re"), (" A  b ", "a\u00a0B"),
                 ("Caf\u00e9", "Cafe\u0301"), ("x\u00b2", "X2"), ("Spring", "Sprang"), ("Ice Run", "Ice  Run "), ("a", "b")]
        got = js("%s.map(([a, b]) => sameName(a, b))" % json.dumps(pairs))
        self.assertEqual(got, [main.title_key(a) == main.title_key(b) for a, b in pairs])
        self.assertEqual(got, [True, True, True, True, True, False, True, False])

    def test_the_page_never_shows_a_folder_for_a_world_in_the_settings(self):
        html, app = read("index.html"), read("app.js")
        for pane in ("pane-worlds", "pane-create", "pane-backups"):
            text = re.sub(r"<[^>]+>", " ", section(html, 'id="%s"' % pane, '<div class="pane"' if pane != "pane-backups" else 'id="pane-budget"'))
            self.assertNotRegex(text, r"(?i)folder", pane)
        for gone in ("renFolder", "delFolder", "wNameHint"):
            self.assertNotIn(gone, html + app)
        self.assertIn("Type its name to confirm.", html)
        self.assertIn("Type the current world's name (", html)
        self.assertIn('$("bWorldName").textContent = worldTitle(st, st.world);', app)
        self.assertIn("const delTyped = () => typedName($(\"delInput\").value, worldTitle(st, selected));", app)
        ren = section(app, '$("renBox").onsubmit', "\n};\n")
        self.assertIn('!title.trim() ? "Give the world a name."', ren)
        self.assertIn("nameTaken(st && st.worlds, title, selected) ? NAME_TAKEN", ren)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Queued(unittest.TestCase):
    """Asked for while the server is off: one question, then a line that says what is waiting."""

    def test_the_questions(self):
        self.assertEqual(js("[OFF_ASK.create, OFF_ASK.zip]"),
                         ["The server is off. Start it and create the world when it's ready?",
                          "The server is off. Start it and zip the world when it's ready?"])
        self.assertEqual(js("[zipOff({status: 'TERMINATED'}), zipOff({status: 'RUNNING'}), zipOff({status: 'STAGING'}), zipOff(null)]"),
                         [True, False, False, False])

    def test_the_lines(self):
        got = js("[['create', 'waiting'], ['create', 'running'], ['create', 'failed'], ['create', 'stopping'], ['export', 'waiting'], ['export', 'running']]"
                 ".map(([k, s]) => queuedLine(k, {title: 'Spring Build', state: s}))")
        self.assertEqual(got[0], ["Queued: create world \u201cSpring Build\u201d \u2014 runs when the server is up.", True, "CANCEL"])
        self.assertEqual(got[1], ["Creating world \u201cSpring Build\u201d now.", False, ""])
        self.assertTrue(got[2][0].startswith("Couldn't create \u201cSpring Build\u201d: "))
        self.assertEqual(got[2][1:], [True, "REMOVE"])
        self.assertEqual(got[3][1:], [True, "CANCEL"])
        self.assertIn("Keep this page open", got[3][0])
        self.assertEqual(got[4], ["Queued: download of \u201cSpring Build\u201d \u2014 runs when the server is up.", True, "CANCEL"])
        self.assertEqual(got[5][1], False)
        # somebody else's: the line without a CANCEL (only whoever asked, or the owner, cancels)
        self.assertEqual(js("queuedLine('create', {title: 'Spring Build', state: 'waiting', cancel: false})"),
                         ["Queued: create world \u201cSpring Build\u201d \u2014 runs when the server is up.", False, ""])
        self.assertEqual(js("queuedLine('export', {title: 'World', state: 'waiting', cancel: true})")[1:], [True, "CANCEL"])
        self.assertEqual(js("[queuedLine('create', {title: 'X', state: 'dropped', why: 'its author is no longer a moderator'}), queuedLine('export', {title: 'X', state: 'dropped'})]"),
                         [["Dropped: create world \u201cX\u201d \u2014 its author is no longer a moderator.", False, ""],
                          ["Dropped: download of \u201cX\u201d \u2014 its author is no longer a moderator.", False, ""]])
        self.assertEqual(load_main().DROPPED_WHY, "its author is no longer a moderator")

    def test_the_list_shows_it_as_queued_not_running(self):
        got = js("[playButton('Spring Build', true, true, true), playButton('Spring Build', true, true, false), playButton('Spring Build', true, false, true)]")
        self.assertEqual(got, [{"text": "SPRING BUILD IS BEING MADE", "off": True}, {"text": "SPRING BUILD IS RUNNING", "off": True},
                               {"text": "PLAY SPRING BUILD", "off": False}])
        self.assertIn('b.className = "badge queued"; b.textContent = "QUEUED";', read("app.js"))

    def test_the_page_asks_once_and_keeps_the_form_until_the_server_says_yes(self):
        app = read("app.js")
        send = section(app, "async function sendCreate(body, title) {", "\n}\n")
        self.assertIn('catch (e) { $("createErr").textContent = errText(e); }', send)
        # the draft and the form go only after the answer; a refusal leaves both
        self.assertLess(send.index("if (!answer) { refresh(); return; }"), send.index('draftPut("create", null); resetCreate();'))
        self.assertLess(send.index('await call("POST", "/api/world/create", body)'), send.index('beginSeq("create", answer.created, true, title)'))
        self.assertIn("if (creating || !st) return;", section(app, "function submitCreate(confirmed) {", "\n}\n"))   # no double send
        html = read("index.html")
        self.assertIn('<ul class="queue hide" id="queueList" aria-label="Waiting for the server"></ul>', html)
        self.assertLess(html.index('id="queueList"'), html.index('<div class="tabs" role="tablist"'))   # above the tabs: seen from every tab
        q = section(app, "function renderQueue() {", "\n}\n")
        self.assertIn('if (!changed("queue", rows)) return;', q)   # an idle page changes nothing
        self.assertNotIn("innerHTML", q)
        cancel = section(app, "async function cancelQueued(kind, item, btn) {", "\n}\n")
        self.assertIn('call("POST", "/api/world/create/cancel", { name: item.name })', cancel)
        self.assertIn('call("POST", "/api/backups/export/cancel", { id: item.id })', cancel)

    def test_download_asks_when_off_and_is_remembered_by_its_id_only(self):
        app = read("app.js")
        self.assertIn('if (!zipOff(st)) { askZip(); return; }', app)
        self.assertIn('setText($("zipWarnText"), OFF_ASK.zip);', app)
        keep = section(app, "function zipKeep(id) {", "\n}\n")
        self.assertIn('localStorage.setItem("mc-zip", JSON.stringify({ id, at: zipAt }))', keep)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Drafts(unittest.TestCase):
    """What was being typed is kept in the browser, per form and per person, until saved or discarded."""
    AT = NOW * 1000

    def clean(self, form, v):
        return js("cleanDraft(%s, %s, NOW)" % (json.dumps(form), json.dumps(v)))

    def test_keys_are_per_person_and_per_form(self):
        self.assertEqual(js("[draftKey('0123abcd0123abcd', 'create'), draftKey('fedcba9876543210', 'rename')]"),
                         ["mc-draft:0123abcd0123abcd:create", "mc-draft:fedcba9876543210:rename"])
        sync = section(read("app.js"), "function syncDrafts() {", "\n}\n")
        # the answer to an action carries no id: the forms are not emptied for that
        self.assertIn("const who = !st || !st.role ? draftWho : staff() ? id || draftWho : null;", sync)

    def test_only_known_fields_of_the_right_kind_come_back(self):
        d = {"at": self.AT - 5000, "title": "Spring Build", "seed": "glacier", "mode": "creative", "hardcore": True,
             "difficulty": 3, "extra": "x", "level_type": "y" * 99}
        self.assertEqual(self.clean("create", d), {"title": "Spring Build", "seed": "glacier", "mode": "creative", "hardcore": True})
        self.assertEqual(self.clean("rename", {"at": self.AT, "name": "world", "title": "Home"}), {"name": "world", "title": "Home"})
        self.assertEqual(self.clean("player", {"at": self.AT, "name": "Steve_01"}), {"name": "Steve_01"})

    def test_old_odd_or_empty_is_nothing(self):
        month = 31 * 86400000
        for form, v in (("create", {"at": self.AT - month, "title": "Old"}), ("create", {"title": "no time"}),
                        ("create", {"at": self.AT + 10 * 60000, "title": "from the future"}), ("create", {"at": self.AT}),
                        ("create", None), ("create", "text"), ("create", [1]), ("email", {"at": self.AT, "email": "a@b.c"}),
                        ("player", {"at": self.AT, "name": "x" * 17})):
            self.assertIsNone(self.clean(form, v), (form, v))

    def test_a_form_at_its_defaults_is_not_a_draft(self):
        got = js("[draftWorthKeeping('create', {title: '', seed: '', mode: 'survival', difficulty: 'normal', level_type: 'normal', hardcore: false}),"
                 " draftWorthKeeping('create', {title: 'S'}), draftWorthKeeping('create', {title: '', mode: 'creative'}),"
                 " draftWorthKeeping('rename', {name: 'world', title: ''}), draftWorthKeeping('player', {name: ''}), draftWorthKeeping('player', {name: 'St'})]")
        self.assertEqual(got, [False, True, True, False, False, True])

    def test_the_page_keeps_them_in_local_storage_and_never_an_email(self):
        app = read("app.js")
        put = section(app, "function draftPut(form, d) {", "\n}\n")
        self.assertIn("localStorage.setItem(draftKey(draftWho, form)", put)
        self.assertIn("localStorage.removeItem(draftKey(draftWho, form))", put)
        self.assertEqual(sorted(set(re.findall(r'draft(?:Put|Get)\("(\w+)"', app))), ["create", "player", "rename"])
        self.assertNotRegex(js("JSON.stringify(DRAFT_FIELDS)"), r"(?i)e-?mail|key|token")
        sync = section(app, "function syncDrafts() {", "\n}\n")
        self.assertIn("if (who === draftWho) return;", sync)             # only when the person changes: an idle page changes nothing
        self.assertIn("if (draftWho) { resetCreate();", sync)            # the last person's text leaves the forms
        # cleared after a successful save, and by an explicit discard
        self.assertIn('draftPut("rename", null); $("renDraft").classList.add("hide"); $("renBox").classList.remove("on"); render(); wSay(st.message || "Renamed.");', app)
        self.assertIn('$("createDiscard").onclick = () => { draftPut("create", null); resetCreate();', app)
        self.assertIn('$("renCancel").onclick = () => { draftPut("rename", null);', app)
        self.assertIn('{ $("pName").value = ""; draftPut("player", null); }', app)


def server_waypoints():
    """functions/waypoints.py: the server's rules, which the page's words must match."""
    import sys
    if os.path.join(ROOT, "functions") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "functions"))
    import waypoints
    return waypoints


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class WaypointPresets(unittest.TestCase):
    """Server settings > Map > WAYPOINT PRESETS (owner): the +words of a world. The rules are
    the server's (functions/waypoints.py); the page only answers before the round trip."""
    OWNED = "{player}'s "

    def problem(self, presets):
        return js("presetProblem(%s)" % json.dumps(presets))

    def test_an_icon_or_display_the_server_would_refuse_is_said_first(self):
        wp = server_waypoints()
        icons = json.dumps(list(wp.ICONS))
        says = "+camp: pick one of the icons, and Normal or Prominent."
        for bad in (["camp", "boat", "normal", "camp"], ["camp", "star", "big", "camp"], ["camp", "star", "", "camp"], ["camp", "", "normal", "camp"]):
            self.assertEqual(js("presetProblem(%s, %s)" % (json.dumps([bad]), icons)), says, bad)
            self.assertIsNone(wp.clean_presets([bad]), bad)
        self.assertEqual(js("presetProblem(%s, %s)" % (json.dumps([["camp", "star", "prominent", "camp"]]), icons)), "")
        self.assertIn("presetProblem(preEdit, MAP_WP_ICON_IDS)", open(os.path.join(STATIC, "app.js")).read())

    def test_the_starting_seven_are_the_servers(self):
        wp = server_waypoints()
        self.assertEqual(js("PRESET_START"), [list(p) for p in wp.DEFAULT_PRESETS])
        self.assertEqual(js("[PRESET_MAX, PRESET_OWNED]"), [wp.MAX_PRESETS, wp.OWNED])
        self.assertEqual(len(js("PRESET_START")), 7)
        self.assertEqual(js("PRESET_START[0]"), ["home", "home", "prominent", "{player}'s home"])
        self.assertEqual(self.problem(js("PRESET_START")), "")
        self.assertEqual(wp.clean_presets(js("PRESET_START")), js("PRESET_START"))
        # The hint under the form says the same numbers as the rules.
        hint = section(read("index.html"), '<p class="small" id="preHint">', "</p>")
        self.assertIn("A word is 1 to 12 small letters or numbers.", hint)
        self.assertIn("A name is up to %d letters, numbers, spaces, - _ or '" % wp.PRESET_NAME_MAX, hint)

    def test_what_is_wrong_with_a_list_is_what_the_server_would_refuse(self):
        wp = server_waypoints()
        one = lambda word="shop", name="shop": [[word, "star", "normal", name]]
        twelve = [["w%d" % i, "gem", "normal", "place %d" % i] for i in range(12)]
        good = [[], js("PRESET_START"), twelve, one("a"), one("0"), one("abcdefghijkl"), one("x9"), one(name="Bob's-place_2"),
                one(name=self.OWNED + "home"), one(name="x" * 20), one(name=self.OWNED + "x" * 20), one(name="a  b"), one(name="  shop  "),
                one(name=self.OWNED + " den"), one(name="big"), one("bigger"), one("home") + one("home2")]
        bad = [twelve + one(), one(""), one("Home"), one("SHOP"), one("ho me"), one("home!"), one("+home"), one("abcdefghijklm"), one("caf\u00e9"),
               one("big"), one("normal"), one("shop") + one("shop"), js("PRESET_START") + one("home"),
               one(name=""), one(name="   "), one(name="bad/name"), one(name="<b>x</b>"), one(name="a+b"), one(name="tab\there"), one(name="caf\u00e9"),
               one(name="x" * 21), one(name=self.OWNED + "x" * 21), one(name=self.OWNED), one(name=self.OWNED.strip()),
               one(name="my " + self.OWNED + "home"), one(name="{player}"), one(name="{Player}'s home"), one(name="{player}'shome"),
               one(name=self.OWNED + self.OWNED + "home")]
        for presets in good:
            self.assertEqual(self.problem(presets), "", presets)
            self.assertIsNotNone(wp.clean_presets(presets), presets)
        for presets in bad:
            self.assertTrue(self.problem(presets), presets)
            self.assertIsNone(wp.clean_presets(presets), presets)
        # The words: which preset, and what the rule is.
        self.assertEqual(self.problem(twelve + one()), "At most 12 presets.")
        self.assertEqual(self.problem(one("Home")), '"Home": a word is 1 to 12 small letters or numbers.')
        self.assertEqual(self.problem(one("")), "A word is 1 to 12 small letters or numbers.")
        self.assertEqual(self.problem(one("big")), "+big already sets the display. Pick another word.")
        self.assertEqual(self.problem(one("normal")), "+normal already sets the display. Pick another word.")
        self.assertEqual(self.problem(one("shop") + one("shop")), "There are two presets with the word shop.")
        self.assertEqual(self.problem(one(name="x" * 21)), "+shop: a name is 1 to 20 letters, numbers, spaces, - _ or ', and may start with {player}'s.")
        self.assertEqual(self.problem(js("PRESET_START") + one(name="<b>")), "+shop: a name is 1 to 20 letters, numbers, spaces, - _ or ', and may start with {player}'s.")   # the first thing wrong

    def test_a_name_is_sent_as_the_server_keeps_it(self):
        wp = server_waypoints()
        names = ["shop", "  cow   pen ", self.OWNED + "home", self.OWNED + "  big   house ", "a  -  b", "x" * 20]
        mine = js("%s.map(presetName)" % json.dumps(names))
        self.assertEqual(mine, ["shop", "cow pen", "{player}'s home", "{player}'s big house", "a - b", "x" * 20])
        theirs = [wp.clean_presets([["w", "pin", "normal", n]])[0][3] for n in names]
        self.assertEqual(mine, theirs)
        self.assertEqual(wp.clean_presets([["w", "pin", "normal", n] for n in mine][:1]), [["w", "pin", "normal", "shop"]])    # and it is the same sent twice
        self.assertEqual(js("%s.map(presetName)" % json.dumps(mine)), mine)
        # A tab or a line break at an end is not a space to the server; what the page sends has neither.
        for name in ("\tshop", "shop\n", self.OWNED + "home\t"):
            sent = js("presetName(%s)" % json.dumps(name))
            self.assertEqual(self.problem([["w", "pin", "normal", name]]), "")
            self.assertIsNotNone(wp.clean_presets([["w", "pin", "normal", sent]]), name)
            self.assertNotRegex(sent, r"[\t\n]")

    def test_the_line_that_says_what_a_player_gets(self):
        self.assertEqual(js("presetTry(PRESET_START[0], 'mossy_fox')"), '!save +home makes "mossy_fox\'s home": home icon, prominent.')
        self.assertEqual(js("presetTry(['shop', 'gem', 'normal', '  corner   shop '], 'mossy_fox')"), '!save +shop makes "corner shop": gem icon, normal.')
        self.assertEqual(js("presetTry(['den', 'home', 'normal', \"{player}'s {player}\"], 'a')"), '!save +den makes "a\'s {player}": home icon, normal.')   # only the start stands for the player

    def test_only_the_owner_is_offered_the_editor(self):
        html, css, app = read("index.html"), read("app.css"), read("app.js")
        self.assertIn('<button class="btn" id="preBtn" type="button" data-can="waypoints.presets.set">WAYPOINT PRESETS...</button>', html)
        self.assertIn('<form class="warnbox calm" id="preBox" novalidate data-can="waypoints.presets.set">', html)
        self.assertIn("[data-can]:not(.can) { display: none !important; }", css)          # what hides both from everyone else
        self.assertIn('document.querySelectorAll("[data-can]").forEach((el) => setCls(el, "can", can(el.dataset.can)));', app)
        # Offered for a world of the settings whose presets the server sent (it sends them to the owner only).
        # (On the Map tab, for the world chosen there: tests/test_mapsettings.py.)
        self.assertIn('function msWorlds() { return ((st && st.worlds) || []).filter((w) => !w.found_on_disk); }', app)
        self.assertIn('const n = w && Array.isArray(w.presets) ? w.presets.length : -1;', app)
        self.assertIn('setDis($("preBtn"), n < 0);', app)
        form = section(html, '<form class="warnbox calm" id="preBox"', "</form>")
        for part in ('id="preList"', 'id="preAdd" type="button"', 'id="preCount"', 'id="preTry"', '<p class="err" id="preErr" role="status"></p>',
                     'id="preSave" type="submit"', 'id="preReset" type="button"', 'id="preCancel" type="button"'):
            self.assertIn(part, form, part)
        self.assertNotRegex(form, r"(?i)\son\w+=|javascript:|<script|style=")           # nothing inline: the policy allows none

    def test_words_and_names_reach_the_page_as_values_and_text(self):
        app = read("app.js")
        block = section(app, "// Waypoint presets (owner)", '$("delConfirm").onclick')
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", ".style", "setAttribute(\"style\"", "localStorage"):
            self.assertNotIn(banned, block)
        self.assertNotIn("innerHTML", read("map.js"))
        self.assertNotIn("innerHTML", read("maptools.js"))
        # A word and a name are an input's value; an icon's and a display's names are option text.
        self.assertIn('const e = document.createElement("input"); e.className = "inp " + cls; e.value = val; e.maxLength = max;', block)
        self.assertIn('const o = document.createElement("option"); o.value = v; o.textContent = text; e.append(o);', block)
        self.assertIn('e.setAttribute("aria-label", label); e.dataset.pre = i + ":" + at;', block)       # a row's number and a field's: never a word
        self.assertIn('setText($("preName"), worldTitle(st, preWorld));', block)
        self.assertIn('setText($("preErr"), bad);', block)
        self.assertIn('setText($("preTry"),', block)
        self.assertIn('} catch (ex) { setText($("preErr"), ex.message); }', block)                       # what the server refuses, in its words, as text
        # Every way text gets out of this block: .value, .textContent, setText, an aria-label.
        writes = set(re.findall(r"\.(textContent|innerText|value|className|title|placeholder|href|src|id|name|type) = ", block))
        self.assertEqual(writes, {"textContent", "value", "className", "type"})
        self.assertEqual(sorted(set(re.findall(r'setAttribute\("([a-z-]+)"', block))), ["aria-label", "role"])
        # What the server sent is read as untrusted before it is edited: only lists of four strings.
        self.assertIn("preEdit = w.presets.filter((p) => Array.isArray(p) && p.length === 4 && p.every((f) => typeof f === \"string\")).map((p) => p.slice());", block)
        self.assertIn("(MAP_WP_ICONS[icon] || MAP_WP_ICONS.pin).forEach(", block)                        # an icon the page doesn't know is drawn as the flag

    def test_saving_sends_the_whole_list_to_the_one_route(self):
        app = read("app.js")
        block = section(app, "// Waypoint presets (owner)", '$("delConfirm").onclick')
        self.assertIn('st = await call("POST", "/api/world/presets", { name: preWorld, presets: preEdit.map((p) => [p[0], p[1], p[2], presetName(p[3])]) });', block)
        self.assertEqual(app.count("/api/world/presets"), 1)
        self.assertEqual(block.count('call("'), 1)                                # nothing is sent until SAVE PRESETS
        save = section(block, '$("preBox").onsubmit', "\n};")
        # A list with something wrong is not sent, and the box stays with what was typed.
        self.assertLess(save.index("if (presetProblem(preEdit)) { presetsSay(); return; }"), save.index('call("POST"'))
        self.assertLess(save.index('call("POST"'), save.index('$("preBox").classList.remove("on"); render(); msSay(st.message || "Presets saved.");'))
        self.assertIn('$("preReset").onclick = () => { preEdit = PRESET_START.map((p) => p.slice()); paintPresets(); };', block)
        self.assertIn('setDis($("preAdd"), preEdit.length >= PRESET_MAX);', block)
        self.assertIn('$("preCancel").onclick = presetsShut;', block)
        # The page's scripts load in this order, and the editor draws with the map's own icons only when it is opened.
        html = read("index.html")
        self.assertLess(html.index("/static/tools.js"), html.index("/static/app.js"))
        self.assertIn("/static/maptools.js", html)
