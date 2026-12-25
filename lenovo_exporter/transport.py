"""Bounded pool of local Confluent clients and manager identity checks."""
import asyncio
import logging
from enum import Enum
from pathlib import Path
import socket
import time

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from .config import valid_manager
from .admission import Admission, method_context


class Failure(Enum):
    """A failed range read carries its cause without sharing state across tasks."""
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    REQUEST = "request"

    def __bool__(self):
        return False


def local_manager():
    try:
        name = Path("/etc/confluent/cfg/myname").read_text().strip()
    except FileNotFoundError:
        name = socket.gethostname().split(".")[0]
        logging.warning("No Confluent myname file, using hostname %s", name)
    if not valid_manager(name):
        raise ValueError("Invalid local Confluent manager identity")
    return name


def owned(target, manager):
    if manager is None:
        return target
    if not valid_manager(manager):
        raise ValueError("Invalid collective manager")
    return f"({target})@collective.manager=={manager}"


class Pool:
    def __init__(self, settings, factory=None):
        if factory is None:
            from confluent.asynclient import Command
            factory = lambda: Command(server="/var/run/confluent/api.sock")
        self.factory = factory
        self.timeout = settings["request_timeout_seconds"]
        self.idle_timeout = settings.get("idle_timeout_seconds", 300)
        self.slots = Admission(settings)
        self.idle = []
        self.metrics = CollectorRegistry()

        def metric(cls, name, help_text):
            return cls("confluent_client_" + name, help_text, registry=self.metrics)

        self.active = metric(Gauge, "connections_active", "Pool slots currently in use")
        self.available = metric(Gauge, "connections_idle", "Idle clients available for reuse")
        self.created = metric(Counter, "connections_created", "Confluent client objects created")
        self.waiting = metric(Gauge, "requests_waiting", "Requests waiting for a pool slot")
        self.errors = metric(Counter, "connection_errors", "Failed transport attempts excluding timeouts")
        self.timeouts = metric(Counter, "request_timeouts", "Requests exceeding the read deadline")
        self.retries = metric(Counter, "retries", "Read retries after a broken connection")
        self.duration = Histogram("confluent_client_request_duration_seconds",
                                  "Request seconds after acquiring a slot, including retries",
                                  registry=self.metrics, buckets=(.005,.01,.05,.1,.5,1,2,5,10,20,30,60))
        self.queue_time = metric(Histogram, "queue_duration_seconds", "Seconds waiting for a pool slot")

    @staticmethod
    def dispose(client):
        conn = getattr(client, "connection", None)
        if conn is not None:
            conn.close()

    def expire(self):
        cutoff = time.monotonic() - self.idle_timeout
        while self.idle and self.idle[0][0] <= cutoff:
            self.dispose(self.idle.pop(0)[1])
        self.available.set(len(self.idle))

    def close(self):
        for _, client in self.idle:
            self.dispose(client)
        self.idle.clear()
        self.available.set(0)

    async def request(self, target, path, accept):
        method = method_context.get()
        with self.waiting.track_inprogress(), self.queue_time.time():
            await self.slots.acquire(path == "health/hardware", method)
        try:
            with self.active.track_inprogress(), self.duration.time():
                return await asyncio.wait_for(self._read(target, path, accept), self.timeout)
        except asyncio.TimeoutError:
            self.timeouts.inc()
            logging.warning("%s timed out", path)
            return Failure.TIMEOUT
        except Exception as exc:
            logging.warning("%s failed (%s)", path, type(exc).__name__)
            if isinstance(exc, (OSError, EOFError)) or str(exc) == "Error reading data":
                return Failure.CONNECTION
            return Failure.REQUEST
        finally:
            await self.slots.release(method)

    async def _read(self, target, path, accept):
        self.expire()
        for attempt in range(2):
            client = None
            received = False
            ok = True
            try:
                if self.idle and not attempt:
                    client = self.idle.pop()[1]
                    self.available.dec()
                else:
                    client = self.factory()
                    self.created.inc()
                async for msg in client.read(f"/noderange/{target}/{path}"):
                    received = True
                    if "error" in msg:
                        logging.warning("%s returned error %s", path, msg.get("errorcode"))
                        ok = Failure.REQUEST
                    if path == "nodes/" and "item" in msg:
                        accept(msg["item"]["href"].rstrip("/"), {})
                    for name, data in msg.get("databynode", {}).items():
                        accept(name, data)
                self.idle.append((time.monotonic(), client))
                self.available.inc()
                client = None
                return ok
            except asyncio.TimeoutError:
                raise
            except Exception as exc:
                # Confluent 4.0.4 raises a plain Exception on a short TLV read.
                broken = isinstance(exc, (ConnectionError, EOFError)) or (
                    type(exc) is Exception and str(exc) == "Error reading data")
                if not broken:
                    if isinstance(exc, OSError):
                        self.errors.inc()
                    raise
                self.errors.inc()
                if received or attempt:
                    raise
                self.retries.inc()
            finally:
                if client is not None:
                    self.dispose(client)
