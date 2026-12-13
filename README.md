# Huawei MateBook X Pro 2018 fan control for Linux

Experimental fan control for the **2018 Huawei MateBook X Pro, MACH-WX9, BIOS 1.37**. It writes to embedded controller (EC) memory through the Linux ACPI debugfs interface, using a reverse-engineered RPM-control mode. No BIOS flashing or additional kernel module is required.

Verified on one i7-8550U machine running Ubuntu with kernels 6.8.0-151-generic and 6.8.0-155-generic. Other models and BIOS versions are untested; that does not mean they are incompatible. CLI messages and status output are in English.

**This changes the laptop's cooling.** The thermal guards and recovery mechanisms are software protections. They cannot recover from a completely frozen kernel or an unresponsive embedded controller. Long-term stability and acoustic noise levels have not been established.

## What works

- Request a fixed fan speed for a limited time.
- Run a persistent quiet profile that adjusts the requested RPM with temperature.
- Attempt to restore firmware control after timeout, a thermal event, process exit or watchdog termination.
- Inspect actual RPM, temperature readings, active control and service logs.

The default profile leaves CPU settings unchanged. Neither profile changes voltage. A loaded machine may still need its original fan speed. The quiet profile waits for suitable temperatures instead of holding a low fan speed while the machine overheats.

## Requirements

- Python 3 and systemd. The model and BIOS above are the only hardware combination tested so far.
- Root access to `/sys/kernel/debug/acpi/acpidbg`.
- A kernel built with `CONFIG_ACPI_DEBUGGER=y` and `CONFIG_ACPI_DEBUGGER_USER=y`, with debugfs mounted.
- Access to the existing kernel ACPI debugger interface; no userspace `acpidbg` executable is needed.

The controller uses Python's standard-library I/O to talk directly to `/sys/kernel/debug/acpi/acpidbg`. The matching kernel's `acpidbg` utility is optional for manual diagnostics. If debugfs is not mounted, check your distribution's configuration; the installer does not change it.

Secure Boot / lockdown compatibility has not been tested. Hardware verification used a kernel reporting lockdown mode `none`.

## Install

Read the code before granting it root access. Clone this repository, then run:

```sh
sudo ./install.sh --check
sudo ./install.sh
sudo mbxp-fan status
```

Installation alone starts no new fan mode. Existing active sessions must first be stopped with `sudo mbxp-fan auto`. When updating, the installer backs up existing scripts under `/usr/local/lib/mbxp-fan/backups/`.

### Other models and BIOS versions

