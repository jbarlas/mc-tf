// ---------------------------------------------------------------- live page: what the scene needs from the page
// app.js owns S (location, time, weather, motion) and KEY (the link's key); both are read here, never redefined.
const LIVE_TEXTURE_BASE = "/static/textures/";
let characterOn = false, myName = "";
function sceneActive() { return characterOn; }
function meName() { return myName; }
function apiHeaders() { return { "X-Key": KEY }; }
function onSkinLoaded(key) {   // the skin arrived: swap it in with a little puff
  if (myName.toLowerCase() !== key || !characterOn) return;
  puff(player.x, player.y - 16, 10, "rgba(255,255,255,.9)", { arc: 6.28, speed: 24, g: 0, life: 0.4 });
  if (!animating()) paint(0);
}
