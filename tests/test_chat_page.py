"""Web chat in the browser: the bar and panel (functions/static/chat.js, chat.css), the push adapter
(chat-push.js) and the vendored SDK bundle it loads (static/chatpush, scripts/build-chat-push.sh).

The decisions (which lines are shown, what counts as unread, when a sent message has failed, how
long to wait, what each visitor is told) are plain functions at the top of chat.js and run here
with node; the rest is checked in the source and the markup."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import FakeRequest, ROOT, load_main

STATIC = os.path.join(ROOT, "functions", "static")
PUSH = os.path.join(STATIC, "chatpush")
SRC = os.path.join(ROOT, "scripts", "chatpush")
NODE = shutil.which("node")


def read(name, root=STATIC):
    with open(os.path.join(root, name), encoding="utf-8") as f:
        return f.read()


def js(expr):
    """Evaluate `expr` with chat.js loaded (no page: only its plain functions are used). Times are UTC."""
    script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
console.log(JSON.stringify(vm.runInContext(process.argv[2], ctx)));
"""
    out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "chat.js"), expr], capture_output=True, text=True, check=True,
                         timeout=30, env=dict(os.environ, TZ="UTC")).stdout
    return json.loads(out)


def line(n, k="chat", who="Pip_Harlow", text="hi", **more):
    t = 1798156800000 + (n * 1000 if isinstance(n, int) else 0)
    return dict({"n": n, "t": t, "k": k, "who": who, "text": text}, **more)


SID, SID2 = "abcd1234efgh", "zzzz9999yyyy"


