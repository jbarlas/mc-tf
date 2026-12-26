"""Web chat: the game's chat on the page, and a line from the page into the game.

Who does what
  * The VM agent (scripts/mc-agent.py) writes every chat / join / leave / death / advancement
    line of the running server into Firestore, keeps the newest 200, and takes outgoing web
    messages out of it and says them in the game.
  * Only the signed-in owner and moderators see the chat at all. They read those lines
    straight from Firestore (push), with a short-lived token this file mints, or through this
    function's polling route when push doesn't work. Somebody who only holds the link (a
    friend), or is signed in with an account that is nobody here, gets no line, no count of
    lines, no session id and no token: every read route refuses them before anything is read,
    signed or counted. Nobody ever writes from a browser.
  * This file is the page function's side: who may read and send (the "chat" part of the
    status), the token, a polling fallback for when push doesn't work, checking and storing an
    outgoing message, the owner's off switch, each moderator's Minecraft name, and tidying up
    a session the server left behind (a Spot VM can be taken away without warning).

Where it is kept (a named Firestore database of its own; every path is inside it)
  meta/current                {sid, at}             sid "" = no session (server stopped)
  sessions/{sid}/lines/{n}    {n, t, k, who, text, id?, expireAt}     written by the agent (k "sys": who "")
  sessions/{sid}/out/{id}     {id, name, text, t, expireAt}           written here, taken by the agent
  The linked names and the off switch are NOT in Firestore: they live in the roles document
  beside the moderator list (roles.json in the state bucket; the mc-roles metadata key only
  where there is no state bucket), and main.parse_roles validates them on every read. The VM
  agent never reads either: it gets the name with each message.

Nothing is trusted. What comes back from Firestore is cleaned field by field before it is
passed on (clean_line), a sender never supplies a name (it is the one the owner linked to
their account, checked against the allowlist again at every send), and the text is data all
the way: the agent must say it as a JSON text component, never as part of a command line, so
a leading "/" or an "@a" means nothing.

All Firestore calls go through main._api (the one authorised HTTP helper, faked in the tests)
with short timeouts, so a slow Firestore can never hang the page. Only three kinds of call are
made: get one document, runQuery, and commit. No transactions: the function's role may read
and write documents of this database and nothing more (chat.tf).

  GET  /api/chat/token   {"token", "until", "project", "database", "key"}       owner, moderators
  GET  /api/chat?after=n {"sid", "lines": [{"n","t","k","who","text","id"?}]}   owner, moderators
  POST /api/chat/send    {"id", "text"} -> {"id", "name", "text", "again"?}     owner, moderators
  POST /api/chat/off     {"off": bool} -> the fresh status                      owner
  POST /api/roles        {"action": "link", "email", "name"} -> the fresh status   owner
"""

import base64
import json
import math
import re
import threading
import time

DATABASE_RE = re.compile(r"[a-z][a-z0-9-]{2,61}[a-z0-9]\Z")
API_KEY_RE = re.compile(r"[A-Za-z0-9_-]{20,80}\Z")
SID_RE = re.compile(r"[a-z0-9]{8,32}\Z")
OUT_ID_RE = re.compile(r"[0-9a-f]{16}\Z")
INT_RE = re.compile(r"[0-9]{1,16}\Z")
# Minecraft's formatting codes: the section sign and the character after it. The game refuses
# the sign in typed chat; said through the console it would colour or scramble the line.
FORMAT_RE = re.compile("\u00a7.?", re.S)
KINDS = ("chat", "join", "leave", "death", "adv", "web", "sys")
NO_NAME = ("sys",)                     # what the server itself announced (/say, /me, command feedback): nobody's words
NO_TEXT = ("join", "leave")            # kinds that are just a name
KEEP = 200                             # lines of the current session
MAX_LINE = 256                         # characters of a line read back
MAX_TEXT = 100                         # characters of a message sent from the page
GAP = 2                                # seconds between two messages of one account
PER_MINUTE = 10                        # messages a minute for one account
PAGE_PER_MINUTE = 30                   # messages a minute for the whole page (the agent enforces it again)
SENT_SECONDS = 120                     # how long a message's id is remembered, to answer a repeat of it
SENT_KEPT = 500                        # ids remembered at most (the newest)
OUT_SECONDS = 3600                     # an outgoing message nobody took is deleted by Firestore after this
TOKEN_SECONDS = 600                    # the token is only good for signing in (Firebase allows an hour at most)
VIEW_SECONDS = 1200                    # how long that sign-in may read (the "until" claim, checked by the rules)
TOKEN_UID = "mc-chat-viewer"           # one shared reader: no per-person record, no address reaches Firebase
TOKEN_AUD = "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
# Tokens a minute: for one signed-in account, and for the page.
TOKENS_ACCOUNT, TOKENS_PAGE = 6, 120
META_CACHE = 5                         # seconds meta/current is kept
# Seconds the polling route's answer is kept, for all callers: one query a second at most,
# which is one billed read when nothing new was said (and one per new line otherwise), so about
# 3,600 reads an hour from polling however many people poll and however fast they ask. Nothing
# a caller sends reaches Firestore: "after" only picks from the lines already held here.
FEED_CACHE = 1
TIMEOUT = 4                            # seconds for one Firestore call
TIDY_EVERY = 60                        # seconds between looks for a session a stopped server left behind
TIDY_BUDGET = 4                        # seconds one such look may take in all
TIDY_BATCH = 400                       # documents deleted in one commit
CONNECT_SRC = "connect-src 'self' https://firestore.googleapis.com https://identitytoolkit.googleapis.com"
WHY = {
    "friend": "Only the owner or a moderator can send chat messages.",
    "no_name": "No Minecraft name is linked to your account yet. The owner sets it on the Roles tab.",
    "not_listed": "Your Minecraft name isn't on the allowlist any more. Ask the owner.",
    "off": "The owner has turned off sending from the page.",
    "stopped": "The server isn't running.",
}


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int(v, lo, hi):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


