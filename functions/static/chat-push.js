"use strict";
// The chat's live line: reads the running session's lines straight from Firestore, pushed as they
// are written, with the Firebase JS SDK (chatpush/firebase.js, built by scripts/build-chat-push.sh).
// chat.js loads this file only when a chat can be read, and this file loads the SDK only then.
//
//   window.ChatPush.connect({ getToken, onLines, onState }) -> { close() }
//     getToken(): Promise of the page server's /api/chat/token answer
//                 { token, until (ms), project, database, key }
//     onLines(sid, lines): the whole window, oldest first; sid "" = no session (server stopped)
//     onState("live" | "down"): "down" = not available, or it failed. Everything is tidied up
//                 by then; the caller reads the chat another way and calls connect() again later.
//
// Only the owner and moderators get here (the page server gives nobody else a token, and chat.js
// doesn't load this file for anybody else). This browser only ever reads, signed in as one
// shared viewer with a token the page server mints: "until" in its answer is when the security
// rules stop honouring it, twenty minutes later. Nothing is kept on the device: the sign-in
// lives in memory, the cache is memory, and the bundle is built without any storage. The token
// is never renewed through Google's refresh address: with less than five minutes left this
// file asks the page server for a new one and starts over with it.
// One tab has one connection: connect() closes the one before it.
(function () {
  const WINDOW = 200;
  const TOKEN_MS = 20 * 60000;       // how long a token reads for, when its answer doesn't say
  const RENEW_LEFT_MS = 5 * 60000;   // start over with a fresh token when less than this is left
  const VISIBLE_LEFT_MS = 2 * 60000; // a tab that was in the background: at once, with less than this left
  const FIRST_MS = 15000;            // no answer from the server this long after starting: down
  const OFFLINE_MS = 12000;          // live, then cut off for this long: down
  const SID_RE = /^[a-z0-9]{8,32}$/;
  let sdkLoading = null, serial = 0, current = null;

  // The SDK's address is in the page (index.html, #chatLazy), where the server stamps it with
  // its version like every other file.
  function loadSdk() {
    if (window.FirebaseChat) return Promise.resolve(window.FirebaseChat);
    if (sdkLoading) return sdkLoading;
    sdkLoading = new Promise((ok, fail) => {
      const t = document.getElementById("chatLazy"), a = t && t.content && t.content.querySelector('[data-lazy="sdk"]');
      const src = a ? a.getAttribute("href") : "";
      if (!src) { fail(new Error("no SDK address")); return; }
      const s = document.createElement("script"); s.src = src;
      s.onload = () => (window.FirebaseChat ? ok(window.FirebaseChat) : fail(new Error("no SDK")));
      s.onerror = () => { s.remove(); fail(new Error("SDK not loaded")); };
      document.head.appendChild(s);
    });
    sdkLoading.catch(() => { sdkLoading = null; });   // the next connect() tries again
    return sdkLoading;
  }

  function connect(opts) {
    if (current) current.close();
    let closed = false, live = false;
    let cur = null;        // the session in use: { app, auth, unsubMeta, unsubLines, sid, until, at }
    let firstTimer = 0, offTimer = 0, watch = 0, renewing = false;

    // Let go of one sign-in and its listeners. Every step is allowed to fail: this also runs
    // after something already went wrong.
    function tidy(s) {
      if (!s) return;
      const F = window.FirebaseChat;
      [s.unsubLines, s.unsubMeta].forEach((u) => { if (u) { try { u(); } catch (e) { /* gone */ } } });
      s.unsubLines = s.unsubMeta = null;
      if (!F || !s.app) return;
      Promise.resolve().then(() => (s.auth ? F.signOut(s.auth) : null)).catch(() => {})
        .then(() => F.deleteApp(s.app)).catch(() => {});
    }
    function stopTimers() { clearTimeout(firstTimer); clearTimeout(offTimer); clearInterval(watch); firstTimer = offTimer = watch = 0; }
    function fail() {
      if (closed) return;
      closed = true; stopTimers(); document.removeEventListener("visibilitychange", onVisible);
      tidy(cur); cur = null;
      if (current === handle) current = null;
      try { opts.onState("down"); } catch (e) { /* the caller's problem */ }
    }
    function close() {
      if (closed) return;
      closed = true; stopTimers(); document.removeEventListener("visibilitychange", onVisible);
      tidy(cur); cur = null;
      if (current === handle) current = null;
    }
    // A snapshot that came from the server (not from the empty memory cache) means the line is up.
    function heard(s, fromCache) {
      if (closed || s !== cur) return;
      if (fromCache) {
        // Cut off: Firestore keeps trying by itself. If it stays cut off, say so and let go.
        if (live && !offTimer) offTimer = setTimeout(fail, OFFLINE_MS);
        return;
      }
      clearTimeout(offTimer); offTimer = 0;
    }
    function goLive() {
      clearTimeout(firstTimer); firstTimer = 0;
      if (!live) { live = true; try { opts.onState("live"); } catch (e) { /* the caller's problem */ } }
    }
    function listenLines(F, db, s, sid) {
      if (s.unsubLines) { try { s.unsubLines(); } catch (e) { /* gone */ } s.unsubLines = null; }
      s.sid = sid;
      if (!sid) { opts.onLines("", []); goLive(); return; }
      const q = F.query(F.collection(db, "sessions", sid, "lines"), F.orderBy("n", "desc"), F.limit(WINDOW));
      s.unsubLines = F.onSnapshot(q, { includeMetadataChanges: true }, (snap) => {
        heard(s, snap.metadata.fromCache);
        if (closed || s !== cur || s.sid !== sid || snap.metadata.fromCache) return;
        const lines = [];
        snap.forEach((d) => { lines.push(d.data()); });
        lines.reverse();   // asked newest first (to get the newest 200); handed over oldest first
        opts.onLines(sid, lines);
        goLive();
      }, () => { if (s === cur) fail(); });
    }
    // One sign-in and its two listeners: which session is running (meta/current), and its lines.
    async function start() {
      const F = await loadSdk();
      if (closed) return;   // closed while the SDK loaded: no token is asked for
      const t = await opts.getToken();
      if (closed) return;
      if (!t || typeof t.token !== "string" || typeof t.key !== "string" || typeof t.project !== "string" || typeof t.database !== "string") throw new Error("bad token answer");
      const s = { app: null, auth: null, unsubMeta: null, unsubLines: null, sid: null, at: Date.now(), until: Number(t.until) > Date.now() ? Number(t.until) : Date.now() + TOKEN_MS };
      try {
        s.app = F.initializeApp({ apiKey: t.key, projectId: t.project }, "mc-chat-" + (++serial));
        s.auth = F.initializeAuth(s.app, { persistence: F.inMemoryPersistence });
        await F.signInWithCustomToken(s.auth, t.token);
        if (closed) { tidy(s); return; }
        const db = F.initializeFirestore(s.app, { localCache: F.memoryLocalCache() }, t.database);
        const old = cur; cur = s;
        tidy(old);   // a renewal: the earlier sign-in goes once the new one is in
        s.unsubMeta = F.onSnapshot(F.doc(db, "meta", "current"), { includeMetadataChanges: true }, (snap) => {
          heard(s, snap.metadata.fromCache);
          if (closed || s !== cur || snap.metadata.fromCache) return;
          const d = snap.exists() ? snap.data() : null;
          const sid = d && typeof d.sid === "string" && SID_RE.test(d.sid) ? d.sid : "";
          if (sid !== s.sid) listenLines(F, db, s, sid);
        }, () => { if (s === cur) fail(); });
      } catch (e) { tidy(s); if (cur === s) cur = null; throw e; }
    }
    // The token is not renewable from here (on purpose). So: a new one from the page server, and
    // a new start with it, when less than five minutes are left (looked at every 30 s while the
    // tab is in front, and when it comes back to the front). A tab in the background asks for
    // nothing: when its token runs out it lets go and says "down", and chat.js connects again
    // when somebody looks.
    function renewIfDue(margin) {
      if (closed || renewing || !cur) return;
      const left = cur.until - Date.now();
      if (left <= 0 && document.hidden) { fail(); return; }
      if (document.hidden || left >= margin) return;
      renewing = true;
      start().then(() => { renewing = false; }, () => { renewing = false; fail(); });
    }
    function onVisible() { if (!document.hidden) renewIfDue(VISIBLE_LEFT_MS); }
    const handle = { close };

    document.addEventListener("visibilitychange", onVisible);
    watch = setInterval(() => renewIfDue(RENEW_LEFT_MS), 30000);
    firstTimer = setTimeout(() => { if (!live) fail(); }, FIRST_MS);
    current = handle;
    start().catch(() => fail());
    return handle;
  }

  window.ChatPush = { connect };
})();
