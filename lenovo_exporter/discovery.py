"""Per-group metadata caches and independent collective reconciliation."""
import asyncio
import logging
import time

from . import transport
from .policy import merge


class Discovery:
    def __init__(self, cfg, pool):
        self.cfg = cfg
        self.pool = pool
        self.manager = None
        self.cache = {}
        self.status = {}
        self.lock = asyncio.Lock()
        self.attributes = {"hardwaremanagement.method", "collective.manager"}
        self.attributes.update("custom.labels." + label for label in cfg["labels"])
        self.warned_empty = False

    def target(self, names):
        if self.cfg["collective"] and self.manager is None:
            raise ValueError("Missing collective manager identity")
        return transport.owned(names, self.manager)

    async def read(self, target, path):
        rows = {}
        failed = False

        def accept(name, data):
            nonlocal failed
            if "error" in data:
                failed = True
                return
            row = rows.setdefault(name, {})
            for key in self.attributes.intersection(data):
                if isinstance(data[key], dict):
                    row[key] = data[key].get("value")

        if not await self.pool.request(self.target(target), path, accept) or failed:
            return None
        if self.manager and path == "attributes/current":
            return {n: row for n, row in rows.items()
                    if row.get("collective.manager") == self.manager}
        return rows

    async def group(self, name, ownership_only):
        now = time.monotonic()
        stamp, rows = self.cache.get(name, (None, {}))
        ttl = 2 * self.cfg["polling"]["discovery_interval_seconds"]
        fresh = stamp is not None and now - stamp < ttl
        if ownership_only and fresh:
            owned = await self.read(name, "nodes/")
            if owned is None:
                # Never claim nodes on an unsuccessful ownership check.
                self.cache.pop(name, None)
                return {}, False
            retained = {n: rows[n] for n in owned if n in rows}
            added = sorted(owned.keys() - rows.keys())
            size = self.cfg["polling"]["batch_size"]
            success = True
            for i in range(0, len(added), size):
                extra = await self.read(",".join(added[i:i+size]), "attributes/current")
                if extra is None:
                    success = False
                else:
                    retained.update(extra)
            self.cache[name] = stamp, retained
            return retained, success

        updated = await self.read(name, "attributes/current")
        if updated is not None:
            self.cache[name] = time.monotonic(), updated
            return updated, True
        if self.manager or not fresh:
            self.cache.pop(name, None)
            return {}, False
        return rows, False

    async def refresh(self, ownership_only=False):
        async with self.lock:
            if self.cfg["collective"]:
                manager = self.cfg.get("manager") or transport.local_manager()
                if manager != self.manager:
                    logging.info("Collecting nodes assigned to collective manager %s", manager)
                    self.cache.clear()
                    self.manager = manager
            members = {}
            for group in self.cfg["groups"]:
                if not group["health"] and not group["sensors"]:
                    continue
                name = group["name"]
                rows, success = await self.group(name, ownership_only)
                self.status[name] = success
                if not success:
                    logging.warning("Group discovery failed for %s", name)
                merge(members, group, rows, self.cfg["labels"])
            empty = bool(self.manager and not members and all(self.status.values()))
            if empty and not self.warned_empty:
                logging.warning("No configured nodes assigned to %s. Unassigned nodes are excluded.",
                                self.manager)
            self.warned_empty = empty
            return members
