# Recorder And Controller Integration Audit

Audited commit: `3212f96`. Scope: `app/recorder.py` and its integration with `app/controller.py`, with protocol, receiver, simulator, route model, and generator inspected to establish observable consequences.

## Summary

| ID | Severity | Confirmed defect |
| --- | --- | --- |
| REC-01 | High / P1 | Attachment reversals collapse into a no-op; direction and speed changes are not preserved. |
| REC-02 | High / P1 | Command transitions and recording stop discard movement that occurred after the last telemetry packet. |
| REC-03 | High / P1 | Different settling delays reverse the order of sequential drive and attachment actions. |
| REC-04 | Medium / P2 | Recording can start with attachment positions from before the acknowledged reset. |
| REC-05 | Medium / P2 | Supported speed/telemetry settings make clockwise turns unwrap as counterclockwise. |
| REC-06 | Medium / P2 | Changing arc sharpness while driving fails to start a new segment. |
| REC-07 | Medium / P2 | Odometry applies a new command's direction to residual motion in the old direction. |
| REC-08 | Medium / P2 | Segments finished by command transitions do not publish their route update. |

All eight findings were reproduced offline with assertions. No hardware connection was used. Only this report was written by this audit.

## REC-01 — Attachment Reversals And Speed Changes Are Lost

**Source:** `app/recorder.py:130-139`, `151-174`; integration at `app/controller.py:324-326`.

`on_attachment()` receives only a moving/stopped boolean and a magnitude, so an existing attachment segment cannot distinguish forward motion from reverse motion. Any new nonzero command keeps the same segment and its original speed. After segments have settled, `_finish_att()` merges every consecutive recorded attachment movement on the same port, without checking either direction or speed.

**Validated triggers/results:**

1. With default settings, record attachment C from 0 to 180 degrees, release and give it two unchanged samples, then record the opposite key from 180 back to 0 and settle again. Two genuine opposite actions become one movement with `position=0`, `att_start=0`, and `att_delta=0`. Generated code contains only `attachmentTo(port.C, 0, 40)` after resetting C to zero. The entire extension/retraction disappears during replay.
2. Set `merge_repeated=False` and reverse before the first action settles. Both directions remain one open segment; returning to 0 causes the whole action to be rejected as a tiny tap. Thus disabling merging does not preserve a quick reversal.
3. Through `Controller._apply_drive()`, hold E at 40%, then change the attachment speed to 80% while E remains held. The fake robot receives `(index=0, dps=400)` followed by `(0, 800)`, but the only recorded movement has speed 40. The new speed never reaches the recording.

**Impact:** Routine attachment extend/retract sequences disappear, and intentionally different attachment speeds replay incorrectly. The README promises merging repeated presses of the *same* attachment key (`README.md:217-220`), not merging opposite keys.

**Fix direction:** Pass the signed attachment command into the recorder; store direction and speed in the open segment. Split on direction or speed changes. Merge only compatible same-direction/same-speed segments, honoring `merge_repeated` even when a new press occurs during settling. Preserve the first segment's start metadata and accumulated duration when merging.

## REC-02 — Stale Telemetry Is Used As A Command/Stop Boundary

**Source:** `app/recorder.py:188-194`, `122-127`; controller boundary creation at `app/controller.py:318-323`, `374-377`, `445-448`.

Changing commands immediately finishes the old segment at `_last_sample` and opens the new one at that same sample. The supplied command time is not used to resolve the boundary. Telemetry arriving afterward is assigned entirely to the new segment, even when most of its encoder delta belongs to the old command. `stop()` similarly commits the last cached sample and disables collection without obtaining the final telemetry.

**Validated real-receiver/physics repro:** Configure a permitted 500 ms telemetry interval. Drive forward at 40% from virtual time 0.51 to 0.90, then pivot right from 0.92 to 1.90. The last forward sample is at 0.569 with only one encoder degree; the next sample is at 1.069. When the pivot starts, the old forward segment is rejected as a tiny tap. Final route:

