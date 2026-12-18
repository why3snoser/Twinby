"""Report Twinby preset-job activity to Traffik's work clock.

Traffik stores work time as intervals in ``work_spans``. Its ``work_record(device, batch)`` RPC
(see supabase_work_time.sql) accepts a batch of ``[start_ms, end_ms]`` pairs for one device. This
module sends the time during which a like/broadcast job runs through that RPC. It runs inside the
Twinby process, so it does not depend on a Traffik browser tab being open or active.

Server rules this module has to respect (work_record):
  * device is one of mobile / desktop / tablet, so intervals go in as ``desktop``;
  * a batch has at most 128 intervals;
  * every interval has start < end and end - start <= 300000 ms;
  * end <= server now + 60000 ms and start >= server now - 90 days;
  * one invalid interval rejects the whole batch.
Intervals of the same device are merged by the database, so overlapping jobs and real browser
activity are not counted twice.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread
from urllib.parse import urlsplit
import atexit
import json
import logging
import os
import tempfile
import time

import httpx

log = logging.getLogger(__name__)

DEVICE = "desktop"
HEARTBEAT_SEC = 20          # while a job runs, the open interval is cut and sent this often
RETRY_MAX_SEC = 120         # upper bound of the back-off after a failed send
CHUNK_MS = 240_000          # server limit is 300000 per interval
MAX_BATCH = 128             # server limit per work_record call
MAX_AGE_MS = 80 * 86_400_000  # server rejects intervals older than 90 days
MAX_PENDING = 20_000        # safety cap for the local queue while Traffik is unreachable


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class TraffikWorkClock:
    def __init__(self, data_dir: Path, transport: httpx.BaseTransport | None = None):
        self.url = os.environ.get("TRAFFIK_SUPABASE_URL", "").strip().rstrip("/")
        self.api_key = os.environ.get("TRAFFIK_SUPABASE_ANON_KEY", "").strip()
        self.pending_path = Path(data_dir) / "traffik_work_pending.json"
        self._transport = transport
        self._lock = Lock()
        self._wake = Event()
        self._thread: Thread | None = None
        self._active = 0
        self._cursor: int | None = None     # start of the interval that is open and not queued yet
        self._pending: list[list[int]] = self._load_pending()
        atexit.register(self.shutdown)
        if self._pending and self.configured():
            self._ensure_thread()   # deliver what an earlier run could not send

    def configured(self) -> bool:
        target = urlsplit(self.url)
        return bool(self.api_key and target.scheme == "https" and target.hostname
                    and not target.username and not target.password
                    and target.path in ("", "/") and not target.query)

    # ---- called from _run_job ---------------------------------------------------------------

    def job_started(self) -> None:
        try:
            if not self.configured():
                return
            with self._lock:
                if self._active == 0:
                    self._cursor = _now_ms()
                self._active += 1
            self._ensure_thread()
        except Exception:
            log.exception("Traffik work clock: job_started failed")

    def job_finished(self) -> None:
        try:
            if not self.configured():
                return
            with self._lock:
                if self._active == 0:
                    return
                self._active -= 1
                if self._active == 0:
                    self._close_open_locked(_now_ms(), keep_open=False)
            self._wake.set()
        except Exception:
            log.exception("Traffik work clock: job_finished failed")

    @contextmanager
    def active(self):
        self.job_started()
        try:
            yield
        finally:
            self.job_finished()

    def shutdown(self) -> None:
        """Process exit: queue the open interval and persist the queue. It is sent on the next start."""
        try:
            with self._lock:
                if self._cursor is not None:
                    self._close_open_locked(_now_ms(), keep_open=False)
                    self._active = 0
        except Exception:
            log.exception("Traffik work clock: shutdown failed")

    # ---- internals --------------------------------------------------------------------------

    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread is not None:
                return
            self._thread = Thread(target=self._run, name="traffik-work-clock", daemon=True)
            self._thread.start()

    def _close_open_locked(self, end: int, keep_open: bool) -> None:
        start = self._cursor
        if start is None or end <= start:
            self._cursor = end if keep_open else None
            return
        while start < end:
            stop = min(start + CHUNK_MS, end)
            self._pending.append([start, stop])
            start = stop
        del self._pending[:-MAX_PENDING]
        self._cursor = end if keep_open else None
        self._save_pending_locked()

    def _load_pending(self) -> list[list[int]]:
        try:
            raw = json.loads(self.pending_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows: list[list[int]] = []
        for row in raw if isinstance(raw, list) else []:
            if (isinstance(row, list) and len(row) == 2 and all(isinstance(v, int) for v in row)
                    and 0 < row[1] - row[0] <= 300_000):
                rows.append([row[0], row[1]])
        return rows[-MAX_PENDING:]

    def _save_pending_locked(self) -> None:
        try:
            fd, tmp = tempfile.mkstemp(prefix=".traffik_work_", suffix=".tmp", dir=self.pending_path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self._pending, handle)
                os.replace(tmp, self.pending_path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError:
            log.warning("Traffik work clock: cannot persist the pending queue", exc_info=True)

    def _run(self) -> None:
        headers = {"apikey": self.api_key}
        if self.api_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.api_key}"
        delay = 0
        with httpx.Client(base_url=f"{self.url}/rest/v1/", headers=headers, timeout=8,
                          transport=self._transport) as client:
            while True:
                self._wake.wait(delay or HEARTBEAT_SEC)
                self._wake.clear()
                try:
                    with self._lock:
                        if self._active > 0 and self._cursor is not None:
                            self._close_open_locked(_now_ms(), keep_open=True)
                    delay = 0 if self._flush(client) else min(max(delay * 2, 10), RETRY_MAX_SEC)
                except Exception:
                    log.exception("Traffik work clock: loop error")
                    delay = min(max(delay * 2, 10), RETRY_MAX_SEC)

    def _flush(self, client: httpx.Client) -> bool:
        """Send the queue in batches. False means the server could not be reached and the queue is kept."""
        while True:
            with self._lock:
                oldest = _now_ms() - MAX_AGE_MS
                self._pending = [row for row in self._pending if row[0] >= oldest]
                batch = [row[:] for row in self._pending[:MAX_BATCH]]
            if not batch:
                return True
            try:
                response = client.post("rpc/work_record", json={"device": DEVICE, "batch": batch})
            except httpx.HTTPError as exc:
                log.warning("Traffik work clock: send failed: %s", exc)
                return False
            if response.status_code >= 500 or response.status_code in (404, 408, 429):   # 404: SQL not applied yet
                log.warning("Traffik work clock: server answered %s", response.status_code)
                return False
            if response.status_code >= 400:
                # A rejected batch can never succeed (the database refuses the whole batch if one interval is
                # invalid, e.g. a local clock that is more than 60 s ahead of the server), so drop it.
                log.warning("Traffik work clock: batch of %d dropped, HTTP %s: %s",
                            len(batch), response.status_code, response.text[:200])
            with self._lock:
                del self._pending[:len(batch)]
                self._save_pending_locked()
