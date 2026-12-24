// ---------------------------------------------------------------- live page: switching the character on and off
// With the character on, this scene draws on canvas#scene and the page's first scene (scene.js) stays still and
// hidden; with it off, that scene runs exactly as before. The choice and the name are kept in this browser only.
const NAME_OK = /^[A-Za-z0-9_]{3,16}$/, el = (id) => document.getElementById(id);
const first = { restartLoop: window.restartLoop, applyScene: window.applyScene };   // scene.js's own
let builtOnce = false;
function storedChoice() { try { const v = localStorage.getItem("mc-character"); return v === "on" || v === "off" ? v : null; } catch (e) { return null; } }
function setCharacter(on) {
  characterOn = on; S.character = on ? "on" : "off";
  document.body.classList.toggle("character", on);
  if (on) {
    if (!builtOnce) {
      builtOnce = true; buildTextures();
      // app.js keeps the page hidden until these are done (at most its BOOT_MAX), so the built-in textures never flash.
      (window.bootWaits = window.bootWaits || []).push(loadTexturePack().catch(() => {}));
      if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (characterOn && !animating()) paint(0); }); }
    buildWorld(S.loc, S.weather === "snow"); resizeCanvas(); applyScene(); partsFor(myName);
    first.restartLoop();                       // scene.js sees body.character and stops
  } else { cancelAnimationFrame(raf); raf = 0; input.keys.clear(); input.sneak = false; first.applyScene(); }
  el("meGrp").classList.toggle("hide", !on); el("playHint").classList.toggle("hide", !on);
}
// app.js calls these two when a setting changes or the loading screen opens; route them to whichever scene is showing.
window.restartLoop = function () { first.restartLoop(); if (characterOn) restartLoop(); };
window.applyScene = function (rebuildOnly) {
  if (S.character !== (characterOn ? "on" : "off")) {   // the CHARACTER buttons in Scene settings
    try { localStorage.setItem("mc-character", S.character); } catch (e) { /* private mode */ }
    setCharacter(S.character === "on"); return;
  }
  if (characterOn) applyScene(); else first.applyScene(rebuildOnly);
};
// Your character: type your username once. The page asks the server only about that one name.
let meAsked = 0;
function meResult(name, found) {
  return found ? "Found " + name + "'s skin. Press DONE to see it."
    : "No skin found for " + name + ", so you're still the explorer. Check the spelling (an account that never changed its skin stays the explorer too).";
}
el("meForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const n = el("meName").value.trim();
  if (n && !NAME_OK.test(n)) { el("meNote").textContent = "Usernames are 3-16 letters, digits or _."; return; }
  myName = n;
  try { if (n) localStorage.setItem("mc-me", n); else localStorage.removeItem("mc-me"); } catch (err) { /* private mode */ }
  partsFor(n); wake();
  if (!animating()) paint(0);
  // Say which it was once the lookup has answered: a typo and a right name must not look the same.
  const asked = ++meAsked, entry = skinCache.get(n.toLowerCase());
  if (!n) { el("meNote").textContent = "Cleared. You're the explorer."; return; }
  el("meNote").textContent = "Looking for " + n + "'s skin...";
  Promise.resolve(entry && entry.done).then(() => { if (asked === meAsked) el("meNote").textContent = meResult(n, !!(entry && entry.parts)); });
});
try { const me = localStorage.getItem("mc-me") || ""; if (NAME_OK.test(me)) myName = me; } catch (e) { /* private mode */ }
el("meName").value = myName;
el("charGrp").classList.remove("hide");   // the switch only shows once this script is running
// On unless this browser chose otherwise; with the device's reduce-motion setting, off unless chosen.
const choice = storedChoice();
setCharacter(choice ? choice === "on" : !reduceMQ.matches);
if (typeof syncScene === "function") syncScene();
// For the browser tests (read-only views of the scene's state, and a manual step).
window.Character = { probe, isOn: () => characterOn, name: () => myName, hasSkin: () => partsFor(myName) !== explorerParts,
  test: { player, dog, cam, input, advance, surfaceRow, placeDog, snapCamera, wake, hearts: () => hearts.length, draws: () => { const n = draws; draws = 0; return n; } } };
