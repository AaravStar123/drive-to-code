# FLL Drive Recorder - hub receiver for LEGO SPIKE Prime (SPIKE App 3 / HubOS 3)
#
# Runs ON THE HUB. Receives drive commands from the laptop app and reports
# encoder + gyro telemetry. Uses only SPIKE App 3 Python modules.
#
# IMPORTANT: hub.config['module_tunnel'] is NOT documented by LEGO. It is the
# hub side of LEGO's documented TunnelMessage (0x32) and is used the same way
# by several community projects on stock HubOS 3. A firmware update could
# change it. If it disappears, this program prints an error and stops.
#
# Safety: the motors stop (HOLD) if no command or heartbeat arrives within
# WATCHDOG_MS. Press the hub's center button to end this program at any time.
#
# Protocol: see hub/protocol.py. Keep the two files in step.

import hub
import motor
import motor_pair
import runloop
import time
from hub import port, motion_sensor

PROTO = 4
LEFT = port.F    # @left_port  (left drive motor, set from Robot setup)
RIGHT = port.E   # @right_port (right drive motor)
ATT = [port.C, port.D]   # @att_ports (attachment 1, attachment 2)
LEFT_SIGN = 1    # @left_sign
RIGHT_SIGN = 1   # @right_sign
ATT_SIGN = [1, 1]   # @att_signs
HARD_MAX_DPS = 1100
HARD_DRIVE_DPS = 1100   # wheels support 100 % speed within the configured limit
NO_MOTOR = -999999

cfg = {'max_dps': 440, 'watchdog_ms': 500, 'telemetry_ms': 50}
st = {'last': time.ticks_ms(), 'lv': 0, 'rv': 0, 'mode': 0, 'seq': 0,
      'acc': 800, 'epoch': 0, 'fault': False, 'reset': None,
      'yaw_prev': None, 'turns': 0, 'tel_now': False, 'err_at': None,
      'goto': None}   # goto: [seq, attachment, logical target, deadline ms] (P command)
inbox = []
att_v = [0, 0]
att_pending = [False, False]
partial = ''
discard_partial = False

try:
    tunnel = hub.config['module_tunnel']
except Exception as e:
    tunnel = None
    print('FLL receiver: module_tunnel not available on this firmware:', e)


def send(text):
    if tunnel is None:
        return
    try:
        tunnel.send((text + '\n').encode())
    except Exception:
        pass


def on_message(data):
    global partial, discard_partial
    try:
        if not isinstance(data, str):
            data = bytes(data).decode()
        for ch in data:
            if ch != '\n':
                if not discard_partial:
                    partial += ch
                    if len(partial) > 256:
                        partial = ''
                        discard_partial = True
                continue
            line, partial = partial.strip(), ''
            if discard_partial:
                discard_partial = False
                st['fault'] = True
                continue
            if not line:
                continue
            # A valid stop is a queue barrier, including during gyro settling.
            fields = line.split()
            if len(fields) == 2 and fields[0] == 'S':
                try:
                    int(fields[1])
                except ValueError:
                    pass
                else:
                    st['epoch'] += 1
                    inbox[:] = [entry for entry in inbox if entry[0].split()[0] == 'S']
            inbox.append((line, time.ticks_ms(), st['epoch']))
            if len(inbox) > 30:
                # Never retain motion while throwing away its preceding stop.
                stops = [entry for entry in inbox if entry[0].split()[0] == 'S']
                st['epoch'] += 1
                inbox[:] = stops[-30:] or [('S 0', time.ticks_ms(), st['epoch'])]
                st['fault'] = True
                send('E overflow')
    except Exception:
        pass


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def stop_attachment(i):
    if st['goto'] is not None and st['goto'][1] == i:
        st['goto'] = None
    try:
        motor.stop(ATT[i], stop=motor.HOLD)
        att_v[i] = 0
        att_pending[i] = False
        return True
    except Exception:
        # An absent optional attachment is fine; a previously running one is not.
        return att_v[i] == 0 and not att_pending[i] and att_pos(i) == NO_MOTOR


def stop_drive():
    ok = True
    try:
        motor_pair.stop(motor_pair.PAIR_1, stop=motor.HOLD)
    except Exception:
        for p in (LEFT, RIGHT):
            try:
                motor.stop(p, stop=motor.HOLD)
            except Exception:
                ok = False
    if ok:
        st['lv'] = 0
        st['rv'] = 0
    return ok


