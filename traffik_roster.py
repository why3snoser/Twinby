"""Synchronize the display-only Traffik roster and saved profile summaries."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlsplit
import hashlib
import hmac
import json
import logging
import os
import tempfile
import time
import unicodedata

import httpx


PRESET_ALIASES = {
    "мамфик": "mamfik",
    "my b6": "mamfik",
    "май б": "my b",
}
SYNC_INTERVAL = 15
WORKER_PAGE_SIZE = 200
log = logging.getLogger(__name__)


def normalized_name(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def profile_text(value: object, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or "@" in text or "://" in text:
        return None
    return text[:limit]


def worker_links(workers: list[dict], previous: dict[str, str]) -> dict[str, str]:
    ids = {worker["id"] for worker in workers}
    links = {name: worker_id for name, worker_id in previous.items() if worker_id in ids}
    names = Counter(normalized_name(worker["name"]) for worker in workers)
    for worker in workers:
        name = normalized_name(worker["name"])
        if names[name] == 1:
            links[name] = worker["id"]
        else:
            links.pop(name, None)
    for alias, member in PRESET_ALIASES.items():
        if member in links:
            links[alias] = links[member]
    return links


def profile_snapshots(workers: list[dict], accounts: dict, links: dict[str, str], token: str) -> list[dict]:
    grouped: dict[str, dict] = {worker["id"]: {} for worker in workers}
    for label, account in accounts.items():
        preset = account.get("preset")
        if not isinstance(preset, str):
            continue
        worker_id = links.get(normalized_name(preset))
        if worker_id not in grouped:
            continue
        source_id = str(account.get("user_id") or label)
        profile_id = hmac.new(token.encode("utf-8"), source_id.encode("utf-8"), hashlib.sha256).hexdigest()
        name = profile_text(account.get("profile_name"), 160) or profile_text(account.get("name"), 160)
        city = profile_text(account.get("city"), 120)
        number = account.get("preset_number")
        number = number if type(number) is int and 0 < number <= 2_147_483_647 else None
        token_value = account.get("vk_token")
        vk_linked = isinstance(token_value, str) and bool(token_value.strip())
        profiles = grouped[worker_id]
        existing = profiles.get(profile_id)
        profiles[profile_id] = {
            "id": profile_id,
            "name": name or (existing and existing["name"]) or "Анкета",
            "city": city or (existing and existing["city"]),
            "preset_number": number or (existing and existing["preset_number"]),
            "vk_linked": vk_linked or bool(existing and existing["vk_linked"]),
            "premium": account.get("premium") is True or bool(existing and existing["premium"]),
        }
    return [
        {"worker_id": worker["id"], "profiles": sorted(
            grouped[worker["id"]].values(), key=lambda profile: (profile["name"].casefold(), profile["id"])
        )}
        for worker in workers
    ]


def read_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return data


def save_links(path: Path, links: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temporary = Path(directory) / path.name
        temporary.write_text(json.dumps(links, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)


def fetch_workers(client: httpx.Client) -> list[dict]:
    workers = []
    while True:
        response = client.get("workers", params={
            "select": "id,name,emoji", "order": "id.asc", "limit": WORKER_PAGE_SIZE, "offset": len(workers),
        })
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("name"), str)
            for row in page
        ):
            raise ValueError("Unexpected workers response")
        workers.extend(page)
        if len(page) < WORKER_PAGE_SIZE:
            return workers


def fetch_premium_marks(client: httpx.Client) -> set[tuple[str, str]]:
    marks = set()
    offset = 0
    while True:
        response = client.get("soft_profile_premium", params={
            "select": "worker_id,profile_id", "order": "worker_id.asc,profile_id.asc",
            "limit": WORKER_PAGE_SIZE, "offset": offset,
        })
        if response.status_code == 404:
            return set()
        response.raise_for_status()
        page = response.json()
        if not isinstance(page, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("worker_id"), str)
            or not isinstance(row.get("profile_id"), str) for row in page
        ):
            raise ValueError("Unexpected Premium marks response")
        marks.update((row["worker_id"], row["profile_id"]) for row in page)
        if len(page) < WORKER_PAGE_SIZE:
            return marks
        offset += len(page)


class TraffikRoster:
    def __init__(self, data_dir: Path):
        self.accounts_path = data_dir / "accounts.json"
        self.links_path = data_dir / "traffik_member_links.json"
        self.url = os.environ.get("TRAFFIK_SUPABASE_URL", "").strip().rstrip("/")
        self.api_key = os.environ.get("TRAFFIK_SUPABASE_ANON_KEY", "").strip()
        self.token = os.environ.get("TRAFFIK_SOFT_SYNC_KEY", "").strip()
        self.lock = Lock()
        self.thread: Thread | None = None
        self.state = {"status": "connecting" if self.configured() else "unconfigured", "members": []}

    def configured(self) -> bool:
        return bool(self.url and self.api_key and self.token)

    def start(self) -> None:
        if not self.configured():
            return
        with self.lock:
            if self.thread is None:
                self.thread = Thread(target=self.run, name="traffik-roster", daemon=True)
                self.thread.start()

    def view(self) -> dict:
        with self.lock:
            return self.state

    def set_state(self, status: str, members: list[dict] | None = None) -> None:
        with self.lock:
            self.state = {"status": status, "members": self.state["members"] if members is None else members}

    def run(self) -> None:
        target = urlsplit(self.url)
        if target.scheme != "https" or not target.hostname or target.username or target.password or target.path or target.query:
            self.set_state("unavailable")
            log.warning("Traffik sync requires the HTTPS Supabase project URL")
            return

        headers = {"apikey": self.api_key}
        if self.api_key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {self.api_key}"
        published = None
        marks: set[tuple[str, str]] = set()
        with httpx.Client(base_url=f"{self.url}/rest/v1/", headers=headers, timeout=8) as client:
            while True:
                try:
                    workers = fetch_workers(client)
                    accounts = read_object(self.accounts_path)
                    if any(not isinstance(record, dict) for record in accounts.values()):
                        raise ValueError("Invalid accounts.json")
                    previous = read_object(self.links_path)
                    if any(not isinstance(value, str) for value in previous.values()):
                        raise ValueError("Invalid member links")
                    links = worker_links(workers, previous)
                    if links != previous:
                        save_links(self.links_path, links)
                    snapshots = profile_snapshots(workers, accounts, links, self.token)
                    try:
                        marks = fetch_premium_marks(client)
                    except (httpx.HTTPError, ValueError) as error:
                        log.warning("Traffik Premium read will retry (%s)", type(error).__name__)
                    by_worker = {
                        snapshot["worker_id"]: [
                            {**profile, "traffik_premium": (snapshot["worker_id"], profile["id"]) in marks}
                            for profile in snapshot["profiles"]
                        ]
                        for snapshot in snapshots
                    }
                    members = [
                        {"id": worker["id"], "name": worker["name"], "emoji": worker.get("emoji") or "👤",
                         "profiles": by_worker[worker["id"]]}
                        for worker in sorted(workers, key=lambda worker: worker["name"].casefold())
                    ]
                    self.set_state("publishing", members)

                    if snapshots != published and snapshots:
                        response = client.post("rpc/publish_soft_profiles",
                                               json={"p_snapshots": snapshots},
                                               headers={"X-Traffik-Sync": self.token})
                        response.raise_for_status()
                        published = snapshots
                    self.set_state("ready", members)
                except httpx.HTTPStatusError as error:
                    self.set_state("unavailable")
                    log.warning("Traffik sync received HTTP %s", error.response.status_code)
                except (httpx.HTTPError, OSError, ValueError) as error:
                    self.set_state("unavailable")
                    log.warning("Traffik sync will retry (%s)", type(error).__name__)
                time.sleep(SYNC_INTERVAL)

