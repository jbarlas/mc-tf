"""The web chat's part of scripts/preview.py: a pretend Firestore, a pretend VM agent and a pretend
push channel, so the chat can be clicked through on this machine.

Nothing here talks to Google. The page function runs for real (functions/chat.py) against the
tests' in-memory Firestore (tests/helpers.py FakeFirestore). The browser's push adapter
(/static/chat-push.js, which in the real page loads the Firebase SDK) is swapped for FAKE_PUSH_JS
below: same interface, but it listens to this server (/__preview/chat/stream, server-sent
events) instead of Firestore. So everything except the last hop to the browser is the real code.

What is faked, and how it differs from the real thing:
  - the agent: web messages are "said in the game" about half a second after they are sent;
  - the players: two made-up players talk on a script when traffic is switched on;
  - the push channel: can be switched to "down", and the page then falls back to asking
    /api/chat every 2 seconds, as it would if Firestore couldn't be reached.
"""
import json
import os
import threading
import time

DATABASE = "mc-chat"
API_KEY = "preview-only-not-a-real-key-000"   # shaped like a key so the page turns the chat on; opens nothing
MOD2 = "mod2@example.com"
TRAFFIC = {"off": 0, "slow": 6.0, "busy": 1.2}   # seconds between made-up lines
DELIVER_AFTER = 0.5                              # a web message reaches "the game" this long after it was sent

SCRIPT = [
    ("join", "BlockFan_42", ""),
    ("chat", "BlockFan_42", "anyone on tonight?"),
    ("join", "pixel_pal", ""),
    ("chat", "pixel_pal", "here! heading to the mill"),
    ("adv", "pixel_pal", "has made the advancement [Acquire Hardware]"),
    ("chat", "BlockFan_42", "bring torches, the cave past the river is dark"),
    ("death", "BlockFan_42", "was slain by Zombie"),
    ("chat", "pixel_pal", "rip. your stuff is at the cave mouth"),
    ("chat", "BlockFan_42", "on my way back"),
    # What the server itself announces (kind "sys", nobody's name): /say from the console, /me,
    # an operator's command feedback, and one whose text only looks like somebody's chat line.
    ("sys", "", "[Server] Restarting in 5 minutes"),
    ("adv", "BlockFan_42", "has reached the goal [Sweet Dreams]"),
    ("chat", "pixel_pal", "found a horse by the birch hill"),
    ("sys", "", "* BlockFan_42 waves"),
    ("death", "pixel_pal", "fell from a high place"),
    ("chat", "pixel_pal", "that was the horse's fault"),
    ("sys", "", "[OwnerName: Set the time to 1000]"),
    ("sys", "", "<pixel_pal> not really pixel_pal"),
    ("leave", "pixel_pal", ""),
    ("chat", "BlockFan_42", "a very long line to see how wrapping looks in the panel when somebody types a whole "
                            "paragraph into the game chat without stopping for breath at all"),
]

C = {"traffic": "off", "push": "on", "drop": False, "lose_reply": False, "next": 0.0, "at": 0, "rev": 0, "seen": {}}
fs = None
page = None   # the page function's chat object (main.CHAT), once attached


def env():
    """Extra settings for the page function: the chat is on."""
    return {"CHAT_DATABASE": DATABASE, "CHAT_API_KEY": API_KEY}


def roles_item():
    """mc-roles as the owner would have left it: the second moderator has a linked Minecraft name,
    the first has none (so both the sending and the "ask the owner" states can be seen)."""
    return {"key": "mc-roles", "value": json.dumps({"v": 1, "moderators": [], "history": [], "names": {MOD2: "pixel_pal"}})}


def attach(helpers, main):
    """A fresh, empty database. Give the result to FakeCompute(firestore=...)."""
    global fs, page
    fs = helpers.FakeFirestore(main, project=os.environ["PROJECT"], database=DATABASE)
    fs.set_session("")
    C.update(next=0.0, at=0, drop=False, lose_reply=False, seen={})
    page = main.CHAT
    forget(everything=True)
    return fs


def forget(everything=False):
    """What the page function keeps in memory about the chat, dropped.

    The function is loaded once for as long as the preview runs, and reset=1 swaps the database
    under it. Without this it went on believing what it read from the old one: the session id
    (for META_CACHE seconds: a message then went to a session that is gone, or was refused with
    "The server isn't running."), its window of lines, and with `everything` (a reset: a fresh
    function instance) also the messages counted against the per-minute limits, the ids it
    answers repeats of, the tokens it counted and when it last tidied up. The server switch
    drops the first two as well: here a server starts in an instant, a real one takes far
    longer than the cache lasts."""
    if page is None:
        return
    with page.read_lock:
        page._meta = page._feed = page._window = None
    if everything:
        with page.lock:
            page._sent, page._all_sent, page._done = {}, [], {}
            page._minted, page._all_minted = {}, []
        page._tidied = 0.0


def _wipe():
    for path in [p for p in fs.docs if p.startswith("sessions/")]:
        del fs.docs[path]
    fs.set_session("")
    C["rev"] += 1


def step(running, now=None):
    """The pretend agent: one look. Called a few times a second, with the preview's lock held."""
    now = now or time.time()
    if not running:
        if fs.sid:
            _wipe()     # the server stopped: nothing is kept
        return
    if not fs.sid:
        fs.set_session(os.urandom(8).hex())
        C.update(next=now + 1, at=0, seen={})
        C["rev"] += 1
    # Web messages: into "the game" a moment after they were written, or lost if the switch says so.
    for out in fs.outs():
        first = C["seen"].setdefault(out["id"], now)
        if now - first < DELIVER_AFTER:
            continue
        if C["drop"]:
            del fs.docs[f"sessions/{fs.sid}/out/{out['id']}"]   # the server didn't take it: no line
            C["drop"] = False
        else:
            del fs.docs[f"sessions/{fs.sid}/out/{out['id']}"]
            fs.add_line("web", out["name"], out["text"], id=out["id"])
        C["rev"] += 1
    gap = TRAFFIC[C["traffic"]]
    if gap and now >= C["next"]:
        say()
        C["next"] = now + gap


