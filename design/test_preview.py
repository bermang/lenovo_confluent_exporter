import unittest
from pathlib import Path

import yaml

from preview import Loader, resolve


class DesignTest(unittest.TestCase):
    def test_examples(self):
        root = Path(__file__).parent
        new = resolve(yaml.load((root / "config.v2.yaml").read_text(), Loader=Loader))
        with self.assertRaisesRegex(ValueError, "v1/"):
            resolve(yaml.load((root.parent / "v1" / "config.yaml").read_text(), Loader=Loader))
        self.assertEqual(new["groups"][0]["sensors"], ["total_power", "inlet_temp", "avg_cpu_temp"])
        self.assertTrue(all(group["health"] for group in new["groups"]))
        self.assertEqual(new, resolve(dict(version=2, groups=[dict(name="compute")])))

    def test_commented_sensor_catalog(self):
        from lenovo_exporter.sensors import SENSORS
        text = (Path(__file__).parent / "config.v2.yaml").read_text()
        expanded = text.replace("      # - ", "      - ")
        cfg = resolve(yaml.load(expanded, Loader=Loader))
        self.assertEqual(set(cfg["groups"][0]["sensors"]), SENSORS)

    def test_default_and_migration(self):
        group = {"name": "compute", "sensors": ["total_power"]}
        with self.assertRaisesRegex(ValueError, "version: 2"):
            resolve(dict(groups=[group]))
        config = dict(version=2, groups=[group])
        self.assertTrue(resolve(config)["groups"][0]["health"])
        group["health"] = False
        self.assertFalse(resolve(config)["groups"][0]["health"])
        group["health"] = True
        config["health"] = dict(enabled=False)
        self.assertFalse(resolve(config)["groups"][0]["health"])

    def test_health_only(self):
        config = dict(version=2, groups=[dict(name="smms", sensors=[])])
        self.assertTrue(resolve(config)["groups"][0]["health"])
        with self.assertRaises(ValueError):
            resolve(dict(config, health=dict(enabled=False)))

    def test_invalid(self):
        with self.assertRaises(ValueError):
            yaml.load("enabled: true\nenabled: false", Loader=Loader)
        for override in [dict(labels=["node"]), dict(sensors=dict(strategy="unknown")),
                         dict(health=dict(enabled="false")), dict(health=dict(max_age_seconds=45)),
                         dict(groups=[dict(name="bad", sensors=["health"])]),
                         dict(polling=dict(batch_size=0))]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                resolve({**dict(version=2, groups=[dict(name="compute")]), **override})
