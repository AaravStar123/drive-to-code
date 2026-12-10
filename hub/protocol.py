"""Text protocol between the laptop app and hub/receiver.py.

This is OUR protocol, carried inside LEGO's official TunnelMessage (0x32).
One command per line, ASCII, fields separated by single spaces, '\\n' ends a line.

Laptop -> hub
  C <seq> <max_dps> <watchdog_ms> <telemetry_ms>   configure safety limits
  D <seq> <left_dps> <right_dps> <accel>           tank drive (deg/s, deg/s^2)
  S <seq>                                          stop now (motor.HOLD)
  H <seq>                                          heartbeat (keeps watchdog alive)
  Z <seq> <yaw_raw>                                stop, settle, reset yaw and drive encoder zeros
  G <seq>                                          send telemetry now
  M <seq> <n> <dps>                                attachment n (0 or 1): run at dps, 0 = stop (HOLD)
  Y <seq> [n]                                      zero both attachment encoders, or only n (0 or 1)
  P <seq> <n> <position> <dps>                     run attachment n to a logical position (unified
                                                   attachment alignment); 'A <seq> P' when it is there
  B <seq> <run_id> <count>                         reserve compact storage for a recorded route
  Q <seq> <run_id> <index> <opcode> <values...>     append one validated replay command
  R <seq> <run_id>                                 run the completely loaded route

Hub -> laptop
  READY <proto> <watchdog_ms> <max_dps>
  T <seq> <ms> <pos_left> <pos_right> <yaw_raw> <state> <left_dps> <right_dps> <att1> <att2> <yaw_turns>
  A <seq> <cmd>                                    acknowledgement (C, S, Z, Y, P)
  E <text>                                         error / safety event
  RUN <run_id> <phase> <step> <total> <message>     loading/reset/running/returning/finished/stopped/error

yaw_raw is motion_sensor.tilt_angles()[0] in decidegrees, exactly what your
getYaw() reads. getYaw() = yaw_raw / 10 * -1.
pos_left / pos_right are motor.relative_position() of the left/right ports,
normalized by their configured inversion signs. Velocities are logical too.

att1/att2 are motor.relative_position() of the attachment ports, or
NO_MOTOR if nothing is plugged in there.

yaw_turns counts +/-180 degree wraps of yaw_raw, tracked on the hub every
10 ms (reset with the gyro). Continuous yaw_raw = yaw_raw + 3600 * yaw_turns,
so a fast spin between two sparse telemetry reports is never aliased.

Besides the periodic report, the receiver sends a T line immediately whenever
an applied command changes motion (drive speeds, attachment run/stop, stop),
so recordings get a measured boundary at the moment a movement changed.

The hub stops ALL motors (HOLD) if it hears nothing for watchdog_ms.
"""
from __future__ import annotations

from dataclasses import dataclass

PROTOCOL_VERSION = 7  # 7: cooperative replay scheduling; 6: compact storage; 5: persistent runner.

STATE_IDLE = 0
STATE_DRIVING = 1
STATE_WATCHDOG_STOP = 2
STATE_RESETTING = 3
STATE_NAMES = {0: "idle", 1: "driving", 2: "watchdog stop", 3: "resetting gyro"}

DEFAULT_WATCHDOG_MS = 500
DEFAULT_TELEMETRY_MS = 50
HARD_MAX_DPS = 1100   # same as your MAX_DEG; the receiver never exceeds this
HARD_DRIVE_DPS = 1100  # wheels: full speed, bounded by the configured drive limit
NO_MOTOR = -999999


def cmd_config(seq: int, max_dps: int, watchdog_ms: int, telemetry_ms: int) -> str:
    return f"C {seq} {int(max_dps)} {int(watchdog_ms)} {int(telemetry_ms)}\n"


def cmd_drive(seq: int, left: int, right: int, accel: int) -> str:
    return f"D {seq} {int(left)} {int(right)} {int(accel)}\n"


