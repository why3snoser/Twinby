import asyncio
from telethon import TelegramClient

SESSION = r"D:\Twinby-main\1\Twinby\mamba\281509829_telethon"

CANDIDATES = [
    (2040, "b18441a1ff607e10a989891a5462e627"),
    (6,    "eb06d4abfb49dc3eeb1aeb98ae0f581e"),
    (10840,"33c45224029d59cb3ad0c16134301517"),
    (2496, "8da85b0d5bfe62527e5b244c209159c3"),
]

async def main():
    for api_id, api_hash in CANDIDATES:
        print(f"[debug] пробуем api_id={api_id}")
        client = TelegramClient(SESSION, api_id=api_id, api_hash=api_hash)
        try:
            await client.connect()
            if await client.is_user_authorized():
                me = await client.get_me()
                print(f"[+] АВТОРИЗОВАНО: id={me.id} name={me.first_name} @{me.username} api_id={api_id} api_hash={api_hash}")
                await client.disconnect()
                return
            print("    не авторизовано")
        finally:
            await client.disconnect()

asyncio.run(main())