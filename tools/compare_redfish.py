"""Compare raw snapshots bracketing three Confluent normalized reads."""
import argparse
import asyncio
from datetime import datetime, timezone
import json
import re
import statistics
import sys
import time

sys.path.append("/opt/confluent/lib/python")
from confluent.asynclient import Command

KEYS = ["total_power", "inlet_temp", "average_cpu_temp"]


async def compare(args):
    client = Command(server="/var/run/confluent/api.sock")

    async def read(path):
        result = {}
        start = time.monotonic()
        async for msg in client.read(f"/noderange/{args.nodes}/sensors/hardware/{path}"):
            if "error" in msg:
                raise RuntimeError(msg.get("errorcode"))
            for node, data in msg.get("databynode", {}).items():
                if "error" in data:
                    raise RuntimeError((node, path, data.get("errorcode")))
                result.setdefault(node, []).extend(data.get("sensors", []))
        return result, round(time.monotonic() - start, 3)

    try:
        for i in range(args.rounds):
            if i:
                await asyncio.sleep(args.pause)
            stamp = datetime.now(timezone.utc).isoformat()
            before, elapsed = await read("all/all")
            times = {"before": elapsed}
            normalized = {}
            for key in (KEYS if i % 2 == 0 else KEYS[::-1]):
                normalized[key], times[key] = await read("normalized/" + key)
            after, times["after"] = await read("all/all")
            for node in sorted(before.keys() | after.keys()):
                values = []
                for source in (before, after):
                    raw = {s["name"]: s.get("value") for s in source.get(node, [])
                           if s.get("units") == ("W" if s["name"] == "Sys Power" else "\u00b0C")}
                    dies = [v for k, v in raw.items() if re.fullmatch(r"CPU *\d+ Die", k, re.I)
                            and v is not None]
                    values.append([raw.get("Sys Power"), raw.get("Ambient Temp"),
                                   statistics.mean(dies) if dies else None, len(dies)])
                norm = [next((s.get("value") for s in normalized[k].get(node, [])
                              if s.get("units") == unit), None)
                        for k, unit in zip(KEYS, ("W", "\u00b0C", "\u00b0C"))]
                print(json.dumps(dict(utc=stamp, node=node, before=values[0], normalized=norm,
                                      after=values[1], seconds=times)), flush=True)
    finally:
        if client.connection:
            client.connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("nodes")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--pause", type=int, default=35)
    asyncio.run(compare(parser.parse_args()))
