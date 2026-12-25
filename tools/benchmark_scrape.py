"""Measure uncompressed Prometheus rendering with synthetic node data and no I/O."""
import csv
import statistics
import sys
import time

from prometheus_client import CollectorRegistry, generate_latest
from lenovo_exporter.config import resolve
from lenovo_exporter.exposition import PrometheusCollector
from lenovo_exporter.snapshot import Snapshot
from lenovo_exporter.policy import merge


def benchmark(count):
    cfg = resolve(dict(version=2, labels=["rack"], groups=[
        dict(name="compute", sensors=["total_power", "inlet_temp", "cpu_temp"])]))
    store = Snapshot(cfg)
    nodes = {}
    rows = {f"n{i}": {"hardwaremanagement.method":"ipmi", "custom.labels.rack":f"r{i//40}"}
            for i in range(count)}
    merge(nodes, cfg["groups"][0], rows, cfg["labels"])
    store.membership(nodes, {"compute":True})
    stamp = time.monotonic()
    for name, member in nodes.items():
        store.update(name, member, "health", True, {
            "health":(stamp, {("confluent_hardware_health", (("state","ok"),)):0})})
        store.update(name, member, "sensors", True, {
            "total_power":(stamp, {("confluent_system_power_watts", ()):420}),
            "inlet_temp":(stamp, {("confluent_inlet_temperature_celsius", ()):19}),
            "cpu_temp":(stamp, {("confluent_cpu_temperature_celsius", (("cpu",str(i)),)):50
                                for i in [1,2]})})
    registry = CollectorRegistry()
    registry.register(PrometheusCollector(store))
    generate_latest(registry)
    times = []
    captures = []
    for _ in range(7):
        start = time.perf_counter()
        store.capture()
        captures.append((time.perf_counter()-start)*1e6)
        start = time.perf_counter()
        body = generate_latest(registry)
        times.append((time.perf_counter()-start)*1000)
    samples = sum(not line.startswith(b"#") for line in body.splitlines())
    assert samples >= count * 9
    return count, samples, len(body), round(statistics.median(captures), 2), round(statistics.median(times), 3), round(max(times), 3)


if __name__ == "__main__":
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("nodes samples bytes capture_us median_ms max_ms".split())
    for count in [6,100,500,2000]:
        writer.writerow(benchmark(count))