```text
['pivot_right']
physical final position: x=0.240454 cm, y=5.137920 cm
pivot encoder: left_start=-1, left_end=-310, left_delta=-309
```

The missing translation is absorbed into a pivot, whose recorded distance is always zero. No packet loss is required; 500 ms is accepted by the settings limits.

**Recording-stop variant:** The same forward press, ending the capture at 0.90 before the next packet, produces an empty route while the simulated robot has already traveled **3.104179 cm**. This exercises `Recorder.stop()` directly through the existing virtual-hub capture helper, the same finalizer invoked by `Controller.stop_recording()`.

**Impact:** Entire valid actions can vanish, and distance/heading from one kind of movement can be attributed to a different kind. Lower telemetry frequency increases the error; default telemetry merely narrows the affected interval.

**Fix direction:** Establish telemetry-backed command boundaries, preferably by emitting encoder/yaw snapshots when the hub applies a drive transition and correlating them with command sequence and hub time. Buffer transitions until their boundary samples are available. Recording stop should obtain/consume a final boundary sample before committing. Simply assigning the next packet wholesale to either segment cannot recover a mixed interval.

## REC-03 — Settling Can Reverse Sequential Action Order

**Source:** `app/recorder.py:143-149`, `196-212`, `168-177`, `224-230`.

Route entries are appended when segments *finish settling*, rather than in the order their commands started. Attachments require two unchanged positions; drive segments also wait at least `settle_ms / 3`. Additionally, `on_sample()` finalizes attachments before the drive segment on a sample where both become eligible.

**Validated repro:** Start a forward segment, release it at 1.000 s, and supply its final stopped encoder position at 1.010 s. Start an attachment at 1.011 s, move it 10 degrees, and release at 1.051 s. Supply unchanged samples at 1.100 and 1.150 s. These are sequential physical actions: the attachment starts after the drive is stationary. At 1.150 s both finalizers fire, attachment first:

```text
actual command order: forward, attachment
recorded route order: attachment(position=10), forward
```

The exact reproduction appears below. This does not rely on the documented limitation for operating attachments concurrently with driving.

**Impact:** An attachment action intended to happen after reaching a destination is exported before the drive to that destination. Similar completion-order races can affect other simultaneously pending segments.

**Fix direction:** Give segments a command/start sequence number and commit completed segments in that order, keeping their measured settling endpoints. Preserve the declared ordering of sequential commands independently of how long each device takes to be declared settled.

## REC-04 — Startup Baseline Can Predate Attachment Reset

**Source:** `app/controller.py:414-415`, `430-434`; protocol evidence at `app/robot_connection.py:325-327` and `hub/receiver.py:161-168`.

`reset_attachments()` confirms receipt of the Y command, but the receiver sends only an acknowledgement, not a new telemetry snapshot. Recording waits a fixed 150 ms and then copies `robot.telemetry.att1/att2`. A supported 500 ms telemetry period exceeds that wait, so the first sample can still contain pre-reset attachment values.

**Validated live-simulator repro:** Set telemetry to 500 ms, move the simulated attachment's physical position to 180 degrees, wait for telemetry to report it, and call the actual `Controller.start_recording()`. Observed immediately on return:

```text
before start telemetry.att1: 180
recorder._last_sample.att[0]: 180
robot.physics.raw_position(port.C): 0
```

Both reset acknowledgements succeeded. A press made before the next telemetry packet consequently starts from 180 in the recorder even though the motor's reset counter starts at zero. A genuine first move from 0 to 180 then has recorded delta zero and is dropped by `recorder.py:159-161`; other endpoints get incorrect raw start/delta metadata and tiny-tap classification.

**Impact:** The first attachment action after starting a route can be omitted or misclassified under a supported telemetry configuration, particularly when an attachment was already positioned before recording as instructed.

**Fix direction:** Require a telemetry sample known to be newer than the attachment reset before creating the recorder's first sample. Request a G snapshot after Y, or have Y return telemetry, and correlate freshness with hub time/sequence rather than sleeping a fixed duration.

