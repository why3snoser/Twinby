"""Создаёт Telethon .session из Auth Key (HEX) с LZT и отправляет /start боту @mambarubot."""
import asyncio
import re
import sqlite3

# ==== ДАННЫЕ ИЗ LZT ====
PHONE = "639935182753"
USER_ID = 8814115201
AUTH_KEY_HEX = (
    "7808a4183d0405ac715353cbc36852f33c9ef3e474274d7b07e2450f84b40fec"
    "7113adc5496251af9d6f32a7db96201a6610fcf5df558f025ce587c7da619371"
    "84adcd47c6b53fb21e0bf12dde4850980012079d63e9f5f0f0da01e5cdadef"
    "14a95fb524645b7ad3d07bd6ece847d54c827d9bab4ddb0fa52b241c5ac556"
    "a352328b7d0d06417f4e90e08eddf68e70baf994c84f8408b77a5899a15f4"
    "da8904e4c404ddd5938d3a6adf4666a6ff373d2b08f65228a4f408da71dfa3"
    "68c905634f2dae73b349cba6652e339b31c8b2de4b2524c2cb069711827cc2"
    "fddcbfee72b3ad5170808f96169bbdc84014406f6ff164ec1b70ff4e082bae"
    "b82abd124fb41"
)
DC_ID = 5
SESSION_PATH = "lzt_session"
DEEPLINK = "tg://resolve?domain=mambarubot&start=verify_ru_1846817358_cfc8be5d564cf27f0ea34c7c865603fae99f4ce89d8"
API_ID = 2040
API_HASH = "b18441a1ff607e10a989891a5462e627"
DC_ADDR = {1: "149.154.175.50", 2: "149.154.167.51", 3: "149.154.175.100",
           4: "149.154.167.91", 5: "91.108.56.130"}


def create_session_from_auth_key():
    """Создаёт .session через Telethon, потом вставляет auth_key."""
    from telethon import TelegramClient
    from telethon.sessions import SQLiteSession

    db_path = SESSION_PATH + ".session"
    auth_key = bytes.fromhex(AUTH_KEY_HEX)
    assert len(auth_key) == 256, f"auth_key длина {len(auth_key)}"

    # 1) Telethon сам создаст таблицы sessions/entities
    client = TelegramClient(SESSION_PATH, api_id=API_ID, api_hash=API_HASH)
    session: SQLiteSession = client.session
    session.set_dc(DC_ID, DC_ADDR[DC_ID], 443)
    # 2) пишем auth_key напрямую в sqlite ПОСЛЕ того, как Telethon создал таблицу
    session.save()
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("UPDATE sessions SET auth_key=?, dc_id=?, server_address=?, port=?",
                (auth_key, DC_ID, DC_ADDR[DC_ID], 443))
    conn.commit()
    conn.close()
    # важно: закрыть клиент, чтобы отпустить блокировку
    try:
        client.session.close()
    except Exception:
        pass
    print(f"[+] auth_key записан в {db_path} (dc_id={DC_ID})")


async def send_start_to_bot():
    from telethon import TelegramClient

    client = TelegramClient(SESSION_PATH, api_id=API_ID, api_hash=API_HASH)
    await client.connect()
    try:
        authorized = await client.is_user_authorized()
        print(f"[debug] authorized={authorized}")
        if not authorized:
            print("[!] Сессия не авторизована — проверь auth_key / dc_id")
            return

        me = await client.get_me()
        print(f"[+] Вошли как: id={me.id} name={me.first_name} @{me.username}")

        m = re.search(r"start=([^&]+)", DEEPLINK)
        token = m.group(1)
        print(f"[debug] token={token}")

        await client.send_message("mambarubot", f"/start {token}")
        print("[debug] /start отправлен, ждём ответ…")

        for _ in range(15):
            msgs = await client.get_messages("mambarubot", limit=3)
            if msgs:
                latest = msgs[0]
                print(f"[debug] бот: {latest.text!r}")
                if latest.buttons:
                    try:
                        print("[debug] жмём кнопку…")
                        await latest.click(0)
                    except Exception as e:
                        print(f"[debug] click error: {e}")
                if latest.text and any(
                    w in latest.text.lower()
                    for w in ("подтвержд", "успеш", "verified", "готово", "отлично")
                ):
                    print("[+] Похоже, подтверждено!")
                    break
            await asyncio.sleep(2)
    finally:
        await client.disconnect()
        print("[debug] отключились")


if __name__ == "__main__":
    create_session_from_auth_key()
    asyncio.run(send_start_to_bot())