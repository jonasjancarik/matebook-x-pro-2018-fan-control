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

ROOT = Path('/run/mbxp-fan')
STATE = ROOT / 'session.json'
SCRIPT = Path(__file__).resolve()
ACPI = r'\_SB.PCI0.LPCB.EC0.'
RPM_PATH = Path('/sys/bus/acpi/devices/INT3404:00/fan_speed_rpm')
CPU_LIMIT = 80
BOARD_LIMIT = 65


def log(event, **details):
    print(json.dumps({'event': event, **details}, ensure_ascii=False), flush=True)


def command(argv, **kwargs):
    return subprocess.run(argv, check=True, **kwargs)


def check_machine():
    if os.geteuid() != 0:
        raise RuntimeError('Spusťte přes sudo: přístup k ACPI vyžaduje správce.')
    model = Path('/sys/class/dmi/id/product_name').read_text().strip()
    bios = Path('/sys/class/dmi/id/bios_version').read_text().strip()
    if (model, bios) != ('MACH-WX9', '1.37'):
        raise RuntimeError('Ovládání je ověřené pouze pro MACH-WX9 s BIOSem 1.37.')
    ROOT.mkdir(mode=0o700, exist_ok=True)


def acpi(method, *args):
    with (ROOT / 'acpi.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        text = 'evaluate ' + ACPI + method + ''.join(' 0x%X' % n for n in args)
        for attempt in range(4):
            p = subprocess.run(['/usr/bin/timeout', '4', '/usr/bin/acpidbg', '-b', text], capture_output=True, text=True, timeout=6)
            if 'Device or resource busy' in p.stderr and attempt < 3:
                time.sleep(0.1 * (attempt + 1))
                continue
            break
        match = re.search(r'\[Integer\]\s*=\s*([0-9A-Fa-f]+)', p.stdout)
        if p.returncode or not match:
            detail = (p.stderr or p.stdout).strip()[-300:]
            raise RuntimeError('ACPI příkaz selhal: ' + method + ': ' + detail)
        value = int(match.group(1), 16)
        if value == 0xffffffffffffffff:
            raise RuntimeError('EC neodpověděl: ' + method)
        return value


def read(address):
    return acpi('RRAM', address)


def write(address, value):
    if acpi('WRAM', address, value) != 1:
        raise RuntimeError('EC odmítl zápis na ' + hex(address))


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
        raise RuntimeError('Chybí teplotní údaj CPU nebo čipové sady.')
    for name, value in values.items():
        if (name.startswith('SEN') or name in ('x86_pkg_temp', 'pch_skylake')) and not 0 <= value <= 110:
            raise RuntimeError('Neplatný teplotní údaj: ' + name)
    return values


def snapshot():
    return {'rpm': int(RPM_PATH.read_text()), 'temperatures_c': temperatures()}


def unsafe(data, starting=False):
    temps = data['temperatures_c']
    if temps['x86_pkg_temp'] >= (75 if starting else CPU_LIMIT):
        return 'CPU je příliš horké'
    for name, value in temps.items():
        if (name.startswith('SEN') or name == 'pch_skylake') and value >= (60 if starting else BOARD_LIMIT):
            return 'Vysoká teplota: ' + name
    if data['rpm'] < (2800 if starting else 2400):
        return 'Otáčky ventilátoru jsou příliš nízké'
    return None


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else None


def save_state(state):
    temp = ROOT / 'session.new'
    temp.write_text(json.dumps(state))
    os.replace(temp, STATE)


def set_target(target):
    flags = read(0x03e8)
    if flags & 0x03 not in (0, 2):
        raise RuntimeError('Ventilátor už ovládá jiný ruční režim.')
    write(0x052e, target >> 8)
    write(0x052f, target & 255)
    write(0x03e8, (flags & ~0x13) | 0x22)
    time.sleep(0.25)
    if read(0x03e8) & 0x03 != 2 or word(0x052c) != target:
        raise RuntimeError('Firmware nepotvrdil požadované otáčky.')


def restore(session, reason='obnovení'):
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
            raise RuntimeError('Návrat firmwarové automatiky se nepotvrdil.')
        state.update(restored=True, reason=reason, finished=time.time())
        save_state(state)
        log('automatic-restored', reason=reason, flags=flags, target_rpm=word(0x052c), firmware_target_rpm=word(0x0fc6), **snapshot())
        subprocess.run(['systemctl', 'stop', state['timer'] + '.timer'], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_session(session):
    state = load_state()
    if not state or state['id'] != session or state.get('restored'):
        raise RuntimeError('Relace není připravená.')
    reason = 'vypršel čas'
    def interrupted(signum, frame):
        raise InterruptedError('služba byla zastavena')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    try:
        data = snapshot()
        why = unsafe(data, starting=True)
        if why:
            raise RuntimeError(why)
        current_flags = read(0x03e8)
        if current_flags & ~0x20 != state['flags']:
            raise RuntimeError('Řídicí režim se od přípravy změnil: ' + hex(current_flags))
        set_target(state['rpm'])
        log('quiet-started', target_rpm=state['rpm'], minutes=state['minutes'], **data)
        tick = 0
        while time.time() < state['deadline']:
            data = snapshot()
            why = unsafe(data)
            if why:
                reason = 'teplotní ochrana: ' + why
                log('safety-fallback', reason=reason, **data)
                break
            if tick % 5 == 0:
                if read(0x03e8) & 0x03 != 2 or word(0x052c) != state['rpm']:
                    raise RuntimeError('Firmware změnil režim; vracím automatiku.')
                log('quiet-sample', **data)
            tick += 1
            time.sleep(1)
    except (Exception, KeyboardInterrupt) as exc:
        reason = str(exc)
        log('quiet-ended', reason=reason)
    finally:
        restore(session, reason)


def quiet(args):
    if subprocess.run(['systemctl', 'is-active', '--quiet', 'mbxp-fan-quiet.service']).returncode == 0:
        raise RuntimeError('Běží trvalý profil. Nejdřív jej vypněte pomocí auto.')
    if not 3000 <= args.rpm <= 6000 or not 1 <= args.minutes <= 120:
        raise RuntimeError('Povolený rozsah: 3000–6000 ot./min, 1–120 minut.')
    with (ROOT / 'launch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = load_state()
        if previous and not previous.get('restored'):
            raise RuntimeError('Tichý režim už běží nebo čeká na obnovu. Použijte auto.')
        flags = read(0x03e8) & ~0x20
        if flags != 0x80:
            raise RuntimeError('Neočekávaný výchozí režim; žádný zápis se neprovede.')
        data = snapshot()
        why = unsafe(data, starting=True)
        if why:
            raise RuntimeError(why + '; ponechávám automatiku.')
        if args.dry_run:
            log('dry-run-passed', target_rpm=args.rpm, minutes=args.minutes, **data)
            return
        session = uuid.uuid4().hex[:12]
        state = {'id': session, 'flags': flags, 'manual_hi': read(0x052e), 'manual_lo': read(0x052f), 'rpm': args.rpm, 'minutes': args.minutes, 'deadline': time.time() + args.minutes * 60, 'unit': 'mbxp-fan-quiet-' + session, 'timer': 'mbxp-fan-rollback-' + session, 'restored': False}
        save_state(state)
        try:
            command(['systemd-run', '--quiet', '--collect', '--unit=' + state['timer'], '--on-active=%ds' % (args.minutes * 60 + 15), '--timer-property=AccuracySec=1s', '/usr/bin/python3', str(SCRIPT), '_restore', '--session', session])
            command(['systemd-run', '--quiet', '--collect', '--unit=' + state['unit'], '--property=RuntimeMaxSec=%ds' % (args.minutes * 60 + 10), '--property=ExecStopPost=/usr/bin/python3 %s _restore --session %s' % (SCRIPT, session), '/usr/bin/python3', str(SCRIPT), '_run', '--session', session])
        except Exception:
            restore(session, 'spuštění služby selhalo')
            raise
        print('Tichý režim spuštěn: %d ot./min, nejvýše %d minut. Teplotní ochrana může dříve vrátit automatiku.' % (args.rpm, args.minutes))


def automatic():
    if Path('/etc/systemd/system/mbxp-fan-quiet.service').exists():
        command(['systemctl', 'disable', '--now', 'mbxp-fan-quiet.service'], stdout=subprocess.DEVNULL)
    state = load_state()
    if state and not state.get('restored'):
        subprocess.run(['systemctl', 'stop', state['unit']], check=False)
        restore(state['id'], 'ručně vrácena automatika')
    status()


def status():
    flags = read(0x03e8)
    state = load_state()
    owned = bool(state and not state.get('restored'))
    mode = 'tichý režim' if owned and flags & 3 == 2 else ('automatika firmware' if flags & 3 == 0 else 'jiný ruční režim')
    value = {'mode': mode, 'flags': hex(flags), 'target_rpm': word(0x052c), **snapshot()}
    if owned:
        value['service'] = state['unit']
        if state.get('kind') != 'permanent':
            value['remaining_seconds'] = max(0, round(state['deadline'] - time.time()))
    profile = ROOT / 'permanent.json'
    if profile.exists():
        value['quiet_profile'] = json.loads(profile.read_text())
    if state and not owned:
        value['last_end_reason'] = state.get('reason')
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description='Dočasný nebo trvalý tichý profil ventilátoru mbxp.')
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('status')
    sub.add_parser('auto')
    sub.add_parser('logs')
    sub.add_parser('permanent')
    q = sub.add_parser('quiet')
    q.add_argument('--rpm', type=int, default=3000)
    q.add_argument('--minutes', type=int, default=15)
    q.add_argument('--dry-run', action='store_true')
    for action in ['_run', '_restore']:
        p = sub.add_parser(action)
        p.add_argument('--session', required=True)
    args = parser.parse_args()
    check_machine()
    if args.action == 'quiet': quiet(args)
    elif args.action == 'auto': automatic()
    elif args.action == 'permanent':
        if subprocess.run(['systemctl', 'is-active', '--quiet', 'mbxp-fan-quiet.service']).returncode != 0:
            automatic()
            command(['systemctl', 'enable', '--now', 'mbxp-fan-quiet.service'])
        status()
    elif args.action == 'status': status()
    elif args.action == 'logs':
        state = load_state()
        if subprocess.run(['systemctl', 'is-active', '--quiet', 'mbxp-fan-quiet.service']).returncode == 0:
            command(['journalctl', '-u', 'mbxp-fan-quiet.service', '-n', '50', '--no-pager', '-o', 'cat'])
        elif state:
            command(['journalctl', '-u', state['unit'], '-n', '50', '--no-pager', '-o', 'cat'])
        else:
            print('Zatím nebyla spuštěna žádná relace.')
    elif args.action == '_run': run_session(args.session)
    elif args.action == '_restore': restore(args.session, 'záložní obnova nebo ukončení služby')


if __name__ == '__main__':
    try: main()
    except Exception as exc:
        print('Chyba: ' + str(exc), file=sys.stderr)
        sys.exit(1)
