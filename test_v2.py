import asyncio
import unittest
from unittest.mock import patch

from prometheus_client import CollectorRegistry, generate_latest

from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.exposition import PrometheusCollector
from lenovo_exporter.sensors import decode, plan
from lenovo_exporter.transport import Pool


async def poll(exporter, kind, due=None):
    """Run matching real dispatcher jobs once without waiting for timers."""
    from lenovo_exporter.scheduler import build
    loop = asyncio.get_running_loop()
    for key, jobs in build(exporter.cfg, exporter.snapshot.nodes, loop.time()):
        if key[0] == kind:
            for job in jobs:
                periods = set(job.deadlines)
                if due is not None:
                    periods &= due
                if periods:
                    await exporter.dispatcher.execute(key, job, periods)


class ListenTests(unittest.TestCase):
    def test_listen(self):
        base = dict(version=2, groups=[dict(name="compute")])
        self.assertEqual(resolve(base)["listen"], "0.0.0.0")
        for addr in ("127.0.0.1", "192.0.2.10", "::1", "0.0.0.0"):
            self.assertEqual(resolve(dict(base, listen=addr))["listen"], addr)
        for addr in (None, True, 0, "", "127.0.0.1:80", "300.0.0.1"):
            with self.assertRaisesRegex(ValueError, "listen"):
                resolve(dict(base, listen=addr))


class Fixture:
    def __init__(self):
        self.calls = []
        self.records = {}

    async def request(self, target, path, accept):
        self.calls.append((target, path))
        for node, data in self.records.get(path, []):
            accept(node, data)
        return True


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def make(self, **kwargs):
        self.pool = Fixture()
        self.pool.records["attributes/current"] = [
            ("n1", {"hardwaremanagement.method": {"value": "redfish"}}),
            ("n1", {"collective.manager": {"value": "ctr01"}}),
            ("n1", {"custom.labels.rack": {"value": "r1"}})]
        cfg = resolve(dict({"version": 2, "groups": [{"name": "compute"}]}, **kwargs))
        self.e = Exporter(cfg, self.pool)
        self.registry = CollectorRegistry()
        self.registry.register(PrometheusCollector(self.e.snapshot))

    def scrape(self):
        return generate_latest(self.registry).decode()

    async def test_health_split_and_expiry(self):
        self.make(labels=["rack"])
        await self.e.refresh()
        self.pool.records["health/hardware"] = [
            ("n1", {"health": {"value":"critical"}}), ("n1", {"sensors":[]})]
        await poll(self.e, "health")
        self.assertIn('state="critical"} 2.0', self.scrape())
        self.pool.records["health/hardware"] = [("n1", {"error": "timeout"})]
        await poll(self.e, "health")
        count = len(self.pool.calls)
        self.assertNotIn("confluent_hardware_health", self.scrape())
        self.assertIn('collector="health",node="n1",rack="r1"} 1.0', self.scrape())
        with patch("lenovo_exporter.snapshot.time.monotonic",
                   return_value=self.e.snapshot.discovered + 181):
            self.assertNotIn("confluent_hardware_health", self.scrape())
        self.assertEqual(len(self.pool.calls), count)

    async def test_ownership_and_overlap(self):
        self.make(collective=True, groups=[dict(name="a", sensors=["cpu_power"]),
                                          dict(name="b", sensors=["mem_power"], health=False)])
        with patch("lenovo_exporter.transport.local_manager", return_value="ctr01"):
            await self.e.refresh()
            await poll(self.e, "sensors")
            self.assertEqual(self.pool.calls.count(("(n1)@collective.manager==ctr01","sensors/hardware/all/all")), 1)
            self.assertTrue(self.e.snapshot.nodes["n1"]["health"])
            self.pool.records["attributes/current"][1][1]["collective.manager"]["value"] = "other"
            await self.e.refresh()
            self.assertFalse(self.e.snapshot.nodes)
            self.assertFalse(self.e.snapshot.records)

    async def test_unsupported_and_zero(self):
        self.make(groups=[dict(name="a", sensors=["dc_energy","total_power"], health=False)])
        await self.e.refresh()
        self.pool.records["sensors/hardware/normalized/total_power"] = [
            ("n1", {"sensors":[{"name":"Total Power","value":0,"units":"W"}]})]
        path = "sensors/hardware/energy/dc_energy"
        self.pool.records[path] = [("n1", {"error":"missing","errorcode":404})]
        for _ in range(2):
            await poll(self.e, "sensors")
        self.assertEqual(self.pool.calls.count(("n1", path)), 1)
        self.assertIn('confluent_system_power_watts{node="n1"} 0.0', self.scrape())
        self.assertNotIn("confluent_sensor_unavailable", self.scrape())
        self.assertNotIn("health", self.scrape())
        self.pool.records["sensors/hardware/normalized/total_power"] = [
            ("n1", {"sensors":[{"value":None}]})]
        await poll(self.e, "sensors")
        self.assertNotIn("confluent_system_power_watts", self.scrape())

    def test_v2_only(self):
        for version in (1, None, True, "2", 3):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "version: 2"):
                resolve(dict(version=version, groups=[dict(name="n", sensors=["cpu_power"])]))
        with self.assertRaisesRegex(ValueError, "Move health"):
            resolve(dict(version=2, groups=[dict(name="n", sensors=["health"])]))

    async def test_timeout_partial_and_reconnect(self):
        clients = []

        class Client:
            def __init__(self):
                clients.append(self)
                self.connection = self
                self.closed = False

            def close(self):
                self.closed = True

            async def read(self, path):
                yield {"databynode":{"n1":{"health":{"value":"ok"}}}}
                if len(clients)==1:
                    await asyncio.sleep(2)

        pool = Pool(dict(request_timeout_seconds=0.03, max_concurrent_requests=1), Client)
        got = []
        for status in [False,True]:
            self.assertEqual(bool(await pool.request("n1,n2","health/hardware",
                                                lambda n,d:got.append(n))),status)
        self.assertEqual(got,["n1","n1"])
        self.assertTrue(clients[0].closed)
        pool.close()
        self.assertTrue(clients[1].closed)

    def test_planner_and_units(self):
        self.assertEqual(set(plan("ipmi", {"cpu_power","total_power"}, "auto")),
                         {"power/cpu_power","normalized/total_power"})
        self.assertEqual(set(plan("redfish", {"psu_power","fan_speed"}, "category")),
                         {"power/all","fans/all"})
        self.assertIsNone(decode(dict(name="CPU1 DTS TMargin",value=-30,units="°C"),{"cpu_temp"}))
        self.assertEqual(decode(dict(name="CPU Utilization",value=12,units="% "),{"utilization"})[2],0.12)
        self.assertEqual(decode(dict(value=1,units="kWh"),{"dc_energy"},path="energy/dc_energy")[2],3600000)
        self.assertIsNone(decode(dict(name="CPU Power",value=5,units="A"),{"cpu_power"}))
