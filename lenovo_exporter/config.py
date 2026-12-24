"""Validate configuration and resolve version-specific defaults."""

import re
from typing import TypedDict

import yaml

from .sensors import Registry, LEGACY

STRATEGIES = ("auto", "targeted", "category", "full")
RESERVED = frozenset("node state cpu dimm slot fan rotor psu rail sensor collector selector le quantile job instance".split())


class Group(TypedDict):
    name: str
    sensors: list[str]
    interval_seconds: int
    max_age_seconds: int
    strategy: str
    health: bool
    health_interval_seconds: int
    health_max_age_seconds: int


class SensorSettings(TypedDict):
    interval_seconds: int
    max_age_seconds: int
    strategy: str


class HealthSettings(TypedDict):
    interval_seconds: int
    max_age_seconds: int
    enabled: bool


class Config(TypedDict):
    version: int
    port: int
    collective: bool
    manager: str | None
    labels: list[str]
    polling: dict
    sensors: SensorSettings
    health: HealthSettings
    groups: list[Group]
    custom_sensors: dict[str, dict[str, str]]


class Marked(dict):
    """Keep source locations for errors without adding fields to the output."""


def location(data, key):
    line = getattr(data, "lines", {}).get(key)
    return f" (line {line})" if line else ""


class Loader(yaml.SafeLoader):
    def construct_yaml_map(self, node):
        result = Marked()
        result.lines = {}
        yield result
        if any(k.tag == "tag:yaml.org,2002:merge" for k, _ in node.value):
            raise ValueError(f"YAML merge keys are unsupported at line {node.start_mark.line+1}. Use profiles.")
        for k, v in node.value:
            key = self.construct_object(k)
            line = k.start_mark.line + 1
            if not isinstance(key, str):
                raise ValueError(f"Expected a string key at line {line}")
            if key in result:
                raise ValueError(f"Duplicate YAML key {key!r} at line {line}, first defined at line {result.lines[key]}")
            result.lines[key] = line
            result[key] = self.construct_object(v)


Loader.add_constructor("tag:yaml.org,2002:map", Loader.construct_yaml_map)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fields(data, allowed, path):
    check(isinstance(data, dict), f"{path} must be a mapping")
    extra = set(data).difference(allowed)
    if extra:
        key = next(k for k in data if k in extra)
        raise ValueError(f"Unknown field {path}.{key}{location(data, key)}")


def unique(values, path):
    check(isinstance(values, list) and all(isinstance(v, str) for v in values),
          f"{path} must be a list of strings")
    check(len(values) == len(set(values)), f"Duplicate entries in {path}")
    return values


def positive(value, path, source, key):
    check(type(value) is int and value > 0,
          f"{path} must be a positive integer{location(source, key)}")
    return value


def timing(source, base, path, prefix=""):
    interval_key = prefix + "interval_seconds"
    age_key = prefix + "max_age_seconds"
    interval = positive(source.get(interval_key, base["interval_seconds"]),
                        f"{path}.{interval_key}", source, interval_key)
    age = positive(source.get(age_key, base.get("max_age_seconds", interval * 3)),
                   f"{path}.{age_key}", source, age_key)
    check(age > interval, f"{path}.{age_key} must exceed {interval_key} ({interval})"
          + (location(source, age_key) or location(source, interval_key)))
    return interval, age


def valid_manager(name):
    return re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name) is not None


