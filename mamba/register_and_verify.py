"""Полная регистрация Mamba + получение Telegram deeplink + отправка /start боту.

Запуск:
    python register_and_verify.py
"""
import asyncio
import json
import random
import re
import threading
import time
import uuid
from datetime import date, timedelta, datetime, timezone
from pathlib import Path

from curl_cffi import requests as creq

import mail_tm
import proxy_pool

BASE = "https://www.mamba.ru"
ACCOUNTS_FILE = Path(__file__).parent / "accounts.json"
TG_SESSION = "283311987_telethon"   # без .session — Telethon допишет сам
_lock = threading.Lock()

# api_id/api_hash по умолчанию (Telegram Desktop) — подходит не всем купленным сессиям:
# некоторые привязаны к другим api_id (например официальному мобильному, api_id=4) и с
# чужим api_id просто не авторизуются. Если рядом с сессией лежит "<session>.json" с
# полями api_id/api_hash (как в выгрузках из маркетплейсов сессий) — берём их оттуда.
DEFAULT_TG_API_ID = 2040
DEFAULT_TG_API_HASH = "b18441a1ff607e10a989891a5462e627"


def _tg_api_creds(tg_session: str) -> tuple[int, str]:
    meta_path = Path(f"{tg_session}.json")
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            api_id, api_hash = meta.get("api_id"), meta.get("api_hash")
            if api_id and api_hash:
                return int(api_id), api_hash
        except Exception:
            pass
    return DEFAULT_TG_API_ID, DEFAULT_TG_API_HASH

MAMBA_CLIENT = '{"platform":"web","build":852}'
MAMBA_FEATURES = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)
S_POST_RE = re.compile(r'"s_post"\s*:\s*"([A-Za-z0-9]+)"')

FEMALE_NAMES = [
    "Мария", "Анна", "Елена", "Ольга", "Татьяна", "Наталья", "Светлана",
    "Виктория", "Дарья", "Юлия", "Екатерина", "Ирина", "Полина", "Алина",
]


def random_birthdate(min_age=20, max_age=30) -> str:
    age = random.randint(min_age, max_age)
    today = date.today()
    d = today.replace(year=today.year - age) - timedelta(days=random.randint(0, 365))
    return d.isoformat()


def _base_headers(device_id, csrf=None, referer=None):
    h = {
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "mamba-client": MAMBA_CLIENT,
        "mamba-features": MAMBA_FEATURES,
        "mamba-device-id": device_id,
    }
    if csrf:
        h["csrf-token"] = csrf
    if referer:
        h["Referer"] = referer
    return h


def _is_variti(resp):
    return resp.status_code == 403 and "<title>Variti</title>" in resp.text[:2000]


def _req(session, method, url, *, headers, data=None, params=None, retries=3):
    last = None
    for i in range(retries):
        r = session.request(method, url, headers=headers, data=data, params=params)
        if not _is_variti(r):
            return r
        last = r
        time.sleep(1.5 + i * 1.5)
    raise RuntimeError(f"Variti 403 на {method} {url}")


