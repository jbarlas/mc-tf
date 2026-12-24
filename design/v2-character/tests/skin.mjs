// "Type your name once, get your skin, and it is remembered": the whole path in headless Chrome.
// The page talks to dev_server.py, which runs the real handler (functions/skin.py) against upstream
// answers in Mojang's real format (made-up values and made-up skins; nothing leaves this machine).
//   node tests/skin.mjs [screenshot-dir]      (needs dev_server.py running)   exit code 1 on failure
import { launch, sleep } from "./cdp.mjs";
import { join } from "node:path";
let failed = 0; const ok = (name, pass, detail = "") => { if (!pass) failed++; console.log((pass ? "PASS " : "FAIL ") + name + (detail ? "  [" + detail + "]" : "")); };
const URL = "http://127.0.0.1:8765/?closed=1&loc=meadow&tod=day";
const p = await launch({ width: 1280, height: 800 });
const asked = () => p.eval("fetch('/__asked').then((r) => r.json())");
const type = (name) => p.eval(`(() => { document.getElementById("sceneBtn").click(); document.getElementById("meName").value = ${JSON.stringify(name)}; document.getElementById("meForm").requestSubmit(); return document.getElementById("meNote").textContent; })()`);
// pixels of Lefty_Lou's blue left side, drawn where the character stands (the explorer has none)
const blue = () => p.eval(`(() => { const x0 = Math.round((player.x - cam.x - 12) * K), y0 = Math.round((player.y - 36 - VT) * K), d = sc.getImageData(x0, y0, 24 * K, 38 * K).data; let n = 0;
  for (let i = 0; i < d.length; i += 4) if (d[i] > 35 && d[i] < 70 && d[i + 1] > 70 && d[i + 1] < 105 && d[i + 2] > 170 && d[i + 2] < 225) n++; return n / (K * K); })()`);
const faceLeft = async () => { await p.tapKey("a", 250); await sleep(500); };

await p.goto(URL); await sleep(400);
const n0 = (await asked()).length;
ok("first visit: no name, no skin request, the explorer", (await p.eval("meName()")) === "" && (await p.eval("localStorage.getItem('mc-me')")) === null && (await p.eval("skinCache.size")) === 0);
await faceLeft(); const before = await blue();
const note = await type("Lefty_Lou");
await p.waitFor("skinCache.get('lefty_lou') && skinCache.get('lefty_lou').parts");
ok("typing a name saves it in this browser", (await p.eval("localStorage.getItem('mc-me')")) === "Lefty_Lou");
ok("one request, for that name only", JSON.stringify((await asked()).slice(n0)) === '["lefty_lou"]', JSON.stringify((await asked()).slice(n0)));
ok("the skin arrives as a 64x64 picture and is used", await p.eval("partsFor(meName()) !== explorerParts && partsFor(meName()).skin.width === 64"));

await p.goto(URL); await p.waitFor("skinCache.get('lefty_lou') && skinCache.get('lefty_lou').parts");   // a later visit: nothing typed
ok("a later visit remembers the name and loads the skin again", (await p.eval("S.me")) === "Lefty_Lou" && (await p.eval("meName()")) === "Lefty_Lou");
await faceLeft(); const after = await blue(); if (process.argv[2]) await p.shot(join(process.argv[2], "own-skin.png"));
ok("the character on screen is drawn from that skin", before === 0 && after > 40, `blue texels before ${before}, after ${Math.round(after)}`);
ok("the settings field shows the saved name", (await p.eval("(document.getElementById('sceneBtn').click(), document.getElementById('meName').value)")) === "Lefty_Lou");

const n1 = (await asked()).length, note2 = await type("Stranger_99"); await sleep(1200);
ok("a name with no skin to show stays the explorer, with the same message", (await p.eval("skinCache.get('stranger_99').parts")) === null && (await p.eval("partsFor(meName()) === explorerParts")) && note2 === note, note2);
ok("that asked about the new name only", JSON.stringify((await asked()).slice(n1)) === '["stranger_99"]');
const n2 = (await asked()).length, bad = await type("no"); await sleep(300);
ok("an impossible name is refused in the page, nothing is sent or saved", /3-16/.test(bad) && (await asked()).length === n2 && (await p.eval("localStorage.getItem('mc-me')")) === "Stranger_99", bad);
await type("RetroRita"); await p.waitFor("skinCache.get('retrorita') && skinCache.get('retrorita').parts");
await p.goto(URL + "&who=owner"); await p.waitFor("skinCache.get('retrorita') && skinCache.get('retrorita').parts");
ok("a typed name also wins in the owner's view", (await p.eval("meName()")) === "RetroRita");
await type(""); await sleep(200);
ok("clearing the name forgets it", (await p.eval("localStorage.getItem('mc-me')")) === null && (await p.eval("S.me")) === "");
const errs = p.errors.filter((e) => !/api\/skin|404 \(Not Found\)/.test(e));
ok("no console errors", !errs.length, errs.join(" | "));
await p.close();
process.exit(failed ? 1 : 0);
