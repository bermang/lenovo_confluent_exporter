# Lenovo Confluent Prometheus Exporter

**v2** · [Configuration](docs/config.v2.yaml) · [Sensor catalog](docs/sensors.md) · [Operations](docs/install.md) · [Code walkthrough](docs/WALKTHROUGH.md)

Monitor hardware health, power and temperatures through Lenovo Confluent 4.x. Run the exporter on the Confluent manager and scrape `/metrics` with Prometheus or the OpenTelemetry Collector.

- Collect IPMI and Redfish readings in the same group without storing BMC credentials in the exporter.
- Poll hardware in the background and serve each scrape from one consistent snapshot.
- Filter nodes by collective ownership and add labels from Confluent attributes.
- Alert separately on hardware faults and collection failures.

```mermaid
flowchart LR
    B[Managed nodes] -->|IPMI or Redfish| C[Confluent manager]
    C -->|Local API socket| E[Exporter]
    E -->|/metrics| P[Prometheus]
    E -->|/metrics| O[OpenTelemetry Collector]
```

Arrows show data flow. Either scraper can pull from the same endpoint.

**Coming from v1?** The `version: 2` field identifies the YAML format. The v2 exporter requires a new configuration. Follow the [migration guide](docs/migration.md) or keep your existing YAML and metric names with the [standalone v1 exporter](v1/README.md). The [original v1 source](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625) is also available.

## Install on a Confluent manager

For a new installation, run these commands as root on a Lenovo Confluent 4.x manager. You need Git, Python 3.10 or newer with venv support and systemd for the service.

The standard Confluent server installation includes the async Python client through the `confluent-client` package. No separate client installation is needed. The `confluent` account needs access to `/var/run/confluent/api.sock`. The pip command below installs PyYAML and prometheus-client automatically.

```sh
git clone https://github.com/bermang/lenovo_confluent_exporter.git
cd lenovo_confluent_exporter
python3 -m venv /opt/lenovo-exporter
/opt/lenovo-exporter/bin/python -m pip install .
/opt/lenovo-exporter/bin/python -m pip check

install -d -o root -g confluent -m 0750 /etc/confluent/exporter
cfg=/etc/confluent/exporter/config.v2.yaml
if [ ! -e "$cfg" ]; then
    install -o root -g confluent -m 0640 docs/config.v2.yaml "$cfg"
fi
```

Edit `/etc/confluent/exporter/config.v2.yaml`. Replace `compute` with a Confluent group or node range. This minimal file uses the same defaults as the [annotated configuration](docs/config.v2.yaml).

```yaml
version: 2
groups:
  - name: compute
```

**Before starting**, restrict TCP port 13101 to trusted scrapers. The default listener accepts connections on all IPv4 interfaces without authentication or TLS. For local access only, set `listen: "127.0.0.1"`.

## Start and verify

From the repository root, validate the YAML as the service account, then install and start the service.

```sh
runuser -u confluent -- /opt/lenovo-exporter/bin/lenovo-confluent-exporter --check-config
systemd-analyze verify "$PWD/lenovo-confluent-exporter.service"
install -o root -g root -m 0644 lenovo-confluent-exporter.service /etc/systemd/system/
systemctl daemon-reload
systemctl start lenovo-confluent-exporter
systemctl status lenovo-confluent-exporter --no-pager
journalctl -u lenovo-confluent-exporter -n 20 --no-pager
curl -fsS http://127.0.0.1:13101/metrics
```

Validation runs offline. Allow a full polling interval plus request time, then check that `confluent_managed_nodes` matches the expected count and the failure gauges are zero. To start automatically at boot, run `systemctl enable lenovo-confluent-exporter`.

After YAML changes, repeat the configuration check and run `systemctl restart lenovo-confluent-exporter`. Follow logs with `journalctl -fu lenovo-confluent-exporter`.

## Configure collection

The default group polls system power, inlet temperature and average CPU temperature every 60 seconds. Hardware health runs independently every 60 seconds and has scheduling priority.

This example keeps the defaults for `compute` and adds CPU power and fan speeds for `gpu` at a shorter interval. Replace both names with local groups.

