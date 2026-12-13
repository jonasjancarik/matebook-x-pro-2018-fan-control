#!/usr/bin/env python3
"""Persistent quiet profile, with firmware fallback and systemd watchdog."""
import collections
import json
import os
import signal
import socket
import statistics
import sys
import time
import uuid
from pathlib import Path
import mbxp_fan as fan

UNIT = 'mbxp-fan-quiet'
LIVE = fan.ROOT / 'permanent.json'


BALANCED = os.getenv('MBXP_BALANCED') == '1'
ADAPTIVE = BALANCED or os.getenv('MBXP_ADAPTIVE_POWER') == '1'
ADAPTIVE_TURBO = os.getenv('MBXP_ADAPTIVE_TURBO') == '1'
POWER_STATE = fan.ROOT / 'power.json'
LIMITS = (
    Path('/sys/devices/system/cpu/intel_pstate/no_turbo'),
    Path('/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw'),
    Path('/sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw'),
)


def power_values():
    return [int(path.read_text()) for path in LIMITS]


def apply_power(values):
    # Disable Turbo before tightening caps. Enable it only after both caps stick.
    order = (0, 1, 2) if values[0] else (1, 2, 0)
    for index in order:
        path, value = LIMITS[index], values[index]
        if int(path.read_text()) != value:
            path.write_text(str(value))
            if int(path.read_text()) != value:
                raise RuntimeError('CPU limit did not match the request: ' + str(path))
    if power_values() != values:
        raise RuntimeError('CPU limits did not match the requested settings')


def restore_power():
    if POWER_STATE.exists():
        original = json.loads(POWER_STATE.read_text())
        apply_power(original)
        POWER_STATE.unlink()
        fan.log('power-restored', settings=original)


def power_target(cpu, board):
    low, medium, high = (6, 8, 10) if BALANCED else (5, 6, 8)
    if cpu >= 72 or board >= 61:
        return low
    if cpu >= 66 or board >= 58:
        return medium
    return high


class PowerProfile:
    def __init__(self):
        self.original = power_values()
        temp = POWER_STATE.with_suffix('.new')
        temp.write_text(json.dumps(self.original))
        os.replace(temp, POWER_STATE)
        self.watts = None
        self.cool_since = None
        self.set_limit(6 if BALANCED else 5)

    def set_limit(self, watts):
        no_turbo = self.original[0] if not BALANCED and ADAPTIVE_TURBO and watts == 8 else 1
        values = [no_turbo, min(self.original[1], watts * 1000000),
                  min(self.original[2], (watts + (2 if watts >= 8 else 1)) * 1000000)]
        apply_power(values)
        self.watts = watts
        self.values = values
        self.cool_since = None
        fan.log('power-limits', settings=values)

    def update(self, cpu, board, now):
        requested = power_target(cpu, board)
        if requested < self.watts:
            self.set_limit(requested)
        elif requested > self.watts:
            if self.cool_since is None:
                self.cool_since = now
            elif now - self.cool_since >= 30:
                self.set_limit(min(requested, 6 if self.watts == 5 else self.watts + 2))
        else:
            self.cool_since = None
        if power_values() != self.values:
            raise RuntimeError('CPU limits changed outside the quiet profile')
        return [v / 1000000 for v in self.values[1:]]


def notify(message):
    address = os.environ.get('NOTIFY_SOCKET')
    if not address:
        return
    if address.startswith('@'):
        address = '\0' + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.connect(address)
        sock.sendall(message.encode())


def live(phase, data=None, target=None):
    value = {'phase': phase, 'updated': time.time(), 'target_rpm': target}
    if data:
        value.update(data)
    temp = LIVE.with_suffix('.new')
    temp.write_text(json.dumps(value))
    os.replace(temp, LIVE)


def restore_active(reason='persistent profile stopped'):
    state = fan.load_state()
    if state and state.get('kind') == 'permanent' and not state.get('restored'):
        fan.restore(state['id'], reason)


def target_for(cpu, board):
    if cpu >= 79 or board >= 63:
        return 5000
    if cpu >= (72 if BALANCED else 76) or board >= 61:
        return 4200
    if cpu >= (66 if BALANCED else 72) or board >= 58:
        return 3500
    if BALANCED and cpu < 60:
        return 2700
    return 3000


class TargetDelay:
    """Raise promptly, then ease down after sustained cooling."""
    def __init__(self):
        self.next_drop = None

    def select(self, desired, current, now):
        if desired >= current:
            self.next_drop = None
            return desired
        if self.next_drop is None:
            self.next_drop = now + 20
        if now < self.next_drop:
            return current
        self.next_drop = now + 12
        return max(desired, current - 250)


def curve_target(history, board_history):
    # Keep the long averages as a floor while reacting to recent heat.
    def filtered(samples):
        return max(statistics.mean(samples), statistics.mean(list(samples)[-3:]))
    if board_history[-1] >= 63:
        return 5000
    return target_for(filtered(history), filtered(board_history))


def profile_target(history, board_history):
    target = curve_target(history, board_history)
    if ADAPTIVE and not BALANCED:
        return min(target, 3500)
    return target


