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

// ---- the themed select ---------------------------------------------------------
function themeSelect(select) {
  if (select.dataset.themed || select.multiple) return null;
  select.dataset.themed = "1";
  const id = "ts" + (++themedSeq);
  const wrap = document.createElement("div"); wrap.className = "tsel";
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
  const label = select.closest("label");
  const text = label && label.querySelector("span");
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
    if (isOpen()) options[i].scrollIntoView({ block: "nearest" });
  }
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
    // Open upwards when there is more room above than below.
    const r = combo.getBoundingClientRect(), h = Math.min(list.scrollHeight, 220);
    wrap.classList.toggle("up", window.innerHeight - r.bottom < h + 8 && r.top > window.innerHeight - r.bottom);
    setActive(at === undefined ? Math.max(0, select.selectedIndex) : at);
  }
  function close(refocus) {
    if (!isOpen()) return;
    list.hidden = true; wrap.classList.remove("open", "up"); combo.setAttribute("aria-expanded", "false");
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