```yaml
version: 2
listen: "0.0.0.0"
port: 13101
collective: false

labels:
  - rack
  - nodetype

health:
  enabled: true
  interval_seconds: 60

sensors:
  interval_seconds: 60
  strategy: auto

groups:
  - name: compute

  - name: gpu
    interval_seconds: 15
    sensors:
      - total_power
      - inlet_temp
      - avg_cpu_temp
      - cpu_power
      - fan_speed
```

- An explicit sensor list replaces the default three. Use `sensors: []` for health alone or `health: false` to disable health for a group. See all 18 selectors in the [sensor catalog](docs/sensors.md).
- Overlapping groups use the shortest interval for each reading. Polling spreads requests across the interval with up to 100 nodes per batch and two concurrent requests by default.
- Keep `auto` for both IPMI and Redfish. It uses targeted reads for IPMI and switches Redfish to a full sweep when a poll requests at least two raw sensors, such as `cpu_power` and `mem_power`. The three default readings use normalized paths and do not count toward that threshold. If a Redfish bulk read already contains one valid ambient reading, the exporter uses it for inlet temperature. Otherwise it requests normalized inlet temperature. System power stays normalized.
- Set `collective: true` to monitor only nodes assigned to the local manager. The exporter excludes unassigned nodes and checks ownership every 60 seconds.

See [categories and custom sensors](docs/config.categories.yaml), [profiles and intervals](docs/config.intervals.yaml) and the [IPMI and Redfish comparison](docs/benchmarks/strategies.md).

### Polling, scraping and cached readings

The exporter polls Confluent in the background. Each scrape reads one consistent snapshot from memory. This keeps scrapes fast and lets several scrapers share the same hardware reads.

**Start with a 60-second scrape interval** in Prometheus or the OpenTelemetry Collector. Sensors and health each default to 60 seconds. Set the polling intervals in the exporter and the scrape interval in the scraper.

The schedules run independently. Faster scrapes may repeat readings. Slower scrapes can miss changes because only the latest snapshot is available. If you want to see the 15-second GPU readings in the example above, shorten the scrape interval too.

A failed read removes the affected measurement immediately. If polling stalls without a reported failure, a reading expires after three of its own polling intervals (180 seconds by default).

### Batch size and concurrency

`batch_size: 100` lets one request cover up to 100 nodes. `max_concurrent_requests: 2` lets two collection requests run at once across IPMI, Redfish and other methods. Health and sensors share those two slots. A slow request can occupy one slot while another batch proceeds. This limits load on the manager without limiting how many nodes Confluent can query within a batch.

### Reusable sensor profiles

Define each list once under `profiles`, then reference it by name in each group. Replace the example groups with your local ranges.

```yaml
version: 2

profiles:
  basic: [total_power, inlet_temp, avg_cpu_temp]
  electrical: [cpu_power, mem_power, psu_power]
  thermal: [cpu_temp, dimm_temp, exhaust_temp, fan_speed]

groups:
  - name: compute
    profiles: [basic]

  - name: gpu
    profiles: [basic, electrical, thermal]
    interval_seconds: 15

  - name: management
    profiles: [basic, electrical]
    interval_seconds: 60

  - name: smms
    sensors: []
```

Here `compute` polls every 60 seconds and `smms` collects health only. To add a reading to one group, put a `sensors` list alongside its `profiles`. The exporter combines profiles, sensors and categories without duplicates. The default three readings apply only when all three selection keys are omitted.

### Listening address

The exporter must run on the Confluent manager because it connects through the local API socket. Prometheus or the OpenTelemetry Collector can run elsewhere. The `listen` setting controls only the HTTP endpoint for scrapers.

The default `0.0.0.0` accepts scrapes on all IPv4 interfaces. Point remote scrapers at the manager's reachable hostname or IP address, for example `192.0.2.10:13101`. To bind only to that management address, use these top-level settings.

```yaml
listen: "192.0.2.10"
port: 13101
```

Use an IPv4 or IPv6 address. The endpoint serves plain HTTP without authentication. Restrict access to trusted scrapers.

An explicit `--listen` overrides YAML. The supplied [systemd unit](lenovo-confluent-exporter.service) leaves the address to YAML. If your existing unit pins the address, install the updated unit and run `systemctl daemon-reload`. Restart the exporter after changes.

### Optional node labels

Every node metric includes `node`. Extra labels are off by default. For each name under `labels`, the exporter reads `custom.labels.<name>` from Confluent. The first two commands set attributes for the example above. The third displays them.

