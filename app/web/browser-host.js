/* Vercel/browser transport adapter. The desktop app uses its native server. */
"use strict";
if (window.DRIVE_HOSTED) {
  (() => {
    const STORAGE = "drive-recorder.browser-state.v1", nativeFetch = window.fetch.bind(window), sockets = new Set(), waiters = new Map();
    const SERVICE = "0000fd02-0000-1000-8000-00805f9b34fb", RX = "0000fd02-0001-1000-8000-00805f9b34fb", TX = "0000fd02-0002-1000-8000-00805f9b34fb";
    let device, writeCharacteristic, readCharacteristic, sequence = 0;
    const worker = new Worker("/static/browser-worker.js");
    document.documentElement.dataset.browserEngine = "loading";
    let resolveReady, rejectReady;
    const ready = new Promise((resolve, reject) => { resolveReady = resolve; rejectReady = reject; });
    function banner(message) { const el = document.getElementById("banner"); if (el) { el.textContent = message; el.classList.remove("hidden"); } }
    async function rpc(name, body = {}) {
      await ready;
      return new Promise((resolve, reject) => { const id = ++sequence; waiters.set(id, { resolve, reject }); worker.postMessage({ kind: "request", id, name, body }); });
    }
    function event(data) { for (const socket of sockets) if (socket.readyState === 1) socket.onmessage?.({ data: JSON.stringify(data) }); }
    function preview(body) {
      return new Promise((resolve, reject) => {
        const child = new Worker("/static/browser-worker.js");
        let timer = setTimeout(() => finish(new Error("Browser preview engine did not load")), 90000);
        function finish(error, result) { clearTimeout(timer); child.terminate(); if (error) reject(error); else resolve(result); }
        child.onmessage = ({ data }) => {
          if (data.kind === "ready") { clearTimeout(timer); timer = setTimeout(() => finish(null, { status: "timeout", error: "Preview exceeded 10 seconds", seconds: 0, trace: [], final: body.start, console: [] }), (body.timeout || 10) * 1000); }
          if (data.kind === "preview-result") finish(null, data.result);
          if (data.kind === "fatal") finish(new Error(data.error));
        };
        child.onerror = error => finish(new Error(error.message));
        child.postMessage({ kind: "init", preview: true, body });
      });
    }
    async function bridge(name, body) {
      if (name === "devices") return device ? [{ name: device.name || "SPIKE hub", address: device.id, rssi: null }] : [];
      if (name === "ble_open") {
        if (!device || device.id !== body.address) throw new Error("Choose your SPIKE hub first");
        const server = await device.gatt.connect(), service = await server.getPrimaryService(SERVICE);
        writeCharacteristic = await service.getCharacteristic(RX); readCharacteristic = await service.getCharacteristic(TX);
        readCharacteristic.addEventListener("characteristicvaluechanged", notification);
        await readCharacteristic.startNotifications();
        return { name: device.name };
      }
      if (name === "ble_write") {
        if (!device?.gatt.connected || !writeCharacteristic) throw new Error("Hub is disconnected");
        const bytes = new Uint8Array(body.bytes);
        if (writeCharacteristic.properties.writeWithoutResponse) await writeCharacteristic.writeValueWithoutResponse(bytes);
        else await writeCharacteristic.writeValueWithResponse(bytes);
        return {};
      }
      if (name === "ble_close") { readCharacteristic?.removeEventListener("characteristicvaluechanged", notification); device?.gatt?.disconnect(); writeCharacteristic = readCharacteristic = null; return {}; }
      if (name === "preview") return preview(body);
      throw new Error(`Unknown browser bridge ${name}`);
    }
    function notification(event) { const value = event.target.value; rpc("ble_data", { bytes: Array.from(new Uint8Array(value.buffer, value.byteOffset, value.byteLength)) }).catch(() => {}); }
    async function chooseDevice() {
      if (!navigator.bluetooth) throw new Error("Use Chrome or Edge on a Bluetooth-capable computer to connect a SPIKE hub.");
      const selected = await navigator.bluetooth.requestDevice({ filters: [{ services: [SERVICE] }], optionalServices: [SERVICE] });
      if (device?.gatt.connected && selected.id !== device.id) await rpc("disconnect");
      device = selected;
      device.addEventListener("gattserverdisconnected", () => rpc("ble_lost").catch(() => {}));
    }
    worker.onmessage = async ({ data }) => {
      if (data.kind === "ready") { document.documentElement.dataset.browserEngine = "ready"; resolveReady(); banner("Browser engine ready. Connect a simulator or your SPIKE hub."); }
      else if (data.kind === "progress") banner(data.message);
      else if (data.kind === "fatal") { document.documentElement.dataset.browserEngine = "error"; rejectReady(new Error(data.error)); banner(`Browser engine could not start: ${data.error}`); }
      else if (data.kind === "event") event(data.data);
      else if (data.kind === "persist") { try { localStorage.setItem(STORAGE, JSON.stringify(data.data)); } catch { banner("Browser storage is full. Download your route to keep it."); } }
      else if (data.kind === "result") { const waiter = waiters.get(data.id); waiters.delete(data.id); if (data.error) waiter?.reject(new Error(data.error)); else waiter?.resolve(data.result); }
      else if (data.kind === "bridge") {
        try { const result = await bridge(data.name, data.body); worker.postMessage({ kind: "bridge-result", id: data.id, result }); }
        catch (error) { worker.postMessage({ kind: "bridge-result", id: data.id, error: error.message }); }
      }
    };
    worker.onerror = error => { rejectReady(new Error(error.message)); banner(`Browser engine error: ${error.message}`); };
    class BrowserSocket {
      static OPEN = 1; static CLOSED = 3;
      constructor() { this.readyState = 0; sockets.add(this); ready.then(() => { this.readyState = 1; this.onopen?.({}); return rpc("ws_open"); }).catch(error => { this.readyState = 3; this.onerror?.(error); this.onclose?.({}); }); }
      send(text) { if (this.readyState !== 1) return; rpc("ws", JSON.parse(text)).catch(error => this.onmessage?.({ data: JSON.stringify({ type: "error", text: error.message }) })); }
      close() { sockets.delete(this); this.readyState = 3; rpc("ws", { type: "stop" }).catch(() => {}); this.onclose?.({}); }
    }
    window.WebSocket = BrowserSocket;
    window.fetch = async (input, options = {}) => {
      const url = new URL(typeof input === "string" ? input : input.url, location.href);
      if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return nativeFetch(input, options);
      const name = url.pathname.slice(5);
      try {
        // Device selection runs synchronously from the click-triggered fetch,
        // before a worker round-trip can consume browser user activation.
        if (name === "scan") await chooseDevice();
        const result = await rpc(name, options.body ? JSON.parse(options.body) : {});
        return new Response(result?._text ?? JSON.stringify(result), { headers: { "Content-Type": result?._type || "application/json" } });
      } catch (error) { return new Response(JSON.stringify({ error: error.message }), { status: 400, headers: { "Content-Type": "application/json" } }); }
    };
    window.addEventListener("pagehide", () => { rpc("ws", { type: "stop" }).catch(() => {}); });
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(STORAGE) || "{}"); } catch { /* Start with defaults after malformed storage. */ }
    // Desktop migration stays in the URL fragment (never sent to Vercel), then
    // immediately moves into this browser's private application storage.
    if (location.hash.startsWith("#setup=")) {
      try {
        const encoded = location.hash.slice(7).replace(/-/g, "+").replace(/_/g, "/");
        const raw = new TextDecoder().decode(Uint8Array.from(atob(encoded), c => c.charCodeAt(0)));
        if (raw.length > 250000) throw new Error("Setup transfer is too large");
        const imported = JSON.parse(raw);
        if (!imported || typeof imported.settings !== "object" || Array.isArray(imported.settings)) throw new Error("Invalid robot setup transfer");
        saved = imported;
        localStorage.setItem(STORAGE, JSON.stringify(saved));
      } catch (error) { banner(`Could not import desktop setup: ${error.message}`); }
      history.replaceState(null, "", location.pathname + location.search);
    }
    worker.postMessage({ kind: "init", saved });
    document.addEventListener("DOMContentLoaded", () => {
      banner("Loading the browser Python engine… No local app is needed.");
      const usb = document.getElementById("usbPort")?.closest("details"); if (usb) usb.hidden = true;
    });
  })();
}
