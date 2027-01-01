"""Non-queuing admission shared by both camera transports."""
from __future__ import annotations

import asyncio
from time import monotonic

OPTION = "max_live_cameras"
MAX_CAMERAS = 10
START_SPACING = 0.4


def valid_limit(value):
    """HA number selectors submit floats. Accept only whole numbers in range."""
    return type(value) in (int, float) and 1 <= value <= MAX_CAMERAS and int(value) == value


def configured_limit(options):
    """Missing or malformed stored options fail back to single-camera mode."""
    value = options.get(OPTION)
    return int(value) if valid_limit(value) else 1


class SessionSlots:
    """One permit per upstream session, including startup and cleanup.

    HA calls both transports on the same event loop. There is deliberately
    no suspension in acquire. Never park an excess request until a different
    camera stops, since its viewer may have left by then.
    """

    def __init__(self, limit=1):
        self.resize(limit)
        self.active = 0
        self.start_lock = asyncio.Lock()
        self._next_start = 0.0

    def resize(self, limit):
        """Lowering the cap leaves existing views alone until they close."""
        if not valid_limit(limit):
            raise ValueError("Invalid simultaneous camera limit")
        self.limit = int(limit)

    def locked(self):
        return self.active >= self.limit

    async def acquire(self):
        if self.locked():
            raise RuntimeError("Live camera limit reached")
        self.active += 1
        return True

    def release(self):
        if self.active < 1:
            raise RuntimeError("No active camera slot")
        self.active -= 1

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, *exc):
        self.release()

    async def pace_start(self):
        """Called inside start_lock, before the initial BlinkPy request only."""
        delay = self._next_start - monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_start = monotonic() + START_SPACING
