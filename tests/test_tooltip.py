"""The themed tooltip: one element in the page's style for every help text (`data-tip`), in
place of the browser's own grey `title` box. placeTip (tools.js) and themeTooltips (controls.js)
are run here with node, the second against a small stand-in for the browser's document; the real
browser check is design/v2-character/tests/tips.mjs."""
import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import ROOT
from test_static import contrast, css_color

STATIC = os.path.join(ROOT, "functions", "static")


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


# A stand-in for the parts of the browser themeTooltips uses. `fire` sends an event to what it
# listens for; `tick` runs the pending timer (the short wait before a hover shows).
BROWSER = """
const listeners = {}, on = (t, f) => { (listeners[t] = listeners[t] || []).push(f); };
const fire = (type, e) => (listeners[type] || []).forEach((f) => f(e || {}));
let pending = null, watched = null, gone = null;
globalThis.setTimeout = (f) => { pending = f; return 1; };
globalThis.clearTimeout = () => { pending = null; };
const tick = () => { const f = pending; pending = null; if (f) f(); };
globalThis.IntersectionObserver = class { constructor(cb) { gone = cb; } observe(e) { watched = e; } unobserve() { watched = null; } };
let reworded = null, rewordWatch = null;   // the MutationObserver on the shown thing's data-tip
globalThis.MutationObserver = class { constructor(cb) { reworded = cb; } observe(e, o) { rewordWatch = { e, o }; } disconnect() { rewordWatch = null; } };
const tip = { style: {}, attrs: {}, hidden: false, textContent: "", offsetWidth: 200, offsetHeight: 30, setAttribute(k, v) { this.attrs[k] = v; },
  closest: () => null, contains: (t) => t === tip || t === tipText };
const tipText = { closest: () => null };   // the words inside the tooltip
globalThis.document = { getElementById: () => null, createElement: () => tip, body: { appendChild() {} }, addEventListener: on,
  documentElement: { clientWidth: 1280, clientHeight: 800 } };
globalThis.addEventListener = on;
// kind: "button" (takes the focus, a control) or "plain" (a chart day, a badge)
function thing(words, kind, more) {
  const a = Object.assign({ "data-tip": words }, more || {});
  const e = { isConnected: true, a, keyboard: true, box: { left: 600, top: 400, right: 680, bottom: 430 },
    getAttribute: (k) => (k in a ? a[k] : null), setAttribute: (k, v) => { a[k] = String(v); }, removeAttribute: (k) => { delete a[k]; },
    hasAttribute: (k) => k in a, closest: (sel) => (sel === "[data-tip]" && a["data-tip"] ? e : null),
    matches: (sel) => (sel === ":focus-visible" ? e.keyboard : kind === "button"), getBoundingClientRect: () => e.box };
  return e;
}
const other = { closest: () => null };   // somewhere on the page with no help text
themeTooltips();
const shown = () => (tip.hidden ? null : tip.textContent);
const key = (k) => fire("keydown", { key: k });
const tabTo = (e) => { key("Tab"); fire("focusin", { target: e }); };   // the focus arrives with the Tab key
const over = (e, type) => fire("pointerover", { target: e, pointerType: type || "mouse" });
const reword = (e, words) => { e.a["data-tip"] = words; if (rewordWatch && rewordWatch.e === e) reworded([{ target: e }]); };   // as the browser tells the observer
"""


def run(body):
    script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
