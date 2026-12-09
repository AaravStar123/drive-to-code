"""A small fake SPIKE App 3 Python runtime for running hub programs on the laptop.

It lets the SAME files that run on the hub (hub/receiver.py and the
exported programs) run against a simple physics model. Used by:
  * the simulator mode in the app (real-time clock)
  * the route preview ("what would the exported program do?")  (virtual clock)
  * the automated tests (virtual clock)

It is a model, not the real robot: no wheel slip, ideal gyro, simple drive-wheel
ramping. Attachment velocities change instantly; their ramp rates are not
modeled. Only the SPIKE API calls used by these programs are provided.
"""
from __future__ import annotations

import builtins
import heapq
import json as _json
import math
import random as _random
import struct as _struct
import threading
import time as _time
import types


MAX_SIM_SECONDS = 3600.0
MAX_TRACE_POINTS = 4096
MAX_CONSOLE_LINES = 50
MAX_CONSOLE_CHARS = 2048


def _finite(value, name):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value


class SimStop(BaseException):
    """Raised inside the simulated hub program to end it."""


class SimTimeout(SimStop):
    pass


# --------------------------------------------------------------------------
# Clocks
# --------------------------------------------------------------------------
class VirtualClock:
    def __init__(self, limit_s: float = 300.0, op_cost_ms: float = 0.5):
        self.t = 0.0
        self.limit = _finite(limit_s, "simulation limit")
        self.op_cost = _finite(op_cost_ms, "operation cost") / 1000
        if not 0 <= self.limit <= MAX_SIM_SECONDS or self.op_cost <= 0:
            raise ValueError(f"simulation limit must be 0..{MAX_SIM_SECONDS:g} s; operation cost must be positive")
        self.events: list = []        # (time, fn) sorted
        self.stopped = False

    def now(self) -> float:
        return self.t

    def schedule(self, at: float, fn):
        at = _finite(at, "event time")
        self.events.append((at, fn))
        self.events.sort(key=lambda e: e[0])

    def advance(self, dt: float):
        dt = _finite(dt, "sleep duration")
        if dt < 0:
            raise ValueError("sleep duration must not be negative")
        if self.stopped:
            raise SimStop()
        end = min(self.t + dt, self.limit)
        while self.events and self.events[0][0] <= end:
            at, fn = self.events.pop(0)
            self.t = max(self.t, at)
            fn()
            if self.stopped:
                raise SimStop()
        self.t = max(self.t, end)  # callbacks may themselves advance virtual time
        if self.stopped:
            raise SimStop()
        if self.t >= self.limit:
            raise SimTimeout(f"simulated program reached its {self.limit:g} s limit")

    def op(self):
        self.advance(self.op_cost)

    def sleep(self, seconds: float):
        self.advance(seconds)


class RealClock:
    def __init__(self):
        self.t0 = _time.monotonic()
        self.stopped = False

    def now(self) -> float:
        return _time.monotonic() - self.t0

    def op(self):
        if self.stopped:
            raise SimStop()

    def sleep(self, seconds: float):
        seconds = _finite(seconds, "sleep duration")
        if seconds < 0:
            raise ValueError("sleep duration must not be negative")
        end = _time.monotonic() + seconds
        while True:
            if self.stopped:
                raise SimStop()
            left = end - _time.monotonic()
            if left <= 0:
                return
            _time.sleep(min(left, 0.01))


# --------------------------------------------------------------------------
# Physics
# --------------------------------------------------------------------------
HOLD_DECEL = 10000.0
COAST_DECEL = 2500.0


