from hub import port
from hub import button
from hub import motion_sensor as gyro
from hub import sound
import motor_pair as drive
import motor
import time
from app import linegraph
import color

# ============================================================
# TUNING NUMBERS: change these, not the functions below
# ============================================================
MAX_DEG = 1100        # top wheel speed in deg/sec (Large motor is a bit lower, check yours)
MAX_DRIVE_PCT = 40    # top drive speed % (from autoTune, see note in chat)
TEST_CM = 40        # length of the drive tests, set to whatever space you have
DEG_PER_CM = 18.95    # 360 / (pi * wheel diameter in cm). Calibrate with testDistance()

KP_DRIVE = 14    # P: steers back in proportion to the error (from autoTune)
KI_DRIVE = 0    # I: fixes a steady pull to one side (from autoTune)
KD_DRIVE = 1    # D: damps zigzag (from autoTune)
I_LIMIT = 150    # most the I part is allowed to add, deg/sec
SLOW_START = 0.7    # gyroDriveSlow: fraction of distance at full speed
SLOW_FACTOR = 0.2    # gyroDriveSlow: speed multiplier for the last part
MIN_SLOW_DEG = 120    # gyroDriveSlow: lowest speed for the slow part so it never stall

KP_TURN = 12    # spin turns (from autoTune)
KP_SINGLE = 10        # one-wheel turns: same idea
MIN_TURN_DEG = 50    # lowest turn speed that still moves (from autoTune)
TURN_TOLERANCE = 1    # stop when within this many degrees

ATT_MAX_DEG = 1000    # attachment speed at 100%, deg/sec (safe for Medium and Large motors)
ATT_TOLERANCE = 3    # attachment move counts as done within this many degrees
ATT_STALL_MS = 250    # no movement for this long = attachment is stuck

right = "right"
left = "left"
yellow = "yellow"
green = "green"

drive.pair(drive.PAIR_1, port.F, port.E)


# ============================================================
# HELPERS
# ============================================================
def getYaw():
    # clockwise = positive (your original sign)
    return gyro.tilt_angles()[0] / 10 * -1


def clamp(value, low, high):
    return max(low, min(high, value))


def limitTurnSpeed(speed, maxDeg):
    # keep speed between MIN_TURN_DEG and maxDeg, but keep its sign
    if abs(speed) > maxDeg:
        speed = maxDeg if speed > 0 else -maxDeg
    if abs(speed) < MIN_TURN_DEG:
        speed = MIN_TURN_DEG if speed > 0 else -MIN_TURN_DEG
    return speed


def resetGyro():
    # let the robot settle before zeroing, a moving reset gives a bad zero
    time.sleep_ms(200)
    gyro.reset_yaw(0)


class HeadingPID:
    # same code autoTune used, so the tuned numbers mean the same thing here
    # P = error now, I = error added up over time, D = how fast the error changes
    def __init__(self, kp, ki, kd, target):
        self.kp = kp
        self.ki = ki
        self.kd = kd
        self.target = target
        self.integral = 0
        self.prev = None
        self.deriv = 0
        self.last = time.ticks_us()

    def update(self, yaw):
        now = time.ticks_us()
        dt = time.ticks_diff(now, self.last) / 1000000
        self.last = now
        if dt <= 0:
            dt = 0.001
        error = self.target - yaw
        if self.ki > 0:
            self.integral += error * dt
            limit = I_LIMIT / self.ki
            self.integral = clamp(self.integral, -limit, limit)
        if self.prev is not None:
            raw = (error - self.prev) / dt
            self.deriv = self.deriv * 0.9 + raw * 0.1# smoothed, gyro steps are noisy
        self.prev = error
        return self.kp * error + self.ki * self.integral + self.kd * self.deriv, error


# ============================================================
# MOVEMENT
# ============================================================
def doubleTurn(heading, direction, speed):
    # direction is kept so your old runs still work, but it is not needed:
    # the sign of the error decides which way to spin, and it reverses on overshoot
    maxDeg = MAX_DEG * speed / 100
    for attempt in range(3):# re-check after stopping, fixes slide past the target
        while True:
            error = heading - getYaw()
            if abs(error) <= TURN_TOLERANCE:
                break
            s = limitTurnSpeed(KP_TURN * error, maxDeg)
            drive.move_tank(drive.PAIR_1, int(s), int(-s))
        drive.stop(drive.PAIR_1, stop=motor.HOLD)
        time.sleep_ms(200)
        if abs(heading - getYaw()) <= TURN_TOLERANCE:
            break


