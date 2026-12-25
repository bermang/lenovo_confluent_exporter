# Lenovo Confluent exporter v2 design

Status — v2 alpha implemented in [lenovo_exporter](../lenovo_exporter). The original single-file script accepts only v1 YAML.
V2 spreads batches from startup and prioritizes hardware health. See the [scheduler comparison](benchmarks/README.md).
When collective mode is enabled, Confluent filters each range by manager and the exporter also checks ownership in metadata. Missing assignments are excluded.

## Default measurements

V2 collects total power, inlet and average CPU temperature every 30 seconds and hardware health every 60 seconds by default. See the [sensor catalog](sensors.md).

```yaml
version: 2
groups:
  - name: compute
```

An explicit sensors, profiles or collect entry replaces the implicit sensor set. Use `sensors: []` for health only. Health remains enabled. Set health: false on a group to opt that group out. The global health.enabled switch defaults to true and false disables health everywhere, even for groups requesting it explicitly. A disabled group with no sensors contributes no work. Reject configurations with no active collectors.

Use [the example](config.v2.yaml) for explicit defaults, optional sensors and commented examples of health-only and mixed-method groups. From the repository root, with PyYAML installed, run:

```sh
python design/preview.py v1/config.yaml
python design/preview.py design/config.v2.yaml
python -m unittest discover -s design
```

The preview validates YAML and resolves defaults offline. It cannot verify live membership or supported hardware. Unversioned and version 1 files preserve explicit health entries in each sensor list. In v2 health moves to a group boolean. When migrating a group that omitted health, explicitly set health: false to preserve that choice. A legacy health token in a v2 list is rejected.

| Legacy series | v2 series | Conversion |
|---|---|---|
| health | confluent_hardware_health | Same severity codes, separate poll success |
| total_power_watts | confluent_system_power_watts | W |
| cpu_energy_watts | confluent_cpu_power_watts | W |
| mem_power_watts | confluent_memory_power_watts | W |
| inlet_temp | confluent_inlet_temperature_celsius | Celsius |
| avg_cpu_temp | confluent_cpu_average_temperature_celsius | Celsius |
| dc_energy_kWh | confluent_dc_energy_joules | Multiply kWh by 3,600,000 |

## Polling intervals and reusable sensor profiles

See [the mixed interval example](config.intervals.yaml). Check the effective group settings locally with
`python -m lenovo_exporter --check-config -f design/config.intervals.yaml`. This expands profiles before node discovery. Actual overlaps are resolved against Confluent group membership at runtime.

| Global key | Group override | Default |
|---|---|---|
| sensors.interval_seconds | interval_seconds | 30 |
| sensors.strategy | strategy | auto |
| health.enabled | health | true, subject to the global switch |
| health.interval_seconds | health_interval_seconds | 60 |

- Times are positive whole seconds. The stale limit is always three times the effective interval. A failed read invalidates its samples immediately.
- Define profiles as a mapping of names to sensor lists. A group combines its profiles and inline sensors, keeping one copy of each selector. YAML merge keys are rejected. Profiles and group overrides require version 2.
- Each node and selector uses the shortest matching interval, together with that group's strategy and age. The first group wins ties. Health follows the shortest enabled health interval independently. A group opting out of health cannot disable another group's request.
- For a member of both compute and priority in the example, total power runs every 15 seconds, temperatures every 30 seconds and health every 30 seconds. Default ages are 45, 90 and 90 seconds respectively.
- Each collector uses monotonic deadlines. Selectors due together can share a request. A bulk response may contain extra readings, but only due selectors update their timestamps. Long requests can delay another deadline in the same collector. Missed repeats are coalesced. Hardware caches may outlive a short polling interval.
- The failure gauge stays at one until failed selectors recover. The last success timestamp records a successful poll of the due set with no pending failures. It does not measure the age of every sensor.

## Collective ownership and connection settings

```yaml
version: 2
collective: true
polling:
  discovery_interval_seconds: 300
  idle_timeout_seconds: 300
groups:
  - name: compute
    sensors: [total_power, inlet_temp]
```

