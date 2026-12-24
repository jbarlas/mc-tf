// Google sign-in on the LIVE page behind a stand-in for Firebase Hosting and on its own address
// (hosting_server.py), in a real browser: one cookie ("__session"), the way back to the address
// the browser was on, and nothing cacheable but versioned static files.
//   node tests/hosting.mjs      (needs hosting_server.py running; HOSTING_PORT / DIRECT_PORT if not 8814 / 8815)
// Google is played by this test: every request to a Google host is answered or refused here, in
// the browser, before it could leave the machine. Exit code 1 on failure.
import { launch, sleep } from "./cdp.mjs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const HOSTED = "http://localhost:" + (process.env.HOSTING_PORT || 8814), DIRECT = "http://127.0.0.1:" + (process.env.DIRECT_PORT || 8815);
const KEY = "friend-token", READY = "typeof st !== 'undefined' && !!st && !!st.signin";
const CLIENT_ID = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com";   // tests/helpers.py
const b64 = (o) => Buffer.from(JSON.stringify(o)).toString("base64url");
const idToken = (nonce, email) => [b64({ alg: "RS256", kid: "kid-1" }), b64({ iss: "https://accounts.google.com", aud: CLIENT_ID, email, email_verified: true,
  exp: Math.floor(Date.now() / 1000) + 3000, iat: Math.floor(Date.now() / 1000) - 10, sub: "1", nonce }), "good"].join(".");   // "good": the stubbed verifier's valid signature

const p = await launch({ width: 1280, height: 800 });
const google = { asked: [], refused: [], account: "owner@example.com" };
p.on((m) => {
  if (m.method !== "Fetch.requestPaused") return;
  const { requestId, request } = m.params, url = new URL(request.url);
  if (url.origin + url.pathname === "https://accounts.google.com/o/oauth2/v2/auth") {
    const q = Object.fromEntries(url.searchParams); google.asked.push(q);
    // What Google does with response_mode=form_post: a page of its own that POSTs the answer back.
    const html = `<!doctype html><form method="post" action="${q.redirect_uri}"><input name="state" value="${q.state}"><input name="id_token" value="${idToken(q.nonce, google.account)}"></form><script>document.forms[0].submit()</script>`;
    p.send("Fetch.fulfillRequest", { requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "text/html" }], body: Buffer.from(html).toString("base64") }).catch(() => {});
  } else { google.refused.push(request.url); p.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" }).catch(() => {}); }
});
await p.send("Fetch.enable", { patterns: ["*://*.google.com/*", "*://google.com/*", "*://*.googleapis.com/*", "*://*.gstatic.com/*", "*://*.googleusercontent.com/*"].map((urlPattern) => ({ urlPattern })) });
await p.send("Network.enable");

const role = () => p.eval("st.role + '/' + st.signin.state");
const cookies = async (base) => (await p.send("Network.getCookies", { urls: [base + "/"] })).cookies;
const signIn = async () => { const n = google.asked.length; await p.eval("document.getElementById('gSignBtn').click(), 0"); await p.waitFor("location.pathname === '/' && " + READY + " && st.signin.state !== 'needed'"); return google.asked[n]; };
const seen = async () => (await fetch(DIRECT + "/__seen")).json();   // asked by this test, not by the page (its CSP allows only its own address)

for (const [name, base] of [["behind Hosting", HOSTED], ["on its own address", DIRECT]]) {
  await p.goto(base + "/#k=" + KEY, READY);
  ok(name + ": a visitor with the link is a friend, offered sign-in", (await role()) === "friend/needed", await role());
  const q = await signIn();
  ok(name + ": Google is asked to send the browser back to this address", q && q.redirect_uri === base + "/signin" && q.response_mode === "form_post", q && q.redirect_uri);
  // The key left the address before the trip (Google never saw it); back on the page it is put back in the fragment only (#37).
  ok(name + ": back on the page as the owner, the key back in the fragment only and never sent to Google",
    (await role()) === "owner/ok" && (await p.eval("location.href")) === base + "/#k=" + KEY && !JSON.stringify(q).includes(KEY), await p.eval("location.pathname + location.search"));
  const cs = await cookies(base), c = cs[0] || {};
  ok(name + ": one cookie, __session, that scripts can't read: Secure, HttpOnly, SameSite=Lax, this host only",
    cs.length === 1 && c.name === "__session" && c.value.startsWith("s.") && c.httpOnly && c.secure && c.sameSite === "Lax" && !c.domain.startsWith(".") && (await p.eval("document.cookie")) === "",
    JSON.stringify(cs.map((x) => [x.name, x.httpOnly, x.secure, x.sameSite, x.domain])));
  await p.goto(base + "/#k=" + KEY, READY);
  ok(name + ": still the owner on the next visit", (await role()) === "owner/ok", await role());
}
{ // The two addresses are two sites to the browser: separate cookies (and separate storage).
  await p.goto(HOSTED + "/#k=" + KEY, READY);
  await p.eval("document.getElementById('signOutBtn').click(), 0"); await p.waitFor("st.signin.state === 'needed'");
  ok("signing out behind Hosting removes the cookie there", (await cookies(HOSTED)).length === 0 && (await role()) === "friend/needed", await role());
  await p.goto(DIRECT + "/#k=" + KEY, READY);
  ok("and leaves the other address signed in (its own cookie)", (await role()) === "owner/ok", await role());
}
{ // An account that is nobody here; then a cookie Hosting would never hand on.
  await p.goto(HOSTED + "/#k=" + KEY, READY); google.account = "stranger@example.com"; await signIn();
  ok("another Google account stays a friend behind Hosting", (await role()) === "friend/denied", await role());
  await p.eval("document.cookie = 'other=1; Path=/', 0"); await p.goto(HOSTED + "/#k=" + KEY, READY);
  const log = await seen(), viaHosting = log.filter((r) => r.via === "hosting");
  ok("only __session ever reaches the page through Hosting", viaHosting.length > 20 && viaHosting.every((r) => r.cookies.every((n) => n === "__session")) && viaHosting.some((r) => r.cookies.length === 1));
  ok("the page only ever sets __session, one at a time", log.every((r) => r.set.length <= 1 && r.set.every((n) => n === "__session")) && log.some((r) => r.set.length === 1));
  const pub = log.filter((r) => r.cache.includes("public")), dyn = log.filter((r) => !r.path.startsWith("/static/"));
  ok("cacheable for everybody: versioned static files only, never with a cookie", pub.length > 5 && pub.every((r) => r.path.startsWith("/static/") && r.status === 200 && r.set.length === 0 && r.cache === "public, max-age=31536000, immutable"), pub.length + " public");
  ok("the page, the API and the sign-in answers: private, no-store", dyn.length > 20 && dyn.every((r) => r.cache === "private, no-store" || (r.path === "/api/skin" && r.cache.startsWith("private"))), [...new Set(dyn.map((r) => r.cache))].join(" | "));
  ok("the sign-in answers came through both addresses", ["hosting", "direct"].every((via) => log.some((r) => r.via === via && r.path === "/signin" && r.status === 303 && r.cookies.length === 1)));
}
ok("Google was only ever the stand-in: nothing else was asked of a Google host", google.asked.length === 3 && google.refused.length === 0, google.asked.length + " sign-ins, refused: " + google.refused.join(" "));
const errs = p.errors.filter((e) => !/404 \(Not Found\)|api\/skin|favicon/.test(e));
ok("no script errors", errs.length === 0, errs.slice(0, 3).join(" | "));
await p.close();
console.log(failed ? failed + " FAILED" : "all passed"); process.exit(failed ? 1 : 0);