class RobotPhysics:
    """Differential drive. Heading: clockwise positive degrees, 0 = facing +y."""

    def __init__(self, deg_per_cm=18.95, track_cm=11.2, left_sign=-1, right_sign=1,
                 x=0.0, y=0.0, heading=0.0, left_port=5, right_port=4):
        self.deg_per_cm = _finite(deg_per_cm, "degrees per cm")
        self.track_cm = _finite(track_cm, "track width")
        if self.deg_per_cm <= 0 or self.track_cm <= 0:
            raise ValueError("wheel calibration and track width must be positive")
        if left_sign not in (-1, 1) or right_sign not in (-1, 1):
            raise ValueError("encoder signs must be -1 or 1")
        if left_port == right_port:
            raise ValueError("drive ports must be different")
        self.left_sign = left_sign
        self.right_sign = right_sign
        self.left_port = left_port
        self.right_port = right_port
        self.x, self.y, self.heading = (_finite(x, "x"), _finite(y, "y"), _finite(heading, "heading"))
        self.v = [0.0, 0.0]          # actual wheel speeds, deg/s, forward sense
        self.target = [0.0, 0.0]
        self.accel = [1000.0, 1000.0]
        self.decel = [1000.0, 1000.0]
        self.position_target = [None, None]
        self.commands = {}            # port -> command generation (await completion/cancellation)
        self.travel = [0.0, 0.0]     # forward-sense wheel degrees
        self.enc_offset = {}         # port -> offset for relative position
        self.gyro_offset = 0.0       # heading at last reset_yaw(0)
        self.gyro_reset_value = 0.0
        self.attach = {}             # other ports: {'pos','target','vel'}
        self.t = 0.0
        self.trace = []
        self.trace_every = 0.02
        self._next_trace = 0.0
        self.lock = threading.RLock()
        self.odometer_cm = 0.0

    # ---- integration --------------------------------------------------------
    def sync(self, t: float):
        t = _finite(t, "physics time")
        with self.lock:
            while self.t < t:
                dt = min(0.001, t - self.t)
                self._step(dt)
                self.t += dt
                if self.t >= self._next_trace:
                    self.record_trace()
                    self._next_trace = self.t + self.trace_every

    def record_trace(self):
        if len(self.trace) >= MAX_TRACE_POINTS:
            # Retain the whole route rather than dropping its beginning.
            self.trace[:] = self.trace[::2]
            self.trace_every *= 2
        point = (round(self.t, 3), round(self.x, 2), round(self.y, 2), round(self.heading, 2))
        if not self.trace or point != self.trace[-1]:
            self.trace.append(point)

    def _step(self, dt):
        for i in (0, 1):
            target = self.target[i]
            end = self.position_target[i]
            if end is not None:
                remaining = end - self.travel[i]
                target = math.copysign(min(abs(target), math.sqrt(2 * self.decel[i] * abs(remaining))), remaining)
            reversing = target * self.v[i] < 0
            speeding_up = not reversing and abs(target) > abs(self.v[i])
            diff = (0.0 if reversing else target) - self.v[i]
            maxd = (self.accel[i] if speeding_up else self.decel[i]) * dt
            self.v[i] += max(-maxd, min(maxd, diff))
            before = self.travel[i]
            self.travel[i] += self.v[i] * dt
            if end is not None and (abs(end - self.travel[i]) < 0.001 or
                                    (end - before) * (end - self.travel[i]) <= 0):
                self.travel[i] = end
                self.v[i] = self.target[i] = 0.0
                self.position_target[i] = None
        vl, vr = self.v
        lin = (vl + vr) / 2 / self.deg_per_cm               # cm/s
        omega = (vl - vr) / self.deg_per_cm / self.track_cm  # rad/s, clockwise positive
        h = math.radians(self.heading)
        self.x += lin * dt * math.sin(h)
        self.y += lin * dt * math.cos(h)
        self.heading += math.degrees(omega * dt)
        self.odometer_cm += abs(lin) * dt
        for a in self.attach.values():
            if a["vel"]:
                step = a["vel"] * dt
                if a["target"] is None:
                    a["pos"] += step
                else:
                    d = a["target"] - a["pos"]
                    a["pos"] += max(-abs(step), min(abs(step), d))
                    if a["pos"] == a["target"]:
                        a["vel"] = 0.0

    # ---- what the hub can read ------------------------------------------------
    def wheel_index(self, port):
        if not isinstance(port, int) or not 0 <= port <= 5:
            raise ValueError("motor port must be A..F")
        if port == self.left_port:
            return 0
        if port == self.right_port:
            return 1
        return None

    def physical_position(self, port):
        self.wheel_index(port)  # validate before creating attachment state
        if port == self.left_port:
            raw = self.left_sign * self.travel[0]
        elif port == self.right_port:
            raw = self.right_sign * self.travel[1]
        else:
            raw = self.attach.setdefault(port, {"pos": 0.0, "target": None, "vel": 0})["pos"]
        return raw

    def raw_position(self, port: int) -> int:
        return int(round(self.physical_position(port) - self.enc_offset.get(port, 0.0)))

    def motor_velocity(self, port):
        index = self.wheel_index(port)
        if index is not None:
            return (self.left_sign, self.right_sign)[index] * self.v[index]
        self.physical_position(port)
        return self.attach[port]["vel"]

    def reset_position(self, port: int, value: int):
        self.enc_offset[port] = self.physical_position(port) - _finite(value, "encoder position")

    def yaw_raw(self) -> int:
        """tilt_angles()[0]: decidegrees, counter-clockwise positive, wraps at +/-180."""
        gyro = self.heading - self.gyro_offset + self.gyro_reset_value
        ccw = -gyro
        ccw = (ccw + 180.0) % 360.0 - 180.0
        return int(round(ccw * 10))

    def reset_yaw(self, value: int):
        self.gyro_offset = self.heading
        self.gyro_reset_value = -value / 10.0  # value is a tilt (ccw) reading

    def move_motor(self, port, velocity, *, position=None, acceleration=1000, deceleration=1000):
        velocity = _finite(velocity, "motor velocity")
        acceleration = _finite(acceleration, "acceleration")
        deceleration = _finite(deceleration, "deceleration")
        if acceleration <= 0 or deceleration <= 0:
            raise ValueError("acceleration and deceleration must be positive")
        if position is not None:
            position = _finite(position, "motor target")
            delta = position - self.physical_position(port)
            if delta and not velocity:
                raise ValueError("a position move requires nonzero velocity")
            velocity = math.copysign(abs(velocity), delta) if delta else 0.0
        with self.lock:
            index = self.wheel_index(port)
            self.commands[port] = self.commands.get(port, 0) + 1
            if index is not None:
                sign = (self.left_sign, self.right_sign)[index]
                self.target[index] = velocity / sign
                self.accel[index], self.decel[index] = acceleration, deceleration
                self.position_target[index] = position / sign if position is not None else None
                if position is not None and not velocity:
                    self.position_target[index] = None
                    self.v[index] = 0.0
            else:
                self.physical_position(port)
                self.attach[port].update(target=position, vel=velocity)
            return self.commands[port]

    def move_pair(self, left_port, right_port, left, right, *, acceleration=1000, deceleration=1000):
        # Reject the complete command before changing targets or cancelling
        # either motor's outstanding position completion.
        left = _finite(left, "motor velocity")
        right = _finite(right, "motor velocity")
        acceleration = _finite(acceleration, "acceleration")
        deceleration = _finite(deceleration, "deceleration")
        if acceleration <= 0 or deceleration <= 0:
            raise ValueError("acceleration and deceleration must be positive")
        self.wheel_index(left_port)
        self.wheel_index(right_port)
        with self.lock:
            self.move_motor(left_port, left, acceleration=acceleration, deceleration=deceleration)
            self.move_motor(right_port, right, acceleration=acceleration, deceleration=deceleration)

    def motor_busy(self, port, command):
        if self.commands.get(port) != command:
            return False
        index = self.wheel_index(port)
        if index is not None:
            return self.position_target[index] is not None
        return bool(self.attach[port]["vel"])

    def stop_motor(self, port, mode):
        rate = COAST_DECEL if mode in (0, 4) else HOLD_DECEL
        self.move_motor(port, 0, acceleration=rate, deceleration=rate)

    def set_tank(self, left: float, right: float, accel: float, decel=1000):
        self.move_pair(self.left_port, self.right_port, self.left_sign * left, self.right_sign * right,
                       acceleration=accel, deceleration=decel)

    def stop_pair(self, mode: int):
        self.stop_motor(self.left_port, mode)
        self.stop_motor(self.right_port, mode)

    def stop_all(self):
        self.stop_pair(2)
        for port in tuple(self.attach):
            self.stop_motor(port, 2)


