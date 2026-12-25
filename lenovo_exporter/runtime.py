"""Independent polling clocks and bounded range collection."""
import asyncio
from collections import defaultdict
import logging
import time

from prometheus_client import CollectorRegistry

from .snapshot import Snapshot
from .scheduler import Dispatcher, Job
from .transport import Failure, Pool
from .discovery import Discovery

OWNERSHIP_INTERVAL_SECONDS = 60
CODES = {"ok": 0, "warning": 1, "critical": 2, "failed": 2, "unknown": 3}


def failure_reason(result):
    if isinstance(result, Failure):
        return result.value
    return "missing_response" if result else "request"


def node_error(data):
    return {504: "timeout", 502: "credentials", 503: "unavailable"}.get(
        data.get("errorcode"), "node_error")


class Exporter:
    def __init__(self, cfg, pool=None):
        self.cfg = cfg
        self.pool = pool or Pool(cfg["polling"])
        self.snapshot = Snapshot(cfg)
        self.metrics = getattr(self.pool, "metrics", None) or CollectorRegistry()
        self.discovery = Discovery(cfg, self.pool)
        self.dispatcher = Dispatcher(self)
        self.legacy = cfg["version"] == 1
        self.unsupported = set()

    async def refresh(self, ownership_only=False):
        try:
            nodes = await self.discovery.refresh(ownership_only)
        except Exception:
            if self.cfg["collective"]:
                self.snapshot.membership({}, {"identity": False})
                self.dispatcher.changed.set()
            raise
        if ownership_only:
            self.unsupported = {(node, path) for node, path in self.unsupported
                                if node in nodes and nodes[node] == self.snapshot.nodes.get(node)}
        else:
            self.unsupported = set()
        changed = nodes != self.snapshot.nodes
        if changed or self.snapshot.discovered is None:
            logging.info("Discovery found %d eligible nodes in %d configured groups",
                         len(nodes), len(self.cfg["groups"]))
        self.snapshot.membership(nodes, self.discovery.status)
        if changed:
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
        errors = {}

        def accept(node, data):
            if "error" in data:
                errors[node] = node_error(data)
            if "health" in data:
                state = data["health"].get("value")
                if isinstance(state, str):
                    states[node] = state.lower()

        result = await self.hardware(batch, "health/hardware", accept)
        for node, member in batch.items():
            ok = node in states and node not in errors
            state = states.get(node)
            unknown = ok and state not in CODES
            if unknown:
                state = "unknown"
            values = {}
            if ok:
                metric = "health" if self.legacy else "confluent_hardware_health"
                key = (metric, (("state", state),))
                values["health"] = time.monotonic(), {key: CODES.get(state, 3)}
            failure = {} if ok else {"health": errors.get(node, failure_reason(result))}
            self.snapshot.update(node, member, "health", ok, values, unknown=unknown, errors=failure)

    async def sensors(self, batch, due=None):
        registry = self.snapshot.registry
        unsupported = self.unsupported
        requests = defaultdict(dict)
        updates = defaultdict(dict)
        missing = defaultdict(set)
        errors = defaultdict(dict)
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
                requests[path][node] = selectors

        # Defer normalized inlet until already-planned bulk reads have finished.
        inlet = "normalized/inlet_temp"
        fallback = requests.pop(inlet, {})
        if fallback:
            requests[inlet] = fallback
        for path, targets in requests.items():
            # An unsupported normalized path does not rule out a bulk value.
            for node in list(targets):
                if (node, path) in unsupported:
                    missing[node].update(targets.pop(node))
            if not targets:
                continue
            ambient = defaultdict(list)
            bulk = path in ("temperature/all", "all/all") and not self.legacy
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
                        errors[node].update(dict.fromkeys(targets[node], node_error(data)))
                    return
                if "sensors" in data:
                    values = samples[node]
                    for sensor in data["sensors"]:
                        if (bulk and node in fallback and batch[node]["method"] == "redfish"
                                and sensor.get("name") == "Ambient Temp"):
                            ambient[node].append(registry.decode(sensor, fallback[node], path=inlet))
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

            complete = await self.hardware(targets, "sensors/hardware/" + path, accept)
            for node, values in ambient.items():
                if (complete and errors[node].keys().isdisjoint(targets[node])
                        and (node, path) not in unsupported and len(values) == 1 and values[0]):
                    key, series, value = values[0]
                    updates[node][key] = time.monotonic(), {series: value}
                    del fallback[node]
            for node, keys in targets.items():
                if node not in samples:
                    for key in keys:
                        errors[node].setdefault(key, failure_reason(complete))
                failed = {k: errors[node][k] for k in keys if k in errors[node]}
                if failed:
                    # Do not serve old measurements while other paths await a reply.
                    self.snapshot.update(node, batch[node], "sensors", False, {},
                                         attempted=failed, errors=failed)
                    continue
                for key in keys:
                    updates[node][key] = time.monotonic(), samples[node].get(key, {})
                missing[node].update(k for k in keys if not samples[node].get(k))
        for node, member in batch.items():
            self.snapshot.update(node, member, "sensors", not errors[node],
                                 updates[node], missing[node], attempted=attempted[node],
                                 errors=errors[node])

    async def refresh_metadata(self):
        full = self.cfg["polling"]["discovery_interval_seconds"]
        periods = {full}
        if self.cfg["collective"]:
            periods.add(OWNERSHIP_INTERVAL_SECONDS)
        start = time.monotonic()
        timer = Job({}, {p: start + p for p in periods})
        while True:
            await asyncio.sleep(max(0, timer.next() - time.monotonic()))
            start = time.monotonic()
            due = {p for p, deadline in timer.deadlines.items() if deadline <= start}
            if not due:
                continue
            try:
                await self.refresh(ownership_only=full not in due)
            except Exception:
                logging.exception("Metadata refresh failed")
            now = time.monotonic()
            self.snapshot.finished("metadata", now - start, timer.advance(due, now))

    async def run(self):
        tasks = []
        try:
            await self.refresh()
            tasks.append(asyncio.create_task(self.dispatcher.run()))
            tasks.append(asyncio.create_task(self.refresh_metadata()))
            if hasattr(self.pool, "expire"):
                tasks.append(asyncio.create_task(self.reap()))
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.pool.close()
