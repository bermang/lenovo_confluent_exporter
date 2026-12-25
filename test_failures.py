"""Exercise real pool deadlines with a deterministic in-memory Confluent stream."""
import asyncio
import unittest

from lenovo_exporter.config import resolve
from lenovo_exporter.exposition import registry_for
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.transport import Pool


class FailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mode = "ok"
        self.names = [f"n{i:03}" for i in range(100)]
        self.blocked = asyncio.Event()
        self.resume = asyncio.Event()
        test = self

        class Client:
            connection = None

            async def read(self, path):
                if path.endswith("attributes/current"):
                    yield {"databynode": dict.fromkeys(test.names, {
                        "hardwaremanagement.method":{"value":"ipmi"}})}
                    return
                power = path.endswith("total_power")
                health = path.endswith("health/hardware")
                if test.mode == "disconnect":
                    raise ConnectionResetError()
                if test.mode == "timeout":
                    await asyncio.sleep(5)
                if test.mode == "blocked" and not power:
                    test.blocked.set()
                    await test.resume.wait()
                if test.mode == "blocked" and power:
                    await asyncio.sleep(5)
                for i, node in enumerate(test.names):
                    if test.mode == "partial" and (power or health) and i == 98:
                        await asyncio.sleep(5)
                    if test.mode == "codes" and power and i == 3:
                        continue
                    if test.mode == "codes" and power and i < 3:
                        row = {"error":"private message", "errorcode":[504,502,503][i]}
                    elif health:
                        row = {"health":{"value":"ok"}}
                    elif power:
                        row = {"sensors":[dict(value=420 if test.mode=="ok" else 305, units="W")]}
                    else:
                        row = {"sensors":[dict(value=20, units=chr(176)+"C")]}
                    yield {"databynode":{node:row}}

        cfg = resolve(dict(version=2, groups=[dict(name="g", sensors=["total_power","inlet_temp"])]))
        self.pool = Pool(dict(max_concurrent_requests=2, request_timeout_seconds=.12), Client)
        self.addCleanup(self.pool.close)
        self.e = Exporter(cfg, self.pool)
        self.registry = registry_for(self.e)
        await self.e.refresh()
        self.batch = self.e.snapshot.nodes
        await self.e.sensors(self.batch)
        await self.e.health(self.batch)

    def values(self, metric, kind=None):
        return {s.labels["node"]:s.value for f in self.registry.collect() for s in f.samples
                if s.name == "confluent_"+metric and (not kind or s.labels["collector"] == kind)}

    def reasons(self, kind):
        return {s.labels["node"]:s.labels["reason"] for f in self.registry.collect() for s in f.samples
                if s.name == "confluent_collection_failure_reason" and s.labels["collector"] == kind}

    async def test_partial_100_and_recovery(self):
        last = self.values("collection_last_success_timestamp_seconds", "sensors")
        self.mode = "partial"
        await self.e.sensors(self.batch)
        await self.e.health(self.batch)
        self.assertEqual(self.values("system_power_watts"), dict.fromkeys(self.names[:98],305))
        self.assertEqual(len(self.values("hardware_health")),98)
        self.assertEqual(len(self.values("inlet_temperature_celsius")),100)
        self.assertEqual(self.values("collection_last_success_timestamp_seconds","sensors")["n099"],
                         last["n099"])
        for kind in ("sensors", "health"):
            self.assertEqual(self.reasons(kind), {"n098":"timeout","n099":"timeout"})
            self.assertEqual(sum(self.values("collection_failed",kind).values()),2)
            self.assertEqual(self.values("collection_timeout",kind), self.values("collection_failed",kind))
        self.assertEqual(self.registry.get_sample_value("confluent_client_request_timeouts_total"),2)
        self.mode = "ok"
        await self.e.sensors(self.batch)
        await self.e.health(self.batch)
        self.assertEqual(len(self.values("hardware_health")),100)
        self.assertEqual(self.values("system_power_watts"),dict.fromkeys(self.names,420))
        for kind in ("sensors","health"):
            self.assertEqual(self.reasons(kind),{})
            self.assertEqual(sum(self.values("collection_failed",kind).values()),0)
            self.assertEqual(self.values("collection_timeout",kind),dict.fromkeys(self.names,0))
            for metric in ("collection_failures_total", "collection_timeouts_total"):
                self.assertEqual(self.values(metric, kind),
                                 {name: int(i >= 98) for i, name in enumerate(self.names)})

    async def test_counters_survive_recovery_between_scrapes(self):
        for metric in ("collection_failures_total", "collection_timeouts_total"):
            self.assertEqual(self.values(metric, "sensors"), dict.fromkeys(self.names, 0))
        # Both paths fail per poll. No intervening scrape until recovery.
        for mode in ("timeout", "timeout", "disconnect", "ok"):
            self.mode = mode
            await self.e.sensors(self.batch)
        await self.e.refresh()
        for _ in range(2):
            self.assertEqual(self.values("collection_failed", "sensors"), dict.fromkeys(self.names, 0))
            self.assertEqual(self.values("collection_timeout", "sensors"), dict.fromkeys(self.names, 0))
            self.assertEqual(self.values("collection_failures_total", "sensors"), dict.fromkeys(self.names, 3))
            self.assertEqual(self.values("collection_timeouts_total", "sensors"), dict.fromkeys(self.names, 2))
            self.assertEqual(self.values("collection_failures_total", "health"), dict.fromkeys(self.names, 0))

    async def test_total_timeout_and_disconnect(self):
        self.mode = "timeout"
        await self.e.health(self.batch)
        self.assertFalse(self.values("hardware_health"))
        self.assertEqual(self.reasons("health"),dict.fromkeys(self.names,"timeout"))
        self.mode = "disconnect"
        await self.e.sensors(self.batch)
        self.assertFalse(self.values("system_power_watts"))
        self.assertFalse(self.values("inlet_temperature_celsius"))
        self.assertEqual(self.reasons("sensors"),dict.fromkeys(self.names,"connection"))

    async def test_error_codes_and_missing_node(self):
        self.mode = "codes"
        await self.e.sensors(self.batch)
        self.assertEqual(self.reasons("sensors"),{
            "n000":"timeout", "n001":"credentials", "n002":"unavailable", "n003":"missing_response"})
        self.assertEqual(len(self.values("system_power_watts")), 96)
        self.assertEqual(sum(self.values("collection_timeout","sensors").values()),1)

    async def test_scrape_during_next_path(self):
        self.mode = "blocked"
        task = asyncio.create_task(self.e.sensors(self.batch))
        try:
            await asyncio.wait_for(self.blocked.wait(), 2)
            self.assertEqual(sum(self.values("collection_failures_total","sensors").values()), 0)
            self.assertFalse(self.values("system_power_watts"))
            self.assertEqual(len(self.values("inlet_temperature_celsius")),100)
        finally:
            self.resume.set()
            await task
