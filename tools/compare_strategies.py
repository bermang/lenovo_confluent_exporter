"""Paired live Confluent reads. Supply two comma-separated triples of literal nodes."""
import asyncio
import csv
import math
import re
import sys
import time
from collections import defaultdict

sys.path.append("/opt/confluent/lib/python")
from lenovo_exporter.transport import Pool

POWER = "normalized/total_power"
INLET = "normalized/inlet_temp"
FULL = "all/all"
PLANS = {
    "targeted": [POWER, INLET],
    "category": ["power/all", "temperature/all"],
    "full": [FULL],
    "hybrid": [FULL, POWER],
}


async def run(method, nodes, strategy, trial, writer):
    results = []
    pool = Pool(dict(max_concurrent_requests=1, request_timeout_seconds=20))
    try:
        for state in ("idle", "repeat"):
            readings = defaultdict(list)
            times = []

            async def read(path, names):
                def accept(node, data):
                    if "error" in data:
                        raise RuntimeError((node, path, data.get("errorcode")))
                    for r in data.get("sensors", []):
                        value = r.get("value")
                        if type(value) not in (int, float) or not math.isfinite(value):
                            continue
                        if r.get("units") == chr(176)+"C" and (path == INLET or r.get("name") == "Ambient Temp"):
                            readings[node, "norm" if path == INLET else "ambient"].append(value)
                        if r.get("units") == "W" and (path == POWER or r.get("name") == "Sys Power"):
                            readings[node, "watts" if path == POWER else "sys"].append(value)
                t = time.monotonic()
                if not await pool.request(",".join(names), "sensors/hardware/"+path, accept):
                    raise RuntimeError((method, path))
                times.append(round((time.monotonic()-t)*1000, 3))

            def value(n, key):
                vals = readings[n, key]
                return vals[0] if len(vals) == 1 else None

            for path in PLANS[strategy]:
                await read(path, nodes)
            missing = [n for n in nodes if value(n,"ambient") is None]
            if strategy == "hybrid" and missing:
                await read(INLET, missing)
            elapsed = sum(times)
            calls = len(times)
            results.append((state, readings, elapsed, calls, times))

        # Pair both passes with the same subsequent normalized reference.
        reference = defaultdict(list)
        if strategy != "targeted":
            readings = reference
            times = []
            await read(INLET, nodes)
            await read(POWER, nodes)
        for state, readings, elapsed, calls, times in results:
            for i, n in enumerate(nodes):
                def ref(key):
                    vals = reference[n,key]
                    return vals[0] if len(vals)==1 else value(n,key)
                writer.writerow([trial,method,strategy,state,i,round(elapsed,3),calls,
                                 "/".join(map(str,times)),value(n,"ambient"),ref("norm"),
                                 value(n,"sys"),ref("watts")])
            sys.stdout.flush()
    finally:
        pool.close()


async def main(ipmi, redfish):
    groups = dict(ipmi=ipmi.split(","), redfish=redfish.split(","))
    names = groups["ipmi"]+groups["redfish"]
    if any(len(g)!=3 for g in groups.values()) or len(set(names))!=6 or any(
            not re.fullmatch(r"[A-Za-z0-9_.-]+", n) for n in names):
        raise ValueError("Expected six distinct literal node names")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("trial method strategy state node_index ms calls path_ms ambient inlet sys_power total_power".split())
    for trial, order in enumerate((list(PLANS), list(reversed(PLANS))),1):
        for strategy in order:
            await asyncio.sleep(33)
            for method,nodes in groups.items():
                await run(method,nodes,strategy,trial,writer)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
