"""Joint admission for concurrency, pacing and health preference."""
import asyncio
from collections import Counter
from contextvars import ContextVar

method_context = ContextVar("method", default=None)


class Admission:
    def __init__(self, settings):
        self.limit = settings["max_concurrent_requests"]
        self.limits = {key: opts.get("max_concurrent_requests", self.limit)
                       for key, opts in settings.get("methods", {}).items()}
        rate = settings.get("max_requests_per_second")
        self.spacing = 1 / rate if rate else 0
        self.next_start = 0
        self.active = Counter()
        self.queue = []
        self.changed = asyncio.Condition()
        self.streak = 0

    def winner(self):
        if sum(self.active.values()) >= self.limit:
            return None
        eligible = [entry for entry in self.queue
                    if self.active[entry[1]] < self.limits.get(entry[1], self.limit)]
        if not eligible:
            return None
        # FIFO within each class. Reserve the fourth contested grant for ordinary work.
        prefer_health = self.streak < 3
        return next((e for e in eligible if e[0] == prefer_health), eligible[0])

    async def acquire(self, health, method):
        entry = (health, method, object())
        loop = asyncio.get_running_loop()
        async with self.changed:
            self.queue.append(entry)
            self.changed.notify_all()
            try:
                while True:
                    if self.winner() is not entry:
                        await self.changed.wait()
                        continue
                    delay = self.next_start - loop.time()
                    if delay <= 0:
                        self.next_start = loop.time() + self.spacing
                        self.active[method] += 1
                        self.streak = self.streak + 1 if health and any(not e[0] for e in self.queue) else 0
                        return
                    try:
                        await asyncio.wait_for(self.changed.wait(), delay)
                    except asyncio.TimeoutError:
                        pass
            finally:
                self.queue.remove(entry)
                self.changed.notify_all()

    async def release(self, method):
        async with self.changed:
            self.active[method] -= 1
            self.changed.notify_all()
