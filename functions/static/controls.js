"use strict";
// Themed form controls. The browser's own <select> menu can't be styled (it
// opens as the operating system's menu), so themeSelect() puts a listbox in
// the page's style in front of it. The real <select> stays in the page as the
// one source of truth: code keeps reading and setting select.value and
// select.disabled, forms reset it, and the themed control follows.
//
// Accessibility follows the "select-only combobox" pattern: role=combobox on
// the closed control, role=listbox/option on the list, aria-activedescendant
// for the highlighted option. Keys: Up/Down, Home/End, Enter or Space to
// choose, Esc to close without choosing, Tab to choose and move on, and
// typing letters jumps to a matching option. All text is set with textContent.
//
// To use it on a page: link controls.css, load this file, and call
// themeControls(root) once the selects are in the page (themeSelect(select) for
// one added later). A select is named by the <label> that wraps it (its <span>),
// a <label for>, or its own aria-label. data-size="sm" makes a small one.

let themedSeq = 0;
let openSelect = null;   // at most one list is open at a time

// ---- pure helpers (tested in tests/test_static.py) ---------------------------
// The option to move to for a key, or -1 if the key isn't a movement key.
function selectKeyTarget(key, active, count) {
  if (count < 1) return -1;
  if (key === "ArrowDown") return Math.min(count - 1, active + 1);
  if (key === "ArrowUp") return Math.max(0, active - 1);
  if (key === "Home" || key === "PageUp") return 0;
  if (key === "End" || key === "PageDown") return count - 1;
  return -1;
}
// Type-ahead: the first option after `active` whose label starts with what was
// typed (wrapping around). Repeating one letter cycles through its matches.
function typeAheadIndex(labels, typed, active) {
  const n = labels.length, q = typed.toLowerCase();
  if (!n || !q) return -1;
  const same = q.split("").every((c) => c === q[0]);
  const from = same || q.length === 1 ? active + 1 : active;
  for (const needle of same && q.length > 1 ? [q[0]] : [q]) {
    for (let i = 0; i < n; i++) {
      const k = (((from + i) % n) + n) % n;   // active may be -1 (nothing selected)
      if (labels[k].toLowerCase().startsWith(needle)) return k;
    }
  }
  return -1;
}

// Where the open list goes: under the box, or above it when it doesn't fit below and there
// is more room above; never past an edge of the screen, and no taller than the room it has
// (it scrolls). box: the closed control's rectangle; w, h: the list's natural size.
function selectPlace(box, w, h, vw, vh, cap) {
  const gap = 2, edge = 8, least = 88;
  const want = Math.min(h, cap || 220);
  const below = vh - box.bottom - gap - edge, above = box.top - gap - edge;
  const up = below < want && above > below;
  const height = Math.max(Math.min(want, up ? above : below), Math.min(want, least));
  const top = up ? Math.max(edge, box.top - gap - height) : Math.min(box.bottom + gap, Math.max(edge, vh - edge - height));
  const left = Math.max(edge, Math.min(box.left, vw - edge - w));
  return { left: Math.round(left), top: Math.round(top), height: Math.round(height), up };
}

