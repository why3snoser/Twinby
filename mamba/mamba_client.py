"""Клиент веб-API Mamba через curl_cffi — одна сессия на весь флоу регистрации.

Флоу (по HAR):
  GET  /pwa/shell                                  -> s_post (= csrf-token) + cookie
  POST /api/registration/checkUsername             -> 204
  POST /api/registration/validateBirthdate         -> 204
  POST /mobile/api/v5.17.0.0/registration/?lang_id=ru -> 200 {isAuth, profile, authSecret}
  POST /api/auth-jwt/generateToken                 -> 200 {token}
"""
import json
import random
import re
import time
import uuid
from datetime import date, timedelta

from curl_cffi import requests as creq

BASE = "https://www.mamba.ru"

# Заголовки Mamba (без UA/sec-ch-ua — их ставит curl_cffi под impersonate)
MAMBA_CLIENT_HEADER = '{"platform":"web","build":852}'
MAMBA_FEATURES_HEADER = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)

S_POST_RE = re.compile(r'"s_post"\s*:\s*"([A-Za-z0-9]+)"')
CSRF_RE = re.compile(r'csrf[_-]?token["\']?\s*[:=]\s*["\']([A-Za-z0-9]+)')

FEMALE_NAMES = [
    "Мария", "Анна", "Елена", "Ольга", "Татьяна", "Наталья", "Светлана",
    "Виктория", "Дарья", "Юлия", "Екатерина", "Ирина", "Полина", "Алина",
]


class MambaError(RuntimeError):
    pass


class VaritiBlock(MambaError):
    pass


def _is_variti(resp) -> bool:
    if resp.status_code != 403:
        return False
    txt = resp.text[:2000]
    return "<title>Variti</title>" in txt or "variti" in txt.lower()


def _base_headers(device_id: str, referer: str | None = None, csrf: str | None = None) -> dict:
    h = {
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "mamba-client": MAMBA_CLIENT_HEADER,
        "mamba-features": MAMBA_FEATURES_HEADER,
        "mamba-device-id": device_id,
    }
    if referer:
        h["Referer"] = referer
    if csrf:
        h["csrf-token"] = csrf
    return h


def _new_session(proxy: str | None) -> creq.Session:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    return creq.Session(impersonate="chrome131", proxies=proxies, timeout=25)


def _request_with_retry(
    session: creq.Session,
    method: str,
    url: str,
    *,
    headers: dict,
    data: bytes | None = None,
    params: dict | None = None,
    retries: int = 3,
):
    last = None
    for attempt in range(retries):
        resp = session.request(method, url, headers=headers, data=data, params=params)
        if not _is_variti(resp):
            return resp
        last = resp
        time.sleep(1.5 + attempt * 1.5)
    raise VaritiBlock(
        f"Variti 403 после {retries} попыток на {method} {url} (status={last.status_code})"
    )


def fetch_shell(session: creq.Session, device_id: str) -> str:
    resp = _request_with_retry(
        session, "GET", f"{BASE}/pwa/shell",
        headers=_base_headers(device_id, referer=f"{BASE}/service-worker.js"),
    )
    if resp.status_code != 200:
        raise MambaError(f"/pwa/shell: {resp.status_code} {resp.text[:300]}")
    m = S_POST_RE.search(resp.text) or CSRF_RE.search(resp.text)
    if not m:
        raise MambaError("s_post/csrf-token не найден в /pwa/shell")
    return m.group(1)


def check_username(session: creq.Session, device_id: str, csrf: str, username: str) -> None:
    body = json.dumps({"username": username}, ensure_ascii=False).encode("utf-8")
    headers = _base_headers(device_id, referer=f"{BASE}/ru/enter-name", csrf=csrf)
    headers.update({
        "Content-Type": "application/json; charset=utf-8",
        "Origin": BASE,
        "x-requested-with": "XMLHttpRequest",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    })
    resp = _request_with_retry(
        session, "POST", f"{BASE}/api/registration/checkUsername",
        headers=headers, data=body, params={"_loc[locale]": "ru"},
    )
    if resp.status_code not in (200, 204):
        raise MambaError(f"checkUsername: {resp.status_code} {resp.text[:200]}")


