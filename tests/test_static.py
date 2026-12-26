"""Static assets: the generated icons, how they're served, the tab title, the dog."""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib

from helpers import FakeRequest, ROOT, load_main

STATIC = os.path.join(ROOT, "functions", "static")
ICONS = ("favicon.svg", "favicon-online.svg", "favicon-32.png", "apple-touch-icon.png")


def read(name):
    with open(os.path.join(STATIC, name), "rb") as f:
        return f.read()


def png_info(data):
    """(width, height, colour type, rows of raw RGBA bytes) for our unfiltered 8-bit RGBA PNGs."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, ctype = ihdr[:4]
    raw = zlib.decompress(idat)
    stride = 1 + w * 4
    return w, h, ctype, [raw[y * stride + 1:(y + 1) * stride] for y in range(h)]


class Icons(unittest.TestCase):
    def test_files_match_the_generator(self):
        spec = importlib.util.spec_from_file_location("make_favicon", os.path.join(ROOT, "scripts", "make-favicon.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp()
        try:
            mod.build(tmp)
            for name in ICONS:
                with open(os.path.join(tmp, name), "rb") as f:
                    self.assertEqual(f.read(), read(name), f"{name} differs: re-run scripts/make-favicon.py")
        finally:
            shutil.rmtree(tmp)

    def test_png_sizes_and_opaque_touch_icon(self):
        w, h, ctype, _ = png_info(read("favicon-32.png"))
        self.assertEqual((w, h, ctype), (32, 32, 6))
        w, h, ctype, rows = png_info(read("apple-touch-icon.png"))
        self.assertEqual((w, h), (180, 180))
        self.assertTrue(all(row[i] == 255 for row in rows for i in range(3, len(row), 4)),
                        "the touch icon must be opaque (iOS shows transparency as black)")

    def test_svgs_are_inert(self):
        for name in ("favicon.svg", "favicon-online.svg"):
            text = read(name).decode()
            root = ET.fromstring(text)
            tags = {el.tag.split("}")[-1] for el in root.iter()}
            self.assertLessEqual(tags, {"svg", "rect", "circle"}, name)
            attrs = {a for el in root.iter() for a in el.attrib}
            self.assertFalse({a for a in attrs if a.lower().startswith("on") or "href" in a or a == "style"}, name)
            self.assertNotRegex(text.lower(), r"<script|javascript:|url\(|@import|<style")


class IpFallback(unittest.TestCase):
    """title.js ipFallback/ipFallbackRow: the raw IP under the fixed name (DuckDNS)."""
    NAME, IP = "myserver.duckdns.org", "203.0.113.7"
    CASES = [
        # (status, fallback text, row kept)
        ({"address": IP, "ip_address": IP, "fixed_name": None}, "", False),          # no fixed name: the IP is the address
        ({"address": NAME, "ip_address": IP, "fixed_name": NAME}, IP, True),         # name confirmed: IP underneath
        ({"address": IP, "ip_address": IP, "fixed_name": NAME}, "", True),           # name not updated yet: row kept, empty
        ({"address": None, "ip_address": None, "fixed_name": NAME}, "", True),       # asleep
        (None, "", False),
    ]

    def test_cases(self):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const f = vm.runInContext("ipFallback", ctx), r = vm.runInContext("ipFallbackRow", ctx);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map((c) => [f(c), r(c)])));
"""
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "title.js"), json.dumps([c[0] for c in self.CASES])],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (st, text, row), got in zip(self.CASES, json.loads(out)):
            self.assertEqual(got, [text, row], st)

    def test_layout_does_not_jump(self):
        css = read("app.css").decode()
        self.assertIn(".ipfb.empty { visibility: hidden; }", css)   # starting screen: keeps its height when empty
        self.assertRegex(css, r"\.ipfb \{[^}]*min-height:")
        # The sign: content centred, as tall as its tallest state, and the empty IP row takes no space.
        sign = re.search(r"\.plaque \{ box-sizing: border-box; display: flex;[^}]*\}", css).group(0)
        for rule in ("flex-direction: column", "justify-content: center", "min-height: 114px"):
            self.assertIn(rule, sign)
        self.assertIn("body.has-name .plaque, body.dns-on .plaque { min-height: 158px; }", css)
        self.assertIn(".plaque .ipfb.empty { display: none; }", css)

    def test_copyable_text_and_tooltip_behaviour(self):
        js, css = read("app.js").decode(), read("app.css").decode()
        self.assertIn('if (sel && !sel.isCollapsed && el.contains(sel.anchorNode)) return;', js)   # drag-select doesn't copy
        self.assertIn('e.key === "Enter" || e.key === " "', js)
        self.assertIn('code.setAttribute("role", "button");', js)
        # Discoverable without hover (phones): a dotted underline always, solid on hover and focus, a pointer.
        self.assertRegex(css, r"\.copyable \{ position: relative; cursor: pointer; text-decoration-line: underline; text-decoration-style: dotted;")
        self.assertIn(".copyable:hover, .copyable:focus-visible { text-decoration-style: solid; }", css)
        # Feedback on the text itself, and for screen readers.
        self.assertIn('.copyable[data-flash]::after { content: attr(data-flash);', css)
        self.assertIn('el.dataset.flash = ok ? "COPIED!" : "COPY FAILED";', js)
        self.assertIn('setText($("copyNote"), ok ? "Copied " + text', js)
        self.assertIn('<p class="offscreen" id="copyNote" role="status"></p>', read("index.html").decode())
        for show in (".ipfb-ip:hover ~ .ipfb-tip", ".ipfb-ip:focus-within ~ .ipfb-tip", ".ipfb.tip-open:not(.empty) .ipfb-tip"):
            self.assertIn(show, css)
        # Escape hides it even while the IP or (i) is hovered or focused, until pointer or focus leave.
        self.assertIn(".ipfb:not(.empty):not(.tip-off) .ipfb-ip:hover ~ .ipfb-tip", css)
        self.assertIn('if (e.key === "Escape") dismissIpTips();', js)
        # ...but only when one is showing: an unrelated Escape, an empty row or a tap elsewhere never suppress it.
        self.assertIn('if (getComputedStyle(row.querySelector(".ipfb-tip")).visibility !== "visible") return;', js)
        self.assertNotRegex(js, r"function closeIpTip\(row\) \{[^}]*tip-off")
        # Real-browser check of first hover / first focus: design/v2-character/tests/tooltip.mjs
        self.assertIn('ipl.addEventListener("mouseleave", reset);', js)
        # Polls that change nothing touch nothing (#19): tabIndex only when it changes.
        self.assertIn("if (t.tabIndex !== (ip ? 0 : -1))", js)
        # A configured fixed name reserves the tall sign at once (no 114 -> 158 px growth later).
        self.assertIn("body.has-name .plaque, body.dns-on .plaque { min-height: 158px; }", css)
        self.assertIn('setCls(document.body, "dns-on", st && st.fixed_name_set);', js)


def palette(name):
    """The colours of a palette PNG in static/textures (every colour the texture can use)."""
    data, pos = read("textures/" + name + ".png"), 8
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        if data[pos + 4:pos + 8] == b"PLTE":
            body = data[pos + 8:pos + 8 + n]
            return [tuple(body[i:i + 3]) for i in range(0, n, 3)]
        pos += 12 + n
    raise AssertionError("no palette in " + name)


def contrast(a, b):
    def lum(c):
        ch = [(v / 255) / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in c]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def css_color(css, selector, prop):
    m = re.search(re.escape(selector) + r" \{([^}]*)\}", css)
    v = re.search(r"(?:^|[;{\s])" + prop + r":\s*([^;]+);", m.group(1)).group(1).strip()
    if v.startswith("#"):
        h = v[1:]
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)), 1.0
    r, g, b, a = re.match(r"rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)", v).groups()
    return (int(r), int(g), int(b)), float(a)


class TitleLayout(unittest.TestCase):
    """The title screen (owner-approved option D): the sign holds START SERVER while asleep and the
    address with tap-to-copy once there is one; HOW TO JOIN is the one wide button under it; scene
    settings and the account spot (sign-in, then server settings for the owner or a moderator) are top-right buttons."""

    def setUp(self):
        self.html, self.js, self.css = (read(n).decode() for n in ("index.html", "app.js", "app.css"))
        self.title = re.search(r'<main class="screen title-screen on" id="titleScreen">(.*?)</main>', self.html, re.S).group(1)

    def section(self, start, end):
        return self.title[self.title.index(start):self.title.index(end)]

    def test_start_lives_inside_the_sign(self):
        plaque = self.section('<section class="plaque', "</section>")
        self.assertIn('<button class="btn wide go insign hide" id="startBtn" type="button">START SERVER</button>', plaque)
        self.assertEqual(self.html.count('id="startBtn"'), 1)
        fn = re.search(r"function showStart\(on\) \{(.*?)\n\}", self.js, re.S).group(1)
        # START SERVER or the line of text, never both; a visitor who can't start sees the reason.
        for rule in ('setCls($("startBtn"), "hide", !on)', 'setDis($("startBtn"), !on)', 'setCls($("addrLine"), "hide", on)'):
            self.assertIn(rule, fn)
        self.assertIn("showStart(off && mayStart);", self.js)
        self.assertIn('const sp = stopping(), mayStart = !st.restoring && (!st.budget_locked || override);', self.js)

    def test_no_separate_copy_address_button(self):
        for gone in ('id="copyBtn"', '$("copyBtn")', "COPY ADDRESS</button>"):
            self.assertNotIn(gone, self.html + self.js, gone)
        # No small COPY buttons either, on the sign or the starting screen: the address text copies.
        sign = self.html[self.html.index('<section class="plaque'):self.html.index("</section>")]
        load = self.html[self.html.index('id="loadingScreen"'):self.html.index('id="loadBack"')]
        self.assertNotIn("minibtn", sign + load)
        for gone in ("addrCopy", "loadCopy", "data-copy-btn", "dataset.copyBtn"):
            self.assertNotIn(gone, self.html + self.js, gone)
        self.assertIn('Object.assign(code, { className: "copyable", tabIndex: 0 });', self.js)
        self.assertIn('code.setAttribute("data-tip", "Click to copy"); code.setAttribute("data-tip-side", "below");', self.js)   # the themed tooltip

    def test_how_to_join_is_a_small_info_button_top_left(self):
        nav = self.section('<nav class="menu-stack"', "</nav>")
        # Not in the menu any more: a small (i) in the top-left corner, named for screen readers and with a tooltip.
        self.assertNotIn('id="helpBtn"', nav)
        btn = self.html[self.html.index('id="helpBtn"') - 60:self.html.index('id="helpBtn"') + 200]
        self.assertIn('class="btn iconbtn infocorner"', btn)
        self.assertIn('aria-label="How to join"', btn)
        self.assertIn('data-tip="How to join"', btn)
        self.assertLess(self.html.index('id="helpBtn"'), self.html.index('<div class="corner-btns">'))
        self.assertIn(".btn.iconbtn.infocorner { position: absolute; top: 10px; left: 10px;", self.css)
        self.assertIn(".corner.top { top: 8px; bottom: auto; left: 64px;", self.css)   # the walk hint moves beside it
        for elsewhere in ('id="sceneBtn"', 'id="gSignBtn"', 'id="ownerBtn"', 'id="startBtn"'):
            self.assertNotIn(elsewhere, nav, elsewhere)
        # What's left in the menu: WORLDS (a friend who may switch) and STOP SERVER (who may stop).
        self.assertIn('const worlds = !staff() && can("world.switch"), stop = can("stop") && running() && !st.resting;', self.js)
        self.assertIn('setCls($("stopBtn"), "hide", !stop && !slot);', self.js)   # no dead STOP while asleep (at most an invisible slot)
        self.assertIn('setCls($("worldsBtn").parentNode, "hide", !worlds && !stop && !slot);', self.js)
        self.assertIn('data-can="stop">STOP SERVER</button>', nav)

    def test_corner_buttons(self):
        corner = self.section('<div class="corner-btns">', '<section class="signin')
        for el in ('id="gSignBtn"', 'id="ownerBtn"', 'id="sceneBtn"'):
            self.assertIn(el, corner, el)
        self.assertIn('aria-label="Scene settings"', corner)   # the sun has a name for screen readers
        self.assertIn('setCls($("ownerBtn"), "hide", !(staff() || signedOut.expired));', self.js)   # stays when the sign-in runs out: the way back
        self.assertIn('$("ownerBtn").onclick = () => openScreen("ownerScreen");', self.js)
        self.assertIn(".corner-btns { position: absolute; top: 10px; right: 10px;", self.css)
        # Phone: just the G for sign-in (the label goes; the button keeps its accessible name).
        phone = self.css[self.css.rindex("@media (max-width: 520px) {\n  .btn.gsign.iconbtn"):]
        self.assertIn(".btn.gsign.iconbtn .ilabel, .btn.iconbtn .ilabel.long { display: none; }", phone)
        self.assertIn("@media (max-width: 1100px) { .title-screen { padding-top: 64px; } }", self.css)


