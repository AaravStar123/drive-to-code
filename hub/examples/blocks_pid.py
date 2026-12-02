# Python / SPIKE App 3; blocks_pid.py; paste into Drive Recorder > Robot setup.
from hub import port, motion_sensor as gyro
import motor
import motor_pair as drive
import time

# Source wiring: B is the measured/left wheel, A is the right wheel.
# Change the desired wiring in Robot setup if your robot is wired differently.
LEFT_MOTOR = port.B
RIGHT_MOTOR = port.A
ATT1_PORT = port.C
ATT2_PORT = port.D
drive.pair(drive.PAIR_1, LEFT_MOTOR, RIGHT_MOTOR)

# All tuning values are literals so Inspect source can extract them.
MAX_DEG = 1100
MAX_DRIVE_PCT = 40
DEG_PER_CM = 18.95          # Starting calibration, not measurable from the screenshot.
KP_DRIVE = 2.0             # Forward: percentage-point correction per heading degree.
KP_REVERSE = 0.7           # Reverse: same units as KP_DRIVE.
KI_DRIVE = 0.0
KD_DRIVE = 0.0
I_LIMIT_PCT = 20
KP_TURN = 8                # Turn gain in motor deg/s per heading degree.
MIN_TURN_DEG = 40
TURN_TOLERANCE = 1.0
ACCEL = 800
LOOP_MS = 10
SETTLE_MS = 100
STALL_MS = 800
MAX_DRIVE_MS = 60000
MAX_TURN_MS = 30000
STOP_EARLY_DEG = 0         # Your blocks used 50; zero preserves requested travel.
SLOW_START = 0.7
SLOW_FACTOR = 0.4
ATT_MAX_DEG = 1000
ATT_KP = 4
ATT_MIN_DEG = 30
ATT_TOLERANCE = 3
right = "right"
left = "left"


