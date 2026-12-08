"use strict";
const fs = require("node:fs"), path = require("node:path");
const root = path.resolve(__dirname, ".."), out = path.join(root, "dist");
fs.rmSync(out, { recursive: true, force: true });
fs.mkdirSync(out, { recursive: true });
fs.cpSync(path.join(root, "app/web"), path.join(out, "static"), { recursive: true });
fs.copyFileSync(path.join(root, "app/web/index.html"), path.join(out, "index.html"));
fs.writeFileSync(path.join(out, "static/host-config.js"), "window.DRIVE_HOSTED = true;\n");
const sources = {};
for (const dir of ["app", "hub", "browser"]) {
  for (const file of fs.readdirSync(path.join(root, dir))) if (file.endsWith(".py")) sources[`/app/${dir}/${file}`] = fs.readFileSync(path.join(root, dir, file), "utf8");
}
fs.writeFileSync(path.join(out, "static/python-sources.json"), JSON.stringify(sources));
console.log("Built browser-only app in dist/ (Web Bluetooth + shared Python core).");
