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
import gc
import struct
from hub import port, motion_sensor

PROTO = 7
RUNTIME_EMBEDDED = False  # @runtime_embedded (app upload embeds the shared motion engine)
LEFT = port.F    # @left_port  (left drive motor, set from Robot setup)
RIGHT = port.E   # @right_port (right drive motor)
ATT = [port.C, port.D]   # @att_ports (attachment 1, attachment 2)
LEFT_SIGN = 1    # @left_sign
RIGHT_SIGN = 1   # @right_sign
ATT_SIGN = [1, 1]   # @att_signs
HARD_MAX_DPS = 1100
HARD_DRIVE_DPS = 1100   # wheels support 100 % speed within the configured limit
NO_MOTOR = -999999

REPLAY_SIZES = (6, 1, 7, 5, 4, 6, 4, 2, 7)


class ReplayBuffer:
    # 25 bytes/command instead of one heap tuple plus list slot per sample.
    # Small preallocated pages avoid large contiguous allocations as a list grows.
    # Float32 preserves every integer in the protocol's +/-10,000,000 range.
    ROW_BYTES = 25
    PAGE_ROWS = 32

    def __init__(self, capacity):
        self.capacity = capacity
        self.count = 0
        self.pages = []
        for first in range(0, capacity, self.PAGE_ROWS):
            self.pages.append(bytearray(min(self.PAGE_ROWS, capacity - first) * self.ROW_BYTES))

    def __len__(self):
        return self.count

    def opcode(self, index):
        if not 0 <= index < self.count:
            raise IndexError('replay sample index')
        page, row = divmod(index, self.PAGE_ROWS)
        return self.pages[page][row * self.ROW_BYTES]

    def append(self, step):
        if self.count >= self.capacity:
            raise ValueError('route buffer full')
        page, row = divmod(self.count, self.PAGE_ROWS)
        values = tuple(step[1:]) + (0,) * (7 - len(step))
        struct.pack_into('<B6f', self.pages[page], row * self.ROW_BYTES, int(step[0]), *values)
        self.count += 1

    def __getitem__(self, index):
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError('replay sample index')
        page, row = divmod(index, self.PAGE_ROWS)
        values = struct.unpack_from('<B6f', self.pages[page], row * self.ROW_BYTES)
        # Restore integer API parameters (ports, millisecond sleeps, timeouts).
        return tuple(int(v) if v == int(v) else v for v in values[:REPLAY_SIZES[values[0]]])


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
replay = {'id': 0, 'commands': None, 'total': 0, 'step': 0, 'loading': False,
          'active': False, 'executing': False, 'epoch': 0, 'reason': '', 'trace_time': -1}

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


def stop_motors(run_phase='stopped'):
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
    if replay['active'] or replay['loading']:
        replay['active'] = replay['loading'] = False
        replay['reason'] = replay['reason'] or 'stopped'
        if not replay['executing']:
            replay['commands'] = None
            run_status(run_phase, replay['reason'])
    return not st['fault']


def memory_fault():
    # Free the route before allocating an error message; retain the live receiver.
    replay['commands'] = None
    gc.collect()
    replay['reason'] = 'Not enough hub memory for this route; split it into shorter runs'
    stop_motors(run_phase='error')
    send('E ' + replay['reason'])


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
        if changed and not replay['active']:
            st['tel_now'] = True   # measured boundary at the moment motion changed