for (const f of JSON.parse(process.argv[1])) vm.runInContext(fs.readFileSync(f, "utf8"), ctx);
console.log(JSON.stringify(vm.runInContext(process.argv[2], ctx)));
"""
    paths = [os.path.join(STATIC, f) for f in ("tools.js", "controls.js")]
    expr = "(() => {" + BROWSER + "const out = {};" + body + "; return out; })()"
    res = subprocess.run(["node", "-e", script, json.dumps(paths), expr], capture_output=True, text=True, timeout=30)
    if res.returncode:
        raise AssertionError(res.stderr)
    return json.loads(res.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Placement(unittest.TestCase):
    def place(self, box, w=200, h=30, vw=1280, vh=800):
        return run("out.p = placeTip(%s, %d, %d, %d, %d)" % (json.dumps(box), w, h, vw, vh))["p"]

    def test_above_and_centred_when_there_is_room(self):
        self.assertEqual(self.place({"left": 600, "top": 400, "right": 680, "bottom": 430}), {"side": "above", "left": 540, "top": 360})

    def test_below_when_there_is_no_room_above(self):
        p = self.place({"left": 600, "top": 10, "right": 680, "bottom": 54})   # the corner buttons at the top of the title screen
        self.assertEqual((p["side"], p["top"]), ("below", 64))

    def test_never_off_the_right_or_left_edge(self):
        right = self.place({"left": 1226, "top": 10, "right": 1270, "bottom": 54})       # the sun, top right
        self.assertEqual(right["left"] + 200, 1280 - 6)
        left = self.place({"left": 4, "top": 300, "right": 30, "bottom": 320})
        self.assertEqual(left["left"], 6)

    def test_a_phone_width_window(self):
        for box in ({"left": 336, "top": 10, "right": 380, "bottom": 54}, {"left": 8, "top": 700, "right": 382, "bottom": 740}):
            p = self.place(box, w=280, h=48, vw=390, vh=844)
            self.assertGreaterEqual(p["left"], 6)
            self.assertLessEqual(p["left"] + 280, 390 - 6)
            self.assertGreaterEqual(p["top"], 6)
            self.assertLessEqual(p["top"] + 48, 844 - 6)

    def test_below_when_asked_and_there_is_room(self):
        box = {"left": 440, "top": 460, "right": 840, "bottom": 504}       # BACK, with the status line just above it
        self.assertEqual(run("out.p = placeTip(%s, 280, 46, 1280, 800, 'below')" % json.dumps(box))["p"], {"side": "below", "left": 500, "top": 514})
        low = {"left": 440, "top": 740, "right": 840, "bottom": 784}
        self.assertEqual(run("out.p = placeTip(%s, 280, 46, 1280, 800, 'below')" % json.dumps(low))["p"]["side"], "above")   # no room under it

    def test_very_long_text_is_kept_inside_the_window(self):
        # as tall and wide as the CSS lets it get on a phone (max-width 100vw - 12px, max-height 100vh - 12px)
        for box in ({"left": 336, "top": 10, "right": 380, "bottom": 54}, {"left": 8, "top": 800, "right": 382, "bottom": 840}):
            p = run("out.p = placeTip(%s, 378, 832, 390, 844)" % json.dumps(box))["p"]
            self.assertEqual((p["left"], p["top"]), (6, 6))
        p = run("out.p = placeTip({left: 100, top: 300, right: 140, bottom: 320}, 280, 600, 1280, 800)")["p"]   # taller than the room on either side
        self.assertGreaterEqual(p["top"], 6)
        self.assertLessEqual(p["top"] + 600, 800 - 6)

    def test_no_room_either_way_stays_on_the_screen(self):
        p = self.place({"left": 100, "top": 20, "right": 200, "bottom": 70}, w=200, h=60, vw=400, vh=90)
        self.assertGreaterEqual(p["top"], 6)
        self.assertLessEqual(p["top"] + 60, 90 - 6 + 0)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Behaviour(unittest.TestCase):
    def test_the_tooltip_element(self):
        got = run("out.t = { id: tip.id, cls: tip.className, role: tip.attrs.role, hidden: tip.hidden }")["t"]
        self.assertEqual(got, {"id": "tip", "cls": "tip", "role": "tooltip", "hidden": True})

    def test_hover_shows_after_a_moment_and_leaving_hides(self):
        got = run("""
const b = thing("Back to the title screen. The server keeps starting.", "button");
over(b); out.atOnce = shown(); tick(); out.after = shown(); out.at = [tip.style.left, tip.style.top];
over(other); out.graceOnLeaving = shown(); tick(); out.left = shown();   // a moment, then gone
over(b); over(other); tick(); out.passedOver = shown();           // crossed without stopping: never shown
over(b); tick(); fire("pointerout", { pointerType: "mouse", relatedTarget: null }); out.leftWindow = shown();
""")
        self.assertEqual(got, {"atOnce": None, "after": "Back to the title screen. The server keeps starting.", "at": ["540px", "360px"],
                               "graceOnLeaving": "Back to the title screen. The server keeps starting.", "left": None, "passedOver": None, "leftWindow": None})

    def test_the_pointer_can_move_onto_the_tooltip(self):
        """WCAG 1.4.13: the tooltip can be hovered, and nothing but the visitor closes it."""
        got = run("""