def singleTurn(heading, wheel, speed):
    # green = left wheel moves, yellow = right wheel moves
    maxDeg = MAX_DEG * speed / 100
    for attempt in range(3):
        while True:
            error = heading - getYaw()
            if abs(error) <= TURN_TOLERANCE:
                break
            s = limitTurnSpeed(KP_SINGLE * error, maxDeg)
            if wheel == "green":
                drive.move_tank(drive.PAIR_1, int(s), 0)    # left forward = clockwise
            else:
                drive.move_tank(drive.PAIR_1, 0, int(-s))# right forward = anticlockwise
        drive.stop(drive.PAIR_1, stop=motor.HOLD)
        time.sleep_ms(200)
        if abs(heading - getYaw()) <= TURN_TOLERANCE:
            break


def gyroDrive(distance, speed, target):
    # one loop works for forward, backward, positive and negative targets
    speed = clamp(speed, -MAX_DRIVE_PCT, MAX_DRIVE_PCT)
    calcSpeed = MAX_DEG * speed / 100# was / 50, which doubled every speed
    pid = HeadingPID(KP_DRIVE, KI_DRIVE, KD_DRIVE, target)
    motor.reset_relative_position(port.F, 0)
    while distance * DEG_PER_CM >= abs(motor.relative_position(port.F)):
        corr, error = pid.update(getYaw())
        leftS = clamp(calcSpeed + corr, -MAX_DEG, MAX_DEG)
        rightS = clamp(calcSpeed - corr, -MAX_DEG, MAX_DEG)
        drive.move_tank(drive.PAIR_1, int(leftS), int(rightS), acceleration=1000)
    drive.stop(drive.PAIR_1, stop=motor.HOLD)


def gyroDriveSlow(distance, speed, target):
    speed = clamp(speed, -MAX_DRIVE_PCT, MAX_DRIVE_PCT)
    calcSpeed = MAX_DEG * speed / 100
    slowSpeed = calcSpeed * SLOW_FACTOR
    if abs(slowSpeed) < MIN_SLOW_DEG:
        slowSpeed = MIN_SLOW_DEG if calcSpeed > 0 else -MIN_SLOW_DEG
    pid = HeadingPID(KP_DRIVE, KI_DRIVE, KD_DRIVE, target)
    motor.reset_relative_position(port.F, 0)
    while abs(motor.relative_position(port.F)) <= distance * DEG_PER_CM:
        done = abs(motor.relative_position(port.F)) / (distance * DEG_PER_CM)
        base = calcSpeed if done < SLOW_START else slowSpeed
        corr, error = pid.update(getYaw())
        leftS = clamp(base + corr, -MAX_DEG, MAX_DEG)
        rightS = clamp(base - corr, -MAX_DEG, MAX_DEG)
        drive.move_tank(drive.PAIR_1, int(leftS), int(rightS), acceleration=1000)
    drive.stop(drive.PAIR_1, stop=motor.HOLD)


# ============================================================
# ATTACHMENTS
# Positions are counted from 0 = where the attachment was at the
# last reset (use homeAttachment or resetAttachment at the start of a run)
# ============================================================
_attTarget = {}# last position each attachment was told to go to


def resetAttachment(p):
    # call this when the attachment is in its starting position
    motor.reset_relative_position(p, 0)
    _attTarget[p] = 0


def waitForAttachment(p, target, timeout=3000, quiet=False):
    # waits until the motor reaches target, gets stuck, or runs out of time
    # returns True if it reached the target
    start = time.ticks_ms()
    time.sleep_ms(50)                    # give it a moment to start moving
    last = motor.relative_position(p)
    lastChange = time.ticks_ms()
    while True:
        pos = motor.relative_position(p)
        now = time.ticks_ms()
        if abs(target - pos) <= ATT_TOLERANCE:
            return True
        if pos != last:
            last = pos
            lastChange = now
        elif time.ticks_diff(now, lastChange) > ATT_STALL_MS:
            motor.stop(p, stop=motor.COAST)    # stop pushing against whatever blocks it
            if not quiet:
                print("attachment stuck at", pos, "target was", target)
            return False
        if time.ticks_diff(now, start) > timeout:
            motor.stop(p, stop=motor.COAST)
            print("attachment timed out at", pos, "target was", target)
            return False


def attachmentTo(p, position, speed, wait=True, timeout=3000):
    # move to a position (degrees from 0). speed is 1 to 100 %
    vel = int(clamp(abs(speed), 1, 100) * ATT_MAX_DEG / 100)
    _attTarget[p] = int(position)
    motor.run_to_relative_position(p, int(position), vel)
    if wait:
        return waitForAttachment(p, int(position), timeout)
    return True


def attachmentMove(p, degrees, speed, wait=True, timeout=3000):
    # move this many degrees from the last target (+ or -)
    # counting from the last target stops small errors from adding up
    target = _attTarget.get(p, motor.relative_position(p)) + int(degrees)
    return attachmentTo(p, target, speed, wait, timeout)


