// JavaScript, setup.js, browser runtime: Robot setup = which motor is plugged into which hub port.
// No PID code is involved: the app generates motion code itself. Only ports, motor
// direction and attachment names are configured here, through the settings API.
"use strict";

(() => {
  const PORTS = [..."ABCDEF"];
  // SPIKE Prime hub: A, C, E down the left edge; B, D, F down the right edge.
  const HUB_LAYOUT = [["A", "B"], ["C", "D"], ["E", "F"]];
  const ROLES = [
    { key: "left", label: "Left wheel", short: "L", kind: "drive", section: "hub", port: "left_port", invert: "left_inverted", fallback: "F" },
    { key: "right", label: "Right wheel", short: "R", kind: "drive", section: "hub", port: "right_port", invert: "right_inverted", fallback: "E" },
    { key: "att1", label: "Attachment 1", short: "1", kind: "attachment", section: "attachments", port: "att1_port", invert: "att1_inverted", name: "att1_name", fallback: "C" },
    { key: "att2", label: "Attachment 2", short: "2", kind: "attachment", section: "attachments", port: "att2_port", invert: "att2_inverted", name: "att2_name", fallback: "D" },
  ];
  const MAX_NAME = 40;
  let dialog = null, ui = null, draft = null, saved = null, busy = false, loaded = false, epoch = 0, activeRole = "left";

  const el = (tag, className = "", text = "") => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  };
  const plain = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const clone = (value) => JSON.parse(JSON.stringify(value));

  function readDraft(settings) {
    const value = {};
    for (const role of ROLES) {
      const section = plain(settings?.[role.section]) ? settings[role.section] : {};
      const port = PORTS.includes(section[role.port]) ? section[role.port] : role.fallback;
      value[role.key] = { port, inverted: section[role.invert] === true };
      if (role.name) value[role.key].name = typeof section[role.name] === "string" && section[role.name].trim() ? section[role.name] : role.label;
    }
    return value;
  }
  function defaults() { return Object.fromEntries(ROLES.map((role) => [role.key, { port: role.fallback, inverted: role.kind === "attachment", ...(role.name ? { name: role.label } : {}) }])); }
  function problems(value) {
    const list = [];
    const ports = ROLES.map((role) => value[role.key].port);
    if (ports.some((port) => !PORTS.includes(port))) list.push("Choose a port from A to F for every motor.");
    if (new Set(ports).size !== ports.length) list.push("Each motor needs its own port.");
    for (const role of ROLES.filter((r) => r.name)) {
      const name = value[role.key].name.trim();
      if (!name) list.push(`Give ${role.label} a name.`);
      else if (name.length > MAX_NAME) list.push(`${role.label} name must be ${MAX_NAME} characters or fewer.`);
    }
    return list;
  }
  function toValues(value) {
    const values = { hub: {}, attachments: {} };
    for (const role of ROLES) {
      values[role.section][role.port] = value[role.key].port;
      values[role.section][role.invert] = !!value[role.key].inverted;
      if (role.name) values[role.section][role.name] = value[role.key].name.trim();
    }
    return values;
  }
  const dirty = () => !!draft && !!saved && JSON.stringify(draft) !== JSON.stringify(saved);
  function roleOnPort(port) { return ROLES.find((role) => draft[role.key].port === port) || null; }
  // Picking an occupied port swaps the two motors so the wiring always stays valid.
  function assign(roleKey, port) {
    if (!draft || !PORTS.includes(port)) return;
    const current = draft[roleKey].port, other = roleOnPort(port);
    if (other && other.key !== roleKey) draft[other.key].port = current;
    draft[roleKey].port = port;
    render();
  }

  function message(text = "", bad = false) {
    if (!ui) return;
    ui.message.textContent = text;
    ui.message.classList.toggle("is-error", bad);
    ui.message.hidden = !text;
  }
  function setBusy(value) {
    busy = value;
    if (!ui) return;
    ui.save.disabled = value || !loaded;
    ui.reset.disabled = value || !loaded;
    ui.body.classList.toggle("is-busy", value);
  }

  function createDialog() {
    dialog = el("dialog", "robot-setup");
    dialog.id = "dlgRobotSetup";
    dialog.setAttribute("aria-labelledby", "setup-title");
    const header = el("header", "setup-header");
    const heading = el("div", "setup-heading");
    const title = el("h2", "", "Robot setup");
    title.id = "setup-title";
    heading.append(title, el("p", "setup-lead", "Tell the app where each motor is plugged in. Nothing else is needed."));
    const close = el("button", "btn btn-ghost btn-icon setup-close", "×");
    close.type = "button";
    close.setAttribute("aria-label", "Close robot setup");
    close.addEventListener("click", requestClose);
    header.append(heading, close);

    const body = el("div", "setup-body");
    const hub = el("div", "setup-hub");
    hub.setAttribute("aria-label", "SPIKE Prime hub ports");
    const roles = el("div", "setup-roles");
    body.append(hub, roles);

    const msg = el("p", "setup-message");
    msg.setAttribute("role", "status");
    msg.hidden = true;
    const footer = el("footer", "setup-footer");
    const reset = el("button", "btn btn-ghost", "Use defaults (F · E · C · D)");
    reset.type = "button";
    reset.addEventListener("click", () => { if (!busy && loaded) { draft = defaults(); message(); render(); } });
    const cancel = el("button", "btn", "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", requestClose);
    const save = el("button", "btn btn-primary", "Save setup");
    save.type = "button";
    save.id = "setup-save";
    save.addEventListener("click", () => { void saveSetup(); });
    footer.append(reset, el("span", "grow"), cancel, save);

    dialog.append(header, body, msg, footer);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); requestClose(); });
    document.body.append(dialog);
    ui = { title, body, hub, roles, message: msg, save, reset, cancel, close };
  }

  function render() {
    if (!ui || !draft) return;
    renderHub();
    renderRoles();
  }
  function renderHub() {
    ui.hub.replaceChildren();
    const face = el("div", "setup-hub-face");
    face.append(el("span", "setup-hub-screen"), el("span", "setup-hub-button"));
    for (const [left, right] of HUB_LAYOUT) {
      for (const [port, side] of [[left, "left"], [right, "right"]]) {
        const role = roleOnPort(port);
        const button = el("button", `setup-port setup-port-${side}${role ? ` is-${role.kind}` : ""}${role?.key === activeRole ? " is-active" : ""}`);
        button.type = "button";
        button.id = `setup-hubport-${port}`;
        button.dataset.port = port;
        button.append(el("b", "", port), el("small", "", role ? (role.name ? draft[role.key].name : role.label) : "free"));
        button.setAttribute("aria-label", `Port ${port}: ${role ? role.label : "free"}. Assign ${ROLES.find((r) => r.key === activeRole).label} here.`);
        button.addEventListener("click", () => assign(activeRole, port));
        face.append(button);
      }
    }
    ui.hub.append(face, el("p", "setup-hint", `Click a port to plug in: ${ROLES.find((r) => r.key === activeRole).label}`));
  }
  function renderRoles() {
    ui.roles.replaceChildren();
    for (const role of ROLES) {
      const item = draft[role.key];
      const card = el("div", `setup-role is-${role.kind}${role.key === activeRole ? " is-active" : ""}`);
      card.dataset.role = role.key;
      card.addEventListener("pointerdown", () => setActive(role.key));
      card.addEventListener("focusin", () => setActive(role.key));
      const badge = el("span", "setup-role-badge", role.short);
      const main = el("div", "setup-role-main");
      main.append(el("b", "", role.label), el("small", "", role.kind === "drive" ? "Drive motor" : "Attachment motor"));
      const select = el("select", "setup-role-port");
      select.id = `setup-port-${role.key}`;
      select.setAttribute("aria-label", `${role.label} port`);
      for (const port of PORTS) { const option = el("option", "", `Port ${port}`); option.value = port; select.append(option); }
      select.value = item.port;
      select.addEventListener("change", () => { activeRole = role.key; assign(role.key, select.value); });
      const reversed = el("label", "setup-check");
      const box = el("input");
      box.type = "checkbox";
      box.id = `setup-invert-${role.key}`;
      box.checked = !!item.inverted;
      box.addEventListener("change", () => { item.inverted = box.checked; });
      reversed.append(box, document.createTextNode(" Reversed"));
      reversed.title = role.kind === "drive" ? "Tick if this wheel drives backwards when the robot should go forward." : "Tick if + moves this attachment the wrong way.";
      card.append(badge, main, select, reversed);
      if (role.name) {
        const name = el("input", "setup-role-name");
        name.type = "text";
        name.id = `setup-name-${role.key}`;
        name.maxLength = MAX_NAME;
        name.value = item.name;
        name.placeholder = role.label;
        name.setAttribute("aria-label", `${role.label} name`);
        name.addEventListener("input", () => { item.name = name.value; const label = ui.hub.querySelector(`#setup-hubport-${item.port} small`); if (label) label.textContent = name.value || role.label; });
        card.append(name);
      }
      ui.roles.append(card);
    }
    const issues = problems(draft);
    ui.save.disabled = busy || !loaded || issues.length > 0;
    if (issues.length) message(issues.join(" "), true);
    else if (ui.message.classList.contains("is-error")) message();
  }
  // Changing the active motor only redraws the hub, never the focused form controls.
  function setActive(roleKey) {
    if (activeRole === roleKey || !ui || !draft) return;
    activeRole = roleKey;
    for (const card of ui.roles.children) card.classList.toggle("is-active", card.dataset.role === roleKey);
    renderHub();
  }

  function requestClose() {
    if (busy) return;
    if (dirty() && typeof confirm === "function" && !confirm("Discard your motor port changes?")) return;
    closeSetup();
  }
  function closeSetup() {
    epoch++;
    loaded = false;
    if (dialog?.open) dialog.close();
  }

  async function saveSetup() {
    if (busy || !loaded || !draft) return false;
    const issues = problems(draft);
    if (issues.length) { message(issues.join(" "), true); return false; }
    if (state?.status?.status && state.status.status !== "disconnected") {
      message("Disconnect the robot before changing motor ports.", true);
      return false;
    }
    const generation = epoch, values = toValues(draft);
    releaseAll("saving robot setup");
    setBusy(true);
    message("Saving…");
    try {
      const result = await api("settings", { values });
      if (generation !== epoch) return false;
      if (plain(result?.settings)) acceptSettings(result.settings);
      for (const change of Array.isArray(result?.changes) ? result.changes : []) log(`Robot setup: ${String(change)}`);
      saved = clone(draft);
      renderStatus();
      setBusy(false);
      closeSetup();
      toast(`Robot setup saved · wheels ${values.hub.left_port}/${values.hub.right_port} · attachments ${values.attachments.att1_port}/${values.attachments.att2_port}.`);
      return true;
    } catch (error) {
      if (generation === epoch) message(error?.message || String(error), true);
      return false;
    } finally { if (generation === epoch) { setBusy(false); render(); } }
  }

  async function openRobotSetup() {
    releaseAll("opening robot setup");
    if (!dialog) createDialog();
    if (dialog.open) return;
    const generation = ++epoch;
    loaded = false;
    draft = saved = null;
    activeRole = "left";
    ui.hub.replaceChildren(); ui.roles.replaceChildren(el("p", "setup-loading", "Loading your robot…"));
    message();
    setBusy(true);
    dialog.showModal();
    try {
      const settings = await api("settings");
      if (generation !== epoch) return;
      if (!plain(settings)) throw new Error("The app did not return robot settings. Check that the launcher is running, then retry.");
      acceptSettings(settings);
      draft = readDraft(settings);
      saved = clone(draft);
      loaded = true;
      if (state?.status?.status && state.status.status !== "disconnected") message("Connected: you can look, but disconnect before changing ports.");
    } catch (error) {
      if (generation === epoch) { ui.roles.replaceChildren(); message(error?.message || String(error), true); }
    } finally {
      if (generation === epoch) { setBusy(false); render(); }
    }
  }
  window.openRobotSetup = openRobotSetup;
  window.addEventListener("beforeunload", (event) => {
    if (dialog?.open && dirty()) { event.preventDefault(); event.returnValue = ""; }
  });
})();