# --------------------------------------------------------------------------
# Fake modules
# --------------------------------------------------------------------------
class _Anything:
    """Accepts any attribute access / call (for app.linegraph, sound, display...)."""

    def __getattr__(self, name):
        return _Anything()

    def __call__(self, *a, **k):
        return None

    def __int__(self):
        return 0


class FakeTunnel:
    def __init__(self, on_send=None):
        self._cb = None
        self.on_send = on_send
        self.sent: list = []

    def callback(self, fn):
        self._cb = fn

    def send(self, data: bytes):
        self.sent.append(bytes(data))
        del self.sent[:-256]
        if self.on_send:
            self.on_send(bytes(data))

    def deliver(self, data: bytes):
        if self._cb is not None:
            self._cb(data)


class _Sleep:
    def __init__(self, seconds):
        self.seconds = _finite(seconds, "sleep duration")
        if self.seconds < 0:
            raise ValueError("sleep duration must not be negative")

    def __await__(self):
        yield self


class _MotorCompletion:
    """An already-started command: safe to ignore or await (unlike a coroutine)."""

    def __init__(self, runtime, port, command):
        self.runtime, self.port, self.command = runtime, port, command

    def __await__(self):
        while self.runtime.physics.motor_busy(self.port, self.command):
            yield _Sleep(0.005)
        return 0  # motor.READY


