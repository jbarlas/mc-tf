// ======================================================================
// "Use my Minecraft textures": the viewer picks their OWN game .jar or a
// resource-pack .zip. It is read here in the browser, only the block
// textures this page draws are taken, and they are kept in this browser
// (IndexedDB). Nothing is uploaded or sent anywhere.
//
// The file is untrusted input: sizes and counts are capped, only exact
// wanted paths are read, output is capped while inflating, and the bytes
// are only ever decoded as images.
// ======================================================================
const PACK = {
  maxFile: 768 * 1024 * 1024,     // the whole .jar/.zip
  maxDirectory: 24 * 1024 * 1024, // its table of contents
  maxEntries: 250000,
  maxTexture: 256 * 1024,         // one texture, packed or unpacked
  prefix: "assets/minecraft/textures/block/",
  aliases: { grass: ["short_grass", "grass"] },   // the tuft was renamed in newer versions
};
let userTextures = null;   // name -> ImageBitmap, when the viewer's own pack is in use
let userPackInfo = null;   // { source, count }

function packWanted() {
  const names = new Set();
  for (const m of Object.values(TEXTURE_MAP)) for (const n of m.files || [m.file]) names.add(n);
  const paths = new Map();   // path in the archive -> our name
  for (const n of names) for (const alias of PACK.aliases[n] || [n]) paths.set(PACK.prefix + alias + ".png", n);
  return paths;
}
const u16 = (v, o) => v.getUint16(o, true), u32 = (v, o) => v.getUint32(o, true);
async function view(blob, start, end) { return new DataView(await blob.slice(start, end).arrayBuffer()); }

// Minimal zip reader: finds the table of contents and returns the wanted entries only.
async function zipFind(file, wanted) {
  if (file.size > PACK.maxFile) throw new Error("That file is too big.");
  if (file.size < 22) throw new Error("That is not a .jar or .zip file.");
  const tailStart = Math.max(0, file.size - 65557), tail = await view(file, tailStart, file.size);
  let e = -1;
  for (let i = tail.byteLength - 22; i >= 0; i--) if (u32(tail, i) === 0x06054b50) { e = i; break; }
  if (e < 0) throw new Error("That is not a .jar or .zip file.");
  const count = u16(tail, e + 10), dirSize = u32(tail, e + 12), dirStart = u32(tail, e + 16);
  if (count === 0xffff || dirSize === 0xffffffff || dirStart === 0xffffffff) throw new Error("That archive is too large a format (zip64).");
  if (count > PACK.maxEntries || dirSize > PACK.maxDirectory || dirStart + dirSize > file.size) throw new Error("That archive does not look right.");
  const dir = await view(file, dirStart, dirStart + dirSize), dec = new TextDecoder("utf-8", { fatal: false }), found = [];
  let o = 0;
  for (let i = 0; i < count && o + 46 <= dir.byteLength; i++) {
    if (u32(dir, o) !== 0x02014b50) throw new Error("That archive does not look right.");
    const method = u16(dir, o + 10), packed = u32(dir, o + 20), size = u32(dir, o + 24), nameLen = u16(dir, o + 28), extra = u16(dir, o + 30), comment = u16(dir, o + 32), local = u32(dir, o + 42);
    if (nameLen >= PACK.prefix.length + 5 && nameLen < 120) {
      const name = dec.decode(new Uint8Array(dir.buffer, dir.byteOffset + o + 46, nameLen)), ours = wanted.get(name);
      if (ours && !found.some((f) => f.ours === ours && f.path !== name) && (method === 0 || method === 8) && packed <= PACK.maxTexture && size <= PACK.maxTexture && size > 0) found.push({ ours, path: name, method, packed, size, local });
    }
    o += 46 + nameLen + extra + comment;
  }
  return found;
}
async function zipRead(file, ent) {
  const head = await view(file, ent.local, ent.local + 30);
  if (head.byteLength < 30 || u32(head, 0) !== 0x04034b50) throw new Error("bad entry");
  const start = ent.local + 30 + u16(head, 26) + u16(head, 28), data = file.slice(start, start + ent.packed);
  if (ent.method === 0) return new Uint8Array(await data.arrayBuffer());
  const reader = data.stream().pipeThrough(new DecompressionStream("deflate-raw")).getReader(), chunks = [];
  let total = 0;
  for (;;) {   // stop as soon as the output passes what the entry promised: no zip bombs
    const { done, value } = await reader.read();
    if (done) break;
    total += value.length;
    if (total > ent.size || total > PACK.maxTexture) { reader.cancel().catch(() => {}); throw new Error("entry too large"); }
    chunks.push(value);
  }
  const out = new Uint8Array(total); let p = 0; for (const c of chunks) { out.set(c, p); p += c.length; }
  return out;
}
const PNG_SIG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
async function decodeTexture(bytes) {   // a 16 px wide PNG (taller = animation frames), or null
  if (bytes.length < 33 || PNG_SIG.some((b, i) => bytes[i] !== b)) return null;
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength), w = v.getUint32(16), h = v.getUint32(20);
  if (w !== TS || h < TS || h % TS || h > TS * 64) return null;
  try { const bmp = await createImageBitmap(new Blob([bytes], { type: "image/png" })); return bmp.width === TS && bmp.height === h ? bmp : null; } catch (e) { return null; }
}

// ---------------------------------------------------------------- storage on this device
function packDb() {
  return new Promise((ok, fail) => {
    const r = indexedDB.open("mc-own-textures", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("tex");
    r.onsuccess = () => ok(r.result); r.onerror = () => fail(r.error);
  });
}
async function packStore(mode, fn) {
  const db = await packDb();
  try { return await new Promise((ok, fail) => { const tx = db.transaction("tex", mode), out = fn(tx.objectStore("tex")); tx.oncomplete = () => ok(out && out.result); tx.onerror = tx.onabort = () => fail(tx.error); }); }
  finally { db.close(); }
}
async function loadSavedPack() {
  try {
    const saved = await packStore("readonly", (s) => s.get("pack"));
    if (!saved || !saved.files) return false;
    const tex = {};
    for (const [name, bytes] of Object.entries(saved.files)) { const bmp = await decodeTexture(new Uint8Array(bytes)); if (bmp) tex[name] = bmp; }
    if (!Object.keys(tex).length) return false;
    userTextures = tex; userPackInfo = { source: String(saved.source || "your file").slice(0, 60), count: Object.keys(tex).length };
    return true;
  } catch (e) { return false; }   // private mode, storage off: just use the built-in textures
}
async function useOwnTextures(file) {
  const found = await zipFind(file, packWanted()), files = {}, tex = {};
  for (const ent of found) {
    try { const bytes = await zipRead(file, ent), bmp = await decodeTexture(bytes); if (bmp && !tex[ent.ours]) { tex[ent.ours] = bmp; files[ent.ours] = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength); } } catch (e) { /* skip this one */ }
  }
  const count = Object.keys(tex).length;
  if (!count) throw new Error("No block textures found in that file.");
  userTextures = tex; userPackInfo = { source: String(file.name || "your file").slice(0, 60), count };
  try { await packStore("readwrite", (s) => s.put({ source: userPackInfo.source, files }, "pack")); } catch (e) { userPackInfo.unsaved = true; }
  await loadTexturePack();
  return userPackInfo;
}
async function resetOwnTextures() {
  userTextures = null; userPackInfo = null;
  try { await packStore("readwrite", (s) => s.delete("pack")); } catch (e) { /* nothing stored */ }
  buildTextures(); await loadTexturePack();
}