@fan.acpi_debugger.persistent()
def run():
    fan.check_machine()
    restore_active('restoration before startup')
    restore_power()
    history = collections.deque(maxlen=30)
    board_history = collections.deque(maxlen=10)
    target_delay = TargetDelay()
    session = None
    target = None
    cool_since = None
    tick = 0
    def interrupted(signum, frame):
        raise InterruptedError('service stopped')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    live('initializing')
    notify('READY=1\nWATCHDOG=1')
    try:
        power = PowerProfile() if ADAPTIVE else None
        while True:
            data = fan.snapshot()
            temps = data['temperatures_c']
            cpu = temps['x86_pkg_temp']
            board = max(value for name, value in temps.items() if name.startswith('SEN') or name == 'pch_skylake')
            history.append(cpu)
            board_history.append(board)
            filtered_cpu = statistics.mean(history)
            filtered_board = statistics.mean(board_history)
            data['averaged_cpu_c'] = filtered_cpu
            data['averaged_board_c'] = filtered_board
            if power:
                data['power_profile'] = 'balanced' if BALANCED else 'adaptive'
                data['package_limits_w'] = power.update(max(cpu, filtered_cpu), board, time.monotonic())
                data['turbo_allowed'] = power.values[0] == 0
            # Check thermal limits before any potentially blocking diagnostic I/O.
            why = None
            if session:
                why = fan.unsafe(data) or speed.check(target, data['rpm'], time.monotonic())
            if tick % 5 == 0 and not why:
                flags = fan.read(0x03e8)
                actual_target = fan.word(0x052c)
                checked = time.time()
            data.update(flags=hex(flags), ec_target_rpm=actual_target, checked_at=checked)
            if session:
                if not why and tick % 5 == 0 and (flags & 3 != 2 or actual_target != target):
                    why = 'firmware changed the control mode or requested speed'
                if why:
                    fan.log('permanent-fallback', reason=why, **data)
                    restore_active('safety fallback: ' + why)
                    flags = fan.read(0x03e8)
                    actual_target = fan.word(0x052c)
                    checked = time.time()
                    data.update(flags=hex(flags), ec_target_rpm=actual_target, checked_at=checked)
                    session = None
                    target = None
                    cool_since = None
                    history.clear()
                    board_history.clear()
                    target_delay = TargetDelay()
                    live('firmware control; waiting for temperatures to fall', data)
                else:
                    desired = profile_target(history, board_history)
                    selected = target_delay.select(desired, target, time.monotonic())
                    if selected != target:
                        flags = fan.set_target(selected)
                        checked = time.time()
                        target = selected
                        state = fan.load_state()
                        state['rpm'] = target
                        fan.save_state(state)
                        fan.log('permanent-target', target_rpm=target, **data)
                    actual_target = target
                    data.update(flags=hex(flags), ec_target_rpm=target, checked_at=checked)
                    live('quiet profile', data, target)
            else:
                # Leave already quieter firmware operation alone. Resume after 30 cool seconds.
                cool = filtered_cpu < 72 and board < 62 and data['rpm'] >= 3000
                if tick % 5 == 0 and flags & 3:
                    raise RuntimeError('Another manual mode took control of the fan.')
                if not cool:
                    cool_since = None
                elif cool_since is None:
                    cool_since = time.monotonic()
                if cool_since is not None and time.monotonic() - cool_since >= 30 and cpu < 75:
                    baseline = fan.read(0x03e8) & ~0x20
                    if baseline != 0x80:
                        raise RuntimeError('Unexpected initial control mode: ' + hex(baseline))
                    session = uuid.uuid4().hex[:12]
                    speed = fan.SpeedCheck()
                    target = max(3000, profile_target(history, board_history))
                    state = {'id': session, 'kind': 'permanent', 'flags': baseline, 'manual_hi': fan.read(0x052e), 'manual_lo': fan.read(0x052f), 'rpm': target, 'unit': UNIT, 'timer': UNIT + '-no-expiry', 'restored': False}
                    fan.save_state(state)
                    flags = fan.set_target(target)
                    checked = time.time()
                    target_delay = TargetDelay()
                    fan.log('permanent-started', target_rpm=target, **data)
                    actual_target = target
                    data.update(flags=hex(flags), ec_target_rpm=target, checked_at=checked)
                    live('quiet profile', data, target)
                else:
                    live('firmware control; waiting for temperatures to fall', data)
            if tick % 15 == 0:
                fan.log('permanent-sample', phase='quiet' if session else 'firmware', target_rpm=target, **data)
            notify('WATCHDOG=1')
            tick += 1
            time.sleep(1)
    except InterruptedError:
        pass
    finally:
        restore_active()
        restore_power()
        live('disabled; firmware control')


if __name__ == '__main__':
    fan.check_machine()
    if sys.argv[1:] == ['--restore']:
        restore_active('restoration after service termination')
        restore_power()
    elif not sys.argv[1:]:
        run()
    else:
        raise SystemExit('Unknown arguments')