const b = thing("Only the owner can make operators", "button");
over(b); tick();
over(other); over(tipText); tick(); out.onTheTooltip = shown();       // across the gap and onto it: the pending hide is called off
out.linkedMeanwhile = b.a["aria-describedby"];
over(b); tick(); out.backOnTheButton = shown();
over(tip); tick(); tick(); tick(); out.noTimeout = shown();           // stays as long as the pointer does
over(other); out.leavingBoth = shown(); tick(); out.leftBoth = shown();
over(tip); tick(); out.tooltipAloneOpensNothing = shown();            // hidden: nothing to be on
over(b); tick(); over(tip); fire("keydown", { key: "Escape" }); out.escOnTooltip = shown();
over(tip); tick(); out.staysQuiet = shown();
""")
        words = "Only the owner can make operators"
        self.assertEqual(got, {"onTheTooltip": words, "linkedMeanwhile": "tip", "backOnTheButton": words, "noTimeout": words, "leavingBoth": words,
                               "leftBoth": None, "tooltipAloneOpensNothing": None, "escOnTooltip": None, "staysQuiet": None})
        css = read("app.css")
        rule = re.search(r"\n\.tip \{([^}]*)\}", css).group(1)
        self.assertNotIn("pointer-events", rule)                       # it takes the pointer
        tips = read("controls.js")[read("controls.js").index("function themeTooltips()"):]
        self.assertIn("hoverEl = anchor && tip.contains(e.target) ? anchor : find(e.target);", tips)
        self.assertEqual(len(re.findall(r"setTimeout\(", tips)), 1)    # the one short wait (show / hide on a pointer move): no timer ever closes it otherwise

    def test_a_long_tooltip_scrolled_in_itself_stays(self):
        got = run("""
const b = thing("Operator", "button");
over(b); tick(); fire("scroll", { target: tip }); out.ownScroll = shown();
fire("scroll", { target: other }); out.pageScroll = shown();
""")
        self.assertEqual(got, {"ownScroll": "Operator", "pageScroll": None})

    def test_text_follows_when_it_changes_while_shown(self):
        got = run("""
const b = thing("Back to the title screen. The server keeps starting.", "button");
out.idle = rewordWatch === null;                                       // nothing is watched while no tooltip shows
over(b); tick(); out.watching = [rewordWatch.e === b, rewordWatch.o.attributes, rewordWatch.o.attributeFilter];
b.box = { left: 100, top: 400, right: 180, bottom: 430 };
reword(b, "Back to the title screen"); out.changed = shown(); out.movedWithIt = tip.style.left;
reword(b, ""); out.emptied = shown(); out.unlinked = b.a["aria-describedby"] || null; out.stopped = rewordWatch === null;
reword(b, "Again"); over(other); tick(); over(b); tick(); out.again = shown();
const l = thing("Scene", "button", { "aria-label": "Scene settings" });
over(l); tick(); out.linked = l.a["aria-describedby"]; reword(l, "Scene settings"); out.nowSameAsLabel = l.a["aria-describedby"] || null;
""")
        self.assertEqual(got, {"idle": True, "watching": [True, True, ["data-tip", "data-tip-side"]], "changed": "Back to the title screen",
                               "movedWithIt": "40px", "emptied": None, "unlinked": None, "stopped": True, "again": "Again",
                               "linked": "tip", "nowSameAsLabel": None})

    def test_keyboard_focus_shows_at_once_and_blur_hides(self):
        got = run("""
const b = thing("Scene settings", "button");
tabTo(b); out.focus = shown(); fire("focusout", { target: b }); out.blur = shown();
key("ArrowRight"); fire("focusin", { target: b }); out.arrow = shown(); fire("focusout", { target: b });
// the page moves the focus itself (a screen opens after Enter or a click): nothing pops up over it
key("Enter"); fire("focusin", { target: b }); out.afterEnter = shown(); fire("focusout", { target: b });
key("Tab"); fire("pointerdown", { target: other, pointerType: "mouse" }); fire("focusin", { target: b }); out.afterPress = shown(); fire("focusout", { target: b });
fire("focusin", { target: b }); out.pageLoad = shown(); fire("focusout", { target: b });
b.keyboard = false; tabTo(b); out.notFocusVisible = shown();
""")
        self.assertEqual(got, {"focus": "Scene settings", "blur": None, "arrow": "Scene settings", "afterEnter": None, "afterPress": None,
                               "pageLoad": None, "notFocusVisible": None})

    def test_escape_hides_until_the_pointer_or_focus_leaves(self):
        got = run("""
