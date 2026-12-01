"""Test helper: run the REAL hub/receiver.py in virtual time and script commands."""
from app.recorder import Odometry, Recorder, Sample
from app.robot_connection import receiver_source
from app.route_model import Route
from app.spike_sim_runtime import RobotPhysics, SimStop, SpikeRuntime, VirtualClock
from hub import protocol as P

KIND_DIR = {"forward": 1, "reverse": -1, "pivot_left": 0, "pivot_right": 0,
            "arc_fwd_left": 1, "arc_fwd_right": 1, "arc_rev_left": -1, "arc_rev_right": -1}


class VirtualHub:
    def __init__(self, settings, limit_s=120.0):
        sim = settings.section("simulator")
        self.settings = settings
        self.physics = RobotPhysics(deg_per_cm=settings.cal["DEG_PER_CM"], track_cm=sim["track_cm"],
                                    left_sign=sim["left_encoder_sign"], right_sign=sim["right_encoder_sign"])
        self.clock = VirtualClock(limit_s=limit_s)
        self.received = []   # (t, line)
        self.runtime = SpikeRuntime(self.physics, self.clock, on_tunnel_send=self._got)
        self.commands = []   # (t, kind, speed) for the recorder
        self.seq = 0

    def _got(self, data):
        for line in data.decode().split("\n"):
            if line.strip():
                self.received.append((self.clock.now(), line.strip()))

    def at(self, t, line):
        self.clock.schedule(t, lambda: self.runtime.tunnel.deliver(line.encode()))

    def next(self):
        self.seq += 1
        return self.seq

    def config(self, t, max_dps=440, wd=500, tel=50):
        self.at(t, P.cmd_config(self.next(), max_dps, wd, tel))

    def hold(self, t0, t1, kind, left, right, speed, accel=800, period=0.1):
        """Like holding keys: drive commands every 100 ms, then stop."""
        t = t0
        while t < t1:
            self.at(t, P.cmd_drive(self.next(), left, right, accel))
            t += period
        self.at(t1, P.cmd_stop(self.next()))
        self.commands.append((t0, kind, speed))
        self.commands.append((t1, "idle", 0))

    def hold_attachment(self, t0, t1, index, dps, speed, period=0.1):
        t = t0
        while t < t1:
            self.at(t, P.cmd_attachment(self.next(), index, dps))
            self.at(t + 0.001, P.cmd_heartbeat(self.next()))
            t += period
        self.at(t1, P.cmd_attachment(self.next(), index, 0))
        self.commands.append((t0, ("att", index, True), speed))
        self.commands.append((t1, ("att", index, False), speed))

    def run(self, until):
        self.clock.schedule(until, lambda: setattr(self.clock, "stopped", True))
        try:
            self.runtime.run_source(receiver_source(self.settings).decode(), "receiver.py")
        except SimStop:
            pass

    def telemetry(self):
        out = []
        for t, line in self.received:
            m = P.parse_line(line)
            if isinstance(m, P.Telemetry):
                out.append((t, m))
        return out

    def record_route(self, start_after=0.0):
        """Replay commands + telemetry through Odometry and Recorder, in time order."""
        route = Route("test")
        rec = Recorder(route, self.settings)
        odo = Odometry(self.settings.cal["DEG_PER_CM"])
        events = [(t, 1, ("tel", m)) for t, m in self.telemetry() if t >= start_after]
        events += [(t, 0, ("cmd", k, s)) for t, k, s in self.commands]
        events.sort(key=lambda e: (e[0], e[1]))
        self.reset_attachments_seen = True
        started = False
        for t, _, ev in events:
            if ev[0] == "tel":
                odo.update(ev[1])
                s = Sample(t, ev[1].pos_left, ev[1].pos_right, odo.heading, odo.x, odo.y,
                           (ev[1].att1, ev[1].att2))
                if not started:
                    rec.start(s)
                    started = True
                rec.on_sample(s)
            elif started and isinstance(ev[1], tuple):
                rec.on_attachment(ev[1][1], ev[1][2], ev[2], t)
            elif started:
                if ev[1] != "idle":
                    odo.direction = KIND_DIR[ev[1]]
                rec.on_command(ev[1], ev[2], t)
        rec.stop()
        return route, odo
