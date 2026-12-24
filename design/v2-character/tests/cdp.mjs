// A tiny headless-Chrome driver over the DevTools protocol. No dependencies: Node's built-in
// WebSocket plus a Chromium headless shell that is already on the machine (never a visible window).
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, existsSync, readdirSync } from "node:fs";
import { tmpdir, homedir } from "node:os";
import { join } from "node:path";

function findChrome() {
  if (process.env.CHROME_BIN) return process.env.CHROME_BIN;
  const root = join(homedir(), "Library/Caches/ms-playwright");
  if (existsSync(root)) for (const d of readdirSync(root).filter((n) => n.startsWith("chromium_headless_shell")).sort().reverse()) {
    for (const sub of readdirSync(join(root, d))) { const p = join(root, d, sub, "chrome-headless-shell"); if (existsSync(p)) return p; }
  }
  throw new Error("No headless Chromium found; set CHROME_BIN");
}

export async function launch({ width = 1280, height = 800, dpr = 1, mobile = false, touch = false, reducedMotion = false } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "mcv2-"));
  const proc = spawn(findChrome(), ["--remote-debugging-port=0", "--user-data-dir=" + dir, "--no-first-run", "--hide-scrollbars", "--mute-audio",
    "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  const wsUrl = await new Promise((ok, fail) => {
    let buf = ""; const t = setTimeout(() => fail(new Error("Chrome did not start: " + buf)), 15000);
    proc.stderr.on("data", (d) => { buf += d; const m = buf.match(/DevTools listening on (ws:\/\/\S+)/); if (m) { clearTimeout(t); ok(m[1]); } });
  });
  const ws = new WebSocket(wsUrl); await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = fail; });
  let id = 0; const waiting = new Map(), handlers = [];
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && waiting.has(m.id)) { const [ok, fail] = waiting.get(m.id); waiting.delete(m.id); m.error ? fail(new Error(m.error.message)) : ok(m.result); }
    else if (m.method) handlers.forEach((h) => h(m));
  };
  const raw = (method, params = {}, sessionId) => new Promise((ok, fail) => { waiting.set(++id, [ok, fail]); ws.send(JSON.stringify({ id, method, params, sessionId })); });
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
    async close() { try { ws.close(); } catch (e) { /* closed */ } proc.kill("SIGKILL"); await sleep(100); try { rmSync(dir, { recursive: true, force: true }); } catch (e) { /* busy */ } },
  };
  return page;
}
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
