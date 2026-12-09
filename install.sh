#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  ""|--check) ;;
  *) echo "Usage: sudo ./install.sh [--check]" >&2; exit 2 ;;
esac
if [[ $EUID -ne 0 ]]; then
  echo "Run this installer with sudo." >&2
  exit 1
fi
if [[ $(cat /sys/class/dmi/id/product_name) != MACH-WX9 ]] || [[ $(cat /sys/class/dmi/id/bios_version) != 1.37 ]]; then
  echo "Supported hardware: Huawei MACH-WX9, BIOS 1.37 only." >&2
  exit 1
fi
for tool in python3 systemctl systemd-analyze acpidbg timeout install; do
  command -v "$tool" >/dev/null || { echo "Missing required tool: $tool" >&2; exit 1; }
done
if [[ ! -r /sys/kernel/debug/acpi/acpidbg ]]; then
  echo "The kernel ACPI userspace debugger is unavailable. See README prerequisites." >&2
  exit 1
fi
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python3 - "$source_dir" <<'PY'
import sys
from pathlib import Path
for name in ('mbxp_fan.py', 'mbxp_fan_quiet.py', 'test_profile.py'):
    path = Path(sys.argv[1]) / name
    compile(path.read_text(), str(path), 'exec')
PY
systemd-analyze verify "$source_dir/mbxp-fan-quiet.service"
if [[ ${1:-} == --check ]]; then
  echo "Hardware, tools, Python syntax and service definition passed preflight. No fan settings changed."
  exit 0
fi
if systemctl is-active --quiet mbxp-fan-quiet.service; then
  echo "Stop the existing profile with sudo mbxp-fan auto before installing." >&2
  exit 1
fi
python3 - <<'PY'
import json
from pathlib import Path
p = Path('/run/mbxp-fan/session.json')
if p.exists() and not json.loads(p.read_text()).get('restored'):
    raise SystemExit('An existing fan session needs restoration. Run sudo mbxp-fan auto first.')
PY
destination=/usr/local/lib/mbxp-fan
install -d -m 755 "$destination"
if [[ -f $destination/mbxp_fan.py ]]; then
  backup="$destination/backups/$(date -u +%Y%m%dT%H%M%SZ)-$$"
  install -d -m 755 "$backup"
  for file in mbxp_fan.py mbxp_fan_quiet.py README.md; do
    if [[ -f $destination/$file ]]; then
      install -m 644 "$destination/$file" "$backup/$file"
    fi
  done
fi
install -m 755 "$source_dir/mbxp_fan.py" "$source_dir/mbxp_fan_quiet.py" "$destination/"
install -m 644 "$source_dir/README.md" "$source_dir/LICENSE" "$destination/"
install -m 644 "$source_dir/mbxp-fan-quiet.service" /etc/systemd/system/mbxp-fan-quiet.service
install -m 755 "$source_dir/mbxp-fan" /usr/local/bin/mbxp-fan
systemctl daemon-reload
echo "Installed. No new fan mode was started."
echo "Read state: sudo mbxp-fan status"
echo "Enable quiet profile, including boot: sudo mbxp-fan permanent"
