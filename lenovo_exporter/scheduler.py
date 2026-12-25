"""Distributed batch deadlines. No per-node tasks or timers."""
import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
import hashlib
import heapq
from itertools import zip_longest
import logging
import math

from prometheus_client import Gauge, Histogram, Counter

from .admission import method_context


def method_of(member):
    method = member["method"]
    return method if method in ("ipmi", "redfish") else "other"


def ordered(nodes, cfg):
    mode = cfg["polling"]["distribution"]
    if mode == "sorted":
        return sorted(nodes)

    def digest(name):
        return hashlib.blake2s(name.encode(), digest_size=8).digest(), name

    names = sorted(nodes, key=digest)
    if mode != "rack":
        return names
    index = cfg["labels"].index("rack")
    racks = defaultdict(list)
    for name in names:
        racks[nodes[name]["labels"][index]].append(name)
    return [n for row in zip_longest(*racks.values()) for n in row if n is not None]


def options(cfg, method):
    settings = cfg["polling"]
    override = settings["methods"].get(method, {})
    size = override.get("batch_size", settings["batch_size"])
    limit = settings["max_concurrent_requests"]
    return size, min(limit, override.get("max_concurrent_requests", limit))


def batches_for(cfg, method, members):
    """Split a method group using its configured order and batch limit."""
    size, _ = options(cfg, method)
    names = ordered(members, cfg)
    return [{n: members[n] for n in names[i:i + size]}
            for i in range(0, len(names), size)]


