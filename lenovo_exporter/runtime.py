"""Independent polling clocks and bounded range collection."""
import asyncio
from collections import defaultdict
import logging
import time

from .sensors import decode, plan
from .snapshot import Snapshot
from .transport import Pool, discover

CODES = {"ok": 0, "warning": 1, "critical": 2, "failed": 2, "unknown": 3}


class Exporter:
    def __init__(self, cfg, pool=None):
        self.cfg = cfg
        self.pool = pool or Pool(cfg["polling"])
        self.snapshot = Snapshot(cfg)
        self.legacy = cfg["version"] == 1
        self.unsupported = set()

    async def refresh(self):
        nodes = await discover(self.cfg, self.pool)
        if nodes is not None:
            self.unsupported = set()
        self.snapshot.membership(nodes)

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

        await self.pool.request(",".join(batch), "health/hardware", accept)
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

    async def sensors(self, batch):
        unsupported = self.unsupported
        requests = defaultdict(dict)
        updates = defaultdict(dict)
        missing = defaultdict(set)
        errors = set()
        for node, member in batch.items():
            paths = plan(member["method"], member["sensors"],
                         self.cfg["sensors"]["strategy"], self.legacy)
            for path, keys in paths.items():
                if (node, path) in unsupported:
                    missing[node].update(keys)
                else:
                    requests[path][node] = keys

        for path, targets in requests.items():
            found = defaultdict(set)
            samples = defaultdict(dict)

            def accept(node, data):
                if node not in targets:
                    return
                if "error" in data:
                    if data.get("errorcode") == 404:
                        unsupported.add((node, path))
                        samples[node] = {}
                    else:
                        errors.add(node)
                    return
                if "sensors" in data:
                    values = samples[node]
                    for sensor in data["sensors"]:
                        result = decode(sensor, targets[node], self.legacy, path)
                        if result:
                            key, series, value = result
                            found[node].add(key)
                            values[series] = value

            await self.pool.request(",".join(targets), "sensors/hardware/" + path, accept)
            for node, keys in targets.items():
                if node not in samples:
                    errors.add(node)
                    continue
                updates[node][path] = time.monotonic(), samples[node]
                missing[node].update(keys - found[node])
        for node, member in batch.items():
            self.snapshot.update(node, member, "sensors", node not in errors,
                                 updates[node], missing[node])

    async def cycle(self, kind):
        if kind == "metadata":
            await self.refresh()
            return
        if not self.snapshot.current():
            return
        grouped = defaultdict(dict)
        for node, member in self.snapshot.nodes.items():
            if member[kind]:
                grouped[member["method"] if kind == "sensors" else "health"][node] = member
        size = self.cfg["polling"]["batch_size"]
        batches = []
        for group in grouped.values():
            names = sorted(group)
            for offset in range(0, len(names), size):
                batches.append({n: group[n] for n in names[offset:offset+size]})
        collect = self.health if kind == "health" else self.sensors
        # Limit queue depth so a large sensor sweep cannot monopolize the pool.
        pending = iter(batches)

        async def worker():
            for batch in pending:
                if not self.snapshot.current():
                    return
                current = {n: m for n, m in batch.items() if self.snapshot.nodes.get(n) is m}
                if current:
                    await collect(current)

        workers = min(len(batches), self.cfg["polling"]["max_concurrent_requests"])
        tasks = [asyncio.create_task(worker()) for _ in range(workers)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def periodic(self, kind, interval, delay=0):
        due = time.monotonic() + delay
        while True:
            await asyncio.sleep(max(0, due - time.monotonic()))
            start = time.monotonic()
            try:
                await self.cycle(kind)
            except Exception:
                logging.exception("Failed %s cycle", kind)
            now = time.monotonic()
            missed = int((now - due) // interval)
            self.snapshot.finished(kind, now - start, missed)
            due += (missed + 1) * interval

    async def run(self):
        tasks = []
        try:
            await self.refresh()
            for kind in ("health", "sensors"):
                if any(g[kind] for g in self.cfg["groups"]):
                    tasks.append(asyncio.create_task(self.periodic(kind, self.cfg[kind]["interval_seconds"])))
            interval = self.cfg["polling"]["metadata_interval_seconds"]
            tasks.append(asyncio.create_task(self.periodic("metadata", interval, interval)))
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.pool.close()
