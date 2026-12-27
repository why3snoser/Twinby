"""Автопилот: покупка TG + регистрация Mamba + верификация Telegram."""
import asyncio
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from telethon import TelegramClient

import lzt_buyer
import mail_tm
import proxy_pool
from register_and_verify import register_only, _save_record

BASE = "https://www.mamba.ru"
LZT_SESSION = "autopilot_tg"   # без .session
API_ID = 2040
API_HASH = "b18441a1ff607e10a989891a5462e627"
DC_ADDR = {1: "149.154.175.50", 2: "149.154.167.51", 3: "149.154.175.100",
           4: "149.154.167.91", 5: "91.108.56.130"}


def build_session(phone: str, dc_id: int, auth_key_hex: str):
    """Создаёт .session из auth_key (как make_session.py)."""
    db_path = LZT_SESSION + ".session"
    auth_key = bytes.fromhex(auth_key_hex.replace(" ", ""))
    assert len(auth_key) == 256, f"auth_key длина {len(auth_key)}"

    # Telethon создаёт схему
    from telethon import TelegramClient as _TC
    c = _TC(LZT_SESSION, api_id=API_ID, api_hash=API_HASH)
    c.session.save()

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("UPDATE sessions SET auth_key=?, dc_id=?, server_address=?, port=? WHERE dc_id=?",
                (auth_key, dc_id, DC_ADDR.get(dc_id, DC_ADDR[5]), 443, dc_id))
    conn.commit()
    conn.close()
    try:
        c.session.close()
    except Exception:
        pass
    print(f"[tg] сессия собрана: phone={phone} dc={dc_id}")


async def verify_mamba(profile_id: int, deeplink: str):
    """Отправляет /start боту @mambarubot."""
    m = re.search(r"start=([^&]+)", deeplink or "")
    if not m:
        print(f"[!] deeplink без start: {deeplink}")
        return False
    token = m.group(1)

    client = TelegramClient(LZT_SESSION, api_id=API_ID, api_hash=API_HASH)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("[!] TG-сессия не авторизована")
            return False

        me = await client.get_me()
        print(f"[tg] аккаунт: @{me.username} (id={me.id})")

        await client.send_message("mambarubot", f"/start {token}")
        print("[tg] /start отправлен, ждём ответ…")

        for _ in range(15):
            msgs = await client.get_messages("mambarubot", limit=3)
            if msgs:
                latest = msgs[0]
                txt = latest.text or ""
                print(f"[tg] бот: {txt!r}")
                if any(w in txt.lower() for w in ("подтвержд", "успеш", "verified", "готово", "отлично")):
                    return True
                if latest.buttons:
                    try:
                        await latest.click(0)
                    except Exception:
                        pass
            await asyncio.sleep(2)
        return False
    finally:
        await client.disconnect()


def main(count: int = 5, max_price: float = 20.0):
    for i in range(count):
        print(f"\n========== [{i+1}/{count}] ==========")
        try:
            # 1) покупаем TG-аккаунт
            tg = lzt_buyer.buy_cheapest_tg(max_price=max_price)
            if not tg:
                print("[!] не удалось купить TG-аккаунт — пауза 10 сек")
                time.sleep(10)
                continue

            print(f"[+] TG куплен: item={tg['item_id']} phone={tg['phone']} price={tg['price']}₽")

            # 2) собираем сессию из auth_key
            build_session(tg["phone"], tg["dc_id"], tg["auth_key"])

            # 3) регистрируем Mamba
            record, deeplink = register_only(use_proxy=True)
            print(f"[+] Mamba: profile_id={record['profile_id']} deeplink={bool(deeplink)}")

            if deeplink:
                # 4) верифицируем Telegram
                ok = asyncio.run(verify_mamba(record["profile_id"], deeplink))
                record["telegram_verified"] = bool(ok)
                record["tg_phone"] = tg["phone"]
                record["tg_item_id"] = tg["item_id"]
                _save_record(record)
                print(f"[+] Verified: {ok}")
            else:
                print("[!] deeplink не получен — верификация пропущена")
                _save_record(record)

        except Exception as e:
            print(f"[!] Ошибка на итерации {i+1}: {e}")

        if i < count - 1:
            print("[debug] пауза 10 сек…")
            time.sleep(10)


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    main(n)