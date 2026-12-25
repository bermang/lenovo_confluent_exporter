"""Snapshot isolation and exposition rules, independent of Confluent."""
import unittest
from unittest.mock import patch

from lenovo_exporter.config import resolve
from lenovo_exporter.exposition import PrometheusCollector
from lenovo_exporter.policy import merge
from lenovo_exporter.snapshot import Snapshot


POWER = "confluent_system_power_watts"


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        cfg = resolve(dict(version=2, labels=["rack"],
                           groups=[dict(name="g", sensors=["total_power"])]))
        self.store = Snapshot(cfg)
        members = {}
        merge(members, cfg["groups"][0], {"n":{"custom.labels.rack":"A"}}, cfg["labels"])
        self.member = members["n"]
        self.store.membership(members, {"g": True})
        self.stamp = self.store.discovered
        self.write(100)

    def write(self, watts):
        self.store.update("n", self.member, "sensors", True,
                          {"total_power": (self.stamp, {(POWER, ()): watts})},
                          attempted={"total_power"})

    def samples(self):
        return {s.name: s.value for family in PrometheusCollector(self.store).collect()
                for s in family.samples}

    def test_one_cutoff_and_exact_boundary(self):
        self.store.update("n", self.member, "sensors", False, {},
                          attempted={"total_power"}, errors={"total_power"})
        with patch("lenovo_exporter.snapshot.time.monotonic",
                   side_effect=[self.stamp+89, self.stamp+90]) as clock:
            fresh = self.samples()
            stale = self.samples()
            self.assertEqual(clock.call_count, 2)
        self.assertEqual(fresh[POWER], 100)
        self.assertEqual(fresh["confluent_collection_success"], 0)
        self.assertNotIn(POWER, stale)
        self.assertEqual(stale["confluent_expired_samples"], 1)
        self.write(0)
        self.assertEqual(self.samples()[POWER], 0)
        self.assertEqual(self.samples()["confluent_expired_samples"], 0)

    def test_explicit_empty(self):
        self.store.update("n", self.member, "sensors", True,
                          {"total_power": (self.stamp, {})},
                          attempted={"total_power"}, missing={"total_power"})
        output = self.samples()
        self.assertNotIn(POWER, output)
        self.assertEqual(output["confluent_sensor_unavailable"], 1)
        self.assertEqual(output["confluent_expired_samples"], 0)

    def test_old_view_survives_reassignment(self):
        captured = self.store.capture()
        self.write(200)
        self.store.membership({}, {"g":True})
        self.write(300)  # A late result from the old owner.
        self.assertNotIn(POWER, self.samples())
        with patch.object(self.store, "capture", return_value=captured):
            self.assertEqual(self.samples()[POWER], 100)
            self.assertEqual(self.samples()["confluent_managed_nodes"], 1)

    def test_expired_membership(self):
        with patch("lenovo_exporter.snapshot.time.monotonic", return_value=self.stamp+600):
            output = self.samples()
        self.assertNotIn(POWER, output)
        self.assertNotIn("confluent_collection_success", output)
        self.assertEqual(output["confluent_discovery_success"], 0)
        self.assertEqual(output["confluent_managed_nodes"], 0)
