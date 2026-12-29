"""Цикл действий: лента голосования (Rating) → фильтр по ID → лайк (голос за фото) →
матч → сообщение. Лайк на Mamba реально делается голосованием за фото
(POST /api/ratings/v2/voting/photos/{id}/like), а не мутацией ContactsAddToFav —
это подтверждено реальными HAR-дампами (ContactsAddToFav там ни разу не встретился)."""
import json
import random
import time
from pathlib import Path

from mamba_actions import (
    MambaAccount, ENABLE_LIKES, ENABLE_MESSAGES,
    LIKE_DELAY_MIN, LIKE_DELAY_MAX, MSG_DELAY_MIN, MSG_DELAY_MAX, MESSAGE_TEXT,
    AGE_DAYS_MAX, get_id_min, AccountBannedError,
)

ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"
LIKES_LOG = Path(__file__).parent / "likes_log.json"

EMPTY_FEED_WAIT_SEC = 30       # пауза, если лента голосования пуста
LIMIT_WAIT_CAP_SEC = 1800      # не спать по лимиту дольше получаса за раз (перепроверим после)


def _load_json(p, d):
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return d
    return d


def _save_json(p, data):
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _interruptible_sleep(seconds, stop_event=None):
    if not stop_event:
        time.sleep(seconds)
        return
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if stop_event.is_set():
            return
        time.sleep(min(2.0, end - time.monotonic()))


def human_sleep(mn, mx, stop_event=None):
    _interruptible_sleep(random.uniform(mn, mx), stop_event)


def _mark_banned(profile_id):
    accounts = _load_json(ACCOUNTS_FILE, {})
    pid = str(profile_id)
    if pid in accounts:
        accounts[pid]["banned"] = True
        _save_json(ACCOUNTS_FILE, accounts)


def run_account(acc: dict, max_likes: int = 50, age_from: int = 18, age_to: int = 45,
                gender: str = "M", location: str | None = None, stop_event=None,
                reg_age_days: int = AGE_DAYS_MAX,
                message_texts: list[str] | None = None, like_delay: tuple[float, float] = (LIKE_DELAY_MIN, LIKE_DELAY_MAX),
                msg_delay: tuple[float, float] = (MSG_DELAY_MIN, MSG_DELAY_MAX),
                enable_likes: bool = ENABLE_LIKES, enable_messages: bool = ENABLE_MESSAGES):
    """location — строка "countryId_regionId_cityId_metroId"; если не задана, берём
    текущую гео сессии (по IP/прокси) через get_location_current(). stop_event —
    threading.Event для досрочной остановки (например, из веб-интерфейса). Остальные
    необязательные параметры — то, что задаётся пресетом в веб-панели; без них
    берутся дефолты из mamba_actions.py (как раньше для CLI-запуска через main())."""
    print(f"\n=== аккаунт {acc['profile_id']} ({acc.get('name')}) ===")
    texts = [t for t in (message_texts or [MESSAGE_TEXT]) if t.strip()] or [MESSAGE_TEXT]
    m = MambaAccount(acc)
    try:
        if not location:
            loc = m.get_location_current()
            # ПОДТВЕРЖДЕНО живым тестом (2026-12-29): get_location_current() гео по IP
            # прокси часто резолвит только страну без города ("3159_0_0_0") — раньше
            # проверялась только truthy-строка, а она такой "пустой город" не отлавливала,
            # и лента кандидатов молча оставалась пустой. Теперь откатываемся на дефолт,
            # если город (city) реально не определился, а не только если location вовсе пуст.
            if loc.get("location") and loc.get("city"):
                location = loc["location"]
            else:
                location = "3159_4312_4400_0"
            print(f"[geo] текущая локация: {location} ({loc.get('cityName')})")

        id_min = get_id_min(reg_age_days) if reg_age_days > 0 else None
        if id_min is not None:
            print(f"[filter] ID >= {id_min} (анкета зарегистрирована не раньше {reg_age_days} дней назад)")
        else:
            print("[filter] фильтр по дате регистрации выключен")

        likes_done = 0
        msgs_sent = 0
        likes_log = _load_json(LIKES_LOG, {})
        offset_photo_id = 0
        empty_rounds = 0

        while likes_done < max_likes:
            if stop_event and stop_event.is_set():
                print("[!] остановлено пользователем")
                break
            if not enable_likes:
                print("[!] лайки выключены")
                break

            limits = m.get_limits()
            left = limits.get("left")
            if left is not None and left <= 0:
                wait = min(limits.get("limitRenewalIn") or LIMIT_WAIT_CAP_SEC, LIMIT_WAIT_CAP_SEC)
                print(f"[!] серверный лимит лайков исчерпан, жду {wait}с")
                _interruptible_sleep(wait, stop_event)
                continue

            candidates, offset_photo_id = m.get_rating_feed(
                age_from=age_from, age_to=age_to, gender=gender,
                location=location, offset_photo_id=offset_photo_id, limit=15,
            )
            if not candidates:
                empty_rounds += 1
                print(f"[feed] пусто (попытка {empty_rounds}) · жду {EMPTY_FEED_WAIT_SEC}с")
                _interruptible_sleep(EMPTY_FEED_WAIT_SEC, stop_event)
                if empty_rounds >= 5:
                    print("[!] лента долго пуста — стоп")
                    break
                continue
            empty_rounds = 0

            for cand in candidates:
                if likes_done >= max_likes:
                    print("[!] локальный лимит лайков")
                    break
                if stop_event and stop_event.is_set():
                    print("[!] остановлено пользователем")
                    break
                uid = cand["user_id"]
                photo_id = cand["photo_id"]
                if id_min is not None and uid < id_min:
                    continue  # анкета зарегистрирована раньше разрешённого

                try:
                    result = m.like(photo_id)
                except AccountBannedError as e:
                    print(f"[!] Анкета заблокирована Mamba: {e} — дальше не пытаюсь")
                    _mark_banned(acc["profile_id"])
                    _save_json(LIKES_LOG, likes_log)
                    return
                ok = result is not None
                if ok:
                    likes_done += 1
                    likes_log.setdefault(str(acc["profile_id"]), []).append(uid)
                    print(f"[like] user={uid} photo={photo_id} (всего {likes_done})")
                else:
                    print(f"[like] user={uid} photo={photo_id} — ошибка")

                human_sleep(*like_delay, stop_event)

                if enable_messages and ok:
                    human_sleep(*msg_delay, stop_event)
                    if m.check_match(uid):
                        text = random.choice(texts).replace("{name}", cand.get("name") or "")
                        if m.send_message(uid, text):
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


