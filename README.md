# Huawei MateBook X Pro 2018 fan control for Linux

Use `factory` for firmware control, `manual` for a timed fan speed or `adaptive` for a temperature-based curve that starts at boot. Adaptive mode disables Turbo Boost and adjusts CPU power limits by default. Use `adaptive --no-power-limit` to control only the fan.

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

If the check passes, install and read the current state. Installation starts no fan mode. Before updating, stop the installed controller with `sudo mbxp-fan factory` (use `sudo mbxp-fan auto` on older versions). The installer backs up existing scripts under `/usr/local/lib/mbxp-fan/backups/`.

```sh
sudo ./install.sh
sudo mbxp-fan status
```

Look for `mode`, `rpm` (measured speed), `target_rpm` (requested speed) and `temperatures_c`. The installation check alone doesn't validate live sensor readings.

## Choose a mode

| Command | Effect |
| --- | --- |
| `sudo mbxp-fan factory` | Stop manual or adaptive control, restore saved CPU settings and disable startup at boot |
| `sudo mbxp-fan manual --rpm 3000 --minutes 15` | Request a fixed speed until the timer expires or a safety check trips |
| `sudo mbxp-fan adaptive` | Enable the temperature curve and CPU limits now and at boot |
| `sudo mbxp-fan adaptive --no-power-limit` | Enable the same fan curve without managing CPU power limits or Turbo Boost |
| `sudo mbxp-fan status` | Show the mode, fan speed, target and temperatures |
| `sudo mbxp-fan logs` | Show recent controller events |

**To stop early**, run `sudo mbxp-fan factory` and check for `"mode": "factory"`. Both software modes run independently of your terminal.

### Upgrading from earlier releases

`factory` replaces `auto`, which still works as a recovery alias. Replace `quiet` with `manual` and `permanent` with `adaptive` in scripts. Status now reports `adaptive_profile` instead of `quiet_profile`. The systemd unit remains `mbxp-fan-quiet.service`.

Adaptive mode uses the former balanced profile. The old 8/6/5 W profile and experimental Turbo option are retired. The service ignores `MBXP_BALANCED`, `MBXP_ADAPTIVE_POWER` and `MBXP_ADAPTIVE_TURBO` in existing overrides. If you previously used fan control alone, select `adaptive --no-power-limit` after installing.

### Manual mode

Stop adaptive mode with `sudo mbxp-fan factory` before using manual mode. Check the request without changing speed first.

```sh
sudo mbxp-fan manual --rpm 3000 --minutes 15 --dry-run
```

The allowed range is 3,000–6,000 RPM for 1–120 minutes. Defaults are 3,000 RPM and 15 minutes. The controller refuses to start if the CPU is at least 75°C, any monitored board sensor is at least 60°C or the fan is below 2,800 RPM. A separate systemd timer schedules a backup restoration attempt 15 seconds after the requested duration.

### Adaptive mode

The service waits for 30 consecutive seconds with the CPU average below 72°C, the current board temperature below 62°C and the fan at or above 3,000 RPM. The current CPU temperature must also be below 75°C when it takes over. The same rules apply after thermal fallback. Check `phase` in the status output to see whether firmware still controls the fan.

**CPU limits apply even while waiting for firmware cooling.** The controller starts at 6/7 W with Turbo disabled. It lowers limits immediately and raises them one step after 30 seconds of cooler readings. Existing lower caps are respected. This requires writable Intel P-state and RAPL controls. To leave CPU settings alone, run `sudo mbxp-fan adaptive --no-power-limit`. The choice persists across restarts via `/etc/mbxp-fan/no-power-limit`. Run `sudo mbxp-fan adaptive` to switch limits back on. Changing this choice restarts the service and repeats the startup checks. Check `adaptive_profile.power_limits_enabled` once sampling starts.

### Temperature curve

| CPU / board temperature | Long / short CPU limits | Fan target |
| --- | --- | --- |
| CPU below 60°C and board below 58°C | 10 / 12 W | 2,700 RPM |
| CPU ≥60°C | 10 / 12 W | 3,000 RPM |
| CPU ≥66°C or board ≥58°C | 8 / 10 W | 3,500 RPM |
| CPU ≥72°C or board ≥61°C | 6 / 7 W | 4,200 RPM |
| CPU ≥79°C or board ≥63°C | 6 / 7 W | 5,000 RPM |

Use the highest matching row for each column. Power limits use the current board reading and the higher of current and averaged CPU temperatures. For fan speed the service takes the higher of two averages per sensor group. The short average covers three readings. The long average covers up to 30 CPU readings or 10 board readings. Each board reading uses the hottest available SEN or PCH sensor.

The fan starts at a target of at least 3,000 RPM. Speed increases take effect immediately, including a 5,000 RPM request at a current board reading of 63°C. After 20 seconds of lower requests the controller reduces the target by up to 250 RPM, then repeats every 12 seconds while demand stays lower. The same safety cutoffs apply with or without CPU limits.

## Safety and recovery

Both modes attempt to return control to firmware if the CPU reaches 80°C, a monitored board sensor reaches 65°C, fan speed drops below 2,400 RPM, required sensor data fails or the EC unexpectedly changes mode or target. A timed session ends here. The persistent service can resume after cooling.

Both modes also check the measured RPM independently of the EC target. After eight seconds to settle on a new target, three consecutive readings more than 400 RPM off target trigger firmware fallback. These are conservative starting values for testing. The 2,400 RPM cutoff applies immediately.

Installation enables `mbxp-fan-sleep.service`. Before systemd sleep, it stops an active profile and ends any timed session so firmware can take over. On wake it starts the previously active persistent profile with fresh sensor history and the usual 30-second startup checks. Timed sessions stay stopped. The hook cannot guarantee restoration if the EC fails or sleep bypasses systemd. Disable the hook with `sudo systemctl disable mbxp-fan-sleep.service` before uninstalling its files.

Systemd monitors the persistent service with a 20-second watchdog. After termination, `ExecStopPost` attempts restoration. Systemd retries failed starts after 30 seconds. Stop the service with `sudo mbxp-fan factory` before using another ACPI debugger.

Before removing any files, run `sudo mbxp-fan factory` and confirm firmware control. This leaves the installed files and backups in place under `/usr/local/bin/mbxp-fan`, `/usr/local/lib/mbxp-fan/` and `/etc/systemd/system/mbxp-fan-quiet.service`.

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

The fan was already spinning. This short descending test establishes neither the minimum speed for starting the fan nor a sustained cooling limit. Manual mode retains its 3,000 RPM minimum. The experiment restored firmware control and CPU settings before the original adaptive profile restarted.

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
