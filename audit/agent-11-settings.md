# Agent 11 — Settings, Startup, Install, And Hub CLI Audit

## Scope And Verification

Reviewed `app/settings.py`, `app/hub_tools.py`, `launcher.py`, every `scripts/*.bat`, `requirements.txt`, `requirements-dev.txt`, and `config.json`. Read consumers only to establish configuration propagation and impact.

- No application/source changes, dependency installation, browser launch, Bluetooth/USB access, or physical hub use.
- Offline reproductions ran on macOS, Python 3.14.6, with `PYTHONDONTWRITEBYTECODE=1`; configuration reads/writes were mocked where necessary. The repository's `FakeHubTransport` runs receiver code against simulated modules and was used for two integration reproductions.
- Windows `.bat` execution was **not verified**. Its finding below is explicitly a static control-flow finding.
- The complete existing test suite was not run. The targeted reproductions below were run successfully.
- Severity counts: **4 High, 5 Medium, 2 Low**. High findings concern configuration-driven wrong-program/wrong-port behavior or an ineffective watchdog setting; no physical behavior is claimed as hardware-tested.

All Python snippets run from the repository root. Shared setup for snippets using `fresh()`:

```python
from pathlib import Path
from app.settings import Settings

def fresh():
    return Settings(Path('/__agent11_config_does_not_exist__.json'))

pid = Path('hub/robot_pid.py').read_text()
```

## S11-01 — High: Equal Receiver And Run Slots Overwrite The Receiver And Re-execute The Route

**Locations:** `app/settings.py:76,128-143` permits both slots independently and checks only port uniqueness. Consumers: `app/robot_connection.py:393-403,408-415`; `app/controller.py:568-576,583-589`. Shipped defaults are distinct at `config.json:18-19`.

**Reproduction, confirmed offline:** Set `hub.run_slot = 19` through `validated_update`; the existing receiver slot is 19. Connect `RealRobot` to `FakeHubTransport`, upload a harmless stand-in for the autonomous program to the run slot, then request receiver restart:

```python
import asyncio
from app.robot_connection import RealRobot, receiver_source
from tests.fake_hub import FakeHubTransport

async def repro():
    s = fresh()
    s.validated_update({'hub': {'run_slot': 19}})
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(s, fake)
    await robot.connect()
    try:
        assert fake.slots[19] == receiver_source(s)
        program = b"print('AUTONOMOUS ROUTE EXECUTED')\n"
        await robot.run_program(program, 19)
        assert fake.slots[19] == program
        try:
            await asyncio.wait_for(robot.restart_receiver(), 0.2)
        except asyncio.TimeoutError:
            print(fake.running['rt'].console)
    finally:
        await robot.close()

asyncio.run(repro())
```

Observed the newly started program's console: `['AUTONOMOUS ROUTE EXECUTED']`. The restart did not produce receiver `READY`. The shorter test timeout only bounds the repro; production waits six seconds.

**Impact:** A normal settings edit allows route upload to destroy the receiver. The subsequent **Restart receiver** action starts that autonomous route again rather than restoring manual control. Actual motor movement was not tested.

**Fix:** Require distinct integer receiver/run slots on both configuration load and update, and defensively enforce this before route upload. Receiver restart should also establish that the slot contains the receiver rather than trusting the mutable slot setting.

## S11-02 — High: Saving Motor Ports While Connected Updates The UI But Leaves The Active Receiver On Old Ports

**Locations:** `app/settings.py:163-173` accepts and commits port changes; propagation in `app/controller.py:606-632` sends only `configure(max_dps, watchdog_ms, telemetry_ms)`. Port substitution happens only when generating receiver source at `app/robot_connection.py:239-252`, normally uploaded at `363-377`. Settings are exposed live at `app/web/app.js:409-410,437-445`.

**Reproduction, confirmed offline:** Connected a controller to `FakeHubTransport`, then called `save_settings` with `hub.left_port=A`, `hub.right_port=B`, and swapped attachment ports C/D. `Settings.save` was mocked so the repository config stayed untouched. The configure method was observed with an `AsyncMock`:

