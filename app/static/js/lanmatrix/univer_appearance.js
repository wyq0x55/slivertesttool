/* Shared by the native matrix and procedure/TestCSV viewers. Only the row
   numbers / column letters are styled here, never workbook ranges or values. */
(function (global) {
  "use strict";
  const bound = new WeakSet();
  function attach(view) {
    const api = view && view.univerAPI;
    if (!api || bound.has(view)) return;
    bound.add(view);
    const root = document.documentElement;
    const screen = global.matchMedia && global.matchMedia("screen and (forced-colors: none)");
    let dark, customHeaders = false, crosshair, disposed = false;

    function apply() {
      if (disposed) return;
      const mode = root.getAttribute("data-theme") === "dark";
      const palette = root.getAttribute("data-color-theme");
      const themed = !!palette && palette !== "default" && (!screen || screen.matches);
      if (mode !== dark && api.toggleDarkMode) {
        api.toggleDarkMode(mode);
        // Univer 0.25 updates html synchronously but queues React's second
        // .univer-dark on the workbench. If the vendor event arrives after
        // the app's transition guard, input ink can animate independently
        // from sheet paper. Reconcile both scopes in this same microtask,
        // before the browser can paint; the facade still owns canvas mode.
        root.classList?.toggle("univer-dark", mode);
        view.host?.querySelector?.('[data-u-comp="workbench-layout"]')?.classList.toggle("univer-dark", mode);
        dark = mode;
      }
      // Header paint is a transparent wash over the actual colored sheet
      // paper. Univer itself inverts this wash for dark mode. The gridlines,
      // selected date/row and authored fills are still painted by Univer.
      if (themed !== customHeaders && api.customizeColumnHeader && api.customizeRowHeader) {
        const header = { headerStyle: themed ? { backgroundColor: "rgba(22,30,34,0.10)" } : {} };
        try {
          api.customizeRowHeader(header);
          api.customizeColumnHeader(header);
          customHeaders = themed;
        } catch (_) { /* The renderer isn't attached before its first paint. */ }
      }
      if (api.setCrosshairHighlightColor) {
        const hex = themed && getComputedStyle(root).getPropertyValue("--brand").trim();
        const m = hex && /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex);
        const ink = m ? "rgba(" + m.slice(1).map(x=>parseInt(x,16)).join(",") + ",0.14)" : "rgba(59,130,246,0.14)";
        if (crosshair !== ink) { api.setCrosshairHighlightColor(ink); crosshair = ink; }
      }
    }
    apply();
    // The vendor attaches its canvas asynchronously after the adapter mounts.
    const settled = setTimeout(apply, 300);
    const observer = new MutationObserver(apply);
    observer.observe(root, { attributes: true, attributeFilter: ["data-theme","data-color-theme"] });
    screen?.addEventListener("change", apply);
    const oldDispose = view.dispose?.bind(view);
    view.dispose = () => {
      disposed = true;
      clearTimeout(settled);
      observer.disconnect();
      screen?.removeEventListener("change", apply);
      return oldDispose?.();
    };
  }
  global.LMUniverAppearance = { attach };
})(window);
