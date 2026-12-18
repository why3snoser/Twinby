"""Synchronize the Traffik roster and saved profiles."""

from __future__ import annotations

from collections import Counter
from datetime import date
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

from cities import RUSSIAN_CITIES, canonical_city_name

CITY_POPULATIONS = {name.casefold(): population for name, _, _, population in RUSSIAN_CITIES}

PRESET_ALIASES = {
    "мамфик": "mamfik",
    "my b6": "mamfik",
    "май б": "my b",
}
SYNC_INTERVAL = 15
WORKER_PAGE_SIZE = 200
ACCOUNT_MODERATION_BLOCKED = 3
# Traffik may refuse to create a member (a database rule or trigger, 4xx). Such a name is not retried for a while,
# and it must not abort the whole sync.
REFUSED_RETRY_SECONDS = 600
_refused_until: dict[str, float] = {}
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


def profile_birthday(value: object) -> str | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        birthday = date.fromisoformat(value)
    except ValueError:
        return None
    return birthday.isoformat() if birthday <= date.today() else None


def profile_age(account: dict, today: date) -> int | None:
    value = profile_birthday(account.get("profile_birthday"))
    if value is None:
        age = account.get("profile_age")
        return age if type(age) is int and 18 <= age <= 120 else None
    birthday = date.fromisoformat(value)
    age = today.year - birthday.year - ((today.month, today.day) < (birthday.month, birthday.day))
    return age if 18 <= age <= 120 else None


def ensure_workers(client: httpx.Client, accounts: dict, presets: dict, previous: dict[str, str]) -> list[dict]:
    workers = fetch_workers(client)
    linked = worker_links(workers, previous)
    used_names = {normalized_name(worker["name"]) for worker in workers}
    preset_names = sorted({name for name in (*presets.keys(), *(account.get("preset") for account in accounts.values()))
                           if isinstance(name, str) and name.strip()}, key=lambda name: (normalized_name(name), name))
    for name in preset_names:
        key = normalized_name(name)
        canonical = PRESET_ALIASES.get(key, key)
        if linked.get(key) or linked.get(canonical):
            continue
        if key in PRESET_ALIASES and canonical not in used_names:
            continue
        if not name or name.strip() != name or len(name) > 120 or key in used_names:
            continue
        if _refused_until.get(key, 0.0) > time.monotonic():
            continue
        response = client.post("workers", json={"id": f"soft-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}",
                                                  "name": name, "emoji": "👤", "total_profit": 0},
                               headers={"Prefer": "return=representation"})
        if response.status_code == 409:
            workers = fetch_workers(client)
            linked = worker_links(workers, previous)
            used_names = {normalized_name(worker["name"]) for worker in workers}
            if key not in used_names:
                raise ValueError(f"Worker ID collision for preset {name}")
            continue
        if 400 <= response.status_code < 500:
            _refused_until[key] = time.monotonic() + REFUSED_RETRY_SECONDS
            log.warning("Traffik refused to create a member for preset %r (HTTP %s); skipped for %d s",
                        name, response.status_code, REFUSED_RETRY_SECONDS)
            continue
        response.raise_for_status()
        created = response.json()
        if isinstance(created, list) and not created:
            # The row was silently skipped (for example by a trigger that retires this member).
            _refused_until[key] = time.monotonic() + REFUSED_RETRY_SECONDS
            log.warning("Traffik did not create a member for preset %r (empty response); skipped for %d s",
                        name, REFUSED_RETRY_SECONDS)
            continue
        if (not isinstance(created, list) or len(created) != 1 or not isinstance(created[0], dict)
                or not isinstance(created[0].get("id"), str) or not isinstance(created[0].get("name"), str)):
            raise ValueError("Unexpected worker creation response")
        if normalized_name(created[0]["name"]) != key:
            raise ValueError(f"Unexpected worker creation response for {name}")
        workers.append(created[0])
        used_names.add(key)
        linked = worker_links(workers, {**previous, **linked})
    return workers


def sync_preset_configs(presets: dict, workers: list[dict]) -> tuple[dict, bool]:
    updated = dict(presets)
    existing = {PRESET_ALIASES.get(normalized_name(name), normalized_name(name))
                for name, config in updated.items() if isinstance(config, dict)}
    changed = False
    for worker in workers:
        name = worker["name"]
        canonical_key = PRESET_ALIASES.get(normalized_name(name), normalized_name(name))
        if canonical_key not in existing:
            updated[name] = {}
            existing.add(canonical_key)
            changed = True
    return updated, changed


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


def soft_profile_id(label: str, account: dict, token: str) -> str:
    source_id = str(account.get("user_id") or label)
    return hmac.new(token.encode("utf-8"), source_id.encode("utf-8"), hashlib.sha256).hexdigest()