class PhoneSceneAndNames(unittest.TestCase):
    """Phones: the scene starts below the title's sign and buttons. 'Server settings' everywhere."""

    def test_scene_starts_below_the_controls_on_phones(self):
        js, css, scene = read("app.js").decode(), read("app.css").decode(), read("scene.js").decode()
        ch = read("character.js").decode()
        self.assertIn('const PHONE = matchMedia("(max-width: 700px)");', js)
        self.assertIn('title.querySelectorAll(".plaque, .menu-stack, #signinBox, #footLinks")', js)
        self.assertIn('document.documentElement.style.setProperty("--scene-top", top + "px");', js)
        self.assertIn('dispatchEvent(new Event("scenebox"));', js)
        self.assertIn("canvas#bg, canvas#fg, canvas#scene { top: var(--scene-top, 0px); height: calc(100% - var(--scene-top, 0px) - var(--scene-end, 0px)); }", css)
        self.assertIn("html, body { background: var(--sky-top, #0d1020); }", css)
        # Both scenes size themselves to what is left, and redraw when it changes.
        self.assertIn("W = Math.max(160, Math.round(H * innerWidth / Math.max(1, innerHeight - sceneCutPx())));", scene)
        self.assertIn("cssH = Math.max(1, innerHeight - top);", ch)
        # ...and on phones it ends above the closed chat bar: the title screen's own bottom (chat.css).
        self.assertIn('end = Math.max(0, Math.round(parseFloat(getComputedStyle(title).bottom) || 0));', js)
        self.assertIn('document.documentElement.style.setProperty("--scene-end", end + "px");', js)
        self.assertIn("if (top === sceneTop && end === sceneEnd) return;", js)
        self.assertIn('const top = typeof sceneCutPx === "function" ? sceneCutPx() : 0;', ch)
        self.assertIn('if (had !== !!c && typeof layoutScene === "function") layoutScene();', read("chat.js").decode())
        for src in (scene, ch):
            self.assertIn('addEventListener("scenebox", resizeCanvas);', src)

    def test_stop_row_keeps_its_space_on_phones(self):
        # Who may stop: while the server is off, STOP SERVER is an invisible, disabled slot, so the
        # row (and the scene under it) doesn't move when the server wakes. Desktop drops the slot.
        js, css = read("app.js").decode(), read("app.css").decode()
        self.assertIn('const slot = can("stop") && !stop && !worlds;', js)
        self.assertIn('setCls($("stopBtn"), "hide", !stop && !slot);', js)
        self.assertIn('setCls($("stopBtn"), "slot", slot);', js)
        self.assertIn('setCls($("worldsBtn").parentNode, "hide", !worlds && !stop && !slot);', js)
        self.assertIn('setDis($("stopBtn"), !running() || !!st.resting || !!sp);', js)   # never pressable while it's a slot
        self.assertIn(".btn.slot { visibility: hidden; }", css)
        self.assertIn("@media (min-width: 701px) { .half.owner-only.slot-only { display: none !important; } }", css)

    def test_server_settings_not_owner_tools(self):
        html, js = read("index.html").decode(), read("app.js").decode()
        for gone in ("OWNER TOOLS", "Owner tools", "MOD TOOLS", "MODERATOR TOOLS"):
            self.assertNotIn(gone, html + js, gone)
        self.assertIn('aria-label="Server settings"', html)
        self.assertIn('const tools = "SERVER SETTINGS";', js)
        self.assertIn('setText($("ownerTitle"), staff() || signedOut.expired ? "SERVER SETTINGS" : "WORLDS");', js)   # kept when the sign-in runs out
        for doc in ["README.md"] + [os.path.join("docs", n) for n in sorted(os.listdir(os.path.join(ROOT, "docs"))) if n.endswith(".md")]:
            with open(os.path.join(ROOT, doc)) as f:
                self.assertNotIn("Owner tools", f.read(), doc)


class StartFlowText(unittest.TestCase):
    """The UX audit's status and start-flow findings (wording from the report)."""

    def setUp(self):
        self.html, self.js = read("index.html").decode(), read("app.js").decode()

    def fn(self, start):
        return self.js[self.js.index(start):].split("\n}\n")[0]

    def test_a_bad_or_unreachable_first_load_says_so_and_start_never_runs(self):
        self.assertIn('"This link doesn\'t work any more. Ask the owner for a new one."', self.fn("function badLink()"))
        un = self.fn("function unreachable()")
        for text in ('"CAN\'T REACH THE PAGE"', '"Trying again every few seconds. If this stays, tell the owner."', "showStart(false)"):
            self.assertIn(text, un)
        self.assertIn("if (!st) unreachable();", self.js)
        self.assertIn("setTimeout(refresh, !st || seq", self.js)   # every few seconds until it answers
        self.assertIn("if (!st || starting) return;", self.fn('async function startServer()'))

    def test_a_refused_start_stays_on_the_title(self):
        start = self.fn('async function startServer()')
        self.assertIn('catch (e) { say(errText(e), true); }', start)
        # The loading screen opens only after the server said yes.
        self.assertLess(start.index('await call("POST", "/api/start")'), start.index("beginSeq("))
        self.assertIn("if (answer) { st = answer; stAt = Date.now(); beginSeq(", start)
        # The hourly cap's time in the visitor's own clock.
        self.assertIn('return e.message.replace(/Try again after .*$/, "Try again after " + t + ".");', self.js)
        fail = self.fn("function failSeq(msg)")
        for text in ('["pbar", "loadStep", "loadDetail", "chatLine"].forEach((id) => $(id).classList.add("hide"));', 'backButton("Back to the title screen");'):
            self.assertIn(text, fail)
        self.assertIn('start: "Couldn\'t start"', self.js)

    def test_friends_get_friendly_errors(self):
        self.assertIn('const FRIEND_ERROR = "Something went wrong on our side. Try again in a minute. If it keeps happening, tell the owner.";', self.js)
        self.assertIn('return (e && e.generic === false) || can("errors.detail") ? e.message : FRIEND_ERROR;', self.js)
        self.assertIn('"The server stopped while it was loading. Try Start once more; if it happens again, tell the owner."', self.js)
        self.assertIn('["NOT AVAILABLE", "The server is in an unusual state. Tell the owner.", "off"]', self.js)
        self.assertNotIn("Check the owner's logs", self.js)

    def test_restoring(self):
        self.assertIn('if (s === "TERMINATED" && st.restoring) return ["RESTORING", "A backup is being put back. This takes a few minutes; Start works again after that.", "locked"];', self.js)
        self.assertIn('if (off && owner) say("Restore finished. Press Start.");', self.js)

    def test_names_next_to_the_heads(self):
        fn = self.fn("function renderOnline()")
        for text in ('lead.textContent = "Playing now:"', 'head.setAttribute("aria-hidden", "true")', '" more"', '" players"'):
            self.assertIn(text, fn)
        self.assertIn("const NAMES_SHOWN = 4;", self.js)

    def test_address_wording_and_hide_button(self):
        self.assertNotIn("Address is ready", self.html + self.js)
        self.assertNotIn('id="loadAddrText"', self.html)   # the starting screen shows no address at all
        self.assertIn('"Your address (works when this says READY): "', self.js)
        self.assertIn('"Minecraft is starting " + seq.title', self.js)
        # The button just says BACK; "the start keeps going" is its tooltip and accessible name.
        self.assertIn('const HIDE_WHY = { start: "Back to the title screen. The server keeps starting." };', self.js)
        self.assertIn('setText(b, "BACK"); b.setAttribute("data-tip", why); b.setAttribute("aria-label", why);', self.js)   # the themed tooltip, not the browser's
        self.assertNotIn("HIDE THIS", self.html + self.js)
        self.assertNotIn("rough guess", read("progress.js").decode())
        self.assertIn('$("loadBack").focus({ preventScroll: true });', self.js)
        self.assertNotIn("BACK TO TITLE", self.html)
        # The one button there is a stone button as wide as the title screen's.
        self.assertIn('<div class="menu-stack load-actions"><button class="btn wide" id="loadBack" type="button" data-tip="Back to the title screen. The server keeps starting." data-tip-side="below" aria-label="Back to the title screen. The server keeps starting.">BACK</button>', self.html)

    def test_sign_wording_with_a_fixed_name(self):
        self.assertIn('"Press Start. When this says READY, join at " + st.fixed_name + "."', self.js)
        self.assertIn('"Press Start. The address appears here when it\'s ready."', self.js)
        self.assertIn('"Nobody online · turns off after " + st.autostop_minutes + " min with nobody playing"', self.js)