## REC-05 — Supported Settings Alias Yaw Direction

**Source:** `app/recorder.py:60-66`; `app/route_model.py:37-39`; accepted configuration ranges at `app/settings.py:70`, `77`, `80`.

Unwrapping always chooses the shortest signed delta, which assumes less than 180 degrees of rotation between reports. The application accepts combinations of turn speed and telemetry period that violate this assumption, without guarding the recorder against ambiguous yaw.

**Validated real-receiver/physics repro:** `MAX_DRIVE_PCT=100`, `turn_factor=1`, `telemetry_ms=500`, and a clockwise pivot at wheel speeds `1100/-1100` with acceleration 10000 from time 0.51 to 2.51. All configuration values are supported. The physical model rotates **+1191.970340 degrees**, while odometry ends at **-248.0 degrees**. The recorded `pivot_right` has target -248 and a note saying the gyro turned the wrong way and the hub orientation should be checked.

Telemetry yaw values were `0, 0, 8.3, -57.1, -114.5, -171.9, 110.5, 112.0`: shortest-delta unwrapping loses four complete rotations and changes the turn's sign. Ordinary `170, 178, -178, -170` correctly unwraps to 190 and was separately checked; the finding is specifically the unguarded supported-rate combination.

**Impact:** Recorded turn direction and magnitude become false. Generated turn direction is derived from the corrupted heading change, so this is not only a display issue.

**Fix direction:** Accumulate continuous yaw on the hub at a guaranteed adequate internal rate, or constrain motion/telemetry combinations to satisfy the unwrapping limit with margin. Detect and reject/flag ambiguous gaps rather than claiming a reliable continuous heading or diagnosing motor/hub orientation from aliased data.

## REC-06 — Arc-Ratio Changes Do Not Segment The Recording

**Source:** `app/controller.py:292-295`, `315-323`; `app/recorder.py:186-187`.

The controller decides whether to notify the recorder using only `(kind, pct)`. Changing `arc_inner_ratio` changes the wheel command, but neither the kind nor percentage. Thus it sends the new wheel speeds without starting a new movement. The recorder also short-circuits repeated kind/speed inputs, so changing only the controller's comparison would be insufficient without extending the recorder boundary signal.

**Validated controller repro:** Hold W+A at 25%. `_apply_drive()` sends `(left=110, right=275, accel=800)`. Change arc ratio to zero and apply again; the sent command becomes `(0, 275, 800)`. Assert that `recorder._open` is still the identical object and no previous segment was added. With supplied telemetry, stopping creates only one `arc_fwd_left` with left distance 1.1 cm and right distance 5.3 cm.

**Impact:** A drive containing one moving-inner-wheel curve followed by a stationary-inner-wheel curve becomes one averaged-ratio arc. The generated arc helper uses one wheel-distance ratio (`app/code_generator.py:36-37`), so it cannot replay the deliberately changed path.

**Fix direction:** Include the commanded wheel ratio or full wheel-command signature in segment identity, and explicitly close/open a segment when it changes. Extend `Recorder.on_command()` accordingly rather than relying only on kind and speed.

## REC-07 — Reversal Momentum Gets The Wrong Odometry Sign

**Source:** `app/controller.py:321-322`; `app/recorder.py:68-75`.

The controller changes `odo.direction` immediately when it issues a reverse/pivot command. Odometry takes absolute wheel deltas and assigns all travel since the previous telemetry sample that new direction. During acceleration-limited reversal, the wheels are still physically traveling forward for multiple samples. Those forward increments are counted backward; changing to a pivot similarly discards residual translation.

**Validated real-receiver/physics repro, default settings:** Drive forward at 25% (`275/275`) from 0.5 to 1.5 seconds, then immediately reverse at 25% (`-275/-275`) until 2.5; finish at 3.3. Results:

