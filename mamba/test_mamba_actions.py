"""Смоук-тест новой логики mamba_actions.py на реальном аккаунте из accounts.json.
Запуск: python test_mamba_actions.py
По умолчанию лайк не делает (только читает) — чтобы реально лайкнуть, раскомментируй блок внизу.
"""
import json
from pathlib import Path

from mamba_actions import MambaAccount

ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"


def main():
    accounts = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    profile_id, acc = next(iter(accounts.items()))
    print(f"=== тестирую аккаунт {profile_id} ({acc.get('name')!r}) ===")

    m = MambaAccount(acc)
    try:
        loc = m.get_location_current()
        print("[1] location/current:", loc)

        limits = m.get_limits()
        print("[2] limits:", limits)

        candidates, offset = m.get_rating_feed(
            age_from=18, age_to=45, gender="M",
            location=loc.get("location") or "3159_4312_4400_0", limit=5,
        )
        print(f"[3] rating feed: {len(candidates)} анкет, offset={offset}")
        for c in candidates:
            print("    ", c)

        search_candidates, cursor, has_next = m.search_users(
            age_from=18, age_to=45, look_for="M", limit=5,
        )
        print(f"[4] search_users: {len(search_candidates)} анкет, has_next={has_next}")
        for c in search_candidates:
            print("    ", c)

        # ===== РЕАЛЬНЫЙ ЛАЙК (раскомментировать, чтобы реально проголосовать) =====
        # if candidates:
        #     target = candidates[0]
        #     result = m.like(target["photo_id"])
        #     print("[5] like result:", result)
        #     is_match = m.check_match(target["user_id"])
        #     print("[6] check_match:", is_match)

    finally:
        m.close()


if __name__ == "__main__":
    main()
