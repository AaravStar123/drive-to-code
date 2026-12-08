/* Shared 2D/3D mission workspace, hover cards and launch-position editing. */
"use strict";
(() => {
  const G = window.FieldGeometry, wrap = $("canvas").parentElement, panel = document.querySelector(".field");
  const handle = $("fieldStartHandle"), layer = $("fieldMissionLayer"), card = $("missionCard");
  const VIEW_KEY = "drive-recorder.field-view-mode";
  let data = {}, currentMat = "", areas = [], pins = [], scene = null, loadingScene = null;
  let draft = null, saving = false, hover = null, pinned = false, hideTimer, lastPosition = "";
  let mode = "3d";
  let sizeDraft = null;
  try { if (localStorage.getItem(VIEW_KEY) === "2d") mode = "2d"; } catch { /* Storage is optional. */ }
  const bounds = () => window.fieldMatView.dimensions();
  const frame = () => G.viewport(wrap.clientWidth, wrap.clientHeight, bounds());
  function savedStart() {
    const p = state.status.start_position, f = state.settings?.field;
    return p && Number.isFinite(p.x) && Number.isFinite(p.y) ? { ...p } : { x: f?.start_x_cm ?? 30, y: f?.start_y_cm ?? 25 };
  }
  function startPosition() { return draft?.point || savedStart(); }
  function robotSize() { return sizeDraft || state.settings?.robot || { width_cm: 16, length_cm: 20, height_cm: 12 }; }
  function canEdit() {
    return !saving && !state.status.recording && !state.status.busy && !state.status.aligning && !state.status.estop && ["connected", "disconnected"].includes(state.status.status);
  }
  function project(point, height = 0) { return scene ? scene.project(point, height) : G.project(frame(), point); }
  function pointerPoint(event) {
    const rect = wrap.getBoundingClientRect(), p = { x: event.clientX - rect.left, y: event.clientY - rect.top };
    const result = scene ? scene.unproject(p) : G.unproject(frame(), p);
    return result ? G.clamp(result, bounds()) : null;
  }
  function hideCard() {
    clearTimeout(hideTimer); hover = null; pinned = false; card.hidden = true;
    for (const { button } of pins) button.classList.remove("is-selected");
    scene?.highlight(null);
  }
  function showMission(area, pin = false) {
    if (!area || draft || saving) return;
    clearTimeout(hideTimer);
    if (hover?.key !== area.key || card.hidden) {
      $("missionCardId").textContent = area.label;
      $("missionCardTitle").textContent = area.name;
      $("missionPhotos").replaceChildren();
      for (const url of area.photos || []) {
        const image = document.createElement("img"); image.src = url; image.alt = area.name + " mission model"; image.onerror = () => image.remove();
        $("missionPhotos").append(image);
      }
      $("missionScores").replaceChildren();
      for (const score of area.score || []) {
        const item = document.createElement("li"), points = document.createElement("b");
        points.textContent = `${score.score} pts${score.type === "range" ? " each" : ""}`;
        item.append(points, document.createTextNode(` · ${score.description}`)); $("missionScores").append(item);
      }
      if (!area.score?.length) {
        const item = document.createElement("li"); item.textContent = area.label === "OBS" ? "Field obstacle / scenery. Use the official guide for placement." : "See the official guide for this model's rules and placement."; $("missionScores").append(item);
      }
      $("missionGuide").href = data[currentMat]?.guide || "https://www.firstinspires.org/programs/fll/game-and-season";
    }
    hover = area; pinned = pin || pinned; card.hidden = false;
    for (const { area: a, button } of pins) button.classList.toggle("is-selected", a.key === area.key);
    scene?.highlight(area.key);
    positionCard();
  }
  function delayedHide() { if (!pinned) hideTimer = setTimeout(hideCard, 180); }
  function positionCard() {
    if (!hover || card.hidden) return;
    const p = project(G.areaCenter(hover), mode === "3d" ? hover.height + 2 : 0);
    const width = card.offsetWidth, height = card.offsetHeight;
    const left = p.x + width + 30 < wrap.clientWidth ? p.x + 22 : p.x - width - 22;
    card.style.left = `${Math.max(8, Math.min(wrap.clientWidth - width - 8, left))}px`;
    card.style.top = `${Math.max(8, Math.min(wrap.clientHeight - height - 8, p.y - 30))}px`;
  }
  function buildPins() {
    hideCard(); layer.replaceChildren(); pins = [];
    const select = $("fieldMissionSelect"); select.replaceChildren(new Option("Hover a model or choose a mission…", ""));
    for (const area of areas.filter((a) => a.label.startsWith("M") || a.label === "+")) {
      const button = document.createElement("button"); button.type = "button"; button.className = "mission-pin"; button.textContent = area.label;
      button.dataset.mission = area.key; button.setAttribute("aria-label", `${area.label}: ${area.name}`);
      button.onpointerenter = () => { if (!pinned) showMission(area); };
      button.onpointerleave = delayedHide;
      button.onfocus = () => showMission(area);
      button.onblur = delayedHide;
      button.onclick = () => { releaseAll("mission details"); showMission(area, true); };
      layer.append(button); pins.push({ area, button });
      select.add(new Option(`${area.label} · ${area.name}${area.key.endsWith("-0") ? "" : " · " + area.key}`, area.key));
    }
    select.disabled = !pins.length;
  }
  function snapshot() {
    const preview = state.preview;
    let pose = state.tel ? { x: state.tel.x, y: state.tel.y, heading: state.tel.heading } : { ...startPosition(), heading: 0 };
    let trace = [], traceIndex = -1;
    if (preview?.trace?.length) {
      const t = previewNow(preview, performance.now()); trace = preview.trace;
      for (let i = 0; i < trace.length && trace[i][0] <= t; i++) traceIndex = i;
      const p = trace[Math.max(0, traceIndex)]; pose = { x: p[1], y: p[2], heading: p[3] };
      renderPreviewBar();
    }
    if (draft) pose = { ...draft.point, heading: 0 };
    return { mat: window.fieldMatView.current(), areas, start: startPosition(), robotSize: robotSize(), pose, preview: !!preview,
      trace, traceIndex, route: state.route.movements || [], routeVersion: state.routeGeneration,
      showRoute: $("showRoute").checked && (!preview || (preview.compareRoute && $("previewCompare").checked)),
      trail: !preview && $("showTrail").checked ? state.trail : [], grid: window.fieldMatView.preferences().grid || currentMat === "grid",
      models: $("fieldModels").checked, walls: $("fieldWalls").checked, theme: document.documentElement.dataset.theme, editing: !!draft || saving };
  }
  function tick() {
    const id = window.fieldMatView.current().id;
    if (id !== currentMat) { cancelDrag(); currentMat = id; areas = data[id]?.areas || []; buildPins(); scene?.fit(); }
    const position = startPosition(), p = project(position, mode === "3d" ? 4 : 0);
    handle.style.left = `${Math.max(34, Math.min(wrap.clientWidth - 34, p.x))}px`;
    handle.style.top = `${Math.max(20, Math.min(wrap.clientHeight - 20, p.y))}px`;
    handle.disabled = !draft && !canEdit();
    $("fieldResetPosition").disabled = !!draft || !canEdit();
    handle.classList.toggle("is-dragging", !!draft);
    const value = `${position.x.toFixed(1)}, ${position.y.toFixed(1)} cm`;
    if (value !== lastPosition) {
      lastPosition = value; $("fieldStartPosition").textContent = value;
      handle.setAttribute("aria-label", `Starting position ${value}. Drag or use arrow keys to move.`);
    }
    if (draft && (state.status.recording || state.status.estop || (state.status.busy && !saving))) cancelDrag();
    for (const { area, button } of pins) {
      const point = project(G.areaCenter(area), mode === "3d" ? (scene?.modelHeight(area.key) || area.height) + 2 : 0);
      button.hidden = !$("fieldLabels").checked || point.behind || point.x < 0 || point.y < 0 || point.x > wrap.clientWidth || point.y > wrap.clientHeight;
      button.style.left = `${point.x}px`; button.style.top = `${point.y}px`;
    }
    positionCard();
  }
  async function ensureScene() {
    if (scene) return scene;
    if (loadingScene) return loadingScene;
    $("fieldSceneStatus").textContent = "Preparing 3D workspace…";
    loadingScene = (async () => {
      await dataReady;
      const module = await import("/static/field-3d.js");
      scene = module.createFieldScene({ container: $("fieldWebGL"), getState: snapshot, mode,
        onHover(area) { if (pinned) return; if (area) showMission(area); else delayedHide(); },
        onInteract() { hideCard(); releaseAll("field camera"); },
        onProgress(message) { $("fieldSceneStatus").textContent = message; },
      });
      $("fieldWebGL").hidden = false; $("canvas").classList.add("field-canvas-underlay");
      return scene;
    })().catch(error => {
      mode = "2d"; updateModeButtons(); $("fieldSceneStatus").textContent = "3D unavailable; 2D field remains active.";
      log(`3D field: ${error.message}`, "warn"); loadingScene = null; return null;
    });
    return loadingScene;
  }
  function updateModeButtons() {
    for (const name of ["2d", "3d"]) { const button = $(name === "2d" ? "field2D" : "field3D"); button.classList.toggle("active", mode === name); button.setAttribute("aria-pressed", String(mode === name)); }
    $("fieldViewHint").textContent = mode === "3d" ? "Drag to orbit · scroll to zoom · right-drag to pan · drag START to relocate" : "Top view · scroll to zoom · hover a mission · drag START to relocate";
  }
  async function setMode(value) {
    if (saving) return;
    cancelDrag(); hideCard(); releaseAll("field view"); mode = value; updateModeButtons();
    try { localStorage.setItem(VIEW_KEY, mode); } catch { /* Optional preference. */ }
    const renderer = await ensureScene(); renderer?.setMode(mode);
  }
  function beginDrag(kind, pointerId) {
    if (!canEdit()) return false;
    hideCard(); releaseAll("move start"); stopPreview();
    draft = { kind, pointerId, point: G.clamp(savedStart(), bounds()) };
    controls.setEnabled(false); scene?.setEditing(true); window.programRunner?.render(); return true;
  }
  function cancelDrag() {
    if (!draft || saving) return;
    const id = draft.pointerId; draft = null;
    if (id != null && handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    scene?.setEditing(false); renderStatus(); window.programRunner?.render();
  }
  async function commitDrag() {
    if (!draft || saving) return;
    const point = { ...draft.point }, id = draft.pointerId;
    saving = true; if (id != null && handle.hasPointerCapture(id)) handle.releasePointerCapture(id);
    try {
      const result = await api("start_position", point);
      acceptSettings(result.settings); state.status.start_position = result.position;
      if (result.route) onMessage(result.route);
      state.trail = []; state.preview = null;
      if (state.tel) Object.assign(state.tel, result.position);
      toast(`Start saved at ${point.x.toFixed(1)}, ${point.y.toFixed(1)} cm.`);
    } catch (error) { toast(error.message, true); }
    finally { draft = null; saving = false; scene?.setEditing(false); renderStatus(); window.programRunner?.render(); }
  }
  handle.onpointerdown = event => {
    if (event.button !== 0 || !event.isPrimary || !beginDrag("pointer", event.pointerId)) return;
    event.preventDefault(); handle.setPointerCapture(event.pointerId);
  };
  handle.onpointermove = event => { if (draft?.kind === "pointer" && draft.pointerId === event.pointerId) { const p = pointerPoint(event); if (p) draft.point = p; } };
  handle.onpointerup = event => { if (draft?.pointerId === event.pointerId) commitDrag(); };
  handle.onpointercancel = cancelDrag;
  handle.onlostpointercapture = () => { if (!saving) cancelDrag(); };
  handle.onkeydown = event => {
    const step = event.shiftKey ? 10 : 1, delta = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[event.key];
    if (!delta || saving) return;
    event.preventDefault(); event.stopPropagation();
    if (!draft && !beginDrag("keyboard", null)) return;
    draft.point = G.clamp({ x: draft.point.x + delta[0], y: draft.point.y + delta[1] }, bounds());
  };
  handle.onkeyup = event => { if (draft?.kind === "keyboard" && event.key.startsWith("Arrow")) { event.preventDefault(); commitDrag(); } };
  handle.onblur = () => { if (draft?.kind === "keyboard") cancelDrag(); };
  window.addEventListener("blur", cancelDrag);
  document.addEventListener("visibilitychange", () => { if (document.hidden) cancelDrag(); });
  document.addEventListener("keydown", event => { if (event.key === "Escape") { cancelDrag(); hideCard(); } });
  document.addEventListener("pointerdown", event => { if (!card.contains(event.target) && !event.target.closest(".mission-pin") && event.target !== $("fieldMissionSelect")) hideCard(); });
  card.onpointerenter = () => clearTimeout(hideTimer); card.onpointerleave = delayedHide;
  $("missionCardClose").onclick = hideCard;
  $("fieldMissionSelect").onchange = event => { const area = areas.find(a => a.key === event.target.value); if (area) showMission(area, true); else hideCard(); };
  $("field2D").onclick = () => setMode("2d"); $("field3D").onclick = () => setMode("3d");
  $("fieldFit").onclick = () => { releaseAll("fit field"); scene?.fit(); };
  $("fieldResetPosition").onclick = async () => {
    if (!canEdit()) return;
    releaseAll("reset to start"); stopPreview(); saving = true;
    try {
      const result = await api("reset_position", {}); acceptSettings(result.settings);
      state.status.start_position = result.position; state.trail = []; state.preview = null;
      if (state.tel) Object.assign(state.tel, result.position, { heading: 0, distance: 0 });
      if (result.route) onMessage(result.route);
      toast("Position and heading reset to START.");
    } catch (error) { toast(error.message, true); }
    finally { saving = false; renderStatus(); }
  };
  $("fieldRobotSize").onclick = () => {
    releaseAll("robot size"); const size = robotSize();
    $("robotWidth").value = size.width_cm; $("robotLength").value = size.length_cm; $("robotHeight").value = size.height_cm;
    $("robotSizeFeedback").textContent = ""; $("robotSizeSave").disabled = false; $("dlgRobotSize").showModal();
  };
  function readSize() {
    const value = { width_cm: +$("robotWidth").value, length_cm: +$("robotLength").value, height_cm: +$("robotHeight").value };
    if (Object.values(value).some(n => !Number.isFinite(n) || n < 1 || n > 100)) throw new Error("Enter a size between 1 and 100 cm for each dimension.");
    return value;
  }
  for (const id of ["robotWidth", "robotLength", "robotHeight"]) $(id).oninput = () => {
    try { sizeDraft = readSize(); $("robotSizeFeedback").textContent = "Live 2D / 3D footprint preview"; $("robotSizeSave").disabled = false; }
    catch (error) { $("robotSizeFeedback").textContent = error.message; $("robotSizeSave").disabled = true; }
  };
  $("dlgRobotSize").addEventListener("close", () => { sizeDraft = null; });
  $("robotSizeSave").onclick = async () => {
    $("robotSizeSave").disabled = true;
    try { const result = await api("settings", { values: { robot: readSize() } }); acceptSettings(result.settings); $("dlgRobotSize").close(); toast("Robot size saved."); }
    catch (error) { $("robotSizeFeedback").textContent = error.message; }
    finally { $("robotSizeSave").disabled = false; }
  };
  $("fieldExpand").onclick = () => {
    releaseAll("expand field"); const expanded = panel.classList.toggle("is-expanded");
    $("fieldExpand").setAttribute("aria-pressed", String(expanded)); $("fieldExpand").textContent = expanded ? "Restore ↙" : "Expand ↗";
  };
  $("canvas").addEventListener("pointermove", event => {
    if (scene || pinned || draft) return;
    const p = pointerPoint(event), area = p && areas.find(a => G.contains(a, p));
    if (area) showMission(area); else delayedHide();
  });
  window.fieldWorkspace = { tick, startPosition, robotSize, getSnapshot: snapshot, showMission,
    get editing() { return !!draft || saving; }, get rendererActive() { return !!scene; },
    get scene() { return scene; }, get areas() { return areas; }, get mode() { return mode; },
  };
  const dataReady = fetch("/static/mats/mission-data.json").then(response => {
    if (!response.ok) throw new Error("Mission library unavailable"); return response.json();
  }).then(value => { data = value; currentMat = ""; tick(); }).catch(error => { log(error.message, "warn"); });
  updateModeButtons(); tick(); ensureScene();
})();
