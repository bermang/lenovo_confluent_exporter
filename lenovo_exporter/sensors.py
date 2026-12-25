"""Sensor catalog. All paths are relative to sensors/hardware/."""
from dataclasses import dataclass
from functools import lru_cache
import math
import re


@dataclass(frozen=True)
class Sensor:
    key: str
    category: str
    pattern: str
    unit: str
    metric: str
    help: str
    factor: float = 1
    dedicated: str = ""
    named: str = ""
    redfish: str = ""
    legacy: str = ""


C = "\u00b0C"
BUILTINS = (
    Sensor("total_power", "power", "Sys Power", "W", "system_power_watts",
           "System power reported by Confluent in watts.", dedicated="normalized/total_power",
           legacy="total_power_watts"),
    Sensor("cpu_power", "power", "CPU Power", "W", "cpu_power_watts",
           "Combined processor power in watts.", named="power/cpu_power", legacy="cpu_energy_watts"),
    Sensor("mem_power", "power", "Mem(?:ory)? Power", "W", "memory_power_watts",
           "Combined memory power in watts.", named="power/mem_power", redfish="power/memory_power",
           legacy="mem_power_watts"),
    Sensor("fan_power", "power", "Sys Fan (?:Pwr|Power)", "W", "fan_power_watts",
           "Combined system fan power in watts."),
    Sensor("psu_power", "power", r"PSU *(?P<psu>\d+) (?:AC In Pwr|Input Power)", "W",
           "psu_input_power_watts", "Power drawn by each power supply in watts."),
    Sensor("psu_power", "power", r"PSU *(?P<psu>\d+) (?:DC Out Pwr|Output Power)", "W",
           "psu_output_power_watts", "Power delivered by each power supply in watts."),
    Sensor("dc_energy", "energy", "DC Energy", "kWh", "dc_energy_joules",
           "Cumulative DC energy reported by the node in joules.", 3600000,
           dedicated="energy/dc_energy", legacy="dc_energy_kWh"),
    Sensor("inlet_temp", "temperature", "Ambient Temp", C, "inlet_temperature_celsius",
           "Inlet air temperature in degrees Celsius.",
           dedicated="normalized/inlet_temp", legacy="inlet_temp"),
    Sensor("avg_cpu_temp", "temperature", "Average Processor Temperature", C,
           "average_cpu_temperature_celsius", "Confluent average processor temperature in degrees Celsius.",
           dedicated="normalized/average_cpu_temp", legacy="avg_cpu_temp"),
    Sensor("cpu_temp", "temperature", r"CPU *(?P<cpu>\d+) (?:Temp|Die)", C,
           "cpu_temperature_celsius", "Temperature of each processor in degrees Celsius."),
    Sensor("cpu_margin", "temperature", r"CPU *(?P<cpu>\d+) DTS TMargin", C,
           "cpu_dts_margin_celsius", "Signed processor thermal margin in degrees Celsius."),
    Sensor("exhaust_temp", "temperature", "Exhaust Temp", C, "exhaust_temperature_celsius",
           "Exhaust air temperature in degrees Celsius."),
    Sensor("dimm_temp", "temperature", r"DIMM (?P<dimm>\d+) Temp", C,
           "dimm_temperature_celsius", "Memory module temperature in degrees Celsius."),
    Sensor("pcie_temp", "temperature", r"PCIe (?P<slot>\d+) Temp", C,
           "pcie_temperature_celsius", "PCIe slot temperature in degrees Celsius."),
    Sensor("pdb_temp", "temperature", r"pdb tmp (?P<sensor>\d+)", C,
           "pdb_temperature_celsius", "Power distribution board temperature in degrees Celsius."),
    Sensor("fan_speed", "fans", r"Fan *(?P<fan>\d+) *(?P<rotor>Front|Rear|A|B) Tach",
           "RPM", "fan_speed_rpm", "Fan rotor speed in revolutions per minute."),
    Sensor("airflow", "airflow", "System Air *Flow", "CFM", "airflow_cubic_meters_per_second",
           "System air flow in cubic metres per second.", 0.3048**3 / 60),
    Sensor("voltage", "voltage", "CMOS Battery", "V", "cmos_battery_volts",
           "CMOS battery voltage in volts."),
    Sensor("voltage", "voltage", r"SysBrd (?P<rail>[\d.]+V)", "V", "board_voltage_volts",
           "Measured system board rail voltage in volts."),
    Sensor("utilization", "utilization", "CPU Utilization|HostCpuUtilization", "%",
           "cpu_utilization_ratio", "Host CPU utilization as a fraction.", 0.01),
    Sensor("utilization", "utilization", "Mem Utilization", "%",
           "memory_utilization_ratio", "Reported memory utilization as a fraction.", 0.01),
    Sensor("utilization", "utilization", "HostMemoryBandwidthUtilization", "%",
           "memory_bandwidth_utilization_ratio", "Host memory bandwidth utilization as a fraction.", 0.01),
    Sensor("utilization", "utilization", "HostPciBandwidthUtilization", "%",
           "pci_bandwidth_utilization_ratio", "Host PCI bandwidth utilization as a fraction.", 0.01),
)
SENSORS = frozenset(s.key for s in BUILTINS)
LEGACY = {s.key: s.legacy for s in BUILTINS if s.legacy}
CATEGORIES = frozenset(s.category for s in BUILTINS)
BULK = {"power", "temperature", "fans", "energy"}