- The default is standalone mode. The existing boolean collective switch works with both config versions. In v2, use `collective: {enabled: true, manager: ctr01}` to specify a manager explicitly. Otherwise read /etc/confluent/cfg/myname. Only a missing file permits the short hostname fallback, with a warning. Empty, malformed or unreadable identities prevent collection. The name must match the Confluent attribute exactly.
- In collective mode every discovery, health and sensor range uses `(<range>)@collective.manager==<manager>`. Parentheses apply the intersection to the entire expression. No unfiltered retry occurs. Unassigned nodes are excluded. An empty local assignment produces a warning, a zero managed node gauge and no hardware samples.
- Collective ownership checks run every 60 seconds on a fixed timer. Standalone exporters skip them. Remove the former polling.ownership_interval_seconds key from old configurations.
- Full refresh reads attributes/current per group. Between full refreshes, ownership checks read only nodes/ and request metadata for newly owned nodes. Coincident deadlines run one full refresh. Existing series disappear at the next successful reconciliation or earlier sample expiry. A hardware request is filtered again even if cached membership is older. New members start on their next scheduled poll.
- Failures are tracked independently in confluent_group_discovery_failed{group}. An unsuccessful collective lookup drops the affected group until ownership can be confirmed. In standalone mode a failed refresh can reuse a group's last good metadata for up to two metadata periods. Other groups continue. A partial discovery sets confluent_discovery_failed to one.
- Positive integer seconds are required. The request timeout covers one read including at most one reconnect after a broken connection before the first response. Timeouts, partial responses and application errors are never replayed. Expired idle clients are closed before reuse and by a periodic cleanup task.
- Under the confluent_client_ prefix, use connections_active, connections_idle and requests_waiting for concurrency. With --detailed-metrics the queue_duration_seconds and request_duration_seconds histograms separate waiting from service time. Watch connections_created_total, retries_total, request_timeouts_total and connection_errors_total for churn. No node or range labels are added to pool metrics.

## Runtime boundaries

1. **Configuration and membership.** Load once at startup. Resolve group names through Confluent using bulk attributes/current reads. In collective mode, filter returned members by local collective.manager before scheduling. Keep only membership, method, ownership and requested custom.labels.* values. Refresh every 300 s. Remove departed nodes immediately on successful refresh. Apply the per-group failure policy above.
2. **Planner.** Union sensor selections per node. Include a node in health when any matching group requests it and global health is enabled. Poll once per node per path per cycle. Keep group labels off hardware series. Group work by method and requested paths. Keep nodes with unknown methods eligible for health and report explicit failures.
3. **Transport.** Use confluent.asynclient.Command over the local socket. Start with batches of 100 nodes and two concurrent requests total. Confluent already fans out by node. One active response stream per connection. Consume through completion, discard the connection on timeout or cancellation. Use a 20 s deadline per range request. Retain valid responses from other nodes when one fails.
4. **Scheduler.** Independent monotonic clocks for health and sensors. Start health immediately. Start the health task first and limit pending batches per collector. Coalesce missed ticks, avoid overlapping work for the same node and collector, and report overruns. Retry on the next cycle. The defaults are initial tuning choices, not fleet capacity estimates.
5. **Snapshots.** Publish immutable per-node updates per collector as responses complete. Retain timestamps per reading so partial updates cannot refresh missing values. Serve /metrics on port 13101 from memory. Prometheus and the OpenTelemetry Prometheus receiver share this endpoint. Scrapes never initiate Confluent calls.

## Health contract

Read /noderange/<range>/health/hardware once per health cycle. Extract health.value from databynode. A later sensors-only diagnostic record must not overwrite the summary. Do not emit free-form messages as labels. Accept ok, warning, critical, failed and unknown. Map unexpected states to unknown and count them. A transport error, missing summary or node error is a failed poll, separate from a reported hardware state.

| Metric | Meaning |
| confluent_expired_samples{collector} | Current number of hardware samples suppressed by the age limit |
|---|---|
| confluent_hardware_health{node,state} | One current sample per node with the original severity codes, ok 0, warning 1, critical or failed 2, unknown 3 |
| confluent_collection_timeout{node,collector} | One during a pending timeout failure and zero after recovery |
| confluent_collection_failed{node,collector} | One while any selector has a failure, otherwise zero |
| confluent_collection_failure_reason{node,collector,reason} | One per active failure category |
| confluent_collection_last_success_timestamp_seconds{node,collector} | Unix time of last successful retrieval, absent until first success |
| confluent_collection_duration_seconds{collector} | Duration of last completed batch or metadata refresh |
| confluent_collection_overruns_total{collector} | Intervals skipped during collection |

Use collector="health" or "sensors". Apply configured node labels consistently to node metrics. Remove the previous health measurement when the poll fails. Keep failure diagnostics visible. Disablement removes the collector's series. Alert on collection failures and freshness separately from hardware severity. A known critical node must not appear healthy after a timeout.

## Sensor selection