```python
import asyncio
from unittest.mock import patch, AsyncMock
from app.controller import Controller
from tests.fake_hub import FakeHubTransport

async def repro():
    s = fresh()
    fake = FakeHubTransport(asyncio.get_running_loop())
    ctl = Controller(s)
    with patch('app.controller.BleTransport', return_value=fake):
        await ctl.connect('real', 'offline-fake')
    try:
        uploaded = fake.slots[19]
        with patch.object(s, 'save'), patch.object(
            ctl.robot, 'configure', new_callable=AsyncMock, return_value=True
        ) as configure:
            ctl.save_settings({
                'hub': {'left_port': 'A', 'right_port': 'B'},
                'attachments': {'att1_port': 'D', 'att2_port': 'C'},
            })
            await asyncio.sleep(0)
            print(configure.call_args)
            print(fake.slots[19] == uploaded)
            ph = fake.running['physics']
            print(ph.left_port, ph.right_port)
    finally:
        await ctl.shutdown()
        ctl._tick_task.cancel()
        await asyncio.gather(ctl._tick_task, return_exceptions=True)

asyncio.run(repro())
```

Observed: `call(440, 500, 50)`, receiver bytes unchanged `True`, active drive ports `5 4` (F/E), while settings reported A/B. Uploaded attachment mapping remained `ATT = [port.C, port.D]` while settings reported D/C.

**Impact:** The visible motor mapping and subsequent recording/export metadata can describe different motors from the ones still controlled by the active receiver. There is no reconnect-required message or save restriction. Disabling `upload_receiver_on_connect` can preserve the mismatch even across reconnects.

**Fix:** Treat topology changes as a receiver deployment change: stop and re-upload/restart before committing the active configuration, or require disconnect and an explicit receiver refresh. Distinguish pending settings from active settings and verify the deployed mapping when upload-on-connect is disabled.

## S11-03 — High: Failed Validation Leaves The Drive Loop Using A Rejected Watchdog Value

**Locations:** `app/settings.py:133-142,171-173` mutates live nested dictionaries and rolls back by replacing `self.data`; `section()` exposes their identities at `110-111`. `app/controller.py:347-350,355-368` caches the original `driving` dictionary for the lifetime of its tick loop.

**Reproduction, confirmed offline:**

```python
s = fresh()
cached = s.section('driving')
try:
    s.validated_update({
        'driving': {'ui_watchdog_ms': 2000},
        'hub': {'left_port': 'E'},  # duplicates the right drive port
    })
except ValueError as error:
    print(error)
print(s.section('driving')['ui_watchdog_ms'], cached['ui_watchdog_ms'])
print(cached is s.section('driving'))
```

Observed `drive and attachment ports must all be different`, followed by `400 2000` and `False`.

Also executed one actual `Controller._tick_loop` iteration with a fake connected robot, time fixed at 100 seconds, keys last confirmed at 99 seconds, and the failed update injected at its first sleep. Result: exposed watchdog was 400 ms, but keys remained `{'w'}` after 1000 ms. The loop used the rejected 2000 ms value.

**Impact:** A rejected save can silently change live deadman behavior. After any rollback, future successful changes can also fail to reach the cached driving dictionary because it has been detached from `Settings.data`. This does not disable the receiver's independent communications watchdog, but the normal drive loop continues sending commands while using the wrong browser watchdog threshold.

**Fix:** Validate a detached candidate without mutating live dictionaries; commit only after all validation passes. Preserve referenced section identities on successful commit or have the loop reacquire the current section. Avoid replacement-based rollback after in-place mutation.

## S11-04 — High: Accepted Drive-Port And Attachment-Calibration Settings Do Not Propagate To Exported PID Code

**Locations:** `app/settings.py:13-16,25-26,51-55,165-168`; `config.json:16-17,52`. Consumer evidence: `app/robot_connection.py:239-252`; `app/code_generator.py:192-211,261-262,277-278`; shipped PID `hub/robot_pid.py:32,41,146-147,162-163,215,233`.

**Reproduction, confirmed offline:**