# ---- Firestore's REST encoding ----------------------------------------------------------

def encode(fields):
    """{"n": 3, "who": "x"} -> Firestore fields. Integers and strings only; a key ending in
    "At" is a time in unix seconds and becomes a timestamp."""
    out = {}
    for key, v in fields.items():
        if key.endswith("At"):
            out[key] = {"timestampValue": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(v))}
        elif isinstance(v, int) and not isinstance(v, bool):
            out[key] = {"integerValue": str(v)}
        else:
            out[key] = {"stringValue": str(v)}
    return out


def decode(doc):
    """A Firestore document -> {field: int | str}. Any other type, and anything malformed, is left out."""
    out = {}
    fields = doc.get("fields") if isinstance(doc, dict) else None
    for key, v in (fields if isinstance(fields, dict) else {}).items():
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("stringValue"), str):
            out[key] = v["stringValue"]
        elif isinstance(v.get("integerValue"), str) and INT_RE.fullmatch(v["integerValue"]):
            out[key] = int(v["integerValue"])
    return out


# ---- the rules ----------------------------------------------------------------------------

def clean_sent(text, ctrl_re, ansi_re):
    """A message typed on the page, as it will be said in the game, or None if it isn't text.

    Line breaks and tabs become a space (so pasted lines don't run together); escape sequences,
    control characters, invisible direction marks and Minecraft's formatting codes are removed;
    spaces at the ends are trimmed. Spaces inside are kept as typed, as the game keeps them.
    Nothing else is repaired: the caller refuses what is empty or too long, never cuts it."""
    if not isinstance(text, str) or len(text) > 2000:
        return None
    text = ansi_re.sub("", re.sub("[\t\n\r]+", " ", text))
    text = FORMAT_RE.sub("", ctrl_re.sub("", text)).strip()
    # Half of a character pair on its own isn't text, and Firestore would refuse it.
    return None if any("\ud800" <= c <= "\udfff" for c in text) else text


def clean_line(fields, user_re, clean_text):
    """One line as the agent wrote it -> what the page may show, or None.

    Everything is checked again here: the kind is one of the fixed list, the name looks like a
    Minecraft name, the text is plain single-line text (main.clean_text: no control characters,
    no addresses) of at most MAX_LINE characters. Only a web line carries an id (and must).
    A sys line is the one kind without a name: its "who" must be the empty string, so nothing
    the server printed can ever arrive attributed to a player, whatever its text looks like."""
    n, t = _int(fields.get("n"), 1, 2**53), _int(fields.get("t"), 0, 2**53)
    kind, who, text = fields.get("k"), fields.get("who"), fields.get("text", "")
    if n is None or t is None or kind not in KINDS or not isinstance(who, str):
        return None
    if who != "" if kind in NO_NAME else not user_re.fullmatch(who):
        return None
    if not isinstance(text, str) or len(text) > 4 * MAX_LINE:
        return None
    text = FORMAT_RE.sub("", clean_text(text)).strip()[:MAX_LINE]
    if bool(text) == (kind in NO_TEXT):
        return None   # a join with words, or a message without any
    line = {"n": n, "t": t, "k": kind, "who": who, "text": text}
    if kind == "web":
        if not isinstance(fields.get("id"), str) or not OUT_ID_RE.fullmatch(fields["id"]):
            return None
        line["id"] = fields["id"]
    return line


