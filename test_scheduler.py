"""Scheduler invariants using local fixtures, with no BMC or Confluent dependency."""
import asyncio
import unittest

from lenovo_exporter.admission import Admission
from lenovo_exporter.config import resolve
from lenovo_exporter.policy import Schedule
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.scheduler import build, Job, ordered
from unittest.mock import Mock


def config(**settings):
    return resolve(dict(version=2, polling=settings, labels=["rack"],
                        groups=[dict(name="compute", sensors=["total_power"])]))


def members(count=128):
    return {f"node{i:03}": dict(method="ipmi", labels=(str(i % 4),),
                                health=Schedule(60),
                                sensors={"total_power": Schedule(30)})
            for i in range(count)}


class SchedulerTests(unittest.TestCase):
    def test_defaults_and_validation(self):
        settings = config()["polling"]
        self.assertEqual(settings["batch_size"], 100)
        self.assertEqual(settings["max_concurrent_requests"], 2)
        self.assertEqual(config(scheduling="distributed"), config())
        with self.assertRaisesRegex(ValueError, "Remove polling.scheduling"):
            config(scheduling="cycle")
        for bad in [dict(ownership_interval_seconds=12), dict(max_requests_per_second=0), dict(scheduling="burst"),
                    dict(distribution="typo"), dict(startup_spread_seconds=-1),
                    dict(methods=dict(ipmi=dict(batch_size=True)))]:
            with self.assertRaises(ValueError):
                config(**bad)

    def test_stable_distribution_and_method_size(self):
        nodes = members()
        cfg = config(methods=dict(ipmi=dict(batch_size=16)))
        lanes = dict(build(cfg, nodes, 0))
        reverse = dict(build(cfg, dict(reversed(list(nodes.items()))), 0))
        for key, jobs in lanes.items():
            self.assertEqual(len(jobs), 8)
            self.assertEqual([list(j.batch) for j in jobs], [list(j.batch) for j in reverse[key]])
            self.assertEqual(set().union(*(j.batch for j in jobs)), set(nodes))
            interval = 60 if key[0] == "health" else 30
            self.assertAlmostEqual(jobs[-1].next() - jobs[0].next(), interval * 7 / 8)
        self.assertNotEqual(ordered(nodes), sorted(nodes))

    def test_batch_order_is_internal(self):
        self.assertNotIn("distribution", config()["polling"])
        for mode in ("hash", "sorted", "rack"):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "distribution"):
                config(distribution=mode)

    def test_small_installation_first_read(self):
        nodes = members(6)
        for node in list(nodes.values())[3:]:
            node["method"] = "redfish"
        lanes = dict(build(config(), nodes, 10))
        self.assertEqual(lanes["health","ipmi"][0].next(), 10)
        for jobs in lanes.values():
            self.assertLess(jobs[0].next(), 11)
        explicit = dict(build(config(startup_spread_seconds=12), nodes, 10))
        self.assertEqual(explicit["sensors","redfish"][0].next(), 19)

    def test_preserve_coincidence_and_skip(self):
        nodes = members()
        for member in nodes.values():
            member["sensors"]["cpu_power"] = Schedule(10)
        jobs = dict(build(config(),nodes,0))["sensors","ipmi"]
        for job in jobs:
            self.assertAlmostEqual((job.deadlines[30]-job.deadlines[10]) % 10, 0)
        job = Job({}, {10: 0, 30: 0})
        self.assertEqual(job.advance({10,30}, 37),4)
        self.assertEqual(job.deadlines,{10:40,30:60})


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_preference_with_progress(self):
        gate = Admission(dict(max_concurrent_requests=1))
        order = []

        async def request(label):
            await gate.acquire(label.startswith("h"), "ipmi")
            order.append(label)
            await gate.release("ipmi")

        await gate.acquire(False, "ipmi")
        tasks = [asyncio.create_task(request(n)) for n in ["sensor","h1","h2","h3","h4"]]
        await asyncio.sleep(0)
        await gate.release("ipmi")
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        self.assertEqual(order, ["h1","h2","h3","sensor","h4"])

    async def test_method_limit_and_cancel(self):
        gate = Admission(dict(max_concurrent_requests=3,
                              methods=dict(ipmi=dict(max_concurrent_requests=1))))
        await gate.acquire(False, "ipmi")
        waiting = asyncio.create_task(gate.acquire(True, "ipmi"))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        await asyncio.wait_for(gate.acquire(False, "redfish"), 1)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        self.assertFalse(gate.queue)
        await gate.release("redfish")
        await gate.release("ipmi")
        self.assertEqual(sum(gate.active.values()),0)

    async def test_pacing(self):
        gate = Admission(dict(max_concurrent_requests=2, max_requests_per_second=50))
        times = []

        async def request():
            await gate.acquire(False, "ipmi")
            times.append(asyncio.get_running_loop().time())
            await gate.release("ipmi")

        await asyncio.wait_for(asyncio.gather(*(request() for _ in range(4))),1)
        self.assertGreaterEqual(min(b-a for a,b in zip(times,times[1:])),.019)

    async def test_slow_batch_and_refresh(self):
        exporter = Exporter(config(batch_size=1, startup_spread_seconds=1), Mock(metrics=None))
        nodes = members(4)
        for member in nodes.values():
            member["health"] = None
        exporter.snapshot.membership(nodes)
        started = []
        second = asyncio.Event()
        release = asyncio.Event()

        async def poll(batch, due):
            started.extend(batch)
            if len(started) == 1:
                await release.wait()
            else:
                second.set()

        exporter.sensors = poll
        dispatcher = exporter.dispatcher
        task = asyncio.create_task(dispatcher.run())
        try:
            await asyncio.wait_for(second.wait(), 2)
            exporter.snapshot.membership({n: dict(m) for n,m in nodes.items()})
            self.assertIs(exporter.snapshot.nodes[started[0]], nodes[started[0]])
            dispatcher.changed.set()
            release.set()
            await asyncio.sleep(.1)
            self.assertEqual(len(set(started)), len(started))
            self.assertFalse(task.done())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
