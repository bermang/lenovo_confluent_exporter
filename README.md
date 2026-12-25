# Lenovo Confluent Prometheus Exporter

Collect hardware health and sensor readings from a Lenovo Confluent 4.x manager and expose them at `/metrics` for Prometheus or the OpenTelemetry Collector.

**v2 alpha** · [Installation and systemd](design/install.md) · [Annotated configuration](design/config.v2.yaml) · [Sensor catalog](design/sensors.md) · [Code walkthrough](design/WALKTHROUGH.md)

The v2 package requires `version: 2`. See the [migration guide](design/migration.md) to update an existing installation. To keep your current YAML and metric names, use the [standalone v1 exporter](v1/README.md) or the [original v1 source](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625).

## Quick start

Run the exporter on a Confluent manager with Python 3.10 or newer, the Lenovo async client and access to `/var/run/confluent/api.sock`. From the repository root, run the following as root for a new installation.

```sh
python3 -m venv /opt/lenovo-exporter
/opt/lenovo-exporter/bin/python -m pip install .
```

Create `/etc/confluent/exporter/config.v2.yaml` and make it readable by the `confluent` account. Replace `compute` with a Confluent group or node range.

```yaml
version: 2
groups:
  - name: compute
```

By default, the exporter polls system power, inlet temperature and average CPU temperature every 30 seconds. Hardware health runs every 60 seconds. For health alone, set `sensors: []` on the group.

Validate the file and start the exporter in the foreground.

```sh
runuser -u confluent -- /opt/lenovo-exporter/bin/lenovo-confluent-exporter --check-config
runuser -u confluent -- /opt/lenovo-exporter/bin/lenovo-confluent-exporter
```

After the first poll, check the endpoint from another terminal.

```sh
curl -fsS http://127.0.0.1:13101/metrics
```

The listener defaults to loopback and serves plain HTTP without authentication. For remote scraping, choose a management address with `--listen` and restrict access. See the [systemd unit](lenovo-confluent-exporter.service) and [OpenTelemetry example](otel-collector.yaml). Only one service can use the same address and port.

## Optional node labels

Every node metric includes `node`. To group readings by rack or node type, set the corresponding attributes in Confluent. Replace `node01` with your node or range. The first two commands set values and the third displays them.

```sh
nodeattrib node01 custom.labels.rack=rack01
nodeattrib node01 custom.labels.nodetype=compute
nodeattrib node01 custom.labels.rack custom.labels.nodetype
```

Add the label names at the top level of the YAML, alongside `groups`. Leave off the `custom.labels.` prefix.

```yaml
labels:
  - rack
  - nodetype
```

Restart the exporter after changing the YAML. A power reading might then look like this.

```prometheus
confluent_system_power_watts{node="node01",nodetype="compute",rack="rack01"} 420.0
```

The exporter refreshes attribute values during discovery, every 300 seconds by default. A label with no values across the monitored nodes is omitted. Choose stable attributes because changing a label value creates a new time series.

## Collection settings

- **Sensors.** The [annotated YAML](design/config.v2.yaml) lists all 18 selectors. Explicit selections replace the default three. Combine [categories and custom mappings](design/config.categories.yaml) with [profiles and group intervals](design/config.intervals.yaml).
- **IPMI and Redfish.** `auto` chooses a strategy per node. A Redfish bulk read can supply inlet temperature when it contains one valid ambient reading. Otherwise the exporter requests normalized inlet temperature. System power stays normalized. See the [live comparison](design/benchmarks/strategies.md).
- **Polling.** Distributed polling uses batches of up to 100 nodes and two concurrent requests by default. Both limits can be overridden per method.
- **Collectives.** Set `collective: true` to monitor only nodes assigned to the local manager. Unassigned nodes are excluded. Ownership is checked every 60 seconds.

## Monitoring and failures

After the first poll, each node and collector has two gauges. `confluent_collection_failed` reports an outstanding failure and `confluent_collection_timeout` reports a timeout. Both are zero when healthy.

A failed read removes the affected measurement immediately. If polling stalls, a reading expires after three of its polling intervals. Use `--detailed-metrics` for latency histograms and additional scheduler diagnostics. See [failure reasons and expiry](design/exposition.md) and the [compact metrics comparison](design/benchmarks/compact.md).

When upgrading from an earlier v2 alpha, remove `polling.scheduling`, `polling.ownership_interval_seconds`, `max_age_seconds` and `health_max_age_seconds`. Replace `confluent_collection_success == 0` with `confluent_collection_failed == 1` in alert rules.

## How the code works

The exporter runs two independent jobs. A background poller reads Confluent and updates an in-memory snapshot. The HTTP server answers each scrape from that snapshot, so opening a dashboard does not trigger another hardware read.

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

For a step-by-step trace, see the [developer walkthrough](design/WALKTHROUGH.md) and [snapshot and expiry rules](design/exposition.md).

## Verification

Run both test suites from the repository root.

```sh
python -m unittest
python -m unittest discover -s design
```

Live tests on Confluent 4.0.4 covered six nodes, mixed sensor collection, health polling and exclusion of unassigned nodes. Reassignment and timeouts were simulated. See the [benchmarks](design/benchmarks/README.md) for results and assumptions. Multi-manager failover and live fleet capacity remain unverified.