def stop_motors():
    # Evaluate every stop even if another port fails; retry faulted stops in main.
    drive_ok = stop_drive()
    att0_ok = stop_attachment(0)
    att1_ok = stop_attachment(1)
    # Retire motion received before/during this stop, even on a failed stop or
    # cancelled reset. Dispatch after recovery must require a fresh command.
    st['epoch'] += 1
    st['mode'] = 0
    st['reset'] = None
    st['fault'] = not (drive_ok and att0_ok and att1_ok)
    return not st['fault']


def att_pos(i):
    try:
        return motor.relative_position(ATT[i]) * ATT_SIGN[i]
    except Exception:
        return NO_MOTOR


def moving():
    return st['fault'] or st['lv'] != 0 or st['rv'] != 0 or att_v[0] != 0 or att_v[1] != 0


def track_yaw():
    # Count +/-180 wraps every loop (10 ms), so a fast spin between two
    # telemetry reports can never alias: continuous = yaw_raw + 3600 * turns.
    raw = motion_sensor.tilt_angles()[0]
    prev = st['yaw_prev']
    if prev is not None:
        if raw - prev > 1800:
            st['turns'] -= 1
        elif raw - prev < -1800:
            st['turns'] += 1
    st['yaw_prev'] = raw
    return raw


def telemetry():
    st['tel_now'] = False
    send('T %d %d %d %d %d %d %d %d %d %d %d' % (
        st['seq'], time.ticks_ms(),
        motor.relative_position(LEFT) * LEFT_SIGN, motor.relative_position(RIGHT) * RIGHT_SIGN,
        track_yaw(), st['mode'], st['lv'], st['rv'],
        att_pos(0), att_pos(1), st['turns']))


def apply_drive(lv, rv, acc):
    if lv == 0 and rv == 0:
        was_moving = st['lv'] != 0 or st['rv'] != 0
        if not stop_drive():
            raise OSError('drive stop failed')
        st['mode'] = 0
        if was_moving:
            st['tel_now'] = True
    elif (lv, rv, acc, st['mode']) != (st['lv'], st['rv'], st['acc'], 1):
        changed = (lv, rv) != (st['lv'], st['rv'])
        motor_pair.move_tank(motor_pair.PAIR_1, lv * LEFT_SIGN, rv * RIGHT_SIGN, acceleration=acc)
        st['lv'], st['rv'], st['acc'], st['mode'] = lv, rv, acc, 1
        if changed:
            st['tel_now'] = True   # measured boundary at the moment motion changed


