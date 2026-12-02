# Audit Baseline

- Repository: https://github.com/AaravStar123/drive-to-code
- Commit: `3212f9679e306aa49c028e47756f2276e54f0122` (`main`, initial commit).
- Tracked files: 48.
- Tracked Python, JavaScript, HTML, and CSS: 6,799 lines, including tests and the original PID backup.
- Review allocation: 12 specialist subagents, plus coordinating validation and consolidation. The requested 1,000 agents were not launched.
- Environment: macOS arm64, Python 3.14.6; isolated `.venv` installed from the repository's pinned `requirements-dev.txt`.
- Baseline command: `.venv/bin/python -m pytest -q`.
- Baseline result: **84 passed in 21.28s**.
- Syntax checks: all 30 tracked Python files parsed with `ast.parse`; `node --check app/web/app.js` passed.
- Additional static scan: Ruff 0.17.6, `ruff check --select F,B,ASYNC app hub launcher.py`, returned 17 diagnostics (unused imports/loop variables, async timeout-parameter conventions, and CLI `input()` inside an async function). These diagnostics are not automatically counted as functional bugs.
- Headless launcher smoke: HTTP `/`, JavaScript, CSS, settings, and full-program endpoints returned 200; WebSocket delivered initial status/route; simulator connected; Quit exited with code 0 and no traceback.
- End-to-end simulation: `audit/smoke_end_to_end.py` recorded forward, right pivot, and attachment movements over a WebSocket; downloaded/cleared/reopened the identical route; parsed the full generated Python; preview completed with `status="finished"` and no error (3.11 simulated seconds).
- Production source is being reviewed, not fixed. Audit additions live in `audit/` and the final `BUG_REPORT.md`.

## Review Allocation

| Review | Primary Scope | Report |
|---|---|---|
| 01 | Controller driving, deadman, lifecycle, concurrency | `agent-01-controller.md` |
| 02 | Telemetry recording and movement boundaries | `agent-02-recorder.md` |
| 03 | Route editing, history, import, arc conversion | `agent-03-route.md` |
| 04 | Generated route and full-program correctness | `agent-04-codegen.md` |
| 05 | BLE/USB transport and robot connection | `agent-05-connection.md` |
| 06 | LEGO and receiver wire protocols | `agent-06-protocol.md` |
| 07 | Hub receiver behavior | `agent-07-receiver.md` |
| 08 | Simulator, physics, preview execution | `agent-08-simulator.md` |
| 09 | Browser controls, rendering, interaction | `agent-09-web.md` |
| 10 | Local HTTP/WebSocket server | `agent-10-server.md` |
| 11 | Settings, launcher, CLI, installation | `agent-11-settings.md` |
| 12 | PID functions and existing test coverage | `agent-12-pid-tests.md` |

## Validation Boundary

Reproductions use local code, test clients, simulated motors, or fake transports. No physical hub is connected. Physical SPIKE behavior and Windows batch execution cannot be validated on this macOS host. Existing documented limitations are identified as such. The final report will distinguish executable reproductions from static confirmation and hardware-dependent concerns.
