"""Compare real exporter schedulers against deterministic in-memory Confluent responses."""
import argparse
import asyncio
from collections import Counter
import csv
import math
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.transport import Pool


class Clock(asyncio.SelectorEventLoop):
    """Linux benchmark only. No I/O. Advance to the next timer instead of waiting."""
    def __init__(self):
        self.now = 0.0
        super().__init__()
        self._selector.select = self.advance

    def time(self):
        return self.now

    def advance(self, timeout):
        if timeout is None:
            raise RuntimeError("No pending timers")
        self.now += timeout
        return []


async def measure(count, mode, concurrency, latency, duration, real, cap):
    loop = asyncio.get_running_loop()
    starts = Counter()
    totals = Counter()
    completed = Counter()
    nodes = [f"n{i:05d}" for i in range(count)]
    sensor = {"sensors": [dict(name="Total Power", units="W", value=400)]}
    health = {"health": {"value": "ok"}}
    settings = dict(batch_size=32, scheduling=mode, max_concurrent_requests=concurrency)
    if cap:
        settings["max_requests_per_second"] = cap
    cfg = resolve(dict(version=2, polling=settings,
                       groups=[dict(name="sim", sensors=["total_power"])]))

    class Fake:
        async def read(self, path):
            if path.endswith("/attributes/current"):
                attrs = {"hardwaremanagement.method":{"value":"ipmi"}}
                yield {"databynode": dict.fromkeys(nodes, attrs)}
                return
            targets = path.split("/")[2].split(",")
            kind = "health" if path.endswith("health/hardware") else "sensors"
            t = loop.time() - epoch
            bucket = math.floor(t + 1e-8)
            if bucket < duration:
                starts[bucket] += len(targets)
                totals[kind] += len(targets)
            await asyncio.sleep(latency)
            if loop.time() - epoch <= duration + 1e-8:
                completed[kind] += len(targets)
            yield {"databynode": dict.fromkeys(targets, health if kind == "health" else sensor)}

    exporter = Exporter(cfg, Pool(cfg["polling"], Fake))
    epoch = loop.time()
    task = asyncio.create_task(exporter.run())
    try:
        await asyncio.sleep(duration)
        if task.done():
            task.result()
            raise RuntimeError("Exporter stopped")
        assert starts, "No simulated traffic"
        return dict(nodes=count, scheduler=mode, slots=concurrency, seconds=duration,
                    latency_ms=latency*1000, rate_limit=cap, peak=max(starts.values()),
                    busy_seconds=len(starts), health_starts=totals["health"],
                    sensor_starts=totals["sensors"], health_done=completed["health"],
                    sensors_done=completed["sensors"], peak_at=starts.most_common(1)[0][0])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def run(args):
    writer = None
    for count in args.nodes:
        for mode in ("cycle", "distributed"):
            coro = measure(count, mode, args.slots, args.latency_ms / 1000,
                           args.seconds, args.real, args.rate_limit)
            if args.real:
                row = asyncio.run(coro)
            else:
                loop = Clock()
                try:
                    with patch("time.monotonic", loop.time):
                        row = loop.run_until_complete(coro)
                finally:
                    loop.close()
            if writer is None:
                writer = csv.DictWriter(sys.stdout, fieldnames=list(row))
                writer.writeheader()
            writer.writerow(row)
            sys.stdout.flush()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", nargs="+", type=int, default=[1000, 5000, 10000, 50000])
    parser.add_argument("--slots", type=int, default=8)
    parser.add_argument("--latency-ms", type=float, default=50)
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--rate-limit", type=int, default=0)
    parser.add_argument("--real", action="store_true", help="Wait in wall time with fake I/O")
    run(parser.parse_args())
