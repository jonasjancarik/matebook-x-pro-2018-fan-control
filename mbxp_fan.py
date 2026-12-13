#!/usr/bin/env python3
"""Fan control for MACH-WX9 BIOS 1.37; no external Python dependencies."""
import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
import acpi_debugger

ROOT = Path('/run/mbxp-fan')
STATE = ROOT / 'session.json'
SCRIPT = Path(__file__).resolve()
ACPI = r'\_SB.PCI0.LPCB.EC0.'
RPM_PATH = Path('/sys/bus/acpi/devices/INT3404:00/fan_speed_rpm')
CPU_LIMIT = 80
BOARD_LIMIT = 65
HARDWARE_APPROVAL = Path('/etc/mbxp-fan/untested-hardware.json')


def log(event, **details):
    print(json.dumps({'event': event, **details}, ensure_ascii=False), flush=True)


def command(argv, **kwargs):
    return subprocess.run(argv, check=True, **kwargs)


def check_hardware(model, bios, allow_untested=False):
    if (model, bios) == ('MACH-WX9', '1.37'):
        return
    expected = {'model': model, 'bios': bios}
    try:
        approved = json.loads(HARDWARE_APPROVAL.read_text()) == expected
    except (OSError, ValueError):
        approved = False
    if not (allow_untested or approved):
        raise RuntimeError(
            f'Untested hardware: {model}, BIOS {bios}. '
            'After checking EC compatibility, install with --allow-untested-hardware to opt in.')
    print(
        f'Warning: {model}, BIOS {bios} has not been validated. '
        'EC addresses and cooling behavior may differ.', file=sys.stderr)


def check_machine():
    if os.geteuid() != 0:
        raise RuntimeError('Run with sudo: ACPI access requires administrator privileges.')
    model = Path('/sys/class/dmi/id/product_name').read_text().strip()
    bios = Path('/sys/class/dmi/id/bios_version').read_text().strip()
    check_hardware(model, bios)
    ROOT.mkdir(mode=0o700, exist_ok=True)


