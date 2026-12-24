// A tiny headless-Chrome driver over the DevTools protocol. No dependencies: Node's built-in
// WebSocket plus a Chromium that is already on the machine.
//
// NEVER A VISIBLE WINDOW. Whatever binary is used (the cached headless shell, or CHROME_BIN, which
// may be a full Chrome), it is always started with --headless=new, and launch() refuses to go on
// unless the browser itself reports that it is headless. Each browser gets its own throwaway
// profile folder, and is stopped by its own process id (never by name), so other sessions'
// browsers are left alone. See tests/README.md.
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir, homedir } from "node:os";
import { join } from "node:path";

const PROFILE_PREFIX = "mcv2-";                 // <tmp>/mcv2-<our pid>-XXXXXX
const live = new Map();                         // browser pid -> profile folder, for the ones this process started
const alive = (pid) => { try { process.kill(pid, 0); return true; } catch (e) { return e.code === "EPERM"; } };
const removeDir = (dir) => { try { rmSync(dir, { recursive: true, force: true, maxRetries: 3, retryDelay: 50 }); } catch (e) { /* busy: the next run sweeps it */ } };
function stop(pid, dir) { try { process.kill(pid, "SIGKILL"); } catch (e) { /* already gone */ } live.delete(pid); removeDir(dir); }

// The flags every browser is started with. --headless=new must be there; see assertHeadless.
export function browserArgs(dir) {
  return ["--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + dir, "--no-first-run", "--no-default-browser-check", "--hide-scrollbars", "--mute-audio",
    "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "about:blank"];
}
export function assertHeadless(args) {
  if (!args.includes("--headless=new")) throw new Error("Refusing to start a browser without --headless=new: tests must never open a visible window.");
  if (args.some((a) => /^--(no-headless|headless=(false|0|off)|start-(maximized|fullscreen)|kiosk|app=)/.test(a))) throw new Error("Refusing to start a browser with a flag that shows a window.");
  if (!args.some((a) => a.startsWith("--user-data-dir=") && a.includes(PROFILE_PREFIX))) throw new Error("Refusing to start a browser without its own throwaway profile.");
}
// Left-overs from a test run that died: profile folders whose owning process is gone. The browser
// recorded in the folder is stopped by its pid, and only if that pid is still running on this folder.
export function sweepStale() {
  let names = []; try { names = readdirSync(tmpdir()); } catch (e) { return 0; }
  let n = 0;
  for (const name of names) {
    const m = name.match(/^mcv2-(\d+)-/); if (!m || alive(+m[1])) continue;
    const dir = join(tmpdir(), name);
    try {
      const pid = +readFileSync(join(dir, "browser.pid"), "utf8");
      if (pid > 1 && alive(pid) && execFileSync("ps", ["-o", "command=", "-p", String(pid)], { encoding: "utf8" }).includes(dir)) process.kill(pid, "SIGKILL");
    } catch (e) { /* no pid file, or the browser is gone */ }
    removeDir(dir); n++;
  }
  return n;
}
process.on("exit", () => { for (const [pid, dir] of live) stop(pid, dir); });
for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, () => process.exit(130));

function findChrome() {
  if (process.env.CHROME_BIN) return process.env.CHROME_BIN;
  const root = join(homedir(), "Library/Caches/ms-playwright");
  if (existsSync(root)) for (const d of readdirSync(root).filter((n) => n.startsWith("chromium_headless_shell")).sort().reverse()) {
    for (const sub of readdirSync(join(root, d))) { const p = join(root, d, sub, "chrome-headless-shell"); if (existsSync(p)) return p; }
  }
  throw new Error("No headless Chromium found; set CHROME_BIN");
}

