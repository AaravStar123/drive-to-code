"""Turn a recorded route into a self-contained SPIKE Prime (App 3) Python program.

The program uses only standard SPIKE modules (hub, motor, motor_pair, runloop,
time) and defines every helper it calls, so it can be uploaded and run as-is.
No PID file or tuning values are needed: wiring, inversion and physical
calibration come from the app's robot settings, and the motion helpers have
fixed, bounded behaviour (gyro-steered drives and arcs, gyro turns that keep
the recorded turn direction, attachment moves with deadlines). Every helper
stops its motors on completion, stall, timeout or error, so a blocked robot
never keeps driving.
"""
from __future__ import annotations

import builtins
import datetime as _dt
import math
from dataclasses import dataclass, field

from .program_check import check_self_contained
from .route_model import ARCS, ATTACH, PIVOTS, STRAIGHT, Route, normalize180


@dataclass
class GenResult:
    code: str
    warnings: list = field(default_factory=list)
    unsupported: list = field(default_factory=list)
    function_name: str = "recorded_run"
    arcs: int = 0
    is_async: bool = True
    runloop_name: str = "runloop"


@dataclass
class ExportResult:
    text: str
    report: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def fmt(x: float, decimals: int = 6) -> str:
    value = _number(x, "generated value")
    rounded = round(value, decimals)
    if value and not rounded:
        raise ValueError("Movement value is below the supported output precision")
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.{decimals}f}".rstrip("0").rstrip(".")


def _number(value, label):
    try:
        finite = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{label} must be a finite number")
    return float(value)


def _comment(value) -> str:
    # Metadata is always one physical comment line, including CR/Unicode separators.
    return str(value).encode("unicode_escape").decode("ascii")


def code_heading(h: float) -> float:
    return normalize180(round(_number(h, "heading"), 1))


def _configured_ports(settings) -> dict:
    hub, att = settings.section("hub"), settings.section("attachments")
    ports = {"left": hub["left_port"], "right": hub["right_port"],
             "attachment_1": att["att1_port"], "attachment_2": att["att2_port"]}
    if any(not isinstance(p, str) or p not in tuple("ABCDEF") for p in ports.values()) or len(set(ports.values())) != 4:
        raise ValueError("Configured motor ports must be four distinct letters A–F")
    return ports


def _sign(value) -> int:
    return -1 if value is True else 1


# Largest commands a program accepts: far beyond any FLL field or mechanism,
# small enough that encoder degrees and deadlines stay exact integers.
MAX_DISTANCE_CM = 100000
MAX_ATTACHMENT_DEG = 1000000