def local_account_ref(label: str, token: str) -> str:
    return hmac.new(token.encode("utf-8"), b"local-account:" + label.encode("utf-8"), hashlib.sha256).hexdigest()


def profile_order(profile: dict, premium: bool = False) -> tuple:
    city = canonical_city_name(profile.get("city") or "").casefold()
    return (not premium, -CITY_POPULATIONS.get(city, 0),
            profile.get("preset_number") or float("inf"), profile["id"])


def profile_snapshots(
    workers: list[dict], accounts: dict, links: dict[str, str], token: str,
    local_refs: dict[tuple[str, str], str] | None = None,
) -> list[dict]:
    grouped: dict[str, dict] = {worker["id"]: {} for worker in workers}
    today = date.today()
    signing_key = token.encode("utf-8")
    for label, account in accounts.items():
        preset = account.get("preset")
        if not isinstance(preset, str):
            continue
        preset_key = normalized_name(preset)
        worker_id = links.get(preset_key)
        if worker_id not in grouped:
            continue
        profile_id = soft_profile_id(label, account, token)
        name = profile_text(account.get("profile_name"), 160) or profile_text(account.get("name"), 160)
        city = profile_text(account.get("city"), 120)
        number = account.get("preset_number")
        number = number if type(number) is int and 0 < number <= 2_147_483_647 else None
        token_value = account.get("vk_token")
        vk_linked = isinstance(token_value, str) and bool(token_value.strip())
        profiles = grouped[worker_id]
        existing = profiles.get(profile_id)
        name = name or (existing and existing["source_name"])
        group_source = json.dumps([preset_key, normalized_name(name) if name else profile_id], ensure_ascii=False)
        group_id = hmac.new(signing_key, group_source.encode("utf-8"), hashlib.sha256).hexdigest()
        if local_refs is not None:
            local_refs[worker_id, profile_id] = local_account_ref(label, token)
        profiles[profile_id] = {
            "id": profile_id,
            "group_id": group_id,
            "name": name or "Анкета",
            "source_name": name,
            "age": profile_age(account, today) or (existing and existing["age"]),
            "city": city or (existing and existing["city"]),
            "population": CITY_POPULATIONS.get(canonical_city_name(city or (existing and existing["city"]) or "").casefold(), 0),
            "preset_number": number or (existing and existing["preset_number"]),
            "vk_linked": vk_linked or bool(existing and existing["vk_linked"]),
            "blocked": account.get("moderation_status") == ACCOUNT_MODERATION_BLOCKED or bool(existing and existing["blocked"]),
            "premium": account.get("premium") is True,
        }
    return [
        {"worker_id": worker["id"], "profiles": sorted(
            ({key: value for key, value in profile.items() if key != "source_name"}
             for profile in grouped[worker["id"]].values()),
            key=lambda profile: profile_order(profile, profile["premium"])
        )}
        for worker in workers
    ]


def profile_credentials(accounts: dict, links: dict[str, str], token: str) -> list[dict]:
    credentials = {}
    for label, account in accounts.items():
        preset = account.get("preset")
        worker_id = links.get(normalized_name(preset)) if isinstance(preset, str) else None
        login, password = account.get("vk_id"), account.get("vk_pass")
        if not worker_id:
            continue
        login = login.strip() if isinstance(login, str) and len(login) <= 512 else None
        password = password if isinstance(password, str) and password.strip() and len(password) <= 512 else None
        profile_id = soft_profile_id(label, account, token)
        if not login and not password:
            credentials.pop((worker_id, profile_id), None)
            continue
        credentials[worker_id, profile_id] = {
            "worker_id": worker_id, "profile_id": profile_id, "login": login or None, "password": password,
        }
    return [credentials[key] for key in sorted(credentials)]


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


def fetch_subscription_emails(client: httpx.Client, worker_id: str) -> dict[str, str]:
    response = client.post("rpc/get_soft_profile_cards", json={"p_worker_id": worker_id, "p_editor_key": None})
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("cards"), dict):
        raise ValueError("Unexpected subscription cards response")
    return {profile_id: card["email"] for profile_id, card in payload["cards"].items()
            if isinstance(card, dict) and isinstance(card.get("email"), str) and card["email"]}


