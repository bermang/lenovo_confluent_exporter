# Lenovo Confluent Prometheus Exporter

**[v2 code walkthrough](design/WALKTHROUGH.md)** | **[v1 standalone exporter](v1/README.md)** | **[Original v1 source](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625)**

## v2 alpha

[Installation, systemd, permissions, logs and v1 compatibility](design/install.md)

Start with the minimal configuration below. Replace compute with an existing Confluent range.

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
An unversioned file retains the legacy wildcard bind unless --listen is explicit.
Do not run both services on the same port. The optional [systemd unit](lenovo-confluent-exporter.service)
expects a readable configuration at /etc/confluent/exporter/config.v2.yaml.
[Scrape behavior and benchmarks](design/exposition.md) cover freshness, ownership and snapshot consistency. Collective ownership now refreshes every 60 seconds. Remove `polling.ownership_interval_seconds` from older YAML files.
Age limits are fixed at three effective polling intervals. Remove old `max_age_seconds` and `health_max_age_seconds` settings. Failed polls remove affected measurements immediately. Replace `confluent_collection_success == 0` with `confluent_collection_failed == 1` in alert rules. See [failure reasons and expiry](design/exposition.md).

The [OpenTelemetry example](otel-collector.yaml) uses local scraping and debug output.

### Verification

Run `python -m unittest` and `python -m unittest discover -s design` from this directory.
Live testing on Confluent 4.0.4-1 covered six nodes, default health, health opt-out,
mixed sensor collection and legacy output. Server-side exclusion of unassigned nodes was verified live. Collective reassignment and timeouts
were simulated. See the [synthetic scheduler comparison through 50,000 nodes](design/benchmarks/README.md). Multi-manager failover and live fleet capacity remain unverified.
