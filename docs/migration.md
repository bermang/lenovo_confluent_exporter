# Moving from the standalone exporter to v2

## Choose an exporter

- To keep your current YAML and dashboard names, use the [standalone v1 exporter](../v1/README.md) with its [configuration](../v1/config.yaml) and [systemd unit](../v1/confluent_exporter.service). This copy includes fixes. The [original published files](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625) remain available.
- To use background polling and standardized metrics, install the [v2 package](install.md). Its only accepted configuration format is `version: 2`. Unversioned and v1 files stop with a validation error.

If you already use v2, remove `polling.distribution` before upgrading. The exporter now orders nodes internally using a stable hash.

Sensor polling now defaults to 60 seconds. An explicit `sensors.interval_seconds: 30` still polls every 30 seconds. Set it to 60 or omit it to use the new default. Set the scraper interval separately.

## Convert a configuration

Leave the v1 file at `/etc/confluent/exporter/config.yaml` intact. Start a separate `/etc/confluent/exporter/config.v2.yaml` from the [annotated example](config.v2.yaml).

An old file might look like this.

```yaml
groups:
  - name: compute
    sensors: [total_power, inlet_temp, health]
  - name: smms
    sensors: [health]
  - name: lab
    sensors: [cpu_power]
```

The equivalent explicit v2 selections are below.

```yaml
version: 2
collective: false

groups:
  - name: compute
    sensors: [total_power, inlet_temp]

  - name: smms
    sensors: []

  - name: lab
    health: false
    sensors: [cpu_power]
```

1. Preserve your group names, port and optional labels. Remove `health` from each sensor list. Health runs by default. Set `health: false` for groups that did not request it.
2. Use `sensors: []` for health alone. Omitting all selection keys enables total power, inlet temperature and average CPU temperature. See the [catalog](sensors.md).
3. Set `collective: true` only on collective members. The exporter reads the local identity from `/etc/confluent/cfg/myname` and falls back to the short hostname only when that file is absent. Other managers' nodes and unassigned nodes are excluded. For older v2 previews replace the entire collective mapping with a boolean. Remove any manager override.
4. Update dashboards and alert rules using the table below. Confirm the scrape target. V2 now listens on all IPv4 interfaces by default, including when an older configuration omits `listen`. Set `listen: "127.0.0.1"` before upgrading to keep local-only access. Restrict remote access to trusted scrapers.

## Update metric names

| v1 | v2 | Dashboard change |
|---|---|---|
| `total_power_watts` | `confluent_system_power_watts` | Watts |
| `cpu_energy_watts` | `confluent_cpu_power_watts` | Watts |
| `mem_power_watts` | `confluent_memory_power_watts` | Watts |
| `inlet_temp` | `confluent_inlet_temperature_celsius` | Celsius |
| `avg_cpu_temp` | `confluent_cpu_average_temperature_celsius` | Celsius |
| `dc_energy_kWh` | `confluent_dc_energy_joules` | Divide joules by 3,600,000 to display kWh |
| `health` | `confluent_hardware_health` | Keep severity codes for reported states. Replace read-error checks with the failure gauge. |

V2 omits failed readings. For failed health reads use `confluent_collection_failed{collector="health"} == 1`. For timeouts use `confluent_collection_timeout == 1`. Check scrape availability separately with Prometheus `up`.

## Validate and switch

```sh
runuser -u confluent -- /opt/lenovo-exporter/bin/lenovo-confluent-exporter --check-config -f /etc/confluent/exporter/config.v2.yaml
```

Follow the [installation guide](install.md) to install the unit. If another exporter owns the port, stop it at cutover or choose a free v2 port first. Start v2, wait for the first polls and check managed node count, health, power and failures. If you need to roll back, stop v2 and restore your previous service, target and dashboards. The v2 package does not overwrite the standalone script.
