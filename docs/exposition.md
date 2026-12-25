# Prometheus exposition

## From a poll to a scrape

1. [Runtime](../lenovo_exporter/runtime.py) invalidates failed selectors when each path finishes and publishes successful results together per node at batch completion. It passes the membership object it polled, so an in-flight response cannot restore a departed node.
2. [Snapshot](../lenovo_exporter/snapshot.py) replaces the row and its selector index on update. Treat all published maps as read-only. A scrape takes a shallow copy of the row index and retains the membership map, group status and a single monotonic cutoff. Polls for different nodes can have different ages.
3. [Exposition](../lenovo_exporter/exposition.py) builds new metric families from this view outside the lock. Pool and scheduler counters are collected independently. Serializing and compressing a response never requires the snapshot lock.
4. [The entry point](../lenovo_exporter/__main__.py) serves the private registry at /metrics. Polling continues independently of HTTP requests.

## Interpreting a missing value

A failed request removes the affected measurements at the next snapshot capture. A timeout after 98 of 100 nodes respond invalidates the two unanswered nodes for that path. Other paths and collectors remain independent. A successful empty result removes its old measurement and reports unavailability. Zero remains a valid reading.

If polling stalls without reporting a failure, readings expire at three times the effective interval. The default limit is 180 seconds for both sensors and health. There is no configurable age override.

- `confluent_collection_failed` is one while any attempted selector is failing and zero on recovery. A successful fast selector cannot clear a slower selector's failure.
- `confluent_collection_failures_total` counts completed polls with at least one failed read per node and collector. `confluent_collection_timeouts_total` counts the subset with at least one timeout. A poll can fail on multiple paths and adds at most one to each counter. A partial batch counts only affected nodes. Previously outstanding failures do not count again when unrelated sensors succeed.
- Gauges change as soon as a path fails. Counters update at poll completion, remain after recovery and survive unchanged discovery refreshes. They reset on process restart or when a node's membership record is removed or replaced.
- `confluent_collection_failure_reason` is one for each active reason. It disappears on recovery. Reasons are timeout (client deadline or Confluent 504), connection (exporter to Confluent), credentials (502), unavailable (503), missing_response (empty result for a node in a completed stream), node_error and request. No exception text becomes a label. A sensor 404 is an unavailable selector.
- Use `confluent_collection_failed == 1` for alerts with a stable node and collector identity. Use `confluent_collection_timeout == 1` for timeout diagnostics. An alert duration can suppress transient failures. Current gauges can miss failures that recover between scrapes. Separate client request counters include `confluent_client_request_timeouts_total` for local deadlines and `confluent_client_connection_errors_total` for connection attempts. A range timeout can affect multiple nodes. Individual target errors are distinct from these transport counters.
- `confluent_collection_last_success_timestamp_seconds` is Unix time for the last successful collection of due work. It does not establish the freshness of all individual sensors.
- Missing selectors are omitted. See [sensor history](sensors.md) for transition logging.
- `confluent_expired_samples` counts suppressed cached hardware series by collector. A selector with two CPUs can contribute two. This gauge decreases on recovery or membership removal. It can be absent before a collector has records.
- A manager checks ownership every 60 seconds in collective mode. A full refresh on the same deadline replaces the check. Requests always use the manager filter. Removal takes effect for snapshots captured after reconciliation. A failed collective group lookup drops its membership. If discovery stops, the whole snapshot ages out after twice the metadata interval.

## Compact diagnostics

For current dashboards use `max by (job, instance, node) (confluent_collection_timeout)`. Both failure and timeout gauges begin on the first completed poll and show zero when healthy. A node awaiting its first observation has no status yet. Missing targets require separate discovery and scrape checks. See the [comparison](benchmarks/compact.md).

## Measurement on ctr01 before compact diagnostics

Run `.venv/bin/python -m tools.benchmark_scrape` from the checkout. The [results](benchmarks/scrape.csv) use seven timed uncompressed renders after warmup. Each synthetic node has one rack label, power, inlet, two CPU values, health and four collection diagnostics. Capture time is measured separately. The render includes its own capture. HTTP transfer, compression, scheduler and pool instrumentation are excluded.

At 2,000 nodes, the median capture was 47.3 microseconds. Rendering 18,007 samples took a median 131.4 ms and generated 1,447,315 bytes. Wider profiles increase series count. In a separate live test, five parallel loopback scrapes each returned 270 samples across six nodes. The Confluent request counter stayed at seven.

## OpenTelemetry

The [example](../otel-collector.yaml) uses the [Collector Prometheus receiver](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/main/receiver/prometheusreceiver/README.md) on the same host and sends results to the debug exporter. Its 60-second scrape interval matches the default polling intervals but can miss intermediate updates from faster groups. Shorten it when those updates matter. Scraping faster does not change hardware polling. There is no native OTLP sender. A future adapter can reuse Snapshot.capture and View.fresh, with explicit mappings for metric types, units and attributes.
