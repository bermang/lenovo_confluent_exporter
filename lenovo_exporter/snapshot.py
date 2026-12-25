"""Shared snapshot. No Confluent I/O on HTTP threads."""
from collections import Counter
import logging
from dataclasses import dataclass
from threading import Lock
import time

from .sensors import Registry


@dataclass(frozen=True)
class View:
    """Point-in-time references. Published node and selector maps are never edited."""
    now: float
    nodes: dict
    records: dict
    groups: dict
    discovery_ok: bool
    durations: dict
    overruns: dict
    unknown: int
    conflicts: int

    def fresh(self, node, kind, selector, stamp):
        policy = self.nodes[node][kind]
        if kind == "sensors":
            policy = policy[selector]
        return self.now - stamp < policy.max_age


class Snapshot:
    def __init__(self, cfg):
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

    def current(self, now=None):
        if now is None:
            now = time.monotonic()
        return (self.discovered is not None and now - self.discovered <
                2 * self.cfg["polling"]["discovery_interval_seconds"])

    def update(self, node, member, kind, ok, paths, missing=(), unknown=False,
               attempted=(), errors=(), final=True):
        # Each completed selector replaces its previous series, even when explicitly empty.
        changes = []
        with self.lock:
            if self.nodes.get(node) is not member:
                return
            self.unknown += int(unknown)
            key = (node, kind)
            _, last, previous, history, failed, failure_count, timeout_count = self.records.get(
                key, (False, None, {}, {}, {}, 0, 0))
            # Path failures invalidate readings immediately. Count only the final
            # result of this poll, before merging outstanding errors from older polls.
            if final and not ok:
                failure_count += 1
                if errors and "timeout" in errors.values():
                    timeout_count += 1
            # Only re-polled selectors can clear their previous failure.
            if kind == "health":
                attempted = ("health",)
            failures = {k: v for k, v in failed.items() if k not in attempted}
            failures.update(errors)
            ok = ok and not failures
            samples = previous.copy()
            samples.update(paths)
            for selector in failures:
                samples.pop(selector, None)
            for selector in missing:
                samples.pop(selector, None)
            # Track only selectors that have actually produced data. A communication
            # error says nothing about sensor support and cannot change this history.
            if kind == "sensors":
                history = history.copy()
                for selector in attempted:
                    if selector in failures:
                        continue
                    present = selector in samples and bool(samples[selector][1])
                    if selector in history and history[selector] != present:
                        changes.append((selector, present))
                    if present or selector in history:
                        history[selector] = present
            self.records[key] = (ok, time.time() if ok else last, samples, history,
                                 failures, failure_count, timeout_count)

        for selector, present in changes:
            logging.log(logging.INFO if present else logging.WARNING,
                        "%s sensor %s %s reporting", node, selector,
                        "resumed" if present else "stopped")

    def conflict(self):
        with self.lock:
            self.conflicts += 1

    def finished(self, kind, elapsed, missed):
        with self.lock:
            self.durations[kind] = elapsed
            self.overruns[kind] += missed

    def capture(self):
        """Pin one membership generation and one expiry cutoff under the writer lock."""
        with self.lock:
            now = time.monotonic()
            current = self.current(now)
            return View(now, self.nodes if current else {},
                        self.records.copy() if current else {}, self.groups,
                        current and self.discovery_ok, self.durations.copy(),
                        self.overruns.copy(), self.unknown, self.conflicts)
