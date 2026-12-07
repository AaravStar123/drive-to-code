// JavaScript, controls.js — browser controls and a DOM-free, Node-testable input engine.
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Controls = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const ACTIONS = [
    ["drive_forward", "Drive forward", "Drive", true, "KeyW"],
    ["drive_reverse", "Drive reverse", "Drive", true, "KeyS"],
    ["turn_left", "Turn left", "Drive", true, "KeyA"],
    ["turn_right", "Turn right", "Drive", true, "KeyD"],
    ["precision", "Precision / slow", "Drive", true, "ShiftLeft", "ShiftRight"],
    ["attachment_1_reverse", "Attachment 1 −", "Attachments", true, "KeyQ"],
    ["attachment_1_forward", "Attachment 1 +", "Attachments", true, "KeyE"],
    ["attachment_2_reverse", "Attachment 2 −", "Attachments", true, "KeyZ"],
    ["attachment_2_forward", "Attachment 2 +", "Attachments", true, "KeyX"],
    ["speed_up", "Speed +5%", "Drive", false, "ArrowUp"],
    ["speed_down", "Speed −5%", "Drive", false, "ArrowDown"],
    ["speed25", "Speed 25%", "Drive", false, "Digit1"],
    ["speed40", "Speed 40%", "Drive", false, "Digit2"],
    ["speed60", "Speed 60%", "Drive", false, "Digit3"],
    ["speed75", "Speed 75%", "Drive", false, "Digit4"],
    ["record_toggle", "Start / stop recording", "Recording", false, "KeyR"],
    ["stop", "Stop now", "Safety", false, "Escape"],
    ["estop", "Latch emergency stop", "Safety", false, "Space"],
    ["clear_estop", "Clear emergency stop", "Safety", false, "Enter"],
    ["undo", "Undo", "Route", false, "Backspace"],
    ["redo", "Redo", "Route", false],
    ["connect", "Connect", "App", false], ["disconnect", "Disconnect", "App", false],
    ["settings", "Settings", "App", false], ["setup", "Robot setup", "App", false],
    ["controls", "Controls editor", "App", false], ["logs", "Show log", "App", false], ["quit", "Quit app", "App", false],
    ["export", "Export Python", "Code", false], ["copy", "Copy code", "Code", false],
    ["preview", "Simulated preview", "Code", false], ["run", "Run on robot…", "Code", false],
    ["restart_receiver", "Restart receiver", "Code", false],
    ["save_route", "Save route", "Route", false], ["open_route", "Open route", "Route", false],
    ["new_route", "New route", "Route", false],
    ["unified_toggle", "Unified attachment motor on / off", "Attachments", false, "KeyU"],
    ["zero_attachments", "Zero attachment positions", "Attachments", false],
    ["zero_attachment_1", "Zero attachment 1", "Attachments", false],
    ["zero_attachment_2", "Zero attachment 2", "Attachments", false],
    ["refresh_diagnostics", "Refresh robot diagnostics", "App", false],
    ["insert", "Insert movement", "Route", false], ["delete", "Delete movement", "Route", false],
    ["duplicate", "Duplicate movement", "Route", false], ["move_up", "Move up", "Route", false],
    ["move_down", "Move down", "Route", false], ["convert", "Convert arc", "Route", false],
    ["apply", "Apply movement edits", "Route", false], ["clear_route", "Clear route", "Route", false],
    ["clear_trail", "Clear trail", "Field", false], ["toggle_trail", "Show / hide trail", "Field", false],
    ["toggle_route", "Show / hide route", "Field", false],
  ].map(([id, label, group, hold, ...codes]) => Object.freeze({ id, label, group, hold, codes }));
  const BY_ID = new Map(ACTIONS.map((a) => [a.id, a]));
  const HOLD_ACTIONS = new Set(ACTIONS.filter((a) => a.hold).map((a) => a.id));
  const SAFETY_ACTIONS = new Set(["stop", "estop"]);
  const MODS = ["ctrl", "alt", "shift", "meta"];
  const MOD_CODE = { ControlLeft: "ctrl", ControlRight: "ctrl", AltLeft: "alt", AltRight: "alt", ShiftLeft: "shift", ShiftRight: "shift", MetaLeft: "meta", MetaRight: "meta" };
  const CODE_RE = /^(Key[A-Z]|Digit[0-9]|F([1-9]|1[0-9]|2[0-4])|Numpad([0-9]|Add|Subtract|Multiply|Divide|Decimal|Enter|Equal|Comma|ParenLeft|ParenRight)|Arrow(Up|Down|Left|Right)|Shift(Left|Right)|Control(Left|Right)|Alt(Left|Right)|Meta(Left|Right)|Space|Escape|Enter|Tab|Backspace|Delete|Insert|Home|End|PageUp|PageDown|CapsLock|NumLock|ScrollLock|Pause|PrintScreen|ContextMenu|Backquote|Minus|Equal|BracketLeft|BracketRight|Backslash|IntlBackslash|IntlRo|IntlYen|Semicolon|Quote|Comma|Period|Slash|AudioVolumeMute|AudioVolumeDown|AudioVolumeUp|MediaPlayPause|MediaStop|MediaTrackNext|MediaTrackPrevious)$/;
  const clone = (value) => JSON.parse(JSON.stringify(value));

  function binding(code, mods = {}) {
    const result = { code, ctrl: false, alt: false, shift: false, meta: false, ...mods };
    if (MOD_CODE[code]) result[MOD_CODE[code]] = false; // A modifier's own flag is implicit.
    return result;
  }
  function normalizeBinding(value) {
    if (!value || typeof value !== "object" || Array.isArray(value) || typeof value.code !== "string" || !CODE_RE.test(value.code)) throw new Error("Choose a supported physical keyboard key.");
    if (Object.keys(value).some((k) => !["code", ...MODS].includes(k))) throw new Error("Binding contains an unknown field.");
    for (const mod of MODS) if (typeof value[mod] !== "boolean") throw new Error(`Binding ${mod} must be true or false.`);
    return binding(value.code, Object.fromEntries(MODS.map((m) => [m, value[m]])));
  }
  function signature(value) { return `${value.code}:${MODS.map((m) => +value[m]).join("")}`; }
  function conflicts(bindings) {
    const seen = new Map(), result = [], modifierChords = new Map();
    for (const [action, aliases] of Object.entries(bindings)) {
      for (const [index, value] of aliases.entries()) {
        const normalized = normalizeBinding(value), key = signature(normalized);
        if (seen.has(key)) result.push({ action, index, other: seen.get(key).action, otherIndex: seen.get(key).index, binding: value });
        else seen.set(key, { action, index });
        const own = MOD_CODE[normalized.code];
        if (own) {
          const chord = MODS.map((mod) => +(mod === own || normalized[mod])).join("");
          const previous = modifierChords.get(chord);
          // Ctrl+ShiftLeft and Shift+ControlLeft overlap despite different terminal codes.
          if (previous && previous.own !== own) result.push({ action, index, other: previous.action, otherIndex: previous.index, binding: value });
          else modifierChords.set(chord, { action, index, own });
        }
      }
    }
    return result;
  }
  function validateProfile(value) {
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Profile must be an object.");
    if (Object.keys(value).some((k) => !["name", "bindings"].includes(k))) throw new Error("Profile contains an unknown field.");
    if (typeof value.name !== "string" || !value.name.trim() || value.name.trim().length > 60) throw new Error("Profile name must contain 1–60 characters.");
    if (!value.bindings || typeof value.bindings !== "object" || Array.isArray(value.bindings)) throw new Error("Profile needs an action-to-bindings object.");
    for (const action of Object.keys(value.bindings)) if (!BY_ID.has(action)) throw new Error(`Unknown action: ${action}`);
    const bindings = {};
    for (const action of ACTIONS) {
      const aliases = Object.hasOwn(value.bindings, action.id) ? value.bindings[action.id] : [];
      if (!Array.isArray(aliases) || aliases.length > 12) throw new Error(`${action.label}: use at most 12 bindings.`);
      bindings[action.id] = aliases.map(normalizeBinding);
    }
    const collision = conflicts(bindings)[0];
    if (collision) throw new Error(`${formatBinding(collision.binding)} is already bound to ${BY_ID.get(collision.other).label}${collision.action === collision.other ? " (duplicate)" : `; conflicts with ${BY_ID.get(collision.action).label}`}.`);
    return { name: value.name.trim(), bindings };
  }
  // Profiles saved before the arrow keys changed speed: the speed presets had
  // other ids, and the arrows were alternate drive keys. Bring them up to date
  // so a stored or imported profile never loads with arrows still driving.
  const LEGACY_PRESETS = [["speed10", "speed25"], ["speed20", "speed40"], ["speed30", "speed60"], ["speed40", "speed75"]];
  const DRIVE_IDS = ["drive_forward", "drive_reverse", "turn_left", "turn_right"];
  const ARROWS = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"];
  const NEW_DEFAULTS = [["unified_toggle", "KeyU"]];
  function migrateProfile(value) {
    if (!value || typeof value !== "object" || Array.isArray(value) || !value.bindings || typeof value.bindings !== "object" || Array.isArray(value.bindings)) return value;
    const old = value.bindings, bindings = { ...old };
    if (["speed10", "speed20", "speed30"].some((id) => Object.hasOwn(old, id))) {
      // The four presets keep their keys (1-4 by default) and move to 25/40/60/75 %.
      for (const [from] of LEGACY_PRESETS) delete bindings[from];
      for (const [from, to] of LEGACY_PRESETS) bindings[to] = Object.hasOwn(old, from) ? old[from] : [];
    }
    const legacy = !Object.hasOwn(old, "speed_up") && !Object.hasOwn(old, "speed_down");
    const plainUsed = (code) => Object.values(bindings).some((list) => Array.isArray(list) && list.some((b) => b && typeof b === "object" && b.code === code && !MODS.some((m) => b[m])));
    // Actions added later get their default key when an older profile leaves it free.
    for (const [id, code] of NEW_DEFAULTS) if (!Object.hasOwn(old, id)) bindings[id] = plainUsed(code) ? [] : [binding(code)];
    if (!legacy) return { ...value, bindings };
    const plainArrow = (b) => b && typeof b === "object" && ARROWS.includes(b.code) && !MODS.some((m) => b[m]);
    for (const id of DRIVE_IDS) if (Array.isArray(bindings[id])) bindings[id] = bindings[id].filter((b) => !plainArrow(b));
    const used = (code) => Object.values(bindings).some((list) => Array.isArray(list) && list.some((b) => plainArrow(b) && b.code === code));
    bindings.speed_up = used("ArrowUp") ? [] : [binding("ArrowUp")];
    bindings.speed_down = used("ArrowDown") ? [] : [binding("ArrowDown")];
    return { ...value, bindings };
  }

  const DEFAULT_PROFILE = validateProfile({ name: "Default", bindings: Object.fromEntries(ACTIONS.map((a) => [a.id, a.codes.map((code) => binding(code))])) });

  function formatBinding(value) {
    const names = { Space: "Space", Escape: "Esc", ArrowUp: "↑", ArrowDown: "↓", ArrowLeft: "←", ArrowRight: "→", ShiftLeft: "L Shift", ShiftRight: "R Shift", ControlLeft: "L Ctrl", ControlRight: "R Ctrl", AltLeft: "L Alt", AltRight: "R Alt", MetaLeft: "L Meta", MetaRight: "R Meta", Backquote: "`", Minus: "−", Equal: "=", BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";", Quote: "'", Comma: ",", Period: ".", Slash: "/" };
    return [...MODS.filter((m) => value[m]).map((m) => ({ ctrl: "Ctrl", alt: "Alt", shift: "Shift", meta: "Meta" })[m]), names[value.code] || value.code.replace(/^Key|^Digit/, "").replace(/^Numpad/, "Num ")].join("+");
  }
  function fromEvent(event) { return binding(event.code, Object.fromEntries(MODS.map((m) => [m, !!event[`${m}Key`]]))); }

  class InputEngine {
    constructor({ profile = DEFAULT_PROFILE, onHolds = () => {}, onAction = () => {}, enabled = false } = {}) {
      this.profile = validateProfile(profile);
      this.onHolds = onHolds; this.onAction = onAction;
      this.enabled = enabled;
      this.down = new Set(); this.suppressed = new Set(); this.pointers = new Map();
      this.shortcutQuarantine = new Map();
      this.pointerPhysical = new Set(); this.pointerSuppressed = new Set();
      this.mods = { ctrl: false, alt: false, shift: false, meta: false };
      this.blockedMods = new Set();
      this.active = new Set(); this.discrete = new Set(); this.generation = 0;
    }
    setEnabled(enabled) {
      if (this.enabled !== !!enabled) { this.clear(); this.enabled = !!enabled; }
    }
    setProfile(profile) { const next = validateProfile(profile); this.clear(); this.profile = next; }
    clear() {
      this.generation++;
      this.down.forEach((code) => this.suppressed.add(code));
      MODS.filter((mod) => this.mods[mod]).forEach((mod) => this.blockedMods.add(mod));
      this.pointerPhysical.forEach((id) => this.pointerSuppressed.add(id));
      this.pointers.clear(); this.discrete.clear(); this.publish(new Set());
    }
    publish(actions) {
      if (actions.size === this.active.size && [...actions].every((a) => this.active.has(a))) return;
      this.active = actions; this.onHolds([...actions]);
    }
    updateMods(event, isDown) {
      for (const mod of MODS) this.mods[mod] = !!event[`${mod}Key`];
      const own = MOD_CODE[event.code];
      if (own) this.mods[own] = isDown || Object.keys(MOD_CODE).some((c) => c !== event.code && MOD_CODE[c] === own && this.down.has(c));
      for (const mod of MODS) if (!this.mods[mod]) this.blockedMods.delete(mod);
    }
    keyDown(event, { blocked = false, capture = false } = {}) {
      if (!event.code) return false;
      const alreadyDown = this.down.has(event.code);
      const fresh = !event.repeat && !alreadyDown && !this.suppressed.has(event.code);
      this.down.add(event.code); this.updateMods(event, true);
      if (event.repeat && !alreadyDown) this.suppressed.add(event.code);
      if (!fresh || capture) {
        if (capture) this.suppressed.add(event.code);
        if (capture) this.clear();
        return capture || this.matches(blocked).some((m) => m.binding.code === event.code);
      }
      const matching = this.matches(blocked);
      const handled = matching.some((m) => m.binding.code === event.code);
      if (!handled && !MOD_CODE[event.code]) {
        const shortcutMods = ["ctrl", "alt", "meta"].filter((mod) => this.mods[mod]);
        if (shortcutMods.length) this.shortcutQuarantine.set(event.code, shortcutMods);
      }
      if (blocked || (!this.enabled && !matching.some((m) => m.binding.code === event.code && !m.action.hold))) this.suppressed.add(event.code);
      // Safety actions may fire even over text fields and while disconnected.
      const safety = matching.filter((m) => SAFETY_ACTIONS.has(m.action.id));
      if (safety.length) {
        this.clear();
        for (const match of safety) this.onAction(match.action.id);
      } else this.recompute(blocked);
      return handled;
    }
    keyUp(event, { blocked = false, capture = false } = {}) {
      const handled = this.down.has(event.code);
      this.down.delete(event.code); this.suppressed.delete(event.code); this.shortcutQuarantine.delete(event.code); this.updateMods(event, false);
      // macOS browsers swallow keyup for keys released while Command is held. Forget
      // those keys when Command is released, so a stale W can never resume driving.
      if (MOD_CODE[event.code] === "meta" && !this.mods.meta) for (const code of [...this.down]) if (!MOD_CODE[code]) { this.down.delete(code); this.suppressed.delete(code); this.shortcutQuarantine.delete(code); }
      this.recompute(blocked || capture, !capture);
      return handled;
    }
    matches(blocked = false) {
      const permitted = (a) => SAFETY_ACTIONS.has(a.id) || (!blocked && (!a.hold || this.enabled));
      const available = (mod) => this.mods[mod] && (!this.blockedMods.has(mod) || Object.keys(MOD_CODE).some((code) => MOD_CODE[code] === mod && this.down.has(code) && !this.suppressed.has(code)));
      const loose = new Set();
      // Standalone modifier holds (normally Shift = precision) compose with plain drive keys.
      for (const a of ACTIONS.filter((a) => a.hold)) for (const b of this.profile.bindings[a.id]) {
        const own = MOD_CODE[b.code];
        if (own && this.down.has(b.code) && !this.suppressed.has(b.code) && MODS.every((m) => m === own || (b[m] ? available(m) : !this.mods[m]))) loose.add(own);
      }
      const byCode = new Map();
      for (const action of ACTIONS) {
        if (!permitted(action)) continue;
        for (const b of this.profile.bindings[action.id]) {
          if (!this.down.has(b.code) || this.suppressed.has(b.code)) continue;
          // An unmatched OS shortcut cannot fall through to plain actions on release.
          // It may still complete an explicit chord with its original modifiers.
          if (this.shortcutQuarantine.get(b.code)?.some((mod) => !b[mod])) continue;
          const own = MOD_CODE[b.code];
          if (!MODS.every((m) => m === own || (b[m] ? available(m) : !this.mods[m]) || (action.hold && !b[m] && this.mods[m] && loose.has(m)))) continue;
          const score = MODS.reduce((n, m) => n + +b[m], 0);
          const previous = byCode.get(b.code);
          if (!previous || score > previous.score) byCode.set(b.code, { action, binding: b, score });
        }
      }
      return [...byCode.values()];
    }
    recompute(blocked = false, fire = true) {
      const matching = this.matches(blocked), actions = new Set(), discrete = new Set(), pending = [];
      if (this.enabled && !blocked) {
        for (const match of matching) if (match.action.hold) actions.add(match.action.id);
        for (const owned of this.pointers.values()) owned.forEach((a) => actions.add(a));
      }
      for (const match of matching) if (!match.action.hold) {
        const key = `${match.action.id}/${signature(match.binding)}`;
        discrete.add(key);
        if (fire && !this.discrete.has(key)) pending.push(match.action.id);
      }
      this.discrete = discrete;
      this.publish(actions);
      const generation = this.generation;
      for (const action of new Set(pending)) {
        if (generation !== this.generation) break;
        this.onAction(action);
      }
    }
    pointerDown(pointerId, actions) {
      const fresh = !this.pointerPhysical.has(pointerId) && !this.pointerSuppressed.has(pointerId);
      this.pointerPhysical.add(pointerId);
      if (!this.enabled || !fresh) { this.pointerSuppressed.add(pointerId); return false; }
      const holds = new Set(actions.filter((a) => HOLD_ACTIONS.has(a)));
      if (!holds.size) return false;
      this.pointers.set(pointerId, holds); this.recompute(false, false); return true;
    }
    pointerUp(pointerId) {
      this.pointerPhysical.delete(pointerId); this.pointerSuppressed.delete(pointerId);
      if (this.pointers.delete(pointerId)) this.recompute(false, false);
    }
    suppressPointer(pointerId) {
      if (this.pointerPhysical.has(pointerId)) this.pointerSuppressed.add(pointerId);
      if (this.pointers.delete(pointerId)) this.recompute(false, false);
    }
  }

  const STORAGE_KEY = "drive-recorder.controls.v1";
  class ProfileStore {
    constructor(storage) {
      this.storage = storage; this.profiles = [clone(DEFAULT_PROFILE)]; this.active = "Default"; this.error = "";
      try {
        const text = storage?.getItem(STORAGE_KEY);
        if (text) {
          const saved = JSON.parse(text);
          if (saved.version !== 1 || !Array.isArray(saved.profiles) || !saved.profiles.length || saved.profiles.length > 32) throw new Error("Invalid stored profile collection.");
          const profiles = saved.profiles.map((p) => validateProfile(migrateProfile(p)));
          if (new Set(profiles.map((p) => p.name)).size !== profiles.length || !profiles.some((p) => p.name === saved.active)) throw new Error("Invalid stored profile names.");
          this.profiles = profiles; this.active = saved.active;
        }
      } catch (error) { this.error = `Saved controls could not be loaded: ${error.message}`; }
    }
    current() { return clone(this.profiles.find((p) => p.name === this.active)); }
    persist(profiles, active) {
      // A failed browser write never silently claims the profile was saved.
      if (!this.storage) throw new Error("Browser storage is unavailable. Enable local storage to save controls.");
      this.storage.setItem(STORAGE_KEY, JSON.stringify({ version: 1, active, profiles }));
      this.profiles = profiles; this.active = active;
    }
    save(value, { replace = true } = {}) {
      const profile = validateProfile(value), index = this.profiles.findIndex((p) => p.name === profile.name);
      if (index >= 0 && !replace) throw new Error("That profile name already exists. Choose a different name.");
      if (index < 0 && this.profiles.length >= 32) throw new Error("Remove a profile before adding more (maximum 32).");
      const profiles = this.profiles.slice();
      if (index >= 0) profiles[index] = profile; else profiles.push(profile);
      this.persist(profiles, profile.name); return this.current();
    }
    select(name) {
      if (!this.profiles.some((p) => p.name === name)) throw new Error("Profile not found.");
      this.persist(this.profiles.slice(), name); return this.current();
    }
    remove() {
      if (this.profiles.length === 1) throw new Error("Keep at least one control profile.");
      const profiles = this.profiles.filter((p) => p.name !== this.active);
      this.persist(profiles, profiles[0].name); return this.current();
    }
  }

  function createBrowser({ onHolds, onAction, onRelease = () => {}, onProfileChange = () => {}, storage } = {}) {
    if (storage === undefined) { try { storage = window.localStorage; } catch { storage = null; } }
    const store = new ProfileStore(storage), engine = new InputEngine({ profile: store.current(), onHolds, onAction });
    let capture = null, dialog = null, status = null, list = null, select = null, profileName = null;
    const isEditableTarget = (target) => !!target?.closest?.("input,textarea,select,[contenteditable]:not([contenteditable=false]),[role=slider],[role=textbox]");
    const isNativeTarget = (target) => !!target?.closest?.("button:not([data-actions]),a,summary,[role=button]:not([data-actions])");
    const isInteractiveTarget = (target) => isEditableTarget(target) || isNativeTarget(target);
    const isInteractive = (event) => {
      if (isEditableTarget(event.target)) return true;
      // Clicking Record leaves focus on its button. Letter drive bindings must
      // still work there, while native activation/navigation keeps its meaning.
      return isNativeTarget(event.target) &&
        ["Space", "Enter", "NumpadEnter", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End"].includes(event.code);
    };
    const blocked = (event) => document.hidden || !!document.querySelector("dialog[open]") || isInteractive(event);
    function releaseAll(reason = "release") { engine.clear(); onRelease(reason); }
    function report(text, bad = false) { if (status) { status.textContent = text; status.classList.toggle("error", bad); } }
    function label(action, all = true) {
      const aliases = engine.profile.bindings[action] || [];
      return (all ? aliases : aliases.slice(0, 1)).map(formatBinding).join(" / ") || "Unbound";
    }
    function applyProfile(profile) {
      releaseAll("profile changed"); engine.setProfile(profile); cancelCapture(); render(); onProfileChange(profile);
    }
    function mutate(update) {
      try { const profile = store.current(); update(profile); applyProfile(store.save(profile)); report("Saved in this browser. Release keys, then press again to drive."); }
      catch (error) { report(error.message, true); }
    }
    function cancelCapture() {
      if (!capture) return;
      capture = null; releaseAll("capture ended");
      dialog?.classList.remove("is-capturing");
      dialog?.querySelectorAll(".binding-capture.active").forEach((b) => b.classList.remove("active"));
      const cancel = dialog?.querySelector(".capture-cancel"); if (cancel) cancel.hidden = true;
    }
    function finishCapture(value) {
      if (!capture) return;
      const { action, index } = capture, profile = store.current();
      if (index == null) profile.bindings[action].push(value); else profile.bindings[action][index] = value;
      try { const next = store.save(profile); applyProfile(next); report(`Saved ${BY_ID.get(action).label}: ${formatBinding(value)}.`); }
      catch (error) { report(error.message, true); if (capture) capture.modifier = null; }
    }
    document.addEventListener("keydown", (event) => {
      if (capture) {
        event.preventDefault(); event.stopImmediatePropagation();
        engine.keyDown(event, { capture: true });
        if (event.repeat || event.isComposing) return;
        const value = fromEvent(event);
        if (MOD_CODE[event.code]) { capture.modifier = value; report(`Holding ${formatBinding(value)}. Press another key for a chord, or release to bind this modifier.`); }
        else finishCapture(value);
        return;
      }
      if (event.isComposing) { releaseAll("text composition"); return; }
      if (engine.keyDown(event, { blocked: blocked(event) })) event.preventDefault();
    }, true);
    document.addEventListener("keyup", (event) => {
      const current = capture;
      if (current) { event.preventDefault(); event.stopImmediatePropagation(); }
      engine.keyUp(event, { blocked: blocked(event), capture: !!current });
      if (current?.modifier?.code === event.code) finishCapture(current.modifier);
    }, true);
    document.addEventListener("focusin", (event) => { if (isInteractiveTarget(event.target)) releaseAll("editing"); });
    document.addEventListener("pointerdown", (event) => { if (isInteractiveTarget(event.target)) releaseAll("UI interaction"); }, true);
    window.addEventListener("blur", () => { releaseAll("blur"); cancelCapture(); });
    document.addEventListener("visibilitychange", () => { if (document.hidden) { releaseAll("hidden"); cancelCapture(); } });
    // Also covers dialogs created later by setup.js or any native dialog opener.
    new MutationObserver((records) => {
      if (records.some((r) => (r.type === "attributes" && r.target.tagName === "DIALOG" && r.target.open) || (r.type === "childList" && [...r.addedNodes].some((n) => n.nodeType === 1 && (n.matches?.("dialog[open]") || n.querySelector?.("dialog[open]")))))) releaseAll("modal opened");
    }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["open"] });

    function element(tag, text, className) {
      const el = document.createElement(tag); if (text != null) el.textContent = text; if (className) el.className = className; return el;
    }
    function button(text, action, className = "btn btn-small") {
      const el = element("button", text, className); el.type = "button"; el.addEventListener("click", action); return el;
    }
    function render() {
      if (!dialog) return;
      select.replaceChildren(...store.profiles.map((p) => { const option = element("option", p.name); option.value = p.name; return option; }));
      select.value = store.active; profileName.value = store.active;
      const filter = dialog.querySelector(".controls-search").value.toLowerCase().trim();
      list.replaceChildren();
      for (const group of new Set(ACTIONS.map((a) => a.group))) {
        const actions = ACTIONS.filter((a) => a.group === group && `${a.label} ${a.id} ${label(a.id)}`.toLowerCase().includes(filter));
        if (!actions.length) continue;
        list.append(element("h3", group, "controls-group"));
        for (const action of actions) {
          const row = element("div", null, "controls-action");
          const name = element("div", null, "controls-action-name");
          name.append(element("strong", action.label), element("small", action.hold ? "HOLD" : SAFETY_ACTIONS.has(action.id) ? "ALWAYS AVAILABLE" : "PRESS"));
          const aliases = element("div", null, "controls-aliases");
          engine.profile.bindings[action.id].forEach((value, index) => {
            const chip = element("span", null, "binding-chip");
            const edit = button(formatBinding(value), () => beginCapture(action.id, index, edit), "binding-capture");
            edit.setAttribute("aria-label", `Replace ${formatBinding(value)} for ${action.label}`);
            edit.setAttribute("aria-describedby", "controlsStatus");
            const remove = button("×", () => mutate((p) => p.bindings[action.id].splice(index, 1)), "binding-remove");
            remove.setAttribute("aria-label", `Remove ${formatBinding(value)} from ${action.label}`);
            chip.append(edit, remove); aliases.append(chip);
          });
          const add = button("+ Bind", () => beginCapture(action.id, null, add), "binding-capture binding-add");
          add.setAttribute("aria-label", `Add binding for ${action.label}`); add.setAttribute("aria-describedby", "controlsStatus"); aliases.append(add);
          const reset = button("Reset", () => mutate((p) => { p.bindings[action.id] = clone(DEFAULT_PROFILE.bindings[action.id]); }));
          reset.setAttribute("aria-label", `Reset ${action.label}`);
          row.append(name, aliases, reset); list.append(row);
        }
      }
      if (!list.children.length) list.append(element("p", "No matching actions.", "muted"));
    }
    function beginCapture(action, index, buttonEl) {
      cancelCapture(); releaseAll("capture started"); capture = { action, index, modifier: null };
      dialog.classList.add("is-capturing"); buttonEl.classList.add("active");
      dialog.querySelector(".capture-cancel").hidden = false;
      report(`Press a key or modifier chord for ${BY_ID.get(action).label}. All keyboard input is captured, including Esc and Space.`);
    }
    function buildDialog() {
      dialog = element("dialog", null, "dialog controls-dialog"); dialog.id = "dlgControls";
      dialog.setAttribute("aria-labelledby", "controlsTitle");
      const head = element("div", null, "controls-head");
      const heading = element("div"); heading.append(element("p", "INPUT / CONFIGURATION", "controls-eyebrow"));
      const title = element("h2", "Controls"); title.id = "controlsTitle"; heading.append(title);
      head.append(heading, button("Close", () => { cancelCapture(); dialog.close(); }, "btn"));
      const intro = element("p", "Physical keys. Multiple aliases. Your profiles stay in this browser. Click a key to replace it or add another binding.", "controls-intro");
      const toolbar = element("div", null, "controls-profiles");
      const selectLabel = element("label", "Active profile"); select = element("select"); select.id = "controlsProfile"; selectLabel.append(select);
      select.onchange = () => { try { applyProfile(store.select(select.value)); report("Profile selected. Release held keys before driving."); } catch (error) { select.value = store.active; report(error.message, true); } };
      const nameLabel = element("label", "Save a copy as"); profileName = element("input"); profileName.maxLength = 60; nameLabel.append(profileName);
      toolbar.append(selectLabel, nameLabel, button("Save copy", () => {
        try { const profile = store.current(); profile.name = profileName.value; applyProfile(store.save(profile, { replace: false })); report("Profile copy saved."); } catch (error) { report(error.message, true); }
      }), button("Delete profile", () => { try { applyProfile(store.remove()); report("Profile deleted."); } catch (error) { report(error.message, true); } }));
      const tools = element("div", null, "controls-tools");
      const filter = element("input", null, "controls-search"); filter.type = "search"; filter.placeholder = "Find an action or key…"; filter.setAttribute("aria-label", "Filter control actions"); filter.oninput = () => { cancelCapture(); render(); };
      const file = element("input"); file.type = "file"; file.accept = ".json,application/json"; file.hidden = true;
      file.onchange = async () => {
        const selected = file.files[0]; if (!selected) return;
        try {
          if (selected.size > 100000) throw new Error("Profile file is too large (maximum 100 KB).");
          const profile = validateProfile(migrateProfile(JSON.parse(await selected.text())));
          applyProfile(store.save(profile, { replace: false })); report(`Imported ${profile.name}.`);
        } catch (error) { report(`Import failed: ${error.message}`, true); }
        file.value = "";
      };
      tools.append(filter, button("Import", () => { cancelCapture(); file.click(); }), button("Export", () => {
        const a = element("a"), url = URL.createObjectURL(new Blob([JSON.stringify(store.current(), null, 2)], { type: "application/json" }));
        a.href = url; a.download = `${store.active.replace(/[^a-z0-9_-]/gi, "_")}.controls.json`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
      }), button("Reset all", () => mutate((p) => { p.bindings = clone(DEFAULT_PROFILE.bindings); })), file);
      status = element("div", "Choose an action below.", "controls-status"); status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite"); status.id = "controlsStatus";
      const cancel = button("Cancel capture", () => { cancelCapture(); report("Capture cancelled."); }, "btn btn-small capture-cancel"); cancel.hidden = true;
      const feedback = element("div", null, "controls-feedback"); feedback.append(status, cancel);
      list = element("div", null, "controls-list");
      const foot = element("p", "A standalone modifier hold, such as Shift for precision, combines with drive keys. More specific chords win. OS-reserved shortcuts may not reach this page. Click STOP is always available.", "controls-foot");
      dialog.append(head, intro, toolbar, tools, feedback, list, foot); document.body.append(dialog);
      dialog.addEventListener("cancel", (event) => { if (capture) event.preventDefault(); });
      dialog.addEventListener("close", () => { cancelCapture(); releaseAll("controls closed"); });
      render();
    }
    function open() { releaseAll("controls opened"); if (!dialog) buildDialog(); render(); report(store.error || "Choose an action below.", !!store.error); if (!dialog.open) dialog.showModal(); }
    function bindPad(elements) {
      for (const el of elements) {
        el.addEventListener("pointerdown", (event) => {
          if (event.button !== 0 && event.pointerType === "mouse") return;
          event.preventDefault();
          if (document.hidden || document.querySelector("dialog[open]")) return;
          if (engine.pointerDown(event.pointerId, el.dataset.actions.split(" "))) {
            try { el.setPointerCapture?.(event.pointerId); } catch { engine.pointerUp(event.pointerId); }
          }
        });
        for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) el.addEventListener(name, (event) => engine.pointerUp(event.pointerId));
      }
      // Handles release outside the pad on browsers without pointer capture.
      window.addEventListener("pointerup", (event) => engine.pointerUp(event.pointerId));
      window.addEventListener("pointercancel", (event) => engine.pointerUp(event.pointerId));
      // Chorded mouse releases arrive as pointermove until the final button lifts.
      window.addEventListener("pointermove", (event) => {
        if (event.pointerType === "mouse" && !(event.buttons & 1)) engine.suppressPointer(event.pointerId);
      }, true);
    }
    return {
      engine, store, label, open, bindPad, releaseAll,
      setEnabled: (enabled) => engine.setEnabled(enabled),
      selectProfile(name) { applyProfile(store.select(name)); },
      saveProfile(profile, options) { applyProfile(store.save(profile, options)); },
      importProfile(text) { applyProfile(store.save(validateProfile(migrateProfile(JSON.parse(text))), { replace: false })); },
      exportProfile() { return JSON.stringify(engine.profile, null, 2); },
      resetAction(action) {
        if (!BY_ID.has(action)) throw new Error("Unknown action.");
        const profile = store.current(); profile.bindings[action] = clone(DEFAULT_PROFILE.bindings[action]); applyProfile(store.save(profile));
      },
      resetAll() { const profile = store.current(); profile.bindings = clone(DEFAULT_PROFILE.bindings); applyProfile(store.save(profile)); },
      get profile() { return clone(engine.profile); }, get active() { return new Set(engine.active); },
    };
  }
  return { ACTIONS, HOLD_ACTIONS, DEFAULT_PROFILE, STORAGE_KEY, binding, normalizeBinding, signature, conflicts, validateProfile, migrateProfile, formatBinding, fromEvent, InputEngine, ProfileStore, createBrowser };
});