class IpFallbackContrast(unittest.TestCase):
    """The "If that doesn't connect:" label meets WCAG AA (4.5:1) over the worst pixel behind it."""

    def test_sign_label_on_parchment_over_planks(self):
        css = read("app.css").decode()
        ink, _ = css_color(css, ".plaque .ipfb", "color")
        paper, alpha = css_color(css, ".plaque .ipfb", "background")
        worst = min(contrast(ink, tuple(round(alpha * p + (1 - alpha) * w) for p, w in zip(paper, wood)))
                    for wood in palette("oak_planks") + [(0xc0, 0x90, 0x5a)])   # + the colour under the texture
        self.assertGreaterEqual(worst, 4.5)

    def test_tooltip_text(self):
        css = read("app.css").decode()
        ink, _ = css_color(css, ".ipfb-tip", "color")
        bg, _ = css_color(css, ".ipfb-tip", "background")
        self.assertGreaterEqual(contrast(ink, bg), 4.5)

    def test_label_size_close_to_join_at(self):
        css = read("app.css").decode()
        self.assertRegex(re.search(r"\.plaque \.ipfb \{([^}]*)\}", css).group(1), r"font: 12px")


class Footer(unittest.TestCase):
    def test_footer_only_while_running(self):
        js = read("app.js").decode()
        self.assertNotIn("Turns itself off when nobody is playing", js)        # nothing while asleep
        self.assertIn('" min after the last player leaves"', js)                # live info while it runs
        self.assertIn('setText($("versionText")', js)                          # bottom-left version stays


class ToolsTabs(unittest.TestCase):
    """Owner/moderator tools tab bar: never wider than the panel, labels never on two lines."""

    def test_grid_with_no_wrapping_labels(self):
        css = read("app.css").decode()
        self.assertIn(".tabs { display: grid; grid-template-columns: repeat(var(--tab-cols, 4), minmax(0, 1fr));", css)
        self.assertRegex(css, r"\.tabs \.btn \{[^}]*white-space: nowrap;")
        self.assertRegex(css, r"@media \(max-width: 520px\) \{ \.tabs \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}")

    def test_columns_one_row_up_to_five_then_two_even_rows(self):
        js = read("app.js").decode()
        body = re.search(r"function layoutTabs\(\) \{.*?\n\}", js, re.S).group(0)
        script = body + """
const out = [1, 4, 5, 6, 7, 8].map((n) => {
  const btns = Array.from({ length: n }, () => ({ classList: { contains: () => false }, dataset: {} }));
  let cols = null;
  const tabs = { querySelectorAll: () => btns, style: { getPropertyValue: () => cols, setProperty: (k, v) => { cols = v; } } };
  global.document = { querySelector: () => tabs };
  layoutTabs(); return Number(cols);
});
console.log(JSON.stringify(out));
"""
        got = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout)
        self.assertEqual(got, [1, 4, 5, 3, 4, 4])
        # Called after every tab's visibility is decided (the Backups tab is last), and only writes on a change.
        self.assertLess(js.index('setCls($("backupsTab"), "hide"'), js.index("  layoutTabs();"))
        self.assertIn('if (tabs.style.getPropertyValue("--tab-cols") !== cols)', body)


class Serving(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def get(self, path):
        body, code, headers = self.main.page(FakeRequest("GET", path))
        return code, body, headers

    def test_icons_served_with_types_and_csp(self):
        for name, ctype in (("favicon.svg", "image/svg+xml"), ("favicon-online.svg", "image/svg+xml"),
                            ("favicon-32.png", "image/png"), ("apple-touch-icon.png", "image/png"),
                            ("title.js", "text/javascript; charset=utf-8")):
            code, body, h = self.get("/static/" + name)
            self.assertEqual((code, h["Content-Type"]), (200, ctype), name)
            self.assertIn("default-src 'none'", h["Content-Security-Policy"])
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")

    def test_index_links_icons_and_title_script(self):
        html = read("index.html").decode()
        for ref in ('href="/static/favicon.svg"', 'href="/static/favicon-32.png"',
                    'rel="apple-touch-icon" href="/static/apple-touch-icon.png"', 'src="/static/title.js"'):
            self.assertIn(ref, html)
        self.assertNotIn("data:,", html)
        self.assertLess(html.index("/static/title.js"), html.index("/static/app.js"))

    def test_page_asset_urls_carry_a_content_version(self):
        # A deploy must reach browsers at once: assets are cached for an hour, the page isn't.
        page = self.main.page(FakeRequest("GET", "/"))[0].decode()
        refs = re.findall(r'(?:href|src)="(/static/[^"]+)"', page)
        self.assertTrue(refs)
        for ref in refs:
            path, _, query = ref.partition("?")
            want = hashlib.sha256(self.main.STATIC[path][0]).hexdigest()[:10]
            self.assertEqual(query, "v=" + want, ref)
            code, _, _ = self.get(path)                 # the server ignores the query string
            self.assertEqual(code, 200, path)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TabTitle(unittest.TestCase):
    CASES = [
        ({"status": "RUNNING", "ready": True, "online": 2, "max": 10, "world": "survival", "role": "friend",
          "players": [{"name": "SecretPlayer"}]}, "Survival \u00b7 Online 2/10", True),
        ({"status": "RUNNING", "ready": True, "online": None, "max": None, "world": "survival", "role": "friend"},
         "Survival \u00b7 Online", True),
        ({"status": "STAGING", "world": "survival", "role": "owner"}, "Survival \u00b7 Starting\u2026 \u00b7 Owner", False),
        ({"status": "RUNNING", "ready": False, "world": "survival"}, "Survival \u00b7 Starting\u2026", False),
        ({"status": "TERMINATED", "world": "survival"}, "Survival \u00b7 Asleep", False),
        ({"status": "TERMINATED", "budget_locked": True, "world": "survival"}, "Survival \u00b7 Resting", False),
        ({"status": "STOPPING", "world": "survival"}, "Survival \u00b7 Stopping\u2026", False),
        # A stop, step by step: the game saving (halting), the map being drawn (resting), the VM off.
        ({"status": "RUNNING", "ready": True, "halting": True, "world": "survival"}, "Survival \u00b7 Stopping\u2026", False),
        ({"status": "RUNNING", "resting": True, "world": "survival"}, "Survival \u00b7 Stopping\u2026", False),
        ({"status": "RUNNING", "resting": True, "budget_locked": True, "world": "survival"}, "Survival \u00b7 Resting", False),
        ({"status": "RUNNING", "ready": True, "world": "two", "running_world": "survival",
          "phase": {"name": "stopping"}}, "Survival \u00b7 Saving\u2026", False),
        ({"status": "RUNNING", "ready": True, "world": "two", "running_world": "survival",
          "phase": {"name": "warn", "seconds": 20}}, "Survival \u00b7 Switching soon", False),
        ({"status": "RUNNING", "ready": True, "world": "two", "running_world": "survival"},
         "Survival \u00b7 Switching\u2026", False),
        (None, "Minecraft server", False),
    ]

    def test_titles(self):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map((c) => [vm.runInContext("tabTitle", ctx)(c), vm.runInContext("tabOnline", ctx)(c)])));
