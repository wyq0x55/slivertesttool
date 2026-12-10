/* Synchronous in <head>, before CSS, so canvases and the first paint see the
 * same resolved theme. The template supplies the fixed catalog from which it
 * also renders the controls. No account, project or server settings change. */
(function () {
  "use strict";
  const modes = ["system", "light", "dark"];
  const colors = document.currentScript.dataset.colors.split(" ");
  const modeKey = "lm-theme", colorKey = "lm-color-theme";
  const root = document.documentElement;
  const schemeMeta = document.querySelector('meta[name="color-scheme"]');
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  const storage = (() => { try { return window.localStorage; } catch (_) { return null; } })();
  function read(key) {
    try { return storage && storage.getItem(key); } catch (_) { return null; }
  }
  function save(key, value, defaultValue) {
    if (!storage) return;
    try {
      if (value === defaultValue) storage.removeItem(key);
      else storage.setItem(key, value);
    } catch (_) { /* A denied write must not disable this page's picker. */ }
  }
  function storedMode() {
    const value = read(modeKey);
    return modes.includes(value) ? value : "system";
  }
  function storedColor() {
    const value = read(colorKey);
    return colors.includes(value) ? value : "default";
  }
  let mode = storedMode(), color = storedColor(), panel, resumeFrame;
  function apply() {
    const resolved = mode === "system" ? (system.matches ? "dark" : "light") : mode;
    if (document.body && (root.dataset.theme !== resolved || root.dataset.colorTheme !== color)) {
      // Mixing the old text and surface with the new ones can momentarily
      // make them identical, particularly during a light <-> dark switch.
      root.classList.add("lm-appearance-changing");
      cancelAnimationFrame(resumeFrame);
      resumeFrame = requestAnimationFrame(() => {
        resumeFrame = requestAnimationFrame(() => root.classList.remove("lm-appearance-changing"));
      });
    }
    if (root.dataset.theme !== resolved) root.dataset.theme = resolved;
    if (root.dataset.colorTheme !== color) root.dataset.colorTheme = color;
    if (schemeMeta.content !== resolved) schemeMeta.content = resolved;
    if (!panel) return;
    for (const input of panel.querySelectorAll('input[type="radio"]')) {
      input.checked = input.value === (input.name === "lm-appearance-mode" ? mode : color);
    }
  }
  apply();
  system.addEventListener("change", () => { if (mode === "system") apply(); });
  window.addEventListener("storage", (event) => {
    if (!storage || event.storageArea !== storage) return;
    if (event.key === null || event.key === modeKey) mode = storedMode();
    if (event.key === null || event.key === colorKey) color = storedColor();
    if (event.key === null || event.key === modeKey || event.key === colorKey) apply();
  });
  document.addEventListener("DOMContentLoaded", () => {
    panel = document.getElementById("lm-appearance");
    if (!panel) return; // Login/registration use the saved colors without offering extra controls.
    apply();
    panel.addEventListener("change", ({ target }) => {
      if (target.name === "lm-appearance-mode" && modes.includes(target.value)) {
        mode = target.value;
        save(modeKey, mode, "system");
      } else if (target.name === "lm-appearance-color" && colors.includes(target.value)) {
        color = target.value;
        save(colorKey, color, "default");
      } else return;
      apply();
    });
    // Light dismiss and Escape are native. Also dismiss on Tab out so the
    // next keyboard target is never underneath an open panel.
    const trigger = document.getElementById("lm-appearance-trigger");
    document.addEventListener("focusin", ({ target }) => {
      if (target !== trigger && !panel.contains(target) && panel.matches(":popover-open")) {
        panel.hidePopover();
      }
    });
  }, { once: true });
})();