```python
from app.code_generator import build_program
from app.robot_connection import receiver_source
from app.route_model import Route

s = fresh()
s.validated_update({
    'hub': {'left_port': 'A', 'right_port': 'B'},
    'attachments': {'att_max_deg': 500},
})
receiver = receiver_source(s).decode()
export = build_program(pid, Route(), s).text
assert 'LEFT = port.A' in receiver and 'RIGHT = port.B' in receiver
assert 'drive.pair(drive.PAIR_1, port.F, port.E)' in export
assert 'motor.reset_relative_position(port.F, 0)' in export
assert 'ATT_MAX_DEG = 1000' in export
```

All assertions passed. The export compiles successfully.

**Impact:** After reconnecting with the new mapping, manual driving uses A/B but autonomous drive functions still pair/read F/E. The arc helper is generated with the new ports while the retained drive functions use old ports, creating internally inconsistent exported programs. Separately, a configured attachment maximum of 500 deg/s is used for manual commands but export retains 1000 deg/s; the same recorded percentage can replay at twice the manual attachment velocity.

**Fix:** Validate PID wiring/calibration compatibility and report discrepancies. Use a supported structural adapter to patch the exported copy, or reject incompatible drive remapping until the PID source is updated. Synchronize `ATT_MAX_DEG` with `attachments.att_max_deg` in exported copies as well as the existing calibration constants. Never imply all settings are applied merely because the receiver was patched.

## S11-05 — Medium: Integer Settings Accept Fractions, And Correcting The Value Does Not Restore Its Type

**Locations:** `app/settings.py:156-162`; UI numeric fields use `step="any"` at `app/web/app.js:429-440`. Consumers: `app/recorder.py:267-270,294-298`; slot truncation at `app/hub_tools.py:51` and `app/robot_connection.py:370`.

**Reproduction, confirmed offline:**

```python
from app.recorder import Sample, build_movement

s = fresh()
s.validated_update({
    'recording': {'distance_decimals': 1.5},
    'hub': {'receiver_slot': 18.9},
})
for value in (1.5, 1):
    s.validated_update({'recording': {'distance_decimals': value}})
    try:
        build_movement('forward', 25,
                       Sample(0, 0, 0, 0, 0, 0),
                       Sample(1, 100, 100, 0, 0, 5), [], s)
    except TypeError as error:
        print(repr(s.section('recording')['distance_decimals']), error)
print(s.section('hub')['receiver_slot'], int(s.section('hub')['receiver_slot']))
```

Observed both `1.5` and the subsequent `1.0` fail with `'float' object cannot be interpreted as an integer`. Slot `18.9` is retained/reported but later used as slot `18`.

**Impact:** Ordinary UI input can break recording. Entering the originally valid integer again does not repair it because expected type is inferred from the previous float. Fractional slots silently target a different program slot than the displayed value.

**Fix:** Define field types independently of current values. Reject fractional integer fields and always canonicalize valid integer fields to `int`; configure the UI's integer inputs accordingly.

## S11-06 — Medium: Function-Name Validation Accepts Python Keywords And Generated-Entry-Point Collisions

**Locations:** `app/settings.py:169-170`; `app/code_generator.py:84-91,255-260,280-287`.

**Reproduction, confirmed offline:**

```python
from app.code_generator import build_program
from app.route_model import Route
from app.spike_sim_runtime import simulate_program

for name in ('class', 'main'):
    s = fresh()
    print(s.validated_update({'codegen': {'function_name': name}}))
    try:
        text = build_program(pid, Route(), s).text
        result = simulate_program(text, s)
        print(result['status'], result['error'])
    except SyntaxError as error:
        print(type(error).__name__, error)
```

Both names were accepted. `class` caused `SyntaxError` at generated `def class():`. `main` compiled but preview returned `RecursionError: maximum recursion depth exceeded`: the generated wrapper shadows the route function and calls itself.

**Impact:** A settings save reports success while breaking exports or producing a program that fails at runtime. The syntax check catches the keyword only after it is persisted and does not catch the recursion case.

**Fix:** Reject `keyword.iskeyword(name)` in addition to invalid identifiers. Allocate route/helper/wrapper names against one shared occupied-name set, including newly generated symbols, or reserve those names in settings validation.

## S11-07 — Medium: Numeric Bounds Omit Required Domain And Cross-Field Constraints

