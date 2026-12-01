"""A small fake SPIKE App 3 Python runtime for running hub programs on the laptop.

It lets the SAME files that run on the hub (hub/receiver.py, your PID file,
exported programs) run against a simple physics model. Used by:
  * the simulator mode in the app (real-time clock)
  * the route preview ("what would my PID code do?")  (virtual clock)
  * the automated tests (virtual clock)

It is a model, not the real robot: no wheel slip, ideal gyro, simple motor
ramping. Only the SPIKE API calls used by these programs are provided.
"""
from __future__ import annotations

import builtins
import math
import threading
import time as _time
import types


class SimStop(Exception):
    """Raised inside the simulated hub program to end it."""


class SimTimeout(SimStop):
    pass


# --------------------------------------------------------------------------
# Clocks
# --------------------------------------------------------------------------
class VirtualClock:
    def __init__(self, limit_s: float = 300.0, op_cost_ms: float = 0.5):
        self.t = 0.0
        self.limit = limit_s
        self.op_cost = op_cost_ms / 1000
        self.events: list = []        # (time, fn) sorted
        self.stopped = False

    def now(self) -> float:
        return self.t

    def schedule(self, at: float, fn):
        self.events.append((at, fn))
        self.events.sort(key=lambda e: e[0])

    def advance(self, dt: float):
        self.t += dt
        while self.events and self.events[0][0] <= self.t:
            _, fn = self.events.pop(0)
            fn()
        if self.stopped:
            raise SimStop()
        if self.t > self.limit:
            raise SimTimeout(f"simulated program ran longer than {self.limit:.0f} s")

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
        self.deg_per_cm = deg_per_cm
        self.track_cm = track_cm
        self.left_sign = left_sign
        self.right_sign = right_sign
        self.left_port = left_port
        self.right_port = right_port
        self.x, self.y, self.heading = x, y, heading
        self.v = [0.0, 0.0]          # actual wheel speeds, deg/s, forward sense
        self.target = [0.0, 0.0]
        self.accel = [1000.0, 1000.0]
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
        with self.lock:
            while self.t < t:
                dt = min(0.001, t - self.t)
                self._step(dt)
                self.t += dt
                if self.t >= self._next_trace:
                    self.trace.append((round(self.t, 3), round(self.x, 2), round(self.y, 2),
                                       round(self.heading, 2)))
                    self._next_trace = self.t + self.trace_every

    def _step(self, dt):
        for i in (0, 1):
            diff = self.target[i] - self.v[i]
            maxd = self.accel[i] * dt
            self.v[i] += max(-maxd, min(maxd, diff))
            self.travel[i] += self.v[i] * dt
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

    # ---- what the hub can read ------------------------------------------------
    def raw_position(self, port: int) -> int:
        if port == self.left_port:
            raw = self.left_sign * self.travel[0]
        elif port == self.right_port:
            raw = self.right_sign * self.travel[1]
        else:
            raw = self.attach.setdefault(port, {"pos": 0.0, "target": None, "vel": 0})["pos"]
        return int(round(raw - self.enc_offset.get(port, 0.0)))

    def reset_position(self, port: int, value: int):
        self.enc_offset[port] = 0.0
        cur = self.raw_position(port)
        self.enc_offset[port] = cur - value

    def yaw_raw(self) -> int:
        """tilt_angles()[0]: decidegrees, counter-clockwise positive, wraps at +/-180."""
        gyro = self.heading - self.gyro_offset + self.gyro_reset_value
        ccw = -gyro
        ccw = (ccw + 180.0) % 360.0 - 180.0
        return int(round(ccw * 10))

    def reset_yaw(self, value: int):
        self.gyro_offset = self.heading
        self.gyro_reset_value = -value / 10.0  # value is a tilt (ccw) reading

    def set_tank(self, left: float, right: float, accel: float):
        self.target = [float(left), float(right)]
        self.accel = [float(accel), float(accel)]

    def stop_pair(self, mode: int):
        self.target = [0.0, 0.0]
        a = COAST_DECEL if mode == 0 else HOLD_DECEL
        self.accel = [a, a]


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
        if self.on_send:
            self.on_send(bytes(data))

    def deliver(self, data: bytes):
        if self._cb is not None:
            self._cb(data)


