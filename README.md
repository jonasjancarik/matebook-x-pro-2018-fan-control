# Huawei MateBook X Pro 2018 fan control for Linux

Set a fan speed for a limited time or let a systemd service adjust it as the laptop heats up. Both modes leave CPU settings alone by default. An optional power profile trades peak CPU performance for quieter operation.

The tool uses a reverse-engineered RPM mode in the embedded controller (EC). It requires root access to the Linux ACPI debugger. No BIOS flash or extra kernel module is needed.

**Experimental.** Tested on one **MACH-WX9 with BIOS 1.37** (i7-8550U, Ubuntu, kernels `6.8.0-151-generic` and `6.8.0-155-generic`). The tool writes directly to EC memory. Other model and BIOS combinations are blocked by default because the same addresses may control something else. Software recovery depends on a responsive kernel and EC.

In one test the fan went from about 5,200 RPM to 2,917–3,062 RPM after a 3,000 RPM request. How long it can stay there depends on heat and workload. With stock CPU limits, a temperature spike triggered a return to firmware control. See [test results](#test-results-and-limits).

## Install and check your machine

You need Python 3, systemd and a kernel built with `CONFIG_ACPI_DEBUGGER=y` and `CONFIG_ACPI_DEBUGGER_USER=y`. Mount debugfs so root can access `/sys/kernel/debug/acpi/acpidbg`. The installer leaves mount settings alone. No third-party Python packages or userspace `acpidbg` executable are required.

The controller reads `/sys/bus/acpi/devices/INT3404:00/fan_speed_rpm` and requires the `x86_pkg_temp` and `pch_skylake` thermal zones. Secure Boot and kernel lockdown are untested. The test machine reported lockdown mode `none`.

```sh
git clone https://github.com/jonasjancarik/matebook-x-pro-2018-fan-control.git
cd matebook-x-pro-2018-fan-control
```

Review the code before running it as root. Check the model, BIOS, tools, debugger availability, Python syntax and service definition without changing fan settings.

```sh
sudo ./install.sh --check
```

If the check passes, install and read the current state. Installation starts no fan mode. If updating, run `sudo mbxp-fan auto` first to stop any active session. The installer backs up existing scripts under `/usr/local/lib/mbxp-fan/backups/`.

```sh
sudo ./install.sh
sudo mbxp-fan status
```

Look for `mode`, `rpm` (measured speed), `target_rpm` (requested speed) and `temperatures_c`. The installation check alone doesn't validate live sensor readings.

## Choose a mode

| Goal | Command | Duration |
| --- | --- | --- |
| Check a 3,000 RPM request without changing speed | `sudo mbxp-fan quiet --rpm 3000 --minutes 15 --dry-run` | One check |
| Request a fixed speed | `sudo mbxp-fan quiet --rpm 3000 --minutes 15` | Up to 15 minutes |
| Follow the [temperature curve](#temperature-curve) | `sudo mbxp-fan permanent` | Now and on subsequent boots |
| Inspect the current state or recent events | `sudo mbxp-fan status` or `sudo mbxp-fan logs` | One report |
| Stop either mode and disable boot startup | `sudo mbxp-fan auto` | Returns control to firmware |

**To stop early**, run `sudo mbxp-fan auto` and check that the resulting mode is `firmware control`. Both modes run independently of your terminal.

### Timed fixed speed

Run the dry run in the table first. If the persistent service is active, stop it with `sudo mbxp-fan auto` before using either timed command.

The allowed range is 3,000–6,000 RPM for 1–120 minutes. The controller refuses to start if the CPU is at least 75°C, any monitored board sensor is at least 60°C or the fan is below 2,800 RPM. A separate systemd timer schedules a backup restoration attempt 15 seconds after the requested duration.

### Temperature curve

When you run `sudo mbxp-fan permanent`, the service may initially report `firmware control; waiting for temperatures to fall`. It waits for 30 consecutive seconds with the CPU average below 72°C, the current board temperature below 62°C and the fan at or above 3,000 RPM. The current CPU temperature must also be below 75°C when it takes over. The same rules apply after a thermal fallback.

For each sensor group the curve uses the higher of two averages. The short average covers three readings. The long average covers up to 30 CPU readings or 10 board readings. Each board reading uses the hottest available SEN or PCH sensor. The highest matching row determines the default target.

| CPU average / board average | Target |
| --- | --- |
| CPU below 72°C **and** board below 58°C | 3,000 RPM |
| CPU at least 72°C **or** board at least 58°C | 3,500 RPM |
| CPU at least 76°C **or** board at least 61°C | 4,200 RPM |
| CPU at least 79°C **or** board at least 63°C | 5,000 RPM |

The service raises speed as soon as the curve calls for it. After 20 seconds of lower requests it reduces the target by up to 250 RPM, then repeats every 12 seconds while demand stays lower. A current board reading of 63°C or higher immediately requests 5,000 RPM on the default curve.

### Optional adaptive CPU power limits

Enable this only if you want to trade peak performance for lower fan speeds. It disables Turbo Boost by default and caps the persistent service's requests at 3,500 RPM. Measured RPM can overshoot and firmware can still run the fan faster. **CPU limits apply even while the service waits for firmware to cool the machine.**

On the tested Intel machine, run `sudo systemctl edit mbxp-fan-quiet.service` and add the following override.

```ini
[Service]
Environment=MBXP_ADAPTIVE_POWER=1
```

To allow Turbo Boost at the 8/10 W tier, add `Environment=MBXP_ADAPTIVE_TURBO=1` under the same `[Service]` heading. This option requires adaptive power and leaves Turbo disabled if it was already disabled before the service started. At the 5/6 W and 6/7 W tiers the controller always disables Turbo. Check `quiet_profile.turbo_allowed` in `sudo mbxp-fan status` for the current permission. Actual CPU frequency depends on load and available power.

If the service is running, apply the change with `sudo systemctl restart mbxp-fan-quiet.service`. Otherwise, enable it with `sudo mbxp-fan permanent`.

The service starts at 5/6 W. It uses the higher of current and averaged CPU temperatures and the current board reading. The lowest applicable limits win.

| Temperature | Long / short CPU package limits |
| --- | --- |
| CPU ≥72°C or board ≥61°C | 5 / 6 W |
| CPU ≥66°C or board ≥58°C | 6 / 7 W |
| Cooler readings | 8 / 10 W |

Limits fall immediately and rise one step after 30 seconds of cooler readings. Existing lower caps are respected. Neither mode adjusts voltage.

To switch back, run `sudo mbxp-fan auto` to stop the service and restore saved CPU settings. Remove the `MBXP_ADAPTIVE_POWER` and any `MBXP_ADAPTIVE_TURBO` lines with `sudo systemctl edit mbxp-fan-quiet.service` before enabling the service again.

### Balanced profile

For the persistent service, add `Environment=MBXP_BALANCED=1` under `[Service]` with `sudo systemctl edit mbxp-fan-quiet.service`. Restart the service to apply it. This setting takes precedence over both adaptive options, keeps Turbo off and allows higher cooling speeds. Timed sessions are unchanged.

| CPU / board temperature | Long / short CPU limits | Fan target |
| --- | --- | --- |
| CPU below 60°C and board below 58°C | 10 / 12 W | 2,700 RPM |
| CPU ≥60°C | 10 / 12 W | 3,000 RPM |
| CPU ≥66°C or board ≥58°C | 8 / 10 W | 3,500 RPM |
| CPU ≥72°C or board ≥61°C | 6 / 7 W | 4,200 RPM |
| CPU ≥79°C or board ≥63°C | 6 / 7 W | 5,000 RPM |

Read each column using the highest applicable row. Power limits use the current board reading and the higher of current and averaged CPU temperatures. Fan targets use the filtered temperatures described above, with an immediate increase at 63°C board temperature. The existing safety cutoffs take priority. The service starts at 6/7 W and requests at least 3,000 RPM on takeover before gradually slowing an already spinning fan. Check `quiet_profile.power_profile` in `sudo mbxp-fan status`. Set `MBXP_BALANCED=0` and restart to return to the previous profile.

## Safety and recovery

Both modes attempt to return control to firmware if the CPU reaches 80°C, a monitored board sensor reaches 65°C, fan speed drops below 2,400 RPM, required sensor data fails or the EC unexpectedly changes mode or target. A timed session ends here. The persistent service can resume after cooling.

Both modes also check the measured RPM independently of the EC target. After eight seconds to settle on a new target, three consecutive readings more than 400 RPM off target trigger firmware fallback. These are conservative starting values for testing. The 2,400 RPM cutoff applies immediately.

Installation enables `mbxp-fan-sleep.service`. Before systemd sleep, it stops an active profile and ends any timed session so firmware can take over. On wake it starts the previously active persistent profile with fresh sensor history and the usual 30-second startup checks. Timed sessions stay stopped. The hook cannot guarantee restoration if the EC fails or sleep bypasses systemd. Disable the hook with `sudo systemctl disable mbxp-fan-sleep.service` before uninstalling its files.

Systemd monitors the persistent service with a 20-second watchdog. After termination, `ExecStopPost` attempts restoration. Systemd retries failed starts after 30 seconds. Stop the service with `sudo mbxp-fan auto` before using another ACPI debugger.

Before removing any files, run `sudo mbxp-fan auto` and confirm firmware control. This leaves the installed files and backups in place under `/usr/local/bin/mbxp-fan`, `/usr/local/lib/mbxp-fan/` and `/etc/systemd/system/mbxp-fan-quiet.service`.

## Test results and limits

The [December 13 benchmark archive](benchmarks/2026-12-13/README.md) includes compression scores, fan and temperature traces, CPU package energy measurements and the test conditions for each comparison.

Codex reverse engineered the firmware, implemented the tool and ran remote hardware checks under the repository owner's direction. The December 9–10, 2026 checks covered one machine.

- **3,000 RPM request.** The fan settled at 2,917–3,062 RPM from around 5,200 RPM. The first direct test with stock CPU limits returned to firmware control during a temperature spike.
- **3,500 RPM request.** A six-minute timed run with temporary 8/10 W CPU limits and Turbo Boost disabled measured 3,483–3,558 RPM and 55–63°C CPU temperature after settling. The run expired normally and the CPU settings were restored.
- **Recovery.** Timed expiry and forced termination restored firmware control. Suspending the controller with `SIGSTOP` triggered the watchdog, restored firmware control and restarted the service. Some checks used a temporary CPU performance cap.
- **Persistent service.** The service accepted a 3,500 RPM target. Systemd confirmed that `auto` disabled boot startup and `permanent` enabled it again. A reboot after installation was not tested.
- **ACPI reads.** On kernel `6.8.0-155-generic`, all 1,000 read requests succeeded. The slowest took 2.24 seconds including retries. All 12 status calls during the six-minute run succeeded.

### Lower-speed experiment on December 13, 2026

On the same MACH-WX9 with Turbo Boost off and 8/10 W package limits, a temporary controller requested each target for 25 samples about one second apart. The table summarizes the last 15 readings at each step.

| Requested RPM | Mean RPM | Measured range |
| --- | --- | --- |
| 3,000 | 3,012 | 3,011–3,015 |
| 2,800 | 2,812 | 2,736–2,822 |
| 2,700 | 2,724 | 2,715–2,729 |

The fan was already spinning. This short descending test establishes neither the minimum speed for starting the fan nor a sustained cooling limit. The regular minimum remains 3,000 RPM. The experiment restored firmware control and CPU settings before the original adaptive profile restarted.

### 30-minute follow-up at 2,700 RPM

On December 13, a temporary systemd service used the updated controller with a fixed 2,700 RPM target and adaptive CPU limits during normal server use. It kept the 2,400 RPM cutoff and added early stops at 75°C CPU or 60°C board temperature. The trial completed without a fallback.

Across 1,756 samples, CPU temperature averaged 60.8°C and peaked at 65°C. The hottest board reading reached 58.05°C. The Intel RAPL package energy counter showed an average of 6.58 W. The long-term CPU limit was 6 W for 1,307 samples and 8 W for the rest.

After the first 10 seconds, speed averaged 2,697 RPM and ranged from 2,557 to 2,852 RPM. During the initial slowdown it dipped to 2,542 RPM. The regular adaptive service resumed with a 3,000 RPM target. These results apply to a spinning fan under this workload with CPU limits enabled.

High load, suspend/resume and long-term stability need further testing. Acoustic noise levels haven't been measured.

To run the unit tests locally, use the following command.

```sh
python3 -m unittest discover -v
```

## Other models and BIOS versions

A model name or BIOS version alone does not establish compatibility. The EC memory layout must match the [addresses documented below](#reverse-engineering-notes). Untested hardware is refused by default to avoid silently writing to unrelated registers, but you can opt in after verifying the EC layout.

```sh
sudo ./install.sh --check --allow-untested-hardware
sudo ./install.sh --allow-untested-hardware
```

The check-only command changes no fan settings and records no approval. Installation records approval for the detected model/BIOS pair in `/etc/mbxp-fan/untested-hardware.json`, so subsequent commands and the boot service use the same choice. A different model or a BIOS update requires a new opt-in. The tool continues to warn that compatibility is unverified. This flag does not discover or adapt EC addresses.

## Reverse-engineering notes

The standard ACPI fan-set method `_FSL` is empty in the examined firmware. A legacy `SFNV` method did not change the measured fan speed. The working path was identified in the EC image distributed with BIOS 1.37, whose header contains `ITE EC-V14.4`.

| EC address | Observed purpose |
| --- | --- |
| `0x03E8` | Control flags: bit 1 selects manual RPM control. Bit 5 requests a new target |
| `0x052E–0x052F` | Requested RPM, high byte first |
| `0x052C–0x052D` | Active target copied by the EC |
| `0x0530–0x0531` | Measured RPM |
| `0x1804` | Actual PWM duty register |
| `0x0532` | Derived duty percentage, not a control command |
| `0x0FC6–0x0FC7` | Current firmware-selected RPM target |

The implementation invokes `\_SB.PCI0.LPCB.EC0.RRAM` and `WRAM` through the kernel debugger interface. Numeric arguments use an explicit `0x` prefix. Restoring the original `0x80` mode with bit 5 set makes the EC reload its current firmware target. The original manual input bytes are restored separately.

The EC fan-control routine was located at image offset `0x93F4`. BIOS or EC updates can change these details. Matching ACPI method names alone do not prove that the underlying EC addresses are compatible.

## ACPI transport reliability

The persistent service keeps one exclusive debugger reader open across polls. While it runs, `status` reads live RPM and temperatures from sysfs and gets the last verified mode and target from the service. After 15 seconds without verification it reports those fields as unavailable. Thermal checks take priority over routine EC polling.

The previous `acpidbg -b` transport sometimes returned an empty response or timed out. A 300-read comparison did not reproduce the timeout, so the cause remains uncertain.

Each new session sends a read-only `evaluate \_REV` request and waits for the complete response prompt before sending an EC command. This handles fragmented prompts and temporary zero-length startup reads. Failed exchanges invalidate the session. Setup and reads can be retried once. If a write may already have reached the EC, the controller attempts restoration without replaying the write.

## References

- [MateFan firmware research](https://github.com/shockwave-coder/matefan/blob/main/docs/discovery.md) on the 2024 MateBook 14 inspired the range check. The MACH-WX9 BIOS 1.37 HWMI dispatcher includes GFNS for reading speed but lacks the SFND command used there to set it.
- [BIOS archive used for offline analysis](https://github.com/hboyd2003/Matebook-X-Pro-2018)
- [8051 disassembler used during analysis](https://github.com/OlekMazur/disasm51)
- [NBFC-Linux firmware-analysis guidance](https://nbfc-linux.github.io/creating-config/)
- [Brad's Hacks: MateBook X Pro thermal modifications](https://bradshacks.com/matebook-x-pro-throttling/)

No firmware images or third-party analysis tools are distributed in this repository. License: [MIT](LICENSE).
