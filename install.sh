#!/usr/bin/env bash
set -euo pipefail

check_only=no
allow_untested=no
for arg in "$@"; do
  case "$arg" in
    --check) check_only=yes ;;
    --allow-untested-hardware) allow_untested=yes ;;
    *) echo "Usage: sudo ./install.sh [--check] [--allow-untested-hardware]" >&2; exit 2 ;;
  esac
done
if [[ $EUID -ne 0 ]]; then
  echo "Run this installer with sudo." >&2
  exit 1
fi
for tool in python3 systemctl systemd-analyze install; do
  command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done
if [[ ! -r /sys/kernel/debug/acpi/acpidbg ]]; then
  echo "The kernel ACPI userspace debugger is unavailable. See README prerequisites." >&2
  exit 1
fi
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python3 -B - "$source_dir" "$allow_untested" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import mbxp_fan
model = Path('/sys/class/dmi/id/product_name').read_text().strip()
bios = Path('/sys/class/dmi/id/bios_version').read_text().strip()
mbxp_fan.check_hardware(model, bios, allow_untested=sys.argv[2] == 'yes')
for name in ('mbxp_fan.py', 'mbxp_fan_quiet.py', 'acpi_debugger.py', 'test_profile.py', 'test_acpi_debugger.py'):
    path = Path(sys.argv[1]) / name
    compile(path.read_text(), str(path), 'exec')
PY
systemd-analyze verify "$source_dir/mbxp-fan-quiet.service" "$source_dir/mbxp-fan-sleep.service"
if [[ $check_only == yes ]]; then
  echo "Hardware, tools, Python syntax and service definition passed preflight. No fan settings changed."
  exit 0
fi
if systemctl is-active --quiet mbxp-fan-quiet.service; then
  echo "Stop the existing profile with sudo mbxp-fan factory (auto on older versions) before installing." >&2
  exit 1
fi
python3 - <<'PY'
import json
from pathlib import Path
p = Path('/run/mbxp-fan/session.json')
if p.exists() and not json.loads(p.read_text()).get('restored'):
    raise SystemExit('An existing fan session needs restoration. Run sudo mbxp-fan factory (auto on older versions) first.')
PY
destination=/usr/local/lib/mbxp-fan
install -d -m 755 "$destination"
if [[ -f $destination/mbxp_fan.py ]]; then
  backup="$destination/backups/$(date -u +%Y%m%dT%H%M%SZ)-$$"
  install -d -m 755 "$backup"
  for file in mbxp_fan.py mbxp_fan_quiet.py acpi_debugger.py README.md; do
    if [[ -f $destination/$file ]]; then
      install -m 644 "$destination/$file" "$backup/$file"
    fi
  done
fi
install -m 755 "$source_dir/mbxp_fan.py" "$source_dir/mbxp_fan_quiet.py" "$source_dir/acpi_debugger.py" "$destination/"
install -m 644 "$source_dir/README.md" "$source_dir/LICENSE" "$destination/"
install -m 644 "$source_dir/mbxp-fan-quiet.service" /etc/systemd/system/mbxp-fan-quiet.service
install -m 755 "$source_dir/mbxp-fan" /usr/local/bin/mbxp-fan
if [[ $allow_untested == yes ]]; then
  install -d -m 755 /etc/mbxp-fan
  python3 - <<'PY'
import json
from pathlib import Path
approval = {'model': Path('/sys/class/dmi/id/product_name').read_text().strip(),
            'bios': Path('/sys/class/dmi/id/bios_version').read_text().strip()}
Path('/etc/mbxp-fan/untested-hardware.json').write_text(json.dumps(approval) + '\n')
PY
fi
install -m 644 "$source_dir/mbxp-fan-sleep.service" /etc/systemd/system/mbxp-fan-sleep.service
systemctl daemon-reload
systemctl enable mbxp-fan-sleep.service
echo "Installed. No new fan mode was started."
echo "Read state: sudo mbxp-fan status"
echo "Enable adaptive fan and CPU limits at boot: sudo mbxp-fan adaptive"
