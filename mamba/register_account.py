"""Полный цикл регистрации одного аккаунта Mamba. Запуск из папки mamba:
    python register_account.py
"""
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import mail_tm
import mamba_client
import proxy_pool

ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"
_lock = threading.Lock()


def _load_accounts() -> dict:
    if ACCOUNTS_FILE.exists():
        try:
            return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_accounts(data: dict) -> None:
    ACCOUNTS_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def register_one(use_proxy: bool = True) -> dict:
    proxy = proxy_pool.get_next_proxy() if use_proxy else ""
    mail = mail_tm.create_account()   # -> {address, password, token}

    print("[debug] mail:", mail["address"], "proxy:", proxy or "none")

    result = mamba_client.register(email=mail["address"], proxy=proxy or None)

    profile = result.get("profile", {})
    record = {
        "profile_id": profile.get("id"),
        "login": profile.get("login"),
        "name": profile.get("name"),
        "gender": profile.get("gender"),
        "email": mail["address"],
        "email_password": mail["password"],
        "email_token": mail["token"],
        "auth_secret": result.get("authSecret"),
        "jwt": result.get("jwt"),
        "device_id": result.get("device_id"),
        "csrf": result.get("csrf"),
        "proxy": proxy,
        "registered_at": datetime.now(timezone.utc).isoformat(),
    }

    with _lock:
        accounts = _load_accounts()
        accounts[str(record["profile_id"])] = record
        _save_accounts(accounts)

    return record


if __name__ == "__main__":
    # Сначала попробуй без прокси:
    # acc = register_one(use_proxy=False)
    acc = register_one(use_proxy=True)
    print("Зарегистрирован аккаунт Mamba:")
    print(json.dumps(acc, ensure_ascii=False, indent=2))