# Fixed behaviour of every generated program. These are not user tuning
# values; they are conservative settings that work on a standard SPIKE base.
_MOTION = '''
# Fixed motion behaviour (safe defaults for a SPIKE Prime driving base).
STEER_GAIN = 10        # wheel deg/s of correction per degree of heading error
TURN_GAIN = 8          # wheel deg/s per degree still to turn
MIN_DRIVE_DPS = 60     # slowest wheel speed that still moves reliably
MIN_TURN_DPS = 60
TURN_TOLERANCE = 1     # degrees
ATT_TOLERANCE = 1      # encoder degrees, verified after braking
SLOW_START = 0.7       # slow approach: fraction of the distance at full speed
SLOW_FACTOR = 0.4      # slow approach: speed fraction for the last part
STALL_MS = 800         # no progress for this long ends a movement
SETTLE_LIMIT_MS = 400  # longest wait for the wheels to stop after a movement
LOOP_MS = 10
ATT_SETTLE_MS = 80
_attachment_origins = {}
_return_origins = {}


def motion_guard():
    # The persistent receiver replaces this with its STOP/watchdog gate.
    pass


def motion_attachment(port_id, velocity):
    # The receiver replaces this hook to keep attachment telemetry current.
    pass


async def motion_sleep(ms):
    motion_guard()
    await runloop.sleep_ms(ms)
    motion_guard()


def capture_attachments():
    _attachment_origins.clear()
    _return_origins.clear()
    for p in (ATTACHMENT_1, ATTACHMENT_2):
        try:
            here = motor.relative_position(p)
        except OSError as exc:
            if exc.args and exc.args[0] in (19, 6):
                continue
            raise
        _attachment_origins[p] = here
        _return_origins[p] = here

def setup_drive_pair():
    # Program startup owns pairing. Shared motion helpers must not pair motors
    # at import time: the embedded receiver used to pair the same ports twice.
    # Release assignments a previous program may have left in any pair slot.
    for pair_id in (motor_pair.PAIR_1, motor_pair.PAIR_2, motor_pair.PAIR_3):
        try:
            motor_pair.unpair(pair_id)
        except ValueError:
            pass  # slot was not paired
    motor_pair.pair(motor_pair.PAIR_1, LEFT_WHEEL, RIGHT_WHEEL)


def clamp(value, low, high):
    return max(low, min(high, value))


def wrap180(angle):
    return (angle + 180) % 360 - 180


def get_yaw():
    # Clockwise-positive degrees, the same frame the app records in.
    return -motion_sensor.tilt_angles()[0] / 10


def tank(left, right):
    motion_guard()
    # Never command a wheel faster than the drive speed cap.
    cap = MAX_DEG * MAX_DRIVE_PCT / 100
    peak = max(abs(left), abs(right), cap)
    if peak > 0:
        left, right = left * cap / peak, right * cap / peak
    motor_pair.move_tank(motor_pair.PAIR_1, int(left * LEFT_SIGN), int(right * RIGHT_SIGN),
                         acceleration=ACCEL)


def stop_wheels():
    motor_pair.stop(motor_pair.PAIR_1, stop=motor.HOLD)


def stop_all():
    stop_wheels()
    for p in (ATTACHMENT_1, ATTACHMENT_2):
        try:
            motor.stop(p, stop=motor.HOLD)
        except OSError:
            pass  # attachment not connected


class Watch:
    # Ends a movement that times out or stops making progress.
    def __init__(self, what, timeout_ms):
        self.what, self.timeout = what, timeout_ms
        self.started = self.changed = time.ticks_ms()
        self.last = None

    def ok(self, progress):
        now = time.ticks_ms()
        if self.last is None or abs(progress - self.last) >= 1:
            self.last, self.changed = progress, now
        if time.ticks_diff(now, self.started) > self.timeout:
            print(self.what, "timed out")
            return False
        if time.ticks_diff(now, self.changed) > STALL_MS:
            print(self.what, "stalled")
            return False
        return True


def deadline_ms(degrees, dps):
    return int(abs(degrees) / max(dps, 1) * 2000) + 2000


async def reset_gyro():
    stop_wheels()
    await motion_sleep(200)  # a moving reset gives a bad zero
    motion_sensor.reset_yaw(0)
    await motion_sleep(50)


async def halt(result):
    # Brake and wait until the wheels have really stopped, so the next
    # movement does not start while the robot is still rolling.
    stop_wheels()
    started = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), started) < SETTLE_LIMIT_MS:
        if abs(motor.velocity(LEFT_WHEEL)) < 5 and abs(motor.velocity(RIGHT_WHEEL)) < 5:
            break
        await motion_sleep(LOOP_MS)
    return result


def wheel_travel(left0, right0):
    return (abs(motor.relative_position(LEFT_WHEEL) - left0)
            + abs(motor.relative_position(RIGHT_WHEEL) - right0)) / 2


async def drive(cm, speed, heading, slow=False):
    # Gyro-steered straight drive. Negative speed drives backwards.
    total = abs(cm) * DEG_PER_CM
    speed = clamp(speed, -MAX_DRIVE_PCT, MAX_DRIVE_PCT)
    peak = abs(MAX_DEG * speed / 100)
    if total <= 0 or peak <= 0:
        return True
    direction = 1 if speed > 0 else -1
    floor = min(MIN_DRIVE_DPS, peak)
    left0 = motor.relative_position(LEFT_WHEEL)
    right0 = motor.relative_position(RIGHT_WHEEL)
    watch = Watch("drive", deadline_ms(total, floor))
    try:
        while True:
            done = wheel_travel(left0, right0)
            if done >= total:
                return await halt(True)
            if not watch.ok(done):
                return await halt(False)
            limit = peak * SLOW_FACTOR if slow and done >= total * SLOW_START else peak
            # Decelerate into the target instead of braking from full speed.
            base = max(floor, min(limit, (2 * ACCEL * (total - done)) ** 0.5))
            correction = clamp(STEER_GAIN * wrap180(heading - get_yaw()), -base / 2, base / 2)
            tank(direction * base + correction, direction * base - correction)
            await motion_sleep(LOOP_MS)
    finally:
        stop_wheels()


async def turn(heading, sweep, speed):
    # Spin to an absolute heading. sweep is the recorded turn (degrees,
    # clockwise positive); it keeps the direction of turns past 180 degrees.
    peak = MAX_DEG * clamp(abs(speed), 0, MAX_DRIVE_PCT) / 100
    if peak <= 0:
        return True
    floor = min(MIN_TURN_DPS, peak)
    last = get_yaw()
    goal = wrap180(heading - last)
    if sweep > 180 and goal < 0:
        goal += 360
    elif sweep < -180 and goal > 0:
        goal -= 360
    turned = 0
    watch = Watch("turn", deadline_ms(goal * 4, floor))
    try:
        while True:
            now = get_yaw()
            turned += wrap180(now - last)
            last = now
            error = goal - turned
            if abs(error) <= TURN_TOLERANCE:
                stop_wheels()
                await motion_sleep(100)
                now = get_yaw()
                turned += wrap180(now - last)
                last = now
                if abs(goal - turned) <= TURN_TOLERANCE:
                    return await halt(True)
                continue
            if not watch.ok(turned):
                return await halt(False)
            velocity = clamp(abs(error) * TURN_GAIN, floor, peak)
            velocity = velocity if error > 0 else -velocity
            tank(velocity, -velocity)
            await motion_sleep(LOOP_MS)
    finally:
        stop_wheels()


async def arc(left_cm, right_cm, speed, heading, sweep):
    # Both wheels keep their recorded distance ratio while the gyro steers
    # the turn progressively towards the target heading.
    outer = max(left_cm, right_cm)
    speed = clamp(speed, -MAX_DRIVE_PCT, MAX_DRIVE_PCT)
    base = MAX_DEG * speed / 100
    if outer <= 0 or base == 0:
        return True
    left_speed, right_speed = base * left_cm / outer, base * right_cm / outer
    last = get_yaw()
    total_turn = sweep + wrap180(heading - last - sweep)
    wheel = LEFT_WHEEL if left_cm >= right_cm else RIGHT_WHEEL
    start = motor.relative_position(wheel)
    total = outer * DEG_PER_CM
    turned = 0
    watch = Watch("arc", deadline_ms(total, min(MIN_DRIVE_DPS, abs(base))))
    try:
        while True:
            done = abs(motor.relative_position(wheel) - start)
            if done >= total:
                return await halt(True)
            if not watch.ok(done):
                return await halt(False)
            now = get_yaw()
            turned += wrap180(now - last)
            last = now
            want = total_turn * done / total
            correction = clamp(STEER_GAIN * (want - turned), -abs(base) / 2, abs(base) / 2)
            tank(left_speed + correction, right_speed - correction)
            await motion_sleep(LOOP_MS)
    finally:
        stop_wheels()


def attachment_speed(p, velocity):
    motion_guard()
    if velocity:
        motor.run(p, int(velocity))
    else:
        motor.stop(p, stop=motor.HOLD)
    motion_attachment(p, velocity)


async def position_attachments(moves, speed):
    # Explicit closed-loop positioning: never depend on an un-awaited SDK move.
    peak = max(1, int(ATT_MAX_DEG * clamp(abs(speed), 0, 100) / 100))
    watches = [Watch("attachment", deadline_ms(target - motor.relative_position(p), max(peak / 3, 1)))
               for p, target in moves]
    settled = None
    try:
        while True:
            motion_guard()
            all_settled = True
            for (p, target), watch in zip(moves, watches):
                current = motor.relative_position(p)
                error = target - current
                if abs(error) <= ATT_TOLERANCE:
                    attachment_speed(p, 0)
                    if abs(motor.velocity(p)) >= 5:
                        all_settled = False
                else:
                    all_settled = False
                    if not watch.ok(current):
                        return False
                    velocity = min(peak, max(12, abs(error) * 8), (2000 * abs(error)) ** 0.5)
                    attachment_speed(p, velocity if error > 0 else -velocity)
            now = time.ticks_ms()
            if all_settled:
                if settled is None:
                    settled = now
                if time.ticks_diff(now, settled) >= ATT_SETTLE_MS:
                    return True
            else:
                settled = None
            await motion_sleep(LOOP_MS)
    finally:
        for p, _ in moves:
            motor.stop(p, stop=motor.HOLD)
            motion_attachment(p, 0)


async def attachment(p, sign, position, speed):
    origin = _attachment_origins.get(p, 0)
    return await position_attachments([(p, origin + int(round(position * sign)))], speed)


async def attachments_together(position, speed):
    # Unified attachment motor: both attachments run at the same time to the
    # same position (degrees from the route-start zero). False = stuck.
    moves = [(ATTACHMENT_1, _attachment_origins.get(ATTACHMENT_1, 0) + int(round(position * ATT1_SIGN))),
             (ATTACHMENT_2, _attachment_origins.get(ATTACHMENT_2, 0) + int(round(position * ATT2_SIGN)))]
    return await position_attachments(moves, speed)


async def return_attachments():
    await halt(True)
    if _return_origins and not await position_attachments(list(_return_origins.items()), 25):
        raise RuntimeError("Attachments did not return to their run-start positions")


async def replay_trace(points, offset=0, start=0, end=None):
    # [hub_ms, left/right forward encoder degrees, yaw tenths, attachment 1/2]
    # Time-based feed-forward plus encoder and gyro feedback preserves curves,
    # acceleration and simultaneous attachment motion across key transitions.
    end = len(points) if end is None else end
    if end - start < 2:
        return True
    left0 = -motor.relative_position(LEFT_WHEEL) * LEFT_SIGN
    right0 = motor.relative_position(RIGHT_WHEEL) * RIGHT_SIGN
    started = time.ticks_ms()
    index, last_yaw, yaw = start, get_yaw(), get_yaw()
    end_ms = points[end - 1][offset]
    a, b = points[index], points[index + 1]
    watches = [Watch("replay wheel", end_ms + 6000), Watch("replay wheel", end_ms + 6000)]
    att_watches = [Watch("replay attachment", end_ms + 6000), Watch("replay attachment", end_ms + 6000)]
    settled = None
    try:
        while True:
            motion_guard()
            elapsed = time.ticks_diff(time.ticks_ms(), started)
            if elapsed > end_ms + 5000:
                raise RuntimeError("Recorded trajectory did not reach its final pose")
            while index + 1 < end - 1 and elapsed >= b[offset]:
                index += 1
                a, b = b, points[index + 1]
            duration = max(1, b[offset] - a[offset])
            f = clamp((elapsed - a[offset]) / duration, 0, 1)
            target = [a[offset + k] + (b[offset + k] - a[offset + k]) * f for k in (1, 2, 3, 4, 5)]
            feed = [(b[offset + k] - a[offset + k]) * 1000 / duration if elapsed < end_ms else 0 for k in (1, 2, 4, 5)]
            current = [-motor.relative_position(LEFT_WHEEL) * LEFT_SIGN - left0,
                       motor.relative_position(RIGHT_WHEEL) * RIGHT_SIGN - right0]
            angle = get_yaw()
            yaw += wrap180(angle - last_yaw)
            last_yaw = angle
            heading_error = target[2] / 10 - yaw
            # Encoder feed-forward already carries the measured curvature.
            # A smaller gyro trim avoids double-steering short transitions.
            correction = clamp(3 * heading_error, -150, 150)
            wheel_errors = [target[i] - current[i] for i in (0, 1)]
            center_error = (wheel_errors[0] + wheel_errors[1]) / 2
            commands = [feed[0] + wheel_errors[0] * 6 + correction,
                        feed[1] + wheel_errors[1] * 6 - correction]
            finished = elapsed >= end_ms and abs(center_error) <= 2 and abs(heading_error) <= 1.5
            if finished:
                stop_wheels()
            else:
                tank(commands[0], commands[1])
            for i in (0, 1):
                if abs(commands[i]) > 20 and abs(wheel_errors[i]) > 4:
                    if not watches[i].ok(current[i]):
                        raise RuntimeError("Drive motor stalled during replay")
                else:
                    watches[i].changed = time.ticks_ms()
            for i, p in enumerate((ATTACHMENT_1, ATTACHMENT_2)):
                desired = target[3 + i]
                if desired <= -900000:
                    continue
                if p not in _attachment_origins:
                    if abs(desired) > ATT_TOLERANCE:
                        raise RuntimeError("A recorded attachment motor is missing")
                    continue
                sign = ATT1_SIGN if i == 0 else ATT2_SIGN
                here = (motor.relative_position(p) - _attachment_origins[p]) * sign
                error = desired - here
                velocity = clamp(feed[2 + i] + error * 10, -ATT_MAX_DEG, ATT_MAX_DEG)
                if elapsed >= end_ms and abs(error) <= ATT_TOLERANCE:
                    attachment_speed(p, 0)
                else:
                    attachment_speed(p, velocity * sign)
                if abs(error) > ATT_TOLERANCE or abs(motor.velocity(p)) >= 5:
                    finished = False
                if abs(error) > 3 and abs(velocity) > 15:
                    if not att_watches[i].ok(here):
                        raise RuntimeError("Attachment stalled during replay")
                else:
                    att_watches[i].changed = time.ticks_ms()
            finished = finished and max(abs(motor.velocity(p)) for p in (LEFT_WHEEL, RIGHT_WHEEL)) < 5
            if finished:
                if settled is None:
                    settled = time.ticks_ms()
                if time.ticks_diff(time.ticks_ms(), settled) >= ATT_SETTLE_MS:
                    return True
            else:
                settled = None
            await motion_sleep(LOOP_MS)
    finally:
        stop_all()
'''