**Locations:** `app/settings.py:67-85,156-160`; exposed `simulator.track_cm` at `app/web/app.js:413`; consumers `app/spike_sim_runtime.py:139-141,414-428`, `app/controller.py:83-86`.

**Reproduction, confirmed offline:**

```python
from app.spike_sim_runtime import simulate_program
from app.controller import clamp_speed

s = fresh()
print(s.validated_update({'simulator': {'track_cm': 0}}))
try:
    simulate_program('import time\ntime.sleep_ms(1)', s)
except ZeroDivisionError as error:
    print(type(error).__name__, error)

s = fresh()
s.validated_update({'calibration': {'MAX_DRIVE_PCT': 1}})
print(s.cal['MAX_DRIVE_PCT'], s.section('driving')['min_speed'], clamp_speed(25, s))
```

Observed track zero accepted and preview raised `ZeroDivisionError: division by zero`. The second case printed `1 5 5.0`: the accepted maximum is below the unchanged minimum, so controller speed clamping returns more than the configured maximum.

**Impact:** Entering zero (or clearing the numeric field, which the UI converts to zero) breaks simulator operation. Independently valid speed fields can produce contradictory UI/command values. The real receiver separately caps drive velocity; the repro does **not** show physical speed exceeding its configured cap.

**Fix:** Enforce positive wheel-track width and relevant timing/physical domains, rather than the fallback ±1e9 range. Validate relationships such as `min_speed <= MAX_DRIVE_PCT` on the complete candidate configuration.

## S11-08 — Medium: Config Loading Bypasses Validation And Makes Subsequent Validation Depend On Untrusted Stored Types

**Locations:** `app/settings.py:88-104,153-170`; startup call chain `launcher.py:62` → `app/ui.py:20-21` → `app/controller.py:91-101`.

**Reproduction, confirmed offline:** Used `patch.object(Path, 'exists', return_value=True)` and `patch.object(Path, 'read_text', return_value=payload)` only during `Settings('/virtual_config.json')` construction; no actual config file was changed.

| Simulated file content | Observed result |
| --- | --- |
| `{"driving": null}` | Constructor accepts it; `Controller(settings)` raises `TypeError: 'NoneType' object is not subscriptable`. |
| `{"calibration": {"DEG_PER_CM": 0}}` | Constructor accepts it; `build_movement` raises `ZeroDivisionError`. The same numeric update is rejected by UI validation. |
| `{"calibration": {"DEG_PER_CM": "18.95"}}` | Constructor accepts a string; updating `DEG_PER_CM` to numeric zero is then accepted as string `'0'`, bypassing numeric bounds. |
| `{` | Unhandled `JSONDecodeError` during startup. |

Example for the type-dependent bypass:

```python
from unittest.mock import patch

with patch.object(Path, 'exists', return_value=True), patch.object(
    Path, 'read_text', return_value='{"calibration":{"DEG_PER_CM":"18.95"}}'
):
    s = Settings('/virtual_config.json')
print(s.validated_update({'calibration': {'DEG_PER_CM': 0}}))
print(repr(s.cal['DEG_PER_CM']))  # '0'
```

**Impact:** Supported manual config editing or an older/damaged settings file can bypass constraints, break startup before the repair UI is available, and corrupt future validation semantics. This is more than a missing friendly JSON error: structurally valid JSON silently changes the validation schema.

**Fix:** Validate merged file contents against a fixed schema shared with updates, including section types, finite numeric domains, integer types, ports, and cross-field constraints. Report the file path and offending key; provide explicit migration/recovery without silently accepting malformed types.

## S11-09 — Medium: Windows Installer Announces Success Even If Self-Tests Fail

**Locations:** `scripts/install.bat:37-41`, particularly pytest on line 38 followed unconditionally by the success message on line 40.

**Evidence:** Static Windows batch control flow; **Windows-unverified**. Unlike venv creation and package installation (`30,35`), the pytest command has no `if errorlevel` check before `Install finished. Start the app with scripts\run.bat`.

**Reproduction to run on Windows:** Put an isolated test environment behind this script where `python -m pytest -q` returns nonzero (for example, a failing existing self-test or broken pytest startup); execute the installer. Its next unconditional commands print the install-success instruction and pause. No claim is made here about the final process exit code after `pause`, because that was not exercised in `cmd.exe`.