def homeAttachment(p, speed, timeout=3000):
    # runs gently until it hits its end stop, then calls that position 0
    # speed sign picks the direction, keep it low (about 20 to 30)
    vel = int(clamp(speed, -100, 100) * ATT_MAX_DEG / 100)
    motor.run(p, vel)
    waitForAttachment(p, 999999 if vel > 0 else -999999, timeout, quiet=True)
    motor.stop(p, stop=motor.COAST)
    time.sleep_ms(100)
    resetAttachment(p)


# ============================================================
# TEST RUNS: use these to tune, write results in a table
# ============================================================
def testDistance():
    # measure how far it really went, then:
    # new DEG_PER_CM = DEG_PER_CM * TEST_CM / measured_cm
    resetGyro()
    gyroDrive(TEST_CM, 50, 0)


def testStraight():
    # drives at your top speed holding 0, prints 20 readings after the drive
    # numbers stay close to 0 = good
    # numbers swing + and - = zigzag, lower KD_DRIVE or KP_DRIVE
    # numbers stay on one side = steady pull, try KI_DRIVE = 1 or 2
    target = 0
    resetGyro()
    motor.reset_relative_position(port.F, 0)
    calcSpeed = MAX_DEG * MAX_DRIVE_PCT / 100
    pid = HeadingPID(KP_DRIVE, KI_DRIVE, KD_DRIVE, target)
    # save exactly 20 readings, one every 1/20 of the distance
    # list is made once at a fixed size and stores whole numbers,
    # so the hub never runs out of memory
    total = TEST_CM * DEG_PER_CM
    step = total / 20
    samples = [0] * 20
    n = 0
    nextAt = step
    pos = 0
    while pos <= total:
        pos = abs(motor.relative_position(port.F))
        corr, error = pid.update(getYaw())
        drive.move_tank(drive.PAIR_1, int(clamp(calcSpeed + corr, -MAX_DEG, MAX_DEG)),
                        int(clamp(calcSpeed - corr, -MAX_DEG, MAX_DEG)), acceleration=1000)
        if pos >= nextAt and n < 20:
            samples[n] = gyro.tilt_angles()[0] * -1# tenths of a degree
            n += 1
            nextAt += step
    drive.stop(drive.PAIR_1, stop=motor.HOLD)
    print([s / 10 for s in samples[:n]])


def testWheels():
    # LIFT THE ROBOT so the wheels spin in the air
    # both numbers should be close, a much lower one = friction on that side
    # measures degrees turned in exactly 1 second, so the result is real deg/sec
    drive.move_tank(drive.PAIR_1, 1100, 1100)
    time.sleep_ms(700)                    # let both wheels reach full speed
    l0 = motor.relative_position(port.F)
    r0 = motor.relative_position(port.E)
    time.sleep_ms(1000)
    left = abs(motor.relative_position(port.F) - l0)
    right = abs(motor.relative_position(port.E) - r0)
    drive.stop(drive.PAIR_1, stop=motor.HOLD)
    print("left", left, "deg/sright", right, "deg/s")
    if left > 0:
        print("right is", round(right * 100 / left), "% of left")


def testAttachment():
    # watch which way + moves your attachment, then use these numbers in your runs
    resetAttachment(port.C)
    attachmentMove(port.C, 90, 50)
    print("C at", motor.relative_position(port.C))
    time.sleep_ms(500)
    attachmentTo(port.C, 0, 50)
    print("C back at", motor.relative_position(port.C))


def testTurns():
    # check the console: every number should be within TURN_TOLERANCE
    resetGyro()
    for h in [90, 0, -90, 0, 45, 0]:
        doubleTurn(h, right, 50)
        time.sleep_ms(300)
        print("target", h, "got", getYaw())


# ============================================================
# MISSION RUNS (unchanged, speeds above MAX_DRIVE_PCT are capped)
# ============================================================
def run1():
    resetGyro()
    gyroDrive(60, 100, 0)
    gyroDrive(45, -100, 0)


def run2():
    resetGyro()
    gyroDrive(95, 80, 0)
    doubleTurn(-30, left, 40)
    doubleTurn(-90, left, 65)
    doubleTurn(0, right, 50)
    gyroDrive(95, -80, 0)


def run3():
    resetGyro()
    gyroDrive(82, 80, 5)
    doubleTurn(-45, left, 25)
    motor.run_to_absolute_position(port.C, 30, 100)
def run4():
    resetGyro()
    gyroDrive(80, 100, 0)
    attachmentTo(port.C, 198, 100)
    gyroDrive(10, 80, 0)
    attachmentTo(port.C, 100, 80)
    gyroDrive(80, -100,0)
def run5():
    resetGyro()
    gyroDrive(70, -80, 23)
    doubleTurn(0, left, 70)
    gyroDrive(30, -100,0)
    gyroDrive(20, 50, 0)
    gyroDrive(30, -100, 0)
def test():
    homeAttachment(port.C, 60)
    attachmentTo(port.C, 126, 100)


# Swap this line for testDistance() / testStraight() / testTurns() while tuning
run5()