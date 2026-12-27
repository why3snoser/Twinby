"""Прокси-пул для Mamba: тот же формат и логика, что в Twinby (app.py).

ip:port:user:pass построчно в proxy_pool.json, round-robin, прокси
закрепляется за аккаунтом навсегда (сохраняется в accounts.json).
"""
import json
import threading
from pathlib import Path

POOL_FILE = Path(__file__).parent / "proxy_pool.json"

_lock = threading.RLock()
_rr_index = 0


def _load_pool() -> list[str]:
    if POOL_FILE.exists():
        try:
            data = json.loads(POOL_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def normalize_proxy(raw: str) -> str:
    """ip:port:user:pass -> http://user:pass@ip:port. Готовый http(s)/socks — как есть."""
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://") or raw.startswith("socks"):
        return raw
    parts = raw.split(":")
    if len(parts) >= 4:
        ip, port, user = parts[0], parts[1], parts[2]
        pwd = ":".join(parts[3:])
        return f"http://{user}:{pwd}@{ip}:{port}"
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    return raw


def get_next_proxy() -> str:
    """Следующий (нормализованный) прокси из пула, round-robin, или '' если пуст."""
    global _rr_index
    with _lock:
        pool = _load_pool()
        if not pool:
            return ""
        raw = pool[_rr_index % len(pool)]
        _rr_index += 1
    return normalize_proxy(raw)


def pool_stats() -> dict:
    with _lock:
        return {"total": len(_load_pool())}
