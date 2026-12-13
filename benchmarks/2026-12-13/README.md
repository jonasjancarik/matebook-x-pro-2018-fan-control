# MateBook X Pro 2018 cooling and CPU benchmarks

Read this when comparing fan curves, reviewing changes to CPU limits or interpreting a result from another machine.

These runs used one MACH-WX9 with BIOS 1.37, an i7-8550U (four cores, eight threads), Ubuntu kernel 6.8.0-155-generic and Python 3.12.3. The server kept running its usual services. Background load varied, and room temperature and sound levels were not recorded. RPM alone cannot tell you how loud the fan sounded.

## Balanced profile under normal server load

The [30-minute trace](balanced-30m.csv) covers the first 1,800.76 seconds of manual control using revision `ac40716` with `MBXP_BALANCED=1`. A temporary service recorded the controller's samples and would have stopped early at 76°C CPU or 63°C board temperature. It completed without a fallback. Turbo was disabled in all 1,759 samples.

| Measurement | Result |
| --- | ---: |
| Samples targeting 2,700 RPM | 1,409 (80%) |
| Mean measured speed during those samples | 2,696 RPM |
| Lowest speed during the run | 2,642 RPM |
| CPU temperature, mean / peak | 57.0 / 64°C |
| Hottest board reading | 57.05°C |
| Mean CPU package power | 5.97 W |

The controller requested 3,000 RPM in 301 samples and an intermediate 2,750 RPM in 49 samples. The long power limit was 10 W in 1,729 samples and 8 W in 30. The CPU drew less than its limit on average. This trial did not exercise the hottest tier, a cold fan start or sustained full load.

## What changed with higher power limits?

With Turbo off and the same fan curve, eight compression workers processed **15% more input per CPU-second** on average with the higher limits. Wall-clock throughput rose by 8%. The higher profile won both comparisons per CPU-second but only one by wall-clock throughput. There were two runs per profile.

| Mean across measurement windows | 8/6/5 W | 10/8/6 W |
| --- | ---: | ---: |
| Input MiB per wall-clock second | 236.9 | 255.7 |
| Input MiB per CPU-second | 41.43 | 47.66 |
| CPU package power | 7.57 W | 9.81 W |
| CPU temperature | 60.7°C | 64.0°C |
| Fan speed | 3,042 RPM | 3,024 RPM |

[Block results](power-comparison.csv) and [sensor samples](power-samples.csv) cover four 180-second blocks. Blocks 1 and 4 used the original limits. Blocks 2 and 3 used higher limits (`higher_limits=1`). Workers started 65 seconds into each block, warmed up for 35 seconds and measured for 50 seconds. To match the summary, select samples from second 100 inclusive to 150 exclusive within each block. Both profiles requested 3,000 RPM throughout those windows. The balanced profile's lower idle speed was tested separately.

## Turbo Boost

At an 8 W long limit, a single comparison suggested a 33% single-thread gain. [Four more pairs](8w-repeats.csv) gave a smaller average gain of **6.8%**, from 73.28 to 78.23 MiB/s. Turbo won three pairs. Average package power rose from 7.45 to 9.25 W. The order alternated between pairs. Each run had a 35-second warmup and a 20-second measurement window.

| Data | Conditions |
| --- | --- |
| [Stock and capped compression](mbxp-compression.csv) | Firmware cooling. Stock allowed Turbo. The other rows disabled it. One stock single-worker attempt stopped at 95°C and has no score. Only one completed stock result per worker count is available. The final six rows used a longer warmup. |
| [Turbo on and off](turbo-comparison.csv) | Firmware cooling. One run per combination of power limits, Turbo setting and worker count. |
| [Adaptive Turbo trial](adaptive-pairs.csv) | Normal server activity. The option was off for four minutes, on for eight and off for four. The profile reached 8 W in 31% of samples with the option on and 90% with it off. |
| [Four-minute preview](balanced-preview.csv) | Earlier experimental 10/8/6 W profile allowing Turbo at all tiers. It only reached 6 and 8 W. The current balanced profile disables Turbo. |

## Fan measurements

- [Short range check](range.csv) stepped a spinning fan from 3,000 to 2,800 to 2,700 RPM with 8/10 W package limits. Use sample indices 10–24 in each group for the settled values in the [project README](../../README.md#test-results-and-limits).
- [Fixed 2,700 RPM trial](fixed-2700.csv) ran for 30 minutes with adaptive 8/6/5 W limits. After the first 10 seconds, mean speed was 2,697 RPM. The lowest reading during initial spin-down was 2,542 RPM. These runs do not establish the minimum starting speed.

## How to compare results

Each low-priority worker (nice +10) repeatedly compressed the same 64 KiB input with Python's `zlib.compress(data, 6)`. The input was `random.Random(44).randbytes(4096) * 16`. Each worker ran in a separate process. The score counts uncompressed input bytes. These measurements describe this workload only.

- **MiB/s** divides total input by elapsed measurement time. **MiB per CPU-second** divides it by summed worker process time. **Average logical CPUs** divides process time by elapsed time. CPU-time normalization helps account for scheduling differences, though other services still compete for memory and package power.
- **Long and short limits** are configured CPU package caps. Measured power comes from Intel RAPL package energy and excludes the rest of the laptop. For these traces, divide the change in `energy_uJ` by 1,000,000 and elapsed seconds. The counter wraps at 262,143,328,850 µJ. Short measurement windows can exceed the long limit.
- **CPU** is the package sensor. **Board** is the hottest available SEN or PCH sensor. Compression sensor peaks in the first stock/capped dataset cover the scored window. Later Turbo runs include warmup in the peaks.
- **Seconds** are relative to the first manual target. Startup samples include fan spin-down. Binary flags use 1 for enabled and 0 for disabled. Turbo permission does not measure actual clock frequency.

For another machine, record the exact model, BIOS, kernel, profile, fan settings, CPU limits, load and measurement windows. Keep results from different machines or workloads separate. Review the [hardware compatibility requirements](../../README.md) before attempting fan control.