def resolve(data) -> Config:
    fields(data, "version groups port collective labels polling sensors health profiles custom_sensors".split(), "root")
    version = data.get("version", 1)
    check(type(version) is int and version in (1, 2), "Expected version 1 or 2" + location(data, "version"))
    if version == 1:
        fields(data, "version groups port collective labels".split(), "legacy config")
    result = dict(version=version, port=data.get("port", 13101),
                  collective=data.get("collective", False), groups=[])
    check(type(result["port"]) is int and 1 <= result["port"] <= 65535, "Invalid port" + location(data, "port"))
    result["manager"] = None
    if version == 2 and isinstance(result["collective"], dict):
        section = result["collective"]
        fields(section, ("enabled", "manager"), "collective")
        result["collective"] = section.get("enabled", True)
        if "manager" in section:
            name = section["manager"]
            check(isinstance(name, str) and valid_manager(name),
                  "Invalid collective.manager" + location(section, "manager"))
            result["manager"] = name
    check(type(result["collective"]) is bool, "collective must be boolean" + location(data, "collective"))
    result["labels"] = unique(data.get("labels", []), "labels")
    for label in result["labels"]:
        check(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", label)
              and not label.startswith("__") and label not in RESERVED, f"Invalid label {label}" + location(data, "labels"))

    polling = dict(batch_size=32, max_concurrent_requests=2,
                   request_timeout_seconds=20, metadata_interval_seconds=300,
                   ownership_interval_seconds=60, idle_timeout_seconds=300)
    overrides = data.get("polling", {})
    extra = {"scheduling", "distribution", "max_requests_per_second",
             "startup_spread_seconds", "methods"}
    fields(overrides, set(polling) | extra, "polling")
    for key in polling.keys() & overrides.keys():
        polling[key] = positive(overrides[key], f"polling.{key}", overrides, key)
    for key in ("max_requests_per_second", "startup_spread_seconds"):
        polling[key] = (positive(overrides[key], f"polling.{key}", overrides, key)
                        if key in overrides else None)
    mode = overrides.get("scheduling", "distributed" if version == 2 else "cycle")
    check(mode in ("distributed", "cycle"), "Expected distributed or cycle scheduling")
    polling["scheduling"] = mode
    order = overrides.get("distribution", "hash" if mode == "distributed" else "sorted")
    check(order in ("hash", "sorted", "rack"), "Expected hash, sorted or rack distribution")
    check(order != "rack" or "rack" in result["labels"], "Rack distribution needs the rack label")
    polling["distribution"] = order
    methods = overrides.get("methods", {})
    fields(methods, ("ipmi", "redfish", "other"), "polling.methods")
    polling["methods"] = {}
    for method, options in methods.items():
        path = f"polling.methods.{method}"
        fields(options, ("batch_size", "max_concurrent_requests"), path)
        polling["methods"][method] = {
            k: positive(v, f"{path}.{k}", options, k) for k, v in options.items()
        }
    result["polling"] = polling

    for section, default_interval, option, default_value in (
        ("sensors", 30, "strategy", "auto"), ("health", 60, "enabled", True)
    ):
        raw = data.get(section, {})
        fields(raw, (option, "interval_seconds", "max_age_seconds"), section)
        interval, age = timing(raw, {"interval_seconds": default_interval}, section)
        result[section] = {"interval_seconds": interval, "max_age_seconds": age,
                           option: raw.get(option, default_value)}
    check(type(result["health"]["enabled"]) is bool,
          "health.enabled must be boolean" + location(data.get("health"), "enabled"))
    check(result["sensors"]["strategy"] in STRATEGIES,
          f"sensors.strategy must be one of {STRATEGIES}" + location(data.get("sensors"), "strategy"))

    custom = data.get("custom_sensors", {})
    check(isinstance(custom, dict), "custom_sensors must be a mapping")
    registry = Registry(custom)
    result["custom_sensors"] = {name: dict(fields) for name, fields in custom.items()}
    selectors = registry.definitions.keys()

    profiles = data.get("profiles", {})
    check(isinstance(profiles, dict), "profiles must map names to sensor lists")
    for name, values in profiles.items():
        path = f"profiles.{name}" + location(profiles, name)
        check(isinstance(name, str) and name.strip(), f"Invalid profile name in {path}")
        invalid = set(unique(values, path)) - selectors
        check(not invalid, f"Unknown sensors in {path}: {sorted(invalid)}")

    groups = data.get("groups")
    check(isinstance(groups, list) and groups, "At least one group is required")
    names = set()
    for index, group in enumerate(groups):
        path = f"groups[{index}]"
        allowed = {"name", "sensors"}
        if version == 2:
            allowed.update(Group.__annotations__, ["profiles", "collect"])
        fields(group, allowed, path)
        name = group.get("name")
        check(isinstance(name, str) and name.strip() == name and name and "/" not in name
              and name not in (".", "..") and name not in names,
              f"Invalid or duplicate {path}.name {name!r}" + location(group, "name"))
        names.add(name)
        requested = unique(group.get("sensors", []), f"{path}.sensors" + location(group, "sensors"))
        legacy_health = version == 1 and "health" in requested
        selected = []
        for category in unique(group.get("collect", []), f"{path}.collect"):
            check(category in registry.categories, f"Unknown category {category!r} in {path}"
                  + location(group, "collect"))
            selected.extend(sorted(registry.categories[category]))
        for profile in unique(group.get("profiles", []), f"{path}.profiles"):
            check(profile in profiles, f"Unknown profile {profile!r} in {path}" + location(group, "profiles"))
            selected.extend(profiles[profile])
        selected.extend(k for k in requested if not (legacy_health and k == "health"))
        invalid = set(selected) - (LEGACY.keys() if version == 1 else selectors)
        check(not invalid, f"Unknown sensors for {name}: {sorted(invalid)}" + location(group, "sensors"))
        enabled = group.get("health", True) if version == 2 else legacy_health
        check(type(enabled) is bool, f"Invalid health flag for {name}" + location(group, "health"))
        strategy = group.get("strategy", result["sensors"]["strategy"])
        check(strategy in STRATEGIES, f"Invalid strategy for {name}" + location(group, "strategy"))

        def group_timing(section, prefix):
            # Only explicitly configured global ages are inherited.
            base = {"interval_seconds": result[section]["interval_seconds"]}
            if "max_age_seconds" in data.get(section, {}):
                base["max_age_seconds"] = result[section]["max_age_seconds"]
            return timing(group, base, path, prefix)

        interval, age = group_timing("sensors", "")
        health_interval, health_age = group_timing("health", "health_")
        result["groups"].append(Group(
            name=name, sensors=list(dict.fromkeys(selected)), strategy=strategy,
            interval_seconds=interval, max_age_seconds=age,
            health=result["health"]["enabled"] and enabled,
            health_interval_seconds=health_interval, health_max_age_seconds=health_age))
    check(any(g["health"] or g["sensors"] for g in result["groups"]), "No active collectors")
    return result
