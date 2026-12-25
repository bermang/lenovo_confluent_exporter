import unittest
from prometheus_client import CollectorRegistry, generate_latest

from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.exposition import PrometheusCollector
from lenovo_exporter.sensors import Registry, plan, decode
from test_v2 import Fixture, poll

WATER = dict(category="temperature", match="Water Inlet Temp", unit="\u00b0C",
             metric="water_inlet_temperature_celsius", description="Coolant inlet temperature in Celsius.")


def config(**group):
    return resolve(dict(version=2, custom_sensors=dict(water=WATER),
                        profiles={"basic": ["total_power"]}, groups=[dict(name="n", **group)]))


class RegistryTests(unittest.TestCase):
    def test_mixed_selection(self):
        group = config(collect=["power", "temperature"], profiles=["basic"],
                       sensors=["fan_speed", "total_power"])["groups"][0]
        keys = group["sensors"]
        self.assertEqual(keys.count("total_power"), 1)
        self.assertTrue({"water","fan_speed","cpu_power","cpu_temp","psu_power"} <= set(keys))
        self.assertNotIn("voltage", keys)
        with self.assertRaises(ValueError):
            config(collect=["typo"])

    def test_custom(self):
        reg = Registry({"water": WATER})
        reading = dict(name=WATER["match"], value=0, units=WATER["unit"])
        self.assertEqual(reg.decode(reading, {"water"})[2], 0)
        self.assertIsNone(reg.decode(dict(reading, name="Water Inlet Temp 1"), {"water"}))
        self.assertIsNone(reg.decode(dict(reading, units="F"), {"water"}))
        self.assertIsNone(Registry().decode(reading, {"water"}))
        self.assertEqual(reg.match.cache_info().maxsize, 2048)
        for change in [dict(metric="system_power_watts"), dict(metric="client_retries"),
                       dict(metric="scheduler_jobs_pending"), dict(metric="expired_samples"),
                       dict(match="Ambient Temp"), dict(metric="discovery_success")]:
            with self.assertRaises(ValueError):
                Registry({"water":dict(WATER, **change)})

    def test_planning(self):
        self.assertEqual(plan("ipmi", {"cpu_power","mem_power","psu_power"},"auto"),
                         {"power/all":{"cpu_power","mem_power","psu_power"}})
        self.assertEqual(set(plan("redfish", {"cpu_power","dc_energy"},"auto")),
                         {"power/cpu_power","energy/dc_energy"})
        self.assertEqual(set(plan("redfish", {"total_power","avg_cpu_temp","inlet_temp","cpu_temp"},"full")),
                         {"normalized/total_power","normalized/inlet_temp","normalized/average_cpu_temp","all/all"})
        self.assertIsNone(decode(dict(name="Ambient Temp",value=23,units="\u00b0C"),
                                 {"inlet_temp"},path="all/all"))


class CollectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_and_conflict(self):
        pool = Fixture()
        pool.records["attributes/current"] = [("n",{"hardwaremanagement.method":{"value":"ipmi"}})]
        path = "sensors/hardware/temperature/all"
        pool.records[path] = [("n", {"sensors":[
            dict(name="Water Inlet Temp", value=23, units="\u00b0C"),
            dict(name="CPU1 Die", value=46, units="\u00b0C"),
            dict(name="CPU 1 Temp", value=42, units="\u00b0C")]})]
        e = Exporter(config(sensors=["cpu_temp","water"]), pool)
        await e.refresh()
        await poll(e, "sensors")
        registry = CollectorRegistry()
        registry.register(PrometheusCollector(e.snapshot))
        output = generate_latest(registry).decode()
        self.assertIn("Coolant inlet temperature in Celsius.", output)
        self.assertIn('confluent_water_inlet_temperature_celsius{node="n"} 23.0', output)
        self.assertNotIn('confluent_cpu_temperature_celsius{', output)
        self.assertIn("confluent_sensor_conflicts_total 1.0", output)

    async def test_bulk_inlet_per_node_fallback(self):
        for strategy, path in [("category", "temperature/all"), ("full", "all/all")]:
            pool = Fixture()
            valid = dict(name="Ambient Temp", value=0, units=chr(176)+"C")
            cases = [[valid], [], [valid, valid], [dict(valid, units="F")],
                     [dict(valid, value=float("nan"))], [dict(valid, value=None)]]
            names = [f"n{i}" for i in range(len(cases))]
            pool.records["attributes/current"] = [
                (n, {"hardwaremanagement.method":{"value":"redfish"}}) for n in names]
            pool.records["sensors/hardware/"+path] = [
                (n, {"sensors": readings}) for n, readings in zip(names, cases)]
            inlet = "sensors/hardware/normalized/inlet_temp"
            pool.records[inlet] = [(n, {"sensors":[dict(valid, value=21)]}) for n in names[1:]]
            e = Exporter(config(sensors=["cpu_temp","inlet_temp"], strategy=strategy), pool)
            await e.refresh()
            await poll(e, "sensors")
            self.assertEqual(pool.calls[1:], [(",".join(names), "sensors/hardware/"+path),
                                              (",".join(names[1:]), inlet)])
            values = {s.labels["node"]:s.value for f in PrometheusCollector(e.snapshot).collect() for s in f.samples
                      if s.name == "confluent_inlet_temperature_celsius"}
            self.assertEqual(values, {n:21 if n != "n0" else 0 for n in names})

    async def test_inlet_only_and_ipmi_use_normalized(self):
        for method, keys in [("redfish", ["inlet_temp"]), ("ipmi", ["cpu_temp","inlet_temp"])]:
            pool = Fixture()
            pool.records["attributes/current"] = [("n",{"hardwaremanagement.method":{"value":method}})]
            pool.records["sensors/hardware/all/all"] = [("n",{"sensors":[
                dict(name="Ambient Temp", value=21, units=chr(176)+"C")]})]
            e = Exporter(config(sensors=keys, strategy="full"), pool)
            await e.refresh()
            await poll(e, "sensors")
            self.assertEqual(pool.calls[-1], ("n", "sensors/hardware/normalized/inlet_temp"))
            self.assertEqual(len(pool.calls), len(keys)+1)

    async def test_bulk_inlet_after_unsupported_normalized(self):
        pool = Fixture()
        pool.records["attributes/current"] = [("n",{"hardwaremanagement.method":{"value":"redfish"}})]
        path = "sensors/hardware/temperature/all"
        pool.records[path] = [("n", {"sensors":[]})]
        inlet = "sensors/hardware/normalized/inlet_temp"
        pool.records[inlet] = [("n", {"error":"missing","errorcode":404})]
        e = Exporter(config(sensors=["cpu_temp", "inlet_temp"]), pool)
        await e.refresh()
        await poll(e, "sensors")
        pool.records[path] = [("n", {"sensors":[dict(name="Ambient Temp", units=chr(176)+"C", value=22)]})]
        await poll(e, "sensors")
        self.assertEqual(pool.calls.count(("n",inlet)), 1)
        self.assertNotIn("inlet_temp", e.snapshot.records["n","sensors"][3])
        self.assertIn("inlet_temp", e.snapshot.records["n","sensors"][2])