```sh
nodeattrib node01 custom.labels.rack=rack01
nodeattrib node01 custom.labels.nodetype=compute
nodeattrib node01 custom.labels.rack custom.labels.nodetype
```

Replace `node01` with your node or range. Attribute values refresh during discovery every 300 seconds by default. A label with no values across monitored nodes is omitted. Choose stable values because each change creates a new time series.

## Metrics and failures

| Metric | Meaning |
|---|---|
| `confluent_system_power_watts` | Whole-system power in watts |
| `confluent_inlet_temperature_celsius` | Inlet air temperature in degrees Celsius |
| `confluent_cpu_average_temperature_celsius` | Average CPU temperature in degrees Celsius |
| `confluent_hardware_health` | 0 OK, 1 warning, 2 critical or failed, 3 unknown |
| `confluent_collection_failed` | 1 for an outstanding collection failure, otherwise 0 |
| `confluent_collection_timeout` | 1 for an outstanding timeout, otherwise 0 |
| `confluent_collection_failures_total` | Failed polls per node and collector, including timeouts |
| `confluent_collection_timeouts_total` | Polls with at least one timeout per node and collector |
| `confluent_managed_nodes` | Number of monitored nodes |
| `confluent_discovery_failed` | 1 if discovery failed, otherwise 0 |

Example excerpt from `/metrics` with optional labels enabled.

```prometheus
confluent_system_power_watts{node="node01",nodetype="compute",rack="rack01"} 420.0
confluent_inlet_temperature_celsius{node="node01",nodetype="compute",rack="rack01"} 23.0
confluent_hardware_health{node="node01",nodetype="compute",rack="rack01",state="ok"} 0.0
confluent_collection_failed{collector="sensors",node="node01",nodetype="compute",rack="rack01"} 0.0
confluent_collection_timeout{collector="sensors",node="node01",nodetype="compute",rack="rack01"} 0.0
confluent_collection_failures_total{collector="sensors",node="node01",nodetype="compute",rack="rack01"} 3.0
confluent_collection_timeouts_total{collector="sensors",node="node01",nodetype="compute",rack="rack01"} 2.0
```

After the first poll, each node and collector reports two gauges and two counters. In the example, the sensor collector has recovered. Both gauges are zero, but three polls failed, two of them with timeouts.

Each completed poll adds at most one to each counter, even if several sensors fail. Counters retain failures between scrapes and reset on restart or when the exporter rebuilds a node's record. To find nodes with repeated failures over 15 minutes, use the following PromQL query.

```promql
increase(confluent_collection_failures_total{job="lenovo-confluent"}[15m]) > 3
```