def fetch_premium_marks(client: httpx.Client) -> set[tuple[str, str]]:
    marks = set()
    offset = 0
    while True:
        response = client.get("soft_profile_premium", params={
            "select": "worker_id,profile_id", "order": "worker_id.asc,profile_id.asc",
            "limit": WORKER_PAGE_SIZE, "offset": offset,
        })
        if response.status_code == 404:
            raise ValueError("Traffik Premium table is unavailable")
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
    def __init__(self, data_dir: Path, on_premium_sync=None):
        self.accounts_path = data_dir / "accounts.json"
        self.presets_path = data_dir / "presets.json"
        self.presets_lock = Lock()
        self.links_path = data_dir / "traffik_member_links.json"
        self.url = os.environ.get("TRAFFIK_SUPABASE_URL", "").strip().rstrip("/")
        self.api_key = os.environ.get("TRAFFIK_SUPABASE_ANON_KEY", "").strip()
        self.token = os.environ.get("TRAFFIK_SOFT_SYNC_KEY", "").strip()
        self.on_premium_sync = on_premium_sync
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
        summary_published = None
        republish_at = 0.0
        marks: set[tuple[str, str]] = set()
        subscription_emails: dict[tuple[str, str], str] = {}
        occupied_emails: set[str] = set()
        premium_ready = False
        with httpx.Client(base_url=f"{self.url}/rest/v1/", headers=headers, timeout=8) as client:
            while True:
                try:
                    accounts = read_object(self.accounts_path)
                    with self.presets_lock:
                        presets = read_object(self.presets_path)
                    if any(not isinstance(config, dict) for config in presets.values()):
                        raise ValueError("Invalid presets.json")
                    if any(not isinstance(record, dict) for record in accounts.values()):
                        raise ValueError("Invalid accounts.json")
                    previous = read_object(self.links_path)
                    if any(not isinstance(value, str) for value in previous.values()):
                        raise ValueError("Invalid member links")
                    workers = ensure_workers(client, accounts, presets, previous)
                    with self.presets_lock:
                        latest = read_object(self.presets_path)
                        if any(not isinstance(config, dict) for config in latest.values()):
                            raise ValueError("Invalid presets.json")
                        merged_presets, changed = sync_preset_configs(latest, workers)
                        if changed:
                            save_links(self.presets_path, merged_presets)
                    links = worker_links(workers, previous)
                    if links != previous:
                        save_links(self.links_path, links)
                    local_refs: dict[tuple[str, str], str] = {}
                    try:
                        marks = fetch_premium_marks(client)
                        subscription_emails = {
                            (worker["id"], profile_id): email
                            for worker in workers
                            for profile_id, email in fetch_subscription_emails(client, worker["id"]).items()
                        }
                        premium_ready = True
                    except (httpx.HTTPError, ValueError) as error:
                        premium_ready = False
                        log.warning("Traffik subscription read will retry (%s)", type(error).__name__)
                    if premium_ready and self.on_premium_sync:
                        self.on_premium_sync(links, marks, subscription_emails, self.token)
                        accounts = read_object(self.accounts_path)
                    snapshots = profile_snapshots(workers, accounts, links, self.token, local_refs)
                    by_worker = {
                        snapshot["worker_id"]: [
                            {**profile,
                             "account_ref": local_refs[snapshot["worker_id"], profile["id"]],
                             "traffik_premium": (snapshot["worker_id"], profile["id"]) in marks,
                             "subscription_email": subscription_emails.get((snapshot["worker_id"], profile["id"]))}
                            for profile in snapshot["profiles"]
                        ]
                        for snapshot in snapshots
                    }
                    members = [
                        {"id": worker["id"], "name": worker["name"], "emoji": worker.get("emoji") or "👤",
                        "profiles": sorted(by_worker[worker["id"]], key=lambda profile: profile_order(
                            profile, profile["premium"] or profile["traffik_premium"]))}
                        for worker in sorted(workers, key=lambda worker: worker["name"].casefold())
                    ]
                    self.set_state("publishing", members)

                    credentials = profile_credentials(accounts, links, self.token)
                    publication = (snapshots, credentials)
                    if snapshots and (publication != published or time.monotonic() >= republish_at):
                        response = client.post("rpc/publish_soft_profiles_v2",
                                               json={"p_snapshots": snapshots, "p_credentials": credentials},
                                               headers={"X-Traffik-Sync": self.token})
                        if response.status_code == 404:
                            published = None
                            if snapshots != summary_published or time.monotonic() >= republish_at:
                                response = client.post("rpc/publish_soft_profiles",
                                                       json={"p_snapshots": snapshots},
                                                       headers={"X-Traffik-Sync": self.token})
                                response.raise_for_status()
                                summary_published = snapshots
                                republish_at = time.monotonic() + 300
                        else:
                            response.raise_for_status()
                            published = publication
                            summary_published = snapshots
                            republish_at = time.monotonic() + 300
                    self.set_state("ready" if published is not None else "summary_only", members)
                except httpx.HTTPStatusError as error:
                    self.set_state("unavailable")
                    log.warning("Traffik sync received HTTP %s", error.response.status_code)
                except (httpx.HTTPError, OSError, ValueError) as error:
                    self.set_state("unavailable")
                    log.warning("Traffik sync will retry (%s)", type(error).__name__)
                time.sleep(SYNC_INTERVAL)

