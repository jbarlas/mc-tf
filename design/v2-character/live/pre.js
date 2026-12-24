// ---------------------------------------------------------------- live page: what the scene needs from the page
// app.js owns S (location, time, weather, motion) and KEY (the link's key); both are read here, never redefined.
const LIVE_TEXTURE_BASE = "/static/textures/";
// The live page has all block textures in one image (scene.js: SHEET_SRC, SHEET_TILES, SHEET_COLS,
// WATER_FRAMES; packed by scripts/make-texture-sheet.py). One request, shared with the first scene,
// instead of one per texture. Each tile is handed on as its own small canvas, in the shape the
// loader expects from a file: 16x16, or for the water a strip of frames top to bottom.
let liveSheet = null;
function liveTile(name) {
  liveSheet = liveSheet || new Promise((ok, fail) => { const im = new Image(); im.onload = () => ok(im); im.onerror = fail; im.src = SHEET_SRC; });
  return liveSheet.then((im) => {
    const waterRow = Math.ceil(SHEET_TILES.length / SHEET_COLS), i = SHEET_TILES.indexOf(name), water = name === "water_still";
    if (im.width !== SHEET_COLS * 16 || im.height !== (waterRow + 1) * 16 || (i < 0 && !water)) throw new Error("not in the sheet: " + name);
    const c = document.createElement("canvas"); c.width = 16; c.height = water ? WATER_FRAMES * 16 : 16;
    const g = c.getContext("2d"); g.imageSmoothingEnabled = false;
    if (water) for (let f = 0; f < WATER_FRAMES; f++) g.drawImage(im, f * 16, waterRow * 16, 16, 16, 0, f * 16, 16, 16);
    else g.drawImage(im, (i % SHEET_COLS) * 16, Math.floor(i / SHEET_COLS) * 16, 16, 16, 0, 0, 16, 16);
    return c;
  });
}
let characterOn = false, myName = "";
function sceneActive() { return characterOn; }
function meName() { return myName; }
function apiHeaders() { return { "X-Key": KEY }; }
function onSkinLoaded(key) {   // the skin arrived: swap it in with a little puff
  if (myName.toLowerCase() !== key || !characterOn) return;
  puff(player.x, player.y - 16, 10, "rgba(255,255,255,.9)", { arc: 6.28, speed: 24, g: 0, life: 0.4 });
  if (!animating()) paint(0);
}
