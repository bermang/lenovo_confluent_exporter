"""Independent polling clocks and bounded range collection."""
import asyncio
from collections import defaultdict
import logging
import time

from .snapshot import Snapshot
from .scheduler import Dispatcher, method_of, options, ordered
from .admission import method_context
from .transport import Pool
from .discovery import Discovery

CODES = {"ok": 0, "warning": 1, "critical": 2, "failed": 2, "unknown": 3}


class Exporter:
    def __init__(self, cfg, pool=None):
        self.cfg = cfg
        self.pool = pool or Pool(cfg["polling"])
        self.snapshot = Snapshot(cfg, getattr(self.pool, "metrics", None))
        self.discovery = Discovery(cfg, self.pool)
        self.dispatcher = Dispatcher(self) if cfg["polling"]["scheduling"] == "distributed" else None
        self.legacy = cfg["version"] == 1
        self.unsupported = set()

    async def refresh(self, ownership_only=False):
        try:
            nodes = await self.discovery.refresh(ownership_only)
        except Exception:
            if self.cfg["collective"]:
                self.snapshot.membership({}, {"identity": False})
                if self.dispatcher:
                    self.dispatcher.changed.set()
            raise
        if ownership_only:
            self.unsupported = {(node, path) for node, path in self.unsupported
                                if node in nodes and nodes[node] == self.snapshot.nodes.get(node)}
        else:
            self.unsupported = set()
        changed = nodes != self.snapshot.nodes
        self.snapshot.membership(nodes, self.discovery.status)
        if changed and self.dispatcher:
            self.dispatcher.changed.set()

    async def hardware(self, targets, path, accept):
        target = self.discovery.target(",".join(sorted(targets)))
        return await self.pool.request(target, path, accept)

    async def reap(self):
        delay = min(30, self.cfg["polling"]["idle_timeout_seconds"])
        while True:
            await asyncio.sleep(delay)
            self.pool.expire()

    async def health(self, batch):
        states = {}
        errors = set()

        def accept(node, data):
            if "error" in data:
                errors.add(node)
            if "health" in data:
                state = data["health"].get("value")
                if isinstance(state, str):
                    states[node] = state.lower()

        await self.hardware(batch, "health/hardware", accept)
        for node, member in batch.items():
            ok = node in states and node not in errors
            state = states.get(node)
            unknown = ok and state not in CODES
            if unknown:
                state = "unknown"
            values = {}
            if ok or self.legacy:
                if not ok:
                    state = "error"
                metric = "health" if self.legacy else "confluent_hardware_health"
                key = (metric, (("state", state),))
                values["health"] = time.monotonic(), {key: CODES.get(state, 3)}
            self.snapshot.update(node, member, "health", ok, values, unknown=unknown)

    async def sensors(self, batch, due=None):
        registry = self.snapshot.registry
        unsupported = self.unsupported
        requests = defaultdict(dict)
        updates = defaultdict(dict)
        missing = defaultdict(set)
        errors = defaultdict(set)
        attempted = defaultdict(set)
        for node, member in batch.items():
            by_strategy = defaultdict(set)
            for key, policy in member["sensors"].items():
                if due is None or policy.interval in due:
                    by_strategy[policy.strategy].add(key)
                    attempted[node].add(key)
            combined = defaultdict(set)
            for strategy, keys in by_strategy.items():
                for path, selectors in registry.plan(member["method"], keys, strategy, self.legacy).items():
                    combined[path].update(selectors)
            for path, selectors in registry.consolidate(combined).items():
                if (node, path) in unsupported:
                    missing[node].update(selectors)
                else:
                    requests[path][node] = selectors

        for path, targets in requests.items():
            conflicts = set()
            samples = defaultdict(dict)

            def accept(node, data):
                if node not in targets:
                    return
                if "error" in data:
                    if data.get("errorcode") == 404:
                        unsupported.add((node, path))
                        samples[node] = {}
                    else:
                        errors[node].update(targets[node])
                    return
                if "sensors" in data:
                    values = samples[node]
                    for sensor in data["sensors"]:
                        result = registry.decode(sensor, targets[node], self.legacy, path)
                        if result:
                            key, series, value = result
                            readings = values.setdefault(key, {})
                            if (node, series) in conflicts:
                                continue
                            if series in readings:
                                del readings[series]
                                conflicts.add((node, series))
                                self.snapshot.conflict()
                                continue
                            readings[series] = value

            await self.hardware(targets, "sensors/hardware/" + path, accept)
            for node, keys in targets.items():
                if node not in samples:
                    errors[node].update(keys)
                    continue
                for key in keys:
                    updates[node][key] = time.monotonic(), samples[node].get(key, {})
                missing[node].update(k for k in keys if not samples[node].get(k))
        for node, member in batch.items():
            self.snapshot.update(node, member, "sensors", not errors[node],
                                 updates[node], missing[node], attempted=attempted[node],
                                 errors=errors[node])

    async def cycle(self, kind, due=None):
        if kind == "metadata":
            full = self.cfg["polling"]["metadata_interval_seconds"]
            await self.refresh(ownership_only=bool(due and full not in due))
            return
        if not self.snapshot.current():
            return
        grouped = defaultdict(dict)
        for node, member in self.snapshot.nodes.items():
            policies = [member["health"]] if kind == "health" else member["sensors"].values()
            if any(p and (due is None or p.interval in due) for p in policies):
                grouped[method_of(member)][node] = member
        batches = []
        for method, group in grouped.items():
            size, _ = options(self.cfg, method)
            names = ordered(group, self.cfg)
            for offset in range(0, len(names), size):
                batches.append({n: group[n] for n in names[offset:offset+size]})

        # Limit queue depth so a large sensor sweep cannot monopolize the pool.
        pending = iter(batches)

        async def worker():
            for batch in pending:
                if not self.snapshot.current():
                    return
                current = {n: m for n, m in batch.items() if self.snapshot.nodes.get(n) is m}
                if current:
                    token = method_context.set(method_of(next(iter(current.values()))))
                    try:
                        if kind == "health":
                            await self.health(current)
                        else:
                            await self.sensors(current, due)
                    finally:
                        method_context.reset(token)

        workers = min(len(batches), self.cfg["polling"]["max_concurrent_requests"])
        tasks = [asyncio.create_task(worker()) for _ in range(workers)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def periodic(self, kind, intervals, initial_wait=False):
        # Coincident deadlines share a range request. Never run two cycles of
        # the same collector concurrently. A different overdue interval runs next.
        start_at = time.monotonic()
        deadlines = {p: start_at + (p if initial_wait else 0) for p in intervals}
        while True:
            await asyncio.sleep(max(0, min(deadlines.values()) - time.monotonic()))
            start = time.monotonic()
            due = {period for period, tick in deadlines.items() if tick <= start}
            if not due:
                continue
            try:
                await self.cycle(kind, due)
            except Exception:
                logging.exception("Failed %s cycle", kind)
            now = time.monotonic()
            missed = 0
            for period in due:
                skipped = int((now - deadlines[period]) // period)
                deadlines[period] += (skipped + 1) * period
                missed += skipped
            self.snapshot.finished(kind, now - start, missed)

    async def run(self):
        tasks = []
        try:
            await self.refresh()
            if self.dispatcher:
                tasks.append(asyncio.create_task(self.dispatcher.run()))
            for kind in (() if self.dispatcher else ("health", "sensors")):
                field = "health_interval_seconds" if kind == "health" else "interval_seconds"
                intervals = {g[field] for g in self.cfg["groups"] if g[kind]}
                if intervals:
                    tasks.append(asyncio.create_task(self.periodic(kind, intervals)))
            interval = self.cfg["polling"]["metadata_interval_seconds"]
            periods = {interval}
            if self.cfg["collective"]:
                periods.add(self.cfg["polling"]["ownership_interval_seconds"])
            tasks.append(asyncio.create_task(self.periodic("metadata", periods, initial_wait=True)))
            if hasattr(self.pool, "expire"):
                tasks.append(asyncio.create_task(self.reap()))
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.pool.close()