"""
        cases = [c[0] for c in self.CASES]
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "title.js"), json.dumps(cases)],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (st, title, online), (got, got_online) in zip(self.CASES, json.loads(out)):
            self.assertEqual((got, got_online), (title, online), st)
            self.assertNotIn("SecretPlayer", got)

    def test_a_stop_with_no_clear_answer_is_followed_not_called_off(self):
        # stopUnsure: a 504 (Google Cloud still working on it) or no answer at all (the connection
        # dropped) may still have stopped the server; a refusal with any other status did not.
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const f = vm.runInContext("stopUnsure", ctx);
console.log(JSON.stringify([{ status: 504 }, new Error("Failed to fetch"), null, { status: 502 }, { status: 403 }, { status: 409 }, { status: 500 }].map(f)));
"""
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "title.js")],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        self.assertEqual(json.loads(out), [True, True, True, False, False, False, False])
        app = open(os.path.join(STATIC, "app.js"), encoding="utf-8").read()
        stop = app[app.index("async function doStop"):app.index("// How many people a stop")]
        self.assertIn("if (stopUnsure(e)) { stopSlow = true; say(STOP_SLOW); }", stop)   # STOPPING stays, no error
        # ... and if the status never shows the stop within STOP_ASK_MS, the sign goes back and says so.
        self.assertIn("} else if (stopAsked && Date.now() - stopAsked >= STOP_ASK_MS) {", app)
        self.assertIn("if (stopSlow) say(STOP_NOT, true);", app)
        # A status poll sent before Stop or Start, back after it, is dropped (READY can't flash back),
        # and an older refresh never leaves a second poll loop running.
        refresh = app[app.index("async function refresh"):app.index("// The server doesn't know this link")]
        self.assertIn("const gen = stGen;", refresh)
        self.assertIn("if (gen === stGen) { st = got;", refresh)
        self.assertIn("clearTimeout(pollTimer);   // one poll loop", refresh)
        self.assertEqual(stop.count("stGen++"), 1)
        self.assertIn("stGen++", app[app.index("async function startServer"):app.index('$("startBtn").onclick')])

    def test_a_start_under_way_when_the_page_opens_gets_the_loading_screen(self):
        # startUnderWay: a plain start this page didn't press (a reload mid-start, another tab).
        cases = [
            ({"status": "PROVISIONING"}, True), ({"status": "STAGING"}, True),
            ({"status": "RUNNING", "ready": False, "world": "w", "running_world": "w"}, True),
            ({"status": "RUNNING", "ready": False, "phase": {"name": "starting"}}, True),
            ({"status": "RUNNING", "ready": True}, False),                       # up
            ({"status": "TERMINATED"}, False), ({"status": "STOPPING"}, False),
            ({"status": "RUNNING", "ready": False, "resting": True}, False),     # the map being drawn
            ({"status": "RUNNING", "ready": True, "halting": True}, False),      # a stop
            ({"status": "RUNNING", "ready": False, "halting": True}, False),
            ({"status": "RUNNING", "ready": False, "pending": True}, False),     # a switch asked for
            ({"status": "RUNNING", "ready": False, "world": "two", "running_world": "w"}, False),
            ({"status": "RUNNING", "ready": False, "phase": {"name": "warn"}}, False),
            ({"status": "RUNNING", "ready": False, "agent_error": "x"}, False),
            ({"status": "STAGING", "restoring": True}, False), (None, False),
        ]
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(vm.runInContext("startUnderWay", ctx))));
"""
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "title.js"), json.dumps([c[0] for c in cases])],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (st, want), got in zip(cases, json.loads(out)):
            self.assertEqual(got, want, st)
        app = open(os.path.join(STATIC, "app.js"), encoding="utf-8").read()
        refresh = app[app.index("async function refresh"):app.index("// The server doesn't know this link")]
        # Every status answer that is kept (not one dropped as older than a Stop or Start press).
        self.assertIn("if (gen === stGen) { st = got;", refresh)
        self.assertIn("if (seq) followSeq(); adoptStart(); }", refresh)
        adopt = app[app.index("function adoptStart"):app.index("function seqDone")]
        self.assertIn('if (adopted || !$("titleScreen").classList.contains("on")) return;', adopt)   # once, never over another screen
        self.assertIn("if (seq || starting || stopAsked) { adopted = true; return; }", adopt)    # never after a Stop pressed here
        # BACK holds until the server has settled: a status that flips for a moment mid-boot doesn't re-arm it.
        self.assertIn('if (st && (st.status === "TERMINATED" || (st.status === "RUNNING" && st.ready))) adopted = false;', adopt)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Hearts(unittest.TestCase):
    """The dog-tap hearts (hearts.js): crisp 7x6 sprite, a short burst, rise and fade in ~1 s."""

    def run_js(self, body):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = { Math }; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const R = (src) => vm.runInContext(src, ctx);
let seed = 7; const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const calls = []; const g = { globalAlpha: 1, fillStyle: "", fillRect(x, y, w, h) { calls.push([x, y, w, h, this.fillStyle, this.globalAlpha]); } };
""" + body
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "hearts.js")],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        return json.loads(out)

    def test_sprite_is_7x6_and_symmetric_outline(self):
        sprite, colors = self.run_js('console.log(JSON.stringify([R("HEART_SPRITE"), R("HEART_COLORS")]))')
        self.assertEqual((len(sprite), {len(r) for r in sprite}), (6, {7}))
        shape = ["".join("x" if c != "." else "." for c in r) for r in sprite]
        self.assertEqual(shape, [r[::-1] for r in shape])  # heart silhouette is mirror-symmetric
        self.assertTrue(set("".join(sprite)) - {"."} <= set(colors))

    def test_burst_spawns_around_anchor_and_staggers(self):
        hearts = self.run_js('console.log(JSON.stringify(R("heartBurst")(100, 50, rnd)))')
        self.assertEqual(len(hearts), 5)
        for h in hearts:
            self.assertTrue(85 <= h["x"] <= 115 and 40 <= h["y"] <= 50 and -0.24 <= h["t"] <= 0, h)
            self.assertEqual(h["x"], int(h["x"]))
        xs = sorted(h["x"] for h in hearts)
        self.assertTrue(all(b - a >= 5 for a, b in zip(xs, xs[1:])), xs)  # spread out, not stacked
        ys = [h["y"] for h in hearts]
        self.assertLess(max(ys[1::2]), max(ys[0::2]) + 1)  # alternate slots sit higher

    def test_rise_fade_and_lifetime(self):
        res = self.run_js("""
const draw = R("drawHearts"), step = R("stepHearts");
const at = (t) => { calls.length = 0; draw(g, [{ x: 50, y: 40, t }], 10); return [Math.min(...calls.map((c) => c[1])), calls[0] ? calls[0][5] : null, calls.length,
  calls.every((c) => Number.isInteger(c[0]) && Number.isInteger(c[1]) && c[2] === 1 && c[3] === 1)]; };
let list = [{ x: 0, y: 0, t: 0 }]; let n = 0; while (list.length && n < 100) { list = step(list, 0.05); n++; }
console.log(JSON.stringify({ t0: at(0), t5: at(0.5), t8: at(0.8), t99: at(0.99), unborn: at(-0.1), steps: n }));
""")
        top0, a0, n0, crisp0 = res["t0"]
        self.assertEqual((a0, n0, crisp0), (1, 27, True))             # full sprite, opaque, whole pixels
        self.assertLess(res["t5"][0], top0)                           # risen
        self.assertGreaterEqual(top0 - res["t99"][0], 6)              # ~7 px by the end
        self.assertLess(res["t8"][1], 1)                              # fading
        self.assertLess(res["t99"][1], 0.05)
        self.assertEqual(res["unborn"][2], 0)                         # not drawn before its spawn time
        self.assertEqual(res["steps"], 20)                            # gone after 1.0 s
        self.assertEqual(res["t0"][0], 40 - 6)

    def test_scene_uses_the_shared_hearts(self):
        js = read("scene.js").decode()
        self.assertIn("heartBurst(dog.x, dog.y - dogHeight(dogBreed(S.breed)), Math.random)", js)   # from the top of the head, whatever the breed
        self.assertIn("stepHearts(hearts, dt)", js)
        self.assertIn("drawHearts(fx, hearts, camX)", js)
        self.assertNotIn("drawHeart(", js)
        html = read("index.html").decode()
        self.assertLess(html.index("/static/hearts.js"), html.index("/static/scene.js"))


class Activity(unittest.TestCase):
    def test_page_has_the_tab_and_never_parses_server_text_as_html(self):
        html, js, css = (read(n).decode() for n in ("index.html", "app.js", "app.css"))
        for ref in ('data-tab="activity"', 'id="pane-activity"', 'id="onlineHeads"', 'id="aSpark"'):
            self.assertIn(ref, html)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            self.assertNotIn(banned, js)
        self.assertNotIn("style=", html)  # the CSP allows no inline styles
        # Friends never see the owner's tabs (the data isn't sent to them either: see test_stats).
        # Hidden unless the server says this visitor may see it (owner and moderators; tests/test_roles.py).
        self.assertIn('[data-can]:not(.can) { display: none !important; }', css)
        self.assertRegex(html, r'<button[^>]*data-tab="activity"[^>]*data-can="activity"')


class Logs(unittest.TestCase):
    def test_viewer_is_read_only_plain_text(self):
        html, js = read("index.html").decode(), read("app.js").decode()
        pane = html[html.index('id="pane-logs"'):html.index('id="pane-roles"')]   # the logs pane alone (Roles, after it, has a form)
        self.assertEqual(re.findall(r"<(?:input|textarea|select|form)\b[^>]*>", pane),
                         [m for m in re.findall(r"<input\b[^>]*>", pane) if 'id="logSearch"' in m])  # search only
        self.assertEqual(len(re.findall(r"<input\b", pane)), 1)
        block = js[js.index("logs (owner, read only)"):js.index("---- help")]
        self.assertEqual(re.findall(r'call\("(\w+)", "([^"]+)"', block), [("GET", "/api/logs")])
        for banned in ("innerHTML", "RegExp(", "POST"):
            self.assertNotIn(banned, block)


class Dog(unittest.TestCase):
    def test_tapping_the_dog_leaves_the_scene_alone(self):
        js = read("scene.js").decode()
        body = re.search(r"function egg\(\) \{(.*?)\n\}", js, re.S).group(1)
        for forbidden in ("applyScene", "buildWorld", "S.loc", "S.tod", "eggUntil", "Golden"):
            self.assertNotIn(forbidden, body)
        self.assertIn("heartBurst(", body)
        self.assertIn("function sceneKind() { return S.loc; }", js)
        self.assertNotIn("eggUntil", js)


class DogLooks(unittest.TestCase):
    """The sitting dog looks at the pointer, in both scenes: canvas only, mouse only, never with reduced motion."""

    def section(self, name):
        js = read(name).decode()
        part = js[js.index("the dog looks at the pointer\n"):]
        return js, part[:part.index("\nfunction ", part.index("lookAway"))]

    def test_tracking_only_draws_on_the_canvas(self):
        for name in ("scene.js", "character.js"):
            js, part = self.section(name)
            code = "\n".join(line for line in part.splitlines() if not line.startswith("//"))
            for dom in (".style", "classList.add", "classList.toggle", "classList.remove", "textContent", "setAttribute", "innerHTML", "createElement", "appendChild", ".hidden", "document.getElementById", "$("):
                self.assertNotIn(dom, code, (name, dom))

    def test_mouse_follows_touch_glances_and_both_let_go(self):
        for name in ("scene.js", "character.js"):
            js, part = self.section(name)
            self.assertRegex(part, r'addEventListener\("pointermove", \(ev\) => \{ if \(ev\.pointerType === "mouse"\) lookAt\(ev')
            self.assertRegex(part, r'addEventListener\("pointerdown", \(ev\) => \{ if \(ev\.pointerType !== "mouse"\) lookAt\(ev')
            # leaving the page, or the window losing focus, ends it at once (a lifted finger is not "leaving")
            self.assertIn('document.documentElement.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") lookAway(); });', part)
            self.assertIn('addEventListener("blur", lookAway);', part)
            self.assertIn("function lookAway() { look.until = -1; }", part)
        self.assertIn("look.until = clock + 3;", self.section("scene.js")[1])
        self.assertIn("const LOOK = { hold: 3, tap: 3,", self.section("character.js")[1])

    def test_reduced_motion_tracks_nothing(self):
        for name in ("scene.js", "character.js"):
            js, part = self.section(name)
            self.assertIn("function lookingNow() { return clock < look.until && S.motion && !reduceMQ.matches; }", part)
            guard = part[part.index("function lookAt("):].split("\n")[1]
            self.assertIn("!S.motion || reduceMQ.matches", guard)
            self.assertIn("{ look.until = -1; return; }", guard)

    def test_only_a_sitting_dog_looks(self):
        char = read("character.js").decode()
        self.assertIn('seeing = d.mode === "sit" && !d.turning && lookingNow()', char)
        self.assertIn("clamp(aim, want - LOOK.neck, want + LOOK.neck)", char)   # the head never turns further than a neck can
        scene = read("scene.js").decode()
        # asleep, the still scene's dog takes no notice of the pointer
        self.assertIn("if (lookingNow() && !dog.asleep) {", scene)
        self.assertIn('dog.asleep = mode === "sleep";', scene)
        # the still scene's dog only ever sits or sleeps, and the tilt is drawn for the sitting pose alone
        sit = scene[scene.index('if (mode === "sit") {'):scene.index("const lift = frame")]
        self.assertIn("const h = tilt || 0;", sit)
        self.assertEqual(scene.count("tilt || 0"), 1)


# The still scene's beagle (sit, walk, sleep) as it was drawn before there were breeds: taken from the old code.
BEAGLE_STILL_SHA = "6e85a6b7ecf252fd4fabe4bd863b8b996fa6e5eb25d88479cd7db235f1f9269c"


