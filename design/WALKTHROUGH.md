# Follow one reading from Confluent to Prometheus

Start in the repository root. These commands use local fixtures, so they work without a management server. Install the package dependencies first.

```sh
python -m lenovo_exporter --check-config -f design/config.v2.yaml
python -m unittest -v test_v2.RuntimeTests.test_unsupported_and_zero
python -m unittest -v test_v2.RuntimeTests.test_health_split_and_expiry
```

## Two clocks, one snapshot

The background tasks decide when to ask Confluent for data. Prometheus decides when to read the latest data. More scrapes do not create extra hardware requests.

```text
Configuration -> discovery -> per-node selections
                                  |
                     +------------+-----------+
                     |                        |
               Health (default 60 s)   Sensors (default 30 s)
                     |                        |
                 health.value           plan -> decode
                     |                        |
                     +-----------> Snapshot <-+
                                      |
                            HTTP /metrics scrape
```

## Trace total power

1. [Entry point](../lenovo_exporter/__main__.py) — main reads YAML, creates a private Prometheus registry, registers the hardware collector and self-metrics, starts an HTTP thread and runs the async exporter. A scrape before the first successful poll can show only diagnostics.
2. [Configuration](../lenovo_exporter/config.py) — resolve turns defaults and overrides into explicit settings. For a v2 group with only total_power, it adds health automatically. Old configuration files are rejected. See [migration](migration.md).
3. [Discovery](../lenovo_exporter/discovery.py) - Discovery.refresh builds one cache per group. Full discovery reads attributes/current. Collective membership checks use nodes/ with the same server-side manager filter as hardware calls. [Policy](../lenovo_exporter/policy.py) merges overlapping schedules. [Transport](../lenovo_exporter/transport.py) drains a connection before reuse and retries a broken read only before receiving data.
4. [Scheduler](../lenovo_exporter/scheduler.py) — build groups compatible nodes by method and intervals. Dispatcher.lane uses a deadline heap and starts only as many jobs as its worker limit permits. Job.advance skips missed periods. [Admission](../lenovo_exporter/admission.py) shares pool slots across collectors and gives queued health reads priority. [Runtime](../lenovo_exporter/runtime.py) refreshes metadata independently and combines sensor reads by path. Redfish bulk readings can satisfy a due inlet request before normalized fallback.
5. [Mapping](../lenovo_exporter/sensors.py) — plan keeps total_power on normalized/total_power. decode accepts watts, including zero. A missing value produces no sample. With v2 the resulting name is confluent_system_power_watts.
6. [Snapshot](../lenovo_exporter/snapshot.py) — update replaces each completed selector under a short lock. capture pins the current membership and a shallow copy of the record index with one monotonic timestamp. Writers replace published rows so a later update cannot change the captured version.
7. [Exposition](../lenovo_exporter/exposition.py) converts a captured view into Prometheus families outside the lock. The HTTP handler has no Confluent client. See [scrape semantics and measurements](exposition.md).

For a node called n1 and a valid reading of zero watts the result is:

```text
confluent_system_power_watts{node="n1"} 0.0
```

## Follow a failure

In [test_v2.py](../test_v2.py), set a breakpoint in test_health_split_and_expiry. Step into Exporter.health. The fixture sends a critical summary followed by a diagnostic record. Only the summary sets state. The next request fails. The failure gauge rises to one and the previous critical reading disappears immediately. The test advances the clock without waiting three minutes.

An unsupported sensor behaves differently. A node-level 404 suppresses retries for that path until the next successful metadata refresh. No per-node availability metric is emitted. A selector that previously produced data logs a warning when it stops reporting and an informational message when it recovers.

## Where to make a change

| Goal | Edit first | Check |
|---|---|---|
| Adjust default intervals | config.py | design/test_preview.py |
| Recognize a new spelling or unit | sensors.py BUILTINS and Registry.decode | test_planner_and_units |
| Change request batching | scheduler.py batches_for | test_ownership_and_overlap |
| Change timeout recovery | transport.py Pool.request | test_timeout_partial_and_reconnect |
| Change stale data policy | snapshot.py collect | test_health_split_and_expiry |

For the earlier synchronous approach, read [v1's collect method](../v1/confluent_exporter). It calls Confluent during the scrape itself.