```text
physics final y:   7.0901741425 cm
odometry final y:  0.8443271768 cm
position error:  -6.2458469657 cm
```

Both inputs and telemetry use the actual receiver and existing simulation model. This is a sustained default-acceleration effect, not merely rounding or one missing report.

**Impact:** The displayed route and stored movement endpoints are wrong by centimeters after ordinary direction changes. Arc conversion subsequently uses these stored coordinates (`app/route_model.py:254-261`), so inaccurate odometry also changes generated chord lengths/headings.

**Fix direction:** Integrate signed actual wheel motion after establishing motor mounting/sign calibration, rather than applying the newest requested direction to absolute deltas. Alternatively, enforce a settled transition before changing direction if that control behavior is intended. A timestamp fix alone cannot correct the several samples of physical deceleration after a reversal command.

## REC-08 — Command-Finalized Segments Are Not Published

**Source:** `app/controller.py:319-326`, `378-387`; route mutation at `app/recorder.py:192`, `225-230`.

`on_command()` can finish a segment and change `route.rev`, but `_apply_drive()` never checks for that revision change or publishes the route. The next `_on_telemetry()` snapshots the *already changed* revision before sampling, so its change check does not detect the earlier mutation either.

**Validated controller repro:** Start recording, apply W, supply a 100-degree forward sample, switch to D, then supply a pivot sample while D remains held. Capture emitted messages with a listener. The internal route contains the forward movement and has revision 1, but the emitted message types are only:

```text
['telemetry', 'log', 'telemetry']
```

No `route` message is emitted. Repeated transitions while keys remain held continue accumulating invisible finalized movements until a telemetry-driven finalization or recording stop publishes the route.

**Impact:** The live timeline and generated-code panel lag behind completed recorded movements during steering/speed transitions, despite logs reporting those movements as recorded.

**Fix direction:** Publish route/status changes around command-driven recorder mutations as well as sample-driven ones, or centralize revision notifications so every recorder add/replace path reaches the UI.

## Reproduction Details

Commands were executed from `/Users/NotSmartMan/drive-to-code` with `python3 -B`, avoiding bytecode writes. Settings were constructed from a nonexistent path and never saved.

### Attachment Merge And Settling Order

```python
from pathlib import Path
from app.settings import Settings
from app.recorder import Recorder, Sample
from app.route_model import Route

def settings():
    return Settings(Path('/nonexistent/recorder-audit-config.json'))

def sample(t, att=0, left=0):
    return Sample(t, left, -left, 0, 0, 0, (att, 0))

# REC-01: fully settled opposite presses are merged into a no-op.
s = settings()
r = Route()
rec = Recorder(r, s)
rec.start(sample(0))
rec.on_attachment(0, True, 40, 0)
rec.on_sample(sample(.1, 180))
rec.on_attachment(0, False, 40, .1)
for t in (.15, .2):
    rec.on_sample(sample(t, 180))
assert r.movements[0].position == 180
rec.on_attachment(0, True, 40, .3)
rec.on_sample(sample(.4, 0))
rec.on_attachment(0, False, 40, .4)
for t in (.45, .5):
    rec.on_sample(sample(t, 0))
assert len(r.movements) == 1 and r.movements[0].position == 0

# REC-01: disabling merging does not save a reversal during settling.
s.section('recording')['merge_repeated'] = False
r = Route()
rec = Recorder(r, s)
rec.start(sample(0))
rec.on_attachment(0, True, 40, 0)
rec.on_sample(sample(.1, 180))
rec.on_attachment(0, False, 40, .1)
rec.on_attachment(0, True, 40, .11)
rec.on_sample(sample(.2, 0))
rec.stop()
assert not r.movements

# REC-03: the drive has stopped before the attachment command starts.
s = settings()
r = Route()
rec = Recorder(r, s)
rec.start(sample(0))
rec.on_command('forward', 25, 0)
rec.on_sample(sample(.95, left=-80))
rec.on_command('idle', 0, 1.0)
rec.on_sample(sample(1.01, left=-100))
rec.on_attachment(0, True, 40, 1.011)
rec.on_sample(sample(1.05, 10, -100))
rec.on_attachment(0, False, 40, 1.051)
rec.on_sample(sample(1.10, 10, -100))
rec.on_sample(sample(1.15, 10, -100))
assert [m.type for m in r.movements] == ['attachment', 'forward']
```

