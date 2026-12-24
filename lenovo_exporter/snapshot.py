"""Shared snapshot. No Confluent I/O on HTTP threads."""
from collections import Counter

from .sensors import Registry
from threading import Lock
import time

from prometheus_client import CollectorRegistry
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily


class Snapshot:
    def __init__(self, cfg, metrics=None):
        self.metrics = metrics if metrics is not None else CollectorRegistry()
        self.registry = Registry(cfg.get("custom_sensors"))
        self.conflicts = 0
        self.groups = {}
        self.cfg = cfg
        self.lock = Lock()
        self.nodes = {}
        self.records = {}
        self.durations = {}
        self.overruns = Counter()
        self.discovery_ok = False
        self.discovered = None
        self.unknown = 0

    def membership(self, nodes, status=None):
        with self.lock:
            self.groups = dict(status or {})
            self.discovery_ok = nodes is not None and all(self.groups.values())
            if nodes is None:
                return
            self.discovered = time.monotonic()
            self.records = {key: row for key, row in self.records.items()
                            if self.nodes.get(key[0]) == nodes.get(key[0])}
            # Keep in-flight batches valid across an unchanged metadata refresh.
            self.nodes = {n: self.nodes[n] if self.nodes.get(n) == member else member
                          for n, member in nodes.items()}

    def current(self):
        return (self.discovered is not None and time.monotonic() - self.discovered <
                2 * self.cfg["polling"]["metadata_interval_seconds"])

    def update(self, node, member, kind, ok, paths, missing=(), unknown=False,
               attempted=(), errors=()):
        # Each completed selector replaces its previous series, even when explicitly empty.
        with self.lock:
            if self.nodes.get(node) is not member:
                return
            self.unknown += int(unknown)
            key = (node, kind)
            _, last, previous, absent, failed = self.records.get(key, (False, None, {}, (), ()))
            # A successful fast poll cannot hide a failure in a slower selector.
            if kind == "sensors":
                missing = set(absent).difference(attempted) | set(missing)
                failed = set(failed).difference(attempted) | set(errors)
                ok = ok and not failed
            samples = previous.copy()
            samples.update(paths)
            self.records[key] = ok, time.time() if ok else last, samples, tuple(missing), tuple(failed)

    def conflict(self):
        with self.lock:
            self.conflicts += 1

    def finished(self, kind, elapsed, missed):
        with self.lock:
            self.durations[kind] = elapsed
            self.overruns[kind] += missed

    def describe(self):
        return []

    def collect(self):
        with self.lock:
            nodes = self.nodes if self.current() else {}
            records = self.records.copy()
            durations = self.durations.copy()
            overruns = self.overruns.copy()
            discovery_ok = self.discovery_ok and self.current()
            unknown = self.unknown
            conflicts = self.conflicts
            groups = self.groups
        families = {}

        def emit(name, labels, value, counter=False):
            if name not in families:
                cls = CounterMetricFamily if counter else GaugeMetricFamily
                families[name] = cls(name, self.registry.help[name], labels=list(labels))
            families[name].add_metric(list(labels.values()), value)

        emit("confluent_sensor_conflicts", {}, conflicts, True)
        emit("confluent_discovery_success", {}, int(discovery_ok))
        if self.metrics is not None:
            yield from self.metrics.collect()
        for name, ok in groups.items():
            emit("confluent_group_discovery_success", {"group": name}, int(ok))
        emit("confluent_managed_nodes", {}, len(nodes))
        if self.cfg["health"]["enabled"] and any(g["health"] for g in self.cfg["groups"]):
            emit("confluent_unknown_health_states", {}, unknown, True)
        for kind, elapsed in durations.items():
            emit("confluent_collection_duration_seconds", {"collector": kind}, elapsed)
            emit("confluent_collection_overruns", {"collector": kind}, overruns[kind], True)
        now = time.monotonic()
        for (node, kind), (ok, last, paths, missing, _) in records.items():
            if node not in nodes:
                continue
            labels = dict(node=node)
            labels.update(zip(self.cfg["labels"], nodes[node]["labels"]))
            target = dict(labels, collector=kind)
            emit("confluent_collection_success", target, int(ok))
            if last is not None:
                emit("confluent_collection_last_success_timestamp_seconds", target, last)
            for selector in sorted(missing):
                emit("confluent_sensor_unavailable", dict(labels, selector=selector), 1)
            for key, (stamp, readings) in paths.items():
                policy = nodes[node][kind]
                if kind == "sensors":
                    policy = policy[key]
                if now - stamp >= policy.max_age:
                    continue
                for (name, components), value in readings.items():
                    emit(name, {**labels, **dict(components)}, value)
        yield from families.values()