// ---- the themed select ---------------------------------------------------------
function themeSelect(select) {
  if (select.dataset.themed || select.multiple) return null;
  select.dataset.themed = "1";
  const id = "ts" + (++themedSeq);
  const wrap = document.createElement("div"); wrap.className = select.dataset.size === "sm" ? "tsel sm" : "tsel";
  const combo = document.createElement("div"); combo.className = "tsel-box"; combo.id = id;
  combo.setAttribute("role", "combobox"); combo.setAttribute("aria-haspopup", "listbox");
  combo.setAttribute("aria-expanded", "false"); combo.setAttribute("aria-controls", id + "-list");
  const value = document.createElement("span"); value.className = "tsel-value";
  const chev = document.createElement("span"); chev.className = "tsel-chev"; chev.setAttribute("aria-hidden", "true");
  combo.append(value, chev);
  const list = document.createElement("ul"); list.className = "tsel-list"; list.id = id + "-list";
  list.setAttribute("role", "listbox"); list.hidden = true; list.tabIndex = -1;
  wrap.append(combo, list);

  // Name it from the field's label text (the <span> in a wrapping <label>) or the select's own aria-label.
  const label = select.closest("label") || (select.labels && select.labels[0]) || null;
  const text = label && (label.querySelector("span") || (label.contains(select) ? null : label));
  if (text) { if (!text.id) text.id = id + "-label"; combo.setAttribute("aria-labelledby", text.id); list.setAttribute("aria-labelledby", text.id); }
  else if (select.getAttribute("aria-label")) { combo.setAttribute("aria-label", select.getAttribute("aria-label")); list.setAttribute("aria-label", select.getAttribute("aria-label")); }

  let options = [], active = -1, typed = "", typedAt = 0;
  const isOpen = () => !list.hidden;
  const off = () => select.disabled || !!select.closest("fieldset:disabled");

  function build() {
    list.textContent = "";
    options = Array.from(select.options).map((o, i) => {
      const li = document.createElement("li"); li.className = "tsel-opt"; li.id = id + "-o" + i;
      li.setAttribute("role", "option"); li.textContent = o.textContent;
      if (o.disabled) li.setAttribute("aria-disabled", "true");
      li.addEventListener("mousemove", () => setActive(i));
      li.addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); if (!o.disabled) { choose(i); close(true); } });
      list.appendChild(li); return li;
    });
    sync();
  }
  function sync() {
    const i = select.selectedIndex, o = select.options[i];
    value.textContent = o ? o.textContent : "";
    options.forEach((li, k) => li.setAttribute("aria-selected", k === i ? "true" : "false"));
    const disabled = off();
    wrap.classList.toggle("off", disabled);
    combo.tabIndex = disabled ? -1 : 0;
    if (disabled) combo.setAttribute("aria-disabled", "true"); else combo.removeAttribute("aria-disabled");
    if (disabled && isOpen()) close(false);
  }
  function setActive(i) {
    if (i < 0 || i >= options.length) return;
    active = i;
    options.forEach((li, k) => li.classList.toggle("on", k === i));
    combo.setAttribute("aria-activedescendant", options[i].id);
    if (isOpen()) {   // keep it in view by scrolling the list alone (never the page behind it)
      const li = options[i], top = li.offsetTop - 4, bottom = li.offsetTop + li.offsetHeight + 4;
      if (top < list.scrollTop) list.scrollTop = top;
      else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
    }
  }
  // Put the open list on the screen (selectPlace). It is position: fixed, so a scrolling
  // panel doesn't clip it; these are CSSOM writes, which the page's CSP allows.
  function place() {
    const r = combo.getBoundingClientRect(), s = list.style;
    if (r.bottom < 0 || r.top > window.innerHeight) return close(false);   // its box was scrolled off the screen
    s.maxHeight = ""; s.minWidth = Math.round(r.width) + "px"; s.left = "0px"; s.top = "0px";
    const cap = parseFloat(getComputedStyle(list).maxHeight) || 220;
    const p = selectPlace(r, list.offsetWidth, list.scrollHeight, document.documentElement.clientWidth, window.innerHeight, cap);
    s.left = p.left + "px"; s.top = p.top + "px"; s.maxHeight = p.height + "px";
    wrap.classList.toggle("up", p.up);
    // Inside something transformed, "fixed" is measured from that thing, not the screen: correct by what's seen.
    const seen = list.getBoundingClientRect(), dx = p.left - seen.left, dy = p.top - seen.top;
    if (Math.abs(dx) > 0.5) s.left = (p.left + dx) + "px";
    if (Math.abs(dy) > 0.5) s.top = (p.top + dy) + "px";
  }
  const follow = (e) => { if (e.target !== list) place(); };
  function choose(i) {
    const o = select.options[i];
    if (!o || o.disabled) return;
    if (select.selectedIndex !== i) {
      select.selectedIndex = i; sync();
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  function open(at) {
    if (off() || isOpen()) return;
    if (openSelect) openSelect(false);
    openSelect = close;
    list.hidden = false; wrap.classList.add("open"); combo.setAttribute("aria-expanded", "true");
    place();
    window.addEventListener("resize", follow); window.addEventListener("scroll", follow, true);
    setActive(at === undefined ? Math.max(0, select.selectedIndex) : at);
  }
  function close(refocus) {
    if (!isOpen()) return;
    list.hidden = true; wrap.classList.remove("open", "up"); combo.setAttribute("aria-expanded", "false");
    window.removeEventListener("resize", follow); window.removeEventListener("scroll", follow, true);
    combo.removeAttribute("aria-activedescendant");
    options.forEach((li) => li.classList.remove("on"));
    if (openSelect === close) openSelect = null;
    if (refocus) combo.focus({ preventScroll: true });
  }

  combo.addEventListener("click", (e) => { e.preventDefault(); if (isOpen()) close(true); else { combo.focus({ preventScroll: true }); open(); } });
  combo.addEventListener("keydown", (e) => {
    if (off() || e.ctrlKey || e.metaKey || e.altKey && e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const count = options.length, was = isOpen();
    if (e.key === "Escape") { if (was) { e.preventDefault(); e.stopPropagation(); close(true); } return; }   // only closes the list, not the screen behind it
    if (e.key === "Tab") { if (was) { choose(active); close(false); } return; }
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      if (e.key === " " && typed && Date.now() - typedAt < 600) return;
      if (was) { choose(active); close(true); } else open();
      return;
    }
    const move = selectKeyTarget(e.key, was ? active : Math.max(0, select.selectedIndex), count);
    if (move >= 0) {
      e.preventDefault();
      if (!was) open(e.key === "Home" || e.key === "End" ? move : undefined); else setActive(move);
      return;
    }
    if (e.key.length === 1 && e.key !== " ") {
      const now = Date.now();
      typed = now - typedAt < 600 ? typed + e.key : e.key; typedAt = now;
      const labels = Array.from(select.options).map((o) => o.textContent.trim());
      const hit = typeAheadIndex(labels, typed, was ? active : select.selectedIndex);
      if (hit >= 0) { e.preventDefault(); if (was) setActive(hit); else choose(hit); }
    }
  });
  combo.addEventListener("blur", () => setTimeout(() => { if (isOpen() && !wrap.contains(document.activeElement)) close(false); }, 0));
  list.addEventListener("mousedown", (e) => e.preventDefault());   // keep focus on the combobox while choosing
  document.addEventListener("pointerdown", (e) => { if (isOpen() && !wrap.contains(e.target)) close(false); });
  if (label) label.addEventListener("click", (e) => { e.preventDefault(); if (!wrap.contains(e.target) && !off()) combo.focus(); });

  // Follow the real select: user changes, form resets, option edits, and code
  // that sets .value / .selectedIndex / .disabled directly (which fires no event).
  select.addEventListener("change", sync);
  if (select.form) select.form.addEventListener("reset", () => setTimeout(sync, 0));
  new MutationObserver((muts) => { if (muts.some((m) => m.type === "childList")) build(); else sync(); })
    .observe(select, { attributes: true, attributeFilter: ["disabled"], childList: true, subtree: true, characterData: true });
  const fs = select.closest("fieldset");
  if (fs) new MutationObserver(sync).observe(fs, { attributes: true, attributeFilter: ["disabled"] });
  for (const prop of ["value", "selectedIndex"]) {
    const d = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
    Object.defineProperty(select, prop, { configurable: true, get() { return d.get.call(this); }, set(v) { d.set.call(this, v); sync(); } });
  }

  select.classList.add("tsel-native"); select.tabIndex = -1; select.setAttribute("aria-hidden", "true");
  select.after(wrap);
  build();
  return wrap;
}

// Theme every select under root. Checkboxes, text inputs and scrollbars are themed in CSS alone.
function themeControls(root) {
  (root || document).querySelectorAll("select").forEach(themeSelect);
}

// ---- Themed tooltip
// The browser's own tooltip (the `title` attribute) is a grey system box that can't be styled
// and gets cut off at the screen's edge, so nothing on the page uses `title`. A thing with
// help text carries it in `data-tip`, and one small element in the page's style shows it:
//   - with a mouse or pen: while the pointer is on the thing (after a moment);
//   - with the keyboard: while the thing has the focus, when the focus got there with Tab or an
//     arrow key (not when the page itself moved the focus, as it does on opening a screen);
//   - on a touch screen: buttons show nothing (a press is a press; what the tooltip says is also
//     on the page in words), and a tap on something that isn't a control (a day in a chart, a
//     badge) shows its tooltip until the next tap.
// It goes away when the pointer or the focus leaves, on Escape, on a press, when the page
// scrolls, and when the thing itself goes away; never by itself after a time. The pointer may
// move onto the tooltip (to read or select it): it stays while the pointer is on either, and
// a moment longer, so crossing the gap between them doesn't close it. If the thing's help
// text changes while it shows, the tooltip follows. While it shows, however it was
// opened, the thing is linked to it with aria-describedby, added to any description it already
// has (unless its aria-label already says the same words). placeTip (tools.js)
// keeps it on the screen; data-tip-side="below" asks for the space under the thing. The text
// is set with textContent.
function themeTooltips() {
  if (document.getElementById("tip")) return;
  const tip = document.createElement("div");
  tip.id = "tip"; tip.className = "tip"; tip.setAttribute("role", "tooltip"); tip.hidden = true;
  document.body.appendChild(tip);
  let hoverEl = null, focusEl = null, tapEl = null;   // what asks for a tooltip, by how
  let anchor = null, linked = false, quiet = null, timer = 0;
  let byKey = false;   // the last thing the visitor did was press Tab or an arrow key
  const find = (t) => (t && t.closest ? t.closest("[data-tip]") : null);
  const control = (el) => el.matches("button, a[href], input, select, textarea, summary, [role=button], [tabindex]");
  const gone = new IntersectionObserver((seen) => {   // the thing was hidden or removed (a screen changed, a list was redrawn)
    if (anchor && seen.some((s) => s.target === anchor && !s.isIntersecting)) { hoverEl = focusEl = tapEl = null; hide(); }
  });
  const reworded = new MutationObserver(() => { if (anchor) show(anchor); });   // its help text changed while showing (watched only then)
  // The link for screen readers: "tip" is added to whatever the thing is already described by, and taken out again.
  const ids = (el) => (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
  function link(el, words) {
    const want = el.getAttribute("aria-label") !== words, has = ids(el);
    if (want && !has.includes("tip")) el.setAttribute("aria-describedby", has.concat("tip").join(" "));
    if (!want && linked) unlink(el);
    linked = want;
  }
  function unlink(el) {
    const rest = ids(el).filter((id) => id !== "tip");
    if (rest.length) el.setAttribute("aria-describedby", rest.join(" ")); else el.removeAttribute("aria-describedby");
    linked = false;
  }
  function hide() {
    clearTimeout(timer);
    if (!anchor) return;
    if (linked) unlink(anchor);
    gone.unobserve(anchor); reworded.disconnect(); anchor = null; tip.hidden = true;
  }
  function show(el) {
    const words = el.getAttribute("data-tip") || "";
    if (!words || !el.isConnected) { if (anchor === el) hide(); return; }
    if (anchor !== el) {
      hide(); anchor = el; gone.observe(el);
      reworded.observe(el, { attributes: true, attributeFilter: ["data-tip", "data-tip-side"] });
    }
    if (tip.textContent !== words) tip.textContent = words;
    tip.hidden = false; link(el, words);
    const root = document.documentElement;
    const at = placeTip(el.getBoundingClientRect(), tip.offsetWidth, tip.offsetHeight, root.clientWidth, root.clientHeight, el.getAttribute("data-tip-side"));
    const left = at.left + "px", top = at.top + "px";   // set through the style object: allowed by the page's CSP
    if (tip.style.left !== left) tip.style.left = left;
    if (tip.style.top !== top) tip.style.top = top;
  }
  // Decide again what shows. Focus wins over hover: it doesn't move when the mouse is nudged.
  // `wait` (the pointer moved): a moment before showing, and a moment before hiding, in which
  // the pointer can reach the tooltip or come back.
  function update(wait) {
    clearTimeout(timer);
    const want = [focusEl, hoverEl, tapEl].find((el) => el && el !== quiet) || null;
    if (want === anchor) { if (want) show(want); return; }
    if (wait && (want || anchor)) timer = setTimeout(() => (want ? show(want) : hide()), want ? 150 : 120);
    else if (want) show(want);
    else hide();
  }
  const unquiet = () => { if (quiet && quiet !== hoverEl && quiet !== focusEl) quiet = null; };
  document.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch") return;   // a finger doesn't hover
    hoverEl = anchor && tip.contains(e.target) ? anchor : find(e.target);   // on the tooltip: still on its thing
    unquiet(); update(true);
  });
  document.addEventListener("pointerout", (e) => { if (e.pointerType !== "touch" && !e.relatedTarget) { hoverEl = null; unquiet(); update(); } });   // left the window
  document.addEventListener("focusin", (e) => {
    const el = find(e.target);
    focusEl = el && byKey && el.matches(":focus-visible") ? el : null; unquiet(); update();
  });
  document.addEventListener("focusout", () => { focusEl = null; unquiet(); update(); });
  document.addEventListener("pointerdown", (e) => {
    const el = find(e.target); byKey = false;
    if (e.pointerType === "touch") { tapEl = el && !control(el) && el !== tapEl ? el : null; update(); return; }
    tapEl = null;
    if (el && el === anchor) { quiet = el; update(); }   // pressed: out of the way until the pointer or focus leaves
  });
  // Escape hides it and keeps it hidden until the pointer or focus leaves (and still does whatever else Escape does).
  document.addEventListener("keydown", (e) => {
    byKey = e.key === "Tab" || /^Arrow|^Home$|^End$/.test(e.key);
    if (e.key === "Escape" && anchor) { quiet = anchor; tapEl = null; update(); }
  }, true);   // capture: before the key moves the focus, whatever else handles it
  addEventListener("scroll", (e) => {
    if (e && e.target === tip) return;   // a long tooltip scrolled in itself
    if (anchor) { quiet = anchor; tapEl = null; update(); }
  }, { capture: true, passive: true });
  addEventListener("resize", () => { tapEl = null; hide(); });
}