### Real Receiver In Virtual Time: Segmentation, Yaw, Odometry

```python
from pathlib import Path
from app.settings import Settings
from tests.virtual_hub import VirtualHub

def settings():
    return Settings(Path('/nonexistent/recorder-audit-config.json'))

# Schedule configuration after receiver startup so its callback exists.
s = settings()
h = VirtualHub(s)
h.config(.02, tel=500)
h.hold(.51, .90, 'forward', 440, 440, 40)
h.hold(.92, 1.90, 'pivot_right', 264, -264, 24)
h.run(3)
r, odo = h.record_route()
assert [m.type for m in r.movements] == ['pivot_right']
assert h.physics.y > 5

h = VirtualHub(settings())
h.config(.02, tel=500)
h.hold(.51, .90, 'forward', 440, 440, 40)
h.run(.9)
r, odo = h.record_route()
assert not r.movements and h.physics.y > 3

s = settings()
s.validated_update({
    'calibration': {'MAX_DRIVE_PCT': 100},
    'driving': {'turn_factor': 1},
    'hub': {'telemetry_ms': 500},
})
h = VirtualHub(s)
h.config(.02, max_dps=1100, tel=500)
h.hold(.51, 2.51, 'pivot_right', 1100, -1100, 100, accel=10000)
h.run(3.6)
r, odo = h.record_route()
assert h.physics.heading > 1000 and odo.heading < 0

h = VirtualHub(settings())
h.config(.02)
h.hold(.5, 1.5, 'forward', 275, 275, 25)
h.hold(1.5, 2.5, 'reverse', -275, -275, 25)
h.run(3.3)
r, odo = h.record_route()
assert abs(odo.y - h.physics.y) > 6
```

### Startup Baseline Through The Live Simulator

```python
import asyncio
from pathlib import Path
from app.controller import Controller
from app.settings import Settings

async def main():
    s = Settings(Path('/nonexistent/recorder-audit-config.json'))
    s.section('hub')['telemetry_ms'] = 500
    c = Controller(s)
    await c.connect('sim')
    try:
        with c.robot.physics.lock:
            c.robot.physics.attach[2]['pos'] = 180.0  # port C
        await asyncio.sleep(.6)
        assert c.robot.telemetry.att1 == 180
        await c.start_recording()
        assert c.recorder._last_sample.att[0] == 180
        assert c.robot.physics.raw_position(2) == 0
    finally:
        await c.disconnect()
        if c._tick_task:
            c._tick_task.cancel()

asyncio.run(main())
```

The remaining controller reproductions used an in-memory connected robot with asynchronous `drive`, `attachment`, `heartbeat`, and `stop` methods, captured calls/messages, and fed `Telemetry` objects directly into `Controller._on_telemetry()`. The exact command and encoder sequences are specified in REC-01, REC-06, and REC-08; no transport or UI timing assumption was needed for those assertions.

## Checks And Limits

- Additional passing controls: normal ±180-degree yaw unwrapping (`170, 178, -178, -170 -> 190`), collection of continued encoder motion after key release, and merging consecutive same-heading/same-speed straight drives.
- The installed `python3` is 3.14.6 and does not have `pytest`; importing the existing pytest test modules failed with `ModuleNotFoundError: No module named 'pytest'`. No dependencies were installed or project files changed to run them. The findings above were validated with standalone assertions using the production code and the repository's existing simulation helpers.
- The documented limitations of replaying overlapping drive/attachment commands sequentially, and the existing PID implementation's wrap handling, were not reported as new recorder bugs. REC-03 uses sequential actions; REC-05 corrupts the recorded heading before export.