_STARTUP = '''

async def attachment_startup(p, mode, position, velocity, timeout, skip_missing):
    # 'zero' marks the current position; 'absolute' moves first, then marks zero.
    try:
        motor.relative_position(p)
    except OSError as exc:
        # ENODEV/ENXIO identify absence; other hardware faults abort.
        if skip_missing and exc.args and exc.args[0] in (19, 6):
            return False
        raise
    try:
        if mode == 'absolute':
            started = time.ticks_ms()
            while True:
                angle = motor.absolute_position(p)
                if angle is None:
                    raise RuntimeError("Attachment absolute encoder unavailable")
                error = (position - angle + 180) % 360 - 180
                if abs(error) <= 2:
                    break
                if time.ticks_diff(time.ticks_ms(), started) >= timeout:
                    raise RuntimeError("Attachment startup positioning timed out")
                command = min(velocity, max(20, int(abs(error) * 10)))
                attachment_speed(p, command if error > 0 else -command)
                await motion_sleep(10)
        motor.stop(p, stop=motor.HOLD)
        # Keep the physical encoder frame intact so return-to-start can restore
        # even a nonzero, multi-turn position captured before startup homing.
        _attachment_origins[p] = motor.relative_position(p)
    finally:
        motor.stop(p, stop=motor.HOLD)
    return True
'''

