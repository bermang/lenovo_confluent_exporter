"""Map Confluent readings to stable series. Reject unknown units and nulls."""
import math
import re

# Full matches only. Groups become stable component labels.
rules = [
    ('total_power', 'Sys Power', 'W', 'system_power_watts'),
    ('cpu_power', 'CPU Power', 'W', 'cpu_power_watts'),
    ('mem_power', 'Mem(?:ory)? Power', 'W', 'memory_power_watts'),
    ('fan_power', 'Sys Fan (?:Pwr|Power)', 'W', 'fan_power_watts'),
    ('psu_power', r'PSU *(?P<psu>\d+) (?:AC In Pwr|Input Power)', 'W', 'psu_input_power_watts'),
    ('psu_power', r'PSU *(?P<psu>\d+) (?:DC Out Pwr|Output Power)', 'W', 'psu_output_power_watts'),
    ('inlet_temp', 'Ambient Temp', '°C', 'ambient_temperature_celsius'),
    ('exhaust_temp', 'Exhaust Temp', '°C', 'exhaust_temperature_celsius'),
    ('cpu_temp', r'CPU *(?P<cpu>\d+) (?:Temp|Die)', '°C', 'cpu_temperature_celsius'),
    ('cpu_margin', r'CPU *(?P<cpu>\d+) DTS TMargin', '°C', 'cpu_dts_margin_celsius'),
    ('dimm_temp', r'DIMM (?P<dimm>\d+) Temp', '°C', 'dimm_temperature_celsius'),
    ('pcie_temp', r'PCIe (?P<slot>\d+) Temp', '°C', 'pcie_temperature_celsius'),
    ('pdb_temp', r'pdb tmp (?P<sensor>\d+)', '°C', 'pdb_temperature_celsius'),
    ('fan_speed', r'Fan *(?P<fan>\d+) *(?P<rotor>Front|Rear|A|B) Tach', 'RPM', 'fan_speed_rpm'),
    ('airflow', 'System Air *Flow', 'CFM', 'airflow_cubic_meters_per_second'),
    ('voltage', 'CMOS Battery', 'V', 'cmos_battery_volts'),
    ('voltage', r'SysBrd (?P<rail>[\d.]+V)', 'V', 'board_voltage_volts'),
    ('utilization', 'CPU Utilization|HostCpuUtilization', '%', 'cpu_utilization_ratio'),
    ('utilization', 'Mem Utilization', '%', 'memory_utilization_ratio'),
    ('utilization', 'HostMemoryBandwidthUtilization', '%', 'memory_bandwidth_utilization_ratio'),
    ('utilization', 'HostPciBandwidthUtilization', '%', 'pci_bandwidth_utilization_ratio'),
]
scale = {'%': 0.01, 'CFM': 0.3048**3 / 60}

PATTERNS = [(key, re.compile(pattern, re.I), unit, metric)
            for key, pattern, unit, metric in rules]
NORMAL = {"total_power": "normalized/total_power", "inlet_temp": "normalized/inlet_temp",
          "avg_cpu_temp": "normalized/average_cpu_temp"}
NAMED = {"cpu_power": "power/cpu_power", "mem_power": "power/mem_power",
         "dc_energy": "energy/dc_energy"}
LEGACY = {"total_power": "total_power_watts", "avg_cpu_temp": "avg_cpu_temp",
          "inlet_temp": "inlet_temp", "cpu_power": "cpu_energy_watts",
          "mem_power": "mem_power_watts", "dc_energy": "dc_energy_kWh"}
SPECIAL = {"total_power": ("W", "system_power_watts"),
           "inlet_temp": ("°C", "inlet_temperature_celsius"),
           "avg_cpu_temp": ("°C", "average_cpu_temperature_celsius"),
           "dc_energy": ("kWh", "dc_energy_joules")}


SENSORS = frozenset(key for key, *_ in PATTERNS) | SPECIAL.keys()


def plan(method, requested, strategy, legacy=False):
    paths = {}
    raw = requested - NORMAL.keys()
    if strategy == "auto":
        strategy = "full" if method == "redfish" and len(raw) > 1 else "targeted"
    for key in sorted(requested):
        if key in NORMAL:
            path = NORMAL[key]
        elif key == "dc_energy":
            path = NAMED[key]
        elif strategy == "full" or key in ("voltage", "utilization", "airflow"):
            path = "all/all"
        elif strategy == "targeted" and key in NAMED:
            path = NAMED[key]
            if method == "redfish" and key == "mem_power" and not legacy:
                path = "power/memory_power"
        elif key.endswith("power"):
            path = "power/all"
        elif key == "fan_speed":
            path = "fans/all"
        else:
            path = "temperature/all"
        paths.setdefault(path, set()).add(key)
    if "all/all" in paths:
        for path in list(paths):
            if path not in NORMAL.values() and path not in ("all/all", "energy/dc_energy"):
                paths["all/all"].update(paths.pop(path))
    return paths


def decode(reading, selected, legacy=False, path=None):
    value = reading.get("value")
    if type(value) not in (float, int) or not math.isfinite(value):
        return
    unit = (reading.get("units") or "").strip()
    for key in selected & SPECIAL.keys():
        if path != NORMAL.get(key, "energy/dc_energy"):
            continue
        expected, metric = SPECIAL[key]
        if unit == expected:
            factor = 3600000 if key == "dc_energy" and not legacy else 1
            return key, (LEGACY[key] if legacy else "confluent_" + metric, ()), value * factor
    for key, pattern, expected, metric in PATTERNS:
        if key not in selected or unit != expected:
            continue
        match = pattern.fullmatch(reading.get("name") or "")
        if match:
            labels = tuple(match.groupdict().items())
            return key, (LEGACY[key] if legacy else "confluent_" + metric, labels), value * scale.get(unit, 1)
