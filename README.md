# Lenovo Confluent Prometheus Exporter

**[v2 code walkthrough](design/WALKTHROUGH.md)** | **[v1 standalone exporter](v1/README.md)** | **[Original v1 source](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625)**

## v2 alpha

[Installation and systemd](design/install.md) | [Migrate from v1](design/migration.md)

**The v2 package requires `version: 2`.** To keep an old configuration and metric names, use the [standalone v1 exporter](v1/README.md). The [migration guide](design/migration.md) covers health selection, collective mode, dashboard queries and the energy unit change.

The [annotated configuration](design/config.v2.yaml) shows the defaults, all 18 sensor selectors and optional IPMI and Redfish overrides. For a minimal setup, replace `compute` below with an existing Confluent range.

```yaml
version: 2
groups:
  - name: compute
```

This polls total power, inlet temperature and average CPU temperature every 30 seconds, plus hardware health every 60 seconds. **For existing health-only groups, set `sensors: []` explicitly.** See the [sensor catalog and examples](design/sensors.md) for adding measurements and the [live before/after results](design/benchmarks/compact.md) for migration details.

Use `--detailed-metrics` for latency histograms and additional scheduler diagnostics. Compact metrics include one `confluent_collection_timeout` gauge per polled node and collector alongside `confluent_collection_failed`. Both show zero after a successful poll.

Choose [sensor categories and custom mappings](design/config.categories.yaml) or individual sensors. See the [Redfish tests](design/benchmarks/strategies.md) for the bulk inlet temperature comparison.

The package now uses distributed scheduling only. Remove `polling.scheduling: cycle` from existing YAML. Explicit `distributed` remains accepted. The default batch size is 100 nodes with two concurrent range requests. Existing size and concurrency overrides still apply.

For v2 Redfish nodes, a due inlet reading can reuse a single valid Ambient Temp in Celsius from an existing temperature or full bulk request. Otherwise the exporter requests normalized inlet temperature. Power stays normalized.

[Example with group intervals, strategies and reusable profiles](design/config.intervals.yaml)

The [v2 package](lenovo_exporter) runs on a Confluent 4.x management host with
Python 3.10+, the Lenovo async client and access to /var/run/confluent/api.sock.
The original single-file executable remains separate. Use [the v2 guide](design/README.md)
for settings, default-on health and migration. Change the group names in
[the example](design/config.v2.yaml) to existing local Confluent ranges.

```sh
python3 -m venv /opt/lenovo-exporter
/opt/lenovo-exporter/bin/python -m pip install .
/opt/lenovo-exporter/bin/lenovo-confluent-exporter -f design/config.v2.yaml --check-config
/opt/lenovo-exporter/bin/lenovo-confluent-exporter -f design/config.v2.yaml
```

Run the last command as the confluent account. Scrape http://127.0.0.1:13101/metrics
after the first background refresh. Use --listen with a management interface
address for a remote scraper. The endpoint serves plain HTTP without authentication.
The CLI and service both default to /etc/confluent/exporter/config.v2.yaml.
Do not run both services on the same port. The optional [systemd unit](lenovo-confluent-exporter.service)
expects a readable configuration at /etc/confluent/exporter/config.v2.yaml.
[Scrape behavior and benchmarks](design/exposition.md) cover freshness, ownership and snapshot consistency. Collective ownership now refreshes every 60 seconds. Remove `polling.ownership_interval_seconds` from older YAML files.
Age limits are fixed at three effective polling intervals. Remove old `max_age_seconds` and `health_max_age_seconds` settings. Failed polls remove affected measurements immediately. Replace `confluent_collection_success == 0` with `confluent_collection_failed == 1` in alert rules. See [failure reasons and expiry](design/exposition.md).

The [OpenTelemetry example](otel-collector.yaml) uses local scraping and debug output.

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

Run `python -m unittest` and `python -m unittest discover -s design` from this directory.
Live testing on Confluent 4.0.4-1 covered six nodes, default health, health opt-out,
mixed sensor collection and timeout recovery. Server-side exclusion of unassigned nodes was verified live. Collective reassignment and timeouts
were simulated. See the [synthetic scheduler comparison through 50,000 nodes](design/benchmarks/README.md). Multi-manager failover and live fleet capacity remain unverified.