def register_only(use_proxy=True, location: str = "", min_age: int = 20, max_age: int = 30):
    """location — строка "countryId_regionId_cityId_metroId" (как в mamba_actions.get_location_current);
    пусто = сервер определяет гео сам по IP прокси (как раньше). Поле "location" реально
    присутствует в теле запроса регистрации — сверено с HAR."""
    proxy = proxy_pool.get_next_proxy() if use_proxy else ""
    mail = mail_tm.create_account()
    name = random.choice(FEMALE_NAMES)
    birth = random_birthdate(min_age, max_age)
    device_id = str(uuid.uuid4())
    print(f"[debug] mail={mail['address']} name={name} birth={birth} device={device_id}")

    proxies = {"http": proxy, "https": proxy} if proxy else None
    session = creq.Session(impersonate="chrome131", proxies=proxies, timeout=25)
    try:
        # 1) /pwa/shell -> cookies + s_post
        r = _req(session, "GET", f"{BASE}/pwa/shell",
                 headers=_base_headers(device_id, referer=f"{BASE}/service-worker.js"))
        if r.status_code != 200:
            raise RuntimeError(f"/pwa/shell: {r.status_code}")
        m = S_POST_RE.search(r.text)
        if not m:
            raise RuntimeError("s_post не найден")
        csrf = m.group(1)
        print(f"[debug] csrf={csrf}")

        # 2) registration (пропускаем checkUsername/validateBirthdate — они дают 403 csrf, но не мешают)
        body = json.dumps({
            "registration": {"email": mail["address"], "name": name, "gender": "F",
                             "lookFor": "M", "location": location or "", "birth": birth},
            "s_post": csrf,
        }, ensure_ascii=False).encode()
        r = _req(session, "POST", f"{BASE}/mobile/api/v5.17.0.0/registration/",
                 headers={**_base_headers(device_id, None, f"{BASE}/ru/final-step"),
                          "Content-Type": "text/plain;charset=UTF-8",
                          "Origin": BASE, "x-requested-with": "XMLHttpRequest"},
                 data=body, params={"lang_id": "ru"})
        if r.status_code != 200:
            raise RuntimeError(f"registration: {r.status_code} {r.text[:400]}")
        data = r.json()
        print(f"[debug] registration isAuth={data.get('isAuth')}")
        if not data.get("isAuth"):
            raise RuntimeError(f"registration failed: {data}")

        profile = data.get("profile", {})
        profile_id = profile.get("id")
        auth_secret = data.get("authSecret")
        login = profile.get("login") or f"mb{profile_id}"
        print(f"[debug] profile_id={profile_id} login={login}")

        # 3) deeplink Telegram — через cookie как в браузере
        # В браузере cookie содержат auth, mmbUID, UID, LOGIN, mambaSecret, SECRET.
        cookies = session.cookies.get_dict()
        cookie_updates = {
            "auth": auth_secret,
            "mmbUID": str(profile_id),
            "UID": str(profile_id),
            "LOGIN": login,
            "mmbSecret": session.cookies.get_dict().get("mmbSecret", ""),
            "SECRET": session.cookies.get_dict().get("SECRET", ""),
            "registered_once": "1",
            "level": "Low",
        }
        for k, v in cookie_updates.items():
            if v:
                session.cookies.set(k, v, domain=".mamba.ru")
        print("[debug] cookies обновлены для deeplink")

        r = _req(session, "GET", f"{BASE}/api/real_user/external_confirmation_url",
                 headers={**_base_headers(device_id, None, f"{BASE}/ru/profile/settings/verification"),
                          "Origin": BASE, "x-requested-with": "XMLHttpRequest"},
                 params={"method": "telegram", "_loc[locale]": "ru"})
        print(f"[debug] external_confirmation_url: {r.status_code} {r.text[:400]}")
        deeplink = None
        if r.status_code == 200:
            try:
                d = r.json()
            except Exception:
                d = None
            if isinstance(d, str):
                deeplink = d
            elif isinstance(d, dict):
                deeplink = d.get("url") or d.get("link") or d.get("deeplink") or ""
                if not deeplink and d.get("token"):
                    deeplink = f"tg://resolve?domain=mambarubot&start={d['token']}"
            else:
                deeplink = r.text.strip().strip('"')

        record = {
            "profile_id": profile_id,
            "login": login,
            "name": profile.get("name"),
            "gender": profile.get("gender"),
            "email": mail["address"],
            "email_password": mail.get("password", ""),
            "email_token": mail.get("token", ""),
            "auth_secret": auth_secret,
            "device_id": device_id,
            "csrf": csrf,
            "proxy": proxy,
            "deeplink": deeplink,
            "registered_at": datetime.now(timezone.utc).isoformat(),
            # Полный cookie jar (включая mmbsid) — без него MambaAccount не сможет
            # позже восстановить авторизованную сессию (см. mamba_actions.py).
            "cookies": session.cookies.get_dict(),
        }
        return record, deeplink
    finally:
        session.close()