class DogBreeds(unittest.TestCase):
    """Scene settings > DOG: ten breeds, our own art, the same list in both scenes, saved in this browser."""

    IDS = ["beagle", "collie", "golden", "chihuahua", "corgi", "husky", "dachshund", "lab", "poodle", "samoyed"]

    def node(self, script, *files):
        out = subprocess.run(["node", "-e", script, *files], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def still(self):
        js = read("scene.js").decode()
        return js[js.index("// ---------------------------------------------------------------- dog companion"):js.index("// Hearts: sprite, timing")]

    def test_one_list_everywhere(self):
        html, scene, char = (read(n).decode() for n in ("index.html", "scene.js", "character.js"))
        # wrapped in a label whose span names it: controls.js gives that name to the themed box (see ThemedControls)
        sel = re.search(r'<label class="grp"><span>DOG</span>\s*<select class="inp" id="breedSel">(.*?)</select></label>', html, re.S).group(1)
        ctl = read("controls.js").decode()
        self.assertIn('const label = select.closest("label") || (select.labels && select.labels[0]) || null;', ctl)
        self.assertIn('combo.setAttribute("aria-labelledby", text.id); list.setAttribute("aria-labelledby", text.id);', ctl)
        # no select on the page is left for the themed box to announce without a name
        for m in re.finditer(r"<select\b[^>]*>", html):
            before = html[:m.start()]
            inside_label = before.rfind("<label") > before.rfind("</label>") and "<span>" in before[before.rfind("<label"):]
            self.assertTrue(inside_label or "aria-label=" in m.group(0), m.group(0))
        opts = re.findall(r'<option value="([a-z]+)">([^<]+)</option>', sel)
        self.assertEqual([o[0] for o in opts], self.IDS)            # the beagle first: it is the default
        self.assertNotIn("selected", sel)
        names = dict(opts)
        self.assertEqual(names["collie"], "Border Collie")
        still = self.node('const fs=require("fs");const o=new Function("S",process.argv[1]+";return DOG_BREEDS")({});'
                          'console.log(JSON.stringify(Object.entries(o).map(([k,v])=>[k,v.name])))', self.still())
        self.assertEqual(dict(still), names)
        self.assertEqual([k for k, _ in still], self.IDS)
        rig = char[char.index("const DOG_BREEDS = {"):char.index("function breedNow")]
        self.assertEqual(re.findall(r"^  ([a-z]+): +\{", rig, re.M), self.IDS)
        got = dict(re.findall(r'([a-z]+): "([^"]+)"', rig[rig.index("const DOG_BREED_NAMES"):]))
        self.assertEqual(got, names)

    def test_saved_with_the_scene_and_never_trusted(self):
        js = read("app.js").decode()
        self.assertIn('breed: "beagle"', js[js.index("const S = {"):].split("\n")[0])
        self.assertIn('if (typeof v.breed === "string" && Object.prototype.hasOwnProperty.call(DOG_BREEDS, v.breed)) S.breed = v.breed;', js)
        self.assertIn("weather: S.weather, breed: S.breed,", js)
        change = js[js.index('$("breedSel").onchange'):].split("};")[0]
        self.assertIn("if (!Object.prototype.hasOwnProperty.call(DOG_BREEDS, v)) return;", change)
        self.assertIn("S.breed = v; saveScene(); applyScene();", change)
        # an unknown or odd name in storage draws the beagle in both scenes
        scene, char = read("scene.js").decode(), read("character.js").decode()
        self.assertIn("Object.prototype.hasOwnProperty.call(DOG_BREEDS, id) ? DOG_BREEDS[id] : DOG_BREEDS.beagle", scene)
        self.assertIn('return Object.prototype.hasOwnProperty.call(DOG_BREEDS, b) ? b : "beagle"; }', char)

    def test_still_scene_art(self):
        res = self.node(r"""
const o = new Function("S", process.argv[1] + ";return {DOG_BREEDS, DOGC, dogBreed, dogRects, dogHeight}")({});
const out = {};
for (const id of Object.keys(o.DOG_BREEDS).concat(["constructor", "nope"])) {
  const B = o.dogBreed(id), C = { ...o.DOGC, ...B.c }, r = { bad: [], box: {}, px: {} };
  for (const mode of ["sit", "walk", "sleep"]) for (const frame of [0, 1]) for (const wag of [false, true]) for (const tilt of [-1, 0, 1]) {
    const R = o.dogRects(mode, frame, wag, tilt, B); let x0 = 99, x1 = -99, y0 = 99, y1 = -99; const m = {};
    for (const [x, y, w, h, k] of R) {
      if (![x, y, w, h].every(Number.isInteger) || w < 1 || h < 1 || !/^#[0-9a-f]{6}$/.test(C[k] || "")) r.bad.push([mode, x, y, w, h, k]);
      x0 = Math.min(x0, x); x1 = Math.max(x1, x + w); y0 = Math.min(y0, y); y1 = Math.max(y1, y + h);
      for (let i = 0; i < w; i++) for (let j = 0; j < h; j++) m[(x + i) + "," + (y + j)] = C[k];
    }
    r.box[mode] = [x0, x1, y0, y1];
    if (!frame && !wag && !tilt) r.px[mode] = Object.keys(m).sort().map((k) => k + m[k]).join(";");
  }
  r.height = o.dogHeight(B); out[id] = r;
}
console.log(JSON.stringify(out));""", self.still())
        for bid in self.IDS:
            r = res[bid]
            self.assertEqual(r["bad"], [], bid)
            for mode, (x0, x1, y0, y1) in r["box"].items():
                self.assertTrue(-14 <= x0 and x1 <= 16 and -26 <= y0 and y1 <= 0, (bid, mode, x0, x1, y0, y1))
            self.assertLess(-r["box"]["sleep"][2], -r["box"]["sit"][2], bid)           # asleep it lies low
            self.assertGreaterEqual(-r["box"]["sit"][2], r["height"] - 1, bid)   # (the last pose drawn has its head a pixel down)
        # the default dog is the one the page has always had, to the pixel
        digest = hashlib.sha256("|".join(res["beagle"]["px"][m] for m in ("sit", "walk", "sleep")).encode()).hexdigest()
        self.assertEqual(digest, BEAGLE_STILL_SHA)
        self.assertEqual(res["nope"]["px"], res["beagle"]["px"])
        self.assertEqual(res["constructor"]["px"], res["beagle"]["px"])
        # proportions that read: a tiny chihuahua, a low corgi and dachshund, a big golden
        h = {b: res[b]["height"] for b in self.IDS}
        self.assertLess(h["chihuahua"], h["beagle"]); self.assertLess(h["corgi"], h["beagle"]); self.assertGreater(h["golden"], h["beagle"])
        w = {b: res[b]["box"]["walk"][1] - res[b]["box"]["walk"][0] for b in self.IDS}
        self.assertGreater(w["dachshund"], w["beagle"]); self.assertLess(w["chihuahua"], w["beagle"])
        self.assertEqual(len({res[b]["px"]["sit"] for b in self.IDS}), len(self.IDS))

    def test_walk_around_rig(self):
        char = read("character.js").decode()
        part = char[char.index("const DOGC = {"):char.index("function paintDog")]
        res = self.node(r"""
const boxFaces = (b) => b, S = { breed: "beagle" };
const o = new Function("boxFaces", "S", process.argv[1] + ";return {DOG_BASE, DOG_BREEDS, DOG_POSE, breedPoses, breedBoxes, breedNow}")(boxFaces, S);
const out = {};
for (const id in o.DOG_BREEDS) {
  const B = { ...o.DOG_BASE, ...o.DOG_BREEDS[id] }, P = o.breedPoses(B), X = o.breedBoxes(B), r = { odd: [], nan: [], uv: [] };
  for (const m in P) for (const f in P[m]) if (!Number.isFinite(P[m][f])) r.nan.push(m + "." + f);
  for (const k in X) { const b = X[k];
    for (const v of [...b.f, ...b.y, ...b.r]) if (!Number.isInteger(v * 4)) r.odd.push(k);
    for (const ax of [b.f, b.y, b.r]) if (!Number.isInteger((ax[1] - ax[0]) * 2) || ax[1] <= ax[0]) r.odd.push(k);   // whole texture pixels
    const d = b.f[1] - b.f[0], w = b.r[1] - b.r[0], h = b.y[1] - b.y[0];
    if (b.uv[0] < 0 || b.uv[1] < 0 || b.uv[0] + 4 * (d + w) > 256 || b.uv[1] + 2 * (d + h) > 128) r.uv.push(k);
  }
  // no two nets overlap on the texture (the two ears and the legs of a pair share one on purpose)
  const ks = Object.keys(X).filter((k) => !/^(ear|leg)L$/.test(k) && !X[k].twin), rect = (b) => [b.uv[0], b.uv[1], 4 * (b.f[1] - b.f[0] + b.r[1] - b.r[0]), 2 * (b.f[1] - b.f[0] + b.y[1] - b.y[0])];
  for (let i = 0; i < ks.length; i++) for (let j = i + 1; j < ks.length; j++) { const a = rect(X[ks[i]]), c = rect(X[ks[j]]);
    if (a[0] < c[0] + c[2] && c[0] < a[0] + a[2] && a[1] < c[1] + c[3] && c[1] < a[1] + a[3]) r.uv.push(ks[i] + "/" + ks[j]); }
  r.sc = B.sc; r.stand = -P.stand.ky * B.sc; r.sitFl = P.sit.fl; r.lean = -P.sit.br; r.len = B.bl * B.sc; r.eye = [P.stand.eye, P.sit.eye, P.sleep.eye];
  r.same = id === "beagle" ? JSON.stringify(P) === JSON.stringify(o.DOG_POSE) || ["stand", "sleep"].every((m) => Object.keys(P[m]).every((f) => Math.abs(P[m][f] - o.DOG_POSE[m][f]) < 1e-9)) : null;
  out[id] = r;
}
const names = []; for (const b of ["husky", "", "nope", "constructor", "__proto__", 7]) { S.breed = b; names.push(o.breedNow()); }
console.log(JSON.stringify({ out, names }));""", part)
        self.assertEqual(res["names"], ["husky", "beagle", "beagle", "beagle", "beagle", "beagle"])
        out = res["out"]
        self.assertEqual(list(out), self.IDS)
        for bid, r in out.items():
            self.assertEqual((r["odd"], r["nan"], r["uv"]), ([], [], []), bid)
            self.assertEqual(r["eye"], [1, 1, 0], bid)                       # every breed sleeps with its eyes shut
            self.assertTrue(0.05 <= r["lean"] <= 0.95 and r["sitFl"] >= 1.6, (bid, r))
        self.assertTrue(out["beagle"]["same"])
        self.assertIn('poses: id === "beagle" ? DOG_POSE : breedPoses(B)', char)   # the default dog's poses are the old numbers themselves
        tall = {b: out[b]["stand"] for b in self.IDS}
        self.assertLess(tall["chihuahua"], tall["beagle"]); self.assertLess(tall["corgi"], tall["beagle"])
        self.assertLess(tall["dachshund"], tall["beagle"]); self.assertGreater(tall["golden"], tall["beagle"])
        self.assertGreater(out["dachshund"]["len"], out["beagle"]["len"])
        self.assertLess(out["corgi"]["lean"], out["beagle"]["lean"])           # short legs: a flatter back when sitting
        # the Samoyed is the beagle's build (the same head, snout, legs and poses), fluffed out; only its tail is carried its own way
        self.assertIn('samoyed:   { bl: 9.5, bh: 3, bw: 3.25, lt: 1.25, ear: ["prick", 3, 2], tail: [5, 1.5, 0], tailPose: [0.55, 0.3, -1.5],', char)
        self.assertEqual((out["samoyed"]["sc"], out["samoyed"]["stand"] - 1), (1, out["beagle"]["stand"]))   # (a deeper, fluffier body: a unit taller)
        # the chihuahua's ears are parts of its head (broad, pink inside), not the plain standing pair
        chi = char[char.index("  chihuahua: {"):char.index("  corgi:")]
        self.assertIn('ear: ["parts"]', chi)
        self.assertEqual(chi.count('on: "head", pair: true'), 2)
        self.assertIn('inner: "i"', chi)
        self.assertIn('if (ek === "parts") { delete raw.earR; delete raw.earL; }', char)

    def test_every_pose_and_the_look_work_for_every_breed(self):
        char, scene = read("character.js").decode(), read("scene.js").decode()
        # one rig and one set of rules: the breed changes only what is drawn, never how the dog behaves
        self.assertIn("const to = dogKit().poses[mode]", char)
        draw = char[char.index("function drawDog(g, x, y, dog, t) {"):char.index("function drawShadow")]
        for part in ("dog.headPitch", "dog.headYaw", "dog.walkAmp", "P.eye > 0.5 ? kit.awake : kit.asleep", "wag"):
            self.assertIn(part, draw)
        self.assertNotIn("breed", char[char.index("function updateDog"):char.index("function update(dt)")].lower())
        self.assertIn("const B = breed || dogBreed(S.breed)", scene)
        self.assertNotIn("breed", scene[scene.index("function update(dt)"):scene.index("function paint(dt)")].lower())

    def test_our_own_art_only(self):
        for name in ("scene.js", "character.js"):
            js = read(name).decode()
            dog = js[js.index("dog companion (our own design)"):js.index("function drawShadow" if name == "character.js" else "// Hearts: sprite, timing")]
            for bad in ("drawImage(im", "new Image", ".png", "fetch(", "http"):
                self.assertNotIn(bad, dog, (name, bad))


class ThemedControls(unittest.TestCase):
    """controls.js: the themed select (the browser's own menu can't be styled), plus CSS-only checkbox and scrollbars."""

    def test_wired_into_the_page(self):
        html, js, css = (read(n).decode() for n in ("index.html", "app.js", "app.css"))
        css = read("controls.css").decode() + css   # the select's own rules: one sheet for every page
        self.assertLess(html.index("/static/controls.js"), html.index("/static/app.js"))
        self.assertIn("themeControls(document);", js)
        _, code, h = load_main().page(FakeRequest("GET", "/static/controls.js"))
        self.assertEqual((code, h["Content-Type"]), (200, "text/javascript; charset=utf-8"))
        # Every select on the page is a plain <select class="inp"> that the component picks up.
        selects = re.findall(r"<select\b[^>]*>", html)
        self.assertGreaterEqual(len(selects), 3)
        self.assertTrue(all('class="inp"' in s and "multiple" not in s for s in selects), selects)
        for rule in ("select.tsel-native { display: none; }", ".tsel-box:focus-visible", ".tsel-opt.on",
                     '.check input[type="checkbox"] { appearance: none;', '.check input[type="checkbox"]:focus-visible',
                     "scrollbar-color:", "::-webkit-scrollbar-thumb", "::-webkit-inner-spin-button"):
            self.assertIn(rule, css)
        self.assertNotIn("accent-color", css)  # no control is left to the browser's default look

    def test_component_is_accessible_and_inert(self):
        js = read("controls.js").decode()
        for needle in ('"role", "combobox"', '"aria-haspopup", "listbox"', '"aria-expanded"', '"aria-controls"',
                       '"role", "listbox"', '"role", "option"', '"aria-selected"', '"aria-activedescendant"',
                       '"aria-labelledby"', '"aria-disabled"', 'new Event("change", { bubbles: true })'):
            self.assertIn(needle, js)
        for key in ("ArrowDown", "ArrowUp", "Home", "End", "Enter", "Escape", "Tab"):
            self.assertIn('"' + key + '"', js)
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "style=", "cssText", "http"):
            self.assertNotIn(banned, js)

    def test_one_dropdown_for_every_page_that_has_a_select(self):
        """UI feedback applies app-wide: a page with a <select> uses the shared control, not the browser's menu."""
        pages = [n for n in sorted(os.listdir(STATIC)) if n.endswith(".html")]
        with_selects = [n for n in pages if "<select" in read(n).decode()]
        self.assertEqual(with_selects, ["index.html", "seed.html"])
        for name, own_css, own_js in (("index.html", "app.css", "app.js"), ("seed.html", "seed.css", "seed.js")):
            html, js = read(name).decode(), read(own_js).decode()
            sheet = '<link rel="stylesheet" href="/static/controls.css">'
            self.assertIn(sheet, html, name)
            self.assertLess(html.index(sheet), html.index(f'href="/static/{own_css}"'), name)      # the page's sheet can adjust it
            self.assertLess(html.index('src="/static/controls.js"'), html.index(f'src="/static/{own_js}"'), name)
            self.assertRegex(js, r"themeControls\(document\)", name)
            for sel in re.findall(r"<select\b[^>]*>", html):
                self.assertIn('class="inp"', sel)        # still a usable field if the script never runs
                self.assertNotIn("multiple", sel)
        # every select has a name the themed box can take: a wrapping label's <span>, a <label for>, or aria-label
        seed = read("seed.html").decode()
        for ident in re.findall(r'<select class="inp" id="([A-Za-z]+)"', seed):
            self.assertIn(f'for="{ident}"', seed, ident)
        ctl = read("controls.js").decode()
        self.assertIn('const text = label && (label.querySelector("span") || (label.contains(select) ? null : label));', ctl)
        # the rules live in one sheet only, served like any other
        for other in ("app.css", "seed.css"):
            self.assertNotRegex(read(other).decode(), r"(?m)^\.tsel-(box|opt|list|value|chev)\b", other)
        _, code, h = load_main().page(FakeRequest("GET", "/static/controls.css"))
        self.assertEqual((code, h["Content-Type"]), (200, "text/css; charset=utf-8"))
        self.assertNotIn("url(", read("controls.css").decode())   # it names no other file (textures come from the page's variables)

    def test_the_list_is_placed_on_the_screen_by_script_and_44px_on_touch(self):
        css, js = read("controls.css").decode(), read("controls.js").decode()
        self.assertIn(".tsel-list { position: fixed;", css)                    # not clipped by a scrolling panel
        self.assertIn("max-width: calc(100vw - 16px);", css)
        self.assertIn("overflow-wrap: anywhere;", css)
        touch = css[css.index("@media (pointer: coarse), (max-width: 520px) {"):]
        self.assertIn(".tsel-box, .tsel.sm .tsel-box, .tsel-opt, .tools .tsel-opt { min-height: 44px; }", touch)
        self.assertIn(".tsel-box, .tsel.sm .tsel-box, .tsel-opt, .tools .tsel-opt, .tsel-list { font-size: 16px; }", touch)   # values: 16 px on a phone (no iOS zoom)
        # CSSOM writes only (allowed by style-src 'self'); listeners for scroll and resize only while a list is open
        self.assertIn('s.left = p.left + "px"; s.top = p.top + "px"; s.maxHeight = p.height + "px";', js)
        self.assertEqual(js.count('window.addEventListener("scroll", follow, true)'), 1)
        self.assertEqual(js.count('window.removeEventListener("scroll", follow, true)'), 1)
        self.assertNotIn("scrollIntoView", js[js.index("function themeSelect"):js.index("function themeControls")])

    def test_focus_rings_are_for_the_keyboard_on_every_page(self):
        """A click or a tap never draws a focus ring (the scene took one on every click); Tab brings it back."""
        js, css, app, seed = (read(n).decode() for n in ("controls.js", "controls.css", "app.css", "seed.css"))
        self.assertIn(":root.ptr :focus-visible { outline: none !important; }", css)
        track = js[js.index("// ---- Focus rings are for the keyboard"):]
        self.assertIn('if (typeof document !== "undefined") {', track)                 # (tests load this file without a page)
        self.assertIn('for (const type of ["pointerdown", "mousedown", "touchstart"]) document.addEventListener(type, () => mark(true), { capture: true, passive: true });', track)
        self.assertIn('document.addEventListener("keydown", (e) => { if (keyboardInUse(e.key, e.target)) mark(false); }, true);', track)
        self.assertIn('if (root.classList.contains("ptr") !== on)', track)             # changes the page only when the answer changes
        # every page with something to click that can hold the focus loads it
        for page in ("index.html", "seed.html"):
            html = read(page).decode()
            self.assertIn('src="/static/controls.js"', html, page)
            self.assertIn('href="/static/controls.css"', html, page)
        # rings drawn as a shadow, which the outline rule can't reach, say it themselves
        self.assertIn(":root:not(.ptr) canvas#fg:focus-visible { box-shadow:", app)
        self.assertIn(":root:not(.ptr) .logbox:focus-visible { box-shadow: inset 0 0 0 2px #fff3b0; }", app)
        for name, sheet in (("app.css", app), ("seed.css", seed), ("controls.css", css)):
            for rule in re.findall(r"(?m)^([^\n{}]*:focus-visible[^{]*)\{([^}]*)\}", sheet):
                if "box-shadow" in rule[1] and "243,176" in rule[1].replace(" ", ""):
                    self.assertIn(":root:not(.ptr)", rule[0], (name, rule[0]))
            # no ring on plain :focus (which a click also gives), only the fields' white frame
            for sel, body in re.findall(r"(?m)([^\n{}]*:focus\b(?!-)[^{]*)\{([^}]*)\}", sheet):
                self.assertNotIn("#fff3b0", body, (name, sel))
        # the keyboard's ring itself is unchanged: the page's cream, 3 px
        self.assertIn("canvas#scene:focus-visible { outline: 3px solid #fff3b0; outline-offset: -5px; }", app)
        self.assertIn(".mm canvas:focus-visible", seed)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_which_keys_bring_the_rings_back(self):
        """After a click, any key that moves or acts brings the rings back; keys being used (walking, panning, typing) don't."""
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const f = vm.runInContext("keyboardInUse", ctx);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([k, on]) => f(k, on))));
"""
        button, div, canvas, text = {"tagName": "BUTTON"}, {"tagName": "DIV"}, {"tagName": "CANVAS"}, {"tagName": "INPUT", "type": "text"}
        area = {"tagName": "TEXTAREA"}
        cases = [((k, t), True) for k in ("Tab", "Escape") for t in (button, div, canvas, text, area, None)]   # these two everywhere
        cases += [(("Enter", t), True) for t in (text, {"tagName": "INPUT", "type": "search"}, {"tagName": "INPUT"})]   # sends a one-line box
        cases += [(("Enter", area), False)]                                                                       # a new line
        cases += [((k, t), True) for k in ("ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", " ", "Escape", "Home", "End", "PageUp", "PageDown")
                  for t in (button, div, {"tagName": "INPUT", "type": "checkbox"}, {"tagName": "SUMMARY"}, None)]
        cases += [((k, t), False) for k in ("Shift", "Control", "Alt", "Meta", "CapsLock", "a", "d", "w", "1", "F5") for t in (button, div, canvas, text)]
        # keys being used, not moving the focus: the scene and the maps (walk, jump, pan), and typing
        cases += [((k, canvas), False) for k in ("ArrowLeft", "ArrowRight", "ArrowUp", " ", "Enter", "Home")]
        cases += [((k, t), False) for k in ("ArrowLeft", "Home", " ")
                  for t in (text, {"tagName": "INPUT", "type": "search"}, {"tagName": "INPUT"}, {"tagName": "TEXTAREA"}, {"tagName": "DIV", "isContentEditable": True})]
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "controls.js"), json.dumps([c for c, _ in cases])],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (case, want), have in zip(cases, json.loads(out)):
            self.assertEqual(have, want, case)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_where_the_list_opens(self):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const f = vm.runInContext("selectPlace", ctx);
console.log(JSON.stringify(JSON.parse(process.argv[2]).map((a) => f(...a))));
"""
        box = lambda left, top, w=200, h=36: {"left": left, "top": top, "right": left + w, "bottom": top + h}
        cases = [
            ((box(100, 100), 200, 160, 1280, 800, 220), {"left": 100, "top": 138, "height": 160, "up": False}),   # room below
            ((box(100, 700), 200, 160, 1280, 800, 220), {"left": 100, "top": 538, "height": 160, "up": True}),    # near the bottom: upwards
            ((box(100, 100), 200, 600, 1280, 800, 220), {"left": 100, "top": 138, "height": 220, "up": False}),   # a long list is capped and scrolls
            ((box(1180, 100, 92), 240, 160, 1280, 800, 220), {"left": 1032, "top": 138, "height": 160, "up": False}),   # pulled in from the right edge
            ((box(-30, 100), 200, 160, 1280, 800, 220), {"left": 8, "top": 138, "height": 160, "up": False}),     # and from the left
            ((box(10, 400, 370), 370, 400, 390, 500, 244), {"left": 10, "top": 154, "height": 244, "up": True}),   # a phone: more room above
            ((box(10, 100, 370), 370, 400, 390, 260, 244), {"left": 10, "top": 138, "height": 114, "up": False}),  # a short window: as tall as fits
            ((box(10, 60, 370), 370, 400, 390, 150, 244), {"left": 10, "top": 8, "height": 88, "up": True}),      # hardly any room: still two rows, on screen
        ]
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "controls.js"), json.dumps([c for c, _ in cases])],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (case, want), have in zip(cases, json.loads(out)):
            self.assertEqual(have, want, case)
            self.assertGreaterEqual(have["top"], 8)
            self.assertLessEqual(have["left"] + case[1], max(case[3] - 8, 8 + case[1]))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_keys_and_type_ahead(self):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const R = (src) => vm.runInContext(src, ctx);
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify({
  keys: cases.keys.map(([k, a, n]) => R("selectKeyTarget")(k, a, n)),
  typed: cases.typed.map(([t, a]) => R("typeAheadIndex")(cases.labels, t, a)),
}));
"""
        labels = ["survival", "creative", "adventure", "spectator", "Sandbox"]
        keys = [(("ArrowDown", 0, 3), 1), (("ArrowDown", 2, 3), 2), (("ArrowUp", 0, 3), 0), (("ArrowUp", 2, 3), 1),
                (("Home", 2, 3), 0), (("End", 0, 3), 2), (("PageDown", 0, 3), 2), (("PageUp", 2, 3), 0),
                (("x", 1, 3), -1), (("ArrowDown", 0, 0), -1), (("Enter", 0, 3), -1)]
        typed = [(("c", 0), 1), (("a", 0), 2), (("s", 0), 3), (("s", 3), 4), (("s", 4), 0),   # one letter cycles
                 (("ss", 0), 3), (("sp", 0), 3), (("sa", 0), 4), (("SU", 2), 0), (("su", 0), 0),
                 (("z", 0), -1), (("", 0), -1), (("adv", -1), 2), (("c", -1), 1)]
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "controls.js"),
                              json.dumps({"labels": labels, "keys": [k for k, _ in keys], "typed": [t for t, _ in typed]})],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        got = json.loads(out)
        for (case, want), have in zip(keys, got["keys"]):
            self.assertEqual(have, want, case)
        for (case, want), have in zip(typed, got["typed"]):
            self.assertEqual(have, want, case)


class SkinHeads(unittest.TestCase):
    def test_heads_use_the_same_origin_skin_proxy_only(self):
        js = read("app.js").decode()
        block = js[js.index("const SKIN_PER_MIN"):js.index("function toast(")]
        self.assertIn('fetch("/api/skin", { method: "POST"', block)
        self.assertIn("body: JSON.stringify({ name })", block)           # the name is never in the URL
        self.assertIn('r.headers.get("Content-Type") !== "image/png"', block)
        self.assertIn("USER_RE.test(name)", block)
        for banned in ("http:", "https:", "createObjectURL", "blob:", "innerHTML", "new Image", ".src"):
            self.assertNotIn(banned, block)
        # Paced inside the proxy's per-address cap on new lookups (it answers "no skin" past the cap),
        # and a miss is retried later rather than remembered as "no skin" straight away.
        per_minute = int(re.search(r"SKIN_PER_MIN = (\d+)", block).group(1))
        self.assertLess(per_minute, getattr(load_main().skin, "IP_LOOKUPS_PER_MIN", 6))
        self.assertRegex(block, r"SKIN_RETRIES = \[\d+, \d+\]")
        self.assertIn("SKINS.delete(key); skinQueue.push(name)", block)
        self.assertNotIn("name", re.search(r"localStorage\.setItem\(([^;]*);", block).group(1))  # times only
        self.assertNotIn("localStorage.setItem(\"mc-skin:", block)  # skins are kept per tab only (sessionStorage)
        self.assertIn("SKIN_KEEP", block)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_lookups_never_exceed_the_pace(self):
        js = read("app.js").decode()
        fn = js[js.index("function skinWait("):js.index("function paintFace(")]
        script = "const SKIN_PER_MIN = 5;" + fn + """