# Names bound by the program template; the route function must not reuse them.
_RESERVED = {"port", "motion_sensor", "motor", "motor_pair", "runloop", "time", "LEFT_WHEEL",
             "RIGHT_WHEEL", "ATTACHMENT_1", "ATTACHMENT_2", "LEFT_SIGN", "RIGHT_SIGN", "ATT1_SIGN",
             "ATT2_SIGN", "DEG_PER_CM", "MAX_DEG", "MAX_DRIVE_PCT", "ATT_MAX_DEG", "ACCEL",
             "STEER_GAIN", "TURN_GAIN", "MIN_DRIVE_DPS", "MIN_TURN_DPS", "TURN_TOLERANCE",
             "ATT_TOLERANCE", "SLOW_START", "SLOW_FACTOR", "STALL_MS", "SETTLE_LIMIT_MS", "LOOP_MS", "halt", "clamp", "wrap180",
             "get_yaw", "tank", "stop_wheels", "stop_all", "Watch", "deadline_ms", "reset_gyro",
             "wheel_travel", "drive", "turn", "arc", "attachment", "attachments_together",
              "attachment_startup", "main", "motion_guard", "motion_attachment", "motion_sleep",
              "capture_attachments", "attachment_speed", "position_attachments", "return_attachments",
              "replay_trace", "_attachment_origins", "_return_origins", "ATT_SETTLE_MS"}


