# Install and operate v2 on a Confluent manager

The package uses Python 3.10 or newer, PyYAML, prometheus-client and the local Lenovo Confluent async client. Keep Confluent installed on the same host. The wheel does not redistribute the client. The service assumes the confluent user and group exist and the API socket is at /var/run/confluent/api.sock.

## First installation

Run as root on a manager from a clean checkout. For Ubuntu, install the matching python3-venv package first if necessary. Use an existing v2 checkout or clone with `git clone --branch v2 https://github.com/bermang/lenovo_confluent_exporter.git`. Run the remaining commands in the repository root.

```sh
python3 -m venv /opt/lenovo-exporter
/opt/lenovo-exporter/bin/python -m pip install .
/opt/lenovo-exporter/bin/python -m pip check
/opt/lenovo-exporter/bin/lenovo-confluent-exporter --version
install -d -o root -g confluent -m 0750 /etc/confluent/exporter
cfg=/etc/confluent/exporter/config.v2.yaml
if [ ! -e "$cfg" ]; then
    install -o root -g confluent -m 0640 design/config.v2.yaml "$cfg"
fi
```

Edit the configuration before starting. Replace compute with a valid local range. The [annotated example](config.v2.yaml) shows all three default sensors explicitly. Uncomment more entries under sensors to extend it. For a single compute group you can use the following file.

```yaml
version: 2
groups:
  - name: compute
```

Use `collective: true` only for an assigned collective. Unassigned nodes are excluded there. See the [sensor guide](sensors.md) to customize the defaults.

## Validate and start

```sh
runuser -u confluent -- /opt/lenovo-exporter/bin/lenovo-confluent-exporter --check-config -f /etc/confluent/exporter/config.v2.yaml
systemd-analyze verify "$PWD/lenovo-confluent-exporter.service"
install -o root -g root -m 0644 lenovo-confluent-exporter.service /etc/systemd/system/
systemctl daemon-reload
systemctl start lenovo-confluent-exporter
systemctl status lenovo-confluent-exporter --no-pager
journalctl -u lenovo-confluent-exporter -n 20 --no-pager
curl -fsS http://127.0.0.1:13101/metrics | grep -E '^confluent_(discovery_failed|managed_nodes|collection_failed|collection_timeout|system_power_watts|hardware_health)'
```

The YAML check resolves defaults offline. Startup only confirms the process started. Wait for the first hardware polls before checking coverage. For larger ranges allow one polling interval plus request time. Check the managed node count as well as failure gauges. To opt into automatic startup after successful validation, run `systemctl enable lenovo-confluent-exporter`. To end a trial, run `systemctl stop lenovo-confluent-exporter`.

## Operation

- The unit starts after confluent.service when both are scheduled. It does not start or restart Confluent. It runs as confluent with no added capabilities, a read-only filesystem view except temporary areas and restricted access to home directories. The account still has Confluent privileges. No BMC credentials are needed in the YAML.
- The example unit binds only to 127.0.0.1. The port defaults to 13101. An OpenTelemetry Collector or Prometheus on the same host can scrape it. Remote scraping requires a deliberate network configuration. The built-in endpoint uses plain HTTP without authentication.
- Logs go to the journal. Follow with `journalctl -fu lenovo-confluent-exporter`. Expect the version, address, configuration path and a discovery count. Check warnings for failed requests and sensor transitions. Health warnings and collection failures are separate metrics.
- After editing YAML, validate as the service user and run `systemctl restart lenovo-confluent-exporter`. After changing the installed unit, first run `systemctl daemon-reload`. Systemd sends SIGTERM on stop. The exporter cancels polling, closes pooled clients and shuts down HTTP. Unexpected exits restart after 10 seconds. CLI validation errors exit with status 2 and require correction.
- For a same-version rebuild from a checkout, stop the service and run `/opt/lenovo-exporter/bin/python -m pip install --force-reinstall --no-deps .`. This preserves installed runtime dependencies. Use `pip check` and the validation steps again. A normal installation with dependency resolution is preferable for releases with changed requirements.

## Legacy files

The new executable reads unversioned or version 1 YAML using the asynchronous scheduler and legacy metric mappings. Use the existing v1 group sensor lists including the explicit health selector. With version 2, health defaults on, and explicit sensor lists must omit health. Merely changing the version number in a legacy file can therefore fail validation. Keep old dashboards on legacy names until ready to migrate.

The [standalone v1 script](../v1/README.md) remains separate and reads Confluent on scrape. The [original release snapshot](https://github.com/bermang/lenovo_confluent_exporter/tree/bac8c1bd27888f86f93842a817c8239f1538f625) is preserved. The package CLI defaults to the old config.yaml path for legacy callers. The systemd unit always specifies config.v2.yaml explicitly.
