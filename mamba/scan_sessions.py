"""Сканирует папку mamba на *.session (Telethon) и добавляет их в accounts.json.

Имя файла: <profile_id>_telethon.session  -> profile_id берётся из имени.
Если аккаунт уже есть — не трогает.
"""
import json
import re
from pathlib import Path

BASE_DIR = Path(__file__).parent
ACCOUNTS_FILE = BASE_DIR / "accounts.json"
SESSION_RE = re.compile(r"^(\d+)_(?:telethon|pyrogram)?\.session$")


def _load_accounts() -> dict:
    if ACCOUNTS_FILE.exists():
        try:
            return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def scan_sessions() -> list[dict]:
    """Ищет *.session в папке и возвращает список новых записей."""
    accounts = _load_accounts()
    added = []

    for f in BASE_DIR.glob("*.session"):
        m = SESSION_RE.match(f.name)
        if not m:
            print(f"[scan] пропуск (имя не подходит): {f.name}")
            continue
        profile_id = int(m.group(1))
        key = str(profile_id)
        if key in accounts:
            print(f"[scan] уже есть: {profile_id}")
            continue

        record = {
            "profile_id": profile_id,
            "login": f"mb{profile_id}",
            "name": "",
            "gender": "F",
            "email": "",
            "email_password": "",
            "email_token": "",
            "auth_secret": "",
            "device_id": "",
            "csrf": "",
            "proxy": "",
            "session_file": f.name,
            "telegram_verified": False,
            "registered_at": "",
            "from_session": True,
        }
        accounts[key] = record
        added.append(record)
        print(f"[scan] добавлен из {f.name}: profile_id={profile_id}")

    if added:
        ACCOUNTS_FILE.write_text(
            json.dumps(accounts, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[scan] сохранено: +{len(added)} в accounts.json")
    else:
        print("[scan] новых сессий нет")
    return added


if __name__ == "__main__":
    scan_sessions()