def cmd_stop(seq: int) -> str:
    return f"S {seq}\n"


def cmd_heartbeat(seq: int) -> str:
    return f"H {seq}\n"


def cmd_reset_gyro(seq: int, yaw_raw: int = 0) -> str:
    return f"Z {seq} {int(yaw_raw)}\n"


def cmd_get_telemetry(seq: int) -> str:
    return f"G {seq}\n"


def cmd_attachment(seq: int, index: int, dps: int) -> str:
    return f"M {seq} {int(index)} {int(dps)}\n"


def cmd_align_attachment(seq: int, index: int, position: int, dps: int) -> str:
    if type(index) is not int or index not in (0, 1):
        raise ValueError("attachment index must be 0 or 1")
    return f"P {seq} {index} {int(position)} {max(1, abs(int(dps)))}\n"


def cmd_reset_attachments(seq: int, index: int | None = None) -> str:
    if index is not None and (type(index) is not int or index not in (0, 1)):
        raise ValueError("attachment index must be 0 or 1")
    return f"Y {seq}" + (f" {index}" if index is not None else "") + "\n"


@dataclass
class Telemetry:
    seq: int
    hub_ms: int
    pos_left: int
    pos_right: int
    yaw_raw: int
    state: int
    left_dps: int
    right_dps: int
    att1: int = NO_MOTOR
    att2: int = NO_MOTOR
    yaw_turns: int | None = None

    @property
    def yaw(self) -> float:
        """Same sign and units as your getYaw(): clockwise positive degrees."""
        return self.yaw_raw / 10 * -1

    @property
    def continuous_yaw(self) -> float | None:
        """getYaw() frame without wrapping, when the hub counted wraps (protocol 3)."""
        if self.yaw_turns is None:
            return None
        return (self.yaw_raw + 3600 * self.yaw_turns) / 10 * -1


@dataclass
class Ready:
    proto: int
    watchdog_ms: int
    max_dps: int


@dataclass
class Ack:
    seq: int
    cmd: str


@dataclass
class HubError:
    text: str


@dataclass
class RunState:
    run_id: int
    phase: str
    step: int
    total: int
    message: str = ""


def parse_line(line: str):
    """Parse one hub->laptop line. Returns a dataclass or None if unknown."""
    parts = line.strip().split()
    if not parts:
        return None
    tag = parts[0]
    try:
        if tag == "T" and len(parts) in (9, 11, 12):
            sample = Telemetry(*[int(p) for p in parts[1:]])
            if sample.state not in STATE_NAMES or abs(sample.left_dps) > HARD_MAX_DPS or abs(sample.right_dps) > HARD_MAX_DPS:
                return None
            return sample
        if tag == "READY" and len(parts) == 4:
            return Ready(int(parts[1]), int(parts[2]), int(parts[3]))
        if tag == "A" and len(parts) == 3:
            return Ack(int(parts[1]), parts[2])
        if tag == "E":
            return HubError(" ".join(parts[1:]))
        if tag == "RUN" and len(parts) >= 5 and parts[2] in ("loading", "reset", "running", "returning", "finished", "stopped", "error"):
            return RunState(int(parts[1]), parts[2], int(parts[3]), int(parts[4]), " ".join(parts[5:]))
    except ValueError:
        return None
    return None


class LineBuffer:
    """Joins tunnel payloads into complete lines."""

    def __init__(self, limit: int = 4096):
        self.buf = ""
        self.limit = limit
        self.discarding = False

    def feed(self, data: bytes) -> list[str]:
        lines = []
        for piece in data.decode("utf8", errors="replace").splitlines(keepends=True):
            terminated = piece.endswith("\n")
            if not self.discarding:
                self.buf += piece
                if len(self.buf) > self.limit:
                    self.buf = ""
                    self.discarding = True
            if terminated:
                if not self.discarding and self.buf.strip():
                    lines.append(self.buf.strip())
                self.buf = ""
                self.discarding = False
        return lines