class SpikeRuntime:
    def __init__(self, physics: RobotPhysics, clock, on_tunnel_send=None):
        self.physics = physics
        self.clock = clock
        self.console: list = []
        self.tunnel = FakeTunnel(on_tunnel_send)
        self.modules = self._build_modules()

    def _sync(self):
        self.clock.op()
        self.physics.sync(self.clock.now())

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

        def relative_position(p):
            rt._sync()
            return ph.raw_position(p)

        def reset_relative_position(p, pos):
            rt._sync()
            ph.reset_position(p, pos)

        def _attach(p):
            return ph.attach.setdefault(p, {"pos": 0.0, "target": None, "vel": 0})

        def run(p, velocity, **k):
            rt._sync()
            a = _attach(p)
            a["target"], a["vel"] = None, velocity

        def run_to_relative_position(p, position, velocity, **k):
            rt._sync()
            a = _attach(p)
            a["target"] = position + ph.enc_offset.get(p, 0.0)
            a["vel"] = abs(velocity)

        def run_to_absolute_position(p, position, velocity, **k):
            run_to_relative_position(p, position, velocity)

        def stop(p, stop=BRAKE):
            rt._sync()
            a = _attach(p)
            a["vel"] = 0

        motor.relative_position = relative_position
        motor.reset_relative_position = reset_relative_position
        motor.run = run
        motor.run_to_relative_position = run_to_relative_position
        motor.run_to_absolute_position = run_to_absolute_position
        motor.stop = stop
        motor.velocity = lambda p: 0
        motor.absolute_position = lambda p: 0

        motor_pair = types.ModuleType("motor_pair")
        motor_pair.PAIR_1, motor_pair.PAIR_2, motor_pair.PAIR_3 = 0, 1, 2

        def pair(pr, left, right):
            ph.left_port, ph.right_port = left, right

        def move_tank(pr, left, right, *, acceleration=1000, deceleration=1000):
            rt._sync()
            ph.set_tank(left, right, acceleration)

        def pair_stop(pr, *, stop=BRAKE):
            rt._sync()
            ph.stop_pair(stop)

        motor_pair.pair = pair
        motor_pair.move_tank = move_tank
        motor_pair.stop = pair_stop
        motor_pair.unpair = lambda *a: None

        tm = types.ModuleType("time")

        def sleep_ms(ms):
            rt.clock.sleep(ms / 1000)
            rt.physics.sync(rt.clock.now())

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
        tm.time = lambda: int(rt.clock.now())

        runloop = types.ModuleType("runloop")

        async def rl_sleep_ms(ms):
            sleep_ms(ms)

        def rl_run(*coros):
            for coro in coros:
                try:
                    while True:
                        coro.send(None)
                except StopIteration:
                    pass

        runloop.sleep_ms = rl_sleep_ms
        runloop.run = rl_run
        runloop.until = _Anything()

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
        real_import = builtins.__import__
        mods = self.modules

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            if name in mods:
                return mods[name]
            if name.split(".")[0] in ("json", "math", "random", "ustruct", "struct", "sys"):
                return real_import(name, globals, locals, fromlist, level)
            raise ImportError(f"module {name!r} is not available in the SPIKE simulator")

        def fake_print(*args, sep=" ", end="\n", **k):
            self.console.append(sep.join(str(a) for a in args))

        fake_builtins = dict(vars(builtins))
        fake_builtins["__import__"] = fake_import
        fake_builtins["print"] = fake_print
        g = {"__name__": "__main__", "__builtins__": fake_builtins}
        exec(compile(source, filename, "exec"), g)
        return g


def simulate_program(source: str, settings, start=(0.0, 0.0, 0.0), limit_s: float | None = None) -> dict:
    """Run a complete exported program in virtual time. Returns trace + result."""
    sim = settings.section("simulator")
    ph = RobotPhysics(deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
                      left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"],
                      x=start[0], y=start[1], heading=start[2])
    clock = VirtualClock(limit_s=limit_s or sim["max_sim_seconds"], op_cost_ms=sim["loop_ms"] / 2)
    rt = SpikeRuntime(ph, clock)
    status, error = "finished", ""
    try:
        rt.run_source(source)
    except SimTimeout as e:
        status, error = "timeout", str(e)
    except SimStop:
        status = "stopped"
    except Exception as e:  # report errors from the user's code clearly
        status, error = "error", f"{type(e).__name__}: {e}"
    ph.sync(clock.now() + 0.3)
    return {"status": status, "error": error, "seconds": round(clock.now(), 2),
            "trace": ph.trace, "final": (round(ph.x, 2), round(ph.y, 2), round(ph.heading, 2)),
            "console": rt.console[-50:]}