@dataclass
class Job:
    batch: dict
    deadlines: dict

    def next(self):
        return min(self.deadlines.values())

    def advance(self, due, now):
        missed = 0
        for period in due:
            skipped = int(max(0, now - self.deadlines[period]) // period)
            self.deadlines[period] += (skipped + 1) * period
            missed += skipped
        return missed


def build(cfg, nodes, epoch):
    """Batch compatible policies, then stripe deadlines over each period."""
    groups = defaultdict(dict)
    for name, member in nodes.items():
        method = method_of(member)
        if member["health"]:
            groups["health", method, (member["health"].interval,)][name] = member
        periods = tuple(sorted({p.interval for p in member["sensors"].values()}))
        if periods:
            groups["sensors", method, periods][name] = member

    lanes = defaultdict(list)
    spread = cfg["polling"]["startup_spread_seconds"]
    for (kind, method, periods), members in sorted(groups.items()):
        batches = batches_for(cfg, method, members)
        lanes[kind, method].append((periods, batches))

    # A single batch per lane has no backlog to smooth. Keep health
    # first, but avoid waiting half a polling interval for first readings.
    if spread is None and all(len(groups) == 1 and len(groups[0][1]) == 1
                              for groups in lanes.values()):
        spread = 1

    for kind in ("health", "sensors"):
        keys = [key for key in lanes if key[0] == kind]
        for rank, key in enumerate(keys):
            cohorts = lanes[key]
            shift = (rank + (0.5 if kind == "sensors" else 0)) / len(keys)
            jobs = []
            for cohort, (periods, batches) in enumerate(cohorts):
                offset = (cohort + shift) / len(cohorts)
                for i, batch in enumerate(batches):
                    fraction = (i + offset) / len(batches)
                    deadlines = {}
                    for period in periods:
                        window = min(period, spread or period)
                        shortest = periods[0]
                        # Align slower multiples with a fast tick to combine reads.
                        if period % shortest == 0 and window >= shortest:
                            phase = (i % (window // shortest) + fraction) * shortest
                        else:
                            phase = fraction * window
                        deadlines[period] = epoch + phase
                    jobs.append(Job(batch, deadlines))
            yield key, jobs


class Stats:
    def __init__(self, registry):
        labels = ("collector", "method")
        prefix = "confluent_scheduler_"

        def metric(cls, name, help_text, **kwargs):
            return cls(prefix + name, help_text, labels, registry=registry, **kwargs)

        self.pending = metric(Gauge, "jobs_pending", "Due batches waiting for a worker.")
        self.running = metric(Gauge, "jobs_running", "Batches assigned to workers.")
        self.missed = metric(Counter, "missed_deadlines", "Batch interval deadlines skipped.")
        self.batches = metric(Counter, "batches", "Completed batch attempts.")
        self.nodes = metric(Counter, "nodes_polled", "Nodes scheduled in batch attempts.")
        buckets = (.001, .01, .1, .5, 1, 2, 5, 10, 20, 30, 60, 120, 300)
        self.lag = metric(Histogram, "lag_seconds", "Seconds from deadline to worker dispatch.",
                          buckets=buckets)
        self.duration = metric(Histogram, "batch_duration_seconds", "Batch seconds including pool waits.",
                               buckets=buckets)
        self.capacity = metric(Gauge, "capacity_ratio",
                               "Estimated lane worker demand divided by lane concurrency, including waits.")

class Dispatcher:
    def __init__(self, exporter):
        self.exporter = exporter
        self.stats = Stats(exporter.snapshot.metrics)
        self.changed = asyncio.Event()

    async def execute(self, key, job, due):
        loop = asyncio.get_running_loop()
        kind, method = key
        token = method_context.set(method)
        start = loop.time()
        self.stats.lag.labels(*key).observe(max(0, start - job.next()))
        snapshot = self.exporter.snapshot
        try:
            batch = {n: m for n, m in job.batch.items() if snapshot.nodes.get(n) is m}
            if batch and snapshot.current():
                self.stats.nodes.labels(*key).inc(len(batch))
                if kind == "health":
                    await self.exporter.health(batch)
                else:
                    await self.exporter.sensors(batch, due)
        except Exception:
            logging.exception("Failed %s %s batch", method, kind)
        finally:
            method_context.reset(token)
        elapsed = loop.time() - start
        missed = job.advance(due, loop.time())
        self.stats.missed.labels(*key).inc(missed)
        self.stats.duration.labels(*key).observe(elapsed)
        self.stats.batches.labels(*key).inc()
        snapshot.finished(kind, elapsed, missed)
        return elapsed

    async def lane(self, key, jobs):
        """Run one bounded queue per collector and method, with shared pool admission."""
        loop = asyncio.get_running_loop()
        _, limit = options(self.exporter.cfg, key[1])
        pending = self.stats.pending.labels(*key)
        running = self.stats.running.labels(*key)
        capacity = self.stats.capacity.labels(*key)
        heap = [(job.next(), i) for i, job in enumerate(jobs)]
        heapq.heapify(heap)
        ready = deque()
        busy = {}
        load = [0.0] * len(jobs)
        demand = 0.0
        stop = asyncio.create_task(self.changed.wait())
        try:
            while not self.changed.is_set():
                now = loop.time()
                while heap and heap[0][0] <= now:
                    ready.append(heapq.heappop(heap)[1])
                while ready and len(busy) < limit:
                    i = ready.popleft()
                    job = jobs[i]
                    due = {p for p, tick in job.deadlines.items() if tick <= now}
                    busy[asyncio.create_task(self.execute(key, job, due))] = i
                pending.set(len(ready))
                running.set(len(busy))
                delay = max(0, heap[0][0] - now) if heap else None
                done, _ = await asyncio.wait([stop, *busy], timeout=delay,
                                             return_when=asyncio.FIRST_COMPLETED)
                for task in done - {stop}:
                    i = busy.pop(task)
                    cost = task.result() / min(jobs[i].deadlines)
                    demand += cost - load[i]
                    load[i] = cost
                    capacity.set(max(0, demand / limit))
                    heapq.heappush(heap, (jobs[i].next(), i))
            # Finish admitted work before rebuilding. Preserve absolute deadlines.
            if busy:
                await asyncio.gather(*busy)
        finally:
            stop.cancel()
            for task in busy:
                task.cancel()
            await asyncio.gather(stop, *busy, return_exceptions=True)
            pending.set(0)
            running.set(0)
            capacity.set(0)

    async def run(self):
        loop = asyncio.get_running_loop()
        previous = {}
        while True:
            self.changed.clear()
            if not previous:
                epoch = loop.time()
            lanes = list(build(self.exporter.cfg, self.exporter.snapshot.nodes, epoch))
            now = loop.time()
            for key, jobs in lanes:
                for job in jobs:
                    for p, tick in job.deadlines.items():
                        old = previous.get((key, tuple(job.batch), p))
                        if old is not None:
                            job.deadlines[p] = old
                        elif previous and tick < now:
                            job.deadlines[p] += math.ceil((now - tick) / p) * p
            tasks = [asyncio.create_task(self.lane(key, jobs)) for key, jobs in lanes]
            try:
                if tasks:
                    await asyncio.gather(*tasks)
                else:
                    await self.changed.wait()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            previous = {(key, tuple(job.batch), p): tick for key, jobs in lanes
                        for job in jobs for p, tick in job.deadlines.items()}
