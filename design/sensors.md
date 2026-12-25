# Choosing sensors in v2

Replace compute with a Confluent group or node range. With no selection keys, v2 polls total system power, inlet air temperature and average CPU temperature every 30 seconds. Hardware health runs separately every 60 seconds.

```yaml
version: 2
groups:
  - name: compute
```

## Add measurements

An explicit selection replaces the implicit three sensors. List them alongside extras to keep them. This example adds individual CPU readings and fan speeds.

```yaml
version: 2
groups:
  - name: compute
    sensors: [total_power, inlet_temp, avg_cpu_temp, cpu_temp, fan_speed]
```

For several groups, name the base set once in a profile. The exporter combines profiles, individual sensors and categories within the group, removing duplicates. Overlapping groups use the shortest interval for each selector. Here the compute group gets the three core readings, all fan speeds and power supply measurements. The smms group receives health only.

```yaml
version: 2
profiles:
  core: [total_power, inlet_temp, avg_cpu_temp]
groups:
  - name: compute
    profiles: [core]
    sensors: [psu_power]
    collect: [fans]
  - name: smms
    sensors: []
```

For a full audit use the following configuration. Large categories may add many time series and expensive BMC reads. In particular, individual fans and DIMMs accounted for 174 series on six test nodes.

```yaml
version: 2
groups:
  - name: compute
    collect: [power, temperature, fans, energy, airflow, voltage, utilization]
```

Set `health: false` within a group to skip its health checks. A global `health.enabled: false` disables all health checks. Use the [migration guide](migration.md) for old sensor lists.

## Built-in sensor catalog

Use the selector in `sensors` or its category in `collect`. Prefix metric suffixes below with `confluent_`. Columns show the number of nodes returning each metric family in a single six-node all-category scrape. The two methods were tested on different hardware, three machines each. Firmware, model and power state affect coverage. A zero here does not imply that other systems lack support.

| Category | Selector | Metric suffix | Component labels | IPMI / 3 | Redfish / 3 |
|---|---|---|---|---:|---:|
| power | `total_power` | `system_power_watts` | - | 3 | 3 |
| power | `cpu_power` | `cpu_power_watts` | - | 3 | 1 |
| power | `mem_power` | `memory_power_watts` | - | 3 | 1 |
| power | `fan_power` | `fan_power_watts` | - | 3 | 2 |
| power | `psu_power` | `psu_input_power_watts` | psu | 3 | 3 |
| power | `psu_power` | `psu_output_power_watts` | psu | 3 | 3 |
| energy | `dc_energy` | `dc_energy_joules` | - | 0 | 0 |
| temperature | `inlet_temp` | `inlet_temperature_celsius` | - | 3 | 3 |
| temperature | `avg_cpu_temp` | `cpu_average_temperature_celsius` | - | 3 | 2 |
| temperature | `cpu_temp` | `cpu_temperature_celsius` | cpu | 3 | 2 |
| temperature | `cpu_margin` | `cpu_dts_margin_celsius` | cpu | 0 | 2 |
| temperature | `exhaust_temp` | `exhaust_temperature_celsius` | - | 3 | 2 |
| temperature | `dimm_temp` | `dimm_temperature_celsius` | dimm | 1 | 2 |
| temperature | `pcie_temp` | `pcie_temperature_celsius` | slot | 2 | 0 |
| temperature | `pdb_temp` | `pdb_temperature_celsius` | sensor | 0 | 1 |
| fans | `fan_speed` | `fan_speed_rpm` | fan, rotor | 3 | 3 |
| airflow | `airflow` | `airflow_cubic_meters_per_second` | - | 3 | 1 |
| voltage | `voltage` | `cmos_battery_volts` | - | 3 | 3 |
| voltage | `voltage` | `board_volts` | rail | 1 | 0 |
| utilization | `utilization` | `cpu_utilization_ratio` | - | 1 | 2 |
| utilization | `utilization` | `memory_utilization_ratio` | - | 1 | 0 |
| utilization | `utilization` | `memory_bandwidth_utilization_ratio` | - | 0 | 2 |
| utilization | `utilization` | `pci_bandwidth_utilization_ratio` | - | 0 | 2 |

Hardware health uses `confluent_hardware_health{node,state}`. Its numeric codes are 0 for OK, 1 for warning, 2 for critical or failed, and 3 for unknown. A failed health request removes the previous state. Use `confluent_collection_failed` and `confluent_collection_timeout` for communication problems.

## Verification

```sh
python -m lenovo_exporter -f design/config.v2.yaml --check-config
python -m lenovo_exporter -f design/config.v2.yaml --diagnose-sensors
```

The first command expands the settings offline. The second makes a live raw sensor sweep and reports unmapped numeric names and conflicts. Raw sensor names and normalized paths can differ. Check the actual /metrics output for the selected observations. See [custom mappings](config.categories.yaml) for adding a site-specific scalar.

Unsupported or never-seen selectors produce no sample. A missing value is not a zero. After a selector has produced a valid reading, the exporter logs a warning once if it stops reporting on a completed read, and an informational message on recovery. This history is per node and selector, not individual component. It resets on process restart, node removal or a changed membership record. A transport failure invalidates the data and sets a failure gauge without changing support history. A 404 is retried after a full discovery refresh.
