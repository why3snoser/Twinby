"""Полный цикл после скачивания .session: scan → онбординг → лайки/сообщения."""
import json
from pathlib import Path

from scan_sessions import scan_sessions
from profile_actions import fill_profile
from autopilot_actions import run_account

ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"


def _load_accounts():
    return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8")) if ACCOUNTS_FILE.exists() else {}


def main():
    # 1) сканируем папку на .session
    new = scan_sessions()
    print(f"[main] новых сессий: {len(new)}")

    accounts = _load_accounts()
    if not accounts:
        print("[!] accounts.json пуст — нечего обрабатывать")
        return

    for pid, acc in accounts.items():
        if acc.get("from_session") and not acc.get("profile_filled"):
            try:
                ok = fill_profile(acc)
                acc["profile_filled"] = bool(ok)
            except Exception as e:
                print(f"[!] онбординг {pid}: {e}")

        try:
            run_account(acc)
        except Exception as e:
            print(f"[!] лайки {pid}: {e}")

    ACCOUNTS_FILE.write_text(
        json.dumps(accounts, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("[main] готово")


if __name__ == "__main__":
    main()