// The browser helper never shows a window: it always passes --headless=new, refuses otherwise,
// uses its own throwaway profile and cleans up by process id.      node tests/headless.mjs
import { launch, browserArgs, assertHeadless, sweepStale } from "./cdp.mjs";
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, mkdirSync, writeFileSync, readFileSync, chmodSync, rmSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const throws = (f) => { try { f(); return false; } catch (e) { return /Refusing/.test(e.message); } };
const mine = () => readdirSync(tmpdir()).filter((n) => n.startsWith("mcv2-" + process.pid + "-"));

if (process.argv[2] === "child") {   // used below: start a browser through whatever CHROME_BIN is, report, exit
  try { const p = await launch(); console.log("STARTED " + p.product); await p.close(); } catch (e) { console.log("ERROR " + e.message.split("\n")[0]); }
  console.log("LEFT " + mine().length); process.exit(0);
}

const good = browserArgs(join(tmpdir(), "mcv2-1-x"));
ok("the flags always include --headless=new", good[0] === "--headless=new" && !throws(() => assertHeadless(good)));
ok("refuses without --headless=new", throws(() => assertHeadless(good.filter((a) => a !== "--headless=new"))) && throws(() => assertHeadless(good.map((a) => a === "--headless=new" ? "--headless" : a))));
ok("refuses flags that show a window", ["--no-headless", "--headless=false", "--start-maximized", "--kiosk", "--app=http://x"].every((f) => throws(() => assertHeadless([...good, f]))));
ok("refuses a profile that is not its own throwaway folder", throws(() => assertHeadless(good.map((a) => a.startsWith("--user-data-dir=") ? "--user-data-dir=/somewhere/else" : a))) && throws(() => assertHeadless(good.filter((a) => !a.startsWith("--user-data-dir=")))));

const p = await launch();
const cmd = execFileSync("ps", ["-o", "command=", "-p", String(p.pid)], { encoding: "utf8" });
ok("the running browser was started with --headless=new and its own profile", cmd.includes("--headless=new") && cmd.includes("--user-data-dir=" + p.profile) && p.profile.includes("mcv2-" + process.pid + "-"), p.product);
ok("the browser says it is headless", /headless/i.test(await p.eval("navigator.userAgent")));
const { pid, profile } = p; await p.close();
let gone = false; try { process.kill(pid, 0); } catch (e) { gone = true; }
ok("close() stops that browser by its pid and removes its profile", gone && !existsSync(profile) && mine().length === 0);

// CHROME_BIN can point at anything, a full Chrome included. A stand-in that only writes down its flags:
const box = mkdtempSync(join(tmpdir(), "mcv2-test-")), fake = join(box, "fake-chrome"), seen = join(box, "args");
writeFileSync(fake, `#!/bin/sh\nprintf '%s\\n' "$@" > "${seen}"\nexit 0\n`); chmodSync(fake, 0o755);
const run = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "child"], { env: { ...process.env, CHROME_BIN: fake }, encoding: "utf8" });
const args = existsSync(seen) ? readFileSync(seen, "utf8").split("\n") : [];
ok("whatever CHROME_BIN points at is given --headless=new", args.includes("--headless=new"), args[0]);
ok("...and a browser that does not come up is an error, with nothing left behind", /ERROR Chrome exited at start/.test(run.stdout) && /LEFT 0/.test(run.stdout), run.stdout.trim().replace(/\n/g, " / "));
// One that answers like a visible Chrome (speaks the protocol, but is not headless) is refused and stopped.
const notHeadless = join(box, "visible.mjs");
writeFileSync(notHeadless, `#!${process.execPath}
import { createServer } from "node:http"; import { createHash } from "node:crypto";
const s = createServer(); s.on("upgrade", (req, sock) => {
  sock.write("HTTP/1.1 101 Switching Protocols\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Accept: " + createHash("sha1").update(req.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64") + "\\r\\n\\r\\n");
  sock.on("data", (d) => { const n = d[1] & 127, o = n === 126 ? 4 : 2, mask = d.subarray(o, o + 4), body = Buffer.from(d.subarray(o + 4)).map((b, i) => b ^ mask[i % 4]);
    let id = 0; try { id = JSON.parse(body.toString()).id; } catch (e) { return; }
    const out = Buffer.from(JSON.stringify({ id, result: { product: "Chrome/999.0", userAgent: "Mozilla/5.0 Chrome/999.0 Safari/537.36" } }));
    sock.write(Buffer.concat([Buffer.from([0x81, out.length]), out])); });
});
s.listen(0, "127.0.0.1", () => process.stderr.write("DevTools listening on ws://127.0.0.1:" + s.address().port + "/devtools/browser/x\\n"));
`); chmodSync(notHeadless, 0o755);
const run2 = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "child"], { env: { ...process.env, CHROME_BIN: notHeadless }, encoding: "utf8", timeout: 30000 });
ok("a browser that does not report itself headless is refused, stopped, and its profile removed", /ERROR Refusing to drive a browser that is not headless/.test(run2.stdout) && /LEFT 0/.test(run2.stdout), run2.stdout.trim().replace(/\n/g, " / ") + run2.stderr.slice(0, 200));

// A run that died: its profile folder is swept by the next run (the owning pid 999999 is not running).
const stale = join(tmpdir(), "mcv2-999999-stale"); mkdirSync(stale, { recursive: true }); writeFileSync(join(stale, "browser.pid"), String(process.pid));   // a live pid that is NOT running on that folder
const swept = sweepStale();
ok("left-over profiles of dead runs are swept, and a pid that is not that browser is left alone", swept >= 1 && !existsSync(stale));
rmSync(box, { recursive: true, force: true });
process.exit(failed ? 1 : 0);