export async function launch({ width = 1280, height = 800, dpr = 1, mobile = false, touch = false, reducedMotion = false } = {}) {
  sweepStale();
  const dir = mkdtempSync(join(tmpdir(), PROFILE_PREFIX + process.pid + "-")), args = browserArgs(dir);
  assertHeadless(args);
  const proc = spawn(findChrome(), args, { stdio: ["ignore", "ignore", "pipe"] });
  live.set(proc.pid, dir); writeFileSync(join(dir, "browser.pid"), String(proc.pid));
  const wsUrl = await new Promise((ok, fail) => {
    let buf = ""; const t = setTimeout(() => fail(new Error("Chrome did not start: " + buf)), 15000);
    proc.stderr.on("data", (d) => { buf += d; const m = buf.match(/DevTools listening on (ws:\/\/\S+)/); if (m) { clearTimeout(t); ok(m[1]); } });
    proc.on("exit", () => { clearTimeout(t); fail(new Error("Chrome exited at start: " + buf)); });
  }).catch((e) => { stop(proc.pid, dir); throw e; });
  const ws = new WebSocket(wsUrl); await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = fail; });
  let id = 0; const waiting = new Map(), handlers = [];
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && waiting.has(m.id)) { const [ok, fail] = waiting.get(m.id); waiting.delete(m.id); m.error ? fail(new Error(m.error.message)) : ok(m.result); }
    else if (m.method) handlers.forEach((h) => h(m));
  };
  const raw = (method, params = {}, sessionId) => new Promise((ok, fail) => { waiting.set(++id, [ok, fail]); ws.send(JSON.stringify({ id, method, params, sessionId })); });
  const version = await raw("Browser.getVersion");   // the browser's own word for it: a visible Chrome does not say "Headless"
  if (!/headless/i.test(version.userAgent + " " + version.product)) { stop(proc.pid, dir); throw new Error("Refusing to drive a browser that is not headless (" + version.product + ")."); }
  const { targetId } = await raw("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await raw("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params) => raw(method, params, sessionId);
  const errors = [], frames = [];
  let onFrame = null;
  handlers.push((m) => {
    if (m.method === "Runtime.exceptionThrown") errors.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    if (m.method === "Runtime.consoleAPICalled" && ["error", "warning", "assert"].includes(m.params.type)) errors.push("console." + m.params.type + ": " + m.params.args.map((a) => a.value ?? a.description).join(" "));
    if (m.method === "Log.entryAdded" && m.params.entry.level === "error") errors.push("log: " + m.params.entry.text + " " + (m.params.entry.url || ""));
    if (m.method === "Page.screencastFrame") { send("Page.screencastFrameAck", { sessionId: m.params.sessionId }).catch(() => {}); if (onFrame) onFrame(m.params); }
  });
  await send("Page.enable"); await send("Runtime.enable"); await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: dpr, mobile });
  if (touch) await send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: reducedMotion ? "reduce" : "no-preference" }, ...(touch ? [{ name: "hover", value: "none" }] : [])] });
  const KEYS = { a: ["KeyA", 65], d: ["KeyD", 68], w: ["KeyW", 87], s: ["KeyS", 83], " ": ["Space", 32], ArrowLeft: ["ArrowLeft", 37], ArrowRight: ["ArrowRight", 39], ArrowUp: ["ArrowUp", 38], Escape: ["Escape", 27], Tab: ["Tab", 9], Enter: ["Enter", 13] };
  const key = (type, k) => { const [code, vk] = KEYS[k] || [k, 0]; return send("Input.dispatchKeyEvent", { type, key: k, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, text: type === "keyDown" && k.length === 1 ? k : undefined }); };
  const page = {
    errors, send,
    on: (h) => { handlers.push(h); },   // every protocol event, e.g. Fetch.requestPaused (tests/hosting.mjs)
    async goto(url, ready = "typeof probe === 'function' && !!layer") { await send("Page.navigate", { url }); await page.waitFor("document.readyState === 'complete' && " + ready); },
    async eval(expr) { const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true }); if (r.exceptionDetails) throw new Error("eval failed: " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text) + "\n" + expr.slice(0, 200)); return r.result.value; },
    async waitFor(expr, ms = 15000) { const t0 = Date.now(); for (;;) { try { if (await page.eval("!!(" + expr + ")")) return; } catch (e) { /* not ready */ } if (Date.now() - t0 > ms) throw new Error("timeout waiting for " + expr); await sleep(50); } },
    keyDown: (k) => key("keyDown", k), keyUp: (k) => key("keyUp", k),
    async tapKey(k, ms = 60) { await key("keyDown", k); await sleep(ms); await key("keyUp", k); },
    touch: (type, points) => send("Input.dispatchTouchEvent", { type, touchPoints: points.map((p, i) => ({ x: p[0], y: p[1], id: p[2] ?? i, radiusX: 4, radiusY: 4, force: 1 })) }),
    mouse: (type, x, y, extra = {}) => send("Input.dispatchMouseEvent", { type, x, y, button: type === "mouseMoved" ? "none" : "left", clickCount: type === "mouseMoved" ? 0 : 1, ...extra }),
    async click(x, y) { await page.mouse("mousePressed", x, y); await page.mouse("mouseReleased", x, y); },
    async shot(file, clip) { const { data } = await send("Page.captureScreenshot", { format: "png", ...(clip ? { clip: { ...clip, scale: clip.scale || 1 } } : {}) }); if (file) (await import("node:fs")).writeFileSync(file, Buffer.from(data, "base64")); return data; },
    async startCast(cb, opts = {}) { onFrame = cb; await send("Page.startScreencast", { format: "jpeg", quality: 85, everyNthFrame: 1, ...opts }); },
    async stopCast() { await send("Page.stopScreencast"); onFrame = null; },
    pid: proc.pid, profile: dir, product: version.product,
    async close() { try { ws.close(); } catch (e) { /* closed */ } try { process.kill(proc.pid, "SIGKILL"); } catch (e) { /* gone */ } await sleep(100); stop(proc.pid, dir); },
  };
  return page;
}
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
