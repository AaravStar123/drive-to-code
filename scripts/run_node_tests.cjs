// JavaScript (CommonJS); scripts/run_node_tests.cjs; Node 22+; desktop CI checks.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { spawnSync } = require("node:child_process");

const root = path.resolve(__dirname, "..");
const files = fs.readdirSync(path.join(root, "tests"))
  .filter(name => /^test_.*\.cjs$/.test(name))
  .sort()
  .map(name => path.join("tests", name));
if (!files.length) throw new Error("No Node test files found");
const result = spawnSync(process.execPath, ["--test", ...files], { cwd: root, stdio: "inherit" });
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