A v2 group accepts any combination of profiles, sensors and collect. The union is deduplicated before overlapping groups are resolved. A category selects known metrics, including every matching component and any custom definitions in that category. It never generates arbitrary labels from unknown sensor names.

```yaml
version: 2
groups:
  - name: compute
    collect: [power, temperature, fans]
    sensors: [airflow]
```

| collect entry | Built-in selectors |
|---|---|
| power | total_power, cpu_power, mem_power, fan_power, psu_power |
| temperature | inlet_temp, avg_cpu_temp, cpu_temp, cpu_margin, exhaust_temp, dimm_temp, pcie_temp, pdb_temp |
| fans | fan_speed |
| voltage | voltage |
| utilization | utilization |
| airflow | airflow |
| energy | dc_energy |

Categories describe output. The strategy controls the requests. For example, airflow requires all/all even on IPMI. Avoid it on short intervals when sweep cost is high.

See [config.categories.yaml](config.categories.yaml) for custom_sensors. Each key defines one scalar selector. Match is a literal, case-insensitive full name. The trimmed unit must match exactly. Values pass through without conversion, so choose a metric suffix appropriate for the unit. Supply a unique metric without the confluent_ prefix and a description for HELP. Built-in name/unit mappings, reserved metrics and duplicate definitions are rejected. A custom definition in an existing category joins groups selecting that category. To restrict it to specific groups, select sensors individually.

Run a one-shot audit on the configured nodes, respecting collective ownership:

```sh
python -m lenovo_exporter -f design/config.categories.yaml --diagnose-sensors
```

This triggers a full sensor sweep even for health-only groups. It returns JSON with numeric readings that have no recognized name/unit pair or collide, without exporting them as labels. Null readings are skipped. A failed discovery or incomplete request exits nonzero. An unmapped name alone does not indicate a failed API call. In normal operation the exporter drops conflicting series and increments confluent_sensor_conflicts_total. The bounded cache holds up to 2048 name/unit matches per registry. It never caches numeric measurements.

## Sensor contract

The built-in definitions are in [sensors.py](../lenovo_exporter/sensors.py). They select output families, independent of how many extra readings a bulk request returns. psu_power includes input and output. voltage includes board and CMOS readings. utilization includes only supported, explicitly scaled ratios. Never infer missing values, substitute zero, export inventory or contact BMCs directly.

| Strategy | Planned behavior |
|---|---|
| auto | Targeted IPMI. Redfish full sweep for multiple validated raw families, targeted for single readings. Other methods use targeted paths when known. |
| targeted | Normalized total power, inlet and average CPU temperature. Named paths for individual components where supported. Use a category for repeating components without established names. |
| category | Read only needed categories, such as power/all and temperature/all. |
| full | Read all/all once and filter by configured families. |

All strategies keep total_power and avg_cpu_temp on normalized paths. For v2 Redfish nodes, if inlet_temp is due alongside temperature/all or all/all, reuse one finite Ambient Temp reading in Celsius. Missing, duplicate, invalid or failed bulk results fall back to normalized/inlet_temp for the affected nodes. An inlet-only request never adds a bulk read. IPMI and legacy mappings retain normalized inlet. See [live comparisons](benchmarks/strategies.md). Energy remains separate and does not contribute to the Redfish bulk threshold. A required power/all absorbs redundant CPU and memory power requests, and all/all absorbs other raw category requests when due on the same node. Omit unnecessary bulk work if all requested fields require normalized paths. Cache unsupported paths per node until metadata refresh. Allow supported nodes to succeed independently. A completed request with an explicit unsupported sensor is distinct from a communication failure. Log changes in reporting for previously observed sensors. Keep valid zeros, skip nulls and unknown units. Expire stalled samples after three polling periods, removing explicitly unavailable readings immediately. Use only stable component labels and reject collisions. CPU temperature excludes DTS margins. Keep memory bandwidth separate from memory use.

## Migration and acceptance

The v2 namespace uses confluent_ prefixes. For legacy files preserve the original metric names and units, including cpu_energy_watts, dc_energy_kWh and health. Preserve legacy state=error with code 3 on failed health reads. Use the migration table above to update dashboards. No native OTLP sender is required.

Before deployment test overlapping groups, collective reassignment, health-only operation, split health records, timeout mid-stream, stale expiry, zero values and duplicate samples. Compare normalized versus raw readings on each supported model before allowing bulk substitutions. Replay captured sensor responses and compare old and new output. Benchmark mixed ranges and tune batch size and concurrency under realistic load.
