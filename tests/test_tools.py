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
        self.assertEqual(got, ["survival \u00b7 hard \u00b7 folder world", "folder world",
                               "Last played and sizes show while the server is running.", "shows while the server is running"])
        for text in got:
            self.assertNotIn("never played", text)
            self.assertNotIn("unknown", text)

    def test_kept_report_shows_its_figures_and_time(self):
        w = dict(self.W, mb=1800, played=NOW - 3600)
        meta, note, disk = js("[worldMeta(%s, true, true, NOW), worldsNote({at: %d, live: false}, NOW), diskText({used_mb: 6100, total_mb: 20000})]"
                              % (json.dumps(w), NOW - 2700))
        self.assertEqual(meta, "survival \u00b7 hard \u00b7 played today \u00b7 1.8 GB \u00b7 folder world")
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
        self.assertIn("catch (e) { wSay(e.message, true); $(\"delConfirm\").disabled = $(\"delInput\").value !== selected; }", worlds)
        say = section(worlds, "function wSay(", "\n}\n")
        self.assertIn("if (msg && !isErr) wSayTimer = setTimeout(", say)   # only a success times out
        self.assertGreaterEqual(worlds.count('wSay("")'), 4)              # cleared by the next action: pick, play, rename, delete


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class WorldsList(unittest.TestCase):
    """#16: the rows say they are for picking, and the main button keeps one verb."""

    def test_one_verb_whatever_the_state(self):
        got = js('[playButton("Creative Build", false, true), playButton("Creative Build", false, false), '
                 'playButton("World", true, false), playButton("World", true, true)]')
        self.assertEqual(got, [{"text": "PLAY Creative Build", "off": False}, {"text": "PLAY Creative Build", "off": False},
                               {"text": "PLAY World", "off": False}, {"text": "World IS RUNNING", "off": True}])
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


if __name__ == "__main__":
    unittest.main()
