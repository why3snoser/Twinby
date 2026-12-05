from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from time import monotonic


_REPORT_INTERVAL_SEC = 30


@dataclass
class _Timing:
    count: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0

    def add(self, elapsed_ms: float) -> None:
        self.count += 1
        self.total_ms += elapsed_ms
        self.max_ms = max(self.max_ms, elapsed_ms)

    def format(self, name: str) -> str:
        return f"{name}(n={self.count},avg={self.total_ms / self.count:.1f},max={self.max_ms:.1f})"


class PresetTimings:
    def __init__(self, mode: str, preset: str, account_count: int, *,
                 on_report: Callable[[str], None] | None = None):
        self._prefix = f"preset-timing mode={mode} preset={preset!r} accounts={account_count}"
        self._on_report = on_report
        self._lock = Lock()
        self._window_started = monotonic()
        self._samples: dict[str, _Timing] = {}

    def record_request(self, proxy: str, queue_ms: float, request_ms: float) -> None:
        self._record(("queue_ms", queue_ms), ("request_ms", request_ms),
                     (f"proxy[{proxy or 'direct'}].request_ms", request_ms))

    def record_save(self, elapsed_ms: float) -> None:
        self._record(("save_ms", elapsed_ms))

    def flush(self) -> None:
        self._record(final=True)

    def _record(self, *samples: tuple[str, float], final: bool = False) -> None:
        with self._lock:
            for name, elapsed_ms in samples:
                timing = self._samples.get(name)
                if timing is None:
                    timing = self._samples[name] = _Timing()
                timing.add(elapsed_ms)
            now = monotonic()
            window_sec = now - self._window_started
            if not self._samples or (not final and window_sec < _REPORT_INTERVAL_SEC):
                return
            snapshot = self._samples
            self._samples = {}
            self._window_started = now

        metrics = " ".join(timing.format(name) for name, timing in snapshot.items())
        report = f"{self._prefix} window={window_sec:.1f}s final={int(final)} {metrics}"
        if self._on_report is not None:
            self._on_report(report)
        try:
            print(report, flush=True)
        except (OSError, ValueError):
            pass
