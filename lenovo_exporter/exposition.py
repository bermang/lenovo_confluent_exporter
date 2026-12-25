"""Translate one snapshot into Prometheus families outside the writer lock."""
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
        emit("confluent_discovery_success", {}, int(view.discovery_ok))
        for name, ok in view.groups.items():
            emit("confluent_group_discovery_success", {"group": name}, int(ok))
        emit("confluent_managed_nodes", {}, len(nodes))
        if self.cfg["health"]["enabled"] and any(g["health"] for g in self.cfg["groups"]):
            emit("confluent_unknown_health_states", {}, view.unknown, True)
        for kind, elapsed in view.durations.items():
            emit("confluent_collection_duration_seconds", {"collector": kind}, elapsed)
            emit("confluent_collection_overruns", {"collector": kind}, view.overruns[kind], True)
        expired = {}
        for (node, kind), (ok, last, paths, missing, failures) in view.records.items():
            expired.setdefault(kind, 0)
            labels = dict(node=node)
            labels.update(zip(self.cfg["labels"], nodes[node]["labels"]))
            target = dict(labels, collector=kind)
            emit("confluent_collection_failed", target, int(not ok))
            if self.cfg["version"] == 1 and kind == "health" and not ok:
                # Legacy dashboards use this explicit read-error sentinel.
                emit("health", dict(labels, state="error"), 3)
            for reason in sorted(set(failures.values())):
                emit("confluent_collection_failure_reason", dict(target, reason=reason), 1)
            if last is not None:
                emit("confluent_collection_last_success_timestamp_seconds", target, last)
            for selector in sorted(missing):
                emit("confluent_sensor_unavailable", dict(labels, selector=selector), 1)
            for key, (stamp, readings) in paths.items():
                if not view.fresh(node, kind, key, stamp):
                    expired[kind] += len(readings)
                    continue
                for (name, components), value in readings.items():
                    emit(name, {**labels, **dict(components)} if components else labels, value)
        for kind, count in expired.items():
            emit("confluent_expired_samples", {"collector": kind}, count)
        yield from families.values()


def registry_for(exporter):
    """Combine hardware and independently sampled client/scheduler instrumentation."""
    registry = CollectorRegistry()
    registry.register(PrometheusCollector(exporter.snapshot))
    registry.register(exporter.metrics)
    return registry