def _allocate(preferred: str, occupied: set) -> str:
    if not (isinstance(preferred, str) and preferred.isascii() and preferred.isidentifier()
            and not __import__("keyword").iskeyword(preferred)):
        raise ValueError(f"Invalid generated Python function name: {preferred!r}")
    candidate, index = preferred, 0
    while candidate in occupied:
        index += 1
        candidate = preferred + "_generated" + (str(index) if index > 1 else "")
    occupied.add(candidate)
    return candidate


def _startup_settings(settings):
    try:
        values = settings.section("startup")
    except KeyError:
        return None
    for number in (1, 2):
        if values[f"att{number}_mode"] not in ("none", "zero", "absolute"):
            raise ValueError("Attachment startup mode must be none, zero or absolute")
        position = _number(values[f"att{number}_position"], "startup position")
        if not 0 <= position <= 359:
            raise ValueError("Attachment startup position must be between 0 and 359 degrees")
    if not 0 < _number(values["speed"], "startup speed") <= 100:
        raise ValueError("Attachment startup speed must be between 0 and 100 percent")
    if not 0 < _number(values["timeout_ms"], "startup timeout") <= 120000:
        raise ValueError("Attachment startup timeout must be between 1 and 120000 ms")
    if type(values["skip_missing"]) is not bool:
        raise ValueError("Attachment startup skip_missing must be a boolean")
    return values


