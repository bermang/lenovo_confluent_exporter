"""Read-only paired measurements on explicitly selected Confluent nodes."""
import asyncio
import csv
import re
import resource
import sys
import time
from datetime import datetime, timezone

sys.path.append("/opt/confluent/lib/python")
from lenovo_exporter.transport import Pool, method_context


async def measure(method, names, size, limit, trial, writer):
    method_context.set(method)
    pool = Pool(dict(request_timeout_seconds=12, max_concurrent_requests=limit))
    batches = [names[i:i+size] for i in range(0, len(names), size)]
    try:
        for state in ("idle", "repeat"):
            for path in ("sensors/hardware/normalized/total_power",
                         "sensors/hardware/normalized/inlet_temp",
                         "health/hardware"):
                start = time.monotonic()
                latencies = []
                good = set()
                errors = set()
                sem = asyncio.Semaphore(limit)

                async def fetch(batch):
                    def accept(node, data):
                        if "error" in data:
                            errors.add(node)
                        elif path.startswith("health"):
                            if data.get("health", {}).get("value"):
                                good.add(node)
                        else:
                            unit = "W" if path.endswith("power") else chr(176)+"C"
                            if any(r.get("units") == unit and isinstance(r.get("value"), (int,float))
                                   for r in data.get("sensors", [])):
                                good.add(node)

                    async with sem:
                        t = time.monotonic()
                        ok = await pool.request(",".join(batch), path, accept)
                        latencies.append(time.monotonic()-t)
                        if not ok:
                            errors.update(batch)

                await asyncio.gather(*(fetch(batch) for batch in batches))
                elapsed = time.monotonic()-start
                writer.writerow([datetime.now(timezone.utc).isoformat(), trial, method, size,
                                 limit, state, path.split("/")[-1], len(good), len(errors),
                                 round(elapsed*1000,2), round(max(latencies)*1000,2)])
                sys.stdout.flush()
                if errors or good != set(names) or elapsed > 10:
                    raise RuntimeError((method, path, len(good), len(errors), elapsed))
    finally:
        pool.close()


async def main():
    methods = dict(ipmi=sys.argv[1].split(","), redfish=sys.argv[2].split(","))
    nodes = methods["ipmi"] + methods["redfish"]
    if (any(len(ns) != 3 for ns in methods.values()) or len(set(nodes)) != 6
            or not all(re.fullmatch(r"[A-Za-z0-9_.-]+", n) for n in nodes)):
        sys.exit("Specify three distinct literal nodes per method, comma separated.")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("utc trial method batch slots state path valid errors elapsed_ms max_request_ms".split())
    cases = [(3,1),(1,1),(2,2),(2,1),(1,2)]
    for trial, order in enumerate((cases, cases[::-1]), 1):
        for size, limit in order:
            await asyncio.sleep(33)
            for method, names in methods.items():
                await measure(method, names, size, limit, trial, writer)
    print(resource.getrusage(resource.RUSAGE_SELF), file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("Usage: python -m tools.live_validation ip1,ip2,ip3 rf1,rf2,rf3")
    asyncio.run(main())
