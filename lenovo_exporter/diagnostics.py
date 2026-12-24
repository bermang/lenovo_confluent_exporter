"""One-shot audit of raw numeric readings. Never add sensor names to metric labels."""
from collections import defaultdict
import json
import math

from .runtime import Exporter


async def diagnose(cfg):
    exporter = Exporter(cfg)
    registry = exporter.snapshot.registry
    issues = set()
    failed = False
    try:
        await exporter.refresh()
        if not exporter.snapshot.discovery_ok:
            failed = True
        names = sorted(exporter.snapshot.nodes)
        size = cfg["polling"]["batch_size"]
        for start in range(0, len(names), size):
            batch = names[start:start + size]
            received = set()
            series = defaultdict(set)

            def accept(node, data):
                if node not in batch or "sensors" not in data:
                    return
                received.add(node)
                for reading in data["sensors"]:
                    value = reading.get("value")
                    if type(value) not in (float, int) or not math.isfinite(value):
                        continue
                    name = reading.get("name") or ""
                    unit = (reading.get("units") or "").strip()
                    matches = registry.match(name, unit)
                    if not matches:
                        issues.add((node, "unmapped", name, unit))
                    for spec, labels in matches:
                        key = spec.metric, labels
                        if key in series[node] or len(matches) > 1:
                            issues.add((node, "conflict", name, unit))
                        series[node].add(key)

            ok = await exporter.hardware(batch, "sensors/hardware/all/all", accept)
            if not ok or received != set(batch):
                failed = True
                for node in set(batch) - received:
                    issues.add((node, "unavailable", "", ""))
        print(json.dumps({"nodes": len(names), "complete": not failed,
                          "issues": [dict(node=n, reason=r, name=k, unit=u)
                                     for n, r, k, u in sorted(issues)]}, indent=2))
        return not failed
    finally:
        exporter.pool.close()
