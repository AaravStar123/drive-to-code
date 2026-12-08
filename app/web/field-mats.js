/* FLL field backgrounds. Coordinates are centimeters, with (0, 0) at bottom-left. */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.FieldMats = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  const STORAGE_KEY = "drive-recorder.field-view.v1";
  const DEFAULT_ID = "fll2026founders";
  // RoboVibe's map-canvas SVG uses millimeters: 2362×1143 or 1207×1143.
  const CATALOG = Object.freeze([
    { id: "fll2026founders", label: "FLL BIOGLOW · Founders Edition", width: 236.2, height: 114.3, image: "/static/mats/fll2026founders-photo.webp", note: "Full-color field · hover a mission" },
    { id: "fll2026future", label: "FLL BIOGLOW · Future Edition", width: 120.7, height: 114.3, image: "/static/mats/fll2026future.webp", note: "Future Edition · RoboVibe preview" },
    { id: "fll2025", label: "FLL UNEARTHED · 2025–26", width: 236.2, height: 114.3, image: "/static/mats/fll2025-photo.webp", note: "Full-color field · hover a mission" },
    { id: "grid", label: "Plain practice field", width: 236.2, height: 114.3, image: null, note: "Practice field · 10 cm grid" },
  ].map(Object.freeze));

  function preferences(value) {
    const id = value && CATALOG.some((mat) => mat.id === value.mat) ? value.mat : DEFAULT_ID;
    return { mat: id, grid: value?.grid === true };
  }
  function readPreferences(storage) {
    try { return preferences(JSON.parse(storage.getItem(STORAGE_KEY))); }
    catch { return preferences(null); }
  }
  function createView({ initial, createImage, changed = () => {} }) {
    let prefs = preferences(initial);
    const cache = new Map();
    const mat = () => CATALOG.find((item) => item.id === prefs.mat);
    function load() {
      const selected = mat();
      if (!selected.image || cache.has(selected.id)) return;
      const image = createImage(), entry = { image, state: "loading" };
      cache.set(selected.id, entry);
      image.onload = () => {
        entry.state = image.naturalWidth > 0 && image.naturalHeight > 0 ? "ready" : "error";
        // Read the current selection on completion; a slow old request cannot switch it.
        changed();
      };
      image.onerror = () => { entry.state = "error"; changed(); };
      image.src = selected.image;
    }
    return {
      start() { load(); changed(); },
      select(id) {
        prefs = preferences({ ...prefs, mat: id });
        if (cache.get(prefs.mat)?.state === "error") cache.delete(prefs.mat);
        load(); changed();
      },
      setGrid(on) { prefs.grid = on === true; changed(); },
      preferences: () => ({ ...prefs }),
      current: mat,
      dimensions: () => ({ w: mat().width, h: mat().height }),
      status: () => mat().image ? cache.get(prefs.mat)?.state || "loading" : "grid",
      showGrid() { return prefs.grid || !mat().image || cache.get(prefs.mat)?.state !== "ready"; },
      draw(ctx, x, y, width, height) {
        const entry = cache.get(prefs.mat);
        if (!mat().image || entry?.state !== "ready") return false;
        ctx.drawImage(entry.image, x, y, width, height);
        return true;
      },
    };
  }
  return { CATALOG, STORAGE_KEY, DEFAULT_ID, preferences, readPreferences, createView };
});

if (typeof document !== "undefined" && typeof window !== "undefined") {
  (() => {
    "use strict";
    const select = document.getElementById("fieldMatSelect"), grid = document.getElementById("fieldGrid");
    if (!select || !grid) return;
    const info = document.getElementById("fieldMatInfo"), status = document.getElementById("fieldMatStatus");
    let storage;
    try { storage = window.localStorage; } catch { /* Field selection also works without storage. */ }
    for (const mat of FieldMats.CATALOG) {
      const option = document.createElement("option"); option.value = mat.id; option.textContent = mat.label; select.append(option);
    }
    const view = FieldMats.createView({
      initial: FieldMats.readPreferences(storage), createImage: () => new Image(),
      changed() {
        const mat = view.current(), state = view.status();
        select.value = mat.id; grid.checked = mat.id === "grid" || view.preferences().grid; grid.disabled = mat.id === "grid";
        info.textContent = `${mat.width} × ${mat.height} cm · ${mat.note}`;
        status.textContent = state === "loading" ? "Loading mat…" : state === "error" ? "Mat image unavailable. Showing the practice grid; select the mat again to retry." : "";
        status.hidden = !status.textContent;
        document.getElementById("fieldMatCredit").hidden = mat.id === "grid";
      },
    });
    const persist = () => { try { storage?.setItem(FieldMats.STORAGE_KEY, JSON.stringify(view.preferences())); } catch { /* Storage is optional. */ } };
    select.addEventListener("change", () => { view.select(select.value); persist(); });
    grid.addEventListener("change", () => { view.setGrid(grid.checked); persist(); });
    window.fieldMatView = view;
    view.start();
  })();
}