const b = thing("Operator", "button"), c = thing("Scene settings", "button");
over(b); tick(); fire("keydown", { key: "Escape" }); out.esc = shown();
over(b); tick(); out.stillOnIt = shown();
over(other); over(b); tick(); out.cameBack = shown();
fire("keydown", { key: "a" }); out.otherKey = shown();
over(other); tabTo(c); fire("keydown", { key: "Escape" }); out.escFocus = shown();
fire("focusout", { target: c }); tabTo(c); out.focusAgain = shown();
""")
        self.assertEqual(got, {"esc": None, "stillOnIt": None, "cameBack": "Operator", "otherKey": "Operator", "escFocus": None, "focusAgain": "Scene settings"})

    def test_a_press_scrolling_and_resizing_hide_it(self):
        got = run("""
const b = thing("Operator", "button");
over(b); tick(); fire("pointerdown", { target: b, pointerType: "mouse" }); out.press = shown();
over(other); over(b); tick(); fire("scroll"); out.scroll = shown();
over(other); over(b); tick(); fire("resize"); out.resize = shown();
""")
        self.assertEqual(got, {"press": None, "scroll": None, "resize": None})

    def test_linked_on_hover_as_on_focus(self):
        got = run("""
const g = thing("Owner or moderator? Sign in with Google", "button", { "aria-label": "Sign in with Google" });
over(g); out.beforeItShows = g.a["aria-describedby"] || null; tick(); out.hover = g.a["aria-describedby"];
over(other); tick(); out.afterHover = g.a["aria-describedby"] || null;
const day = thing("Dec 12: 3 sessions", "plain");
fire("pointerdown", { target: day, pointerType: "touch" }); out.tap = day.a["aria-describedby"];
fire("pointerdown", { target: other, pointerType: "touch" }); out.afterTap = day.a["aria-describedby"] || null;
over(g); tick(); fire("keydown", { key: "Escape" }); out.afterEscape = g.a["aria-describedby"] || null;
""")
        self.assertEqual(got, {"beforeItShows": None, "hover": "tip", "afterHover": None, "tap": "tip", "afterTap": None, "afterEscape": None})

    def test_added_to_a_description_the_thing_already_has(self):
        got = run("""
const m = thing("Help", "button", { "aria-describedby": "modErr  hint" });
over(m); tick(); out.shown = m.a["aria-describedby"];
reword(m, "More help"); out.notTwice = m.a["aria-describedby"];
m.a["aria-describedby"] = "modErr hint tip other";                    // the page changed it meanwhile
over(other); tick(); out.hidden = m.a["aria-describedby"];
const t = thing("Help", "button", { "aria-describedby": "tip" });      // (already there: not doubled, and taken out with the tooltip)
over(t); tick(); out.already = t.a["aria-describedby"]; over(other); tick(); out.alreadyAfter = t.a["aria-describedby"] || null;
const s = thing("Scene settings", "button", { "aria-label": "Scene settings", "aria-describedby": "x" });
over(s); tick(); out.sameAsLabel = s.a["aria-describedby"]; over(other); tick(); out.sameAsLabelAfter = s.a["aria-describedby"];
""")
        self.assertEqual(got, {"shown": "modErr hint tip", "notTwice": "modErr hint tip", "hidden": "modErr hint other", "already": "tip",
                               "alreadyAfter": None, "sameAsLabel": "x", "sameAsLabelAfter": "x"})

    def test_linked_with_aria_describedby_only_while_it_shows(self):
        got = run("""