A failed read leaves other successful readings available. See [polling and caching](#polling-scraping-and-cached-readings) for expiry rules.

Use `--detailed-metrics` for latency histograms and scheduler diagnostics. See [failure reasons and expiry](docs/exposition.md).

## Prometheus

For Prometheus on the same host, merge these entries into `prometheus.yml`.

```yaml
scrape_configs:
  - job_name: lenovo-confluent
    scrape_interval: 60s
    static_configs:
      - targets: ["127.0.0.1:13101"]

rule_files:
  - confluent.rules.yml
```

For the remote example above, use `targets: ["192.0.2.10:13101"]`.

Save the following as `confluent.rules.yml` alongside `prometheus.yml`, then validate and reload Prometheus. The first alert detects an unreachable exporter. The second detects persistent collection failures even when the exporter responds.

The remaining alerts use the hardware state reported by Confluent. Warnings and unknown states must persist for five minutes. Critical or failed hardware triggers an alert on the next rule evaluation. Unknown has its own rule because code 3 does not mean critical.

```yaml
groups:
  - name: confluent
    rules:
      - alert: ConfluentExporterDown
        expr: up{job="lenovo-confluent"} == 0
        for: 2m
      - alert: ConfluentCollectionFailed
        expr: confluent_collection_failed{job="lenovo-confluent"} == 1
        for: 2m

      - alert: ConfluentHardwareWarning
        expr: confluent_hardware_health{job="lenovo-confluent"} == 1
        for: 5m
        labels:
          severity: warning

      - alert: ConfluentHardwareCritical
        expr: confluent_hardware_health{job="lenovo-confluent"} == 2
        labels:
          severity: critical

      - alert: ConfluentHardwareUnknown
        expr: confluent_hardware_health{job="lenovo-confluent"} == 3
        for: 5m
        labels:
          severity: warning
```

## Grafana dashboards

In Grafana, use **Dashboards → New → Import** and upload either JSON file. Select the Prometheus data source, job, exporter instance and nodes.

- [Hardware overview](grafana/lenovo-confluent.json) works with the default sensors and hardware health. Collection freshness shows the 120 s and 180 s thresholds for the default polling and scraping intervals.
- [Detailed hardware](grafana/lenovo-confluent-detailed.json) shows component power, airflow, temperatures, the ten hottest DIMMs, utilization and sensor coverage. Expand the DC energy row on systems that report it.

These screenshots show 30 minutes of live readings from six nodes. Both dashboards open with a six-hour time range.

### Hardware overview

![Six nodes with one hardware warning, a recovered timeout and collection freshness thresholds](grafana/screenshots/overview.png)

<details>
<summary>Show the detailed hardware dashboard</summary>

![Power, temperatures, airflow, hottest DIMMs, sensor coverage and utilization by node](grafana/screenshots/detailed.png)

</details>

### Detailed hardware configuration

For the detailed dashboard, use this sensor list in a group. Replace `compute` with your own range.

```yaml
groups:
  - name: compute
    sensors:
      - total_power
      - inlet_temp
      - avg_cpu_temp
      - cpu_power
      - mem_power
      - fan_power
      - dc_energy
      - exhaust_temp
      - dimm_temp
      - airflow
      - utilization
```

Only reported readings contribute to totals. Use the coverage panel to see how many selected nodes supply each measurement. A missing reading is different from zero.

## OpenTelemetry

Use a Collector distribution with the Prometheus receiver. The receiver scrapes the same endpoint and passes readings into the metrics pipeline. No exporter configuration change is needed.

The [complete Collector example](otel-collector.yaml) uses the debug exporter for local testing. Replace it with your backend exporter in both the exporter definition and the metrics pipeline for production.

## How the code works

A background poller updates an in-memory snapshot. Each HTTP scrape reads one consistent view without triggering hardware requests.

| Step | Code | What happens |
|---|---|---|
| Start | [`__main__.py`](lenovo_exporter/__main__.py) and [config.py](lenovo_exporter/config.py) | Validate YAML, expand profiles, start the HTTP listener and run the poller. |
| Find nodes | [discovery.py](lenovo_exporter/discovery.py) and [policy.py](lenovo_exporter/policy.py) | Resolve ranges, filter collective ownership and merge overlapping groups. The shortest interval wins for each reading. |
| Schedule work | [scheduler.py](lenovo_exporter/scheduler.py) and [admission.py](lenovo_exporter/admission.py) | Spread batches across the interval, limit concurrent requests and give health checks priority. |
| Read hardware | [runtime.py](lenovo_exporter/runtime.py) and [transport.py](lenovo_exporter/transport.py) | Combine nodes needing the same path, reuse local Confluent connections and process partial replies. |
| Map sensors | [sensors.py](lenovo_exporter/sensors.py) | Choose named, category or bulk reads and convert readings into consistent units and component labels. |
| Serve metrics | [snapshot.py](lenovo_exporter/snapshot.py) and [exposition.py](lenovo_exporter/exposition.py) | Capture one view per scrape and render Prometheus metrics after releasing the snapshot lock. |
| Audit hardware | [diagnostics.py](lenovo_exporter/diagnostics.py) | Run a one-time raw sensor audit with `--diagnose-sensors` to identify unmapped readings and conflicts. |

To follow one measurement, look up `total_power` in [sensors.py](lenovo_exporter/sensors.py). The poller requests `normalized/total_power` and publishes `confluent_system_power_watts`. If one node times out, the next scrape omits that node's power reading and shows its timeout gauge at 1. Other nodes keep their successful readings.

For a step-by-step trace, see the [developer walkthrough](docs/WALKTHROUGH.md) and [snapshot and expiry rules](docs/exposition.md).

## Verification

Run both test suites from the repository root.

```sh
python -m unittest
python -m unittest discover -s docs
```

Live validation covered six nodes on Confluent 4.0.4. See the [benchmark notes](docs/benchmarks/README.md) for test coverage, simulations and limitations.
