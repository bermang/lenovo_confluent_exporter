# Comparing Redfish readings through Lenovo Confluent 4.0.4

Five rounds on three servers with two numeric CPU die temperatures per server per snapshot. For each round read all/all, then the three normalized paths in alternating order, then all/all again. Wait 35 seconds between rounds. Both raw samples bracket the normalized calls in request order. BMC sample timestamps and cache misses are unknown.

To repeat, supply a Redfish node range from a Confluent management host. Use a range you manage. This tool reads the supplied range directly, independently of exporter collective settings.

```sh
python tools/compare_redfish.py 'hardwaremanagement.method==redfish' > comparison.jsonl
```

Each JSON line contains a node, round start time, before and after arrays (Sys Power W, Ambient Temp C, mean CPU die C, CPU count), a normalized array (total power W, inlet C, average CPU C) and elapsed seconds per range request. Raw CPU means exclude thermal margins.

## Results

Absolute difference between a normalized reading and the arithmetic midpoint of its two raw readings. Each cell shows median / maximum across five rounds. The midpoint is descriptive, not a reference measurement.

| Model | Power W | Inlet vs ambient C | CPU average C |
|---|---:|---:|---:|
| SR650 V4 | 0.50 / 47.25 | 0.50 / 1.00 | 0.043 / 0.332 |
| SR680a V4 | 4.50 / 324.50 | 0 / 0 | 0.020 / 1.840 |
| SR630 V4 | 7.25 / 10.625 | 0.50 / 1.00 | 0.066 / 0.352 |

In 4 of 15 power comparisons, 4 of 15 inlet comparisons and 6 of 15 processor comparisons, the normalized value fell outside the interval between both raw readings. The largest power difference occurred during a load change from 5781 W to 6430 W. The normalized value was 5781 W. Timing alone could account for that difference. On the SR630 V4 one inlet read was 18 C between two ambient reads of 19 C.

Median elapsed time for the first raw sweep was 4.660 s. The three normalized requests together took 4.683 s at the median. The subsequent raw sweep took 2.299 s. All are elapsed times for the three-node range. Request order and cache state affect these times.

## Decision

This original recommendation to keep all three normalized endpoints was revised for Redfish inlet after [bracketed tests](benchmarks/strategies.md). These checks do not establish equivalence. Consolidate raw reads where their category is already requested. On three IPMI hosts the category and named CPU/memory readings matched in watts in a separate check. That result does not guarantee the same coverage on every firmware version.
