/* Recording guidance and the recorded-route / SPIKE Python runner. */
"use strict";
(() => {
  const MAX_BYTES = 1024 * 1024;
  const DRAFT_KEY = "drive-recorder.python-draft";
  let pending = null, editVersion = 0, loadVersion = 0;
  let lastRun = "";
  const source = $("pythonSource"), sourceChoice = $("runSource");
  const text = (id, value) => { const el = $(id); if (el.textContent !== value) el.textContent = value; };

  function recordingView(s, moves) {
    if (s.busy === "preparing recording") return { phase: "preparing", title: "GETTING READY…", hint: "Hold still while the gyro and encoders reset. Wait for RECORDING before driving.", button: "Getting ready…" };
    if (s.busy === "finishing recording") return { phase: "saving", title: "SAVING YOUR RECORDING…", hint: "The robot is stopping and the last movement is being saved.", button: "Saving recording…" };
    if (s.recording) {
      const paused = s.estop || s.status !== "connected";
      return { phase: paused ? "paused" : "recording", title: paused ? "RECORDING · ROBOT STOPPED" : "RECORDING", hint: paused ? "Movement is paused. Clear the stop / reconnect, or finish this recording." : "Your movements are being captured. Drive now, then click Stop & save recording.", button: "Stop & save recording" };
    }
    return { phase: moves ? "saved" : "idle", title: "NOT RECORDING", hint: moves ? `${moves} move${moves === 1 ? "" : "s"} saved. Run this route, or start a new recording.` : "Driving alone does not save a route. Connect, then click Start recording.", button: "Start recording" };
  }

  function renderRecording() {
    const s = state.status, moves = state.route.movements?.length || 0, view = recordingView(s, moves);
    $("recordingStatus").dataset.phase = view.phase;
    text("recordingLabel", view.title); text("recordingHint", view.hint); text("recText", view.button);
    text("recordingCount", `${moves} move${moves === 1 ? "" : "s"} saved`);
    const seconds = s.recording && Number.isFinite(s.recording_started_at) ? Math.max(0, Math.floor(Date.now() / 1000 - s.recording_started_at)) : 0;
    text("recordingTimer", `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`);
    $("btnRecord").disabled = !!pending || !!s.busy || !!window.fieldWorkspace?.editing || (!s.controls && !s.recording);
    $("btnRecord").setAttribute("aria-pressed", String(!!s.recording));
    text("recordShortcut", controls.label("record_toggle", false));
    text("recordDriveKeys", ["drive_forward", "turn_left", "drive_reverse", "turn_right"].map((a) => controls.label(a, false)).join(" / "));
    document.querySelector(".drive").classList.toggle("is-recording", !!s.recording);
    $("recBadge").textContent = "● RECORDING";
  }

  function render() {
    renderRecording();
    const s = state.status, custom = sourceChoice.value === "python";
    const run = s.run, runKey = run ? `${run.id}:${run.phase}:${run.step}` : "";
    if (runKey && runKey !== lastRun) {
      lastRun = runKey;
      const titles = { loading: "Loading recorded route", reset: "Heading zero confirmed · preparing replay", running: "Replaying · hub link active", returning: "Returning attachments to their start positions", finished: "Finished · attachments returned · ready to drive", stopped: "Replay stopped", error: "Replay failed" };
      result(titles[run.phase] || run.phase, run.message || `Step ${run.step} / ${run.total}`, run.phase === "error");
    }
    const hasProgram = custom ? !!source.value.trim() : !!state.route.movements?.length;
    const blocked = !!pending || !!s.recording || !!s.busy || !!window.fieldWorkspace?.editing;
    $("btnRun").disabled = !hasProgram || blocked || s.mode !== "real" || !s.controls || !!s.estop;
    $("btnPreview").disabled = !hasProgram || blocked;
    $("btnUseRecorded").disabled = !!pending || !!s.recording || !!s.busy || !state.route.movements?.length;
    text("runHint", pending === "sim" ? "Running Python in the simulator…" : pending === "hub" ? "Uploading Python and starting it on the hub…" : s.recording ? "Stop & save your recording before running it." : s.busy ? `Hub: ${s.busy}. Use Return to manual driving after the program finishes.` : !hasProgram ? custom ? "Paste a complete program or open a .py file above." : "Record a route first, or choose Python editor to run a .py file." : s.mode === "real" && s.controls ? "Run on your connected hub, or try the simulator first." : "Run in the simulator now. Connect a real hub to run it on your robot.");
  }

  function payload() {
    if (state.status.recording || state.status.busy) throw new Error("Stop recording and finish the current operation first.");
    if (sourceChoice.value === "python") {
      if (!source.value.trim()) throw new Error("Paste Python code or open a .py file first.");
      if (new TextEncoder().encode(source.value).length > MAX_BYTES) throw new Error("Python program exceeds the 1 MiB limit.");
      return { source: source.value };
    }
    if (!state.route.movements?.length) throw new Error("Record a route first, or choose Python editor to run a .py file.");
    return {};
  }
  function result(title, output, error = false) {
    $("programResult").hidden = false;
    $("programResult").classList.toggle("is-error", error);
    text("programResultTitle", title); text("programConsole", output);
  }
  function saveDraft() {
    try { sessionStorage.setItem(DRAFT_KEY, source.value); } catch { /* Editing and running still work without storage. */ }
  }
  function selectPython() { sourceChoice.value = "python"; render(); }
  function beginRecording() {
    if (!state.status.controls || state.status.busy || state.status.recording) { toast("Connect and finish the current operation before recording.", true); return; }
    stopPreview(); state.trail = []; sourceChoice.value = "route"; setWorkTab("route");
    if (!send({ type: "record", on: true })) toast("The app connection is unavailable.", true);
  }
  function requestRecording() {
    if (pending) return;
    if (!state.route.movements?.length) { beginRecording(); return; }
    releaseAll("recording choice");
    text("recordingChoiceHint", `This route has ${state.route.movements.length} saved movements. Choose a fresh recording to keep separate runs from stacking.`);
    $("dlgRecording").showModal();
  }
  $("btnRecordContinue").onclick = () => { $("dlgRecording").close(); beginRecording(); };
  $("btnRecordFresh").onclick = async () => {
    if (pending) return;
    pending = "new-recording"; $("btnRecordFresh").disabled = true; $("btnRecordContinue").disabled = true;
    try {
      // Download before clearing: a fresh take never discards the previous route.
      const response = await fetch("/api/route_download");
      if (!response.ok) throw new Error("Could not save the current route. It has not been cleared.");
      const saved = await response.text();
      const name = (state.route.name || "route").replace(/[^\w-]+/g, "_");
      download(`${name}.route.json`, saved, "application/json");
      if (!await replaceRoute("route_new", {})) return;
      $("dlgRecording").close(); beginRecording();
    } catch (error) { toast(error.message, true); }
    finally { pending = null; $("btnRecordFresh").disabled = false; $("btnRecordContinue").disabled = false; render(); }
  };
  sourceChoice.onchange = () => {
    if (sourceChoice.value === "python") setWorkTab("python");
    else if (state.workTab === "python") setWorkTab("route");
    render();
  };
  source.oninput = () => { editVersion++; selectPython(); saveDraft(); };
  $("btnOpenPython").onclick = () => { releaseAll("Python file picker"); $("filePython").click(); };
  $("filePython").onchange = async (event) => {
    const file = event.target.files[0]; if (!file) return;
    const version = editVersion, request = ++loadVersion;
    try {
      if (file.size > MAX_BYTES) throw new Error("Python program exceeds the 1 MiB limit.");
      const code = await file.text();
      if (version !== editVersion || request !== loadVersion) return;
      source.value = code; editVersion++; text("pythonFilename", file.name); selectPython(); saveDraft();
    } catch (error) { result("Could not open Python", error.message, true); }
    finally { event.target.value = ""; }
  };
  $("btnUseRecorded").onclick = async () => {
    if (source.value.trim() && !confirm("Replace the Python editor with the current recorded program?")) return;
    const version = editVersion, generation = state.routeGeneration, request = ++loadVersion;
    $("btnUseRecorded").disabled = true;
    try {
      const program = await api("full_program");
      if (version !== editVersion || generation !== state.routeGeneration || request !== loadVersion) {
        toast("The route or editor changed. Click Use recorded code again for the current version."); return;
      }
      source.value = program.text; editVersion++; text("pythonFilename", "Recorded route · editable copy"); selectPython(); saveDraft();
    } catch (error) { result("Could not load recorded code", error.message, true); }
    finally { render(); }
  };
  try { source.value = sessionStorage.getItem(DRAFT_KEY) || ""; } catch { /* Storage is optional. */ }
  window.programRunner = {
    payload, render, selectPython, requestRecording,
    label: () => sourceChoice.value === "python" ? $("pythonFilename").textContent : `Recorded route: ${state.route.name || "Untitled"}`,
    setPending(value) { pending = value; render(); },
    showError(message) { result("Python did not run", message, true); },
    showHub(slot) { result(`Python started on hub · slot ${slot}`, "Hub output appears in Activity / Log. When finished, click Return to manual driving to record again."); },
    showPreview(r) {
      result(`Simulator: ${r.status} · ${r.seconds} s`, [...(r.console || []), ...(r.error ? [r.error] : [])].join("\n") || "Program finished with no printed output.", r.status !== "finished");
    },
    recordingView,
  };
  document.addEventListener("robot-status", render);
  document.addEventListener("robot-controls", render);
  // Elapsed time and move count also update between status messages.
  setInterval(render, 250);
  render();
})();