A model name or BIOS version alone does not establish compatibility. The EC memory layout must match the [addresses documented below](#reverse-engineering-notes). Untested hardware is refused by default to avoid silently writing to unrelated registers, but it can be explicitly enabled:

```sh
sudo ./install.sh --check --allow-untested-hardware
sudo ./install.sh --allow-untested-hardware
```

The check-only command changes no fan settings and records no approval. Installation records approval for the detected model/BIOS pair in `/etc/mbxp-fan/untested-hardware.json`, so subsequent commands and the boot service use the same choice. A different model or a BIOS update requires a new opt-in. The tool continues to warn that compatibility is unverified. This flag does not discover or adapt EC addresses.

### Persistent quiet profile

```sh
sudo mbxp-fan permanent
sudo mbxp-fan status
sudo mbxp-fan logs
```

The profile is enabled for subsequent boots and runs independently of the terminal. Disable it, including boot startup, and return to firmware control with:

```sh
sudo mbxp-fan auto
```

The profile averages the latest 30 CPU readings and averages the last 10 readings of the hottest available SEN/PCH board sensor. At the higher levels, either temperature can raise the requested speed; the highest applicable level wins.

| CPU average / board temperature | Requested minimum |
| --- | --- |
| CPU below 72°C **and** board below 58°C | 3,000 RPM |
| CPU at least 72°C **or** board at least 58°C | 3,500 RPM |
| CPU at least 76°C **or** board at least 61°C | 4,200 RPM |
| CPU at least 79°C **or** board at least 63°C | 5,000 RPM |

A higher request must persist for 10 seconds before speed increases; a lower request must persist for 20 seconds before speed decreases. A CPU average of at least 78°C bypasses the increase delay. An instantaneous board reading of at least 63°C requests 5,000 RPM immediately. At instantaneous CPU temperature ≥80°C, board temperature ≥65°C, RPM below 2,400, invalid sensor data or an unexpected control change, it restores firmware control. It can resume after 30 seconds with CPU average below 72°C and instantaneous board temperature below 62°C, provided instantaneous CPU temperature is below 75°C. It leaves firmware in control when the fan is already running below 3,000 RPM.

Systemd monitors the controller with a 20-second watchdog. `ExecStopPost` restores firmware control after termination; failed controllers are retried after 30 seconds. Transient errors cannot permanently exhaust a start-rate limit. Session setup and read failures can be retried once; a hardware command that may already have written is never replayed automatically. Optional telemetry errors after confirmed restoration do not invalidate that restoration. This watchdog covers the controller process, not a frozen operating system.

### Optional adaptive power profile

For the tested Intel machine, set `Environment=MBXP_ADAPTIVE_POWER=1` under `[Service]` in a systemd override for `mbxp-fan-quiet.service`, then restart the service. This disables turbo and caps the requested fan speed at 3,500 RPM while the quiet profile controls it. Actual RPM can overshoot. Firmware can still run faster during startup, cooling or a safety fallback.

The controller starts at 5/6 W (long/short package limits). It requests 5/6 W at CPU ≥72°C or board ≥61°C, 6/7 W at CPU ≥66°C or board ≥58°C, and otherwise up to 8/10 W. It uses the higher of current and averaged CPU temperatures. Limits fall immediately and rise one step after 30 seconds of cooler readings. Existing lower power caps are respected. This reduces peak performance. Stopping the service restores the saved settings after fan control returns to firmware. Remove the override to return to the default profile on subsequent starts.

### Timed fixed-speed mode

First disable the persistent profile if it is running:

```sh
sudo mbxp-fan auto
sudo mbxp-fan quiet --rpm 3000 --minutes 15
```

Accepted ranges are 3,000–6,000 RPM and 1–120 minutes. `sudo mbxp-fan quiet --rpm 3000 --minutes 15 --dry-run` performs read-only preflight. Startup is refused at CPU temperature ≥75°C, board temperature ≥60°C or initial RPM below 2,800. The running thermal limits are the same as above. A separate host timer provides an additional restore attempt after the requested duration plus 15 seconds.

## Stop using the tool

Run `sudo mbxp-fan auto` before removing any installed files. This disables the persistent profile and restores firmware control, while retaining the installed scripts and backups. Installed paths are `/usr/local/bin/mbxp-fan`, `/usr/local/lib/mbxp-fan/` and `/etc/systemd/system/mbxp-fan-quiet.service`. Keep the library and any backups until restoration has been confirmed.

## Reverse-engineering notes

The standard ACPI fan-set method `_FSL` is empty in the examined firmware. A legacy `SFNV` method did not change the measured fan speed. The working path was identified in the EC image distributed with BIOS 1.37, whose header contains `ITE EC-V14.4`.

| EC address | Observed purpose |
| --- | --- |
| `0x03E8` | Control flags: bit 1 selects manual RPM control; bit 5 requests a new target |
| `0x052E–0x052F` | Requested RPM, high byte first |
| `0x052C–0x052D` | Active target copied by the EC |
| `0x0530–0x0531` | Measured RPM |
| `0x1804` | Actual PWM duty register |
| `0x0532` | Derived duty percentage, not a control command |
| `0x0FC6–0x0FC7` | Current firmware-selected RPM target |

The implementation invokes `\_SB.PCI0.LPCB.EC0.RRAM` and `WRAM` through the kernel debugger interface. Numeric arguments use an explicit `0x` prefix. Restoring the original `0x80` mode with bit 5 set makes the EC reload its current firmware target; the original manual input bytes are restored separately.

The EC fan-control routine was located at image offset `0x93F4`. BIOS or EC updates can change these details. Matching ACPI method names alone do not prove that the underlying EC addresses are compatible.

## ACPI transport reliability

The persistent service keeps one exclusive debugger reader open across polls. Stop it with `sudo mbxp-fan auto` before using another ACPI debugger. While the service runs, `status` reads live RPM and temperatures from sysfs and gets the last verified mode and target from the service. After 15 seconds without verification it reports those fields as unavailable. Failed exchanges invalidate the session before retry or restoration. The thermal check takes priority over routine EC polling.


The previous `acpidbg -b` transport intermittently returned an empty response or waited until its subprocess timed out. Its batch startup/flush logic is suspected to have contributed, but the root cause has not been conclusively isolated: a short 300-read comparison did not reproduce the timeout.

The replacement explicitly synchronizes each serialized session instead of relying on that flush behavior. It first sends a read-only `evaluate \_REV` request and waits for the complete response prompt before sending the EC command. This prevents fragmented or delayed initial prompts from being mistaken for an EC response. It also handles temporary zero-length startup reads, observed in a naive direct prototype, within the transport's deadline.

A read or failed session setup may be retried once. However, if an error occurs after transmission of an EC write command has begun, its outcome remains ambiguous. Instead of replaying the write, the system initiates restoration/fallback.

Userspace send and read waits have deadlines, but userspace timeouts alone cannot make kernel stalls safe.

This change does not alter EC addresses, temperature cutoffs, or the fan curve.

On the tested machine with kernel 6.8.0-155-generic, the synchronized backend completed 1,000 read requests with no failed requests. The maximum request duration was 2.24 seconds including retries. A subsequent six-minute 3,500 RPM run ended normally on its time limit: settled samples were 3,483–3,558 RPM and CPU temperature was 55–63°C. That run used temporary 8/10 W CPU limits with turbo disabled, which were then restored. Twelve separate CLI status calls during regulation also succeeded. These are limited-duration results, not proof that every future firmware/kernel stall is resolved.

## Verification and limits

Hardware checks on December 9–10, 2026 included:

- A request for 3,000 RPM produced approximately 2,917–3,062 RPM after settling, from an initial speed around 5,200 RPM.
- Timed expiration and forced controller termination restored firmware control.
- The persistent profile accepted a 3,500 RPM target.
- Deliberately suspending the verified controller process with SIGSTOP triggered the systemd watchdog; firmware control returned and the service restarted.
- `auto` disabled the persistent profile and its boot startup; `permanent` enabled it again.

Some lifecycle checks used a temporary CPU performance cap to keep thermal conditions controlled. That cap is not part of this software. The first direct RPM test also ran with stock CPU limits and fell back to firmware control during a temperature spike. Boot enablement was checked through systemd; an additional reboot after installation was not performed. High load, suspend/resume and long-term operation need further validation.

Unit checks cover hardware opt-in, target selection and delays, cleanup ownership, sensor failure, restoration telemetry and the synchronized transport:

```sh
python3 -m unittest discover -v
```

The implementation and remote hardware checks were performed by a coding agent under the repository owner's direction. These results should not be read as broad hardware compatibility or long-term stability guarantees.

## References

- [BIOS archive used for offline analysis](https://github.com/hboyd2003/Matebook-X-Pro-2018)
- [8051 disassembler used during analysis](https://github.com/OlekMazur/disasm51)
- [NBFC-Linux firmware-analysis guidance](https://nbfc-linux.github.io/creating-config/)
- [Brad's Hacks: MateBook X Pro thermal modifications](https://bradshacks.com/matebook-x-pro-throttling/)

No firmware images or third-party analysis tools are distributed in this repository. License: [MIT](LICENSE).
