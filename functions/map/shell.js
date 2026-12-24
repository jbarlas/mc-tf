"use strict";
// Loaded before BlueMap's web app. This map is a snapshot drawn after each
// session: there are no live players or markers to follow. BlueMap would still
// open a server-sent-events stream for them and, when that fails, fall back to
// asking the server every few seconds for as long as the tab stays open. A
// stand-in that never connects (and never reports an error) keeps the viewer
// quiet: after loading, it only fetches tiles as you move around.
window.EventSource = class {
  constructor() { this.readyState = 0; }
  addEventListener() {}
  removeEventListener() {}
  close() { this.readyState = 2; }
};

// Two things of our own on top of the viewer (styled in shell.css):
//  - a way back to the start page;
//  - a hint while free-flight mode holds the mouse (BlueMap locks the pointer
//    and goes full screen there, and says nothing about how to leave).
document.addEventListener("DOMContentLoaded", () => {
  const back = document.createElement("button");
  back.type = "button";
  back.id = "mc-back";
  back.textContent = "\u2190 Back to start page";
  back.addEventListener("click", () => {
    // Opened by the start page in this same tab (it leaves a note of where it
    // was in the tab's history): go back there, key and all.
    let from = 0;
    try { from = parseInt(sessionStorage.getItem("mc-map-from") || "", 10) || 0; } catch (e) { /* private mode */ }
    if (from > 0 && history.length > from) { history.go(from - history.length); return; }
    // Opened in its own tab: the start page is still open in the other one.
    window.close();
    // A tab the browser won't let us close (the address was typed, say).
    setTimeout(() => { back.textContent = "Close this tab to go back"; }, 300);
  });
  document.body.appendChild(back);

  const hint = document.createElement("div");
  hint.id = "mc-esc";
  hint.setAttribute("role", "status");
  hint.textContent = "Press Esc to release the mouse";
  hint.hidden = true;
  document.body.appendChild(hint);
  const held = () => { hint.hidden = !document.pointerLockElement; };
  document.addEventListener("pointerlockchange", held);
  document.addEventListener("fullscreenchange", held);
});