def _robot_block(settings, ports) -> str:
    cal, hub, att = settings.cal, settings.section("hub"), settings.section("attachments")
    accel = settings.section("driving").get("accel", 800)
    names = [_comment(att.get("att1_name", "Attachment 1")), _comment(att.get("att2_name", "Attachment 2"))]
    return (
        "from hub import port, motion_sensor\n"
        "import motor\n"
        "import motor_pair\n"
        "import runloop\n"
        "import time\n\n"
        "# Robot wiring and calibration from the app's robot settings.\n"
        f"LEFT_WHEEL = port.{ports['left']}\n"
        f"RIGHT_WHEEL = port.{ports['right']}\n"
        f"ATTACHMENT_1 = port.{ports['attachment_1']}  # {names[0]}\n"
        f"ATTACHMENT_2 = port.{ports['attachment_2']}  # {names[1]}\n"
        f"LEFT_SIGN = {_sign(hub.get('left_inverted'))}\n"
        f"RIGHT_SIGN = {_sign(hub.get('right_inverted'))}\n"
        f"ATT1_SIGN = {_sign(att.get('att1_inverted'))}\n"
        f"ATT2_SIGN = {_sign(att.get('att2_inverted'))}\n"
        f"DEG_PER_CM = {fmt(_number(cal['DEG_PER_CM'], 'DEG_PER_CM'))}  # wheel degrees per cm\n"
        f"MAX_DEG = {fmt(_number(cal['MAX_DEG'], 'MAX_DEG'))}  # wheel deg/s at 100 %\n"
        f"MAX_DRIVE_PCT = {fmt(_number(cal['MAX_DRIVE_PCT'], 'MAX_DRIVE_PCT'))}  # drive speed cap, %\n"
        f"ATT_MAX_DEG = {fmt(_number(att['att_max_deg'], 'att_max_deg'))}  # attachment deg/s at 100 %\n"
        f"ACCEL = {int(_number(accel, 'accel'))}  # deg/s^2, same as manual driving\n"
    )