def acpi(method, *args):
    with (ROOT / 'acpi.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        text = 'evaluate ' + ACPI + method + ''.join(' 0x%X' % n for n in args)
        try:
            output = acpi_debugger.evaluate(text, read_only=method == 'RRAM')
        except acpi_debugger.DebuggerError as exc:
            raise RuntimeError('ACPI command failed: ' + method + ': ' + str(exc)) from exc
        match = re.search(r'\[Integer\]\s*=\s*([0-9A-Fa-f]+)', output)
        if not match:
            raise RuntimeError('ACPI command returned no integer: ' + method + ': ' + output[-300:])
        value = int(match.group(1), 16)
        if value == 0xffffffffffffffff:
            raise RuntimeError('EC did not respond: ' + method)
        return value


def read(address):
    return acpi('RRAM', address)


def write(address, value):
    if acpi('WRAM', address, value) != 1:
        raise RuntimeError('EC rejected a write at ' + hex(address))


def word(address):
    return read(address) * 256 + read(address + 1)


def temperatures():
    values = {}
    for zone in Path('/sys/class/thermal').glob('thermal_zone*'):
        try:
            values[(zone / 'type').read_text().strip()] = int((zone / 'temp').read_text()) / 1000
        except (ValueError, OSError):
            pass
    if not all(name in values for name in ['x86_pkg_temp', 'pch_skylake']):
        raise RuntimeError('CPU or chipset temperature is unavailable.')
    for name, value in values.items():
        if (name.startswith('SEN') or name in ('x86_pkg_temp', 'pch_skylake')) and not 0 <= value <= 110:
            raise RuntimeError('Invalid temperature reading: ' + name)
    return values


def snapshot():
    return {'rpm': int(RPM_PATH.read_text()), 'temperatures_c': temperatures()}


def unsafe(data, starting=False):
    temps = data['temperatures_c']
    if temps['x86_pkg_temp'] >= (75 if starting else CPU_LIMIT):
        return 'CPU temperature is too high'
    for name, value in temps.items():
        if (name.startswith('SEN') or name == 'pch_skylake') and value >= (60 if starting else BOARD_LIMIT):
            return 'Temperature is too high: ' + name
    if data['rpm'] < (2800 if starting else 2400):
        return 'Fan speed is too low'
    return None


class SpeedCheck:
    """Allow spin-up, then require the tachometer to follow the request."""
    def __init__(self):
        self.target = None
        self.misses = 0

    def check(self, target, rpm, now):
        if target != self.target:
            self.target = target
            self.ready = now + 8
            self.misses = 0
        if now < self.ready or abs(rpm - target) <= 400:
            self.misses = 0
        else:
            self.misses += 1
        if self.misses >= 3:
            return f'Measured speed {rpm} RPM did not follow {target} RPM'


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else None


def save_state(state):
    temp = ROOT / 'session.new'
    temp.write_text(json.dumps(state))
    os.replace(temp, STATE)


def set_target(target):
    flags = read(0x03e8)
    if flags & 0x03 not in (0, 2):
        raise RuntimeError('Another manual mode is already controlling the fan.')
    write(0x052e, target >> 8)
    write(0x052f, target & 255)
    write(0x03e8, (flags & ~0x13) | 0x22)
    time.sleep(0.25)
    flags = read(0x03e8)
    if flags & 0x03 != 2 or word(0x052c) != target:
        raise RuntimeError('Firmware did not confirm the requested fan speed.')
    return flags


def restore(session, reason='restoration'):
    # Serialize duplicate restoration from finally, ExecStopPost and timer.
    with (ROOT / 'restore.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load_state()
        if not state or state['id'] != session or state.get('restored'):
            return
        write(0x03e8, state['flags'] | 0x20)
        write(0x052e, state['manual_hi'])
        write(0x052f, state['manual_lo'])
        for _ in range(10):
            time.sleep(0.2)
            flags = read(0x03e8)
            if flags & 0x23 == 0 and flags & 0x80 == state['flags'] & 0x80:
                break
        else:
            raise RuntimeError('Could not confirm that firmware fan control was restored.')
        state.update(restored=True, reason=reason, finished=time.time())
        save_state(state)
        details = {}
        try:
            details = {'target_rpm': word(0x052c), 'firmware_target_rpm': word(0x0fc6), **snapshot()}
        except Exception as exc:
            log('restore-telemetry-unavailable', error=str(exc))
        log('automatic-restored', reason=reason, flags=flags, **details)
        if state.get('kind') != 'permanent':
            subprocess.run(['systemctl', 'stop', state['timer'] + '.timer'], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_session(session):
    state = load_state()
    if not state or state['id'] != session or state.get('restored'):
        raise RuntimeError('The fan session is not ready.')
    reason = 'time limit reached'
    def interrupted(signum, frame):
        raise InterruptedError('service stopped')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        data = snapshot()
        why = unsafe(data, starting=True)
        if why:
            raise RuntimeError(why)
        current_flags = read(0x03e8)
        if current_flags & ~0x20 != state['flags']:
            raise RuntimeError('Control mode changed after preflight: ' + hex(current_flags))
        set_target(state['rpm'])
        log('manual-started', target_rpm=state['rpm'], minutes=state['minutes'], **data)
        tick = 0
        speed = SpeedCheck()
        while time.time() < state['deadline']:
            data = snapshot()
            why = unsafe(data) or speed.check(state['rpm'], data['rpm'], time.monotonic())
            if why:
                reason = 'safety fallback: ' + why
                log('safety-fallback', reason=reason, **data)
                break
            if tick % 5 == 0:
                if read(0x03e8) & 0x03 != 2 or word(0x052c) != state['rpm']:
                    raise RuntimeError('Firmware changed the control mode; restoring firmware control.')
                log('manual-sample', **data)
            tick += 1
            time.sleep(1)
    except (Exception, KeyboardInterrupt) as exc:
        reason = str(exc)
        log('manual-ended', reason=reason)
    finally:
        restore(session, reason)


def manual(args):
    if subprocess.run(['systemctl', 'is-active', '--quiet', PROFILE]).returncode == 0:
        raise RuntimeError('Adaptive mode is running. Run sudo mbxp-fan factory first.')
    if not 3000 <= args.rpm <= 6000 or not 1 <= args.minutes <= 120:
        raise RuntimeError('Allowed range: 3000-6000 RPM, 1-120 minutes.')
    with (ROOT / 'launch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = load_state()
        if previous and not previous.get('restored'):
            raise RuntimeError('A fan session is running or awaiting restoration. Run sudo mbxp-fan factory first.')
        flags = read(0x03e8) & ~0x20
        if flags != 0x80:
            raise RuntimeError('Unexpected initial control mode; no writes will be performed.')
        data = snapshot()
        why = unsafe(data, starting=True)
        if why:
            raise RuntimeError(why + '; leaving firmware control active.')
        if args.dry_run:
            log('dry-run-passed', target_rpm=args.rpm, minutes=args.minutes, **data)
            return
        session = uuid.uuid4().hex[:12]
        state = {'id': session, 'flags': flags, 'manual_hi': read(0x052e), 'manual_lo': read(0x052f), 'rpm': args.rpm, 'minutes': args.minutes, 'deadline': time.time() + args.minutes * 60, 'unit': 'mbxp-fan-manual-' + session, 'timer': 'mbxp-fan-rollback-' + session, 'restored': False}
        save_state(state)
        try:
            command(['systemd-run', '--quiet', '--collect', '--unit=' + state['timer'], '--on-active=%ds' % (args.minutes * 60 + 15), '--timer-property=AccuracySec=1s', '/usr/bin/python3', str(SCRIPT), '_restore', '--session', session])
            command(['systemd-run', '--quiet', '--collect', '--unit=' + state['unit'], '--property=RuntimeMaxSec=%ds' % (args.minutes * 60 + 10), '--property=ExecStopPost=/usr/bin/python3 %s _restore --session %s' % (SCRIPT, session), '/usr/bin/python3', str(SCRIPT), '_run', '--session', session])
        except Exception:
            restore(session, 'service startup failed')
            raise
        print('Manual mode started at %d RPM for up to %d minutes. Thermal protection may restore firmware control earlier.' % (args.rpm, args.minutes))


RESUME = ROOT / 'resume-profile'
PROFILE = 'mbxp-fan-quiet.service'
NO_POWER_LIMIT = Path('/etc/mbxp-fan/no-power-limit')


def prepare_sleep():
    RESUME.unlink(missing_ok=True)
    if subprocess.run(['systemctl', 'is-active', '--quiet', PROFILE]).returncode == 0:
        command(['systemctl', 'stop', PROFILE])
        RESUME.touch()
    state = load_state()
    if state and not state.get('restored'):
        command(['systemctl', 'stop', state['unit']])
        restore(state['id'], 'system sleep')


def resume():
    if RESUME.exists():
        RESUME.unlink()
        command(['systemctl', '--no-block', 'start', PROFILE])


def stop_control():
    RESUME.unlink(missing_ok=True)
    if Path('/etc/systemd/system/mbxp-fan-quiet.service').exists():
        command(['systemctl', 'disable', '--now', PROFILE], stdout=subprocess.DEVNULL)
    state = load_state()
    if state and not state.get('restored'):
        subprocess.run(['systemctl', 'stop', state['unit']], check=False)
        restore(state['id'], 'firmware control requested by the user')


def adaptive(no_power_limit):
    active = subprocess.run(['systemctl', 'is-active', '--quiet', PROFILE]).returncode == 0
    changed = NO_POWER_LIMIT.exists() != no_power_limit
    if not active:
        stop_control()
    if changed:
        if no_power_limit:
            NO_POWER_LIMIT.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            NO_POWER_LIMIT.touch()
        else:
            NO_POWER_LIMIT.unlink()
    if active and changed:
        # Stop restores the saved CPU settings before the new profile starts.
        command(['systemctl', 'restart', PROFILE])
    command(['systemctl', 'enable', '--now', PROFILE])
    status()


def status():
    profile = ROOT / 'permanent.json'
    if subprocess.run(['systemctl', 'is-active', '--quiet', PROFILE]).returncode == 0:
        data = json.loads(profile.read_text()) if profile.exists() else {}
        age = time.time() - data.get('checked_at', 0)
        fresh = 0 <= age < 15 and 'flags' in data
        value = {'mode': 'adaptive', 'phase': data.get('phase') if fresh else 'waiting for fresh controller data',
                 'flags': data.get('flags') if fresh else None,
                 'target_rpm': data.get('ec_target_rpm') if fresh else None,
                 'service': 'mbxp-fan-quiet', 'adaptive_profile': data, **snapshot()}
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return
    flags = read(0x03e8)
    state = load_state()
    owned = bool(state and not state.get('restored'))
    mode = 'factory' if flags & 3 == 0 else 'another manual mode'
    if owned and flags & 3 == 2:
        mode = 'adaptive' if state.get('kind') == 'permanent' else 'manual'
    value = {'mode': mode, 'flags': hex(flags), 'target_rpm': word(0x052c), **snapshot()}
    if owned:
        value['service'] = state['unit']
        if state.get('kind') != 'permanent':
            value['remaining_seconds'] = max(0, round(state['deadline'] - time.time()))
    if state and not owned:
        value['last_end_reason'] = state.get('reason')
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='Fan control for the MateBook X Pro.')
    sub = parser.add_subparsers(dest='action', required=True, metavar='COMMAND')
    sub.add_parser('_sleep')
    sub.add_parser('_resume')
    sub.add_parser('status', help='Show the current mode, fan speed and temperatures')
    sub.add_parser('factory', help='Restore firmware control and disable adaptive startup')
    sub.add_parser('auto')  # Keep older recovery commands working.
    sub.add_parser('logs', help='Show recent controller events')
    a = sub.add_parser('adaptive', help='Follow the temperature curve now and at boot',
                       description='Adjust the fan and CPU limits now and at boot.')
    a.add_argument('--no-power-limit', action='store_true',
                   help='Adjust the fan only, leaving CPU power limits and Turbo unchanged')
    q = sub.add_parser('manual', help='Request a fixed fan speed for a limited time')
    q.add_argument('--rpm', type=int, default=3000, help='3000–6000 RPM (default 3000)')
    q.add_argument('--minutes', type=int, default=15, help='1–120 minutes (default 15)')
    q.add_argument('--dry-run', action='store_true', help='Check settings without writing to the EC')
    for action in ['_run', '_restore']:
        p = sub.add_parser(action)
        p.add_argument('--session', required=True)
    args = parser.parse_args()
    check_machine()
    if args.action == '_sleep': prepare_sleep()
    elif args.action == '_resume': resume()
    elif args.action == 'manual': manual(args)
    elif args.action in ('factory', 'auto'):
        stop_control()
        status()
    elif args.action == 'adaptive': adaptive(args.no_power_limit)
    elif args.action == 'status': status()
    elif args.action == 'logs':
        state = load_state()
        if subprocess.run(['systemctl', 'is-active', '--quiet', PROFILE]).returncode == 0:
            command(['journalctl', '-u', PROFILE, '-n', '50', '--no-pager', '-o', 'cat'])
        elif state:
            command(['journalctl', '-u', state['unit'], '-n', '50', '--no-pager', '-o', 'cat'])
        else:
            print('No fan session has been started yet.')
    elif args.action == '_run': run_session(args.session)
    elif args.action == '_restore': restore(args.session, 'backup restoration or service termination')


if __name__ == '__main__':
    try: main()
    except Exception as exc:
        print('Error: ' + str(exc), file=sys.stderr)
        sys.exit(1)