const g = thing("Owner or moderator? Sign in with Google", "button", { "aria-label": "Sign in with Google" });
const s = thing("Scene settings", "button", { "aria-label": "Scene settings" });        // the label says it already
const m = thing("Help", "button", { "aria-describedby": "modErr" });                    // has a description of its own
tabTo(g); out.shown = g.a["aria-describedby"]; fire("focusout", { target: g }); out.hidden = g.a["aria-describedby"] || null;
tabTo(s); out.sameAsLabel = s.a["aria-describedby"] || null; fire("focusout", { target: s });
tabTo(m); out.keepsItsOwn = m.a["aria-describedby"]; fire("focusout", { target: m }); out.stillItsOwn = m.a["aria-describedby"];
""")
        self.assertEqual(got, {"shown": "tip", "hidden": None, "sameAsLabel": None, "keepsItsOwn": "modErr tip", "stillItsOwn": "modErr"})

    def test_touch_no_tooltip_on_buttons_a_tap_shows_one_on_other_things(self):
        got = run("""
const b = thing("Back to the title screen. The server keeps starting.", "button"), day = thing("Dec 12: 3 sessions", "plain");
over(b, "touch"); tick(); out.hoverByFinger = shown();
fire("pointerdown", { target: b, pointerType: "touch" }); tick(); out.tapButton = shown();
fire("pointerdown", { target: day, pointerType: "touch" }); out.tapDay = shown();
fire("pointerdown", { target: day, pointerType: "touch" }); out.tapAgain = shown();
fire("pointerdown", { target: day, pointerType: "touch" }); fire("pointerdown", { target: other, pointerType: "touch" }); out.tapElsewhere = shown();
""")
        self.assertEqual(got, {"hoverByFinger": None, "tapButton": None, "tapDay": "Dec 12: 3 sessions", "tapAgain": None, "tapElsewhere": None})

    def test_goes_when_the_thing_it_describes_goes(self):
        got = run("""
const b = thing("Operator", "button");
tabTo(b); out.watching = watched === b;
gone([{ target: b, isIntersecting: false }]); out.afterHidden = shown(); out.unlinked = b.a["aria-describedby"] || null;
b.isConnected = false; over(b); tick(); out.removed = shown();
const e = thing("", "button"); over(e); tick(); out.noWords = shown();
""")
        self.assertEqual(got, {"watching": True, "afterHidden": None, "unlinked": None, "removed": None, "noWords": None})

    def test_focus_wins_over_hover_and_text_is_set_as_text(self):
        got = run("""
