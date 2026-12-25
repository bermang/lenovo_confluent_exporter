"""Resolve overlapping groups independently for each selector."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Schedule:
    interval: int
    strategy: str = "auto"

    @property
    def max_age(self):
        return 3 * self.interval


def assign(schedules, key, candidate):
    # Earlier groups break ties. A faster group always wins for this key.
    if key not in schedules or candidate.interval < schedules[key].interval:
        schedules[key] = candidate


def merge(members, group, rows, labels):
    sensors = Schedule(group["interval_seconds"], group["strategy"])
    health = Schedule(group["health_interval_seconds"])
    for name, row in rows.items():
        values = tuple("" if v is None else str(v)
                       for v in (row.get("custom.labels." + key) for key in labels))
        member = members.setdefault(name, dict(method=row.get("hardwaremanagement.method"),
                                              labels=values, sensors={}, health=None))
        for key in group["sensors"]:
            assign(member["sensors"], key, sensors)
        if group["health"] and (not member["health"] or health.interval < member["health"].interval):
            member["health"] = health