class Wiring(unittest.TestCase):
    def setUp(self):
        self.html, self.chat, self.push, self.css = read("index.html"), read("chat.js"), read("chat-push.js"), read("chat.css")

    def test_page_loads_the_component_and_nothing_else_up_front(self):
        self.assertIn('<link rel="stylesheet" href="/static/chat.css">', self.html)
        self.assertIn('<script src="/static/chat.js" defer></script>', self.html)
        # before app.js, whose render() calls it; after tools.js like the other helpers
        self.assertLess(self.html.index("/static/tools.js"), self.html.index("/static/chat.js"))
        self.assertLess(self.html.index("/static/chat.js"), self.html.index("/static/app.js"))
        self.assertIn("renderSignin(); chatRender();", read("app.js"))
        # the adapter and the SDK are not script tags: they are loaded only when a chat can be read
        self.assertNotRegex(self.html, r'<script[^>]+chat-push')
        self.assertNotRegex(self.html, r'<script[^>]+chatpush')
        self.assertNotRegex(self.html, r'rel="(?:preload|prefetch|modulepreload)"[^>]+chat')
        self.assertIn('<template id="chatLazy"><a data-lazy="push" href="/static/chat-push.js"></a>'
                      '<a data-lazy="sdk" href="/static/chatpush/firebase.js"></a></template>', self.html)

    def test_lazy_scripts_get_their_version_from_the_page(self):
        # A script can't name another script by address (main._version_assets only stamps images and
        # the font into scripts), so both lazy addresses live in index.html, which is stamped.
        for src in (self.chat, self.push, self.css):
            self.assertNotIn("/static/", src)
        self.assertIn('t.content.querySelector(\'[data-lazy="\' + which + \'"]\')', self.chat)
        self.assertIn('t.content.querySelector(\'[data-lazy="sdk"]\')', self.push)
        main = load_main()
        page = main.page(FakeRequest("GET", "/"))[0].decode()
        for path in ("/static/chat.js", "/static/chat.css", "/static/chat-push.js", "/static/chatpush/firebase.js"):
            self.assertIn(f'"{path}?v={main.STATIC_VERSIONS[path]}"', page, path)
            body, code, h = main.page(FakeRequest("GET", path))
            self.assertEqual(code, 200, path)
            self.assertIn("text/css" if path.endswith(".css") else "text/javascript", h["Content-Type"])
        # the licence and the checksums are not served
        self.assertNotIn("/static/chatpush/SHA256SUMS", main.STATIC)

    def test_nothing_is_parsed_as_html_or_code(self):
        for name, src in (("chat.js", self.chat), ("chat-push.js", self.push)):
            for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText",
                           'setAttribute("style"', "http://", "https://", "sessionStorage", "indexedDB", "document.cookie"):
                self.assertNotIn(banned, src, (name, banned))
        self.assertNotIn("localStorage", self.push)                       # the adapter keeps nothing at all
        self.assertEqual(self.chat.count("localStorage"), 2)              # chat.js: only through the page's safe storage helper (and one comment)
        self.assertIn("safeStore(() => localStorage)", self.chat)
        self.assertNotIn("url(", self.css)
        self.assertNotIn("@import", self.css)
        block = self.html[self.html.index('id="chatShade"'):self.html.index('<template id="chatLazy">')]
        self.assertNotIn("style=", block)
        self.assertNotRegex(block, r"\son[a-z]+=")

    def test_bar_markup_and_aria(self):
        h = self.html
        block = h[h.index('<section class="chat hide" id="chat"'):h.index('<template id="chatLazy">')]
        self.assertIn('<section class="chat hide" id="chat" aria-label="Server chat and who is online">', block)   # hidden until status.chat says read
        self.assertIn('<div class="chat-panel" id="chatPanel" hidden>', block)
        self.assertIn('id="chatFeed" role="log" aria-label="Chat from the game" aria-live="off" tabindex="0"', block)
        self.assertIn('id="chatToggle" type="button" aria-expanded="false" aria-controls="chatPanel">OPEN</button>', block)
        # The way out of the open panel is a × in its top row, away from SEND (they were neighbours and got mis-tapped).
        top = block[block.index('<div class="chat-top">'):block.index('<div class="chat-main">')]
        self.assertIn('<button class="btn chat-x" id="chatClose" type="button" aria-label="Close chat">&times;</button>', top)
        self.assertNotRegex(top, r">\s*(CHAT|ONLINE)")   # the title is said once, in the bar
        self.assertLess(block.index('id="chatClose"'), block.index('id="chatFeed"'))   # focus order: ×, the lines, the box, SEND (top to bottom, as seen)
        self.assertIn('setCls(toggle, "hide", open);', self.chat)
        self.assertNotIn('"CLOSE"', self.chat)
        self.assertIn('chatEl("chatClose").onclick = () => chatSetOpen(false, true);', self.chat)
        # One rule for where the chat puts the focus: the home control that can be seen (OPEN is hidden while open).
        self.assertIn('(!chatIsOpen() ? chatEl("chatToggle") : usable ? input : chatEl("chatClose")).focus({ preventScroll: true });', self.chat)
        self.assertIn("const input = chatEl(\"chatInput\"), usable = !input.disabled && input.getClientRects().length > 0;", self.chat)
        self.assertEqual(self.chat.count('chatEl("chatToggle").focus('), 0)
        self.assertEqual(self.chat.count(".focus("), 2)                 # chatHome, and NEW (the feed, which is shown whenever NEW is)
        self.assertEqual(self.chat.count("chatHome();"), 3)             # opened/closed by hand, REMOVE, TRY AGAIN
        self.assertIn('<label class="offscreen" for="chatInput">Message to the players</label>', block)
        self.assertIn('id="chatInput" type="text" maxlength="100"', block)
        # Open, the bar is the panel's ONE bottom row: [dot] CHAT, one thing to say, "100 left". No row of
        # its own for the name, for a note, or for a warning: they take turns in the bar's status place.
        bar = block[block.index('<header class="chat-hd" id="chatBar">'):block.index("</header>")]
        order = ['id="chatDot"', 'id="chatTitle"', 'id="chatUnread"', 'id="chatWho"', '<p class="say hide" id="chatStatus" role="status" aria-live="polite"></p>',
                 '<span class="left hide" id="chatLeft"></span>', '<button class="btn gsign hide" id="chatSignin" type="button">SIGN IN</button>', 'id="chatToggle"']
        self.assertEqual(sorted(order, key=bar.index), order)
        for gone in ("chatNote", "chatFail", "chatFt", "chat-ft", "warnbox", "chatOnUp", "chatOnNote"):
            self.assertNotIn(gone, block)
        # focus order: the message box, SEND, then the bar's buttons
        self.assertLess(block.index('id="chatInput"'), block.index('id="chatSend"'))
        self.assertLess(block.index('id="chatSend"'), block.index('id="chatSignin"'))
        self.assertLess(block.index('id="chatSignin"'), block.index('id="chatToggle"'))
        self.assertIn('id="chatUnread"', block)
        # one window: the chat and, beside it, who is online (the corner text that said so is hidden with the bar)
        main = block[block.index('<div class="chat-main">'):block.index('<form class="chat-send hide" id="chatForm"')]
        self.assertLess(main.index('id="chatFeed"'), main.index('<aside class="chat-on hide" id="chatOn" aria-labelledby="chatOnHd">'))
        for part in ('<h3 id="chatOnHd">ONLINE</h3>', '<ul class="hide" id="chatOnNames"></ul>', 'id="chatOnCount"'):
            self.assertIn(part, main)
        self.assertIn('<p class="corner right" id="cornerStatus"></p>', h)                # still there for a page without the bar
        self.assertIn('id="chatNew" type="button" aria-label="New lines: jump to the newest">NEW</button>', block)
        # the panel comes before the bar, so OPEN raises it out of the bar and the bar never moves
        self.assertLess(block.index('id="chatPanel"'), block.index('id="chatBar"'))
        # after every screen (Tab reaches the menu first), before the scene
        self.assertLess(h.index('id="confirmScreen"'), h.index('id="chat"'))
        self.assertLess(h.index('id="chat"'), h.index('<canvas id="scene"'))
        # no class that would pull in another rule's font (.small is the page's small print)
        self.assertNotRegex(block, r'class="btn[^"]*\bsmall\b')

    def test_layout_rules(self):
        css = self.css
        # above .screen (5), below tooltips (60). Closed: 400 px, wider only where that stays clear of the settings column
        self.assertIn(".chat { position: fixed; right: 16px; bottom: 0; z-index: 9; width: clamp(400px, 50vw - 342px, 560px); max-width: calc(100vw - 32px);", css)
        self.assertRegex(read("app.css"), r"\.screen \{ position: fixed; inset: 0; display: none; z-index: 5; \}")
        self.assertRegex(read("app.css"), r"\.tip \{ position: fixed; left: 0; top: 0; z-index: 60;")
        self.assertIn(".chat.open { width: 760px; height: min(492px, calc(100vh - 16px));", css)   # open: wide, still anchored bottom right
        self.assertIn(".chat-on { flex: none; width: 170px;", css)
        self.assertIn(".chat-panel[hidden] { display: none; }", css)
        self.assertIn(".chat-hd .btn { flex: none; min-width: 66px; min-height: 44px; }", css)
        phone = css[css.index("@media (max-width: 700px) {"):]
        self.assertIn("body.has-chat { --chat-h: calc(64px + env(safe-area-inset-bottom, 0px)); }", phone)
        self.assertIn(".chat, .chat.open { left: 0; right: 0; width: auto; max-width: none;", phone)
        self.assertIn(".chat-main { flex-direction: column; gap: 6px; }", phone)                 # who is online: a row above the feed
        self.assertIn(".chat-on { order: -1; width: auto; max-height: 92px;", phone)
        self.assertIn("body.has-chat .screen { bottom: var(--chat-h); }", phone)                 # nothing sits behind the closed bar
        self.assertIn("body.has-chat .corner:not(.top) { bottom: calc(8px + var(--chat-h)); }", phone)
        self.assertIn("body.has-chat #cornerStatus { display: none; }", css)                     # said once: in the panel
        self.assertNotIn(".corner.right", css)
        self.assertIn("@media (max-width: 1460px) { body.has-chat .menu-screen { padding-bottom: 80px; } }", css)
        # a menu screen with the panel open: a lower panel, and the screen scrolls clear of it
        self.assertIn("body.chat-open:has(.menu-screen.on) .chat.open:not(.only-on) { height: min(492px, 45vh); }", css)
        self.assertIn("body.has-chat.chat-open .menu-screen { padding-bottom: calc(min(492px, 45vh) + 16px); }", css)
        # the world map: Drop pin and its line stand above the bar
        self.assertIn("body.has-chat .mm-pinbtn, body.has-chat .mm-said { bottom: 72px; }", css)
        self.assertIn(".mm-pinbtn { position: absolute; right: 8px; bottom: 8px; z-index: 1; }", read("app.css"))
        self.assertIn('document.querySelector(".menu-screen.on, .map-screen.on"); if (!scr) return;', read("app.js"))   # the map's Tab round includes the bar
        self.assertIn("interactive-widget=resizes-content", self.html)                    # an on-screen keyboard resizes the page, sheet and all
        # a phone on its side: closed, only CHAT and its button; open, below the top-right buttons
        short = css[css.index("@media (max-height: 500px) and (min-width: 701px) {"):css.index("/* Phones:")]
        for rule in (".chat:not(.open) { width: auto; }", ".chat:not(.open) .who { display: none; }", ".chat.open { height: calc(100vh - 64px);"):
            self.assertIn(rule, short)
        for motion in ("transition", "animation", "@keyframes"):
            self.assertNotIn(motion, css)                                                         # nothing to reduce
        self.assertIn(".chat .chat-feed > :first-child { margin-top: auto; }", css)

    def test_component_behaviour_in_the_source(self):
        c = self.chat
        self.assertIn('call("POST", "/api/chat/send", { text, id }, stop.signal)', c)   # the sender never supplies a name
        # the id is made once, when the message is queued, from the browser's random source; every try of it carries the same one
        self.assertIn('return Array.from(crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("");', c)
        self.assertEqual(c.count("chatNewId()"), 2)                                       # its definition, and chatSubmit (so TRY AGAIN, which goes through it, gets a new one)
        send = c[c.index("async function chatSendOne("):c.index("function chatRetry(")]
        self.assertIn("id = CHAT.pending[at].id;", send)
        # 15 s without an answer: given up, and treated as an answer that was lost
        self.assertIn("const stop = new AbortController(), timer = setTimeout(() => stop.abort(), CHAT_SEND_MS);", send)
        self.assertIn("const CHAT_SEND_MS = 15000;", c)
        self.assertIn("async function call(method, path, body, signal) {", read("app.js"))
        self.assertIn("if (signal) opts.signal = signal;", read("app.js"))
        # TRY AGAIN only while it can do something: the server up, this visitor allowed to send
        self.assertIn("again: !!p.again && on && !!c.send })));", c)
        # back from the background without push: nothing is called lost before the feed has answered once
        self.assertIn('if (CHAT.on && CHAT.push !== "live") CHAT.stale = true;', c)
        self.assertIn("CHAT.pending = chatSettle(CHAT.pending, CHAT.lines, now, CHAT.stale);", c)
        take = c[c.index("function chatTake("):c.index("// ---------------------------------------------------------------- sending", c.index("function chatTake("))]
        self.assertIn("CHAT.stale = false;", take)
        self.assertIn('call("GET", "/api/chat?after=" + after)', c)
        self.assertIn('getToken: () => call("GET", "/api/chat/token")', c)
        self.assertIn("const CHAT_POLL_MS = 2000,", c)
        # All of the chat is behind sign-in. Without status.chat.read nothing is started: the only ways to a request
        # (the adapter, a token, /api/chat, a send) all begin in chatStart, which is reached only past this line.
        render = c[c.index("function chatRender("):c.index("function chatStart(")]
        self.assertIn("if (!c.read) { chatForget(); chatPaint(); return; }", render)
        self.assertLess(render.index("if (!c.read) { chatForget(); chatPaint(); return; }"), render.index("chatStart()"))
        self.assertEqual(c.count("chatStart()"), 2)                                       # its definition, and chatRender past that line
        self.assertEqual(c.count("chatLoadPush()"), 2)                                    # its definition, and chatConnect
        self.assertEqual(c.count("chatConnect()"), 3)                                     # its definition, chatStart, chatReconnect
        for dead in ("usePush", "chatUsePush", "To talk, join the game"):
            self.assertNotIn(dead, c)                                                     # the friends' reading path is gone
        # a session that ended: closed, stopped, and nothing kept in memory, on the page or in the browser
        forget = c[c.index("function chatForget("):c.index("function chatClose(")]
        for part in ("chatStop(true);", "CHAT.mine.clear(); CHAT.seen = null;", 'if (feed && feed.firstChild) feed.textContent = "";',
                     'chatStore().del("mc-chat-seen");'):
            self.assertIn(part, forget)
        guest = c[c.index("function chatPaintGuest("):c.index("function chatPaint(")]
        for part in ('setCls(chatEl("chatFeed"), "hide", true);', 'setCls(chatEl("chatForm"), "hide", true);', "newest: null,", "false, 0,", "chatFootLine({ note: g.note }), null, g.signin);"):
            self.assertIn(part, guest)                                                    # no feed, no box, no newest line, no badge
        for never in ("CHAT.lines", "CHAT.pending", "chatUnread("):
            self.assertNotIn(never, guest)
        self.assertIn('setText(chatEl("chatTitle"), guest ? "ONLINE" : "CHAT");', c)
        # down, every time: let go, ask, and set the next try (which waits for a tab somebody looks at)
        state = c[c.index("function chatPushState("):c.index("function chatShouldPoll(")]
        for part in ("CHAT.gen++; chatClose();", "const wait = CHAT.backoff; CHAT.backoff = chatBackoff(wait);", "CHAT.retryTimer = setTimeout(chatReconnect, wait);",
                     "CHAT.steadyTimer = setTimeout(() => { CHAT.backoff = CHAT_TIMES.reconnect; }, CHAT_STEADY_MS);",
                     "if (document.hidden) { CHAT.retryDue = true; return; }"):
            self.assertIn(part, state)
        conn = c[c.index("function chatConnect("):c.index("function chatPushState(")]
        self.assertLess(conn.index("chatClose();"), conn.index("window.ChatPush.connect("))   # one connection per tab
        # back in front: one poll at once
        self.assertRegex(c, r'document\.addEventListener\("visibilitychange", \(\) => \{[^}]*?\s+if \(document\.hidden\) return;\s+CHAT\.back = Date\.now\(\);\s+if \(CHAT\.retryDue\) chatReconnect\(\);\s+chatPoll\(\);')
        # read in another tab: the badge goes here too
        self.assertIn('addEventListener("storage", (e) => {', c)
        self.assertIn('if (e.key !== "mc-chat-seen" || !(st && st.chat && st.chat.read)) return;', c)
        # a message of one's own is one element from Enter to its echo, and never "new"
        self.assertIn("key: p.key, t: p.at,", c)
        self.assertIn("if (!el) { el = chatLineEl(it); if (!it.own) added = true; }", c)
        self.assertIn("chatUnread(CHAT.lines, CHAT.seen, CHAT.sid, CHAT.mine)", c)
        for gone in ("WAIT", "Slow down", "CHAT.busy"):
            self.assertNotIn(gone, c)
        self.assertIn("return CHAT.on && !document.hidden && CHAT.push !== \"live\"", c)   # polls only while push is not live and somebody looks
        self.assertIn('const c = st && st.chat && typeof st.chat === "object" ? st.chat : null;', c)
        self.assertIn("if (!c) { chatForget(); return; }", c)                            # the feature is off: no bar, nothing started, nothing asked
        # Resting (the game server stopped, the VM still on to draw the map) is a stopped server to the chat.
        self.assertIn('const chatVm = () => (st.resting ? "TERMINATED" : st.status);', c)
        self.assertIn('const on = chatVm() === "RUNNING";', c)
        self.assertNotIn('st.status === "RUNNING"', c)
        self.assertNotIn("status: st.status", c)
        self.assertIn('if (e.key !== "Escape" || !chatIsOpen()) return;', c)
        self.assertIn("e.stopPropagation(); chatSetOpen(false, true);", c)               # Escape closes the panel, not the menu behind it
        self.assertIn('chatEl("chatStart").onclick = () => chatEl("startBtn").click();', c)
        self.assertIn('chatEl("chatSignin").onclick = () => chatEl("gSignBtn").click();', c)
        self.assertIn('chatStore().set("mc-chat-open", open ? "1" : "0");', c)
        self.assertIn('chatStore().set("mc-chat-seen", JSON.stringify(seen));', c)
        draw = c[c.index("function chatLineEl("):c.index("function chatFoot(")]
        self.assertIn("textContent", draw)
        self.assertNotIn("headFor(", c)                                                  # no skin lookups per line
        # app.js: the menu's Tab round includes the bar
        self.assertIn("const inside = scr.contains(at) || chat.contains(at);", read("app.js"))

    def test_adapter_follows_the_contract(self):
        p = self.push
        self.assertIn("window.ChatPush = { connect };", p)
        for part in ('F.initializeApp({ apiKey: t.key, projectId: t.project }', "F.initializeAuth(s.app, { persistence: F.inMemoryPersistence })",
                     "await F.signInWithCustomToken(s.auth, t.token);", "F.initializeFirestore(s.app, { localCache: F.memoryLocalCache() }, t.database)",
                     'F.doc(db, "meta", "current")', 'F.query(F.collection(db, "sessions", sid, "lines"), F.orderBy("n", "desc"), F.limit(WINDOW))',
                     "lines.reverse();", 'opts.onState("down")', 'opts.onState("live")', "F.signOut(s.auth)", "F.deleteApp(s.app)",
                     'document.addEventListener("visibilitychange", onVisible);',
                     # a token reads for 20 minutes: a new one with under 5 left, at once on coming back with under 2 left
                     "const TOKEN_MS = 20 * 60000;", "const RENEW_LEFT_MS = 5 * 60000;", "const VISIBLE_LEFT_MS = 2 * 60000;",
                     "const left = cur.until - Date.now();", "if (document.hidden || left >= margin) return;",
                     "if (left <= 0 && document.hidden) { fail(); return; }",                 # a hidden tab asks for nothing; it lets go
                     "watch = setInterval(() => renewIfDue(RENEW_LEFT_MS), 30000);", "if (!document.hidden) renewIfDue(VISIBLE_LEFT_MS);",
                     "if (current) current.close();"):                                        # one connection per tab
            self.assertIn(part, p, part)
        # closed while the SDK loaded, or while the token was on its way: nothing more is asked or started
        start = p[p.index("async function start()"):p.index("function renewIfDue(")]
        self.assertRegex(start, r"await loadSdk\(\);\s+if \(closed\) return;[^\n]*\s+const t = await opts\.getToken\(\);\s+if \(closed\) return;")
        self.assertNotIn("45 * 60000", p)
        for never in ("securetoken", "getIdToken", "forceRefresh", "persistentLocalCache", "browserLocalPersistence", "indexedDBLocalPersistence"):
            self.assertNotIn(never, p)
        # every SDK function it calls is one the bundle exports
        entry = read("entry.js", SRC)
        exported = set(re.findall(r"\b([A-Za-z]+)\b", " ".join(re.findall(r"export \{([^}]+)\}", entry))))
        used = set(re.findall(r"\bF\.([A-Za-z]+)\b", p))
        self.assertTrue(used)
        self.assertLessEqual(used, exported)


