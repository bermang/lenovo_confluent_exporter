"""Translate one snapshot into Prometheus families outside the writer lock."""
from collections import Counter

from prometheus_client import CollectorRegistry
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


class PrometheusCollector:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.cfg = snapshot.cfg

    def describe(self):
        return []

    def collect(self):
        view = self.snapshot.capture()
        nodes = view.nodes
        families = {}

        def emit(name, labels, value, counter=False):
            if name not in families:
                cls = CounterMetricFamily if counter else GaugeMetricFamily
                families[name] = cls(name, self.snapshot.registry.help[name], labels=list(labels))
            families[name].add_metric(list(labels.values()), value)

        emit("confluent_sensor_conflicts", {}, view.conflicts, True)
        emit("confluent_discovery_failed", {}, int(not view.discovery_ok))
        for name, ok in view.groups.items():
            emit("confluent_group_discovery_failed", {"group": name}, int(not ok))
        emit("confluent_managed_nodes", {}, len(nodes))
        if self.cfg["health"]["enabled"] and any(g["health"] for g in self.cfg["groups"]):
            emit("confluent_unknown_health_states", {}, view.unknown, True)
        for kind, elapsed in view.durations.items():
            emit("confluent_collection_duration_seconds", {"collector": kind}, elapsed)
            emit("confluent_collection_overruns", {"collector": kind}, view.overruns[kind], True)
        # Use one consistent label layout per scrape, excluding wholly empty columns.
        columns = [(i, label) for i, label in enumerate(self.cfg["labels"])
                   if any(m["labels"][i] for m in nodes.values())]
        expired = {}
        for (node, kind), (ok, last, paths, _, failures) in view.records.items():
            expired.setdefault(kind, 0)
            labels = dict(node=node)
            labels.update((key, nodes[node]["labels"][i]) for i, key in columns)
            target = dict(labels, collector=kind)
            emit("confluent_collection_failed", target, int(not ok))
            emit("confluent_collection_timeout", target, int("timeout" in failures.values()))
            if self.cfg["version"] == 1 and kind == "health" and not ok:
                # Legacy dashboards use this explicit read-error sentinel.
                emit("health", dict(labels, state="error"), 3)
            for reason in sorted(set(failures.values())):
                emit("confluent_collection_failure_reason", dict(target, reason=reason), 1)
            if last is not None:
                emit("confluent_collection_last_success_timestamp_seconds", target, last)
            for key, (stamp, readings) in paths.items():
                if not view.fresh(node, kind, key, stamp):
                    expired[kind] += len(readings)
                    continue
                for (name, components), value in readings.items():
                    emit(name, {**labels, **dict(components)} if components else labels, value)
        for kind, count in expired.items():
            emit("confluent_expired_samples", {"collector": kind}, count)
        yield from families.values()


class Diagnostics:
    """Select exporter instrumentation without changing global Prometheus defaults."""
    def __init__(self, metrics, detailed):
        self.metrics = metrics
        self.detailed = detailed

    def collect(self):
        for family in self.metrics.collect():
            if not self.detailed:
                if family.type == "histogram":
                    continue
                if family.name.startswith("confluent_scheduler_"):
                    if family.name not in ("confluent_scheduler_jobs_pending",
                                           "confluent_scheduler_missed_deadlines"):
                        continue
                    totals = Counter()
                    for sample in family.samples:
                        if not sample.name.endswith("_created"):
                            totals[sample.labels["collector"]] += sample.value
                    cls = CounterMetricFamily if family.type == "counter" else GaugeMetricFamily
                    summary = cls(family.name, family.documentation, labels=["collector"])
                    for kind, value in totals.items():
                        summary.add_metric([kind], value)
                    yield summary
                    continue
            # A counter such as connections_created_total is still useful.
            family.samples = [s for s in family.samples if not s.name.endswith("_created")]
            yield family


def registry_for(exporter, detailed=False):
    """Combine hardware and independently sampled client/scheduler instrumentation."""
    registry = CollectorRegistry()
    registry.register(PrometheusCollector(exporter.snapshot))
    registry.register(Diagnostics(exporter.metrics, detailed))
    return registry
