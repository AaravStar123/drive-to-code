/* One shared-core worker for control; previews run in their own terminable worker. */
"use strict";
let pyodide, dispatch, nextBridge = 0;
const bridgeWaiters = new Map();
self.host_emit = text => postMessage({ kind: "event", data: JSON.parse(text) });
self.host_result = (id, text, error) => postMessage({ kind: "result", id, result: JSON.parse(text), error });
self.host_persist = text => postMessage({ kind: "persist", data: JSON.parse(text) });
self.host_request = (name, text) => new Promise((resolve, reject) => {
  const id = ++nextBridge; bridgeWaiters.set(id, { resolve, reject }); postMessage({ kind: "bridge", id, name, body: JSON.parse(text) });
});
async function initialize(message) {
  importScripts("https://cdn.jsdelivr.net/pyodide/v0.28.3/full/pyodide.js");
  postMessage({ kind: "progress", message: "Loading the browser Python engine…" });
  pyodide = await loadPyodide({ indexURL: "https://cdn.jsdelivr.net/pyodide/v0.28.3/full/" });
  const response = await fetch("/static/python-sources.json");
  if (!response.ok) throw new Error("Application core download failed");
  const sources = await response.json();
  for (const [path, content] of Object.entries(sources)) { pyodide.FS.mkdirTree(path.slice(0, path.lastIndexOf("/"))); pyodide.FS.writeFile(path, content); }
  await pyodide.runPythonAsync("import sys\nsys.path.insert(0, '/app')\n");
  if (message.preview) {
    postMessage({ kind: "ready" });
    pyodide.globals.set("preview_request", JSON.stringify(message.body));
    const result = await pyodide.runPythonAsync("import json\nfrom app.spike_sim_runtime import simulate_program\nfrom app.preview_worker import _SettingsSnapshot\np = json.loads(preview_request)\njson.dumps(simulate_program(p['source'], _SettingsSnapshot(p['settings']), tuple(p['start'])))");
    postMessage({ kind: "preview-result", result: JSON.parse(result) });
  } else {
    pyodide.globals.set("saved_json", JSON.stringify(message.saved || {}));
    await pyodide.runPythonAsync("from browser import runtime as browser_runtime\nawait browser_runtime.initialize(saved_json)");
    dispatch = pyodide.globals.get("browser_runtime").dispatch;
    postMessage({ kind: "ready" });
  }
}
self.onmessage = event => {
  const message = event.data;
  if (message.kind === "init") initialize(message).catch(error => postMessage({ kind: "fatal", error: String(error.message || error) }));
  else if (message.kind === "bridge-result") {
    const waiter = bridgeWaiters.get(message.id); if (!waiter) return; bridgeWaiters.delete(message.id);
    if (message.error) waiter.reject(new Error(message.error)); else waiter.resolve(JSON.stringify(message.result ?? {}));
  } else if (message.kind === "request" && dispatch) dispatch(message.id, message.name, JSON.stringify(message.body || {}));
};
