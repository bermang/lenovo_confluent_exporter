"""Replay observed path durations through both schedulers and shared admission."""
import asyncio
from collections import Counter
import csv
from pathlib import Path
import statistics
import sys
from unittest.mock import patch

from tools.benchmark_schedulers import Clock
from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.transport import Pool

ROOT = Path(__file__).resolve().parents[1] / "design/benchmarks"


def profiles():
    with (ROOT/"strategies.csv").open() as f:
        sensors = list(csv.DictReader(f))
    with (ROOT/"live.csv").open() as f:
        health = list(csv.DictReader(f))
    for method in ("ipmi", "redfish"):
        for state in ("idle", "repeat"):
            times = [float(r["elapsed_ms"])/1000 for r in health
                     if r["path"] == "hardware" and r["method"] == method
                     and r["batch"] == "3" and r["state"] == state]
            for plan in ("targeted", "category", "full", "hybrid"):
                samples = [[float(v)/1000 for v in r["path_ms"].split("/")]
                           for r in sensors if r["method"] == method and r["strategy"] == plan
                           and r["state"] == state and r["node_index"] == "0"]
                assert len(samples) == len(times) == 2
                assert len(samples[0]) == len(samples[1])
                yield method, state, plan, statistics.mean(times), list(map(statistics.mean, zip(*samples)))


async def simulate(method, health, paths, count, size, slots, mode):
    cfg = resolve(dict(version=2, groups=[dict(name="sim", sensors=["total_power"])],
                       polling=dict(batch_size=size, max_concurrent_requests=slots, scheduling=mode)))
    nodes = {f"n{i}": {"hardwaremanagement.method": {"value": method}} for i in range(count)}
    done = Counter()
    seen = set()
    first = None
    loop = asyncio.get_running_loop()

    class Fake:
        async def read(self, path):
            if path.endswith("/attributes/current"):
                yield {"databynode": nodes}
                return
            delay = health if path.endswith("/health/hardware") else paths[int(path.split("/")[-1])]
            await asyncio.sleep(delay)
            yield {}

    class Replay(Exporter):
        async def health(self, batch):
            if await self.hardware(batch, "health/hardware", lambda *_: None):
                done["health"] += len(batch)

        async def sensors(self, batch, due=None):
            nonlocal first
            for i in range(len(paths)):
                if not await self.hardware(batch, str(i), lambda *_: None):
                    return
            done["sensors"] += len(batch)
            seen.update(batch)
            if len(seen) == count and first is None:
                first = round(loop.time(), 3)

    exporter = Replay(cfg, Pool(cfg["polling"], Fake))
    task = asyncio.create_task(exporter.run())
    try:
        await asyncio.sleep(120)
        if task.done():
            task.result()
        return [done["health"], done["sensors"], len(seen), first]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def main():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("method state strategy nodes batch slots mode health_done sensor_done distinct_sensor_nodes first_sweep_s".split())
    for method, state, plan, health, paths in profiles():
        cases = [(3,3,2), (30,32,2), (100,32,2), (500,32,2), (1000,32,2),
                 (2000,3,2), (2000,32,2), (2000,32,4), (2000,100,1), (2000,100,2), (2000,100,4),
                 (2000,100,5), (2000,100,6), (50000,32,2)]
        for count, size, slots in cases:
            for mode in ("distributed", "cycle"):
                loop = Clock()
                try:
                    with patch("time.monotonic", loop.time):
                        result = loop.run_until_complete(simulate(method, health, paths, count, size, slots, mode))
                    writer.writerow([method,state,plan,count,size,slots,mode,*result])
                finally:
                    loop.close()


if __name__ == "__main__":
    main()