async def handle(line, received=None, epoch=None):
    p = line.split()
    c = p[0]
    if c in ('B', 'Q', 'R'):
        handle_route(p, received, epoch)
        return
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
                            replay['active'] or replay['loading'] or replay['executing'] or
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
        error = target - here
        command = min(v, max(12, abs(error) * 8)) * (1 if error > 0 else -1)
        motor.run(ATT[i], int(command * ATT_SIGN[i]))
        att_v[i] = command
        att_pending[i] = False
        st['goto'] = [seq, i, target, time.ticks_add(now, abs(target - here) * 6000 // v + 2000), v, None]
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
        if RUNTIME_EMBEDDED:
            setup_drive_pair()
        else:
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
                if (moving() or replay['active'] or replay['loading']) and time.ticks_diff(now, st['last']) > cfg['watchdog_ms']:
                    replay['reason'] = 'watchdog'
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
                    except MemoryError:
                        memory_fault()
                    except Exception as e:
                        # Every rejected command is reported, and fails closed.
                        stop_motors()
                        send('E bad %s' % e)
                goto = st['goto']
                if goto is not None:
                    error = goto[2] - att_pos(goto[1])
                    if abs(error) <= 2:
                        motor.stop(ATT[goto[1]], stop=motor.HOLD)
                        att_v[goto[1]] = 0
                        if goto[5] is None:
                            goto[5] = now
                        if time.ticks_diff(now, goto[5]) >= 80 and abs(motor.velocity(ATT[goto[1]])) < 5:
                            st['goto'] = None
                            send('A %d P' % goto[0])
                            st['tel_now'] = True
                    else:
                        goto[5] = None
                        command = min(goto[4], max(12, abs(error) * 8)) * (1 if error > 0 else -1)
                        motor.run(ATT[goto[1]], int(command * ATT_SIGN[goto[1]]))
                        att_v[goto[1]] = command
                    if st['goto'] is not None and time.ticks_diff(now, goto[3]) >= 0:
                        stop_attachment(goto[1])
                        send('E align timeout')
                        st['tel_now'] = True
                reset = st['reset']
                if reset is not None and time.ticks_diff(now, reset[1]) >= 0:
                    if reset[3] == 0:
                        motion_sensor.reset_yaw(reset[2])
                        motor.reset_relative_position(LEFT, 0)
                        motor.reset_relative_position(RIGHT, 0)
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


def run_status(phase, message=''):
    message = str(message).replace('\n', ' ').replace('\r', ' ')[:160]
    send('RUN %d %s %d %d %s' % (replay['id'], phase, replay['step'], replay['total'], message))


def validate_step(step):
    op = step[0]
    if op not in range(len(REPLAY_SIZES)) or len(step) != REPLAY_SIZES[int(op)] or any(v != v or abs(v) > 10000000 for v in step):
        raise ValueError('invalid route step')
    if op == 0 and not (1 <= step[1] <= 200 and 100 <= step[2] <= 1100 and 1 <= step[3] <= 100 and 100 <= step[4] <= 10000 and 100 <= step[5] <= 1100):
        raise ValueError('invalid route configuration')
    if op == 2 and not (step[1] in (0, 1) and step[2] in (1, 2) and 0 <= step[3] <= 359 and 1 <= step[4] <= 1100 and 250 <= step[5] <= 60000 and step[6] in (0, 1)):
        raise ValueError('invalid attachment startup')
    if op == 3 and not (0 <= step[1] <= 100000 and abs(step[2]) <= 100 and step[4] in (0, 1)):
        raise ValueError('invalid drive')
    if op == 4 and not 0 <= step[3] <= 100:
        raise ValueError('invalid turn')
    if op == 5 and not (0 <= step[1] <= 100000 and 0 <= step[2] <= 100000 and abs(step[3]) <= 100):
        raise ValueError('invalid arc')
    if op == 6 and not (step[1] in (0, 1, 2) and abs(step[2]) <= 1000000 and 0 < step[3] <= 100):
        raise ValueError('invalid attachment')
    if op == 7 and not 0 <= step[1] <= 2000:
        raise ValueError('invalid pause')
    if op == 8 and not (0 <= step[1] <= 600000 and all(abs(v) <= 1000000 for v in (step[2], step[3], step[5], step[6]))):
        raise ValueError('invalid replay sample')


def handle_route(parts, received, epoch):
    if not RUNTIME_EMBEDDED:
        raise ValueError('upload the receiver using the app to enable replay')
    now = time.ticks_ms()
    if received is not None and time.ticks_diff(now, received) > cfg['watchdog_ms']:
        raise ValueError('stale route command')
    if epoch is not None and epoch != st['epoch']:
        raise ValueError('route cancelled by STOP')
    command, seq, run_id = parts[0], int(parts[1]), int(parts[2])
    if command == 'B':
        if len(parts) != 4 or replay['executing'] or st['fault'] or st['reset'] is not None:
            raise ValueError('receiver is busy')
        count = int(parts[3])
        if not 1 <= run_id <= 1000000000 or not 1 <= count <= 4096:
            raise ValueError('route buffer limit')
        if not stop_motors():
            raise OSError('STOP failed')
        replay.update({'id': run_id, 'commands': None, 'total': count, 'step': 0,
                       'loading': True, 'reason': '', 'trace_time': -1})
        gc.collect()
        replay['commands'] = ReplayBuffer(count)
        run_status('loading')
    elif run_id != replay['id'] or not replay['loading']:
        raise ValueError('unexpected run id')
    elif command == 'Q':
        index = int(parts[3])
        if index != len(replay['commands']) or index >= replay['total']:
            raise ValueError('route chunk out of order')
        values = tuple(float(v) if any(c in v for c in '.eE') else int(v) for v in parts[4:])
        validate_step(values)
        if values[0] == 8 and values[1] <= replay['trace_time']:
            raise ValueError('unordered replay samples')
        replay['commands'].append(values)
        if values[0] == 8:
            replay['trace_time'] = values[1]
        if len(replay['commands']) % ReplayBuffer.PAGE_ROWS == 0:
            gc.collect()
    elif command == 'R':
        if len(parts) != 3 or len(replay['commands']) != replay['total']:
            raise ValueError('incomplete route')
        if replay['commands'][0][0] != 0:
            raise ValueError('route configuration missing')
        gc.collect()
        replay['loading'] = False
        replay['active'] = True
        replay['epoch'] = st['epoch']
    st['seq'], st['last'] = seq, now
    send('A %d %s' % (seq, command))


def motion_guard():
    if not replay['active'] or replay['epoch'] != st['epoch']:
        raise RuntimeError(replay['reason'] or 'replay cancelled by STOP')
    if st['fault']:
        raise RuntimeError('replay motor stop not confirmed')
    age = time.ticks_diff(time.ticks_ms(), st['last'])
    if age > cfg['watchdog_ms']:
        replay['reason'] = 'heartbeat timeout (%d ms; limit %d ms)' % (age, cfg['watchdog_ms'])
        raise RuntimeError(replay['reason'])


def motion_attachment(p, velocity):
    if p in ATT:
        i = ATT.index(p)
        att_v[i] = velocity * ATT_SIGN[i]


def tank(left, right):
    motion_guard()
    peak = max(abs(left), abs(right), cfg['max_dps'])
    factor = cfg['max_dps'] / peak if peak else 0
    apply_drive(int(left * factor), int(right * factor), ACCEL)


def stop_wheels():
    if not stop_drive():
        raise OSError('drive stop failed')
    st['mode'] = 0


async def route_service():
    global DEG_PER_CM, MAX_DEG, MAX_DRIVE_PCT, ACCEL, ATT_MAX_DEG
    while True:
        if not replay['active']:
            await runloop.sleep_ms(10)
            continue
        replay['executing'] = True
        phase, failure = 'finished', ''
        try:
            capture_attachments()
            steps = replay['commands']
            index = 0
            while index < len(steps):
                motion_guard()
                step = steps[index]
                op = step[0]
                replay['step'] = index + 1
                run_status('running')
                ok = True
                if op == 0:
                    DEG_PER_CM, MAX_DEG, MAX_DRIVE_PCT, ACCEL, ATT_MAX_DEG = step[1:]
                elif op == 1:
                    await reset_gyro()
                    st['turns'], st['yaw_prev'] = 0, None
                    run_status('reset')
                    telemetry()
                elif op == 2:
                    await attachment_startup(ATT[int(step[1])], 'zero' if step[2] == 1 else 'absolute', step[3], step[4], step[5], bool(step[6]))
                elif op == 3:
                    ok = await drive(step[1], step[2], step[3], bool(step[4]))
                elif op == 4:
                    ok = await turn(step[1], step[2], step[3])
                elif op == 5:
                    ok = await arc(step[1], step[2], step[3], step[4], step[5])
                elif op == 6:
                    i = int(step[1])
                    ok = await attachments_together(step[2], step[3]) if i == 2 else await attachment(ATT[i], ATT_SIGN[i], step[2], step[3])
                elif op == 7:
                    await motion_sleep(step[1])
                elif op == 8:
                    end = index + 1
                    scanned, scan_at = 0, time.ticks_ms()
                    # Read only opcodes, not seven decoded values per sample.
                    # Yield during long traces so main can service STOP/heartbeats.
                    while end < len(steps) and steps.opcode(end) == 8:
                        end += 1
                        scanned += 1
                        if scanned >= 8 or time.ticks_diff(time.ticks_ms(), scan_at) >= 5:
                            await motion_sleep(1)
                            scanned, scan_at = 0, time.ticks_ms()
                    motion_guard()
                    ok = await replay_trace(steps, offset=1, start=index, end=end)
                    index = end - 1
                if ok is False:
                    raise RuntimeError('movement did not reach its target')
                index += 1
                # Some helpers (configuration, empty moves) complete synchronously.
                await motion_sleep(1)
            run_status('returning')
            await return_attachments()
        except Exception as exc:
            phase = 'stopped' if not replay['active'] or replay['epoch'] != st['epoch'] else 'error'
            failure = replay['reason'] or str(exc)
        finally:
            drive_ok = stop_drive()
            att0_ok, att1_ok = stop_attachment(0), stop_attachment(1)
            st['fault'] = not (drive_ok and att0_ok and att1_ok)
            replay['active'] = replay['executing'] = replay['loading'] = False
            replay['commands'] = None
            steps = None
            gc.collect()
            st['mode'] = 0
            if st['fault']:
                phase, failure = 'error', 'motor stop not confirmed'
            run_status(phase, failure)
            st['tel_now'] = True


runloop.run(main(), route_service())