BROADCAST_LOG = Path(__file__).parent / "broadcast_log.json"


def run_broadcast_for_preset(accounts: dict, preset_name: str, texts: list[str],
                              stop_event=None, poll_delay_sec: tuple[float, float] = (60, 120),
                              msg_delay_sec: tuple[float, float] = (5, 15)) -> None:
    """Рассылка 1 в 1 как в Twinby: по всем верифицированным анкетам пресета ищем
    мэтчи, кому мы ЕЩЁ не писали (отдельный от сообщений-при-лайке лог, чтобы не
    задублировать), и шлём им одно случайное сообщение из списка. Крутится, пока
    не остановят — новые мэтчи могут появляться в любой момент, это не разовая
    задача, как сам лайкинг."""
    texts = [t for t in (texts or []) if t.strip()]
    if not texts:
        print("[!] список сообщений рассылки пуст — нечего отправлять")
        return
    members = [(pid, acc) for pid, acc in accounts.items()
               if acc.get("preset") == preset_name and acc.get("telegram_verified")]
    if not members:
        print("[!] в пресете нет подтверждённых анкет")
        return
    while not (stop_event and stop_event.is_set()):
        sent_this_round = 0
        log = _load_json(BROADCAST_LOG, {})
        for pid, acc in members:
            if stop_event and stop_event.is_set():
                break
            m = MambaAccount(acc)
            try:
                matches = m.get_matches()
            except Exception as e:
                print(f"[{pid}] не смог получить мэтчи: {e}")
                continue
            finally:
                m.close()
            already = set(log.get(pid, []))
            for uid in matches:
                if stop_event and stop_event.is_set():
                    break
                if uid in already:
                    continue
                text = random.choice(texts)
                m2 = MambaAccount(acc)
                try:
                    ok = m2.send_message(uid, text)
                finally:
                    m2.close()
                already.add(uid)
                log[pid] = sorted(already)
                _save_json(BROADCAST_LOG, log)
                if ok:
                    sent_this_round += 1
                    print(f"[{pid}] -> {uid}: отправлено")
                else:
                    print(f"[{pid}] -> {uid}: ошибка отправки")
                _interruptible_sleep(random.uniform(*msg_delay_sec), stop_event)
        print(f"[раунд] отправлено {sent_this_round}, жду новых мэтчей...")
        _interruptible_sleep(random.uniform(*poll_delay_sec), stop_event)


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