const f = thing("Scene settings", "button"), h = thing("<b>Operator</b>", "button");
tabTo(f); over(h); tick(); out.both = shown();
fire("focusout", { target: f }); out.thenHover = shown();
""")
        self.assertEqual(got, {"both": "Scene settings", "thenHover": "<b>Operator</b>"})
        tips = read("controls.js")[read("controls.js").index("function themeTooltips()"):]
        self.assertIn("tip.textContent = words;", tips)
        self.assertNotIn("innerHTML", read("controls.js"))
        self.assertNotIn('setAttribute("style"', tips)   # position through the style object: the CSP has no 'unsafe-inline'


class NoNativeTooltips(unittest.TestCase):
    """Nothing on the live page uses the browser's own tooltip."""

    def test_no_title_attribute_anywhere(self):
        with open(os.path.join(ROOT, "functions", "privacy.html"), encoding="utf-8") as f:
            privacy = f.read()
        for name, text in (("index.html", read("index.html")), ("privacy.html", privacy)):
            self.assertIsNone(re.search(r"<[^>]*\stitle=", text), name)
        for name in sorted(f for f in os.listdir(STATIC) if f.endswith(".js")):
            src = read(name)
            self.assertIsNone(re.search(r'(?<!document)\.title\s*=(?!=)', src), name)            # only the tab's title is ever set
            self.assertIsNone(re.search(r'["\']title["\']\s*,', src), name)                       # setAttribute("title", ...) / setAttr(el, "title", ...)
            self.assertIsNone(re.search(r'Object\.assign\([^)]*\btitle:', src), name)                # Object.assign(el, { title: ... })
        main = open(os.path.join(ROOT, "functions", "main.py"), encoding="utf-8").read()
        self.assertNotIn(' title="', main)                                                       # the error pages

    def test_every_help_text_is_a_data_tip(self):
        html, app = read("index.html"), read("app.js")
        for tag in ('id="gSignBtn" type="button" aria-label="Sign in with Google" data-tip="Owner or moderator? Sign in with Google"',
                    'id="sceneBtn" type="button" aria-label="Scene settings" data-tip="Scene settings"',
                    'id="loadBack" type="button" data-tip="Back to the title screen. The server keeps starting." data-tip-side="below"'):
            self.assertIn(tag, html)
        for line in ('b.setAttribute("data-tip", why); b.setAttribute("aria-label", why);',
                     'b.setAttribute("data-tip", TFVARS_TIP);',
                     'code.setAttribute("data-tip", "Click to copy");',
                     'op.setAttribute("data-tip", "Operator");',
                     'op.disabled = true; op.setAttribute("data-tip", why);',
                     'x.setAttribute("data-tip", "Only the owner can remove this player");',
                     'col.setAttribute("data-tip", label(i) + ": " + n + (n === 1 ? " session" : " sessions"));'):
            self.assertIn(line, app)
        self.assertIn("themeControls(document); themeTooltips();", app)

    def test_nothing_is_tooltip_only(self):
        """A touch screen shows no tooltip on a button, and a button that is off can't take the
        focus: what those tooltips say is on the page in words too."""
        html, app, css = read("index.html"), read("app.js"), read("app.css")
        # BACK: a line under the button, on touch screens only
        self.assertIn('<p class="touch-note" id="loadBackNote" aria-hidden="true">The server keeps starting.</p>', html)
        self.assertIn('setText($("loadBackNote"), why.replace(/^Back to the title screen\\.? ?/, ""));', app)
        self.assertIn(".touch-note { display: none;", css)
        self.assertIn("@media (hover: none) { .touch-note:not(:empty) { display: block; } }", css)
        # the address: How to join says to tap it
        self.assertIn("<li>Tap the address on the sign to copy it.</li>", html)
        # the G: How to join says what it is for
        self.assertIn("<p>Owner or moderator? Press the <b>G</b> at the top right of the title screen and sign in with Google.</p>", html)
        # buttons that are off for a moderator: the reason is in the label and under the list
        self.assertIn('op.setAttribute("aria-label", "Operator: " + p.name + ". " + why);', app)
        self.assertIn('x.setAttribute("aria-label", "Remove " + p.name + ". Only the owner can remove this player");', app)
        self.assertIn('<p class="small hide" id="pOwnerNote">Only the owner can make or remove operators, or remove an operator or the owner\'s own player.</p>', html)
        self.assertIn('setCls($("pOwnerNote"), "hide", can("players.ops") && !players.some((p) => p.protected));', app)
        # TFVARS: a line under the list; deleting the running world: the line that was already there
        self.assertIn('<p class="small hide" id="tfvarsNote"><b>TFVARS</b>: set in <code>terraform.tfvars</code>; remove it there.</p>', html)
        self.assertIn('setCls($("tfvarsNote"), "hide", !mods.some((m) => m.tfvars));', app)
        self.assertIn('id="delNote" data-can="world.delete">Switch to another world before deleting this one.</p>', html)
        # the chart: every day is in its label for screen readers
        self.assertIn('sp.setAttribute("aria-label", "Sessions per day, oldest first: " + a.spark.join(", "));', app)


class Look(unittest.TestCase):
    def test_themed_like_the_backup_address_tooltip_and_readable(self):
        css = read("app.css")
        rule = re.search(r"\n\.tip \{([^}]*)\}", css).group(1)
        for decl in ("position: fixed;", "font: 12px/1.4 var(--body);", "color: #fff4dc;", "background: #1b120a;",
                     "box-shadow: 0 0 0 2px #e6d3b0, 0 4px 0 rgba(0,0,0,.35);", "max-width: min(280px, calc(100vw - 12px));",
                     "overflow-wrap: anywhere;", "max-height: calc(100vh - 12px);", "overflow: auto;"):   # long text wraps and stays inside the window
            self.assertIn(decl, rule)
        old = re.search(r"\n\.ipfb-tip \{([^}]*)\}", css).group(1)
        for decl in ("font: 12px/1.4 var(--body);", "color: #fff4dc;", "background: #1b120a;", "box-shadow: 0 0 0 2px #e6d3b0, 0 4px 0 rgba(0,0,0,.35);"):
            self.assertIn(decl, old)                                    # one look for every tooltip
        self.assertIn(".tip[hidden] { display: none; }", css)
        ink, _ = css_color(css, "\n.tip", "color")
        paper, _ = css_color(css, "\n.tip", "background")
        self.assertGreaterEqual(contrast(ink, paper), 7)                # AAA for small text


if __name__ == "__main__":
    unittest.main()
