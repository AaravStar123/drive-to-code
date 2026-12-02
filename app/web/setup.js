// JavaScript, setup.js, browser runtime: guided SPIKE robot profiles for Drive Recorder.
"use strict";

(() => {
  const PORTS = [..."ABCDEF"];
  const TOKENS = ["distance", "speed", "heading", "direction", "port", "position", "timeout"];
  const SECTIONS = ["pid", "hub", "attachments", "startup", "calibration", "driving", "recording", "simulator", "field", "codegen"];
  const ROLE_TOKENS = {
    drive: ["distance", "speed", "heading", "timeout"], slow_drive: ["distance", "speed", "heading", "timeout"],
    turn: ["heading", "direction", "speed", "timeout"], reset_gyro: [], get_yaw: [],
    attachment: ["port", "position", "speed", "timeout"], reset_attachment: ["port"],
  };
  const DEFAULT_STARTUP = { att1_mode: "zero", att1_position: 0, att2_mode: "zero", att2_position: 0, speed: 20, timeout_ms: 5000, skip_missing: true };
  const STARTUP_MODES = [["none", "Leave unchanged"], ["zero", "Use current position as zero"], ["absolute", "Move to absolute shaft angle, then zero"]];
  const CALIBRATION = {
    DEG_PER_CM: ["Encoder degrees / cm", 1, 200, 18.95],
    MAX_DRIVE_PCT: ["Drive speed ceiling · %", 1, 100, 40],
    MAX_DEG: ["Drive motor ceiling · °/s", 100, 1100, 1100],
    KP_DRIVE: ["Drive proportional gain", 0, 200, 14],
    KI_DRIVE: ["Drive integral gain", 0, 200, 0],
    KD_DRIVE: ["Drive derivative gain", 0, 200, 1],
    KP_TURN: ["Turn proportional gain", 0, 200, 12],
    KP_SINGLE: ["Single-wheel turn gain", 0, 200, 10],
    MIN_TURN_DEG: ["Minimum turn speed · °/s", 0, 1100, 50],
    TURN_TOLERANCE: ["Turn tolerance · °", 0.1, 20, 1],
  };
  const ROLES = [
    { key: "left", label: "Left drive", short: "L", section: "hub", port: "left_port", invert: "left_inverted" },
    { key: "right", label: "Right drive", short: "R", section: "hub", port: "right_port", invert: "right_inverted" },
    { key: "attachment_1", label: "Attachment 1", short: "01", section: "attachments", port: "att1_port", invert: "att1_inverted", name: "att1_name" },
    { key: "attachment_2", label: "Attachment 2", short: "02", section: "attachments", port: "att2_port", invert: "att2_inverted", name: "att2_name" },
  ];
  const FUNCTIONS = [
    ["drive", "Straight drive", "Travel a recorded distance while holding a heading."],
    ["slow_drive", "Slow drive", "A precision drive with a controlled finish."],
    ["turn", "Turn", "Rotate to a heading, or through a relative angle."],
    ["reset_gyro", "Reset gyro", "Establish the heading origin before a route."],
    ["get_yaw", "Read yaw", "Return the current gyro heading in degrees."],
    ["attachment", "Move attachment", "Move the selected attachment to its target position."],
    ["reset_attachment", "Reset attachment", "Set an attachment’s encoder origin."],
  ];
  const DEFAULT_PID = {
    source: "", name: "Built-in SPIKE PID",
    functions: { drive: "gyroDrive", slow_drive: "gyroDriveSlow", turn: "doubleTurn", reset_gyro: "resetGyro", get_yaw: "getYaw", attachment: "attachmentTo", reset_attachment: "resetAttachment" },
    arguments: { drive: ["distance", "speed", "heading"], slow_drive: ["distance", "speed", "heading"], turn: ["heading", "direction", "speed"], reset_gyro: [], get_yaw: [], attachment: ["port", "position", "speed"], reset_attachment: ["port"] },
    distance_unit: "cm", speed_unit: "percent", turn_mode: "absolute",
    source_ports: { left: "F", right: "E", attachment_1: "C", attachment_2: "D" },
    constants: {}, startup_calls: ["run5"],
  };
  const STEPS = [
    ["PID source", "Choose your controller"], ["Motor ports", "Wire your robot"],
    ["Calibration", "Make it precise"], ["Function mapping", "Connect the commands"],
    ["Attachment startup", "Set your starting pose"], ["Review & save", "Your robot, ready"],
  ];
  const SIMPLE_STEPS = [["Your PID", "Paste or upload Python"], ["Your motors", "Choose ports and save"]];
  const MAX_FILE_BYTES = 2 * 1024 * 1024;
  const MAX_SOURCE_CHARACTERS = 200000;
  const REVIEW_STEP = STEPS.length - 1;
  const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
  const plain = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const finite = (value) => typeof value === "number" && Number.isFinite(value);
  const clone = (value) => JSON.parse(JSON.stringify(value));
  const safeKey = (key) => !["__proto__", "constructor", "prototype"].includes(key);
  const identifier = (name) => /^[A-Za-z_][A-Za-z0-9_]*$/.test(name);
  let dialog, ui, draft, analysis, effectiveSource = "", builtInSource = "", inspectedSource = null;
  let step = 0, activeRole = "left", busy = false, loaded = false, epoch = 0, revision = 0, reviewedRevision = -1;
  let fields = new Map(), startupControls = new Map();
  let advanced = false, inferred = null, inferTimer, inferSequence = 0, inferencePending = false;
  let savedDraft = null, profileSource = null; // Source owning configured settings; null denotes an inferred draft.
  let sessionActive = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }
  function button(text, handler, className = "") {
    const node = el("button", `btn setup-button ${className}`, text);
    node.type = "button";
    if (handler) node.addEventListener("click", handler);
    return node;
  }
  function note(text, className = "") { return el("p", `setup-note ${className}`, text); }
  function option(select, value, label) {
    const item = el("option", "", label);
    item.value = value;
    select.append(item);
  }
  function select(options, value, change) {
    const node = el("select");
    options.forEach(([key, label]) => option(node, key, label));
    node.value = value;
    node.addEventListener("change", () => { change(node.value); changed(); });
    return node;
  }
  function field(label, input, id, panelStep, hint) {
    const wrap = el("div", "setup-field");
    const caption = el("label", "setup-label", label);
    caption.htmlFor = id;
    input.id = id;
    const error = el("span", "setup-field-error");
    error.id = `${id}-error`;
    error.hidden = true;
    const described = [error.id];
    wrap.append(caption, input);
    if (hint) {
      const help = el("small", "setup-hint", hint);
      help.id = `${id}-hint`;
      described.push(help.id);
      wrap.append(help);
    }
    wrap.append(error);
    input.setAttribute("aria-describedby", described.join(" "));
    fields.set(id, { input, error, step: panelStep, label });
    input.addEventListener("input", () => {
      input.removeAttribute("aria-invalid");
      error.hidden = true;
    });
    return wrap;
  }
  function textInput(value, change, maxLength = 100) {
    const input = el("input");
    input.type = "text";
    input.value = value;
    input.maxLength = maxLength;
    input.required = true;
    input.addEventListener("input", () => { change(input.value); changed(); });
    return input;
  }
  function numberField(key, label, value, change, limits, hint, panelStep = 2) {
    const input = el("input", "setup-number");
    input.type = "number";
    input.step = "any";
    input.required = true;
    input.value = finite(value) ? value : "";
    if (limits) { input.min = limits[0]; input.max = limits[1]; }
    input.addEventListener("input", () => {
      change(input.value === "" ? NaN : input.valueAsNumber);
      changed();
    });
    return field(label, input, `setup-constant-${key}`, panelStep, hint);
  }
  function check(label, value, change, className = "") {
    const wrap = el("label", `setup-check ${className}`);
    const input = el("input");
    input.type = "checkbox";
    input.checked = Boolean(value);
    input.addEventListener("change", () => { change(input.checked); changed(); });
    wrap.append(input, el("span", "", label));
    return wrap;
  }
  function card(title, description) {
    const node = el("section", "setup-card");
    node.append(el("h3", "setup-card-title", title));
    if (description) node.append(note(description));
    return node;
  }
  function normalizeSettings(settings) {
    const result = {};
    for (const section of SECTIONS) result[section] = plain(settings?.[section]) ? clone(settings[section]) : {};
    const pid = result.pid;
    result.pid = { ...clone(DEFAULT_PID), ...pid };
    for (const key of ["functions", "arguments", "source_ports"]) {
      result.pid[key] = { ...clone(DEFAULT_PID[key]), ...(plain(pid[key]) ? pid[key] : {}) };
    }
    result.pid.constants = plain(pid.constants) ? pid.constants : {};
    result.pid.startup_calls = Array.isArray(pid.startup_calls) ? [...pid.startup_calls] : ["run5"];
    result.hub = { left_port: "F", right_port: "E", left_inverted: false, right_inverted: false, ...result.hub };
    result.attachments = { att1_name: "Attachment 1", att1_port: "C", att1_inverted: false, att2_name: "Attachment 2", att2_port: "D", att2_inverted: false, att_max_deg: 1000, ...result.attachments };
    result.startup = { ...DEFAULT_STARTUP, ...result.startup };
    for (const [key, spec] of Object.entries(CALIBRATION)) {
      if (!own(result.calibration, key)) result.calibration[key] = spec[3];
    }
    return result;
  }
  function normalizeAnalysis(value) {
    const raw = plain(value?.analysis) ? value.analysis : value;
    if (!plain(raw) || !Array.isArray(raw.functions)) throw new Error("The app returned an incomplete PID inspection. Try Inspect source again.");
    return {
      functions: raw.functions.filter((fn) => plain(fn) && typeof fn.name === "string").map((fn) => ({
        name: fn.name, async: Boolean(fn.async),
        parameters: (Array.isArray(fn.parameters) ? fn.parameters : []).filter((p) => plain(p) && typeof p.name === "string").map((p) => ({ ...p, required: Boolean(p.required) })),
      })),
      constants: Object.fromEntries(Object.entries(plain(raw.constants) ? raw.constants : {}).filter(([key, value]) => safeKey(key) && finite(value))),
      ports: Array.isArray(raw.ports) ? raw.ports.filter((p) => PORTS.includes(p)) : [],
      source_ports: plain(raw.source_ports) ? raw.source_ports : {},
      startup_calls: Array.isArray(raw.startup_calls) ? [...new Set(raw.startup_calls.filter((name) => typeof name === "string"))] : [],
      warnings: Array.isArray(raw.warnings) ? raw.warnings.map(String) : [],
    };
  }
  function changed() {
    revision++;
    reviewedRevision = -1;
    if (advanced && inspectedSource === draft?.pid.source) profileSource = inspectedSource;
    if (!advanced && canRetainProfile()) {
      refreshRetainedProfile();
      updateAutomaticReadout();
    }
    if (ui?.message.dataset.validation === "true") message();
    if (ui?.dirty) ui.dirty.textContent = "Unsaved profile";
    if (ui?.sourceState && draft) {
      const fresh = inspectedSource === draft.pid.source;
      ui.sourceState.textContent = fresh ? `${analysis?.functions.length || 0} functions inspected` : "Source changed · inspect to continue";
      ui.sourceState.classList.toggle("is-stale", !fresh);
    }
  }
  function message(text = "", bad = false) {
    ui.message.replaceChildren();
    delete ui.message.dataset.validation;
    ui.message.hidden = !text;
    ui.message.classList.toggle("is-error", bad);
    ui.message.setAttribute("role", bad ? "alert" : "status");
    if (text) ui.message.append(el("span", "", text));
  }
  function setBusy(value, label = "") {
    busy = value;
    dialog.setAttribute("aria-busy", String(value));
    ui.lock.disabled = value;
    ui.close.disabled = value;
    ui.importButton.disabled = value || !loaded;
    ui.downloadButton.disabled = value || !loaded;
    ui.advancedButton.disabled = value || !loaded;
    ui.previous.disabled = value || !loaded || step === 0;
    ui.next.disabled = value || !loaded;
    ui.save.disabled = value || !loaded;
    ui.activity.hidden = !value;
    ui.activityText.textContent = label;
    updateSimpleActions();
  }
  function failure(error, saving = false) {
    let text = error?.message || String(error);
    if (saving && (/connect|disconnect|running|busy|recording/i.test(text) || state.status?.mode !== "none" && state.status?.status === "connected")) {
      text += " Stop recording and disconnect the robot or simulator before saving. Your edits stay here; use Advanced → Download JSON to keep a copy before closing.";
    }
    message(text, true);
  }
  function confirmation(title, description, label, action) {
    const generation = epoch;
    ui.confirmation.replaceChildren();
    ui.confirmation.hidden = false;
    ui.confirmation.append(el("b", "", title), note(description));
    const actions = el("div", "setup-toolbar");
    const keep = button("Keep editing", () => {
      if (generation !== epoch) return;
      ui.confirmation.hidden = true;
      ui.panels[step].focus();
    }, "setup-quiet");
    actions.append(keep, button(label, () => {
      if (generation !== epoch) return;
      ui.confirmation.hidden = true;
      action();
    }, "btn-primary"));
    ui.confirmation.append(actions);
    keep.focus();
  }
  function requestClose() {
    if (busy) return;
    if (loaded && revision > 0) confirmation("This profile has unsaved changes.", "Keep editing to review and save, or discard the edits from this session.", "Discard changes", closeSetup);
    else closeSetup();
  }
  function invalidateSetupSession() {
    if (!sessionActive) return;
    sessionActive = false;
    epoch++;
    inferSequence++;
    clearTimeout(inferTimer);
    inferencePending = false;
    busy = false;
    loaded = false;
    releaseAll("robot setup closed");
  }
  function closeSetup() {
    // Native close events are queued; invalidate this lifecycle before a retry can reopen it.
    invalidateSetupSession();
    if (dialog?.open) dialog.close();
  }

  function createDialog() {
    dialog = el("dialog", "robot-setup");
    dialog.id = "dlgRobotSetup";
    dialog.setAttribute("aria-labelledby", "setup-title");
    dialog.setAttribute("aria-describedby", "setup-description");
    const shell = el("div", "setup-shell");
    const header = el("header", "setup-header");
    const mark = el("div", "setup-mark");
    mark.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 9; i++) mark.append(el("i"));
    const heading = el("div", "setup-heading");
    heading.append(el("span", "setup-eyebrow", "DRIVE RECORDER / ROBOT WORKSHOP"));
    const title = el("h1", "", "Build your robot profile.");
    title.id = "setup-title";
    const description = note("Your PID. Your wiring. One repeatable setup.");
    description.id = "setup-description";
    heading.append(title, description);
    const headerActions = el("div", "setup-header-actions");
    const profileFile = el("input");
    profileFile.type = "file";
    profileFile.accept = ".json,application/json";
    profileFile.hidden = true;
    profileFile.addEventListener("change", async () => {
      const file = profileFile.files[0];
      profileFile.value = "";
      if (file) await importProfile(file);
    });
    const importButton = button("Import profile", () => profileFile.click(), "setup-quiet");
    const downloadButton = button("Download JSON", downloadProfile, "setup-quiet");
    const advancedButton = button("Advanced", () => switchMode(!advanced), "setup-quiet");
    advancedButton.id = "setup-advanced";
    advancedButton.setAttribute("aria-pressed", "false");
    const close = button("×", requestClose, "setup-close");
    close.setAttribute("aria-label", "Close robot setup");
    headerActions.append(importButton, downloadButton, advancedButton, close, profileFile);
    header.append(mark, heading, headerActions);

    const confirmBox = el("section", "setup-confirmation");
    confirmBox.hidden = true;
    confirmBox.setAttribute("role", "alert");
    const lock = el("fieldset", "setup-lock");
    const body = el("div", "setup-body");
    const rail = el("aside", "setup-rail");
    const tabs = el("div", "setup-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Robot setup steps");
    const narrow = window.matchMedia("(max-width: 780px)");
    const orientTabs = () => tabs.setAttribute("aria-orientation", !advanced || narrow.matches ? "horizontal" : "vertical");
    orientTabs();
    narrow.addEventListener("change", orientTabs);
    const tabButtons = STEPS.map(([name, detail], index) => {
      const tab = button("", () => goTo(index));
      tab.className = "setup-tab";
      tab.id = `setup-tab-${index}`;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", `setup-panel-${index}`);
      tab.append(el("span", "setup-step-number", String(index + 1).padStart(2, "0")));
      const copy = el("span", "setup-step-copy");
      copy.append(el("b", "", name), el("small", "", detail));
      tab.append(copy);
      tab.addEventListener("keydown", (event) => {
        const count = advanced ? STEPS.length : SIMPLE_STEPS.length;
        let target = index;
        if (["ArrowRight", "ArrowDown"].includes(event.key)) target = (index + 1) % count;
        else if (["ArrowLeft", "ArrowUp"].includes(event.key)) target = (index + count - 1) % count;
        else if (event.key === "Home") target = 0;
        else if (event.key === "End") target = count - 1;
        else return;
        event.preventDefault();
        goTo(target);
        tabButtons[target].focus();
      });
      tabs.append(tab);
      return tab;
    });
    const railFoot = el("div", "setup-rail-foot");
    const dirty = el("span", "setup-profile-status", "Saved profile");
    railFoot.append(el("span", "setup-eyebrow", "CONFIGURATION ONLY"), note("Saving changes the profile. Motor commands are never sent by this wizard."), dirty);
    rail.append(tabs, railFoot);
    const content = el("main", "setup-content");
    const alert = el("div", "setup-message");
    alert.hidden = true;
    const activity = el("div", "setup-activity");
    activity.setAttribute("role", "status");
    activity.hidden = true;
    const activityText = el("span");
    activity.append(el("span", "setup-spinner"), activityText);
    const panels = STEPS.map((_, index) => {
      const panel = el("section", "setup-panel");
      panel.id = `setup-panel-${index}`;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", `setup-tab-${index}`);
      panel.tabIndex = -1;
      panel.hidden = index !== 0;
      return panel;
    });
    content.append(alert, activity, ...panels);
    body.append(rail, content);
    lock.append(body);
    const footer = el("footer", "setup-footer");
    const progress = el("div", "setup-progress");
    const progressLabel = el("span", "setup-progress-label");
    const progressTrack = el("div", "setup-progress-track");
    const progressFill = el("span");
    progressTrack.append(progressFill);
    progress.append(progressLabel, progressTrack);
    const footActions = el("div", "setup-footer-actions");
    const previous = button("← Back", () => goTo(step - 1, true), "setup-quiet");
    const next = button("Continue →", async () => {
      if (!advanced) {
        if (!automaticReady() && !await inferAutomatic()) return;
        goTo(1, true);
        return;
      }
      const issues = validate().filter((issue) => issue.step === step);
      if (issues.length) { showIssues(issues, true); return; }
      goTo(step + 1, true);
    }, "btn-primary");
    next.id = "setup-next";
    const save = button("Save robot profile", saveProfile, "btn-primary");
    save.id = "setup-save";
    save.hidden = true;
    footActions.append(previous, next, save);
    footer.append(progress, footActions);
    shell.append(header, confirmBox, lock, footer);
    dialog.append(shell);
    document.body.append(dialog);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); requestClose(); });
    dialog.addEventListener("close", () => {
      // Ignore a previous opening's delayed close event after an immediate reopen.
      if (!dialog.open) invalidateSetupSession();
    });
    ui = { lock, title, description, advancedButton, confirmation: confirmBox, tabList: tabs, tabs: tabButtons, panels, content, message: alert, activity, activityText, importButton, downloadButton, close, previous, next, save, progressLabel, progressFill, dirty };
  }
  function stepTitle(index, title, description) {
    const panel = ui.panels[index];
    panel.replaceChildren();
    panel.append(el("span", "setup-eyebrow", `WORKSHOP / ${String(index + 1).padStart(2, "0")}`), el("h2", "setup-section-title", title), note(description, "setup-intro"));
    return panel;
  }
  function renderAll() {
    fields = new Map();
    startupControls = new Map();
    ui.sourceState = null;
    ui.detectedSummaries = [];
    updateModeChrome();
    if (advanced) { renderSource(); renderPorts(); renderCalibration(); renderFunctions(); renderStartup(); }
    else {
      ui.panels.slice(2).forEach((panel) => panel.replaceChildren());
      renderAutomaticSource(); renderPorts();
    }
    goTo(step);
  }
  function goTo(index, focus = false) {
    if (!loaded || busy) return;
    const count = advanced ? STEPS.length : SIMPLE_STEPS.length;
    step = Math.max(0, Math.min(count - 1, index));
    ui.tabs.forEach((tab, i) => {
      tab.classList.toggle("is-active", i === step);
      tab.setAttribute("aria-selected", String(i === step));
      tab.tabIndex = i === step ? 0 : -1;
      ui.panels[i].hidden = i !== step;
    });
    ui.previous.disabled = step === 0;
    ui.next.hidden = step === count - 1;
    ui.save.hidden = step !== count - 1;
    ui.progressLabel.textContent = `STEP ${step + 1} OF ${count}`;
    ui.progressFill.style.width = `${(step + 1) / count * 100}%`;
    if (advanced && step === REVIEW_STEP) renderReview();
    updateSimpleActions();
    ui.content.scrollTop = 0;
    if (focus) ui.panels[step].focus();
  }

  function updateModeChrome() {
    dialog.classList.toggle("setup-simple", !advanced);
    ui.title.textContent = advanced ? "Build your robot profile." : "Set up your robot.";
    ui.description.textContent = advanced ? "Your PID. Your wiring. One repeatable setup." : "Paste your PID. Pick your ports. Done.";
    ui.advancedButton.textContent = advanced ? "Simple setup" : "Advanced";
    ui.advancedButton.setAttribute("aria-pressed", String(advanced));
    ui.importButton.hidden = !advanced;
    ui.downloadButton.hidden = !advanced;
    ui.next.textContent = advanced ? "Continue →" : "Choose motor ports →";
    ui.save.textContent = advanced ? "Save robot profile" : "Save robot setup";
    ui.tabList.setAttribute("aria-orientation", !advanced || window.matchMedia("(max-width: 780px)").matches ? "horizontal" : "vertical");
    ui.tabs.forEach((tab, index) => {
      const descriptor = advanced ? STEPS[index] : SIMPLE_STEPS[index];
      tab.hidden = !descriptor;
      if (descriptor) {
        tab.querySelector(".setup-step-copy b").textContent = descriptor[0];
        tab.querySelector(".setup-step-copy small").textContent = descriptor[1];
      }
    });
  }
  function switchMode(value) {
    if (busy || !loaded || advanced === value) return;
    clearTimeout(inferTimer);
    inferSequence++;
    inferencePending = false;
    advanced = value;
    message();
    ui.confirmation.hidden = true;
    step = Math.min(step, 1);
    renderAll();
    if (!advanced) void inferAutomatic();
  }
  function canRetainProfile() {
    return profileSource !== null && profileSource === draft?.pid.source;
  }
  function refreshRetainedProfile() {
    inspectedSource = profileSource;
    const issues = validate();
    inferencePending = false;
    inferred = {
      source: draft.pid.source, ready: issues.length === 0, preserved: true,
      issues: issues.map((issue) => issue.text),
      notes: ["Your configured mappings, tuning, and original mission selections are kept until the Python source changes."],
    };
  }
  function automaticReady() {
    return !inferencePending && inferred?.ready === true && inferred.source === draft?.pid.source;
  }
  function updateSimpleActions() {
    if (!ui || advanced) return;
    const disabled = busy || !loaded || !automaticReady();
    ui.next.disabled = disabled;
    ui.save.disabled = disabled;
  }
  function issueText(issue) {
    if (typeof issue === "string") return issue;
    if (plain(issue)) return String(issue.message || issue.reason || issue.detail || JSON.stringify(issue));
    return String(issue);
  }
  function sourceEdited(source, filename) {
    if (source === draft.pid.source) return;
    draft.pid.source = source;
    draft.pid.name = source.trim() ? (filename ? filename.replace(/\.py$/i, "").slice(0, 100) : "Custom PID") : DEFAULT_PID.name;
    // Invalidate in-flight requests immediately; a slower previous paste may finish later.
    inferSequence++;
    clearTimeout(inferTimer);
    inferred = null;
    inferencePending = true;
    changed();
    updateAutomaticReadout();
    if (!canRetainProfile()) inferTimer = setTimeout(() => { void inferAutomatic(); }, 300);
  }
  async function inferAutomatic() {
    clearTimeout(inferTimer);
    if (advanced || !loaded || !dialog.open) return false;
    if (canRetainProfile()) {
      refreshRetainedProfile();
      updateAutomaticReadout();
      return inferred.ready;
    }
    if (automaticReady()) return true;
    const source = draft.pid.source;
    const sequence = ++inferSequence, generation = epoch;
    inferencePending = true;
    inferred = null;
    updateAutomaticReadout();
    try {
      if (source.length > MAX_SOURCE_CHARACTERS) throw new Error("PID source must be 200,000 characters or fewer.");
      const result = await api("pid_infer", { source });
      if (generation !== epoch || sequence !== inferSequence || advanced || source !== draft.pid.source) return false;
      const errors = Array.isArray(result?.errors) ? result.errors.map(issueText) : result?.errors ? [issueText(result.errors)] : [];
      const issues = [...new Set([...(Array.isArray(result?.issues) ? result.issues.map(issueText) : []), ...errors])];
      if (result?.ready !== true && issues.length && (!plain(result.values) || !plain(result.values.pid) || !plain(result.analysis))) {
        inferred = { source, ready: false, issues, notes: [] };
        inspectedSource = null;
        return false;
      }
      if (!plain(result) || !plain(result.values) || !plain(result.values.pid)) throw new Error("The app returned an incomplete automatic PID result. Restart the launcher and try again.");
      const found = normalizeAnalysis(result.analysis);
      const name = draft.pid.name || (source ? "Custom PID" : DEFAULT_PID.name);
      const pid = normalizeSettings({ pid: { ...cleanObject(result.values.pid), source, name } }).pid;
      // Replace derived controller state wholesale. Actual robot wiring and startup are user-owned.
      draft.pid = pid;
      draft.pid.constants = cleanObject(result.values.pid.constants || {});
      draft.calibration = { ...(savedDraft?.calibration || {}), ...cleanObject(result.values.calibration || {}) };
      if (finite(result.values.attachments?.att_max_deg)) draft.attachments.att_max_deg = result.values.attachments.att_max_deg;
      else draft.attachments.att_max_deg = savedDraft?.attachments.att_max_deg ?? 1000;
      draft.simulator = { ...(savedDraft?.simulator || {}), ...cleanObject(result.values.simulator || {}) };
      analysis = found;
      inspectedSource = source;
      profileSource = null;
      inferred = {
        source, ready: result.ready === true && errors.length === 0,
        issues,
        notes: Array.isArray(result.notes) ? result.notes.map(issueText) : [],
      };
      if (!inferred.ready && !inferred.issues.length) inferred.issues.push("This PID could not be read automatically. Check that the complete Python controller was pasted or uploaded.");
      return inferred.ready;
    } catch (error) {
      if (generation === epoch && sequence === inferSequence && !advanced) {
        inferred = { source, ready: false, issues: [error.message || String(error)], notes: [] };
        inspectedSource = null;
      }
      return false;
    } finally {
      if (generation === epoch && sequence === inferSequence && !advanced) {
        inferencePending = false;
        updateAutomaticReadout();
      }
    }
  }
  function renderAutomaticSource() {
    const panel = stepTitle(0, "Your PID. We’ll read the rest.", "Paste your Python PID or upload its file. Functions, argument order, units, and tuning values are detected automatically.");
    const tools = el("div", "setup-toolbar");
    const fileInput = el("input");
    fileInput.id = "setup-auto-file";
    fileInput.type = "file";
    fileInput.accept = ".py,text/x-python";
    fileInput.hidden = true;
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      fileInput.value = "";
      if (!file) return;
      if (!/\.py$/i.test(file.name)) { message("Choose a Python source file ending in .py.", true); return; }
      if (file.size > MAX_FILE_BYTES) { message("Choose a Python file smaller than 2 MB.", true); return; }
      const generation = epoch, sequence = ++inferSequence;
      clearTimeout(inferTimer);
      setBusy(true, "Reading Python file…");
      try {
        const source = await file.text();
        if (generation !== epoch || sequence !== inferSequence) return;
        if (!source.trim()) throw new Error("This file is empty. Upload your complete PID controller, or use the built-in PID.");
        message();
        sourceEdited(source, file.name);
        fields.get("setup-auto-source").input.value = source;
      } catch (error) { if (generation === epoch) failure(error); }
      finally {
        if (generation === epoch) {
          setBusy(false);
          if (inferencePending) void inferAutomatic();
        }
      }
    });
    const upload = button("Upload Python file", () => fileInput.click());
    upload.id = "setup-auto-upload";
    const builtIn = button("Use built-in PID", () => {
      message();
      fields.get("setup-auto-source").input.value = "";
      sourceEdited("");
      void inferAutomatic();
    }, "setup-quiet");
    builtIn.id = "setup-auto-builtin";
    tools.append(upload, builtIn, fileInput);
    const textarea = el("textarea", "setup-source-editor setup-auto-editor");
    textarea.rows = 11;
    textarea.maxLength = MAX_SOURCE_CHARACTERS;
    textarea.spellcheck = false;
    textarea.autocapitalize = "off";
    textarea.value = draft.pid.source;
    textarea.placeholder = "# Built-in SPIKE PID is selected.\n# Paste your Python PID here to use your own controller.";
    textarea.addEventListener("input", () => { message(); sourceEdited(textarea.value); });
    panel.append(tools, field("Python PID", textarea, "setup-auto-source", 0, "Leave this empty to use the built-in controller. Your Python is read, not executed."));
    ui.autoStatus = el("p", "setup-auto-status");
    ui.autoStatus.id = "setup-auto-status";
    ui.autoStatus.setAttribute("role", "status");
    ui.autoStatus.setAttribute("aria-live", "polite");
    panel.append(ui.autoStatus, detectedSummary("setup-auto-detected"));
    updateAutomaticReadout();
  }
  function detectedSummary(id) {
    const summary = el("section", "setup-detected");
    summary.id = id;
    summary.setAttribute("aria-label", "Automatically detected PID settings");
    ui.detectedSummaries.push(summary);
    return summary;
  }
  function updateAutomaticReadout() {
    if (advanced || !draft) return;
    const ready = automaticReady();
    const problems = inferred?.source === draft.pid.source ? inferred.issues : [];
    if (ui.autoStatus) {
      ui.autoStatus.dataset.ready = String(ready);
      ui.autoStatus.classList.toggle("is-reading", inferencePending);
      ui.autoStatus.classList.toggle("is-error", !inferencePending && problems.length > 0);
      ui.autoStatus.textContent = inferencePending ? "Reading your PID automatically…" : ready ? `${draft.pid.name} · Ready. ${inferred.preserved ? "Configured PID settings preserved." : "Settings detected automatically."}` : "PID needs attention before it can be saved.";
    }
    const sourceField = fields.get("setup-auto-source");
    if (sourceField) {
      sourceField.error.hidden = inferencePending || !problems.length;
      sourceField.error.textContent = problems.join(" ");
      if (!sourceField.error.hidden) sourceField.input.setAttribute("aria-invalid", "true");
      else sourceField.input.removeAttribute("aria-invalid");
    }
    for (const summary of ui.detectedSummaries || []) {
      summary.replaceChildren();
      summary.dataset.ready = String(ready);
      if (inferencePending || !inferred) {
        summary.append(note("Functions, units, and tuning are being read from your source."));
        continue;
      }
      if (!ready) {
        summary.append(el("b", "", "Could not finish reading this PID"));
        const issues = el("ul", "setup-infer-issues");
        problems.forEach((problem) => issues.append(el("li", "", problem)));
        summary.append(issues);
        continue;
      }
      const header = el("div", "setup-detected-header");
      header.append(el("b", "", inferred.preserved ? "Your configured PID" : "Read from your PID"), el("span", "", inferred.preserved ? "PRESERVED" : "AUTOMATIC"));
      const grid = el("dl", "setup-detected-grid");
      const unit = { cm: "Centimeters", degrees: "Motor degrees", rotations: "Motor rotations" }[draft.pid.distance_unit] || draft.pid.distance_unit;
      const stats = [
        ["Distance / speed", `${unit} · ${draft.pid.speed_unit === "percent" ? "Percent" : "Degrees / second"}`],
        ["Turns", draft.pid.turn_mode === "relative" ? "Relative angle" : "Absolute heading"],
        finite(analysis.constants.KP_REVERSE)
          ? ["Forward / reverse gain", `${draft.calibration.KP_DRIVE ?? "—"} / ${analysis.constants.KP_REVERSE}`]
          : ["Drive P / I / D", ["KP_DRIVE", "KI_DRIVE", "KD_DRIVE"].map((key) => draft.calibration[key] ?? "—").join(" / ")],
        ["Wheel calibration", `${draft.calibration.DEG_PER_CM ?? "—"}° / cm`],
      ];
      for (const [label, value] of stats) {
        const item = el("div");
        item.append(el("dt", "", label), el("dd", "", value));
        grid.append(item);
      }
      summary.append(header, grid);
      const functions = FUNCTIONS.filter(([role]) => draft.pid.functions[role]).map(([role, label]) => `${label}: ${draft.pid.functions[role]}`);
      summary.append(note(functions.join(" · "), "setup-detected-functions"));
      const details = el("details", "setup-detected-details");
      details.append(el("summary", "", `${Object.keys(analysis.constants).length} source constants detected`));
      const constants = el("dl", "setup-review-constants");
      for (const [key, value] of Object.entries(analysis.constants)) {
        const row = el("div");
        row.append(el("dt", "", key), el("dd", "", value));
        constants.append(row);
      }
      details.append(constants);
      summary.append(details);
      for (const text of inferred.notes) summary.append(note(text, "setup-infer-note"));
      if (summary.id === "setup-auto-review") {
        const translations = ROLES.map((role) => `${displayRole(role)}: ${draft.pid.source_ports[role.key]} → ${desiredPort(role)}`).join(" · ");
        summary.append(note(`Original PID → your robot: ${translations}`, "setup-detected-wiring"));
        summary.append(note("Attachment startup keeps your configured settings. Advanced contains the optional startup controls.", "setup-infer-note"));
      }
    }
    updateSimpleActions();
  }

  function renderSource() {
    const panel = stepTitle(0, "Start with your PID.", "Keep the built-in controller, or bring the Python file your team already trusts. Inspection reads its structure without running it.");
    const profileName = textInput(draft.pid.name, (value) => { draft.pid.name = value; });
    panel.append(field("Robot profile name", profileName, "setup-name", 0, "This name travels with your downloaded profile."));
    const sourceCard = card("Controller source");
    const tools = el("div", "setup-toolbar");
    const fileInput = el("input");
    fileInput.type = "file";
    fileInput.accept = ".py,text/x-python";
    fileInput.hidden = true;
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      fileInput.value = "";
      if (!file) return;
      if (!/\.py$/i.test(file.name)) { message("Choose a Python source file ending in .py.", true); return; }
      if (file.size > MAX_FILE_BYTES) { message("The Python file is too large. Choose a file smaller than 2 MB.", true); return; }
      const generation = epoch;
      setBusy(true, "Reading Python source…");
      try {
        const text = await file.text();
        if (generation !== epoch) return;
        if (!text.trim()) throw new Error("This Python file is empty. Choose a PID source file containing functions.");
        draft.pid.source = text;
        if (draft.pid.name === DEFAULT_PID.name) draft.pid.name = file.name.replace(/\.py$/i, "").slice(0, 100);
        changed();
        message(`Loaded ${file.name}. Inspect the source to detect functions, ports, and constants.`);
      } catch (error) { if (generation === epoch) failure(error); }
      finally {
        if (generation === epoch) { setBusy(false); renderSource(); }
      }
    });
    const upload = button("Upload .py", () => fileInput.click());
    const builtIn = button("Restore built-in PID defaults", () => {
      confirmation("Restore the built-in controller?", "This replaces the pasted source, function mapping, original wiring, and PID calibration. Your named robot, desired wiring, and startup settings are kept.", "Restore built-in PID", () => inspectSource("", true));
    }, "setup-quiet");
    tools.append(upload, builtIn, fileInput);
    const textarea = el("textarea", "setup-source-editor");
    textarea.rows = 12;
    textarea.spellcheck = false;
    textarea.autocapitalize = "off";
    textarea.maxLength = MAX_SOURCE_CHARACTERS;
    textarea.value = draft.pid.source;
    textarea.placeholder = "# Built-in SPIKE PID is selected.\n# Paste your complete Python PID source here to customize.\n\ndef gyroDrive(distance, speed, heading):\n    …";
    textarea.addEventListener("input", () => { draft.pid.source = textarea.value; changed(); });
    const sourceField = field("Python PID source", textarea, "setup-source", 0, "An empty editor uses the built-in file unchanged. Pasted or uploaded source is stored inside this profile.");
    const inspectRow = el("div", "setup-inspect-row");
    const inspect = button("Inspect source →", () => inspectSource(draft.pid.source), "btn-primary");
    const sourceState = el("span", "setup-source-state");
    const fresh = inspectedSource === draft.pid.source;
    sourceState.textContent = fresh ? `${analysis.functions.length} functions inspected` : "Source changed · inspect to continue";
    sourceState.classList.toggle("is-stale", !fresh);
    ui.sourceState = sourceState;
    inspectRow.append(inspect, sourceState);
    sourceCard.append(tools, sourceField, inspectRow);
    panel.append(sourceCard);
    if (analysis && fresh) {
      const inventory = el("div", "setup-inventory");
      [[analysis.functions.length, "functions"], [Object.keys(analysis.constants).length, "numeric constants"], [analysis.ports.join(" · ") || "—", "source ports"]].forEach(([value, label]) => {
        const cell = el("div");
        cell.append(el("b", "", value), el("span", "", label));
        inventory.append(cell);
      });
      panel.append(inventory);
      appendWarnings(panel);
    }
    if (!draft.pid.source && effectiveSource) {
      const details = el("details", "setup-details");
      details.append(el("summary", "", "View the active built-in source"), el("pre", "setup-source-preview", effectiveSource));
      panel.append(details);
    }
  }
  async function inspectSource(source, resetBuiltIn = false) {
    if (busy) return;
    if (source.length > MAX_SOURCE_CHARACTERS) { message("PID source must be 200,000 characters or fewer.", true); return; }
    const generation = epoch;
    let inspectionError;
    setBusy(true, "Inspecting functions, ports, and calibration constants…");
    message();
    try {
      const found = await analyzeController(source);
      if (generation !== epoch) return;
      const different = source !== inspectedSource;
      if (resetBuiltIn) {
        const name = draft.pid.name;
        draft.pid = clone(DEFAULT_PID);
        draft.pid.name = name;
        effectiveSource = builtInSource;
      }
      draft.pid.source = source;
      analysis = found;
      if (different || resetBuiltIn) {
        draft.pid.constants = {};
        useSourceConstants();
        adoptDetectedPorts();
        suggestFunctions();
        // Setup/initialization calls stay intact. Only mission-like calls default to disabled.
        draft.pid.startup_calls = found.startup_calls.filter((name) => /^(?:run\d*|mission\w*|main)$/i.test(name));
      }
      inspectedSource = source;
      changed();
      message(different ? "Source inspected. Detected calibration values and original wiring were loaded; review the function suggestions before saving." : "Inspection complete. Your current mappings and calibration have been kept.");
    } catch (error) { inspectionError = error; }
    finally {
      if (generation === epoch) {
        setBusy(false);
        renderAll();
        if (inspectionError) {
          failure(inspectionError);
          const sourceField = fields.get("setup-source");
          sourceField.input.setAttribute("aria-invalid", "true");
          sourceField.error.textContent = inspectionError.message || String(inspectionError);
          sourceField.error.hidden = false;
        }
      }
    }
  }
  async function analyzeController(source) {
    // Empty source identifies the built-in file. Older servers need the cached file text.
    const found = normalizeAnalysis(await api("pid_analyze", { source }));
    if (!source && !found.functions.length && (builtInSource || effectiveSource)) return normalizeAnalysis(await api("pid_analyze", { source: builtInSource || effectiveSource }));
    if (!source && !found.functions.length) throw new Error("The app could not inspect the built-in PID. Update or restart the launcher, then restore the built-in controller again.");
    return found;
  }
  function useSourceConstants() {
    for (const [key, value] of Object.entries(analysis.constants)) {
      if (own(CALIBRATION, key)) draft.calibration[key] = value;
      else if (key === "ATT_MAX_DEG") draft.attachments.att_max_deg = value;
      else delete draft.pid.constants[key];
    }
  }
  function adoptDetectedPorts() {
    const aliases = { left: ["left", "left_port", "left_drive"], right: ["right", "right_port", "right_drive"], attachment_1: ["attachment_1", "att1", "att1_port"], attachment_2: ["attachment_2", "att2", "att2_port"] };
    for (const role of ROLES) {
      const alias = aliases[role.key].find((key) => PORTS.includes(analysis.source_ports[key]));
      if (alias) draft.pid.source_ports[role.key] = analysis.source_ports[alias];
    }
  }

  function desiredPort(role) { return draft[role.section][role.port]; }
  function displayRole(role) { return role.name ? draft.attachments[role.name] || role.label : role.label; }
  function assignPort(role, port) {
    const previous = desiredPort(role);
    const occupied = ROLES.find((other) => other.key !== role.key && desiredPort(other) === port);
    if (occupied) draft[occupied.section][occupied.port] = previous;
    draft[role.section][role.port] = port;
    changed();
    refreshPorts();
    ui.portAnnouncement.textContent = occupied ? `${displayRole(role)} is now on ${port}; ${displayRole(occupied)} moved to ${previous}.` : `${displayRole(role)} is now on port ${port}.`;
  }
  function renderPorts() {
    const panel = stepTitle(1, advanced ? "Give every motor a home." : "Where are your motors plugged in?", "Select a motor, then choose its port on the hub. Occupied ports swap together. Save when these match your robot.");
    const layout = el("div", "setup-wiring-layout");
    const diagram = el("section", "setup-hub-board");
    diagram.append(el("span", "setup-eyebrow", "DESIRED ROBOT WIRING"));
    const hub = el("div", "setup-hub");
    const core = el("div", "setup-hub-core");
    const matrix = el("div", "setup-led-matrix");
    matrix.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 25; i++) matrix.append(el("i", [2, 6, 7, 8, 10, 12, 14, 17, 22].includes(i) ? "on" : ""));
    core.append(el("span", "setup-hub-brand", "SPIKE"), matrix, el("span", "setup-hub-button"), el("span", "setup-hub-label", "TOP VIEW"));
    hub.append(core);
    const portButtons = new Map();
    PORTS.forEach((port, i) => {
      const control = button("", () => assignPort(ROLES.find((role) => role.key === activeRole), port));
      control.className = `setup-port setup-port-${port.toLowerCase()}`;
      control.style.gridRow = String(Math.floor(i / 2) + 1);
      control.style.gridColumn = i % 2 ? "3" : "1";
      control.append(el("b", "setup-port-letter", port), el("span", "setup-port-assignment"));
      control.addEventListener("keydown", (event) => {
        let target;
        if (event.key === "ArrowRight") target = i % 2 === 0 ? i + 1 : i;
        else if (event.key === "ArrowLeft") target = i % 2 === 1 ? i - 1 : i;
        else if (event.key === "ArrowDown") target = (i + 2) % 6;
        else if (event.key === "ArrowUp") target = (i + 4) % 6;
        else return;
        event.preventDefault();
        portButtons.get(PORTS[target]).focus();
      });
      portButtons.set(port, control);
      hub.append(control);
    });
    const announcement = note("", "setup-port-announcement");
    announcement.setAttribute("aria-live", "polite");
    diagram.append(hub, note("Select a motor on the right. Choose A–F here.", "setup-hub-instruction"), announcement);
    const motors = el("div", "setup-motor-list");
    const motorControls = new Map();
    for (const role of ROLES) {
      const motor = el("section", `setup-motor setup-motor-${role.key}`);
      const choose = button("", () => { activeRole = role.key; refreshPorts(); });
      choose.className = "setup-motor-choice";
      choose.setAttribute("aria-pressed", String(role.key === activeRole));
      const roleCopy = el("span", "setup-motor-copy");
      const title = el("b", "", advanced ? role.label : displayRole(role));
      roleCopy.append(title, el("small", "", role.name ? "Attachment motor" : "Drive motor"));
      const badge = el("span", "setup-motor-port", desiredPort(role));
      choose.append(el("span", "setup-motor-icon", role.short), roleCopy, badge);
      const controls = el("div", "setup-motor-controls");
      const portSelect = select(PORTS.map((p) => [p, `Port ${p}`]), desiredPort(role), (port) => assignPort(role, port));
      controls.append(field("Motor port", portSelect, `setup-port-${role.key}`, 1));
      if (advanced) {
        const inverted = check("Invert direction", draft[role.section][role.invert], (value) => { draft[role.section][role.invert] = value; }, "setup-switch");
        inverted.firstChild.setAttribute("role", "switch");
        inverted.firstChild.setAttribute("aria-label", `Invert ${role.label.toLowerCase()} direction`);
        controls.append(inverted);
      }
      motor.append(choose);
      if (advanced && role.name) {
        motor.append(field("Attachment name", textInput(draft.attachments[role.name], (value) => { draft.attachments[role.name] = value; refreshPorts(); }, 60), `setup-name-${role.key}`, 1));
      }
      motor.append(controls);
      if (advanced && role.name) motor.append(attachmentStartup(role.key === "attachment_1" ? 1 : 2, 1));
      motorControls.set(role.key, { motor, choose, portSelect, badge });
      motors.append(motor);
    }
    layout.append(diagram, motors);
    panel.append(layout);
    if (!advanced) {
      panel.append(detectedSummary("setup-auto-review"));
      ui.portButtons = portButtons;
      ui.motorControls = motorControls;
      ui.portAnnouncement = announcement;
      refreshPorts();
      return;
    }
    const original = card("Original PID wiring", "These are the ports written in your original Python file, before any rewiring. They are remapped to the desired ports above only on export. Changing the robot wiring does not change this map.");
    original.classList.add("setup-original-wiring");
    const sourceGrid = el("div", "setup-grid setup-grid-four");
    for (const role of ROLES) {
      sourceGrid.append(field(role.label, select(PORTS.map((p) => [p, `Source ${p}`]), draft.pid.source_ports[role.key], (port) => { draft.pid.source_ports[role.key] = port; refreshPorts(); }), `setup-original-${role.key}`, 1));
    }
    const detected = Object.entries(analysis.source_ports).filter(([, value]) => PORTS.includes(value)).map(([key, value]) => `${key}: ${value}`).join(" · ");
    original.append(sourceGrid, note(detected ? `Detected in source: ${detected}` : "No original wiring was detected automatically. Match these ports to the original source."));
    panel.append(original);
    ui.portButtons = portButtons;
    ui.motorControls = motorControls;
    ui.portAnnouncement = announcement;
    refreshPorts();
  }
  function refreshPorts() {
    if (!ui.portButtons || !draft) return;
    const selected = ROLES.find((role) => role.key === activeRole);
    for (const [port, control] of ui.portButtons) {
      const role = ROLES.find((item) => desiredPort(item) === port);
      control.classList.toggle("is-assigned", Boolean(role));
      control.classList.toggle("is-selected", port === desiredPort(selected));
      control.dataset.role = role?.key || "free";
      control.querySelector(".setup-port-assignment").textContent = role ? displayRole(role) : "Available";
      control.setAttribute("aria-pressed", String(port === desiredPort(selected)));
      control.setAttribute("aria-label", `Port ${port}, ${role ? displayRole(role) : "available"}. Assign ${displayRole(selected)}${role && role.key !== selected.key ? " and swap ports" : ""}.`);
    }
    for (const role of ROLES) {
      const control = ui.motorControls.get(role.key);
      control.motor.classList.toggle("is-selected", role.key === activeRole);
      control.choose.setAttribute("aria-pressed", String(role.key === activeRole));
      control.choose.setAttribute("aria-label", `Select ${displayRole(role)} for port assignment`);
      control.portSelect.value = desiredPort(role);
      control.badge.textContent = desiredPort(role);
    }
    refreshStartup();
    if (!advanced) updateAutomaticReadout();
  }

  function attachmentStartup(index, panelStep) {
    const section = el("div", "setup-attachment-startup");
    const modeKey = `att${index}_mode`, positionKey = `att${index}_position`;
    const mode = select(STARTUP_MODES, draft.startup[modeKey], (value) => { draft.startup[modeKey] = value; refreshStartup(); });
    const position = el("input", "setup-number");
    position.type = "number";
    position.step = "any";
    position.min = "0";
    position.max = "359";
    position.required = true;
    position.value = finite(draft.startup[positionKey]) ? draft.startup[positionKey] : "";
    position.addEventListener("input", () => {
      draft.startup[positionKey] = position.value === "" ? NaN : position.valueAsNumber;
      changed();
      refreshStartup(position);
    });
    section.append(field("At route startup", mode, `setup-startup-${index}-mode-${panelStep}`, panelStep));
    const target = field("Absolute shaft angle · °", position, `setup-startup-${index}-position-${panelStep}`, panelStep, "0–359° on the motor’s absolute encoder.");
    section.append(target);
    const explanation = note("", "setup-startup-explanation");
    section.append(explanation);
    startupControls.set(`${index}-${panelStep}`, { index, mode, position, target, explanation });
    return section;
  }
  function startupDescription(index) {
    const mode = draft.startup[`att${index}_mode`];
    if (mode === "none") return "Leave position and encoder unchanged.";
    if (mode === "zero") return "Mark the current position as zero. No physical movement.";
    return `Move to ${draft.startup[`att${index}_position`]}° absolute shaft angle, then mark that position as zero.`;
  }
  function refreshStartup(editing) {
    for (const control of startupControls.values()) {
      const mode = draft.startup[`att${control.index}_mode`];
      const value = draft.startup[`att${control.index}_position`];
      const invalid = !finite(value) || value < 0 || value > 359;
      control.mode.value = mode;
      control.position.disabled = mode !== "absolute" && !invalid;
      control.target.hidden = mode !== "absolute" && !invalid;
      if (control.position !== editing) {
        control.position.value = finite(value) ? value : "";
      }
      control.explanation.textContent = startupDescription(control.index);
      control.explanation.classList.toggle("will-move", mode === "absolute");
    }
    for (let index = 1; index <= 2; index++) {
      const heading = document.getElementById(`setup-startup-title-${index}`);
      if (heading) heading.textContent = `${draft.attachments[`att${index}_name`]} · port ${draft.attachments[`att${index}_port`]}`;
    }
  }
  function renderStartup() {
    const panel = stepTitle(4, "Start from a known position.", "These actions run for both configured attachments before the exported route, including attachments that the route never uses. Saving this profile does not run them.");
    for (let index = 1; index <= 2; index++) {
      const item = card(`${draft.attachments[`att${index}_name`]} · port ${draft.attachments[`att${index}_port`]}`);
      item.firstChild.id = `setup-startup-title-${index}`;
      item.append(attachmentStartup(index, 4));
      panel.append(item);
    }
    const movement = card("Startup movement settings", "Absolute positioning uses the motor’s shaft encoder, not a mechanical homing stop. Zero-only mode changes the encoder reference without moving the attachment.");
    const grid = el("div", "setup-grid");
    grid.append(
      numberField("startup-speed", "Startup speed · %", draft.startup.speed, (value) => { draft.startup.speed = value; }, [1, 100], "Used only when moving to an absolute angle.", 4),
      numberField("startup-timeout", "Positioning timeout · ms", draft.startup.timeout_ms, (value) => { draft.startup.timeout_ms = value; }, [250, 60000], "Maximum time allowed for each attachment.", 4),
    );
    fields.get("setup-constant-startup-timeout").input.step = "1";
    movement.append(grid, check("Skip missing attachment motors", draft.startup.skip_missing, (value) => { draft.startup.skip_missing = value; }, "setup-skip-missing"));
    panel.append(movement);
    refreshStartup();
  }

  function renderCalibration() {
    const panel = stepTitle(2, "Tune the numbers.", "Known calibration values stay in sync with the recorder. Every other numeric constant found in your source can be overridden here.");
    const toolbar = el("div", "setup-toolbar setup-calibration-tools");
    toolbar.append(button("Use detected source values", () => { useSourceConstants(); changed(); renderCalibration(); message("Detected source values loaded into calibration. Review them before saving."); }, "setup-quiet"));
    panel.append(toolbar);
    const base = card("Motion calibration");
    const grid = el("div", "setup-grid");
    for (const [key, spec] of Object.entries(CALIBRATION)) {
      const original = analysis.constants[key];
      const hint = `${key}${finite(original) ? ` · source: ${original}` : " · recorder calibration"}`;
      grid.append(numberField(key, spec[0], draft.calibration[key], (value) => {
        draft.calibration[key] = value;
        delete draft.pid.constants[key];
      }, spec.slice(1, 3), hint));
    }
    const attachment = draft.attachments.att_max_deg;
    grid.append(numberField("ATT_MAX_DEG", "Attachment motor ceiling · °/s", attachment, (value) => {
      draft.attachments.att_max_deg = value;
      delete draft.pid.constants.ATT_MAX_DEG;
    }, [100, 1100], `ATT_MAX_DEG${finite(analysis.constants.ATT_MAX_DEG) ? ` · source: ${analysis.constants.ATT_MAX_DEG}` : " · attachment calibration"}`));
    base.append(grid);
    panel.append(base);
    const custom = card("Source constants", "These values are saved as PID overrides; the original source text stays intact.");
    const customGrid = el("div", "setup-grid");
    const keys = [...new Set([...Object.keys(analysis.constants), ...Object.keys(draft.pid.constants)])].filter((key) => !own(CALIBRATION, key) && key !== "ATT_MAX_DEG").sort();
    for (const key of keys) {
      const value = own(draft.pid.constants, key) ? draft.pid.constants[key] : analysis.constants[key];
      customGrid.append(numberField(key, key, value, (number) => { draft.pid.constants[key] = number; }, null,
        own(analysis.constants, key) ? `Source: ${analysis.constants[key]}` : "Not detected in the current source; remove this override or inspect the source."));
      if (!own(analysis.constants, key)) {
        customGrid.lastChild.append(button("Remove override", () => { delete draft.pid.constants[key]; changed(); renderCalibration(); }, "setup-quiet btn-small"));
      }
    }
    if (!keys.length) custom.append(note("No additional numeric constants were detected."));
    else custom.append(customGrid);
    panel.append(custom);
    const units = card("Controller units", "Choose the units your mapped functions accept. The recorder converts its values at the call boundary.");
    const unitGrid = el("div", "setup-grid setup-grid-three");
    unitGrid.append(
      field("Distance", select([["cm", "Centimeters (cm)"], ["degrees", "Motor degrees (°)"], ["rotations", "Motor rotations"]], draft.pid.distance_unit, (v) => { draft.pid.distance_unit = v; }), "setup-distance-unit", 2),
      field("Speed", select([["percent", "Percent (%)"], ["dps", "Degrees / second"]], draft.pid.speed_unit, (v) => { draft.pid.speed_unit = v; }), "setup-speed-unit", 2),
      field("Turn heading", select([["absolute", "Absolute heading"], ["relative", "Relative angle"]], draft.pid.turn_mode, (v) => { draft.pid.turn_mode = v; }), "setup-turn-mode", 2),
    );
    units.append(unitGrid);
    panel.append(units);
  }
  function functionFor(role) { return analysis.functions.find((fn) => fn.name === draft.pid.functions[role]); }
  function inferredToken(name, role) {
    const key = name.replace(/([a-z])([A-Z])/g, "$1_$2").toLowerCase();
    if (/tolerance|(?:^|_)tol(?:_|$)/.test(key)) return "";
    if (key === "p" && ["attachment", "reset_attachment"].includes(role)) return "port";
    if (/timeout|time_limit/.test(key)) return "timeout";
    if (/direction|^dir$/.test(key)) return "direction";
    if (/port|^motor$|^attachment$/.test(key)) return "port";
    if (/speed|velocity|^power$|^pct$/.test(key)) return "speed";
    if (/position|^pos$/.test(key)) return "position";
    if (/distance|^dist$|^cm$|^mm$/.test(key)) return "distance";
    if (/heading|yaw/.test(key)) return "heading";
    if (/target|angle/.test(key)) return role === "attachment" ? "position" : "heading";
    if (/degree/.test(key)) return role === "attachment" ? "position" : role.includes("drive") ? "distance" : "heading";
    return "";
  }
  function suggestedArguments(fn, role) {
    let trailingDefaults = false;
    const used = new Set();
    return fn.parameters.map((parameter) => {
      const token = inferredToken(parameter.name, role);
      const supported = ROLE_TOKENS[role].includes(token) && !used.has(token);
      if (!parameter.required && (!supported || trailingDefaults)) { trailingDefaults = true; return ""; }
      if (supported) used.add(token);
      return supported ? token : "";
    });
  }
  function suggestFunctions() {
    const aliases = {
      drive: ["gyrodrive", "drivestraight", "straight", "drive"], slow_drive: ["gyrodriveslow", "driveslow", "slowdrive"],
      turn: ["doubleturn", "gyroturn", "turnto", "turn"], reset_gyro: ["resetgyro", "resetyaw", "zerogyro"],
      get_yaw: ["getyaw", "getheading", "readyaw"], attachment: ["attachmentto", "moveattachment", "attachment"],
      reset_attachment: ["resetattachment", "zeroattachment"],
    };
    for (const [role] of FUNCTIONS) {
      const current = functionFor(role);
      const found = current || analysis.functions.find((fn) => aliases[role].includes(fn.name.replace(/_/g, "").toLowerCase()));
      draft.pid.functions[role] = found?.name || "";
      draft.pid.arguments[role] = found ? suggestedArguments(found, role) : [];
    }
  }
  function renderFunctions() {
    const panel = stepTitle(3, "Connect the commands.", "Map recorder actions to the functions in your source, then choose the value passed to each parameter. Parameters are passed in source order.");
    const tokenLegend = el("div", "setup-token-legend");
    TOKENS.forEach((token) => tokenLegend.append(el("code", "", token)));
    panel.append(tokenLegend, note("Optional trailing parameters can use their Python defaults. Once a default is selected, every following parameter must also use its default."));
    for (const [role, label, description] of FUNCTIONS) {
      const mapping = card(label, description);
      mapping.classList.add("setup-mapping");
      const options = [["", "Not supported by this PID"], ...analysis.functions.map((fn) => [fn.name, `${fn.async ? "async " : ""}${fn.name}(${fn.parameters.map((p) => p.name).join(", ")})`])];
      const current = draft.pid.functions[role];
      if (current && !analysis.functions.some((fn) => fn.name === current)) options.push([current, `${current} · not found in source`]);
      const functionSelect = select(options, current, (name) => {
        draft.pid.functions[role] = name;
        const found = functionFor(role);
        draft.pid.arguments[role] = found ? suggestedArguments(found, role) : [];
        renderFunctions();
        fields.get(`setup-function-${role}`)?.input.focus();
      });
      mapping.append(field("Python function", functionSelect, `setup-function-${role}`, 3));
      const fn = functionFor(role);
      if (fn) {
        const args = Array.isArray(draft.pid.arguments[role]) ? draft.pid.arguments[role] : [];
        const argGrid = el("div", "setup-arguments");
        fn.parameters.forEach((parameter, index) => {
          const choices = [["", parameter.required ? "Choose a value…" : `Use default (${formatDefault(parameter.default)})`], ...ROLE_TOKENS[role].map((token) => [token, token])];
          if (args[index] && !ROLE_TOKENS[role].includes(args[index])) choices.push([args[index], `${args[index]} · unsupported value`]);
          const tokenSelect = select(choices, args[index] || "", (value) => {
            const updated = [...(draft.pid.arguments[role] || [])];
            while (updated.length <= index) updated.push("");
            updated[index] = value;
            draft.pid.arguments[role] = updated;
            updateSignature(role);
          });
          tokenSelect.required = parameter.required;
          argGrid.append(field(`${index + 1}. ${parameter.name}`, tokenSelect, `setup-argument-${role}-${index}`, 3, parameter.required ? "Required parameter" : `Optional · default ${formatDefault(parameter.default)}`));
        });
        mapping.append(argGrid);
        const signature = el("code", "setup-call-preview");
        signature.id = `setup-signature-${role}`;
        mapping.append(signature);
        if (!fn.parameters.length) mapping.append(note("No parameters. This function is called without arguments."));
        if (fn.async) mapping.append(note("Async function detected. Its call style is handled by the exporter.", "setup-async-note"));
      } else mapping.append(note(current ? `${current} is not in the inspected source. Choose another function or mark this action unsupported.` : "This action is unsupported. A route that needs it will require a mapping before export.", "setup-inline-warning"));
      panel.append(mapping);
    }
    for (const [role] of FUNCTIONS) updateSignature(role);
    const startup = card("Original startup missions", "Checked calls are disabled in the exported program so an old mission does not run alongside your recorded route. Initialization and setup calls are left unchecked by default.");
    const calls = [...new Set([...analysis.startup_calls, ...draft.pid.startup_calls])];
    if (!calls.length) startup.append(note("No top-level startup calls were detected."));
    const list = el("div", "setup-startup-list");
    calls.forEach((name) => {
      const known = analysis.startup_calls.includes(name);
      list.append(check(`${name}()${known ? "" : " · not detected in current source"}`, draft.pid.startup_calls.includes(name), (value) => {
        const selected = new Set(draft.pid.startup_calls);
        if (value) selected.add(name); else selected.delete(name);
        draft.pid.startup_calls = [...selected];
      }));
    });
    startup.append(list);
    panel.append(startup);
  }
  function formatDefault(value) {
    if (value === null || value === undefined) return "None";
    if (typeof value === "boolean") return value ? "True" : "False";
    return typeof value === "string" ? value : JSON.stringify(value);
  }
  function callSignature(role) {
    const fn = functionFor(role);
    if (!fn) return "Not mapped";
    const args = [...(draft.pid.arguments[role] || [])];
    while (args.length && !args[args.length - 1]) args.pop();
    return `${fn.async ? "await " : ""}${fn.name}(${args.map((token) => token ? `{${token}}` : "?").join(", ")})`;
  }
  function updateSignature(role) {
    const node = document.getElementById(`setup-signature-${role}`);
    if (node) node.textContent = callSignature(role);
  }
  function appendWarnings(parent) {
    if (!analysis.warnings.length) return;
    const box = el("div", "setup-source-warnings");
    box.append(el("b", "", "Source inspection notes"));
    const list = el("ul");
    analysis.warnings.forEach((warning) => list.append(el("li", "", warning)));
    box.append(list);
    parent.append(box);
  }

  function validate() {
    const issues = [];
    const add = (panelStep, id, text) => { if (!issues.some((issue) => issue.id === id)) issues.push({ step: panelStep, id, text }); };
    if (!draft || !analysis) return [{ step: 0, id: "setup-source", text: "Load and inspect a PID source first." }];
    if (typeof draft.pid.name !== "string" || !draft.pid.name.trim()) add(0, "setup-name", "Give this robot profile a name.");
    if (draft.pid.name.length > 100) add(0, "setup-name", "Keep the profile name to 100 characters or fewer.");
    if (/[\x00-\x1f]/.test(draft.pid.name)) add(0, "setup-name", "Use a single-line profile name without control characters.");
    if (draft.pid.source !== inspectedSource) add(0, "setup-source", "Inspect the changed Python source before continuing.");
    if (draft.pid.source.length > MAX_SOURCE_CHARACTERS) add(0, "setup-source", "PID source must be 200,000 characters or fewer.");
    if (!analysis.functions.length) add(0, "setup-source", "No Python functions were detected. Load a complete PID controller.");
    for (const source of [false, true]) {
      const seen = new Map();
      for (const role of ROLES) {
        const port = source ? draft.pid.source_ports[role.key] : desiredPort(role);
        const id = `setup-${source ? "original" : "port"}-${role.key}`;
        if (!PORTS.includes(port)) add(1, id, `${role.label} needs a port from A to F.`);
        else if (seen.has(port)) add(1, id, `${source ? "Original PID" : "Desired robot"} port ${port} is assigned twice. Give each motor a different port.`);
        seen.set(port, role.key);
      }
    }
    for (const role of ROLES.filter((role) => role.name)) {
      if (!draft.attachments[role.name]?.trim()) add(1, `setup-name-${role.key}`, `Give ${role.label.toLowerCase()} a name.`);
      if (draft.attachments[role.name]?.length > 60) add(1, `setup-name-${role.key}`, "Keep attachment names to 60 characters or fewer.");
    }
    for (const [key, spec] of Object.entries(CALIBRATION)) {
      const value = draft.calibration[key];
      if (!finite(value) || value < spec[1] || value > spec[2]) add(2, `setup-constant-${key}`, `${key} must be a number between ${spec[1]} and ${spec[2]}.`);
    }
    const att = draft.attachments.att_max_deg;
    if (!finite(att) || att < 100 || att > 1100) add(2, "setup-constant-ATT_MAX_DEG", "ATT_MAX_DEG must be between 100 and 1100 degrees per second.");
    for (const [key, value] of Object.entries(draft.pid.constants)) {
      if (!finite(value)) add(2, `setup-constant-${key}`, `${key} must be a finite number.`);
      if (!own(analysis.constants, key)) add(2, `setup-constant-${key}`, `${key} was not detected as a numeric source constant. Remove this override or update the source.`);
    }
    for (const [key, allowed, id] of [["distance_unit", ["cm", "degrees", "rotations"], "distance-unit"], ["speed_unit", ["percent", "dps"], "speed-unit"], ["turn_mode", ["absolute", "relative"], "turn-mode"]]) {
      if (!allowed.includes(draft.pid[key])) add(2, `setup-${id}`, `Choose a supported ${key.replace(/_/g, " ")}.`);
    }
    for (const [role, label] of FUNCTIONS) {
      const fn = functionFor(role);
      if (draft.pid.functions[role] === "") continue;
      if (!fn) { add(3, `setup-function-${role}`, `Map ${label.toLowerCase()} to a function in this source.`); continue; }
      const args = draft.pid.arguments[role] || [];
      let omitted = false;
      const used = new Set();
      fn.parameters.forEach((parameter, index) => {
        const token = args[index];
        const id = `setup-argument-${role}-${index}`;
        if (!token) {
          omitted = true;
          if (parameter.required) add(3, id, `${fn.name}: choose a value for required parameter ${parameter.name}.`);
        } else if (!ROLE_TOKENS[role].includes(token)) add(3, id, `${fn.name}: ${token} is not available for ${label.toLowerCase()}.`);
        else if (omitted) add(3, id, `${fn.name}: only trailing parameters can use defaults. Map every earlier parameter or use this parameter’s default too.`);
        else if (used.has(token)) add(3, id, `${fn.name}: use each recorder value once; ${token} is already mapped.`);
        if (token) used.add(token);
      });
      if (fn.parameters.some((p) => p.name.startsWith("*"))) add(3, `setup-function-${role}`, `${fn.name} uses variadic arguments. Map a plain wrapper with explicit parameters.`);
      if (args.slice(fn.parameters.length).some(Boolean)) add(3, `setup-function-${role}`, `${fn.name} has fewer parameters than this mapping. Select the function again to rebuild its arguments.`);
    }
    for (let index = 1; index <= 2; index++) {
      const mode = draft.startup[`att${index}_mode`], position = draft.startup[`att${index}_position`];
      if (!STARTUP_MODES.some(([value]) => value === mode)) add(4, `setup-startup-${index}-mode-4`, `Choose a startup mode for attachment ${index}.`);
      if (!finite(position) || position < 0 || position > 359) add(4, `setup-startup-${index}-position-4`, `Attachment ${index} startup angle must be between 0 and 359 degrees.`);
    }
    if (!finite(draft.startup.speed) || draft.startup.speed < 1 || draft.startup.speed > 100) add(4, "setup-constant-startup-speed", "Startup speed must be between 1 and 100 percent.");
    if (!Number.isInteger(draft.startup.timeout_ms) || draft.startup.timeout_ms < 250 || draft.startup.timeout_ms > 60000) add(4, "setup-constant-startup-timeout", "Startup timeout must be a whole number between 250 and 60,000 milliseconds.");
    if (typeof draft.startup.skip_missing !== "boolean") add(4, "setup-constant-startup-timeout", "Skip missing motors must be true or false.");
    for (const [id, record] of fields) {
      if (!record.input.isConnected || record.input.validity.valid) continue;
      const text = record.input.validity.valueMissing ? `${record.label} is required.` : `${record.label}: ${record.input.validationMessage}`;
      add(record.step, id, text);
    }
    return issues;
  }
  function clearFieldIssues() {
    for (const { input, error } of fields.values()) { input.removeAttribute("aria-invalid"); error.hidden = true; }
  }
  function showIssues(issues, focus = false) {
    clearFieldIssues();
    message();
    ui.message.hidden = false;
    ui.message.classList.add("is-error");
    ui.message.setAttribute("role", "alert");
    ui.message.dataset.validation = "true";
    ui.message.append(el("b", "", `${issues.length} ${issues.length === 1 ? "item needs" : "items need"} attention`));
    const list = el("ul", "setup-issue-list");
    issues.forEach((issue) => {
      const record = fields.get(issue.id);
      if (record) { record.input.setAttribute("aria-invalid", "true"); record.error.textContent = issue.text; record.error.hidden = false; }
      const li = el("li");
      li.append(button(issue.text, () => { goTo(issue.step); fields.get(issue.id)?.input.focus(); }, "setup-error-link"));
      list.append(li);
    });
    ui.message.append(list);
    if (focus) { goTo(issues[0].step); fields.get(issues[0].id)?.input.focus(); }
  }
  function profileValues() {
    const values = {};
    for (const section of SECTIONS) values[section] = cleanObject(draft[section]);
    values.pid.name = values.pid.name.trim();
    for (const role of ROLES.filter((role) => role.name)) values.attachments[role.name] = values.attachments[role.name].trim();
    for (const [role] of FUNCTIONS) {
      const args = values.pid.arguments[role];
      while (args.length && !args[args.length - 1]) args.pop();
    }
    for (const key of Object.keys(CALIBRATION)) delete values.pid.constants[key];
    delete values.pid.constants.ATT_MAX_DEG;
    return values;
  }
  function cleanObject(value) {
    if (Array.isArray(value)) return value.map(cleanObject);
    if (!plain(value)) return value;
    return Object.fromEntries(Object.entries(value).filter(([key]) => safeKey(key)).map(([key, child]) => [key, cleanObject(child)]));
  }
  function renderReview() {
    const panel = stepTitle(REVIEW_STEP, "Meet your robot.", "Review the complete mapping before saving. You can return to any step to make a change.");
    const issues = validate();
    const hero = el("div", `setup-review-hero${issues.length ? " has-issues" : ""}`);
    const title = el("div");
    title.append(el("span", "setup-eyebrow", "ROBOT PROFILE"), el("h3", "", draft.pid.name || "Unnamed robot"), note(draft.pid.source ? "Custom Python controller · source stored in profile" : "Built-in SPIKE controller · original file unchanged"));
    hero.append(title, el("span", "setup-review-badge", issues.length ? `${issues.length} TO FIX` : "READY TO SAVE"));
    panel.append(hero);
    if (issues.length) {
      const fixes = card("Before you save");
      const list = el("ul", "setup-issue-list");
      issues.forEach((issue) => {
        const li = el("li");
        li.append(button(issue.text, () => { goTo(issue.step); showIssues([issue], true); }, "setup-error-link"));
        list.append(li);
      });
      fixes.append(list);
      panel.append(fixes);
    }
    const wiring = card("Port translation", "Original PID → desired robot. All translations are applied as one map.");
    const table = el("table", "setup-review-table");
    const head = el("thead"), headRow = el("tr");
    ["Motor", "Source", "Robot", "Direction"].forEach((text) => { const cell = el("th", "", text); cell.scope = "col"; headRow.append(cell); });
    head.append(headRow);
    const body = el("tbody");
    for (const role of ROLES) {
      const row = el("tr");
      row.append(el("th", "", displayRole(role)), el("td", "setup-mono", draft.pid.source_ports[role.key]), el("td", "setup-mono setup-yellow", desiredPort(role)), el("td", "", draft[role.section][role.invert] ? "Inverted" : "Normal"));
      row.firstChild.scope = "row";
      body.append(row);
    }
    table.append(head, body);
    wiring.append(table);
    panel.append(wiring);
    const attachments = card("Before the exported route", "Startup applies to both configured attachments, including those unused by the route.");
    for (let index = 1; index <= 2; index++) {
      const row = el("div", "setup-startup-review-row");
      row.append(el("b", "", `${draft.attachments[`att${index}_name`]} · ${draft.attachments[`att${index}_port`]}`), note(startupDescription(index)));
      attachments.append(row);
    }
    attachments.append(note(`Positioning speed ${draft.startup.speed}% · Timeout ${draft.startup.timeout_ms} ms per motor · ${draft.startup.skip_missing ? "Skip" : "Stop on"} missing motors.`));
    panel.append(attachments);
    const functions = card("Function calls");
    const functionList = el("dl", "setup-review-functions");
    for (const [role, label] of FUNCTIONS) functionList.append(el("dt", "", label), el("dd", "setup-mono", callSignature(role)));
    functions.append(functionList);
    panel.append(functions);
    const calibration = card("Calibration & controller units");
    const units = el("div", "setup-review-units");
    for (const text of [`Distance: ${draft.pid.distance_unit}`, `Speed: ${draft.pid.speed_unit}`, `Turns: ${draft.pid.turn_mode}`]) units.append(el("span", "", text));
    const constants = el("dl", "setup-review-constants");
    const effective = { ...analysis.constants, ...draft.pid.constants, ...draft.calibration, ATT_MAX_DEG: draft.attachments.att_max_deg };
    for (const [key, value] of Object.entries(effective).sort(([a], [b]) => a.localeCompare(b))) {
      const pair = el("div");
      pair.append(el("dt", "", key), el("dd", "", finite(value) ? value : "Invalid"));
      constants.append(pair);
    }
    calibration.append(units, constants);
    panel.append(calibration);
    const startup = card("Original mission calls disabled on export");
    startup.append(note(draft.pid.startup_calls.length ? draft.pid.startup_calls.map((name) => `${name}()`).join(" · ") : "None selected. Existing startup calls are preserved."));
    panel.append(startup);
    appendWarnings(panel);
    const json = el("details", "setup-details");
    json.append(el("summary", "", "View complete profile JSON"), el("pre", "setup-source-preview", JSON.stringify(profileValues(), null, 2)));
    panel.append(json);
    reviewedRevision = revision;
  }
  async function saveProfile() {
    if (busy || !loaded) return;
    if (!advanced) { await saveAutomatic(); return; }
    if (step !== REVIEW_STEP || reviewedRevision !== revision) { goTo(REVIEW_STEP, true); return; }
    const issues = validate();
    if (issues.length) { showIssues(issues, true); return; }
    const values = profileValues();
    const generation = epoch;
    releaseAll("saving robot setup");
    setBusy(true, "Saving robot profile and refreshing settings…");
    message();
    try {
      const result = await api("setup", { values });
      if (generation !== epoch) return;
      if (!plain(result.settings)) throw new Error("Save returned no settings. Reopen setup to verify the saved profile.");
      if (typeof acceptSettings === "function") acceptSettings(result.settings);
      else state.settings = result.settings;
      releaseAll("robot setup saved");
      renderStatus();
      for (const change of Array.isArray(result.changes) ? result.changes : []) log(`Robot setup: ${String(change)}`);
      revision = 0;
      setBusy(false);
      closeSetup();
      toast(`Saved “${values.pid.name}”. Robot profile ready.`);
    } catch (error) { if (generation === epoch) failure(error, true); }
    finally { if (generation === epoch) setBusy(false); }
  }
  async function saveAutomatic() {
    if (step !== 1) { goTo(1, true); return; }
    const generation = epoch;
    const ports = ROLES.map(desiredPort);
    if (ports.some((port) => !PORTS.includes(port)) || new Set(ports).size !== ROLES.length) {
      message("Assign each motor a different port from A to F.", true);
      return;
    }
    releaseAll("saving automatic robot setup");
    setBusy(true, "Checking the PID and saving your motor ports…");
    message();
    try {
      if (!await inferAutomatic()) {
        if (generation === epoch) { setBusy(false); goTo(0, true); }
        return;
      }
      if (generation !== epoch) return;
      const retained = canRetainProfile();
      const values = retained ? profileValues() : {
        pid: { source: draft.pid.source, name: draft.pid.name || (draft.pid.source ? "Custom PID" : DEFAULT_PID.name) },
        hub: {}, attachments: {}, startup: cleanObject(draft.startup),
      };
      for (const role of ROLES) {
        values[role.section][role.port] = desiredPort(role);
        values[role.section][role.invert] = Boolean(draft[role.section][role.invert]);
        if (role.name) values.attachments[role.name] = draft.attachments[role.name];
      }
      // Only changed source uses server inference; configured profiles use the validated profile save path.
      const result = await api("setup", retained ? { values } : { automatic: true, values });
      if (generation !== epoch) return;
      if (!plain(result.settings)) throw new Error("Save returned no settings. Reopen setup to verify the saved robot setup.");
      if (typeof acceptSettings === "function") acceptSettings(result.settings);
      else state.settings = result.settings;
      releaseAll("robot setup saved");
      renderStatus();
      for (const change of Array.isArray(result.changes) ? result.changes : []) log(`Robot setup: ${String(change)}`);
      revision = 0;
      setBusy(false);
      closeSetup();
      toast(`Saved “${values.pid.name}”. ${retained ? "PID settings preserved and motor ports applied." : "PID detected and motor ports applied."}`);
    } catch (error) { if (generation === epoch) failure(error, true); }
    finally { if (generation === epoch) setBusy(false); }
  }
  function downloadProfile() {
    if (busy || !loaded) return;
    const issues = validate();
    if (issues.length) { showIssues(issues, true); return; }
    const profile = profileValues();
    const url = URL.createObjectURL(new Blob([JSON.stringify(profile, null, 2) + "\n"], { type: "application/json" }));
    const link = el("a");
    link.href = url;
    link.download = `${profile.pid.name.replace(/[^a-z0-9_-]+/gi, "-").replace(/^-|-$/g, "") || "robot"}.robot.json`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    message("Profile downloaded. It contains configuration and PID source, with no live connection metadata.");
  }
  function validateImport(raw) {
    const settings = plain(raw?.values) ? raw.values : plain(raw?.settings) ? raw.settings : raw;
    if (!plain(settings) || !plain(settings.pid)) throw new Error("This JSON is not a robot profile. It must contain a pid object and configuration sections.");
    const cleaned = {};
    for (const section of SECTIONS) {
      if (own(settings, section)) {
        if (!plain(settings[section])) throw new Error(`Profile section “${section}” must be an object.`);
        cleaned[section] = cleanObject(settings[section]);
      }
    }
    const pid = cleaned.pid;
    for (const key of ["name", "source", "distance_unit", "speed_unit", "turn_mode"]) {
      if (own(pid, key) && typeof pid[key] !== "string") throw new Error(`pid.${key} must be text.`);
    }
    if (Object.keys(pid).some((key) => !own(DEFAULT_PID, key))) throw new Error("The PID profile contains unrecognized settings. Import a profile using the current PID schema.");
    for (const key of ["functions", "arguments", "source_ports", "constants"]) {
      if (own(pid, key) && !plain(pid[key])) throw new Error(`pid.${key} must be an object.`);
    }
    for (const [role, name] of Object.entries(pid.functions || {})) {
      if (!FUNCTIONS.some(([key]) => key === role) || typeof name !== "string") throw new Error(`Invalid function mapping: ${role}.`);
    }
    for (const [role, args] of Object.entries(pid.arguments || {})) {
      if (!FUNCTIONS.some(([key]) => key === role) || !Array.isArray(args) || args.some((arg) => typeof arg !== "string")) throw new Error(`Invalid argument mapping: ${role}.`);
    }
    for (const [role, port] of Object.entries(pid.source_ports || {})) {
      if (!ROLES.some((item) => item.key === role) || !PORTS.includes(port)) throw new Error(`Invalid original PID port: ${role}.`);
    }
    if (own(pid, "startup_calls") && (!Array.isArray(pid.startup_calls) || pid.startup_calls.some((name) => typeof name !== "string" || !identifier(name)))) throw new Error("pid.startup_calls must be a list of Python function names.");
    for (const [key, value] of Object.entries(pid.constants || {})) {
      if (!identifier(key) || !finite(value)) throw new Error(`PID constant ${key} must be a finite number.`);
    }
    for (const [key, value] of Object.entries(cleaned.calibration || {})) {
      if (!finite(value)) throw new Error(`Calibration value ${key} must be a finite number.`);
    }
    for (const role of ROLES) {
      const values = cleaned[role.section] || {};
      if (own(values, role.port) && !PORTS.includes(values[role.port])) throw new Error(`${role.port} must be a port from A to F.`);
      if (own(values, role.invert) && typeof values[role.invert] !== "boolean") throw new Error(`${role.invert} must be true or false.`);
      if (role.name && own(values, role.name) && typeof values[role.name] !== "string") throw new Error(`${role.name} must be text.`);
    }
    if (own(cleaned.attachments || {}, "att_max_deg") && !finite(cleaned.attachments.att_max_deg)) throw new Error("att_max_deg must be a finite number.");
    const startup = cleaned.startup || {};
    for (const key of Object.keys(startup)) {
      if (!own(DEFAULT_STARTUP, key)) throw new Error(`Unknown startup setting: ${key}.`);
      if (key.endsWith("_mode") && !STARTUP_MODES.some(([value]) => value === startup[key])) throw new Error(`${key} must be none, zero, or absolute.`);
      if (typeof DEFAULT_STARTUP[key] === "number" && !finite(startup[key])) throw new Error(`${key} must be a finite number.`);
    }
    if (own(startup, "skip_missing") && typeof startup.skip_missing !== "boolean") throw new Error("startup.skip_missing must be true or false.");
    const merged = {};
    for (const section of SECTIONS) merged[section] = { ...(section === "pid" ? {} : draft[section]), ...cleaned[section] };
    const result = normalizeSettings(merged);
    // Import older profiles that put known calibration constants inside pid.constants.
    for (const key of Object.keys(CALIBRATION)) {
      if (own(result.pid.constants, key)) { result.calibration[key] = result.pid.constants[key]; delete result.pid.constants[key]; }
    }
    if (own(result.pid.constants, "ATT_MAX_DEG")) { result.attachments.att_max_deg = result.pid.constants.ATT_MAX_DEG; delete result.pid.constants.ATT_MAX_DEG; }
    return result;
  }
  async function importProfile(file, replacementConfirmed = false) {
    if (busy || !loaded) return;
    if (file.size > MAX_FILE_BYTES) { message("Profile files must be smaller than 2 MB.", true); return; }
    if (revision > 0 && !replacementConfirmed) {
      confirmation("Replace your unsaved robot setup?", `Importing ${file.name} will replace this draft, including your motor choices. Keep editing to preserve it.`, "Replace draft", () => { void importProfile(file, true); });
      return;
    }
    const generation = epoch;
    setBusy(true, "Reading profile and inspecting its PID source…");
    message();
    try {
      const text = await file.text();
      let raw;
      try { raw = JSON.parse(text); } catch { throw new Error("This file is not valid JSON. Choose a downloaded .robot.json profile."); }
      const candidate = validateImport(raw);
      const found = await analyzeController(candidate.pid.source);
      if (generation !== epoch) return;
      clearTimeout(inferTimer);
      inferSequence++;
      inferencePending = false;
      advanced = true;
      draft = candidate;
      analysis = found;
      inspectedSource = candidate.pid.source;
      effectiveSource = "";
      step = 0;
      changed();
      message(`Imported ${file.name}. Review the wiring, calibration, and mappings, then save to apply the profile.`);
    } catch (error) { if (generation === epoch) failure(error); }
    finally { if (generation === epoch) { setBusy(false); renderAll(); } }
  }
  async function openRobotSetup() {
    releaseAll("opening robot setup");
    if (!dialog) createDialog();
    if (dialog.open) return;
    invalidateSetupSession();
    epoch++;
    sessionActive = true;
    const generation = epoch;
    loaded = false;
    advanced = false;
    profileSource = null;
    inferred = null;
    inferencePending = false;
    clearTimeout(inferTimer);
    inferSequence++;
    step = 0;
    activeRole = "left";
    revision = 0;
    reviewedRevision = -1;
    ui.panels.forEach((panel) => { panel.replaceChildren(); panel.hidden = true; });
    ui.confirmation.hidden = true;
    updateModeChrome();
    ui.next.hidden = false;
    ui.save.hidden = true;
    ui.progressLabel.textContent = "STEP 1 OF 2";
    ui.progressFill.style.width = "50%";
    message();
    dialog.showModal();
    setBusy(true, "Loading your robot profile…");
    try {
      const result = await api("setup");
      if (generation !== epoch) return;
      if (!plain(result.settings)) throw new Error("The app did not return robot settings. Check that the launcher is running, then retry.");
      draft = normalizeSettings(result.settings);
      analysis = normalizeAnalysis(result.analysis);
      savedDraft = clone(draft);
      effectiveSource = draft.pid.source ? "" : (typeof result.source === "string" ? result.source : "");
      if (effectiveSource) builtInSource = effectiveSource;
      else if (typeof result.builtin_source === "string") builtInSource = result.builtin_source;
      inspectedSource = draft.pid.source;
      profileSource = inspectedSource;
      if (typeof acceptSettings === "function") acceptSettings(result.settings);
      else state.settings = result.settings;
      loaded = true;
      ui.dirty.textContent = "Saved profile";
      setBusy(false);
      renderAll();
      fields.get("setup-auto-source")?.input.focus();
      void inferAutomatic();
    } catch (error) {
      if (generation !== epoch) return;
      failure(error);
      ui.message.append(button("Retry loading", () => { closeSetup(); void openRobotSetup(); }, "setup-quiet"));
    } finally { if (generation === epoch) setBusy(false); }
  }
  window.openRobotSetup = openRobotSetup;
  window.addEventListener("beforeunload", (event) => {
    if (dialog?.open && loaded && revision > 0) { event.preventDefault(); event.returnValue = ""; }
  });
  function bind() {
    const trigger = document.getElementById("btnSetup");
    if (trigger) trigger.addEventListener("click", openRobotSetup);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind, { once: true });
  else bind();
})();
