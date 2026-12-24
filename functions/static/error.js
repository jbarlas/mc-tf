"use strict";
// The error pages' only script (main.py error_page). The picture on them is the beagle; if this
// browser chose another dog in the page's Scene settings, show that one instead. Without this
// script, without a saved choice, or with a value that isn't one of the dogs the page listed,
// the beagle stays. Nothing is sent anywhere and nothing is written.
(() => {
  const img = document.querySelector("img.dog[data-dogs]");
  if (!img) return;
  let breed = "";
  try {
    const saved = JSON.parse(localStorage.getItem("mc-scene") || "null");   // where app.js keeps the Scene settings
    if (saved && typeof saved.breed === "string") breed = saved.breed;
  } catch (e) { return; }   // no storage, or not JSON
  if (!/^[a-z]{1,24}$/.test(breed) || breed === "beagle") return;
  // data-dogs: "name=version name=version ...", every picture the server has (functions/static/dogs).
  const known = new Map(img.getAttribute("data-dogs").split(" ").map((pair) => pair.split("=")));
  const version = known.get(breed);
  if (typeof version !== "string" || !/^[0-9a-f]{10}$/.test(version)) return;
  img.src = "/static/dogs/" + breed + ".png?v=" + version;
})();