async def handle(line, received=None, epoch=None):
    p = line.split()
    c = p[0]
    sizes = {'D': 5, 'S': 2, 'H': 2, 'G': 2, 'Z': 3, 'M': 4, 'Y': 2, 'C': 5, 'P': 5}
    if c not in sizes:
        send('E unknown %s' % c)
        return
    if len(p) != sizes[c] and not (c == 'Y' and len(p) == 3):
        raise ValueError('invalid command length')
    values = [int(value) for value in p[1:]]
    seq = values[0]
    if c in ('M', 'P') and values[1] not in (0, 1):
        raise ValueError('invalid attachment index')
    if c == 'Y' and len(values) == 2 and values[1] not in (0, 1):
        raise ValueError('invalid attachment index')
    now = time.ticks_ms()
    received = now if received is None else received
    if c != 'S' and time.ticks_diff(now, received) > cfg['watchdog_ms']:
        send('E stale')
        return
    if c in ('D', 'M', 'P') and (st['reset'] is not None or st['fault'] or
                            (epoch is not None and epoch != st['epoch'])):
        send('E motion blocked')
        return
    st['seq'] = seq
    st['last'] = received
    if c == 'D':
        m = cfg['max_dps']
        apply_drive(clamp(values[1], -m, m), clamp(values[2], -m, m), clamp(values[3], 1, 10000))
    elif c == 'S':
        if not stop_motors():
            raise OSError('motor stop failed')
        send('A %d S' % seq)
        st['tel_now'] = True
    elif c == 'H':
        pass
    elif c == 'G':
        telemetry()
    elif c == 'Z':
        if not stop_motors():
            raise OSError('motor stop failed')
        st['mode'] = 3
        st['reset'] = [seq, time.ticks_add(now, 200), values[1], 0]
    elif c == 'M':
        i = values[1]
        v = clamp(values[2], -HARD_MAX_DPS, HARD_MAX_DPS)
        if st['goto'] is not None and st['goto'][1] == i:
            st['goto'] = None   # manual control replaces an alignment
        if v == 0:
            was_moving = att_v[i] != 0
            if not stop_attachment(i):
                raise OSError('attachment stop failed')
            if was_moving:
                st['tel_now'] = True
        elif v != att_v[i]:
            # Preserve the previous stop obligation when an update fails.
            att_pending[i] = True
            motor.run(ATT[i], v * ATT_SIGN[i])
            att_v[i] = v
            att_pending[i] = False
            st['tel_now'] = True
    elif c == 'P':
        # Unified attachment motor: run attachment i to a logical position.
        i, target = values[1], values[2]
        v = clamp(abs(values[3]), 1, HARD_MAX_DPS)
        here = att_pos(i)
        if here == NO_MOTOR:
            send('E no attachment %d' % (i + 1))
            return
        att_pending[i] = True
        motor.run_to_relative_position(ATT[i], target * ATT_SIGN[i], v)
        att_v[i] = v
        att_pending[i] = False
        st['goto'] = [seq, i, target, time.ticks_add(now, abs(target - here) * 2000 // v + 2000)]
        st['tel_now'] = True
    elif c == 'Y':
        ok = True
        for i in ([values[1]] if len(values) == 2 else (0, 1)):
            if not stop_attachment(i):
                ok = False
            if att_pos(i) == NO_MOTOR:
                continue
            try:
                motor.reset_relative_position(ATT[i], 0)
                if att_pos(i) != 0:
                    ok = False
            except Exception:
                ok = False
        if not ok:
            raise OSError('attachment reset failed')
        telemetry()
        send('A %d Y' % seq)
    elif c == 'C':
        maximum = clamp(values[1], 0, HARD_DRIVE_DPS)
        if abs(st['lv']) > maximum or abs(st['rv']) > maximum:
            apply_drive(clamp(st['lv'], -maximum, maximum), clamp(st['rv'], -maximum, maximum), st['acc'])
        cfg['max_dps'] = maximum
        cfg['watchdog_ms'] = clamp(values[2], 150, 2000)
        cfg['telemetry_ms'] = clamp(values[3], 20, 500)
        send('A %d C' % seq)


async def main():
    try:
        motor_pair.pair(motor_pair.PAIR_1, LEFT, RIGHT)
        stop_motors()
        if tunnel is None:
            return
        tunnel.callback(on_message)
        try:
            hub.light_matrix.show_image(hub.light_matrix.IMAGE_ARROW_N)
        except Exception:
            pass
        send('READY %d %d %d' % (PROTO, cfg['watchdog_ms'], cfg['max_dps']))
        next_tel = time.ticks_ms()
        while True:
            try:
                now = time.ticks_ms()
                if st['fault']:
                    stop_motors()
                if moving() and time.ticks_diff(now, st['last']) > cfg['watchdog_ms']:
                    stop_motors()
                    st['mode'] = 2
                    send('E watchdog')
                # Every handler is nonblocking, so drain a bounded batch: a
                # burst (drive + attachment + heartbeat) applies in one tick.
                handled = 0
                while inbox and handled < 8:
                    handled += 1
                    try:
                        await handle(*inbox.pop(0))
                    except Exception as e:
                        # Every rejected command is reported, and fails closed.
                        stop_motors()
                        send('E bad %s' % e)
                goto = st['goto']
                if goto is not None:
                    if abs(att_pos(goto[1]) - goto[2]) <= 2:
                        if not stop_attachment(goto[1]):
                            raise OSError('attachment stop failed')
                        send('A %d P' % goto[0])
                        st['tel_now'] = True
                    elif time.ticks_diff(now, goto[3]) >= 0:
                        stop_attachment(goto[1])
                        send('E align timeout')
                        st['tel_now'] = True
                reset = st['reset']
                if reset is not None and time.ticks_diff(now, reset[1]) >= 0:
                    if reset[3] == 0:
                        motion_sensor.reset_yaw(reset[2])
                        st['turns'], st['yaw_prev'] = 0, None
                        reset[1], reset[3] = time.ticks_add(now, 50), 1
                    else:
                        # Settling-time motion stays blocked even if a backlog
                        # delays dispatch until after the reset acknowledgement.
                        st['epoch'] += 1
                        st['reset'], st['mode'] = None, 0
                        send('A %d Z' % reset[0])
                        telemetry()
                if time.ticks_diff(now, next_tel) >= 0:
                    # Schedule first: a failing sensor read must not retry (and
                    # flood the radio) every loop.
                    next_tel = time.ticks_add(now, cfg['telemetry_ms'])
                    telemetry()
                elif st['tel_now']:
                    telemetry()
                else:
                    track_yaw()
            except Exception as e:
                stop_motors()
                # Report a persistent fault at most every 500 ms.
                if st['err_at'] is None or time.ticks_diff(time.ticks_ms(), st['err_at']) >= 500:
                    st['err_at'] = time.ticks_ms()
                    send('E bad %s' % e)
            await runloop.sleep_ms(10)
    finally:
        stop_motors()


runloop.run(main())