class _ConsoleStream:
    def __init__(self, write):
        self._write = write

    def write(self, text):
        self._write(str(text))
        return len(text)

    def flush(self):
        pass


class SpikeRuntime:
    def __init__(self, physics: RobotPhysics, clock, on_tunnel_send=None):
        self.physics = physics
        self.clock = clock
        self.console: list = []
        self.tunnel = FakeTunnel(on_tunnel_send)
        self.pairs = {}
        self._running_loop = False
        self.modules = self._build_modules()
        self._add_standard_modules()

    def _sync(self):
        self.clock.op()
        self.physics.sync(self.clock.now())

    def _sleep(self, seconds):
        try:
            self.clock.sleep(seconds)
        finally:
            self.physics.sync(self.clock.now())

    def _record_console(self, text):
        self.console.append(text[:MAX_CONSOLE_CHARS])
        del self.console[:-MAX_CONSOLE_LINES]

    def _run_loop(self, *awaitables):
        if self._running_loop:
            raise RuntimeError("runloop.run cannot be nested")
        self._running_loop = True
        pending, iterators = [], []
        sequence = 0
        try:
            for awaitable in awaitables:
                iterator = awaitable.__await__()
                iterators.append(iterator)
                heapq.heappush(pending, (self.clock.now(), sequence, iterator))
                sequence += 1
            while pending:
                wake, _, iterator = heapq.heappop(pending)
                self._sleep(max(0.0, wake - self.clock.now()))
                # Also budget zero-duration cooperative yields.
                self._sync()
                try:
                    wait = iterator.send(None)
                except StopIteration:
                    continue
                if wait is None:
                    wait = _Sleep(0)
                if not isinstance(wait, _Sleep):
                    raise TypeError("unsupported awaitable; use simulated runloop or motor operations")
                heapq.heappush(pending, (self.clock.now() + wait.seconds, sequence, iterator))
                sequence += 1
        finally:
            self._running_loop = False
            for iterator in iterators:
                try:
                    iterator.close()
                except BaseException:
                    pass

    def _add_standard_modules(self):
        # These are compatibility facades, not a Python security sandbox. In
        # particular, do not expose the host sys.modules or global random state.
        for name, original in (("math", math), ("struct", _struct)):
            module = types.ModuleType(name)
            module.__dict__.update({k: v for k, v in vars(original).items() if not k.startswith("__")})
            self.modules[name] = module
        self.modules["ustruct"] = self.modules["struct"]
        gc = types.ModuleType("gc")
        gc.collect = lambda: None  # Hub collection has no simulated time or host-global effects.
        self.modules["gc"] = gc

        random = types.ModuleType("random")
        generator = _random.Random()
        for name in dir(generator):
            if not name.startswith("_"):
                setattr(random, name, getattr(generator, name))
        random.Random = type("Random", (_random.Random,), {})
        self.modules["random"] = random

        json = types.ModuleType("json")
        json.dumps = lambda value, **kwargs: _json.JSONEncoder(**kwargs).encode(value)
        json.loads = lambda value, **kwargs: _json.loads(value, **kwargs)
        json.dump = lambda value, stream, **kwargs: stream.write(json.dumps(value, **kwargs))
        json.load = lambda stream, **kwargs: json.loads(stream.read(), **kwargs)
        self.modules["json"] = json

        sys = types.ModuleType("sys")
        sys.modules = dict(self.modules)
        sys.modules["sys"] = sys
        sys.path, sys.argv = [], []
        sys.platform = "spike-simulator"
        sys.version = "SPIKE simulator (CPython compatibility runtime)"
        sys.stdout = sys.stderr = _ConsoleStream(self._record_console)

        def exit(code=0):
            raise SystemExit(code)

        sys.exit = exit
        sys.print_exception = lambda exc, file=None: self._record_console(f"{type(exc).__name__}: {exc}")
        self.modules["sys"] = sys

    def _build_modules(self) -> dict:
        rt = self
        ph = self.physics
        HOLD, BRAKE, COAST = 2, 1, 0

        port = types.SimpleNamespace(A=0, B=1, C=2, D=3, E=4, F=5)

        def tilt_angles():
            rt._sync()
            return (ph.yaw_raw(), 0, 0)

        def reset_yaw(v=0):
            rt._sync()
            ph.reset_yaw(v)

        motion_sensor = types.SimpleNamespace(
            tilt_angles=tilt_angles, reset_yaw=reset_yaw,
            angular_velocity=lambda *a: (0, 0, 0), acceleration=lambda *a: (0, 0, 0),
            stable=lambda: True, TOP=0, FRONT=1, RIGHT=2, BOTTOM=3, BACK=4, LEFT=5,
            set_yaw_face=lambda *a: True)
        light_matrix = _Anything()
        hub = types.ModuleType("hub")
        hub.port = port
        hub.motion_sensor = motion_sensor
        hub.light_matrix = light_matrix
        hub.button = _Anything()
        hub.sound = _Anything()
        hub.light = _Anything()
        hub.config = {"module_tunnel": self.tunnel}

        motor = types.ModuleType("motor")
        motor.HOLD, motor.BRAKE, motor.COAST = HOLD, BRAKE, COAST
        motor.SMART_COAST, motor.SMART_BRAKE, motor.CONTINUE = 4, 5, 3
        motor.READY, motor.RUNNING, motor.STALLED = 0, 1, 2
        motor.CLOCKWISE, motor.COUNTERCLOCKWISE = 0, 1
        motor.SHORTEST_PATH, motor.LONGEST_PATH = 2, 3

        def relative_position(p):
            rt._sync()
            return ph.raw_position(p)

        def reset_relative_position(p, pos):
            rt._sync()
            ph.reset_position(p, pos)

        def run(p, velocity, **k):
            rt._sync()
            ph.move_motor(p, velocity, acceleration=k.get("acceleration", 1000),
                          deceleration=k.get("deceleration", 1000))

        def position_move(p, position, velocity, options):
            command = ph.move_motor(p, velocity, position=position,
                                    acceleration=options.get("acceleration", 1000),
                                    deceleration=options.get("deceleration", 1000))
            return _MotorCompletion(rt, p, command)

        def run_to_relative_position(p, position, velocity, **k):
            rt._sync()
            target = _finite(position, "relative target") + ph.enc_offset.get(p, 0.0)
            return position_move(p, target, velocity, k)

        def run_to_absolute_position(p, position, velocity, *, direction=motor.SHORTEST_PATH, **k):
            rt._sync()
            position = _finite(position, "absolute target")
            if not 0 <= position < 360:
                raise ValueError("absolute target must be 0..359 degrees")
            current = ph.physical_position(p)
            clockwise = (position - current) % 360
            counterclockwise = clockwise - 360 if clockwise else 0.0
            if direction == motor.CLOCKWISE:
                delta = clockwise
            elif direction == motor.COUNTERCLOCKWISE:
                delta = counterclockwise
            elif direction == motor.SHORTEST_PATH:
                delta = clockwise if clockwise <= 180 else counterclockwise
            elif direction == motor.LONGEST_PATH:
                delta = counterclockwise if clockwise <= 180 else clockwise
            else:
                raise ValueError("unknown motor direction")
            return position_move(p, current + delta, velocity, k)

        def run_for_degrees(p, degrees, velocity, **k):
            rt._sync()
            distance = _finite(degrees, "degrees")
            speed = _finite(velocity, "velocity")
            target = ph.physical_position(p) + distance * (-1 if speed < 0 else 1)
            return position_move(p, target, speed, k)

        def stop(p, stop=BRAKE):
            rt._sync()
            ph.stop_motor(p, stop)

        def velocity(p):
            rt._sync()
            return int(round(ph.motor_velocity(p)))

        def absolute_position(p):
            rt._sync()
            # SPIKE reads are signed; position commands use angles 0..359.
            return (int(round(ph.physical_position(p))) + 180) % 360 - 180

        motor.relative_position = relative_position
        motor.reset_relative_position = reset_relative_position
        motor.run = run
        motor.run_to_relative_position = run_to_relative_position
        motor.run_to_absolute_position = run_to_absolute_position
        motor.run_for_degrees = run_for_degrees
        motor.stop = stop
        motor.velocity = velocity
        motor.absolute_position = absolute_position

        motor_pair = types.ModuleType("motor_pair")
        motor_pair.PAIR_1, motor_pair.PAIR_2, motor_pair.PAIR_3 = 0, 1, 2

        def pair(pr, left, right):
            if pr not in (0, 1, 2):
                raise ValueError("motor pair must be PAIR_1..PAIR_3")
            ph.wheel_index(left)
            ph.wheel_index(right)
            if left == right:
                raise ValueError("a pair requires two different ports")
            for existing, ports in rt.pairs.items():
                for p in (left, right):
                    if p in ports:
                        raise ValueError(f"PORT{'ABCDEF'[p]} is assigned to PAIR_{existing + 1}")
            rt.pairs[pr] = (left, right)

        def pair_ports(pr):
            if pr not in rt.pairs:
                raise ValueError("motor pair has not been paired")
            return rt.pairs[pr]

        def move_tank(pr, left, right, *, acceleration=1000, deceleration=1000):
            rt._sync()
            lp, rp = pair_ports(pr)
            # SPIKE pair convention: left shaft turns negative, right positive.
            # Receiver/export code already applies configured input inversions.
            ph.move_pair(lp, rp, -left, right, acceleration=acceleration, deceleration=deceleration)

        def pair_stop(pr, *, stop=BRAKE):
            rt._sync()
            for p in pair_ports(pr):
                ph.stop_motor(p, stop)

        def unpair(pr):
            pair_ports(pr)  # Reject an unused slot before touching the physics clock.
            pair_stop(pr)
            del rt.pairs[pr]

        motor_pair.pair = pair
        motor_pair.move_tank = move_tank
        motor_pair.stop = pair_stop
        motor_pair.unpair = unpair

        tm = types.ModuleType("time")

        def sleep_ms(ms):
            rt._sleep(ms / 1000)

        def ticks_us():
            rt._sync()
            return int(rt.clock.now() * 1_000_000)

        def ticks_ms():
            rt._sync()
            return int(rt.clock.now() * 1000)

        tm.sleep_ms = sleep_ms
        tm.sleep = lambda s: sleep_ms(s * 1000)
        tm.sleep_us = lambda us: sleep_ms(us / 1000)
        tm.ticks_us = ticks_us
        tm.ticks_ms = ticks_ms
        tm.ticks_diff = lambda a, b: a - b
        tm.ticks_add = lambda a, b: a + b
        tm.time = lambda: ticks_ms() // 1000

        runloop = types.ModuleType("runloop")

        async def until(predicate, timeout=0):
            timeout_s = _finite(timeout, "until timeout") / 1000
            if timeout_s < 0:
                raise ValueError("until timeout must not be negative")
            deadline = rt.clock.now() + timeout_s
            while True:
                rt._sync()
                if predicate():
                    return True
                if timeout_s and rt.clock.now() >= deadline:
                    return False
                await _Sleep(0.001)

        runloop.sleep_ms = lambda ms: _Sleep(ms / 1000)
        runloop.run = rt._run_loop
        runloop.until = until

        app = types.ModuleType("app")
        for name in ("linegraph", "bargraph", "display", "music", "sound"):
            setattr(app, name, _Anything())
        color = types.ModuleType("color")
        for i, name in enumerate(["BLACK", "MAGENTA", "PURPLE", "BLUE", "AZURE", "TURQUOISE",
                                  "GREEN", "YELLOW", "ORANGE", "RED", "WHITE"]):
            setattr(color, name, i)
        color.UNKNOWN = -1

        mods = {"hub": hub, "motor": motor, "motor_pair": motor_pair, "time": tm,
                "runloop": runloop, "app": app, "color": color}
        for name in ("color_sensor", "distance_sensor", "force_sensor", "color_matrix",
                     "device", "orientation"):
            mods[name] = _Anything()
        return mods

    def run_source(self, source: str, filename: str = "program.py"):
        """Execute a hub program. Raises SimStop/SimTimeout when ended early."""
        mods = self.modules

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if not level and name in mods:
                return mods[name]
            raise ImportError(f"module {name!r} is not available in the SPIKE simulator")

        def fake_print(*args, sep=" ", end="\n", **k):
            self._record_console(sep.join(str(a) for a in args))

        fake_builtins = dict(vars(builtins))
        fake_builtins["__import__"] = fake_import
        fake_builtins["print"] = fake_print
        g = {"__name__": "__main__", "__builtins__": fake_builtins}
        main = types.ModuleType("__main__")
        main.__dict__.update(g)
        g = main.__dict__
        mods["sys"].modules["__main__"] = main
        exec(compile(source, filename, "exec"), g)
        return g