class Bundle(unittest.TestCase):
    """The committed SDK bundle is what scripts/build-chat-push.sh makes from pinned, hashed packages."""

    def test_checksums_match_the_committed_files(self):
        sums = dict(reversed(ln.split()) for ln in read("SHA256SUMS", PUSH).splitlines())
        self.assertEqual(set(sums), {"firebase.js", "LICENSE-firebase.txt"})
        for name, want in sums.items():
            with open(os.path.join(PUSH, name), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), want, name)

    def test_inputs_are_pinned_exactly(self):
        pkg = json.loads(read("package.json", SRC))
        lock = json.loads(read("package-lock.json", SRC))
        for group in ("dependencies", "devDependencies"):
            for name, version in pkg[group].items():
                self.assertRegex(version, r"^\d+\.\d+\.\d+$", name)                       # no ranges
                self.assertEqual(lock["packages"]["node_modules/" + name]["version"], version)
        self.assertEqual(set(pkg["dependencies"]), {"firebase"})
        self.assertEqual(set(pkg["devDependencies"]), {"esbuild"})
        for path, p in lock["packages"].items():
            if path:
                self.assertRegex(p.get("integrity", ""), r"^sha512-", path)                # every tarball by hash
                self.assertTrue(p["resolved"].startswith("https://registry.npmjs.org/"), path)
        bundle = read("firebase.js", PUSH)
        self.assertTrue(bundle.startswith("/* Firebase JS SDK " + pkg["dependencies"]["firebase"] + " "))

    def test_build_script(self):
        sh = read("build-chat-push.sh", os.path.join(ROOT, "scripts"))
        self.assertTrue(os.access(os.path.join(ROOT, "scripts", "build-chat-push.sh"), os.X_OK))
        for part in ("set -euo pipefail", "npm ci --ignore-scripts", '[ "${1:-}" = "--check" ] && CHECK=1', "--format=iife --global-name=FirebaseChat",
                     "--minify --legal-comments=none", "--define:indexedDB=undefined", "--define:window.localStorage=undefined",
                     "--define:window.sessionStorage=undefined", 'echo "ok: the committed file is this build"'):
            self.assertIn(part, sh, part)
        self.assertNotIn("npm install", sh.replace("`npm install --package-lock-only --ignore-scripts`", ""))

    def test_bundle_runs_under_the_page_csp_and_keeps_nothing(self):
        b = read("firebase.js", PUSH)
        self.assertLess(len(b), 650_000)                       # about 585 KB (175 KB gzipped); look again if it grows
        self.assertTrue(b.isascii())
        self.assertNotIn("new Function", b)
        # The only "eval" in it is a method of the regular-expression engine: its definition and calls on an object.
        rest = re.sub(r"\.eval\(", "", re.sub(r"\beval\([\w$,=\s]*\)\{", "", b))
        self.assertNotIn("eval(", rest)
        self.assertNotRegex(b, r"setTimeout\(\s*[\"']")
        for word in ("localStorage", "sessionStorage", "indexedDB"):
            self.assertNotIn(word, b)                          # compiled out: nothing can be left on the device
        self.assertNotIn("/static/", b)
        self.assertIn("var FirebaseChat=", b)
        self.assertEqual(len(b.splitlines()[0]) < 400, True)   # the banner line, then the code

    def test_licences_travel_with_the_bundle(self):
        lic = read("LICENSE-firebase.txt", PUSH)
        self.assertIn("Apache License", lic)
        self.assertIn("Version 2.0, January 2004", lic)
        for other in ("idb", "re2js", "tslib"):
            self.assertIn(f"================ {other} ================", lic)
        self.assertIn("firebase " + json.loads(read("package.json", SRC))["dependencies"]["firebase"] + " (Apache-2.0)", lic)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_bundle_exposes_exactly_the_entry(self):
        # Loaded in a bare context (no page at all): it must define its one global without touching anything.
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = { console, setTimeout, clearTimeout, navigator: { userAgent: "node" } }; ctx.self = ctx; ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
console.log(JSON.stringify(Object.keys(ctx.FirebaseChat).sort()));
"""
        out = subprocess.run(["node", "-e", script, os.path.join(PUSH, "firebase.js")], capture_output=True, text=True, check=True, timeout=60).stdout
        entry = read("entry.js", SRC)
        want = sorted(set(re.findall(r"\b([A-Za-z]+)\b", " ".join(re.findall(r"export \{([^}]+)\}", entry)))))
        self.assertEqual(json.loads(out), want)


@unittest.skipUnless(NODE, "node is not installed")
class Lines(unittest.TestCase):
    def test_only_well_formed_lines_are_kept(self):
        good = [line(1, "join", text=""), line(2), line(3, "web", "TamsinBee", "on my way", id="00000000000000aa"),
                line(4, "death", text="was slain by Zombie"), line(5, "adv", text="has made the advancement [Stone Age]"), line(6, "leave", text="")]
        self.assertEqual(js("chatCleanLines(%s)" % json.dumps(good)), good)
        bad = [None, 7, "x", [], line(1, "cmd"), line(1, "CHAT"), line(1, who="ab"), line(1, who="a" * 17), line(1, who="Pip Harlow"),
               line(1, who="<b>x</b>"), line(1, text="x" * 257), line(1, text=5), line(1, text=""), line(1, "death", text=" "),
               line(0), line(-1), line(1.5), line("1"), line(2 ** 53), dict(line(1), t="now"), dict(line(1), t=-1), dict(line(1), t=1.5),
               {"n": 1, "k": "chat", "who": "Pip_Harlow", "text": "no time"}]
        self.assertEqual(js("chatCleanLines(%s)" % json.dumps(bad)), [])
        # sys: what the server itself announced. It has no name; one that comes with a name is not shown.
        sys_ok = [line(1, "sys", "", "[Server] Restarting in 5 minutes"), line(2, "sys", "", "<Pip_Harlow> not really Pip_Harlow")]
        self.assertEqual(js("chatCleanLines(%s)" % json.dumps(sys_ok)), sys_ok)
        sys_bad = [line(1, "sys", "Pip_Harlow", "hello"), line(2, "sys", " ", "hello"), line(3, "sys", "", ""), line(4, "sys", "", "  "),
                   line(5, "sys", "", "x" * 257), dict(line(6, "sys", "", "hi"), who=None), {"n": 7, "t": 1, "k": "sys", "text": "no who"},
                   line(8, "chat", "", "nobody"), line(9, "join", "", "")]
        self.assertEqual(js("chatCleanLines(%s)" % json.dumps(sys_bad)), [])
        self.assertEqual(js("chatCleanLines(%s)" % json.dumps([dict(line(1, "sys", "", "hi"), id="00000000000000aa", name="Pip_Harlow")])), [line(1, "sys", "", "hi")])
        self.assertEqual(js("[chatCleanLines(null), chatCleanLines('x'), chatCleanLines({length: 1, 0: %s})]" % json.dumps(line(1))), [[], [], []])

    def test_fields_are_cut_down_to_the_known_ones(self):
        got = js("chatCleanLines(%s)" % json.dumps([dict(line(1), id="00000000000000aa", expireAt={"seconds": 1}, html="<b>"),   # an id on a game line: dropped
                                                    dict(line(2, "web"), id="NOT-HEX"), dict(line(3, "web"), id="0" * 15),
                                                    dict(line(4, "join", text="ignored"))]))
        self.assertEqual(got, [line(1), line(2, "web"), line(3, "web"), line(4, "join", text="")])

    def test_window_order_and_duplicates(self):
        many = [line(n, text=f"m{n}") for n in range(230, 0, -1)] + [line(230, text="again")]
        got = js("chatCleanLines(%s)" % json.dumps(many))
        self.assertEqual(len(got), 200)
        self.assertEqual([got[0]["n"], got[-1]["n"], got[-1]["text"]], [31, 230, "again"])   # oldest first, newest 200, one per number
        self.assertEqual(js("CHAT_WINDOW"), 200)

    def test_merge_push_poll_and_session_change(self):
        have = {"sid": SID, "lines": [line(1), line(2)]}
        # a push is the whole window
        self.assertEqual(js("chatMerge(%s, %s, %s, true)" % (json.dumps(have), json.dumps(SID), json.dumps([line(2), line(3)]))),
                         {"sid": SID, "lines": [line(2), line(3)]})
        # a poll adds what came after, by number
        self.assertEqual(js("chatMerge(%s, %s, %s, false)" % (json.dumps(have), json.dumps(SID), json.dumps([line(3), line(2, text="same n")]))),
                         {"sid": SID, "lines": [line(1), line(2, text="same n"), line(3)]})
        # another session: start over
        self.assertEqual(js("chatMerge(%s, %s, %s, false)" % (json.dumps(have), json.dumps(SID2), json.dumps([line(1, text="new")]))),
                         {"sid": SID2, "lines": [line(1, text="new")]})
        # no session, or a session id that isn't one: nothing shown
        for sid in ("", None, "UPPER123", "short", "a" * 33, "../../etc"):
            self.assertEqual(js("chatMerge(%s, %s, %s, false)" % (json.dumps(have), json.dumps(sid), json.dumps([line(3)]))), {"sid": "", "lines": []}, sid)
        grown = js("chatMerge({sid: %s, lines: chatCleanLines(%s)}, %s, %s, false).lines.map((l) => l.n)"
                   % (json.dumps(SID), json.dumps([line(n) for n in range(1, 201)]), json.dumps(SID), json.dumps([line(201), line(202)])))
        self.assertEqual([len(grown), grown[0], grown[-1]], [200, 3, 202])

    def test_unread_counts_from_the_last_line_seen(self):
        lines = json.dumps([line(n) for n in range(1, 9)])
        self.assertEqual(js("chatUnread(%s, {sid: %s, n: 5}, %s)" % (lines, json.dumps(SID), json.dumps(SID))), 3)
        self.assertEqual(js("chatUnread(%s, {sid: %s, n: 8}, %s)" % (lines, json.dumps(SID), json.dumps(SID))), 0)
        self.assertEqual(js("chatUnread(%s, {sid: %s, n: 5}, %s)" % (lines, json.dumps(SID2), json.dumps(SID))), 8)   # a new session resets
        self.assertEqual(js("chatUnread(%s, {sid: '', n: 0}, %s)" % (lines, json.dumps(SID))), 8)
        self.assertEqual(js("chatUnread([], {sid: %s, n: 5}, '')" % json.dumps(SID)), 0)
        self.assertEqual(js("[chatUnreadText(1), chatUnreadText(99), chatUnreadText(100)]"), ["1", "99", "99+"])
        # what this visitor sent from here is never unread
        mine = json.dumps([line(1), line(2, "web", "TamsinBee", "hi", id="00000000000000aa"), line(3, "web", "TamsinBee", "yo", id="00000000000000bb")])
        self.assertEqual(js("chatUnread(%s, {sid: %s, n: 0}, %s, new Set(['00000000000000aa']))" % (mine, json.dumps(SID), json.dumps(SID))), 2)

    def test_a_first_visit_counts_from_the_newest_line(self):
        lines, sid = json.dumps([line(n) for n in range(1, 9)]), json.dumps(SID)
        # nothing remembered for this session, met as the page opens: not "8 unread"
        self.assertEqual(js("chatSeenStart({sid: '', n: 0}, %s, %s, true)" % (sid, lines)), {"sid": SID, "n": 8})
        self.assertEqual(js("chatSeenStart({sid: %s, n: 40}, %s, %s, true)" % (json.dumps(SID2), sid, lines)), {"sid": SID, "n": 8})
        # a session that begins while the page is open counts from its first line
        self.assertEqual(js("chatSeenStart({sid: %s, n: 40}, %s, %s, false)" % (json.dumps(SID2), sid, lines)), {"sid": SID, "n": 0})
        self.assertEqual(js("chatSeenStart({sid: '', n: 0}, %s, [], true)" % sid), {"sid": SID, "n": 0})
        # remembered: left alone; no session: left alone
        self.assertEqual(js("chatSeenStart({sid: %s, n: 3}, %s, %s, true)" % (sid, sid, lines)), {"sid": SID, "n": 3})
        self.assertEqual(js("chatSeenStart({sid: '', n: 0}, '', [], true)"), {"sid": "", "n": 0})
        # another tab read further: taken; it is behind, or has nothing: not
        self.assertEqual(js("chatSeenNewer({sid: %s, n: 3}, {sid: %s, n: 7})" % (sid, sid)), {"sid": SID, "n": 7})
        self.assertEqual(js("chatSeenNewer({sid: %s, n: 3}, {sid: %s, n: 2})" % (sid, sid)), {"sid": SID, "n": 3})
        self.assertEqual(js("chatSeenNewer({sid: %s, n: 3}, {sid: '', n: 0})" % sid), {"sid": SID, "n": 3})
        self.assertEqual(js("chatSeenNewer({sid: %s, n: 3}, {sid: %s, n: 1})" % (sid, json.dumps(SID2))), {"sid": SID2, "n": 1})

    def test_what_the_browser_remembers_is_checked(self):
        ok = json.dumps({"sid": SID, "n": 12})
        self.assertEqual(js("chatSeen(%s)" % json.dumps(ok)), {"sid": SID, "n": 12})
        for raw in ("", "null", "{", "[]", '"x"', json.dumps({"sid": "BAD SID", "n": 1}), json.dumps({"sid": SID, "n": -1}),
                    json.dumps({"sid": SID, "n": "5"}), json.dumps({"sid": SID})):
            self.assertEqual(js("chatSeen(%s)" % json.dumps(raw)), {"sid": "", "n": 0}, raw)
        # first visit: closed for friends, open for the owner and moderators; after that, what was chosen
        self.assertEqual(js("[chatOpenAtFirst('', false), chatOpenAtFirst('', true), chatOpenAtFirst('0', true), chatOpenAtFirst('1', false), chatOpenAtFirst('yes', false)]"),
                         [False, True, False, True, False])


@unittest.skipUnless(NODE, "node is not installed")
class Sending(unittest.TestCase):
    NOW = 1798156800000

    def pending(self, **kw):
        return dict({"key": "p1", "text": "on my way", "name": "TamsinBee", "at": self.NOW, "id": "", "state": "sending"}, **kw)

    def settle(self, pending, lines, after_ms):
        return js("chatSettle(%s, %s, %d)" % (json.dumps(pending), json.dumps(lines), self.NOW + after_ms))

    def test_echo_replaces_the_pending_line(self):
        mid = "00000000000000aa"
        sent = self.pending(state="sent", id=mid)
        self.assertEqual(self.settle([sent], [line(1)], 1000), [sent])                                          # not back yet
        self.assertEqual(self.settle([sent], [line(1), line(2, "web", "TamsinBee", "on my way", id=mid)], 1000), [])
        # only the id matches: the same words from somebody else, or a game line, are not the echo
        self.assertEqual(self.settle([sent], [line(2, "web", "TamsinBee", "on my way", id="00000000000000bb"), line(3, "chat", "TamsinBee", "on my way")], 1000), [sent])
        self.assertEqual(self.settle([self.pending()], [line(2, "web", "TamsinBee", "on my way", id=mid)], 1000), [self.pending()])   # no id yet: keeps waiting

    NO_ECHO = "The server didn't take that message. Players haven't seen it."

    def test_not_back_30_seconds_after_the_server_took_it_is_not_sent(self):
        sent = self.pending(state="sent", id="00000000000000aa")
        self.assertEqual(self.settle([sent], [], 29999), [sent])
        self.assertEqual(self.settle([sent], [], 30000), [dict(sent, state="failed", why=self.NO_ECHO, again=True)])
        # the clock is the server's acceptance: a message still waiting or on its way never times out here
        for state in ("queued", "sending"):
            self.assertEqual(self.settle([self.pending(state=state)], [], 600000), [self.pending(state=state)])
        # late, but it did arrive: the real line still takes its place
        self.assertEqual(self.settle([dict(sent, state="failed")], [line(9, "web", "TamsinBee", "on my way", id="00000000000000aa")], 45000), [])
        # the game takes a message for 25 s at most: NOT SENT (and TRY AGAIN with it) comes after that
        self.assertEqual(js("CHAT_ECHO_MS"), 30000)
        # the feed on screen may be behind (back from the background, nothing fetched yet): nobody is told NOT SENT on its evidence
        self.assertEqual(js("chatSettle(%s, [], %d, true)" % (json.dumps([sent]), self.NOW + 90000)), [sent])
        self.assertEqual(js("chatSettle(%s, %s, %d, true)" % (json.dumps([sent]), json.dumps([line(9, "web", "TamsinBee", "on my way", id="00000000000000aa")]), self.NOW + 90000)), [])
        # whatever state it is in, a message whose line is in the feed was sent: after a 5xx or a last lost try too
        for state in ("queued", "sending", "failed"):
            gone = self.pending(state=state, id="00000000000000aa", why="No answer from the server.", again=False, deadAt=self.NOW + 30000)
            self.assertEqual(self.settle([gone], [line(9, "web", "TamsinBee", "on my way", id="00000000000000aa")], 1000), [], state)
        # failed without a clear "no": TRY AGAIN only once the message is certainly dead
        maybe = self.pending(state="failed", why="No answer from the server.", again=False, deadAt=self.NOW + 30000)
        self.assertEqual(self.settle([maybe], [], 29999), [maybe])
        self.assertEqual(self.settle([maybe], [], 30000), [dict(maybe, again=True, deadAt=0)])

    def queue(self, *states):
        return [self.pending(key="p%d" % (i + 1), text="m%d" % (i + 1), state=s) for i, s in enumerate(states)]

    def test_the_queue_goes_out_in_order_at_the_servers_pace(self):
        n, q = self.NOW, self.queue("queued", "queued", "queued")

        def nxt(pending, **s):
            return js("chatQueueNext(%s, %s)" % (json.dumps(pending), json.dumps(dict({"now": n, "lastAt": 0, "gap": 2, "until": 0}, **s))))
        self.assertEqual(nxt(q), {"key": "p1", "wait": 0})                                   # nothing sent yet: now
        self.assertEqual(nxt(self.queue("sending", "queued")), None)                         # one at a time
        self.assertEqual(nxt(self.queue("sent", "queued", "queued"), lastAt=n - 500), {"key": "p2", "wait": 1650})   # gap (2 s, and a little) after acceptance
        self.assertEqual(nxt(self.queue("sent", "queued"), lastAt=n - 2150), {"key": "p2", "wait": 0})
        self.assertEqual(nxt(self.queue("failed", "sent", "queued", "queued"), lastAt=n - 9000), {"key": "p3", "wait": 0})   # the oldest waiting one
        self.assertEqual(nxt(q, until=n + 7000), {"key": "p1", "wait": 7000})                # the server's "wait"
        self.assertEqual(nxt(q, lastAt=n - 100, until=n + 500), {"key": "p1", "wait": 2050}) # whichever is later
        self.assertEqual(nxt(self.queue("sent", "failed")), None)
        self.assertEqual(nxt([]), None)

    def test_five_may_wait_and_no_more(self):
        self.assertEqual(js("[CHAT_QUEUE_MAX, CHAT_QUEUE_FULL]"), [5, "5 messages are waiting to send. Give them a moment."])
        five = self.queue("sending", "queued", "queued", "queued", "queued", "queued")
        self.assertEqual(js("[chatQueued(%s), chatQueueFull(%s)]" % (json.dumps(five), json.dumps(five))), [5, True])   # the one on its way doesn't count
        four = self.queue("sent", "failed", "sending", "queued", "queued", "queued", "queued")
        self.assertEqual(js("[chatQueued(%s), chatQueueFull(%s)]" % (json.dumps(four), json.dumps(four))), [4, False])
        c = read("chat.js")
        self.assertIn("if (chatQueueFull(CHAT.pending)) { chatPaint(); return false; }", c)          # not taken: the text stays in the box
        self.assertLess(c.index("if (chatQueueFull(CHAT.pending)) { chatPaint(); return false; }"), c.index('if (fromBox) input.value = "";'))
        self.assertIn("setDis(send, view.off || full || !input.value.trim() || left < 0);", c)
        self.assertEqual(js("chatFootLine({full: true, name: 'TamsinBee', hold: 'x'})"), {"text": "5 messages are waiting to send. Give them a moment.", "name": "", "bad": True})

    def take(self, pending, key, ans, gap=2):
        return js("chatQueueTake(%s, %s, %s, %d, %d)" % (json.dumps(pending), json.dumps(key), json.dumps(ans), self.NOW, gap))

    def test_what_the_servers_answer_does_to_the_queue(self):
        n, q = self.NOW, self.queue("sending", "queued", "queued")
        keys = lambda out: [(p["key"], p["state"]) for p in out["pending"]]   # noqa: E731
        # taken: the 30 s clock starts now, with the server's id, text and name
        out = self.take(q, "p1", {"kind": "ok", "id": "00000000000000aa", "text": "m1 cleaned", "name": "TamsinBee"})
        self.assertEqual(out["pending"][0], dict(q[0], state="sent", at=n, id="00000000000000aa", text="m1 cleaned"))
        self.assertEqual((keys(out)[1:], out["until"], out["say"]), ([("p2", "queued"), ("p3", "queued")], 0, ""))
        # the id is the one made here; an answer without one (or the server's "again": it had the message already) changes nothing
        mine = [dict(q[0], id="00000000000000cc")] + q[1:]
        self.assertEqual(self.take(mine, "p1", {"kind": "ok", "id": "", "text": "", "name": ""})["pending"][0]["id"], "00000000000000cc")
        self.assertEqual(js("chatSendAnswer(200, {id: '00000000000000cc', text: 'm1', name: 'TamsinBee', again: true}, '')"),
                         {"kind": "ok", "id": "00000000000000cc", "text": "m1", "name": "TamsinBee"})
        # a lost answer is tried again as the same message: same key, same id, same place
        lost = self.take(mine, "p1", {"kind": "lost"})["pending"][0]
        self.assertEqual((lost["id"], lost["state"], lost["key"]), ("00000000000000cc", "queued", "p1"))
        # 429: it keeps its place at the head and goes again after the server's "wait"; never dropped, never reordered
        out = self.take(q, "p1", {"kind": "wait", "wait": 2, "text": "One message every 2 seconds. Try again in 2 seconds."})
        self.assertEqual((keys(out), out["until"], out["say"]), ([("p1", "queued"), ("p2", "queued"), ("p3", "queued")], n + 2000, ""))
        self.assertEqual(js("chatQueueNext(%s, {now: %d, lastAt: 0, gap: 2, until: %d})" % (json.dumps(out["pending"]), n, out["until"])), {"key": "p1", "wait": 2000})
        # held back a second time, or for longer than the gap: now the server's own words are worth showing
        again = self.take(out["pending"], "p1", {"kind": "wait", "wait": 1, "text": "One message every 2 seconds. Try again in 1 second."})
        self.assertEqual((again["pending"][0]["waits"], again["say"]), (2, "One message every 2 seconds. Try again in 1 second."))
        long = self.take(q, "p1", {"kind": "wait", "wait": 37, "text": "That's 10 messages in a minute. Try again in 37 seconds."})
        self.assertEqual((long["until"], long["say"]), (n + 37000, "That's 10 messages in a minute. Try again in 37 seconds."))
        self.assertEqual(js("chatHoldText(%s, 37)" % json.dumps(long["say"])), "That's 10 messages in a minute. The rest go out in 37 s.")
        self.assertEqual(js("chatHoldText('', 3)"), "The rest go out in 3 s.")
        # 400 is about this message: it fails with the server's words (no TRY AGAIN), the rest go on
        out = self.take(q, "p1", {"kind": "refused", "all": False, "again": False, "text": "That message is too long."})
        self.assertEqual(keys(out), [("p1", "failed"), ("p2", "queued"), ("p3", "queued")])
        self.assertEqual((out["pending"][0]["why"], out["pending"][0]["again"]), ("That message is too long.", False))
        # 403 and 409 hold for everything: the queue stops, and each message says why
        out = self.take(q, "p1", {"kind": "refused", "all": True, "again": True, "text": "The server isn't running."})
        self.assertEqual(keys(out), [("p1", "failed"), ("p2", "failed"), ("p3", "failed")])
        self.assertEqual({(p["why"], p["again"]) for p in out["pending"]}, {("The server isn't running.", True)})
        # no answer at all: tried again shortly, twice, in its place; then it failed (TRY AGAIN only after 30 s)
        out = self.take(q, "p1", {"kind": "lost"})
        self.assertEqual((keys(out), out["pending"][0]["tries"], out["until"]), ([("p1", "queued"), ("p2", "queued"), ("p3", "queued")], 1, n + 1500))
        out = self.take(out["pending"], "p1", {"kind": "lost"})
        self.assertEqual((out["pending"][0]["tries"], out["until"]), (2, n + 3000))
        out = self.take(out["pending"], "p1", {"kind": "lost"})
        self.assertEqual(keys(out), [("p1", "failed"), ("p2", "queued"), ("p3", "queued")])
        self.assertEqual((out["pending"][0]["again"], out["pending"][0]["deadAt"]), (False, n + 30000))
        out = self.take(q, "p1", {"kind": "failed", "text": "The server couldn't send that message."})
        self.assertEqual((keys(out), out["pending"][0]["again"], out["pending"][0]["deadAt"]), ([("p1", "failed"), ("p2", "queued"), ("p3", "queued")], False, n + 30000))
        # an answer for a message that is gone changes nothing
        self.assertEqual(self.take(q, "p9", {"kind": "ok", "id": "", "text": "", "name": ""})["pending"], q)
        # the server stopped, or sending was switched off: what was waiting fails with the reason; what was taken is left alone
        mixed = self.queue("sent", "sending", "queued", "failed")
        out = js("chatQueueFail(%s, 'The server stopped before this went out.')" % json.dumps(mixed))
        self.assertEqual([(p["state"], p.get("why")) for p in out],
                         [("sent", None), ("failed", "The server stopped before this went out."), ("failed", "The server stopped before this went out."), ("failed", None)])
        c = read("chat.js")
        self.assertIn('chatQueueFail(CHAT.pending.filter((p) => p.state !== "sent"), "The server stopped before this went out.', c)
        self.assertIn('c.why === "off" ? "Sending from the web was turned off.', c)

    def test_what_an_answer_means(self):
        got = js("""[chatSendAnswer(200, {id: "00000000000000aa", text: "hello", name: "TamsinBee"}, ""),
                     chatSendAnswer(200, {id: "<b>", text: "x".repeat(300), name: "no name!"}, ""),
                     chatSendAnswer(429, {error: "One message every 2 seconds. Try again in 1 second.", wait: 1}, ""),
                     chatSendAnswer(429, {}, ""), chatSendAnswer(429, {wait: 99999}, ""), chatSendAnswer(429, {wait: "soon"}, ""),
                     chatSendAnswer(400, {error: "That message is too long."}, ""),
                     chatSendAnswer(403, {error: "Your linked Minecraft name isn't on the allowlist.", why: "not_listed"}, ""),
                     chatSendAnswer(409, {error: "The server isn't running.", why: "stopped"}, ""),
                     chatSendAnswer(409, {}, ""),
                     chatSendAnswer(502, {error: "Couldn't reach the chat."}, ""), chatSendAnswer(404, {error: "Not found."}, ""),
                     chatSendAnswer(0, undefined, ""), chatSendAnswer(undefined, undefined, "")]""")
        self.assertEqual(got[0], {"kind": "ok", "id": "00000000000000aa", "text": "hello", "name": "TamsinBee"})
        self.assertEqual(got[1], {"kind": "ok", "id": "", "text": "", "name": ""})           # checked like any input
        self.assertEqual(got[2], {"kind": "wait", "wait": 1, "text": "One message every 2 seconds. Try again in 1 second."})
        self.assertEqual([g["wait"] for g in got[3:6]], [2, 600, 2])
        self.assertEqual(got[6], {"kind": "refused", "all": False, "again": False, "text": "That message is too long."})
        self.assertEqual(got[7], {"kind": "refused", "all": True, "again": True, "text": "Your linked Minecraft name isn't on the allowlist."})
        self.assertEqual(got[8], {"kind": "refused", "all": True, "again": True, "text": "The server isn't running."})
        self.assertEqual(got[9]["text"], "The server refused that message.")
        self.assertEqual(got[10:12], [{"kind": "failed", "text": "The server couldn't send that message."}] * 2)
        self.assertEqual(got[12:], [{"kind": "lost"}] * 2)                                   # the network: no answer at all
        self.assertEqual(js("[chatLeft('', 100), chatLeft('x'.repeat(13), 100), chatLeft('x'.repeat(100), 100), chatLeft('x'.repeat(104), 100)]"), [100, 87, 0, -4])

    def test_keyboard_inset(self):
        """A phone's keyboard: how much of the window's bottom it covers, from visualViewport."""
        got = js("""[chatKbInset(844, {height: 508, offsetTop: 0, scale: 1}),      // iOS: the window keeps its height
                     chatKbInset(508, {height: 508, offsetTop: 0, scale: 1}),      // resizes-content honoured: the window shrank too, nothing to add
                     chatKbInset(844, {height: 508, offsetTop: 100, scale: 1}),    // iOS slid the view down by 100
                     chatKbInset(844, {height: 508, offsetTop: 400, scale: 1}),    // never negative
                     chatKbInset(844, {height: 844, offsetTop: 0, scale: 1}),      // no keyboard
                     chatKbInset(844, {height: 790, offsetTop: 0, scale: 1}),      // a toolbar, not a keyboard
                     chatKbInset(844, {height: 422, offsetTop: 0, scale: 2}),      // zoomed with two fingers
                     chatKbInset(844, {height: 508.4, offsetTop: 0}),              // no scale given; whole px
                     chatKbInset(844, undefined), chatKbInset(844, null), chatKbInset(844, {})]""")
        self.assertEqual(got, [336, 0, 236, 0, 0, 0, 0, 336, 0, 0, 0])
        c, css = read("chat.js"), read("chat.css")
        self.assertIn('const kb = box.contains(document.activeElement) ? chatKbInset(window.innerHeight, vv) : 0;', c)   # only while the focus is in the chat
        self.assertIn('vv.addEventListener("resize", chatKbSoon); vv.addEventListener("scroll", chatKbSoon);', c)
        self.assertIn('box.addEventListener("focusin", chatKbSoon); box.addEventListener("focusout", chatKbSoon);', c)
        self.assertIn("function chatKbSoon() { if (!CHAT.kbRaf) CHAT.kbRaf = requestAnimationFrame(chatKeyboard); }", c)   # once a frame
        self.assertIn("if (pinned) feed.scrollTop = feed.scrollHeight;", c)
        self.assertIn(".chat { bottom: var(--kb, 0px); }", css)
        self.assertIn(".chat.kb.open { max-height: calc(var(--kb-h) - 8px); }", css)
        self.assertRegex(css, r"@media \(max-width: 700px\) \{[^@]*\.chat-top, \.chat \.chat-x \{ min-height: 44px; \}[^@]*\.chat-send \.inp \{ font-size: 16px; \}")
        self.assertIn(".chat .chat-x { position: absolute; top: 0; right: 0; min-width: 44px;", css)

    def test_push_is_tried_again_later_and_later(self):
        self.assertEqual(js("[CHAT_RECONNECT_MS, CHAT_RECONNECT_MAX_MS, CHAT_STEADY_MS]"), [60000, 600000, 120000])
        waits, w = [], 60000
        for _ in range(6):
            waits.append(w)
            w = js("chatBackoff(%d)" % w)
        self.assertEqual(waits, [60000, 120000, 240000, 480000, 600000, 600000])


@unittest.skipUnless(NODE, "node is not installed")
class Words(unittest.TestCase):
    SENDER = {"read": True, "send": True, "name": "TamsinBee", "why": None, "off": False, "max": 100, "gap": 5}

    def view(self, chat, **s):
        return js("chatView(%s, %s)" % (json.dumps(chat), json.dumps(dict({"running": True, "role": "moderator", "signin": False}, **s))))

    def test_lines_read_as_the_game_writes_them(self):
        got = js("[%s].map((l) => [chatLineParts(l), chatSummary(l)])" % ", ".join(json.dumps(x) for x in (
            line(1), line(2, "web", "TamsinBee", "on my way"), line(3, "join", text=""), line(4, "leave", text=""),
            line(5, "death", text="was slain by Zombie"), line(6, "adv", "QuietMarrow", "has made the advancement [Acquire Hardware]"),
            line(7, "sys", "", "[Server] Restarting in 5 minutes"), line(8, "sys", "", "<Pip_Harlow> not really Pip_Harlow"))))
        # speech: the speaker is the name
        self.assertEqual(got[0], [{"cls": "", "name": "Pip_Harlow", "label": "", "text": "hi", "chip": False}, "Pip_Harlow: hi"])
        self.assertEqual(got[1], [{"cls": "web", "name": "TamsinBee", "label": "", "text": "on my way", "chip": True}, "TamsinBee: on my way"])
        # events: one class for the four, and no speaker
        self.assertEqual(got[2], [{"cls": "ev join", "name": "", "label": "", "text": "Pip_Harlow joined the game", "chip": False}, "Pip_Harlow joined the game"])
        self.assertEqual(got[3], [{"cls": "ev leave", "name": "", "label": "", "text": "Pip_Harlow left the game", "chip": False}, "Pip_Harlow left the game"])
        self.assertEqual(got[4], [{"cls": "ev death", "name": "", "label": "", "text": "Pip_Harlow was slain by Zombie", "chip": False}, "Pip_Harlow was slain by Zombie"])
        self.assertEqual(got[5][0]["cls"], "ev adv")
        self.assertEqual(got[5][1], "QuietMarrow has made the advancement [Acquire Hardware]")
        # the server's own: "System" where a name would be; a name inside its text is only text
        self.assertEqual(got[6], [{"cls": "sys", "name": "", "label": "System", "text": "[Server] Restarting in 5 minutes", "chip": False}, "System: [Server] Restarting in 5 minutes"])
        self.assertEqual(got[7], [{"cls": "sys", "name": "", "label": "System", "text": "<Pip_Harlow> not really Pip_Harlow", "chip": False}, "System: <Pip_Harlow> not really Pip_Harlow"])
        self.assertTrue(all(g[0]["name"] == "" for g in got[2:]))
        self.assertEqual(js("[chatTime(Date.UTC(2026, 11, 25, 20, 7, 59)), chatTime(Date.UTC(2026, 11, 25, 3, 5))]"), ["20:07", "03:05"])
        css = read("chat.css")
        for cls in (".ln.ev", ".ln.sys", ".ln.sys .tag", ".ln.web", ".ln.pending", ".ln.failed", ".chip.web", ".chip.red"):
            self.assertIn(".chat " + cls, css)
        # One grey for events and the server's own lines; the old colours per kind are gone.
        self.assertIn(".chat .ln.ev, .chat .ln.sys { color: #aeaa9f; font-style: italic; border-left-color: #5a5a5a; }", css)
        for gone in (".ln.join", ".ln.leave", ".ln.death", ".ln.adv", "#ffef3a", "#b6ff8f"):
            self.assertNotIn(gone, css)
        self.assertGreaterEqual(self.contrast("#aeaa9f", "#000000"), 4.5)   # WCAG AA for text this size
        c = read("chat.js")
        self.assertIn('tag.className = "tag"; tag.textContent = parts.label;', c)   # the label is text, never markup
        self.assertIn('if (parts.name) { const b = document.createElement("b"); b.textContent = parts.name; body.append(b, " "); }', c)   # bold is for a speaker only

    @staticmethod
    def contrast(fg, bg):
        def lum(h):
            c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
        a, b = sorted((lum(fg), lum(bg)), reverse=True)
        return (a + 0.05) / (b + 0.05)

    def test_sender(self):
        v = self.view(self.SENDER)
        self.assertEqual((v["form"], v["note"], v["off"], v["name"], v["foot"]), (True, "", False, "TamsinBee", ""))
        self.assertEqual(v["placeholder"], "Say something to the players\u2026")
        self.assertEqual((v["emptyT"], v["emptyS"]), ("QUIET SO FAR", "Chat, joins, deaths and advancements from the game show up here as they happen."))
        self.assertIn('el.append("as ", b);', read("chat.js"))
        self.assertIn('b.textContent = "[web] " + line.name;', read("chat.js"))

    def test_the_one_bottom_row_says_one_thing(self):
        def foot(**kw):
            return js("chatFootLine(%s)" % json.dumps(kw))
        every = dict(err="Too long: 100 characters at most.", full=True, failed="The server isn't running.", foot="There is nobody in the game to read a message.",
                     hold="That's 10 messages in a minute. The rest go out in 37 s.", stale=40, note="Sending from the web is turned off.", name="TamsinBee")
        # all is well: the name the players will see
        self.assertEqual(foot(name="TamsinBee"), {"text": "", "name": "TamsinBee", "bad": False})
        self.assertEqual(foot(), {"text": "", "name": "", "bad": False})
        # one at a time, the most pressing first
        order = [("err", "Too long: 100 characters at most.", True), ("full", "5 messages are waiting to send. Give them a moment.", True),
                 ("failed", "The server isn't running.", True), ("foot", "There is nobody in the game to read a message.", False),
                 ("hold", "That's 10 messages in a minute. The rest go out in 37 s.", False), ("stale", "No news from the server for a moment. Still trying.", False),
                 ("note", "Sending from the web is turned off.", False)]
        for key, text, bad in order:
            self.assertEqual(foot(**every), {"text": text, "name": "", "bad": bad}, key)
            del every[key]
        self.assertEqual(foot(**every), {"text": "", "name": "TamsinBee", "bad": False})
        c, css = read("chat.js"), read("chat.css")
        # open: the world line is not shown (the panel says who is playing); closed: it is, and the row's own parts are not
        bar = c[c.index("function chatPaintBar("):c.index("function chatPaintStart(")]
        for part in ('setCls(chatEl("chatWho"), "hide", open);', 'setCls(chatEl("chatStatus"), "hide", !open);', 'setCls(lf, "hide", !open || left === null);',
                     'setCls(chatEl("chatSignin"), "hide", !(open && signin));'):
            self.assertIn(part, bar)
        for gone in ("chatNote", "chatFail", "chatFt", "chatOnUp", "chatOnNote", "chatUp(", '"In the game: "'):
            self.assertNotIn(gone, c)
        for gone in (".chat-ft", ".chat-note", ".warnbox", "p.note"):
            self.assertNotIn(gone, css)
        self.assertIn(".chat-hd .say { flex: 1; min-width: 0;", css)
        self.assertIn(".chat-hd .left { flex: none;", css)                               # "100 left" is never squeezed
        self.assertIn(".chat.open.only-on .chat-hd .say { order: -1; flex: 0 0 100%; }", css)   # a friend's one sentence: its own line above ONLINE / SIGN IN
        self.assertIn(".chat.open { width: 760px; height: min(492px,", css)             # a row less: the panel is shorter, not the feed taller

    def test_server_off(self):
        v = self.view(self.SENDER, running=False)
        self.assertEqual((v["emptyT"], v["emptyS"]), ("NOBODY HOME", "Chat starts when the server does. Nothing from earlier sessions is kept."))
        self.assertEqual((v["form"], v["off"], v["placeholder"], v["foot"]), (True, True, "The server is off", "There is nobody in the game to read a message."))

    def test_a_friend_gets_who_is_online_and_nothing_of_the_chat(self):
        def guest(**kw):
            return js("chatGuest(%s)" % json.dumps(dict({"running": True, "ready": True, "signin": True}, **kw)))
        self.assertEqual(guest(), {"note": "Chat is for the owner and moderators. Sign in.", "signin": True, "emptyT": "", "emptyS": ""})
        self.assertEqual(guest(signin=False), {"note": "", "signin": False, "emptyT": "", "emptyS": ""})   # sign-in isn't set up: nothing to say
        self.assertEqual(guest(ready=False)["emptyT"], "STARTING")
        off = guest(running=False, ready=False)
        self.assertEqual((off["emptyT"], off["emptyS"]), ("NOBODY HOME", "Who is playing shows here when the server is on."))
        # the bar's line for them: the world, how many, auto-off; never a chat line
        base = {"status": "RUNNING", "ready": True, "open": False, "newest": None, "stale": 0, "online": 2, "world": "Riverbend", "minutes": 15}
        self.assertEqual(js("chatWho(%s)" % json.dumps(base)), "Riverbend \u00b7 2 playing \u00b7 auto-off 15 min")
        css = read("chat.css")
        self.assertIn(".chat.only-on .chat-body:not(:has(.chat-empty:not(.hide))) { display: none; }", css)
        self.assertIn(".chat.open.only-on { height: auto;", css)

    def test_staff_who_cannot_send_are_told_why(self):
        base = dict(self.SENDER, send=False, name=None)
        self.assertEqual(self.view(dict(base, why="no_name"))["note"],
                         "To send, the owner has to link your account to your Minecraft name (Server settings > Roles).")
        self.assertIn("owner_minecraft_name", self.view(dict(base, why="no_name"), role="owner")["note"])
        self.assertEqual(self.view(dict(base, why="not_listed", name="Pip_Harlow"))["note"],
                         "To send, your linked Minecraft name (Pip_Harlow) has to be on the allowlist again. Ask the owner.")
        self.assertIn("has to be on the allowlist again", self.view(dict(base, why="not_listed"))["note"])
        self.assertIn("Server settings > Players", self.view(dict(base, why="not_listed", name="TamsinBee"), role="owner")["note"])
        off = dict(self.SENDER, send=False, why="off", off=True)
        self.assertEqual(self.view(off)["note"], "Sending from the web is turned off. Reading still works.")
        self.assertEqual(self.view(off, role="owner")["note"], "Sending from the web is turned off. Turn it back on in Server settings > Roles.")
        for why in ("no_name", "not_listed", "off"):
            v = self.view(dict(base, why=why), running=False)     # still true while the server is off
            self.assertEqual((v["form"], bool(v["note"])), (False, True), why)
        # a name that isn't a Minecraft name never reaches the page's words
        self.assertEqual(self.view(dict(self.SENDER, name="<img src=x>"))["name"], "")

    def test_who_is_online(self):
        base = {"ready": True, "online": 2, "names": ["TamsinBee", "Pip_Harlow"]}

        def on(**kw):
            return js("chatOnline(%s)" % json.dumps(dict(base, **kw)))
        # the heading and the names, and nothing else: no uptime, no auto-off sentence (that is on the closed bar)
        self.assertEqual(on(), {"show": True, "head": "ONLINE \u00b7 2", "names": ["TamsinBee", "Pip_Harlow"], "count": ""})
        # names hidden from this visitor (or not known yet): just how many
        self.assertEqual(on(names=[]), {"show": True, "head": "ONLINE \u00b7 2", "names": [], "count": "2 playing"})
        self.assertEqual([on(names=None, online=1)[k] for k in ("head", "count")], ["ONLINE \u00b7 1", "1 playing"])
        self.assertEqual([on(names=[], online=0)[k] for k in ("head", "count")], ["ONLINE \u00b7 0", "Nobody playing"])
        self.assertEqual([on(names=[], online=None)[k] for k in ("head", "count")], ["ONLINE", ""])
        # only real player names, as text
        self.assertEqual(on(names=["TamsinBee", "<img src=x>", 7, None, "ab"])["names"], ["TamsinBee"])
        # the game isn't up: nothing to say (the bar says the server is asleep or starting)
        self.assertEqual(on(ready=False), {"show": False, "head": "", "names": [], "count": ""})
        c = read("chat.js")
        paint = c[c.index("function chatPaintOnline("):c.index("function chatPaintBar(")]
        self.assertIn("li.textContent = n;", paint)
        for gone in ("Up ", "Auto-off", "minutes", "started"):
            self.assertNotIn(gone, paint)

    def test_a_join_or_leave_in_the_feed_counts_at_once(self):
        # The status is behind the game: its count by up to about 20 s (the page's 10 s poll, the
        # page function's 4 s, the game's own 5 s), its names by 30 to 40 s (the agent reads the
        # log every 20 s, the page function its report every 10 s). Somebody was in the game,
        # their join in the feed, under "ONLINE · 0". What the feed says is put on top of it.
        T = 1_000_000

        def now(online, names, moves, asked=T, at=None, allowed=None):
            s = {"online": online, "names": names, "asked": asked, "now": asked + 500 if at is None else at, "allowed": allowed}
            return js("chatOnlineNow(%s, %s)" % (json.dumps(s), json.dumps(moves)))
        join = lambda name, at=T + 1000: {"name": name, "here": True, "at": at, "t": at}      # noqa: E731
        leave = lambda name, at=T + 1000: {"name": name, "here": False, "at": at, "t": at}    # noqa: E731
        LATER = T + 1000 + 10000          # a status asked for 10 s after the line arrived: its count has seen it
        self.assertEqual(now(0, [], []), {"online": 0, "names": []})
        self.assertEqual(now(0, [], [join("HallowedYves")]), {"online": 1, "names": ["HallowedYves"]})        # the bug
        self.assertEqual(js("chatOnline(Object.assign({ ready: true }, chatOnlineNow(%s, %s)))" % (
            json.dumps({"online": 0, "names": [], "asked": T, "now": T + 1500}), json.dumps([join("HallowedYves")])))["head"], "ONLINE \u00b7 1")
        # the status already counts them, with or without the name: not counted twice
        self.assertEqual(now(1, [], [join("HallowedYves")]), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(1, ["hallowedyves"], [join("HallowedYves")]), {"online": 1, "names": ["hallowedyves"]})
        self.assertEqual(now(1, ["kitashi69"], [join("HallowedYves")]), {"online": 2, "names": ["kitashi69", "HallowedYves"]})
        # a leave: the name goes and the count with it; never below the names still there, never below 0
        self.assertEqual(now(1, ["HallowedYves"], [leave("HallowedYves")]), {"online": 0, "names": []})
        self.assertEqual(now(2, ["kitashi69", "HallowedYves"], [leave("hallowedyves")]), {"online": 1, "names": ["kitashi69"]})
        self.assertEqual(now(1, ["kitashi69", "HallowedYves"], [leave("HallowedYves")]), {"online": 1, "names": ["kitashi69"]})   # the count was newer than the names
        self.assertEqual(now(0, [], [leave("HallowedYves")]), {"online": 0, "names": []})
        self.assertEqual(now(1, [], [leave("HallowedYves")]), {"online": 1, "names": []})     # not known to be the one counted
        # the newest word about a player is the one that counts
        self.assertEqual(now(0, [], [join("HallowedYves"), leave("HallowedYves", T + 2000)]), {"online": 0, "names": []})
        self.assertEqual(now(1, ["HallowedYves"], [leave("HallowedYves"), join("HallowedYves", T + 2000)]), {"online": 1, "names": ["HallowedYves"]})

        # THE NAMES ARE SLOWER THAN THE COUNT. A status asked for 10 s after the line has the
        # count right and the names still as they were: the feed's word about the name stands.
        # A join: counted, not yet named. The name stays (it used to go for 20 to 30 s).
        self.assertEqual(now(1, [], [join("HallowedYves")], asked=LATER), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(2, ["kitashi69"], [join("HallowedYves")], asked=LATER + 20000), {"online": 2, "names": ["kitashi69", "HallowedYves"]})
        # A leave with somebody still on: the count says 1, the names still both. It stays
        # "ONLINE · 1" without the leaver (it used to go back to 2, with them).
        self.assertEqual(now(1, ["kitashi69", "HallowedYves"], [leave("HallowedYves")], asked=LATER), {"online": 1, "names": ["kitashi69"]})
        self.assertEqual(now(1, ["kitashi69", "HallowedYves"], [leave("HallowedYves")], asked=LATER + 30000), {"online": 1, "names": ["kitashi69"]})
        # ...and that count is not taken one down again: it has counted the leave already
        self.assertEqual(now(2, ["kitashi69", "HallowedYves", "Pip_Harlow"], [leave("HallowedYves")], asked=LATER), {"online": 2, "names": ["kitashi69", "Pip_Harlow"]})
        self.assertEqual(now(1, [], [leave("HallowedYves")], asked=LATER), {"online": 1, "names": []})
        self.assertEqual(now(2, ["kitashi69", "HallowedYves"], [leave("HallowedYves")], asked=LATER - 1), {"online": 1, "names": ["kitashi69"]})   # one asked for sooner may not have
        # Once the status says the same, there is nothing left to add: the status as it is.
        self.assertEqual(now(1, ["HallowedYves"], [join("HallowedYves")], asked=LATER + 30000), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(1, ["kitashi69"], [leave("HallowedYves")], asked=LATER + 30000), {"online": 1, "names": ["kitashi69"]})
        # A count of nobody, from after the line, is believed over a join (they left; the leave was not shown).
        self.assertEqual(now(0, [], [join("HallowedYves")], asked=LATER), {"online": 0, "names": []})
        self.assertEqual(now(0, [], [join("HallowedYves")], asked=LATER - 1), {"online": 1, "names": ["HallowedYves"]})
        # The most a line is kept: 90 s by its own time. After that the status alone.
        self.assertEqual(now(1, [], [join("HallowedYves")], asked=LATER + 60000, at=T + 1000 + 89999), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(1, [], [join("HallowedYves")], asked=LATER + 60000, at=T + 1000 + 90000), {"online": 1, "names": []})
        self.assertEqual(now(2, ["kitashi69", "HallowedYves"], [leave("HallowedYves")], asked=LATER + 60000, at=T + 1000 + 90000),
                         {"online": 2, "names": ["kitashi69", "HallowedYves"]})
        old = dict(join("HallowedYves"), t=T - 80000)     # arrived now (a reconnect), said 81 s ago
        self.assertEqual(now(1, [], [old], at=T + 1000 + 8999), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(1, [], [old], at=T + 1000 + 9001), {"online": 1, "names": []})
        self.assertEqual(js("[CHAT_MOVE_SETTLE, CHAT_MOVE_KEEP]"), [10000, 90000])

        # only a name on the allowlist is added, when this visitor is sent the allowlist (the status never lists another)
        self.assertEqual(now(1, [], [join("HallowedYves")], allowed=["kitashi69"]), {"online": 1, "names": []})
        self.assertEqual(now(0, [], [join("HallowedYves")], allowed=["hallowedyves"]), {"online": 1, "names": ["HallowedYves"]})
        self.assertEqual(now(1, ["HallowedYves"], [leave("HallowedYves")], allowed=[]), {"online": 0, "names": []})
        # the count isn't known (no answer from the game): the feed doesn't invent one
        self.assertEqual(now(None, [], [join("HallowedYves")]), {"online": None, "names": ["HallowedYves"]})
        self.assertEqual(now(None, ["<img>", 7], None), {"online": None, "names": []})
        # which lines are moves: joins and leaves numbered above the newest known, under a real name;
        # dated by the line's own time when that is in the past, by now otherwise
        lines = [{"n": 4, "k": "join", "who": "Old_One", "text": "", "t": 50}, {"n": 5, "k": "chat", "who": "kitashi69", "text": "kitashi69 joined the game", "t": 50},
                 {"n": 6, "k": "join", "who": "HallowedYves", "text": "", "t": 60}, {"n": 7, "k": "leave", "who": "kitashi69", "text": "", "t": 99},
                 {"n": 8, "k": "sys", "who": "", "text": "HallowedYves left the game", "t": 60}, {"n": 9, "k": "death", "who": "HallowedYves", "text": "fell", "t": 60},
                 {"n": 10, "k": "join", "who": "<b>", "text": "", "t": 60}, {"n": 11, "k": "join", "who": "Pip_Harlow", "text": "", "t": "x"}]
        self.assertEqual(js("chatMoves(%s, 4, 77)" % json.dumps(lines)),
                         [{"name": "HallowedYves", "here": True, "at": 77, "t": 60}, {"name": "kitashi69", "here": False, "at": 77, "t": 77},
                          {"name": "Pip_Harlow", "here": True, "at": 77, "t": 77}])
        c, app = read("chat.js"), read("app.js")
        take = c[c.index("function chatTake("):c.index("function chatSubmit(")]
        self.assertIn("next.sid === CHAT.fed && next.sid === CHAT.sid ? chatMoves(next.lines, top, now) : [];", take)   # a session's first answer is history
        self.assertIn("if (next.sid !== CHAT.fed) CHAT.moves = [];", take)
        self.assertIn("CHAT.moveTimer = setTimeout(() => { if (typeof refresh === \"function\") refresh(); }, CHAT_MOVE_SETTLE + 250);", take)
        self.assertIn("const allowed = Array.isArray(st.players) ? st.players.map((p) => String(p && p.name).toLowerCase()) : null;", c)
        self.assertEqual(c.count("online: chatNow().online, world: shownTitle(st)"), 2)             # the closed bar's line says the same
        self.assertIn("const asked = Date.now();", app)
        self.assertIn("stAsked = asked;", app)
        self.assertIn('stale: false, fed: "", moves: [] });', c)                                   # nothing of it outlives the session

    def test_the_line_in_the_bar(self):
        base = {"status": "RUNNING", "ready": True, "open": False, "newest": None, "stale": 0, "online": 2, "world": "Riverbend"}

        def who(**kw):
            return js("chatWho(%s)" % json.dumps(dict(base, **kw)))
        self.assertEqual(who(), "Riverbend \u00b7 2 playing")
        self.assertEqual(who(online=0), "Riverbend \u00b7 nobody playing")
        self.assertEqual(who(online=None), "Riverbend")                                   # friends who aren't shown who is on
        # closed, the panel's ONLINE part is out of sight: the bar carries the auto-off time (the newest line still comes first)
        self.assertEqual(who(minutes=15), "Riverbend \u00b7 2 playing \u00b7 auto-off 15 min")
        self.assertEqual(who(minutes=15, open=True), "Riverbend \u00b7 2 playing")
        self.assertEqual(who(minutes=15, newest=line(8, text="hi")), "Pip_Harlow: hi")
        self.assertEqual(who(newest=line(8, text="hi Tamsin! bring torches")), "Pip_Harlow: hi Tamsin! bring torches")   # closed: the newest line
        self.assertEqual(who(newest=line(8), open=True), "Riverbend \u00b7 2 playing")   # open: the lines are right there
        self.assertEqual(who(stale=40, newest=line(8)), "Last update 40 s ago")
        self.assertEqual(who(ready=False), "Server is starting")
        self.assertEqual([who(status=s) for s in ("TERMINATED", "STOPPING", "SUSPENDING", "PROVISIONING", "STAGING")],
                         ["Server is asleep", "Server is saving", "Server is saving", "Server is waking up", "Server is waking up"])


@unittest.skipUnless(NODE, "node is not installed")
class Roles(unittest.TestCase):
    """Roles tab (owner): each moderator's linked Minecraft name, the owner's own, and the switch."""

    def test_moderator_line(self):
        got = js("[chatModLine({email: 'a@example.com', mc: 'TamsinBee', mc_ok: true}), chatModLine({email: 'r@example.com', mc: null, mc_ok: false}),"
                 " chatModLine({email: 'p@example.com', mc: 'Pip_Harlow', mc_ok: false}), chatModLine({email: 'x@example.com', mc: '<i>'}), chatModLine({})]")
        self.assertEqual(got[0], {"name": "TamsinBee", "ok": True, "text": "TamsinBee", "button": "CHANGE"})
        self.assertEqual(got[1], {"name": "", "ok": False, "text": "No Minecraft name: can read chat, can't send", "button": "SET"})
        self.assertEqual(got[2], {"name": "Pip_Harlow", "ok": False, "text": "Pip_Harlow: not on the allowlist any more, can't send", "button": "CHANGE"})
        self.assertEqual(got[3], got[1])
        self.assertEqual(got[4], got[1])

    def test_owner_line(self):
        base = {"read": True, "send": True, "name": "TamsinBee", "why": None, "off": False}
        got = js("[%s].map(chatOwnerLine)" % ", ".join(json.dumps(c) for c in (
            base, dict(base, send=False, why="off", off=True), dict(base, send=False, why="no_name", name=None),
            dict(base, send=False, why="not_listed"), None)))
        self.assertEqual(got[0], "In the game, what you send from this page shows as [web] TamsinBee.")
        self.assertEqual(got[1], got[0])                                                  # the switch doesn't change who you are
        self.assertEqual(got[2], "Chat: owner_minecraft_name isn't set in terraform.tfvars, so you can read the chat but not send.")
        self.assertEqual(got[3], "Chat: your Minecraft name (TamsinBee) isn't on the allowlist, so you can read the chat but not send. Add it under Players.")
        self.assertEqual(got[4], "")

    def test_page_wiring(self):
        html, app, css = read("index.html"), read("app.js"), read("app.css")
        pane = html[html.index('id="pane-roles"'):html.index("</section>", html.index('id="pane-roles"'))]
        self.assertIn('<div class="hide" id="rolesChat">', pane)                          # hidden until status.chat is there
        self.assertIn('<div class="chat-switch" role="group" aria-labelledby="chatOffLabel" data-can="chat.off">', pane)
        self.assertIn('<span id="chatOffLabel">WEB CHAT SENDING</span>', pane)
        self.assertIn('id="chatOnBtn" type="button" aria-pressed="false">ON</button>', pane)
        self.assertIn('id="chatOffBtn" type="button" aria-pressed="false">OFF</button>', pane)
        self.assertIn('<li class="hide" id="canChat">send chat from this page, once you link their Minecraft name here</li>', pane)
        self.assertLess(pane.index("MODERATORS CAN"), pane.index('id="canChat"'))
        self.assertLess(pane.index('id="canChat"'), pane.index("MODERATORS CAN'T"))
        fn = app[app.index("function renderRoles()"):app.index("async function roleAction(")]
        self.assertIn('setCls($("rolesChat"), "hide", !chat); setCls($("canChat"), "hide", !chat);', fn)
        self.assertIn("const v = chatModLine(m)", fn)
        self.assertIn("b.onclick = () => askName(li, b, m.email, v.name);", fn)
        ask = app[app.index("function askName("):app.index("async function chatSwitch(")]
        self.assertIn('call("POST", "/api/roles", { action: "link", email, name: v })', ask)
        self.assertIn('cap.textContent = "MINECRAFT NAME";', ask)
        self.assertIn("inp.maxLength = 16;", ask)
        self.assertIn('ok.textContent = "SAVE";', ask)
        self.assertIn('no.textContent = "CANCEL";', ask)
        self.assertIn("err.textContent = errText(x);", ask)                               # the server's refusal, under the box
        self.assertIn('if (e.key === "Escape") { e.stopPropagation(); no.click(); }', ask)
        self.assertNotIn("innerHTML", ask)
        self.assertIn('st = await call("POST", "/api/chat/off", { off }); render();', app)
        self.assertIn(".player.mod .mcline { grid-column: 1 / -1;", css)
        self.assertIn("chat.off", load_main().PERMS)


if __name__ == "__main__":
    unittest.main()
