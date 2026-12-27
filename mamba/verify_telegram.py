"""Автоматическая привязка Telegram к аккаунту Mamba.

1. Читает accounts.json, берёт аккаунт.
2. Создаёт curl_cffi-сессию (impersonate=chrome131), открывает /pwa/shell -> cookies + s_post.
3. Генерирует JWT через /api/auth-jwt/generateToken в этой же сессии (Csrf-Token = s_post).
4. Вызывает /api/real_user/external_confirmation_url?method=telegram -> tg://... ссылка.
5. Логинится в Telegram через Telethon (.session), шлёт /start <token> боту @mambarubot.
6. Ждёт ответ бота.
"""
import asyncio
import json
import re
import sys
from pathlib import Path

from curl_cffi import requests as creq

BASE = "https://www.mamba.ru"
ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"
SESSION_FILE = Path(__file__).parent / "281509829_telethon.session"

MAMBA_CLIENT = '{"platform":"web","build":852}'
MAMBA_FEATURES = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)
S_POST_RE = re.compile(r'"s_post"\s*:\s*"([A-Za-z0-9]+)"')


def load_account(profile_id: str | None = None) -> dict:
    data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
    if profile_id is None:
        return list(data.values())[-1]
    for k, v in data.items():
        if str(v.get("profile_id")) == str(profile_id) or k == str(profile_id):
            return v
    raise KeyError(f"аккаунт {profile_id} не найден в accounts.json")


def _headers(device_id: str | None = None, csrf: str | None = None, referer: str | None = None) -> dict:
    h = {
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "mamba-client": MAMBA_CLIENT,
        "mamba-features": MAMBA_FEATURES,
    }
    if device_id:
        h["mamba-device-id"] = device_id
    if csrf:
        h["Csrf-Token"] = csrf
        h["csrf-token"] = csrf
    if referer:
        h["Referer"] = referer
    return h


def new_session(proxy: str | None) -> creq.Session:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return creq.Session(impersonate="chrome131", proxies=proxies, timeout=25)


def bootstrap_shell(session: creq.Session, device_id: str) -> str:
    """GET /pwa/shell -> cookies + s_post."""
    resp = session.get(
        f"{BASE}/pwa/shell",
        headers=_headers(device_id=device_id, referer=f"{BASE}/service-worker.js"),
    )
    if resp.status_code != 200:
        raise RuntimeError(f"/pwa/shell: {resp.status_code} {resp.text[:200]}")
    m = S_POST_RE.search(resp.text)
    if not m:
        raise RuntimeError("s_post не найден в /pwa/shell")
    print("[debug] cookies after shell:", session.cookies.get_dict())
    return m.group(1)


def get_jwt(account: dict, session) -> str:
    # 1) пробуем сохранённый JWT из accounts.json
    saved = account.get("jwt")
    if saved:
        print("[debug] используем сохранённый JWT из accounts.json")
        return saved
    raise RuntimeError("JWT истёк и нет сохранённого — нужен ре-логин через /pwa/shell + registration")


def get_telegram_deeplink(session: creq.Session, jwt: str, device_id: str) -> str:
    headers = _headers(device_id=device_id, referer=f"{BASE}/ru/profile/settings/verification")
    headers["Authorization"] = f"Bearer {jwt}"
    resp = session.get(
        f"{BASE}/api/real_user/external_confirmation_url",
        params={"method": "telegram"},
        headers=headers,
    )
    print(f"[debug] external_confirmation_url: {resp.status_code} {resp.text[:500]}")
    if resp.status_code != 200:
        raise RuntimeError(f"external_confirmation_url failed: {resp.status_code} {resp.text[:300]}")
    data = resp.json()
    url = data.get("url") or data.get("link") or data.get("deeplink") or ""
    if not url and data.get("token"):
        url = f"tg://resolve?domain=mambarubot&start={data['token']}"
    if not url:
        raise RuntimeError(f"не найдена ссылка в ответе: {data}")
    return url


def extract_start_token(url: str) -> str:
    m = re.search(r"start=([^&]+)", url)
    if not m:
        raise RuntimeError(f"не найден start в {url}")
    return m.group(1)


async def send_to_mamba_bot(start_token: str) -> None:
    from telethon import TelegramClient

    session_path = str(SESSION_FILE.with_suffix(""))
    client = TelegramClient(session_path, api_id=1, api_hash="0" * 32)
    await client.start()
    try:
        await client.get_entity("mambarubot")
        await client.send_message("mambarubot", f"/start {start_token}")
        print("[debug] /start отправлен, ждём ответ…")
        for _ in range(15):
            msgs = await client.get_messages("mambarubot", limit=3)
            if msgs:
                latest = msgs[0]
                print(f"[debug] ответ бота: {latest.text!r}")
                if latest.text and any(
                    w in latest.text.lower()
                    for w in ("подтвержд", "успеш", "verified", "готово", "аккаунт подтвержден")
                ):
                    print("[+] Telegram подтверждён")
                    return
                if latest.buttons:
                    print("[debug] жмём первую кнопку…")
                    try:
                        await latest.click(0)
                        await asyncio.sleep(2)
                    except Exception as e:
                        print(f"[debug] click failed: {e}")
            await asyncio.sleep(2)
        print("[!] ответ не получен за 30 с")
    finally:
        await client.disconnect()


def main() -> None:
    profile_id = sys.argv[1] if len(sys.argv) > 1 else None
    account = load_account(profile_id)
    print(f"[debug] аккаунт: profile_id={account.get('profile_id')} login={account.get('login')}")

    proxy = account.get("proxy") or None
    device_id = account.get("device_id")
    session = new_session(proxy)
    try:
        print("[debug] bootstrap /pwa/shell…")
        csrf = bootstrap_shell(session, device_id)
        print(f"[debug] s_post/csrf: {csrf}")

        print("[debug] generateToken…")
        jwt = get_jwt(session, device_id, csrf)
        print(f"[debug] JWT: {len(jwt)} символов")

        print("[debug] external_confirmation_url…")
        url = get_telegram_deeplink(session, jwt, device_id)
        print(f"[debug] deeplink: {url}")

        start_token = extract_start_token(url)
        print(f"[debug] start token: {start_token}")
    finally:
        session.close()

    asyncio.run(send_to_mamba_bot(start_token))
    print("[+] Готово — проверь профиль Mamba (verified).")


if __name__ == "__main__":
    main()