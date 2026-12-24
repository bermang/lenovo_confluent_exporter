"""Validate configuration and resolve version-specific defaults."""

import re

import yaml

SENSORS = {
    "total_power", "inlet_temp", "avg_cpu_temp", "dc_energy", "cpu_power",
    "mem_power", "fan_power", "psu_power", "cpu_temp", "dimm_temp", "pcie_temp",
    "exhaust_temp", "fan_speed", "airflow", "voltage", "utilization", "cpu_margin",
    "pdb_temp",
}
RESERVED = "node state cpu dimm slot fan rotor psu rail sensor collector selector le quantile job instance".split()


class Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("Duplicate YAML key")
        return result


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fields(data, allowed, path):
    check(isinstance(data, dict), f"{path} must be a mapping")
    extra = set(data).difference(allowed)
    check(not extra, f"Unknown fields in {path}: {extra}")


def unique(values, path):
    check(isinstance(values, list) and all(isinstance(v, str) for v in values),
          f"{path} must be a list of strings")
    check(len(values) == len(set(values)), f"Duplicate entries in {path}")
    return values


def resolve(data):
    fields(data, "version groups port collective labels polling sensors health".split(), "root")
    version = data.get("version", 1)
    check(type(version) is int and version in (1, 2), "Expected version 1 or 2")
    if version == 1:
        fields(data, "version groups port collective labels".split(), "legacy config")
    result = dict(version=version, port=data.get("port", 13101),
                  collective=data.get("collective", False), groups=[])
    check(type(result["port"]) is int and 1 <= result["port"] <= 65535, "Invalid port")
    check(type(result["collective"]) is bool, "collective must be boolean")
    result["labels"] = unique(data.get("labels", []), "labels")
    for label in result["labels"]:
        check(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", label)
              and not label.startswith("__") and label not in RESERVED, f"Invalid label {label}")

    defaults = {
        "polling": dict(batch_size=32, max_concurrent_requests=2,
                        request_timeout_seconds=20, metadata_interval_seconds=300),
        "health": dict(enabled=True, interval_seconds=60, max_age_seconds=180),
        "sensors": dict(strategy="auto", interval_seconds=30, max_age_seconds=90),
    }
    for section, base in defaults.items():
        overrides = data.get(section, {})
        fields(overrides, base, section)
        opts = result[section] = {**base, **overrides}
        for key, value in opts.items():
            if key == "enabled":
                check(type(value) is bool, "health.enabled must be boolean")
            elif key == "strategy":
                check(value in ("auto", "targeted", "category", "full"), "Invalid strategy")
            else:
                check(type(value) is int and value > 0, f"Invalid {section}.{key}")
        if "max_age_seconds" in opts:
            check(opts["max_age_seconds"] > opts["interval_seconds"],
                  f"{section} max age must exceed interval")

    groups = data.get("groups")
    check(isinstance(groups, list) and groups, "At least one group is required")
    names = set()
    for group in groups:
        fields(group, ["name", "sensors"] + (["health"] if version == 2 else []), "group")
        name = group.get("name")
        check(isinstance(name, str) and name.strip() and "/" not in name and name not in (".", "..") and name not in names, "Invalid or duplicate group")
        names.add(name)
        requested = unique(group.get("sensors", []), name)
        legacy_health = version == 1 and "health" in requested
        selected = [s for s in requested if not (legacy_health and s == "health")]
        check(set(selected) <= SENSORS, f"Unknown sensors for {name}: {set(selected) - SENSORS}")
        if version == 1:
            check(set(selected) <= {"total_power", "avg_cpu_temp", "inlet_temp", "cpu_power",
                                    "mem_power", "dc_energy"}, "Use version 2 for new sensors")
        enabled = group.get("health", True) if version == 2 else legacy_health
        check(type(enabled) is bool, f"Invalid health flag for {name}")
        result["groups"].append(dict(name=name, sensors=selected,
                                     health=result["health"]["enabled"] and enabled))
    check(any(g["health"] or g["sensors"] for g in result["groups"]), "No active collectors")
    return result