def validate_birthdate(session: creq.Session, device_id: str, csrf: str, birth: str) -> None:
    body = json.dumps({"birthdate": birth}).encode("utf-8")
    headers = _base_headers(device_id, referer=f"{BASE}/ru/enter-birthday", csrf=csrf)
    headers.update({
        "Content-Type": "application/json; charset=utf-8",
        "Origin": BASE,
        "x-requested-with": "XMLHttpRequest",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    })
    resp = _request_with_retry(
        session, "POST", f"{BASE}/api/registration/validateBirthdate",
        headers=headers, data=body, params={"_loc[locale]": "ru"},
    )
    if resp.status_code not in (200, 204):
        raise MambaError(f"validateBirthdate: {resp.status_code} {resp.text[:200]}")


def register(
    email: str,
    name: str | None = None,
    gender: str = "F",
    look_for: str = "M",
    birth: str | None = None,
    proxy: str | None = None,
    device_id: str | None = None,
) -> dict:
    name = name or random.choice(FEMALE_NAMES)
    birth = birth or random_birthdate()
    device_id = device_id or str(uuid.uuid4())

    session = _new_session(proxy)
    try:
        # 1) shell -> s_post / csrf
        csrf = fetch_shell(session, device_id)
        print("[debug] cookies after shell:", session.cookies.get_dict())
        print("[debug] csrf:", csrf)
        print("[debug] device_id:", device_id)

        # 2) валидации
        check_username(session, device_id, csrf, name)
        validate_birthdate(session, device_id, csrf, birth)

        # 3) регистрация (с ретраем на isAuth=False)
        reg_body = json.dumps(
            {
                "registration": {
                    "email": email,
                    "name": name,
                    "gender": gender,
                    "lookFor": look_for,
                    "location": "",
                    "birth": birth,
                },
                "s_post": csrf,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        reg_headers = _base_headers(device_id, referer=f"{BASE}/ru/final-step")
        reg_headers.update({
            "Content-Type": "text/plain;charset=UTF-8",
            "Origin": BASE,
            "x-requested-with": "XMLHttpRequest",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        })

        data = None
        for attempt in range(3):
            resp = _request_with_retry(
                session, "POST", f"{BASE}/mobile/api/v5.17.0.0/registration/",
                headers=reg_headers, data=reg_body, params={"lang_id": "ru"},
            )
            print(f"[debug] registration attempt {attempt+1}: {resp.status_code} {resp.text[:300]}")
            if resp.status_code != 200:
                raise MambaError(f"registration: {resp.status_code} {resp.text[:500]}")
            data = resp.json()
            if data.get("isAuth"):
                break
            # errorCode 58 — подождём и попробуем ещё раз
            time.sleep(2.0)

        if not data or not data.get("isAuth"):
            raise MambaError(f"registration isAuth=false after retries: {data}")

        # 4) JWT (не критично)
        jwt_token = None
        try:
            jwt_headers = _base_headers(device_id, referer=f"{BASE}/ru/final-step")
            jwt_headers.update({
                "Content-Type": "application/json; charset=utf-8",
                "Csrf-Token": csrf,
                "Mamba-Client-Mode": "Background",
                "Origin": BASE,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            })
            r2 = _request_with_retry(
                session, "POST", f"{BASE}/api/auth-jwt/generateToken",
                headers=jwt_headers, data=b"",
            )
            if r2.status_code == 200 and r2.text.strip():
                jwt_token = r2.json().get("token")
        except Exception as e:
            print("[debug] JWT failed (не критично):", e)

        data["jwt"] = jwt_token
        data["device_id"] = device_id
        data["csrf"] = csrf
        # Полный cookie jar (включая mmbsid — реальный ключ серверной сессии; без него
        # восстановленная позже сессия не авторизуется, даже с правильным auth_secret).
        data["cookies"] = session.cookies.get_dict()
        return data
    finally:
        session.close()


def random_birthdate(min_age: int = 20, max_age: int = 30) -> str:
    age = random.randint(min_age, max_age)
    today = date.today()
    d = today.replace(year=today.year - age) - timedelta(days=random.randint(0, 365))
    return d.isoformat()