def say(count=1):
    """The made-up players say their next line(s)."""
    if not fs.sid:
        return
    for _ in range(count):
        k, who, text = SCRIPT[C["at"] % len(SCRIPT)]
        C["at"] += 1
        fs.add_line(k, who, text)
    C["rev"] += 1


def window():
    """What a listener is sent: the session and its lines, oldest first, without the storage-only field."""
    lines = [{k: v for k, v in ln.items() if k != "expireAt"} for ln in fs.lines()] if fs.sid else []
    return {"sid": fs.sid, "lines": lines[-200:]}


def flip(q):
    """The chat's switches on /__preview."""
    if "server" in q:
        forget()
    if q.get("traffic", [""])[0] in TRAFFIC:
        C["traffic"] = q["traffic"][0]
        C["next"] = 0.0
    if q.get("push", [""])[0] in ("on", "down"):
        C["push"] = q["push"][0]
        C["rev"] += 1
    if "say" in q:
        say(30 if q["say"][0] == "30" else 1)
    if "drop" in q:
        C["drop"] = q["drop"][0] == "1"
        C["lose_reply"] = q["drop"][0] == "reply"


def lose_reply(method, path, status):
    """True, once, when the switch says the answer to this accepted send is to be lost: the
    page function has taken the message, and the browser hears nothing (preview.py closes the
    connection instead of answering)."""
    if C["lose_reply"] and method == "POST" and path == "/api/chat/send" and status == 200:
        C["lose_reply"] = False
        return True
    return False


def switches(row):
    return [
        "<h2>Web chat</h2>",
        row("Players talking:", "traffic", [(k, k, C["traffic"] == k) for k in TRAFFIC])
        + '<p><a href="/__preview?say=1">One line now</a> <a href="/__preview?say=30">Thirty lines now</a> (the server has to be on)</p>',
        row("Push channel:", "push", [("on", "on (lines arrive at once)", C["push"] == "on"),
                                      ("down", "down (the page asks every 2 s instead)", C["push"] == "down")]),
        row("The next message sent from the page:", "drop", [("0", "reaches the game", not C["drop"] and not C["lose_reply"]),
                                                             ("1", "is lost (NOT SENT after 30 s)", C["drop"]),
                                                             ("reply", "reaches the game, but its answer is lost (the page sends it again: one line, not two)", C["lose_reply"])]),
        "<p>Who can send: the owner (as OwnerName) and the second moderator (as pixel_pal). The first moderator has no "
        "linked Minecraft name until the owner sets one in Server settings &gt; Roles. A friend only reads.</p>",
    ]


def stream(handler, lock):
    """GET /__preview/chat/stream: the pretend push channel. One event per change, each the whole window."""
    if C["push"] != "on":
        handler.send_response(503)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Accel-Buffering", "no")
    handler.end_headers()
    sent, beat = None, time.time()
    try:
        while True:
            with lock:
                rev, down = C["rev"], C["push"] != "on"
                body = None if rev == sent or down else json.dumps(window(), separators=(",", ":"))
            if down:
                return   # closing the stream is how the fake adapter learns the channel went down
            if body is not None:
                handler.wfile.write(f"data: {body}\n\n".encode())
                handler.wfile.flush()
                sent, beat = rev, time.time()
            elif time.time() - beat > 10:
                handler.wfile.write(b": still here\n\n")
                handler.wfile.flush()
                beat = time.time()
            time.sleep(0.15)
    except OSError:
        pass   # the tab went away


def run(lock, running):
    """The pretend agent's clock: a look four times a second."""
    def loop():
        while True:
            try:
                with lock:
                    if fs is not None:
                        step(running())
            except Exception as exc:  # noqa: BLE001 - a preview must keep going
                print(f"preview chat: {exc}", flush=True)
            time.sleep(0.25)
    threading.Thread(target=loop, name="preview-chat", daemon=True).start()


# Served in place of functions/static/chat-push.js. Same interface (see that file); the lines come
# from this server instead of Firestore. It still asks the page for a token first, so that route
# and its refusals are exercised, and it never touches the DOM.
FAKE_PUSH_JS = r""""use strict";
// PREVIEW ONLY (scripts/preview_chat.py): stands in for chat-push.js. No Firebase, no Google.
(function () {
  function connect(opts) {
    let closed = false, es = null, live = false;
    function down() {
      if (closed) return;
      closed = true;
      if (es) es.close();
      opts.onState("down");
    }
    Promise.resolve().then(() => opts.getToken()).then((t) => {
      if (closed) return;
      if (!t || typeof t.token !== "string") { down(); return; }
      es = new EventSource("/__preview/chat/stream");
      es.onmessage = (e) => {
        if (closed) return;
        let w = null;
        try { w = JSON.parse(e.data); } catch (err) { return; }
        if (!live) { live = true; opts.onState("live"); }
        opts.onLines(typeof w.sid === "string" ? w.sid : "", Array.isArray(w.lines) ? w.lines : []);
      };
      es.onerror = down;   // the switch on /__preview closes the stream; no quiet reconnecting here
    }).catch(down);
    return { close() { closed = true; if (es) es.close(); } };
  }
  window.ChatPush = { connect };
})();
"""
