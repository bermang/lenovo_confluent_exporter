"""Bracket Redfish bulk temperature with normalized samples."""
import asyncio
import csv
import sys
import time
from tools.compare_strategies import Pool, INLET, FULL
import re


async def main(names):
    nodes = names.split(",")
    if len(nodes) != 3 or len(set(nodes)) != 3 or not all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", n) for n in nodes):
        raise ValueError("Supply three distinct Redfish node names")
    pool = Pool(dict(max_concurrent_requests=1, request_timeout_seconds=20))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("trial path node_index before ambient after elapsed_ms".split())
    try:
        for trial, path in enumerate([FULL, "temperature/all"] * 3, 1):
            await asyncio.sleep(3)
            start = time.monotonic()
            samples = []
            for key in [INLET, path, INLET]:
                data = {}

                def accept(node, msg):
                    for sensor in msg.get("sensors", []):
                        if sensor.get("units") == chr(176)+"C" and (
                                key == INLET or sensor.get("name") == "Ambient Temp"):
                            data.setdefault(node, []).append(sensor.get("value"))

                if not await pool.request(names, "sensors/hardware/"+key, accept):
                    raise RuntimeError(key)
                samples.append(data)
            elapsed = round(1000*(time.monotonic()-start), 1)
            for i, n in enumerate(nodes):
                vals = [d[n][0] if len(d.get(n, [])) == 1 else None for d in samples]
                writer.writerow([trial,path,i,*vals,elapsed])
            sys.stdout.flush()
    finally:
        pool.close()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
