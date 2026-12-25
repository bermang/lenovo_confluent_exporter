"""Default workload, compact diagnostics and missing sensor transitions."""
import unittest
from prometheus_client import generate_latest
from lenovo_exporter.config import resolve
from lenovo_exporter.exposition import registry_for
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.transport import Pool
from test_v2 import Fixture, poll


def config(**kwargs):
    return resolve(dict(version=2, groups=[dict(name="compute", **kwargs)]))


class SchemaTests(unittest.IsolatedAsyncioTestCase):
    def test_selectors_and_migration(self):
        self.assertEqual(config()["groups"][0]["sensors"], ["total_power","inlet_temp","avg_cpu_temp"])
        self.assertEqual(config(sensors=[])["groups"][0]["sensors"], [])
        self.assertEqual(config(collect=["fans"])["groups"][0]["sensors"], ["fan_speed"])
        self.assertEqual(config(sensors=["cpu_temp"])["groups"][0]["sensors"], ["cpu_temp"])
        raw = dict(version=2, groups=[dict(name="n")], polling=dict(metadata_interval_seconds=90))
        settings = resolve(raw)["polling"]
        self.assertEqual(settings["discovery_interval_seconds"], 90)
        self.assertNotIn("metadata_interval_seconds", settings)
        raw["polling"]["discovery_interval_seconds"] = 60
        with self.assertRaises(ValueError):
            resolve(raw)

    def test_diagnostics(self):
        cfg = config()
        e = Exporter(cfg, Pool(cfg["polling"], lambda: None))
        for method in ["ipmi","redfish"]:
            e.dispatcher.stats.pending.labels("health",method).set(1)
            e.dispatcher.stats.missed.labels("health",method).inc(3)
        compact = generate_latest(registry_for(e)).decode()
        detailed = generate_latest(registry_for(e, detailed=True)).decode()
        self.assertIn('confluent_scheduler_jobs_pending{collector="health"} 2.0', compact)
        self.assertIn('confluent_scheduler_missed_deadlines_total{collector="health"} 6.0', compact)
        self.assertNotIn("method=", compact)
        self.assertNotIn("_bucket", compact)
        self.assertIn("_bucket", detailed)
        for body in (compact, detailed):
            self.assertNotIn("connections_created_created", body)
            self.assertIn("connections_created_total", body)

    async def test_history_and_silent_unsupported(self):
        pool = Fixture()
        pool.records["attributes/current"] = [("n", {"hardwaremanagement.method":{"value":"ipmi"}})]
        path = "sensors/hardware/normalized/total_power"
        cfg = config(sensors=["total_power"])
        cfg["labels"] = ["rack"]
        e = Exporter(cfg,pool)
        await e.refresh()
        async def read(data):
            pool.records[path] = [("n",data)]
            await poll(e,"sensors")
        empty = {"sensors":[]}
        good = {"sensors":[dict(value=0, units="W")]}
        with self.assertNoLogs(level="INFO"):
            await read(empty)
            await read(good)
            await read({"error":"failed","errorcode":504})
            await read(good)
        with self.assertLogs(level="INFO") as logs:
            await read(empty)
            await read(empty)
            await read(good)
        self.assertEqual(len(logs.output),2)
        self.assertIn("stopped reporting",logs.output[0])
        self.assertIn("resumed reporting",logs.output[1])
        body = generate_latest(registry_for(e)).decode()
        self.assertNotIn("rack=",body)
        self.assertNotIn("sensor_unavailable",body)
        self.assertNotIn("node_info",body)
        self.assertIn('confluent_collection_timeout{collector="sensors",node="n"} 0.0',body)
