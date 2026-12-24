import unittest
from prometheus_client import CollectorRegistry, generate_latest

from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.sensors import Registry, plan, decode
from test_v2 import Fixture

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
        await e.cycle("sensors")
        registry = CollectorRegistry()
        registry.register(e.snapshot)
        output = generate_latest(registry).decode()
        self.assertIn("Coolant inlet temperature in Celsius.", output)
        self.assertIn('confluent_water_inlet_temperature_celsius{node="n"} 23.0', output)
        self.assertNotIn('confluent_cpu_temperature_celsius{', output)
        self.assertIn("confluent_sensor_conflicts_total 1.0", output)