**Impact:** The one-time installation/self-test gate gives a success instruction for a broken installation, obscuring the first useful diagnostic for the intended double-click workflow.

**Fix:** Capture/check pytest's error level immediately, print an explicit self-test failure, preserve the diagnostics, and exit nonzero rather than issuing the success instruction.

## S11-10 — Low: CLI Handshake Failures Bypass Connection Cleanup

**Locations:** `app/hub_tools.py:54-60,73-74`; `HubConnection.connect` opens transport before handshake at `app/robot_connection.py:189-199`.

**Reproduction, confirmed offline:**

```python
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from app import hub_tools

async def repro():
    hub = SimpleNamespace(
        connect=AsyncMock(side_effect=RuntimeError('offline handshake failed')),
        close=AsyncMock(),
    )
    with patch.object(hub_tools, 'Settings', side_effect=fresh), \
         patch.object(hub_tools, 'HubConnection', return_value=hub), \
         patch.object(hub_tools, 'BleTransport'):
        try:
            await hub_tools.main(['start', '--hub', 'offline-fake'])
        except RuntimeError:
            pass
    print(hub.close.await_count)  # 0

asyncio.run(repro())
```

**Impact:** A transport can open successfully and then fail information/notification setup without explicit disconnect. In the standalone CLI the process normally exits shortly afterwards, which limits severity; Bluetooth release behavior on Windows is unverified. Programmatic callers of `main()` can retain the opened transport longer.

**Fix:** Enclose connection, handshake reporting, and action execution in the existing `try/finally`; make close safe after partial connection.

## S11-11 — Low: Launcher Accepts Invalid Ports And Prints An Unusable URL For Port Zero

**Locations:** `launcher.py:50-57,65-75,84`.

**Reproduction, confirmed offline:** Extracted and executed the actual `free_port` function with Python AST to avoid launcher dependency/browser side effects, then called it with 0, -1, and 65536. Only local loopback socket binding was used.

Observed:

```text
free_port(0)     -> 0
free_port(-1)    -> OverflowError: bind(): port must be 0-65535.
free_port(65536) -> OverflowError: bind(): port must be 0-65535.
```

**Impact:** `--port 0` asks the OS to choose an ephemeral port, but `free_port` returns literal zero rather than the socket's assigned port. `TCPSite` subsequently receives zero again and the printed/opened URL remains `http://127.0.0.1:0/`, which is not the listening endpoint. Negative/out-of-range values bypass the `OSError` handler and crash. Searching upward from an occupied high port can likewise reach 65536.

**Fix:** Validate the command-line port range and clamp fallback candidates to 65535. Either disallow port zero or retrieve the actual bound port from the started server before printing/opening its URL.

## Compatibility Checks With No Finding

- `config.json` currently matches the defaults in `app/settings.py`; the checked-in default ports and slots are distinct. Findings above require supported settings changes or invalid external configuration rather than claiming the shipped JSON is already invalid.
- Queried version-specific PyPI JSON metadata for all five pinned requirements. Every version exists: `aiohttp==3.14.5`, `bleak==3.1.0`, `pyserial==3.5`, `pytest==9.1.1`, `pytest-asyncio==1.5.0`. The first, second, fourth, and fifth advertise Python `>=3.10`; pyserial advertises no Python constraint. pytest-asyncio requires pytest `>=8.4`, satisfied by the pin. There is no demonstrated declared Python-version conflict with `scripts/install.bat:21-25` or README's Python 3.10+ claim.
- Metadata checks are not a Windows installation/wheel or Bluetooth runtime test. Native/transitive dependency installation was not attempted.
- `requirements-dev.txt:1` includes runtime requirements and the installer explicitly installs this file (`scripts/install.bat:34`), so pytest being included is intentional for its self-test step.
- Remaining batch scripts were read. They quote the venv executable and use their own directory to select the project root; no verified path-with-spaces defect was found. Actual Windows launcher detection, `%*` argument forwarding, and trailing-`pause` exit-code behavior remain unverified rather than being reported as confirmed bugs.
