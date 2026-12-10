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
    if cpu >= 76 or board >= 62:
        return 5000
    if cpu >= 71 or board >= 59:
        return 4200
    if cpu >= 64 or board >= 56:
        return 3500
    return 3000


def run():
    fan.check_machine()
    restore_active('restoration before startup')
    history = collections.deque(maxlen=8)
    session = None
    target = None
    last_change = 0
    cool_since = None
    tick = 0
    def interrupted(signum, frame):
        raise InterruptedError('service stopped')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    notify('READY=1\nWATCHDOG=1')
    try:
        while True:
            data = fan.snapshot()
            temps = data['temperatures_c']
            cpu = temps['x86_pkg_temp']
            board = max(value for name, value in temps.items() if name.startswith('SEN') or name == 'pch_skylake')
            history.append(cpu)
            filtered_cpu = statistics.mean(history)
            flags = fan.read(0x03e8) if tick % 5 == 0 else None
            if session:
                why = fan.unsafe(data)
                if flags is not None and (flags & 3 != 2 or fan.word(0x052c) != target):
                    why = 'firmware changed the control mode or requested speed'
                if why:
                    fan.log('permanent-fallback', reason=why, **data)
                    restore_active('safety fallback: ' + why)
                    session = None
                    target = None
                    cool_since = None
                    history.clear()
                    live('firmware control; waiting for temperatures to fall', data)
                else:
                    desired = target_for(filtered_cpu, board)
                    # Increase promptly; allow at least 20 seconds before a decrease.
                    if desired > target or (desired < target and time.monotonic() - last_change >= 20):
                        fan.set_target(desired)
                        target = desired
                        last_change = time.monotonic()
                        state = fan.load_state()
                        state['rpm'] = target
                        fan.save_state(state)
                        fan.log('permanent-target', target_rpm=target, **data)
                    live('quiet profile', data, target)
            else:
                # Leave already quieter firmware operation alone. Resume after 30 cool seconds.
                cool = filtered_cpu < 70 and board < 60 and data['rpm'] >= 3000
                if flags is not None and flags & 3:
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
                    target = target_for(filtered_cpu, board)
                    state = {'id': session, 'kind': 'permanent', 'flags': baseline, 'manual_hi': fan.read(0x052e), 'manual_lo': fan.read(0x052f), 'rpm': target, 'unit': UNIT, 'timer': UNIT + '-no-expiry', 'restored': False}
                    fan.save_state(state)
                    fan.set_target(target)
                    last_change = time.monotonic()
                    fan.log('permanent-started', target_rpm=target, **data)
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
        live('disabled; firmware control')


if __name__ == '__main__':
    fan.check_machine()
    if sys.argv[1:] == ['--restore']:
        restore_active('restoration after service termination')
    elif not sys.argv[1:]:
        run()
    else:
        raise SystemExit('Unknown arguments')
