"""Цикл действий: поиск → фильтр по ID → лайк → матч → сообщение."""
import json
import random
import time
from pathlib import Path

from mamba_actions import (
    MambaAccount, ENABLE_LIKES, ENABLE_MESSAGES,
    LIKE_DELAY_MIN, LIKE_DELAY_MAX, MSG_DELAY_MIN, MSG_DELAY_MAX, MESSAGE_TEXT,
    AGE_DAYS_MIN, AGE_DAYS_MAX, get_id_range, filter_by_id_range,
)

ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"
LIKES_LOG = Path(__file__).parent / "likes_log.json"


def _load_json(p, d):
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return d
    return d


def _save_json(p, data):
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def human_sleep(mn, mx):
    time.sleep(random.uniform(mn, mx))


def run_account(acc: dict, max_likes: int = 50):
    print(f"\n=== аккаунт {acc['profile_id']} ({acc.get('name')}) ===")
    m = MambaAccount(acc)
    try:
        limits = m.get_limits()
        left = limits.get("left")
        print(f"[limits] {limits}  left={left}")

        user_ids, cursor = m.search_users(limit=20)
        print(f"[search] {len(user_ids)} анкет")

        id_min, id_max = get_id_range(AGE_DAYS_MIN, AGE_DAYS_MAX)
        print(f"[filter] ID {id_min}..{id_max}")
        user_ids = filter_by_id_range(user_ids, id_min, id_max)
        print(f"[filter] после фильтра: {len(user_ids)}")

        likes_done = 0
        msgs_sent = 0
        likes_log = _load_json(LIKES_LOG, {})

        for uid in user_ids:
            if likes_done >= max_likes:
                print("[!] локальный лимит лайков")
                break
            if left is not None and likes_done >= left:
                print(f"[!] серверный лимит ({left}) — пауза 60с")
                time.sleep(60)
                left = m.get_limits().get("left")
                if not left:
                    print("[!] лимит 0 — стоп")
                    break
            if not ENABLE_LIKES:
                print("[!] лайки выключены")
                break

            ok = m.like(uid)
            if ok:
                likes_done += 1
                likes_log.setdefault(str(acc["profile_id"]), []).append(uid)
                print(f"[like] {uid} (всего {likes_done})")
            else:
                print(f"[like] {uid} — ошибка")

            human_sleep(LIKE_DELAY_MIN, LIKE_DELAY_MAX)

            if ENABLE_MESSAGES and ok:
                human_sleep(MSG_DELAY_MIN, MSG_DELAY_MAX)
                if m.check_match(uid):
                    if m.send_message(uid, MESSAGE_TEXT):
                        msgs_sent += 1
                        print(f"[msg] {uid} — отправлено (матч)")
                    else:
                        print(f"[msg] {uid} — ошибка")
                else:
                    print(f"[skip] {uid} — матча нет")

        _save_json(LIKES_LOG, likes_log)
        print(f"[done] лайков: {likes_done}, сообщений: {msgs_sent}")
    finally:
        m.close()


def main():
    accounts = _load_json(ACCOUNTS_FILE, {})
    if not accounts:
        print("[!] accounts.json пуст")
        return
    for pid, acc in accounts.items():
        if acc.get("telegram_verified"):
            try:
                run_account(acc)
            except Exception as e:
                print(f"[!] {pid}: {e}")
        else:
            print(f"[skip] {pid} — не verified")


if __name__ == "__main__":
    main()