def clamp(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def wrap180(angle):
    return (angle + 180) % 360 - 180


def getYaw():
    # SPIKE raw yaw is decidegrees; this interface is clockwise-positive degrees.
    return -gyro.tilt_angles()[0] / 10


def resetGyro():
    drive.stop(drive.PAIR_1, stop=motor.HOLD)
    time.sleep_ms(200)
    gyro.reset_yaw(0)
    time.sleep_ms(50)


class HeadingPID:
    # The app's generated arc helper also uses this interface.
    def __init__(self, kp, ki, kd, target):
        self.kp, self.ki, self.kd, self.target = kp, ki, kd, target
        self.integral = 0
        self.previous = None
        self.last = time.ticks_ms()

    def update(self, yaw):
        now = time.ticks_ms()
        dt = max(0.001, time.ticks_diff(now, self.last) / 1000)
        self.last = now
        error = wrap180(self.target - yaw)
        derivative = 0 if self.previous is None else wrap180(error - self.previous) / dt
        self.previous = error
        if self.ki:
            limit = I_LIMIT_PCT / abs(self.ki)
            self.integral = clamp(self.integral + error * dt, -limit, limit)
        correction_pct = self.kp * error + self.ki * self.integral + self.kd * derivative
        return correction_pct * MAX_DEG / 100, error


class MotionWatch:
    def __init__(self, value, timeout, epsilon=0.5):
        self.started = time.ticks_ms()
        self.changed = self.started
        self.value, self.timeout, self.epsilon = value, timeout, epsilon

    def check(self, value):
        now = time.ticks_ms()
        if abs(value - self.value) >= self.epsilon:
            self.changed, self.value = now, value
        if time.ticks_diff(now, self.started) > self.timeout:
            raise RuntimeError("Movement timed out")
        if time.ticks_diff(now, self.changed) > STALL_MS:
            raise RuntimeError("Motor or gyro stopped making progress")


def _drive_degrees(distance, speed, target, slow):
    total = max(0, abs(distance) - STOP_EARLY_DEG)
    if total == 0:
        drive.stop(drive.PAIR_1, stop=motor.HOLD)
        return
    speed = clamp(speed, -MAX_DRIVE_PCT, MAX_DRIVE_PCT)
    if speed == 0:
        raise ValueError("A nonzero distance needs a nonzero speed")
    sign = 1 if speed > 0 else -1
    magnitude = abs(speed)
    initial = motor.relative_position(LEFT_MOTOR)
    watch = MotionWatch(0, MAX_DRIVE_MS)
    pid = HeadingPID(KP_DRIVE if speed > 0 else KP_REVERSE, KI_DRIVE, KD_DRIVE, target)
    limit = MAX_DEG * MAX_DRIVE_PCT / 100
    try:
        while True:
            done = abs(motor.relative_position(LEFT_MOTOR) - initial)
            if done >= total:
                break
            watch.check(done)
            pct = magnitude
            if slow and done >= total * SLOW_START:
                pct = min(magnitude, max(1, magnitude * SLOW_FACTOR))
            base = sign * MAX_DEG * pct / 100
            correction, error = pid.update(getYaw())
            correction = clamp(correction, -abs(base) * 0.8, abs(base) * 0.8)
            drive.move_tank(drive.PAIR_1,
                            int(clamp(base + correction, -limit, limit)),
                            int(clamp(base - correction, -limit, limit)),
                            acceleration=ACCEL)
            time.sleep_ms(LOOP_MS)
    finally:
        drive.stop(drive.PAIR_1, stop=motor.HOLD)
    time.sleep_ms(SETTLE_MS)


def gyroDrive(distance, speed, target=0):
    # distance is MOTOR DEGREES. Negative speed selects your reverse gain.
    _drive_degrees(distance, speed, target, False)


def gyroDriveSlow(distance, speed, target=0):
    _drive_degrees(distance, speed, target, True)


def Forward(degree, speed, heading=None):
    gyroDrive(degree, abs(speed), getYaw() if heading is None else heading)


def Backward(degree, speed, heading=None):
    gyroDrive(degree, -abs(speed), getYaw() if heading is None else heading)


def doubleTurn(heading, direction, speed):
    maximum = MAX_DEG * clamp(abs(speed), 0, MAX_DRIVE_PCT) / 100
    if maximum == 0:
        raise ValueError("A turn needs a nonzero speed")
    watch = MotionWatch(getYaw(), MAX_TURN_MS, 0.2)
    try:
        for attempt in range(3):
            while True:
                yaw = getYaw()
                error = wrap180(heading - yaw)
                if abs(error) <= TURN_TOLERANCE:
                    break
                if abs(error) == 180:
                    error = 180 if direction == right else -180
                watch.check(yaw)
                velocity = min(maximum, max(min(MIN_TURN_DEG, maximum), abs(error) * KP_TURN))
                velocity = velocity if error > 0 else -velocity
                drive.move_tank(drive.PAIR_1, int(velocity), int(-velocity), acceleration=ACCEL)
                time.sleep_ms(LOOP_MS)
            drive.stop(drive.PAIR_1, stop=motor.HOLD)
            time.sleep_ms(SETTLE_MS)
            if abs(wrap180(heading - getYaw())) <= TURN_TOLERANCE:
                return
        raise RuntimeError("Turn did not settle at the requested heading")
    finally:
        drive.stop(drive.PAIR_1, stop=motor.HOLD)


def resetAttachment(p):
    motor.stop(p, stop=motor.HOLD)
    motor.reset_relative_position(p, 0)


def attachmentTo(p, position, speed, timeout=10000):
    maximum = ATT_MAX_DEG * clamp(abs(speed), 0, 100) / 100
    if maximum == 0 or timeout <= 0:
        raise ValueError("Attachment speed and timeout must be positive")
    watch = MotionWatch(motor.relative_position(p), timeout)
    try:
        while True:
            current = motor.relative_position(p)
            error = position - current
            if abs(error) <= ATT_TOLERANCE:
                return True
            watch.check(current)
            velocity = min(maximum, max(min(ATT_MIN_DEG, maximum), abs(error) * ATT_KP))
            motor.run(p, int(velocity if error > 0 else -velocity))
            time.sleep_ms(LOOP_MS)
    finally:
        motor.stop(p, stop=motor.HOLD)


# No mission starts here. The app appends and runs your recorded route on export.
