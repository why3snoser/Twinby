from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Condition
from time import monotonic, perf_counter

import httpx


_MIB = 1024 * 1024
_MEMORY_BUDGET = 900 * _MIB
_REQUEST_HEADROOM = 4 * _MIB
_MAX_REQUESTS = 96
_START_REQUESTS = 96


@lru_cache(maxsize=1)
def _memory_counter() -> Path | None:
    root = Path("/sys/fs/cgroup")
    candidates = []
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            _, controllers, group = line.split(":", 2)
            relative = Path(group.lstrip("/"))
            if ".." in relative.parts:
                continue
            if not controllers:
                candidates.append(root / relative / "memory.current")
            elif "memory" in controllers.split(","):
                candidates.append(root / "memory" / relative / "memory.usage_in_bytes")
    except (OSError, ValueError):
        pass
    candidates.extend((root / "memory.current", root / "memory" / "memory.usage_in_bytes"))
    return next((path for path in candidates if path.is_file()), None)


def _memory_used() -> int | None:
    counter = _memory_counter()
    if counter is not None:
        try:
            used = int(counter.read_text())
        except (OSError, ValueError):
            pass
        else:
            try:
                stats = dict(line.split() for line in counter.with_name("memory.stat").read_text().splitlines())
                inactive = stats.get("total_inactive_file", stats.get("inactive_file", "0"))
                return max(0, used - int(inactive))
            except (OSError, ValueError):
                return used
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class PresetRequestStopped(Exception):
    pass


@dataclass
class _Gateway:
    active: int = 0
    limit: int = _START_REQUESTS
    successes: int = 0
    failures: int = 0


class PresetRequestLimiter:
    """Общая очередь запросов пресетов с ограничением по памяти и шлюзу."""

    def __init__(self, read_memory=_memory_used):
        self._read_memory = read_memory
        self._changed = Condition()
        self._waiting = deque()
        self._gateways: dict[str, _Gateway] = {}
        self._active = 0
        self._sample_at = 0.0
        self._capacity = _START_REQUESTS

    def _global_capacity(self) -> int:
        now = monotonic()
        if now >= self._sample_at:
            self._sample_at = now + 0.25
            usage = self._read_memory()
            capacity = _START_REQUESTS if usage is None else min(
                _MAX_REQUESTS, max(0, (_MEMORY_BUDGET - usage) // _REQUEST_HEADROOM),
            )
            if capacity == 0 and self._capacity != 0:
                print(f"Пресеты ждут освобождения памяти ({usage // _MIB} MiB).", flush=True)
            elif capacity and self._capacity == 0:
                print("Пресеты возобновили запросы после снижения расхода памяти.", flush=True)
            self._capacity = capacity
        return self._capacity

    def call(self, stop_event, gateway: str, request, /, *args, count_success=True, on_timing=None, **kwargs):
        queued_at = perf_counter() if on_timing is not None else None
        ticket = (gateway, object())
        with self._changed:
            state = self._gateways.setdefault(gateway, _Gateway())
            self._waiting.append(ticket)
            try:
                while not stop_event.is_set():
                    if self._active < self._global_capacity():
                        first_ready = next((waiting for waiting in self._waiting
                                            if self._gateways[waiting[0]].active < self._gateways[waiting[0]].limit),
                                           None)
                        if first_ready is ticket:
                            self._active += 1
                            state.active += 1
                            break
                    self._changed.wait(0.25)
                else:
                    raise PresetRequestStopped
            finally:
                self._waiting.remove(ticket)
                self._changed.notify_all()

        success = network_failure = False
        request_started = None
        try:
            if stop_event.is_set():
                raise PresetRequestStopped
            if queued_at is not None:
                request_started = perf_counter()
            result = request(*args, **kwargs)
            success = count_success
            return result
        except httpx.RequestError:
            network_failure = True
            raise
        finally:
            request_finished = perf_counter() if request_started is not None else None
            with self._changed:
                self._active -= 1
                state.active -= 1
                if network_failure:
                    state.successes = 0
                    state.failures += 1
                    if state.failures >= 2:
                        state.limit = max(2, state.limit // 2)
                        state.failures = 0
                elif success:
                    state.successes += 1
                    if state.successes >= 16:
                        state.limit = min(_MAX_REQUESTS, state.limit + 1)
                        state.successes = 0
                        state.failures = 0
                self._changed.notify_all()
            if request_started is not None:
                on_timing((request_started - queued_at) * 1000, (request_finished - request_started) * 1000)