// ---- Focus rings are for the keyboard
// A ring says where the keyboard is. A click or a tap must never draw one, but the browser's
// own rule (:focus-visible) still does in places: a thing given the focus from a script on a
// press (the scene, so its keys work), a text box, a list that scrolls. So the page keeps
// track itself: a press of a mouse, pen or finger marks the page (.ptr on <html>), and the
// keyboard takes the mark off again: Tab and Escape always (Escape closes a screen, and the
// focus goes back to a button), and any other key that moves or acts (arrows, Enter, Space,
// Home, End, Page Up/Down), except where that key is not moving the focus but being used: on
// a canvas (walking in the scene, panning a map) and while typing in a text box (where Enter
// still counts in a one-line box: it sends what was typed). controls.css hides every ring while the mark is on. If this
// never runs, the browser's rule applies as before.
const FOCUS_KEYS = ["Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Enter", " ", "Escape", "Home", "End", "PageUp", "PageDown"];
// Does this key press mean the keyboard is finding its way around (so rings are wanted again)?
// `on`: the thing that has the focus (anything with tagName, type, isContentEditable).
function keyboardInUse(key, on) {
  if (key === "Tab" || key === "Escape") return true;
  if (!FOCUS_KEYS.includes(key)) return false;
  const tag = on && on.tagName ? String(on.tagName).toUpperCase() : "";
  if (tag === "CANVAS" || tag === "TEXTAREA" || (on && on.isContentEditable)) return false;
  if (tag === "INPUT") return key === "Enter" || ["checkbox", "radio", "button", "submit", "reset", "range", "file", "color"].includes(String(on.type || "").toLowerCase());
  return true;
}
if (typeof document !== "undefined") {
  const root = document.documentElement;
  const mark = (on) => { if (root.classList.contains("ptr") !== on) root.classList.toggle("ptr", on); };
  for (const type of ["pointerdown", "mousedown", "touchstart"]) document.addEventListener(type, () => mark(true), { capture: true, passive: true });
  document.addEventListener("keydown", (e) => { if (keyboardInUse(e.key, e.target)) mark(false); }, true);
}