def clean_names(raw, staff, clean_email, email_key, user_re, owner_name):
    """The "names" part of the roles document ({address: Minecraft name}), for main.parse_roles.

    Kept: a moderator's address (its key in `staff`), once, with a name that looks like a
    Minecraft name, isn't the owner's, and isn't already somebody else's. The rest is dropped."""
    names, accounts, taken = {}, set(), set()
    for email, name in raw.items() if isinstance(raw, dict) else ():
        email = clean_email(email)
        if (email and email_key(email) in staff and email_key(email) not in accounts
                and isinstance(name, str) and user_re.fullmatch(name)
                and name.lower() != owner_name and name.lower() not in taken):
            accounts.add(email_key(email))
            taken.add(name.lower())
            names[email] = name
    return names


def view(role, account, roles, players, owner_name, email_key):
    """The "chat" part of the status: what this caller may do, and why not.

    read and push (may read straight from Firestore, with a token from /api/chat/token) are for
    signed-in staff only. A friend gets the same fixed answer whatever is being said: nothing
    here tells them a line, how many there are, or which session is running.
    send is everything needed to send right now except the server running. why, in the order
    the send route checks: friend (not staff), off (the owner's switch), no_name (nothing
    linked), not_listed (the linked name isn't on the allowlist any more)."""
    listed = {p["name"].lower(): p["name"] for p in players}
    staff = role in ("owner", "moderator")
    name = None
    if role == "owner":
        name = owner_name or None
    elif role == "moderator":
        name = next((n for e, n in roles["names"].items() if email_key(e) == account), None)
    on_list = bool(name) and name.lower() in listed
    if on_list:
        name = listed[name.lower()]   # as the allowlist spells it
    why = ("friend" if not staff else "off" if roles["chat_off"] else "no_name" if not name
           else None if on_list else "not_listed")
    return {"read": staff, "push": staff, "send": why is None,
            "name": name if staff else None, "why": why,
            "off": bool(roles["chat_off"]), "max": MAX_TEXT, "gap": GAP}


class _Names:
    """main.py's module globals, looked up when used (the tests swap some of them)."""

    def __init__(self, names):
        object.__setattr__(self, "_names", names)

    def __getattr__(self, name):
        return self._names[name]


class Down(Exception):
    """Firestore didn't answer, or refused. Turned into main.ComputeError at the edge (a 502)."""


class Exists(Down):
    """A write that had to create its document found it there already (HTTP 409)."""


