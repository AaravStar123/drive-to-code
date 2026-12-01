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

PROTO = 1
LEFT = port.F    # @left_port  (left drive motor, same as your PID file)
RIGHT = port.E   # @right_port (right drive motor)
ATT = [port.C, port.D]   # @att_ports (attachment 1, attachment 2)
HARD_MAX_DPS = 1100
NO_MOTOR = -999999

cfg = {'max_dps': 440, 'watchdog_ms': 500, 'telemetry_ms': 50}
st = {'last': time.ticks_ms(), 'lv': 0, 'rv': 0, 'mode': 0, 'seq': 0}
inbox = []
att_v = [0, 0]

motor_pair.pair(motor_pair.PAIR_1, LEFT, RIGHT)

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
    try:
        if not isinstance(data, str):
            data = bytes(data).decode()
        for line in data.split('\n'):
            line = line.strip()
            if line:
                inbox.append(line)
        if len(inbox) > 30:
            del inbox[:-30]
    except Exception:
        pass


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def stop_attachment(i):
    if att_v[i] != 0:
        att_v[i] = 0
        try:
            motor.stop(ATT[i], stop=motor.HOLD)
        except Exception:
            pass


def stop_drive():
    motor_pair.stop(motor_pair.PAIR_1, stop=motor.HOLD)
    st['lv'] = 0
    st['rv'] = 0


def stop_motors():
    stop_drive()
    stop_attachment(0)
    stop_attachment(1)


def att_pos(i):
    try:
        return motor.relative_position(ATT[i])
    except Exception:
        return NO_MOTOR


def moving():
    return st['mode'] == 1 or att_v[0] != 0 or att_v[1] != 0


def telemetry():
    send('T %d %d %d %d %d %d %d %d %d %d' % (
        st['seq'], time.ticks_ms(),
        motor.relative_position(LEFT), motor.relative_position(RIGHT),
        motion_sensor.tilt_angles()[0], st['mode'], st['lv'], st['rv'],
        att_pos(0), att_pos(1)))


async def handle(line):
    p = line.split()
    c = p[0]
    seq = int(p[1]) if len(p) > 1 else 0
    st['seq'] = seq
    st['last'] = time.ticks_ms()
    if c == 'D' and len(p) >= 5:
        m = cfg['max_dps']
        lv = clamp(int(p[2]), -m, m)
        rv = clamp(int(p[3]), -m, m)
        acc = clamp(int(p[4]), 1, 10000)
        if lv == 0 and rv == 0:
            if st['lv'] != 0 or st['rv'] != 0:
                stop_drive()
            st['mode'] = 0
        elif lv != st['lv'] or rv != st['rv'] or st['mode'] != 1:
            motor_pair.move_tank(motor_pair.PAIR_1, lv, rv, acceleration=acc)
            st['lv'] = lv
            st['rv'] = rv
            st['mode'] = 1
    elif c == 'S':
        stop_motors()
        st['mode'] = 0
        send('A %d S' % seq)
    elif c == 'H':
        pass
    elif c == 'G':
        telemetry()
    elif c == 'Z':
        stop_motors()
        st['mode'] = 3
        await runloop.sleep_ms(200)   # let the robot settle, same as resetGyro()
        motion_sensor.reset_yaw(int(p[2]) if len(p) > 2 else 0)
        await runloop.sleep_ms(50)
        st['mode'] = 0
        st['last'] = time.ticks_ms()
        send('A %d Z' % seq)
        telemetry()
    elif c == 'M' and len(p) >= 4:
        i = clamp(int(p[2]), 0, 1)
        v = clamp(int(p[3]), -HARD_MAX_DPS, HARD_MAX_DPS)
        if v == 0:
            stop_attachment(i)
        elif v != att_v[i]:
            try:
                motor.run(ATT[i], v)
                att_v[i] = v
            except Exception as e:
                att_v[i] = 0
                send('E nomotor %d %s' % (i, e))
    elif c == 'Y':
        for i in (0, 1):
            stop_attachment(i)
            try:
                motor.reset_relative_position(ATT[i], 0)
            except Exception:
                pass
        send('A %d Y' % seq)
    elif c == 'C' and len(p) >= 5:
        cfg['max_dps'] = clamp(int(p[2]), 0, HARD_MAX_DPS)
        cfg['watchdog_ms'] = clamp(int(p[3]), 150, 2000)
        cfg['telemetry_ms'] = clamp(int(p[4]), 20, 500)
        send('A %d C' % seq)
    else:
        send('E unknown %s' % c)


async def main():
    if tunnel is None:
        return
    tunnel.callback(on_message)
    stop_motors()
    try:
        hub.light_matrix.show_image(hub.light_matrix.IMAGE_ARROW_N)
    except Exception:
        pass
    send('READY %d %d %d' % (PROTO, cfg['watchdog_ms'], cfg['max_dps']))
    next_tel = time.ticks_ms()
    while True:
        while inbox:
            try:
                await handle(inbox.pop(0))
            except Exception as e:
                stop_motors()
                send('E bad %s' % e)
        now = time.ticks_ms()
        if moving() and time.ticks_diff(now, st['last']) > cfg['watchdog_ms']:
            stop_motors()
            st['mode'] = 2
            send('E watchdog')
        if time.ticks_diff(now, next_tel) >= 0:
            telemetry()
            next_tel = time.ticks_add(now, cfg['telemetry_ms'])
        await runloop.sleep_ms(10)


runloop.run(main())
