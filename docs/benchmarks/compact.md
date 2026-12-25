# Compact metrics on ctr01

Three temporary loopback HTTP servers ran sequentially on the same three IPMI and three Redfish servers, using the same two explicit ranges and optional rack and nodetype columns. Each capture followed the first complete poll, with no failed collections or duplicate series. The baseline used commit e67fd5a. The full configuration selected all seven categories. The minimal configuration omitted all sensor selection keys.

| Capture | Families | Series | Hardware including health | Uncompressed bytes |
|---|---:|---:|---:|---:|
| Previous full | 62 | 596 | 308 | 61,537 |
| Compact full | 43 | 367 | 308 | 31,608 |
| Compact minimal | 24 | 82 | 23 | 9,164 |

The full hardware series sets matched after the two metric renames and dropping empty labels. Values were sampled at different times. Minimal included six health, six system power, six inlet and five CPU average readings. All 12 failure gauges and all 12 timeout gauges showed zero in both compact captures. These are observations of this hardware and configuration, not fixed series counts.

These captures predate the two cumulative failure counters, which add two series per active node and collector.

## Migration from the previous metrics schema

- A v2 group with no explicit selection now gets three core sensors. Add `sensors: []` to preserve health-only operation. See the [catalog](../sensors.md).
- Use `polling.discovery_interval_seconds` for the full refresh interval. The previous `metadata_interval_seconds` key is accepted alone. Collective ownership checks remain fixed at 60 seconds.
- Replace `confluent_discovery_success == 0` and `confluent_group_discovery_success == 0` with `confluent_discovery_failed == 1` and `confluent_group_discovery_failed == 1`.
- Rename `confluent_average_cpu_temperature_celsius` to `confluent_cpu_average_temperature_celsius` and `confluent_board_voltage_volts` to `confluent_board_volts`.
- Remove queries for `confluent_sensor_unavailable`. Unsupported measurements are silent. Logs track stopped and resumed selectors. No node method series is exported. A configured label column is omitted if every node has an empty value.
- The compact scheduler reports pending jobs and missed deadlines summed by collector. The client retains connection gauges and error, timeout and retry counters. Use `--detailed-metrics` for per-method scheduler breakdowns and latency histograms. Both modes omit automatic creation timestamps.