class Page:
    """The start page's side of the chat. `names` is main.py's globals()."""

    def __init__(self, names, database, api_key):
        self.m = _Names(names)
        database, api_key = (database or "").strip(), (api_key or "").strip()
        # Both or nothing: without the browser key there is no push, and half a feature is
        # harder to reason about than none. Empty or malformed means the chat doesn't exist here.
        self.on = bool(DATABASE_RE.fullmatch(database) and API_KEY_RE.fullmatch(api_key))
        if (database or api_key) and not self.on:
            print("chat: CHAT_DATABASE or CHAT_API_KEY is missing or malformed; the chat is off")
        self.database, self.api_key = (database, api_key) if self.on else ("", "")
        self.root = f"projects/{names['PROJECT']}/databases/{self.database}/documents"
        self.url = "https://firestore.googleapis.com/v1/" + self.root
        # The index page alone may talk to Firestore and to the sign-in service, and only with
        # the feature on. Off, nothing is added, so the policy stays exactly what it was.
        self.index_headers = ({"Content-Security-Policy": names["CSP"].replace("connect-src 'self'", CONNECT_SRC)}
                              if self.on else {})
        self.lock = threading.Lock()       # the small tables below
        self.read_lock = threading.Lock()  # one Firestore read at a time; the others wait for its answer
        self.tidy_lock = threading.Lock()
        self._meta = None                  # (time read, sid or Down)
        self._feed = None                  # (time of the last refresh, sid, None or Down)
        self._window = None                # (sid, cleaned lines oldest first, highest n read)
        self._sent = {}                    # account -> times of its accepted messages (last minute)
        self._all_sent = []                # the same for the whole page
        self.send_lock = threading.Lock()  # one message at a time, so a repeat can't overtake its original
        self._done = {}                    # message id -> (time accepted, account, the answer given)
        self._minted = {}                  # who -> times of their tokens (last minute)
        self._all_minted = []
        self._tidied = 0.0                 # when a left-over session was last looked for

    def routes(self):
        """(method, path) of the chat's own routes; none with the feature off, so each then
        answers exactly like an address that doesn't exist."""
        if not self.on:
            return set()
        return {("GET", "/api/chat/token"), ("GET", "/api/chat"), ("POST", "/api/chat/send"), ("POST", "/api/chat/off")}

    def actions(self):
        return {"/api/chat/send": self.send, "/api/chat/off": self.off} if self.on else {}

    def get(self, request, path, role):
        return self.token(request, role) if path == "/api/chat/token" else self.feed(role, request.args.get("after"))

    # -- Firestore ---------------------------------------------------------------------

    def _fs(self, method, path, timeout=TIMEOUT, **kw):
        """One Firestore call. Anything that goes wrong is Down; a missing document is NotFound."""
        m = self.m
        try:
            return m._api(method, self.url + path, timeout=timeout, **kw)
        except m.NotFound:
            raise
        except (m.ComputeError, m.requests.RequestException, ValueError) as exc:
            # main._api words a refusal "<call>: HTTP <code>: <body>"; 409 is ALREADY_EXISTS.
            kind = Exists if isinstance(exc, m.ComputeError) and ": HTTP 409" in str(exc)[:120] else Down
            raise kind(f"{type(exc).__name__}: {str(exc)[:200]}") from None

    def _read_meta(self, timeout=TIMEOUT):
        """(sid, updateTime) of meta/current, straight from Firestore. sid "" = no session."""
        try:
            doc = self._fs("GET", "/meta/current", timeout=timeout)
        except self.m.NotFound:
            return "", None
        sid = decode(doc).get("sid")
        when = doc.get("updateTime") if isinstance(doc, dict) else None
        return (sid if isinstance(sid, str) and SID_RE.fullmatch(sid) else ""), (when if isinstance(when, str) else None)

    def sid(self):
        """The running session, read at most every META_CACHE seconds (a failure is kept as long,
        so a Firestore that is down costs one wait, not one for every caller)."""
        with self.read_lock:
            if self._meta and 0 <= time.time() - self._meta[0] < META_CACHE:
                got = self._meta[1]
            else:
                try:
                    got = self._read_meta()[0]
                except Down as exc:
                    got = exc
                self._meta = (time.time(), got)
        if isinstance(got, Down):
            raise got
        return got

    def _query(self, sid, collection, timeout=TIMEOUT, **query):
        rows = self._fs("POST", f"/sessions/{sid}:runQuery", timeout=timeout,
                        json={"structuredQuery": {"from": [{"collectionId": collection}], **query}})
        return [r["document"] for r in rows if isinstance(r, dict) and isinstance(r.get("document"), dict)] \
            if isinstance(rows, list) else []

    def _lines(self, sid):
        """The session's lines, cleaned, oldest first: one read every FEED_CACHE seconds for everybody.

        Firestore bills every document a query returns, so the window is kept here and a
        refresh asks only for lines newer than the newest one held (usually none). All of the
        window is read only for a session not seen before, which includes a fresh instance."""
        m = self.m
        with self.read_lock:
            fresh = self._feed and self._feed[1] == sid and 0 <= time.time() - self._feed[0] < FEED_CACHE
            if not fresh:
                if not self._window or self._window[0] != sid:
                    self._window = (sid, [], 0)
                _, held, last = self._window
                query = {"limit": KEEP, "orderBy": [{"field": {"fieldPath": "n"}, "direction": "DESCENDING"}]}
                if last:
                    query["where"] = {"fieldFilter": {"field": {"fieldPath": "n"}, "op": "GREATER_THAN",
                                                      "value": {"integerValue": str(last)}}}
                try:
                    docs, err = self._query(sid, "lines", **query), None
                except Down as exc:
                    docs, err = [], exc
                have = {line["n"] for line in held}
                for doc in docs[:KEEP]:
                    fields = decode(doc)
                    # Past every line read, clean or not, so a bad one isn't fetched again and again.
                    last = max(last, _int(fields.get("n"), 1, 2**53) or 0)
                    line = clean_line(fields, m.USER_RE, m.clean_text)
                    if line and line["n"] not in have:
                        have.add(line["n"])
                        held = held + [line]
                # The agent deletes line n-200 as it writes line n: so do we.
                held = sorted((line for line in held if line["n"] > last - KEEP), key=lambda line: line["n"])[-KEEP:]
                self._window = (sid, held, last)
                self._feed = (time.time(), sid, err)
            err, held = self._feed[2], self._window[1]
        if err:
            raise err
        return held

    def _fail(self, what, exc):
        """Firestore trouble becomes the same 502 as any other cloud trouble (main._dispatch)."""
        raise self.m.ComputeError(f"chat {what}: {exc}") from None

    # -- the status ----------------------------------------------------------------------

    def status(self, inst, role, cfg, roles, tick=False):
        """The "chat" part of the status (None with the feature off). tick: the regular poll,
        which also looks for a session a stopped server left behind."""
        if not self.on:
            return None
        m = self.m
        if tick:
            self.tidy(inst.get("status"))
        return view(role, m.caller_account(), roles, cfg["players"], self.owner_name(cfg["players"]), m.email_key)

    def owner_name(self, players):
        """The owner's Minecraft name as the allowlist spells it (the setting is kept lowercased)."""
        own = self.m.OWNER_MC_NAME
        return next((p["name"] for p in players if p["name"].lower() == own), own)

    def moderators(self, mods, roles, cfg):
        """For the owner's list of moderators: each one's linked name ("mc") and whether it is
        still on the allowlist ("mc_ok"). Always there, whether or not the chat is on."""
        key = self.m.email_key
        listed = {p["name"].lower(): p["name"] for p in cfg["players"]}
        names = {key(e): n for e, n in roles["names"].items()}
        for mod in mods:
            name = names.get(key(mod["email"]))
            mod["mc"] = listed.get(name.lower(), name) if name else None
            mod["mc_ok"] = bool(name) and name.lower() in listed
        return mods

    # -- reading ---------------------------------------------------------------------------

    def _mint_wait(self, who, most, now):
        """Seconds until `who` may have another token (0: now), counting this one if so."""
        with self.lock:
            mine = [t for t in self._minted.get(who, []) if 0 <= now - t < 60]
            self._all_minted = [t for t in self._all_minted if 0 <= now - t < 60]
            if len(self._minted) > 500:   # forget the idle ones
                self._minted = {k: v for k, v in self._minted.items() if any(0 <= now - t < 60 for t in v)}
            wait = 0
            if len(mine) >= most:
                wait = mine[0] + 60 - now
            elif len(self._all_minted) >= TOKENS_PAGE:
                wait = self._all_minted[0] + 60 - now
            if not wait:
                mine.append(now)
                self._all_minted.append(now)
            self._minted[who] = mine
            return max(1, math.ceil(wait)) if wait else 0

    def token(self, request, role):
        """GET /api/chat/token: a Firebase custom token for the one shared reader.

        Signed by this function's own service account (IAM signBlob: no key file). It carries
        no name and no address; "until" is when the security rules stop honouring the sign-in
        made with it, so a moderator who is removed stops reading within twenty minutes."""
        m = self.m
        # With a token a browser asks Firestore itself, as often as it likes, and every document
        # it gets is billed: the rules can check who is asking but can't count. So only people
        # the owner chose by name get one, and nothing is signed or counted for anybody else.
        no = m.denied(role, "chat.read", "read the chat")
        if no:
            return no
        # Every token costs one signBlob call, so there is a ceiling on asking: for each
        # account (a browser needs one token every quarter of an hour) and for the whole page.
        # Refused, the page polls GET /api/chat and asks again later.
        now = time.time()
        wait = self._mint_wait("a:" + (m.caller_account() or "?"), TOKENS_ACCOUNT, now)
        if wait:
            return 429, {"error": f"Too many requests. Try again in {wait} seconds.", "wait": wait}
        if not m.PAGE_SA:
            raise m.ComputeError("chat token: PAGE_SA isn't set")
        until = int(now * 1000) + VIEW_SECONDS * 1000
        claims = {"iss": m.PAGE_SA, "sub": m.PAGE_SA, "aud": TOKEN_AUD, "iat": int(now), "exp": int(now) + TOKEN_SECONDS,
                  "uid": TOKEN_UID, "claims": {"mc_chat": True, "until": until}}
        signed = ".".join(_b64(json.dumps(part, separators=(",", ":")).encode())
                          for part in ({"alg": "RS256", "typ": "JWT"}, claims))
        try:
            signature = m.sign_blob(signed.encode())
        except m.requests.RequestException as exc:
            raise m.ComputeError(f"chat token: {type(exc).__name__}") from None
        return 200, {"token": signed + "." + _b64(signature), "until": until, "project": m.PROJECT,
                     "database": self.database, "key": self.api_key}

    def feed(self, role, after=None):
        """GET /api/chat?after=n: the lines after n, oldest first. The fallback for a
        signed-in owner or moderator whose push connection doesn't work. See FEED_CACHE for what
        it can cost."""
        no = self.m.denied(role, "chat.read", "read the chat")
        if no:
            return no
        after = int(after) if isinstance(after, str) and INT_RE.fullmatch(after) else 0
        try:
            sid = self.sid()
            lines = self._lines(sid) if sid else []
        except Down as exc:
            self._fail("feed", exc)
        return 200, {"sid": sid, "lines": [line for line in lines if line["n"] > after]}

    # -- sending -----------------------------------------------------------------------------

    def _reserve(self, account, now):
        """Count a message against the limits, or say how long to wait: (seconds, which limit, error text).

        Only a message that is then really handed over stays counted (see _release). A try
        that is refused for any reason, the limit itself included, is not held against anybody:
        the waits below never grow because somebody kept pressing Enter."""
        with self.lock:
            mine = [t for t in self._sent.get(account, []) if 0 <= now - t < 60]
            self._all_sent = [t for t in self._all_sent if 0 <= now - t < 60]
            # Every limit in the way, and the longest of their waits: the page queues what
            # is typed and tries again after "wait", so it must be when a try can succeed.
            waits = []
            if mine and now - mine[-1] < GAP:
                waits.append((mine[-1] + GAP - now, "gap", f"One message every {GAP} seconds."))
            if len(mine) >= PER_MINUTE:
                waits.append((mine[-PER_MINUTE] + 60 - now, "account", f"That's {PER_MINUTE} messages in a minute."))
            if len(self._all_sent) >= PAGE_PER_MINUTE:
                waits.append((self._all_sent[-PAGE_PER_MINUTE] + 60 - now, "page", "The page is sending a lot right now."))
            if not waits:
                mine.append(now)
                self._all_sent.append(now)
            self._sent[account] = mine
            if not waits:
                return 0, None, None
            wait, limit, say = max(waits)
            wait = max(1, math.ceil(wait))
            return wait, limit, f"{say} Try again in {wait} second{'' if wait == 1 else 's'}."

    def _release(self, account, now):
        """The message counted by _reserve at `now` didn't go out after all."""
        with self.lock:
            for times in (self._sent.get(account, []), self._all_sent):
                if now in times:
                    times.remove(now)

    def send(self, role, body):
        """POST /api/chat/send {"id", "text"}: hand one message to the game, once.

        The checks, cheapest first: the role; the owner's switch; the account's linked name;
        that name on the allowlist as it is now (sent as the allowlist spells it); the id; a
        repeat of a message already taken; the text; the limits; the server running with a
        session; then the write. The caller supplies the text and the message's id, never a
        name. Limits count messages that went out, per account (main.caller_account).

        The id (16 hex characters, made by the browser) is what makes a send safe to repeat:
        when the answer is lost on the way back the browser asks again with the same id, and
        the players must not see the message twice. Two things stop that. An id accepted in the
        last SENT_SECONDS is remembered here and answered as before ("again": true) with
        nothing written or counted. And the document is created under that id with "must not
        exist yet", so even a fresh instance that has forgotten can't write it a second time
        while the agent hasn't taken it (the agent, for its part, never says an id twice)."""
        m = self.m
        if not m.may(role, "chat.send"):
            return 403, {"error": WHY["friend"], "why": "friend"}
        inst = m.get_instance()
        cfg, _ = m.load_config(inst)
        account = m.caller_account()
        mine = view(role, account, m.page_roles(inst), cfg["players"], self.owner_name(cfg["players"]), m.email_key)
        if mine["why"]:
            return (409 if mine["why"] == "off" else 403), {"error": WHY[mine["why"]], "why": mine["why"]}
        out_id = body.get("id")
        if not isinstance(out_id, str) or not OUT_ID_RE.fullmatch(out_id):
            return 400, {"error": "Bad request."}
        account = account or "?"
        with self.send_lock:
            now = time.time()
            self._done = {k: v for k, v in self._done.items() if 0 <= now - v[0] < SENT_SECONDS}
            seen = self._done.get(out_id)
            if seen:
                if seen[1] != account:
                    # Somebody else's id: refused in words that say nothing about theirs.
                    return 409, {"error": "That message couldn't be sent. Try again."}
                return 200, dict(seen[2], again=True)
            text = clean_sent(body.get("text"), m.CTRL_RE, m.ANSI_RE)
            if not text:
                return 400, {"error": "Type a message first." if text == "" else "That can't be sent as a chat message."}
            if len(text) > MAX_TEXT:
                return 400, {"error": f"That's {len(text)} characters. A message is {MAX_TEXT} at most."}
            # The message is counted first and the count is taken back if it doesn't go out
            # (server stopped, Firestore down, or already there): two requests can't both slip
            # under a limit, and a write that failed or wrote nothing costs the sender nothing.
            wait, limit, say = self._reserve(account, now)
            if wait:
                return 429, {"error": say, "wait": wait, "limit": limit}
            answer, again = {"id": out_id, "name": mine["name"], "text": text}, False
            try:
                sid = self.sid() if inst.get("status") == "RUNNING" else ""
                if not sid:
                    self._release(account, now)
                    return 409, {"error": WHY["stopped"], "why": "stopped"}
                fields = {**answer, "t": int(now * 1000), "expireAt": int(now) + OUT_SECONDS}
                # One commit with a precondition, not a transaction (the function's role can't begin one).
                self._fs("POST", ":commit", json={"writes": [{
                    "update": {"name": f"{self.root}/sessions/{sid}/out/{out_id}", "fields": encode(fields)},
                    "currentDocument": {"exists": False}}]})
            except Exists:
                # Written before and still waiting for the agent: an earlier try whose answer
                # never arrived, from an instance that has since forgotten it. It is on its way.
                self._release(account, now)
                again = True
            except Down as exc:
                self._release(account, now)
                self._fail("send", exc)
            except BaseException:
                self._release(account, now)
                raise
            self._done[out_id] = (now, account, answer)
            for old in sorted(self._done, key=lambda k: self._done[k][0])[:-SENT_KEPT]:
                del self._done[old]
        if again:
            return 200, dict(answer, again=True)
        # Cloud Logging: who (the Minecraft name and the role) and how long. Never the words, never an address.
        print(f"chat: {mine['name']} ({role}) sent a message from the page ({len(text)} characters)")
        return 200, answer

    # -- the owner's settings ----------------------------------------------------------------------
    # Kept in the roles document beside the moderators: roles.json in the state bucket, or the
    # mc-roles metadata key where there is no state bucket. Read and written exactly as
    # main.roles_change does: under _action_lock, from a fresh read with its generation, saved
    # by main.change_roles. Somebody else's change in between is main's SettingsConflict (409,
    # nothing written); a record that can't be reached is SettingsUnavailable (503).

    def off(self, role, body):
        """POST /api/chat/off {"off": bool}: the owner's switch. On, nobody sends from the page; reading stays."""
        m = self.m
        no = m.denied(role, "chat.off", "turn web chat off or on")
        if no:
            return no
        if not isinstance(body.get("off"), bool):
            return 400, {"error": "Bad request."}
        with m._action_lock:
            inst = m.get_instance()
            raw, gen = m.roles_text(inst, fresh=True)
            roles = m.parse_roles(raw)
            if roles["chat_off"] != body["off"]:
                m.change_roles(inst, dict(roles, chat_off=body["off"]), gen)
                print(f"chat: the owner turned sending from the page {'off' if body['off'] else 'on'}")
                inst = m.get_instance()
            done = "Sending from the page is off." if body["off"] else "Sending from the page is on."
            return 200, {"message": done, **m.describe(inst, role)}

    def link(self, role, body):
        """POST /api/roles {"action": "link", "email", "name"}: the owner sets (name "" clears)
        the Minecraft name a moderator chats as. Works with the chat off too: harmless, and
        the names are then ready when it is turned on."""
        m = self.m
        no = m.denied(role, "roles.manage", "link a Minecraft name")
        if no:
            return no
        email, name = m.clean_email(body.get("email")), body.get("name")
        if email is None:
            return 400, {"error": "That doesn't look like an e-mail address."}
        if not isinstance(name, str) or (name and not m.USER_RE.fullmatch(name)):
            return 400, {"error": "That doesn't look like a Minecraft name."}
        key = m.email_key(email)
        if key in m.OWNER_KEYS:
            return 400, {"error": "That's an owner's address. The owner's name is owner_minecraft_name in terraform.tfvars."}
        with m._action_lock:
            inst = m.get_instance()
            raw, gen = m.roles_text(inst, fresh=True)
            roles = m.parse_roles(raw)
            # The address as the list shows it (a Gmail address typed with other dots is the same account).
            known = [e for e in list(roles["moderators"]) + sorted(m.MODERATOR_EMAILS) if m.email_key(e) == key]
            if not known:
                return 404, {"error": "That address isn't a moderator."}
            email = known[0]
            names = {e: n for e, n in roles["names"].items() if m.email_key(e) != key}
            if name:
                if name.lower() == m.OWNER_MC_NAME:
                    return 409, {"error": "That's the owner's own name."}
                cfg, _ = m.load_config(inst)
                listed = {p["name"].lower(): p["name"] for p in cfg["players"]}
                if name.lower() not in listed:
                    return 409, {"error": f"{name} isn't on the allowlist. Add the player first."}
                name = listed[name.lower()]
                if name.lower() in {n.lower() for n in names.values()}:
                    return 409, {"error": f"{name} is already linked to another moderator."}
                names[email] = name
            m.change_roles(inst, dict(roles, names=names), gen)
            print(f"chat: the owner {'linked a Minecraft name to' if name else 'cleared the Minecraft name of'} a moderator")
            done = f"{email} chats as {name}." if name else f"{email} has no Minecraft name now."
            return 200, {"message": done, **m.describe(m.get_instance(), role)}

    # -- tidying up after a server that was taken away ------------------------------------------

    def tidy(self, vm_status):
        """A stopping server wipes its own session. A Spot VM that is taken away can't, and the
        page would go on showing its last lines. So while the VM isn't running, the status poll
        looks (at most every TIDY_EVERY seconds, and for at most TIDY_BUDGET seconds) whether
        meta/current still names a session, and if so deletes its lines and unsent messages and
        sets sid "". Never raises: the status doesn't depend on it."""
        if not self.on or vm_status == "RUNNING" or not self.tidy_lock.acquire(blocking=False):
            return
        try:
            now = time.time()
            if 0 <= now - self._tidied < TIDY_EVERY:
                return
            self._tidied = now
            self._wipe(time.monotonic() + TIDY_BUDGET)
        except (Down, self.m.NotFound) as exc:
            print(f"chat: couldn't tidy up the last session ({exc}); trying again in a minute")
        except Exception as exc:  # noqa: BLE001 - whatever it was, the status must still be answered
            print(f"chat: couldn't tidy up the last session ({type(exc).__name__})")
        finally:
            self.tidy_lock.release()

    def _wipe(self, deadline):
        def left():
            return max(0.5, min(TIMEOUT, deadline - time.monotonic()))
        sid, when = self._read_meta(timeout=left())
        with self.read_lock:
            self._meta = (time.time(), sid)
        if not sid:
            return
        names = []
        for collection in ("lines", "out"):
            docs = self._query(sid, collection, timeout=left(), limit=TIDY_BATCH,
                               select={"fields": [{"fieldPath": "__name__"}]})
            names += [d["name"] for d in docs if isinstance(d.get("name"), str)
                      and d["name"].startswith(f"{self.root}/sessions/{sid}/")]
        writes = [{"delete": name} for name in names[:TIDY_BATCH]]
        last = len(names) < TIDY_BATCH
        if last:
            # All in one commit with the deletes, and only if meta/current is still the document
            # that was read: a server that started meanwhile and named its new session wins.
            writes.append({"update": {"name": f"{self.root}/meta/current", "fields": encode({"sid": "", "at": int(time.time())})},
                           **({"currentDocument": {"updateTime": when}} if when else {})})
        if time.monotonic() >= deadline:
            return   # out of time: the next look carries on
        self._fs("POST", ":commit", timeout=left(), json={"writes": writes})
        if last:
            with self.read_lock:
                self._meta, self._feed, self._window = (time.time(), ""), None, None
            print("chat: wiped the session a stopped server left behind")
