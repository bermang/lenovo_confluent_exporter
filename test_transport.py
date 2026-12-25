from test_v2 import poll
import asyncio
import unittest
from unittest.mock import patch

from prometheus_client import generate_latest

from lenovo_exporter.config import resolve
from lenovo_exporter.runtime import Exporter
from lenovo_exporter.exposition import registry_for
from lenovo_exporter.transport import Pool, local_manager, owned


class Groups:
    def __init__(self):
        self.calls = []
        self.failed = set()
        self.nodes = {"a": ["n1", "n2"], "b": ["n3"]}

    async def request(self, target, path, accept):
        self.calls.append((target, path))
        name = target.split("@")[0].strip("()")
        if name in self.failed:
            return False
        for node in self.nodes.get(name, name.split(",")):
            accept(node, {"collective.manager": {"value": "ctr01"},
                          "custom.labels.rack": {"value": "R1"},
                          "custom.labels.extra": {"value": "ignored"}})
        return True


def config(collective=True):
    return resolve(dict(version=2, collective=collective, labels=["rack"],
                        groups=[dict(name="a", sensors=["total_power"]), dict(name="b", sensors=[])]))


class OwnershipTests(unittest.IsolatedAsyncioTestCase):
    @patch("lenovo_exporter.transport.local_manager", return_value="ctr01")
    async def test_refresh_and_reassignment(self, identity):
        pool = Groups()
        e = Exporter(config(), pool)
        await e.refresh()
        self.assertEqual(e.snapshot.nodes["n1"]["labels"], ("R1",))
        self.assertNotIn("custom.labels.extra", e.discovery.cache["a"][1]["n1"])
        await poll(e, "health")
        await poll(e, "sensors")
        self.assertIn(("(n1,n2,n3)@collective.manager==ctr01", "health/hardware"), pool.calls)
        self.assertIn(("(n1,n2)@collective.manager==ctr01",
                       "sensors/hardware/normalized/total_power"), pool.calls)
        pool.calls.clear()
        pool.nodes["a"] = ["n2", "n4"]
        await e.refresh(ownership_only=True)
        self.assertEqual(set(e.snapshot.nodes), {"n2","n3","n4"})
        self.assertNotIn(("n1","health"), e.snapshot.records)
        self.assertEqual(pool.calls, [(owned("a","ctr01"),"nodes/"),
                                     (owned("n4","ctr01"),"attributes/current"),
                                     (owned("b","ctr01"),"nodes/")])
        pool.failed.add("b")
        await e.refresh(True)
        self.assertEqual(set(e.snapshot.nodes), {"n2","n4"})
        self.assertFalse(e.snapshot.discovery_ok)
        pool.failed.clear()
        await e.refresh(True)
        self.assertTrue(e.snapshot.discovery_ok)
        self.assertIn("n3", e.snapshot.nodes)

    @patch("lenovo_exporter.transport.local_manager", return_value="ctr01")
    async def test_unassigned_and_other_manager(self, identity):
        pool = Groups()
        async def read(target, path, accept):
            accept("n1", {"other": {}})
            accept("n2", {"collective.manager":{"value":"ctr02"}})
            return True
        pool.request = read
        e = Exporter(config(), pool)
        with self.assertLogs(level="WARNING"):
            await e.refresh()
        self.assertEqual(e.snapshot.nodes, {})

    async def test_standalone_failure_isolated(self):
        pool = Groups()
        e = Exporter(config(False), pool)
        await e.refresh()
        pool.failed.add("a")
        pool.nodes["b"] = ["n4"]
        await e.refresh()
        self.assertEqual(set(e.snapshot.nodes), {"n1","n2","n4"})
        self.assertEqual(e.snapshot.groups, {"a":False,"b":True})
        with patch("lenovo_exporter.discovery.time.monotonic", return_value=e.snapshot.discovered+601):
            await e.refresh()
        self.assertEqual(set(e.snapshot.nodes), {"n4"})
        self.assertTrue(all("@" not in target for target, _ in pool.calls))

    def test_identity(self):
        with patch("pathlib.Path.read_text", return_value=" "):
            with self.assertRaises(ValueError):
                local_manager()
        with patch("pathlib.Path.read_text", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                local_manager()
        for name in ("", "a,b", "a@b", "name/other"):
            with patch("pathlib.Path.read_text", return_value=name), self.assertRaises(ValueError):
                local_manager()
        for value in ({"manager": "ctr01"}, {"enabled": True}, "true", 1):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "collective: true"):
                config(value)


class PoolTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_and_expiry(self):
        clients = []
        class Client:
            def __init__(self):
                self.connection = self
                self.closed = False
                clients.append(self)
            def close(self):
                self.closed = True
            async def read(self, path):
                if len(clients) == 1:
                    raise ConnectionResetError()
                yield {"item":{"href":"node01/"}}

        p = Pool(config()["polling"], Client)
        seen = []
        self.assertTrue(await p.request("a","nodes/",lambda name,d:seen.append(name)))
        self.assertEqual(seen, ["node01"])
        self.assertTrue(clients[0].closed)
        with patch("lenovo_exporter.transport.time.monotonic", return_value=p.idle[0][0]+301):
            p.expire()
        self.assertTrue(clients[1].closed)
        reg = registry_for(Exporter(config(),p))
        data = generate_latest(reg)
        self.assertIn(b"confluent_client_retries_total 1.0", data)
        self.assertIn(b"confluent_client_connections_idle 0.0", data)

    async def test_no_retry_after_partial_result(self):
        class Client:
            async def read(self, path):
                yield {"databynode":{"n":{}}}
                raise ConnectionResetError()
        p = Pool(config()["polling"],Client)
        seen = []
        self.assertFalse(await p.request("a","health/hardware",lambda n,d:seen.append(n)))
        self.assertEqual(seen,["n"])
        self.assertFalse(p.idle)
