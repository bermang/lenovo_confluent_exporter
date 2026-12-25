"""Regression tests for config inheritance and mixed-rate collection."""
import asyncio
import unittest
from unittest.mock import patch

import yaml

from lenovo_exporter.config import Loader, resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.exposition import PrometheusCollector
from lenovo_exporter.sensors import SENSORS
from test_v2 import Fixture, poll


class ConfigTests(unittest.TestCase):
    def test_source_locations(self):
        with self.assertRaisesRegex(ValueError, "port.*line 2.*line 1"):
            yaml.load("port: 1\nport: 2", Loader=Loader)
        with self.assertRaisesRegex(ValueError, r"groups\[0\].intervl.*line 4"):
            resolve(yaml.load("version: 2\ngroups:\n- name: x\n  intervl: 5", Loader=Loader))

    def test_ages_and_profiles(self):
        cfg = resolve(dict(version=2, profiles={"p": ["total_power"]},
                           sensors=dict(interval_seconds=80), health=dict(interval_seconds=180),
                           groups=[dict(name="a", profiles=["p"], sensors=["total_power"]),
                                   dict(name="b", interval_seconds=15, health_interval_seconds=75)]))
        a, b = cfg["groups"]
        self.assertEqual(a["sensors"], ["total_power"])
        from lenovo_exporter.policy import merge
        nodes = {}
        for group in (a,b):
            merge(nodes, group, {group["name"]:{}}, [])
        self.assertEqual(nodes["a"]["sensors"]["total_power"].max_age, 240)
        self.assertEqual(nodes["a"]["health"].max_age, 540)
        self.assertEqual(nodes["b"]["health"].max_age, 225)
        self.assertEqual(len(SENSORS), 18)

    def test_explicit_age(self):
        for section in ("sensors", "health", "group", "group_health"):
            cfg = dict(version=2, groups=[dict(name="a")])
            if section.startswith("group"):
                key = "health_max_age_seconds" if section == "group_health" else "max_age_seconds"
                cfg["groups"][0][key] = 150
            else:
                cfg[section] = {"max_age_seconds": 150}
            with self.subTest(section=section), self.assertRaisesRegex(ValueError, "max_age_seconds"):
                resolve(cfg)

    def test_bad_overrides(self):
        for arg in [dict(profiles=["oops"]), dict(interval_seconds=True),
                    dict(health_interval_seconds=0), dict(strategy="fast")]:
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                resolve(dict(version=2, groups=[dict(name="test", **arg)]))


class MixedRateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = Fixture()
        self.pool.records["attributes/current"] = [("n", {"hardwaremanagement.method": {"value": "ipmi"}})]
        self.cfg = resolve(dict(version=2, groups=[
            dict(name="a", interval_seconds=30, strategy="full", sensors=["cpu_power", "mem_power"]),
            dict(name="b", strategy="full", sensors=["cpu_power"], interval_seconds=10,
                 health_interval_seconds=15)]))
        self.e = Exporter(self.cfg, self.pool)
        await self.e.refresh()
        self.path = "sensors/hardware/all/all"
        self.pool.records[self.path] = [("n", {"sensors":[
            dict(name="CPU Power", value=10, units="W"),
            dict(name="Mem Power", value=20, units="W")]})]

    def values(self):
        return {s.name: s.value for f in PrometheusCollector(self.e.snapshot).collect() for s in f.samples}

    async def test_overlap_and_per_selector_expiry(self):
        await poll(self.e, "sensors", {10, 30})
        self.assertEqual(self.pool.calls.count(("n", self.path)), 1)
        self.pool.records[self.path][0][1]["sensors"][1]["value"] = 99
        await poll(self.e, "sensors", {10})
        self.assertEqual(self.values()["confluent_memory_power_watts"], 20)
        with patch("lenovo_exporter.snapshot.time.monotonic",
                   return_value=self.e.snapshot.discovered + 40):
            samples = self.values()
            self.assertNotIn("confluent_cpu_power_watts", samples)
            self.assertIn("confluent_memory_power_watts", samples)
        await poll(self.e, "health", {60})
        self.assertNotIn(("n","health/hardware"), self.pool.calls)
        await poll(self.e, "health", {15})
        self.assertIn(("n","health/hardware"), self.pool.calls)

    async def test_failure_survives_unrelated_success(self):
        self.pool.records[self.path] = [("n", {"error": "timeout", "errorcode": 504})]
        await poll(self.e, "sensors", {30})
        self.pool.records[self.path] = [("n", {"sensors": []})]
        await poll(self.e, "sensors", {10})
        self.assertEqual(self.values()["confluent_collection_failed"], 1)
        self.assertEqual(self.values()["confluent_collection_failures_total"], 1)
        await poll(self.e, "sensors", {30})
        self.assertEqual(self.values()["confluent_collection_failed"], 0)
        self.assertEqual(self.values()["confluent_collection_failures_total"], 1)
        self.assertEqual(self.values()["confluent_collection_timeouts_total"], 1)

    async def test_refresh_coincidence_and_overrun(self):
        self.cfg["collective"] = True
        self.cfg["polling"].update(discovery_interval_seconds=180)
        clock = [0]
        calls = []

        async def sleep(delay):
            clock[0] += delay
            if clock[0] > 240:
                raise asyncio.CancelledError()

        async def refresh(ownership_only):
            calls.append((clock[0], ownership_only))
            if len(calls) == 1:
                clock[0] += 72

        with patch("lenovo_exporter.runtime.time") as timer, patch(
                "lenovo_exporter.runtime.asyncio.sleep", sleep), patch.object(self.e, "refresh", refresh):
            timer.monotonic.side_effect = lambda: clock[0]
            with self.assertRaises(asyncio.CancelledError):
                await self.e.refresh_metadata()
        self.assertEqual(calls, [(60, True), (180, False), (240, True)])
        self.assertEqual(self.e.snapshot.overruns["metadata"], 1)