async def _connect_tg_client(session_name: str, api_id: int, api_hash: str, proxy: str | None):
    """Подключение к Telegram с попыткой через прокси (тот же, что у Mamba-аккаунта) и
    откатом на прямое подключение, если прокси не может достучаться до Telegram.
    Это важно: далеко не все прокси-провайдеры (особенно дешёвые residential) пускают
    трафик до DC-адресов Telegram — часть фильтрует его как VOIP/мессенджеры. Слепой
    форс прокси без отката сделал бы только хуже (таймауты вместо рабочего прямого
    подключения) на тех пулах, что Telegram не пропускают."""
    from telethon import TelegramClient

    tg_proxy = proxy_pool.to_telethon_proxy(proxy) if proxy else None
    if tg_proxy:
        label = proxy.split("@")[-1] if "@" in proxy else proxy
        client = TelegramClient(session_name, api_id=api_id, api_hash=api_hash,
                                 proxy=tg_proxy, connection_retries=0, timeout=10)
        try:
            await client.connect()
            print(f"[debug] tg: подключились через прокси {label}")
            return client
        except Exception as e:
            print(f"[debug] tg: прокси {label} не пускает к Telegram "
                  f"({type(e).__name__}: {e}) — иду напрямую")
            try:
                await client.disconnect()
            except Exception:
                pass
    client = TelegramClient(session_name, api_id=api_id, api_hash=api_hash)
    await client.connect()
    return client


async def send_deeplink_to_bot(deeplink: str, tg_session: str | None = None, proxy: str | None = None):
    m = re.search(r"start=([^&]+)", deeplink or "")
    if not m:
        raise RuntimeError(f"не найден start в deeplink: {deeplink}")
    token = m.group(1)
    print(f"[debug] token={token}")

    session_name = tg_session or TG_SESSION
    api_id, api_hash = _tg_api_creds(session_name)
    client = await _connect_tg_client(session_name, api_id, api_hash, proxy)
    try:
        if not await client.is_user_authorized():
            print("[!] TG-сессия не авторизована")
            return False
        me = await client.get_me()
        print(f"[+] TG аккаунт: id={me.id} @{me.username}")

        try:
            await client.unblock("mambarubot")
        except Exception:
            pass

        await client.send_message("mambarubot", f"/start {token}")
        print("[debug] /start отправлен, ждём ответ…")

        for _ in range(15):
            msgs = await client.get_messages("mambarubot", limit=3)
            if msgs:
                latest = msgs[0]
                txt = latest.text or ""
                print(f"[debug] бот: {txt!r}")
                if any(w in txt.lower() for w in ("подтвержд", "успеш", "verified", "готово", "отлично")):
                    print("[+] Подтверждено!")
                    return True
                if latest.buttons:
                    try:
                        print("[debug] жмём кнопку…")
                        await latest.click(0)
                    except Exception as e:
                        print(f"[debug] click error: {e}")
            await asyncio.sleep(2)
        print("[!] ответ не получен (возможно бот Mamba временно сломан)")
        return False
    finally:
        await client.disconnect()


def _save_record(record: dict):
    with _lock:
        data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8")) if ACCOUNTS_FILE.exists() else {}
        data[str(record["profile_id"])] = record
        ACCOUNTS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    record, deeplink = register_only(use_proxy=True)
    print("\n[+] Аккаунт зарегистрирован:")
    print(json.dumps(record, ensure_ascii=False, indent=2))
    _save_record(record)

    if deeplink:
        print(f"\n[+] Deeplink: {deeplink}")
        try:
            ok = asyncio.run(send_deeplink_to_bot(deeplink, proxy=record.get("proxy")))
            record["telegram_verified"] = bool(ok)
            _save_record(record)
            print(f"\n[+] Telegram verified: {ok}")
        except Exception as e:
            print(f"[!] Ошибка отправки боту: {e}")
    else:
        print("\n[!] deeplink не получен — регистрация прошла, но ссылку не дали")