let times = [], now = 1e6, started = [];
for (let step = 0; step < 4000; step++) {            // a queue that is never empty, polled every 100 ms
  const w = skinWait(times, now);
  if (w === 0) { times.push(now); started.push(now); }
  now += 100;
}
let worst = 0;
for (const t of started) worst = Math.max(worst, started.filter((u) => u >= t && u < t + 60000).length);
console.log(JSON.stringify([started.length, worst, skinWait([now - 61000, now - 100], now), skinWait([now-5,now-4,now-3,now-2,now-1], now) > 59000]));
"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout
        total, worst, free, blocked = json.loads(out)
        self.assertEqual((worst, free, blocked), (5, 0, True))  # never more than 5 in any minute
        self.assertGreaterEqual(total, 30)                       # and it does keep going (400 s -> 5 a minute)
        csp = load_main().CSP
        self.assertIn("connect-src 'self'", csp)
        self.assertNotIn("blob:", csp)


class Character(unittest.TestCase):
    """The walkable character (character.js): generated from the prototype, served like the other scripts."""

    def test_committed_file_matches_its_sources(self):
        out = subprocess.run(["python3", os.path.join(ROOT, "scripts", "make-character.py"), "--check"],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_served_and_loaded_last(self):
        main = load_main()
        body, code, h = main.page(FakeRequest("GET", "/static/character.js"))
        self.assertEqual((code, h["Content-Type"]), (200, "text/javascript; charset=utf-8"))
        html = read("index.html").decode()
        self.assertLess(html.index("/static/app.js"), html.index("/static/character.js"))  # it reads app.js's S and KEY
        self.assertLess(html.index("/static/hearts.js"), html.index("/static/character.js"))
        self.assertIn('class="grp hide" id="charGrp"', html)   # hidden until character.js runs
        for needed in ('id="scene"', 'data-key="character"', 'id="meForm"', 'id="meName"', 'id="playHint"'):
            self.assertIn(needed, html)

    def test_stylesheet_has_no_merge_leftovers(self):
        css = read("app.css").decode()
        self.assertFalse(re.search(r"^(<{7}|={7}|>{7})", css, re.M))
        self.assertIn("canvas#scene { display: none;", css)

    def test_one_function_no_inline_code_no_eval(self):
        js = read("character.js").decode()
        self.assertTrue(js.rstrip().endswith("})();"))
        self.assertIn("\n(function () {\n", js)
        for banned in ("eval(", "new Function", "innerHTML", "document.write", "http://", "https://"):
            self.assertNotIn(banned, js, banned)
        self.assertIn('"X-Key": KEY', js)       # the skin request carries the page key
        self.assertIn('method: "POST"', js)    # and the name goes in the body


class FirstPaint(unittest.TestCase):
    """No flash on load: one texture sheet, versioned addresses cached for good, one fade-in."""

    @classmethod
    def setUpClass(cls):
        cls.main = load_main()

    def get(self, path, v=None):
        return self.main.page(FakeRequest("GET", path, args={"v": v} if v else None))

    def test_sheet_matches_the_generator_and_the_page(self):
        spec = importlib.util.spec_from_file_location("sheet", os.path.join(ROOT, "scripts", "make-texture-sheet.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.build(), read("textures/sheet.png"), "re-run scripts/make-texture-sheet.py")
        scene = read("scene.js").decode()
        names = re.search(r"const SHEET_TILES = \[(.*?)\];", scene, re.S).group(1)
        self.assertEqual(re.findall(r'"([a-z0-9_]+)"', names), mod.TILES)
        self.assertIn(f"SHEET_COLS = {mod.COLS}, WATER_FRAMES = {mod.FRAMES}", scene)
        # every tile is the original, pixel for pixel
        w, h, rows = mod.decode(read("textures/sheet.png"))
        self.assertEqual((w, h), (256, 48))
        for i, name in enumerate(mod.TILES):
            _, _, tile = mod.decode(read(f"textures/{name}.png"))
            x, y = (i % 16) * 16, (i // 16) * 16
            self.assertEqual([bytes(r[x * 4:(x + 16) * 4]) for r in rows[y:y + 16]], [bytes(r) for r in tile], name)
        tmap = scene[scene.index("const TEXTURE_MAP = {"):scene.index("const SHEET_SRC")]
        used = re.findall(r'"([a-z][a-z0-9_]+)"', tmap)
        self.assertGreater(len(used), 15)
        for name in used:
            self.assertIn(name, mod.TILES)

    def test_every_static_reference_is_versioned(self):
        versions = self.main.STATIC_VERSIONS
        self.assertEqual(set(versions), set(self.main.STATIC))
        html = self.get("/")[0].decode()
        texts = {"/": html, **{p: self.main.STATIC[p][0].decode() for p in self.main.STATIC if p.endswith((".js", ".css"))}}
        seen = set()
        for where, text in texts.items():
            for ref in re.findall(r"/static/[A-Za-z0-9_./-]+\.(?:js|css|png|svg|ttf)[^\s\"')]*", text):
                path, _, query = ref.partition("?")
                self.assertIn(path, self.main.STATIC, ref)
                self.assertEqual(query, "v=" + versions[path], (where, ref))
                # a script or style sheet may only point at files that are not rewritten themselves
                self.assertTrue(where == "/" or not path.endswith((".js", ".css")), (where, ref))
                seen.add(path)
        for needed in ("/static/app.js", "/static/app.css", "/static/character.js", "/static/ps2p.ttf", "/static/textures/sheet.png",
                       "/static/textures/oak_planks.png", "/static/textures/dirt.png", "/static/favicon-online.svg",
                       # the chat: its two lazily loaded scripts are named in the page (a <template>), so they are stamped too
                       "/static/chat.js", "/static/chat.css", "/static/chat-push.js", "/static/chatpush/firebase.js"):
            self.assertIn(needed, seen)
        # files on disk are untouched: only what is served carries the version
        self.assertNotIn(b"?v=", read("index.html") + read("app.css") + read("scene.js"))

    def test_a_changed_file_changes_its_address_and_that_of_what_uses_it(self):
        files = {"/static/a.css": (b"x{background:url(/static/b.png)} /static/nope.png /static/c.js", "t"),
                 "/static/b.png": (b"1", "t"), "/static/c.js": (b"", "t")}
        out, v1 = self.main._version_assets(files)
        self.assertEqual(out["/static/a.css"][0],
                         f"x{{background:url(/static/b.png?v={v1['/static/b.png']})}} /static/nope.png /static/c.js".encode())
        self.assertEqual(out["/static/b.png"][0], b"1")
        _, v2 = self.main._version_assets(dict(files, **{"/static/b.png": (b"2", "t")}))
        self.assertNotEqual(v1["/static/b.png"], v2["/static/b.png"])
        self.assertNotEqual(v1["/static/a.css"], v2["/static/a.css"])   # it names b.png's new address
        self.assertEqual(v1["/static/c.js"], v2["/static/c.js"])        # untouched files keep theirs (and stay cached)
        for v in v1.values():
            self.assertRegex(v, r"^[0-9a-f]{10}$")

    def test_caching(self):
        for path in ("/static/app.js", "/static/textures/sheet.png", "/static/ps2p.ttf"):
            v = self.main.STATIC_VERSIONS[path]
            body, code, headers = self.get(path, v)
            self.assertEqual((code, headers["Cache-Control"]), (200, "public, max-age=31536000, immutable"), path)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            for other, cache in ((None, "private, max-age=3600"), ("0" * 10, "private, no-store"), (v + "x", "private, no-store"),
                                 (self.main.STATIC_VERSIONS["/static/app.css"], "private, no-store")):
                body2, code, headers = self.get(path, other)   # not the current version: never kept for long
                self.assertEqual((code, headers["Cache-Control"], body2), (200, cache, body), (path, other))
            body2, code, headers = self.main.page(FakeRequest("GET", path, args={"v": ""}))
            self.assertEqual(headers["Cache-Control"], "private, no-store")
        _, code, headers = self.get("/", v)
        self.assertEqual((code, headers["Cache-Control"]), (200, "private, no-store"))   # the page itself: never cached
        _, code, headers = self.main.page(FakeRequest("GET", "/api/status", "wrong-key", args={"v": v}))
        self.assertEqual((code, headers["Cache-Control"]), (404, "private, no-store"))

    def test_page_starts_hidden_and_preloads_what_the_first_paint_needs(self):
        html, css, app = read("index.html").decode(), read("app.css").decode(), read("app.js").decode()
        self.assertIn('<body class="boot">', html)
        for href, kind in (("/static/ps2p.ttf", 'as="font" type="font/ttf" crossorigin'), ("/static/textures/sheet.png", 'as="image"'),
                           ("/static/textures/oak_planks.png", 'as="image"'), ("/static/textures/dirt.png", 'as="image"')):
            self.assertIn(f'<link rel="preload" href="{href}" {kind}>', html)
        self.assertLess(html.index('rel="preload"'), html.index('rel="stylesheet"'))
        self.assertIn("body.boot canvas#bg, body.boot canvas#fg, body.boot canvas#scene, body.boot .screen { opacity: 0;", css)
        # the character scene (on by default) takes its tiles from the same sheet and is waited for too
        char = read("character.js").decode()
        self.assertIn("if (typeof liveTile === \"function\") return liveTile(name);", char)
        self.assertIn("im.src = SHEET_SRC;", char)
        self.assertIn("window.bootWaits", char)
        self.assertIn("window.bootWaits", app)
        self.assertNotRegex(char, r'"/static/textures/[a-z_]+\.png"')
        self.assertIn("boot-safe", css)                       # shows the page even if no script runs
        self.assertIn('document.body.classList.remove("boot")', app)
        self.assertIn("setTimeout(reveal, BOOT_MAX)", app)    # never waits longer than this
        self.assertRegex(app, r"const BOOT_MAX = [1-9][0-9]{2};")
        self.assertNotIn("<style", html)
        self.assertNotIn("style=", html)

    def test_tab_snapshot_holds_no_names_key_or_money(self):
        app = read("app.js").decode()
        keys = re.search(r"const SNAP_KEYS = \[(.*?)\];", app, re.S).group(1)
        for private in ("players", "moderators", "budget\"", "activity", "worlds", "online_players", "export", "disk"):
            self.assertNotIn('"' + private, keys + '"')
        snap = app[app.index("function saveSnap"):app.index("function loadSnap")]
        self.assertNotRegex(snap, r"\bKEY\b")
        self.assertNotIn("gToken", snap)
        self.assertNotIn("localStorage", snap)

    def test_polls_redraw_only_what_changed(self):
        app = read("app.js").decode()
        for fn, what in (("renderWorlds", "worlds"), ("renderPlayers", "players"), ("renderBackups", "backups"),
                         ("renderBudget", "budget"), ("renderOnline", "online"), ("renderActivity", "activity"),
                         ("renderRoles", "roles")):
            body = app[app.index(f"function {fn}("):]
            body = body[:body.index("\n}\n")]
            self.assertIn(f'changed("{what}"', body, fn)
        # The log panel goes further: it compares line by line and only adds or removes what differs.
        logs = app[app.index("function drawLogs("):app.index("// What a refresh may not take away")]
        self.assertIn("if (!same) {", logs)
        self.assertNotIn(".textContent =", logs)
        self.assertNotIn("innerHTML", logs)
        self.assertIn("setText(status,", logs)
        render = app[app.index("function render() {"):app.index("function renderRoles")]
        self.assertNotIn(".textContent =", render.replace('al.textContent = ""', "").replace("al.textContent = line", "").replace("code.textContent", ""))
        self.assertNotIn("classList.toggle", render)
        # the sign-in box is change-only too (its button is plain HTML, never rebuilt)
        signin = app[app.index("function renderSignin() {"):app.index('$("gSignBtn").onclick')]
        self.assertNotIn("classList.toggle", signin)
        self.assertNotIn(".textContent =", signin)


class HowToJoin(unittest.TestCase):
    """The help screen: operator commands as styled cards, and text that matches what the server does."""

    def test_command_cards_are_styled_and_built_without_html(self):
        js, css = read("app.js").decode(), read("app.css").decode()
        fn = js[js.index("function renderHelp()"):js.index("// ---------------------------------------------------------------- boot")]
        for cls in ("cmd-top", "cmd-syn", "cmd-desc", "cmd-ex", "cmd-eg", "minibtn"):
            self.assertIn('"' + cls + '"', fn)
        self.assertNotIn("btn copy", fn)          # not the full-size menu button
        self.assertNotIn("innerHTML", fn)
        # Every class the cards use has a rule (the list had none, so it fell back to the browser's serif and bullets).
        for rule in (".cmds { list-style: none;", ".cmd {", ".cmd-top {", ".cmd-top .cmd-syn", ".cmds .cmd-desc { font:", ".cmds .cmd-ex { font:"):
            self.assertIn(rule, css)

    def test_text_matches_current_behaviour(self):
        html, js = read("index.html").decode(), read("app.js").decode()
        help_ = html[html.index('id="helpScreen"'):html.index("</section>", html.index('id="helpScreen"'))]
        self.assertNotIn("about 3 minutes", help_)
        self.assertIn("owner or a moderator", help_)                 # either can add a player
        self.assertIn("Only the owner can make someone an operator", help_)
        cmds = js[js.index("const CMDS = ["):js.index("function renderHelp()")]
        self.assertNotIn("Prefer Server settings", cmds)
        self.assertEqual(cmds.count("until the server next starts"), 3)   # /whitelist, /op, /difficulty
        self.assertIn('"!backup"', cmds)
        # Each entry is [syntax, description, example], all plain text.
        self.assertEqual(len(re.findall(r'^  \["', cmds, re.M)), 14)


if __name__ == "__main__":
    unittest.main()
