// The backup-address tooltip under the fixed name (title sign), with a real mouse and real keys.
//   LIVE_FIXED_NAME=1 python3 live_server.py 8813 &   then   node tests/tooltip.mjs     exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const URL = "http://127.0.0.1:" + (process.env.LIVE_PORT || 8813) + "/#k=friend-token";
const TIP = "#plaque .ipfb-tip";

const p = await launch({ width: 1280, height: 800 });
try {
  await p.send("Emulation.setFocusEmulationEnabled", { enabled: true });   // focus events as in a focused window
  await p.goto(URL, "typeof st !== 'undefined' && !!st && !!document.querySelector('#plaque .ipfbText').textContent");
  const visible = () => p.eval(`getComputedStyle(document.querySelector("${TIP}")).visibility === "visible"`);
  const centre = (sel) => p.eval(`(() => { const b = document.querySelector("${sel}").getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()`);
  const [ix, iy] = await centre("#plaque .ipfbText"), away = [20, 20];
  const hover = async (x, y) => { await p.mouse("mouseMoved", x, y); await sleep(120); };
  const focusIp = async () => { await p.eval(`document.querySelector("#plaque .ipfbText").focus(), 0`); await sleep(120); };
  const blurAll = async () => { await p.eval("document.activeElement && document.activeElement.blur(), 0"); await sleep(120); };

  ok("hidden at first", !(await visible()));
  await hover(ix, iy);
  ok("the first hover after page load shows it", await visible());
  await hover(...away);
  // The row was empty (name not confirmed yet), then the IP appears: hover and focus must still work.
  await p.eval("(() => { const a = { ...st }; st = { ...a, address: a.ip_address }; render(); st = a; render(); })(), 0");
  await hover(ix, iy);
  ok("the first hover after the IP row was empty shows it", await visible());
  await hover(...away);
  await p.eval("(() => { const a = { ...st }; st = { ...a, address: a.ip_address }; render(); st = a; render(); })(), 0");
  await focusIp();
  ok("the first focus after the IP row was empty shows it", await visible());
  await blurAll();
  await hover(...away);
  ok("hidden again when the pointer leaves", !(await visible()));
  await focusIp();
  ok("the first keyboard focus shows it", await visible());
  await p.tapKey("Escape");
  ok("Escape hides it while the IP is still focused", !(await visible()));
  await hover(ix, iy);
  ok("...and it stays hidden on hover until focus leaves", !(await visible()));
  await hover(...away); await blurAll();
  await hover(ix, iy);
  ok("after leaving, hover shows it again", await visible());
  await hover(...away);
  await p.tapKey("Escape");   // nothing showing: an unrelated Escape
  await hover(ix, iy);
  ok("an unrelated Escape doesn't suppress the next hover", await visible());
  await hover(...away);
  await p.click(...away);     // a tap elsewhere
  await hover(ix, iy);
  ok("a tap elsewhere doesn't suppress the next hover", await visible());
  await hover(...away);
  const [bx, by] = await centre("#plaque .infobtn");
  await p.click(bx, by); await hover(...away);
  ok("(i) opens it for touch screens, and it stays open", await visible());
  await p.click(...away);
  ok("a tap elsewhere closes it", !(await visible()));
  ok("no page errors", !p.errors.filter((e) => !/404 \(Not Found\)|api\/skin/.test(e)).length, p.errors.join(" | "));
} finally { await p.close(); }
process.exit(failed ? 1 : 0);