def simulate_program(source: str, settings, start=(0.0, 0.0, 0.0), limit_s: float | None = None) -> dict:
    """Synchronous test runner; arbitrary Python needs simulate_program_isolated.

    Virtual time is bounded, but this function cannot interrupt a Python busy
    loop. The async process API enforces an independent parent-side deadline.
    """
    try:
        sim = settings.section("simulator")
        hub = settings.section("hub")
        clock = VirtualClock(limit_s=sim["max_sim_seconds"] if limit_s is None else limit_s,
                             op_cost_ms=sim["loop_ms"] / 2)
        ph = RobotPhysics(deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
                          left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
                          left_port="ABCDEF".index(hub["left_port"]),
                          right_port="ABCDEF".index(hub["right_port"]),
                          x=start[0], y=start[1], heading=start[2])
        rt = SpikeRuntime(ph, clock)
    except Exception as e:
        return {"status": "error", "error": f"{type(e).__name__}: {e}", "seconds": 0.0,
                "trace": [], "final": (0.0, 0.0, 0.0), "console": []}
    status, error = "finished", ""
    try:
        rt.run_source(source)
    except SimTimeout as e:
        status, error = "timeout", str(e)
    except SimStop:
        status = "stopped"
    except (Exception, SystemExit, KeyboardInterrupt) as e:
        status, error = "error", f"{type(e).__name__}: {e}"
    ph.sync(clock.now())
    ph.stop_all()
    # Settle only after normal completion, never beyond the virtual deadline.
    # Include this physical time in the reported duration and final trace.
    settle = min(0.3, max(abs(v) for v in ph.v) / HOLD_DECEL + 0.001) if any(ph.v) else 0
    end = min(clock.limit, clock.now() + settle) if status == "finished" else clock.now()
    ph.sync(end)
    ph.record_trace()
    return {"status": status, "error": error[:MAX_CONSOLE_CHARS], "seconds": round(end, 3),
            "trace": ph.trace, "final": (round(ph.x, 2), round(ph.y, 2), round(ph.heading, 2)),
            "console": rt.console[-50:]}


async def simulate_program_isolated(source, settings, start=(0.0, 0.0, 0.0), wall_timeout=10):
    """Preview in a fresh, cancellable process. See app.preview_worker."""
    from .preview_worker import simulate_program_isolated as isolated
    return await isolated(source, settings, start, wall_timeout)