def generate_route_code(route: Route, settings, function_name: str | None = None) -> GenResult:
    """Return the complete, self-contained program for ``route``."""
    cg, cal = settings.section("codegen"), settings.cal
    ports = _configured_ports(settings)
    occupied = set(_RESERVED) | set(dir(builtins))
    name = _allocate(function_name or cg["function_name"], occupied)
    res = GenResult(code="", function_name=name)
    body = []
    if cg["reset_gyro_at_start"]:
        body.append("await reset_gyro()")
    att_constants = {ports["attachment_1"]: ("ATTACHMENT_1", "ATT1_SIGN"),
                     ports["attachment_2"]: ("ATTACHMENT_2", "ATT2_SIGN")}
    att_ports = {m.port for m in route.movements if m.type == "attachment"}
    if any(p not in att_constants for p in att_ports):
        raise ValueError("Route attachment ports must match the configured attachment ports")
    unified = any(m.type == "attachment_both" for m in route.movements)
    if unified:   # unified attachment motor moves always drive both attachments
        att_ports |= {ports["attachment_1"], ports["attachment_2"]}
    att_ports = sorted(att_ports)
    startup = _startup_settings(settings)
    use_startup = False
    if startup is None:
        for p in att_ports:
            body.append(f"_attachment_origins[{att_constants[p][0]}] = motor.relative_position({att_constants[p][0]})"
                        "  # capture the run-start attachment position")
    else:
        velocity = max(1, int(settings.section("attachments")["att_max_deg"] * startup["speed"] / 100))
        for i in (1, 2):
            mode = startup[f"att{i}_mode"]
            if mode != "none":
                use_startup = True
                body.append(f"await attachment_startup(ATTACHMENT_{i}, {mode!r}, "
                            f"{fmt(startup[f'att{i}_position'])}, {velocity}, {int(startup['timeout_ms'])}, "
                            f"{startup['skip_missing']!r})")
        if use_startup:
            res.warnings.append("Attachment startup uses SPIKE motor absolute/relative encoders; "
                                "zero only marks the current position")

    from .replay import route_trace
    trace, trace_kind = route_trace(route, settings)
    moves = []
    yaw_now = 0.0
    for index, m in enumerate(route.movements, 1):
        target = code_heading(m.target_heading)
        speed = _number(m.speed, f"#{index} speed")
        distance = _number(m.distance_cm, f"#{index} distance")
        right_cm = _number(m.right_cm, f"#{index} right distance")
        start = _number(m.start_heading, f"#{index} start heading")
        end = _number(m.end_heading, f"#{index} end heading")
        if speed <= 0 or speed > 100 or distance < 0 or right_cm < 0:
            raise ValueError(f"#{index}: speed must be in (0, 100], distances nonnegative")
        if max(distance, right_cm) > MAX_DISTANCE_CM or abs(_number(m.position, "position")) > MAX_ATTACHMENT_DEG:
            raise ValueError(f"#{index}: distance or attachment position is too large for a SPIKE program")
        physical_max = settings.section("attachments")["att_max_deg"] if m.type in ATTACH else cal["MAX_DEG"]
        if physical_max * speed / 100 < 1:
            raise ValueError(f"#{index}: speed is below the motor's 1 degree/second resolution")
        if m.type in STRAIGHT + ARCS and speed > cal["MAX_DRIVE_PCT"]:
            res.warnings.append(f"#{index}: speed {fmt(speed)}% is above MAX_DRIVE_PCT "
                                f"{fmt(cal['MAX_DRIVE_PCT'])}%; the program caps it")
        comment = ""
        if cg["inline_comments"]:
            comment = f"  # #{index} {_comment(m.label)}"
            if m.type in ARCS + PIVOTS:
                comment += f", {fmt(start)} -> {fmt(end)} deg"
            if m.type == "attachment":
                comment += f" {_comment(m.port)}"
            elif m.type == "attachment_both":
                comment += f" {ports['attachment_1']}+{ports['attachment_2']}"
            if m.type in STRAIGHT:
                comment += f", {fmt(distance)} cm"
                if m.source == "recorded" and (delta := m.encoder.get("left_delta")) is not None:
                    comment += f" (port {ports['left']}: {_comment(delta)} deg)"
            if m.source != "recorded":
                comment += f" [{_comment(m.source)}]"
        signed_speed = -speed if m.type == "reverse" or m.type.startswith("arc_rev") else speed
        if m.type in STRAIGHT:
            if distance == 0:
                res.warnings.append(f"#{index}: distance is 0 cm, skipped")
                continue
            slow = ", slow=True" if m.slow else ""
            command = f"await drive({fmt(distance)}, {fmt(signed_speed)}, {fmt(target)}{slow})"
            yaw_now = target
        elif m.type in PIVOTS:
            # Keep the recorded continuous turn while it still ends at the target;
            # an edited target turns the short way from the planned heading.
            if m.pose_valid and end != start:
                sweep = end - start + normalize180(m.target_heading - end)
            else:
                sweep = normalize180(m.target_heading - yaw_now)
                if abs(sweep) == 180:
                    sweep = 180 if m.type == "pivot_right" else -180
            command = f"await turn({fmt(target)}, {fmt(round(sweep, 1))}, {fmt(speed)})"
            yaw_now = target
        elif m.type in ARCS:
            if not max(distance, right_cm):
                res.warnings.append(f"#{index}: arc has no wheel distance, skipped")
                continue
            sweep = end - start if m.pose_valid and end != start else normalize180(m.target_heading - yaw_now)
            res.arcs += 1
            command = (f"await arc({fmt(distance)}, {fmt(right_cm)}, {fmt(signed_speed)}, "
                       f"{fmt(target)}, {fmt(round(sweep, 1))})")
            yaw_now = target
        elif m.type == "attachment_both":
            position = _number(m.position, f"#{index} attachment position")
            command = (f"if not await attachments_together({fmt(position)}, {fmt(speed)}):\n"
                       f"    raise RuntimeError('Attachment movement #{index} did not reach its position')")
        elif m.type in ATTACH:
            position = _number(m.position, f"#{index} attachment position")
            constant, sign = att_constants[m.port]
            command = (f"if not await attachment({constant}, {sign}, {fmt(position)}, {fmt(speed)}):\n"
                       f"    raise RuntimeError('Attachment movement #{index} did not reach its position')")
        else:
            raise ValueError(f"Unsupported movement type: {m.type!r}")
        first, _, rest = command.partition("\n")
        moves.append(first + comment + ("\n" + rest if rest else ""))

    settle = int(_number(cg.get("settle_ms", 0), "settle_ms"))
    if trace:
        body.append("await replay_trace([")
        body.extend("    " + repr(tuple(point)) + "," for point in trace)
        body.append("])")
        if trace_kind == "legacy":
            res.warnings.append("Legacy recording: replay reconstructed from encoder/gyro endpoints. Re-record for full timing and simultaneous attachment capture.")
    else:
        for index, command in enumerate(moves):
            body.append(command)
            if settle > 0 and index < len(moves) - 1:
                body.append(f"await runloop.sleep_ms({settle})  # settle before the next movement")

    lines = [
        "# ==========================================================================",
        f"# Generated by FLL Drive Recorder on {_dt.datetime.now():%Y-%m-%d %H:%M}",
        f"# Route: {_comment(route.name)} ({len(route.movements)} movements)",
        "# Self-contained SPIKE Prime program: upload it and run it as-is.",
        *(["# Unified attachment motor: 'Both attachments' moves run attachments 1 and 2 together."]
          if unified else []),
        "# Distances in cm, speeds in %, headings in degrees (clockwise positive).",
        "# ==========================================================================",
        _robot_block(settings, ports) + _MOTION.rstrip() + (_STARTUP.rstrip() if use_startup else ""),
        "", "",
        "# GENERATED AUTONOMOUS ROUTE",
        f"async def {name}():",
    ]
    for command in body or ["pass"]:
        lines.extend("    " + line for line in command.splitlines())
    lines += ["", "", "async def main():", "    setup_drive_pair()", "    capture_attachments()", "    try:", f"        await {name}()", "        await return_attachments()", "    finally:",
              "        stop_all()", "", "", "runloop.run(main())", ""]
    res.code = "\n".join(lines)
    compile(res.code, "recorded_route.py", "exec")
    problems = check_self_contained(res.code)
    if problems:  # a generator defect, never a user error
        raise RuntimeError("Generated program is not self-contained: " + "; ".join(problems))
    return res


def build_program(route: Route, settings) -> ExportResult:
    """The program uploaded to the hub or exported, with a short settings report."""
    gen = generate_route_code(route, settings)
    ports = _configured_ports(settings)
    hub, att = settings.section("hub"), settings.section("attachments")
    report = [f"wheels: left {ports['left']}, right {ports['right']}"
              + "".join(f" ({side} inverted)" for side in ("left", "right") if hub.get(f"{side}_inverted")),
              f"attachments: {ports['attachment_1']}, {ports['attachment_2']}"
              + "".join(f" (attachment {i} inverted)" for i in (1, 2) if att.get(f"att{i}_inverted")),
              f"calibration: DEG_PER_CM {fmt(settings.cal['DEG_PER_CM'])}, MAX_DEG {fmt(settings.cal['MAX_DEG'])}"]
    return ExportResult(text=gen.code, report=report, warnings=gen.warnings)
