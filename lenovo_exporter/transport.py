"""One in-flight request per local Confluent connection."""
import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import socket


@dataclass(frozen=True)
class Schedule:
    interval: int
    max_age: int
    strategy: str = "auto"


def assign(schedules, key, candidate):
    # Earlier groups break ties. A faster group always wins for this key.
    if key not in schedules or candidate.interval < schedules[key].interval:
        schedules[key] = candidate


def local_manager():
    try:
        return Path("/etc/confluent/cfg/myname").read_text().strip()
    except OSError:
        return socket.gethostname().split(".")[0]


class Pool:
    def __init__(self, settings, factory=None):
        if factory is None:
            from confluent.asynclient import Command
            factory = lambda: Command(server="/var/run/confluent/api.sock")
        self.factory = factory
        self.timeout = settings["request_timeout_seconds"]
        self.slots = asyncio.Semaphore(settings["max_concurrent_requests"])
        self.idle = []

    @staticmethod
    def dispose(client):
        conn = getattr(client, "connection", None)
        if conn is not None:
            conn.close()

    def close(self):
        for client in self.idle:
            self.dispose(client)
        self.idle.clear()

    async def request(self, target, path, accept):
        async with self.slots:
            client = self.idle.pop() if self.idle else self.factory()

            async def consume():
                ok = True
                async for msg in client.read(f"/noderange/{target}/{path}"):
                    if "error" in msg:
                        logging.warning("%s returned error %s", path, msg.get("errorcode"))
                        ok = False
                    for name, data in msg.get("databynode", {}).items():
                        accept(name, data)
                return ok

            try:
                ok = await asyncio.wait_for(consume(), self.timeout)
            except asyncio.CancelledError:
                self.dispose(client)
                raise
            except Exception as exc:
                self.dispose(client)
                logging.warning("%s failed (%s)", path, type(exc).__name__)
                return False
            self.idle.append(client)
            return ok


async def discover(cfg, pool):
    members = {}
    manager = local_manager() if cfg["collective"] else None
    for group in cfg["groups"]:
        if not group["health"] and not group["sensors"]:
            continue
        attrs = {}
        failed = False

        def accept(name, data):
            nonlocal failed
            if "error" in data:
                failed = True
                return
            row = attrs.setdefault(name, {})
            for key, value in data.items():
                if key in ("hardwaremanagement.method", "collective.manager") or key.startswith("custom.labels."):
                    if isinstance(value, dict):
                        row[key] = value.get("value")

        if not await pool.request(group["name"], "attributes/current", accept) or failed:
            return None
        for name, row in attrs.items():
            if manager is not None and row.get("collective.manager") != manager:
                continue
            labels = tuple("" if v is None else str(v)
                           for v in (row.get("custom.labels." + key) for key in cfg["labels"]))
            member = members.setdefault(name, dict(method=row.get("hardwaremanagement.method"),
                                                  labels=labels, sensors={}, health=None))
            policy = Schedule(group["interval_seconds"], group["max_age_seconds"], group["strategy"])
            for key in group["sensors"]:
                assign(member["sensors"], key, policy)
            if group["health"]:
                policy = Schedule(group["health_interval_seconds"], group["health_max_age_seconds"])
                if not member["health"] or policy.interval < member["health"].interval:
                    member["health"] = policy
    return members