METRIC_HELP = {
    "hardware_health": "Hardware state code (0 OK, 1 warning, 2 critical or failed, 3 unknown).",
    "collection_failed": "One while any attempted selector has an outstanding collection failure.",
    "collection_failure_reason": "Active cause of a collection failure, omitted after recovery.",
    "collection_last_success_timestamp_seconds": "Unix time of the last successful collection.",
    "collection_duration_seconds": "Elapsed seconds of the latest batch or metadata refresh.",
    "collection_overruns": "Scheduled polling intervals skipped while polling was still in progress.",
    "discovery_success": "One when current membership discovery succeeded for all groups.",
    "group_discovery_success": "One when discovery succeeded for this configured group.",
    "managed_nodes": "Number of eligible nodes in the current snapshot.",
    "unknown_health_states": "Unrecognized health values reported by Confluent.",
    "sensor_unavailable": "One when the requested selector returned no usable measurement.",
    "expired_samples": "Cached hardware samples suppressed because their maximum age was reached.",
    "sensor_conflicts": "Ambiguous series omitted because multiple readings mapped to the same labels.",
}


class Registry:
    def __init__(self, custom=None):
        self.definitions = {}
        self.categories = {key: set() for key in CATEGORIES}
        self.help = {"confluent_" + key: value for key, value in METRIC_HELP.items()}
        self.help["health"] = METRIC_HELP["hardware_health"]
        self.patterns = []
        for spec in BUILTINS:
            self._add(spec)
        for key, fields in (custom or {}).items():
            self._custom(key, fields)
        self.match = lru_cache(maxsize=2048)(self._match)

    def _add(self, spec):
        self.definitions.setdefault(spec.key, spec)
        self.categories[spec.category].add(spec.key)
        self.help["confluent_" + spec.metric] = spec.help
        if spec.legacy:
            self.help[spec.legacy] = spec.help.replace("joules", "kWh") if spec.key == "dc_energy" else spec.help
        self.patterns.append((spec, re.compile(spec.pattern, re.I)))

    def _custom(self, key, fields):
        def require(ok, message):
            if not ok:
                raise ValueError(f"custom_sensors.{key}: {message}")

        require(isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]*", key)
                and key not in self.definitions and key != "health", "invalid or duplicate selector")
        required = {"category", "match", "unit", "metric", "description"}
        require(isinstance(fields, dict) and set(fields) == required,
                f"expected fields {sorted(required)}")
        require(all(isinstance(v, str) and v.strip() == v and v and v.isprintable()
                    for v in fields.values()), "fields must be nonempty trimmed text")
        category, name, unit = fields["category"], fields["match"], fields["unit"]
        require(category in CATEGORIES, "unknown category")
        metric = fields["metric"]
        require(re.fullmatch(r"[a-z][a-z0-9_]*", metric)
                and not metric.startswith(("confluent_", "client_", "scheduler_"))
                and not metric.endswith(("_total", "_created", "_bucket", "_sum", "_count"))
                and "confluent_" + metric not in self.help, "invalid or conflicting metric")
        require(not self._match(name, unit), "name and unit already mapped")
        self._add(Sensor(key, category, re.escape(name), unit, metric, fields["description"]))

    def _match(self, name, unit):
        matches = []
        for spec, pattern in self.patterns:
            if spec.unit == unit and (match := pattern.fullmatch(name)):
                matches.append((spec, tuple(match.groupdict().items())))
        return tuple(matches)

    def decode(self, reading, selected, legacy=False, path=None):
        value = reading.get("value")
        if type(value) not in (float, int) or not math.isfinite(value):
            return
        unit = (reading.get("units") or "").strip()
        if path and len(selected) == 1:
            spec = self.definitions[next(iter(selected))]
            if spec.dedicated == path:
                if spec.unit == unit:
                    return self._sample(spec, (), value, legacy)
                return
        for spec, labels in self.match(reading.get("name") or "", unit):
            if spec.key in selected and not spec.dedicated:
                return self._sample(spec, labels, value, legacy)

    @staticmethod
    def _sample(spec, labels, value, legacy):
        metric = spec.legacy if legacy else "confluent_" + spec.metric
        factor = 1 if legacy else spec.factor
        return spec.key, (metric, labels), value * factor

    def plan(self, method, requested, strategy, legacy=False):
        """Select paths for one polling policy. Dedicated measurements stay separate."""
        paths = {}
        raw = [self.definitions[key] for key in sorted(requested)
               if not self.definitions[key].dedicated]
        if strategy == "auto":
            strategy = "full" if method == "redfish" and len(raw) > 1 else "targeted"
        for key in sorted(requested):
            spec = self.definitions[key]
            if spec.dedicated:
                path = spec.dedicated
            elif strategy == "full" or spec.category not in BULK:
                path = "all/all"
            elif strategy == "targeted" and spec.named:
                path = spec.named
                if method == "redfish" and spec.redfish and not legacy:
                    path = spec.redfish
            else:
                path = spec.category + "/all"
            paths.setdefault(path, set()).add(key)
        return self.consolidate(paths)

    def consolidate(self, paths):
        """Absorb named requests into a bulk request already needed on this node."""
        for path in list(paths):
            for key in list(paths[path]):
                spec = self.definitions[key]
                if spec.dedicated:
                    continue
                bulk = "all/all" if "all/all" in paths else spec.category + "/all"
                if bulk != path and bulk in paths:
                    paths[bulk].add(key)
                    paths[path].remove(key)
            if not paths[path]:
                del paths[path]
        return paths


DEFAULT = Registry()
plan = DEFAULT.plan
decode = DEFAULT.decode
