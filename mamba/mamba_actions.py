"""Лайки, сообщения, матчи и фильтр по дате регистрации (ID) для Mamba."""
import json
import random
import re
import time
from pathlib import Path

from curl_cffi import requests as creq

BASE = "https://www.mamba.ru"
MAMBA_CLIENT = '{"platform":"web","build":852}'
MAMBA_FEATURES = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)
S_POST_RE = re.compile(r'"s_post"\s*:\s*"([A-Za-z0-9]+)"')

# ===== НАСТРОЙКИ =====
ENABLE_LIKES = True
ENABLE_MESSAGES = True
LIKE_DELAY_MIN = 8
LIKE_DELAY_MAX = 25
MSG_DELAY_MIN = 12
MSG_DELAY_MAX = 40
MESSAGE_TEXT = "Привет) Как настроение? 😉"

# ===== ФИЛЬТР ПО ДАТЕ РЕГИСТРАЦИИ (ID) =====
BASE_ID = 1846822310
BASE_DATE_TS = 1798398660
DAYS_PER_ID = 12000
AGE_DAYS_MIN = 5
AGE_DAYS_MAX = 40


def _headers(device_id, csrf=None, referer=None):
    h = {
        "Accept": "*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "DNT": "1",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
        "mamba-client": MAMBA_CLIENT,
        "mamba-features": MAMBA_FEATURES,
        "mamba-device-id": device_id,
        "Origin": BASE,
        "x-requested-with": "XMLHttpRequest",
    }
    if csrf:
        h["Csrf-Token"] = csrf
        h["csrf-token"] = csrf
    if referer:
        h["Referer"] = referer
    return h


def _is_variti(resp):
    return resp.status_code == 403 and "<title>Variti</title>" in resp.text[:2000]


def _req(session, method, url, *, headers, data=None, params=None, retries=3):
    for i in range(retries):
        r = session.request(method, url, headers=headers, data=data, params=params)
        if not _is_variti(r):
            return r
        time.sleep(1.5 + i * 1.5)
    raise RuntimeError(f"Variti 403 на {method} {url}")


def get_id_range(age_days_min: int, age_days_max: int,
                 base_id: int = BASE_ID, days_per_id: int = DAYS_PER_ID) -> tuple[int, int]:
    id_max = base_id - int(age_days_min * days_per_id)
    id_min = base_id - int(age_days_max * days_per_id)
    return id_min, id_max


def filter_by_id_range(user_ids: list[int], id_min: int, id_max: int) -> list[int]:
    return [u for u in user_ids if id_min <= u <= id_max]


class MambaAccount:
    def __init__(self, record: dict):
        self.record = record
        self.profile_id = record["profile_id"]
        self.device_id = record.get("device_id") or ""
        self.csrf = record.get("csrf") or ""
        self.proxy = record.get("proxy") or None
        self.session = creq.Session(
            impersonate="chrome131",
            proxies={"http": self.proxy, "https": self.proxy} if self.proxy else None,
            timeout=25,
        )
        self._auth_cookies()

    def _auth_cookies(self):
        auth_secret = self.record.get("auth_secret")
        login = self.record.get("login") or f"mb{self.profile_id}"
        if auth_secret:
            self.session.cookies.set("auth", auth_secret, domain=".mamba.ru")
        self.session.cookies.set("mmbUID", str(self.profile_id), domain=".mamba.ru")
        self.session.cookies.set("UID", str(self.profile_id), domain=".mamba.ru")
        self.session.cookies.set("LOGIN", login, domain=".mamba.ru")
        self.session.cookies.set("registered_once", "1", domain=".mamba.ru")
        self.session.cookies.set("level", "Low", domain=".mamba.ru")
        for k in ("mmbSecret", "SECRET"):
            if self.record.get(k):
                self.session.cookies.set(k, self.record[k], domain=".mamba.ru")

    def _csrf(self):
        """GET /pwa/shell -> cookie s_post (приоритет), иначе html."""
        r = _req(self.session, "GET", f"{BASE}/pwa/shell",
                 headers=_headers(self.device_id, referer=f"{BASE}/service-worker.js"))
        cookies = self.session.cookies.get_dict()
        if cookies.get("s_post"):
            self.csrf = cookies["s_post"]
        else:
            m = S_POST_RE.search(r.text)
            if m:
                self.csrf = m.group(1)
        print(f"[csrf] cookie={cookies.get('s_post')} html={self.csrf}")
        return self.csrf

    def gql(self, query: str, variables: dict | None = None) -> dict:
        csrf = self._csrf()
        csrf_cookie = self.session.cookies.get_dict().get("s_post") or csrf
        body = json.dumps({"query": query, "variables": variables or {}}).encode()
        r = _req(self.session, "POST", f"{BASE}/api/graphql/",
                 headers={**_headers(self.device_id, csrf_cookie, f"{BASE}/ru/"),
                          "Content-Type": "application/json; charset=utf-8"},
                 data=body, params={"_loc[locale]": "ru"})
        if r.status_code != 200:
            raise RuntimeError(f"GraphQL {r.status_code}: {r.text[:300]}")
        data = r.json()
        if data.get("errors"):
            raise RuntimeError(f"GraphQL errors: {data['errors']}")
        return data.get("data") or {}

    def get_limits(self) -> dict:
        q = """
        query EventsEncounter {
          eventsEncounter {
            voting { limits { total used left resetAt } }
          }
        }
        """
        try:
            data = self.gql(q)
            return (data.get("eventsEncounter") or {}).get("voting", {}).get("limits", {}) or {}
        except Exception as e:
            print(f"[limits] {e}")
            return {}

    def like(self, user_id: int) -> bool:
        q = """
        mutation ContactsAddToFav($usersIds: [UserId!]!) {
          contactsAddToFav(usersIds: $usersIds) { mutationId }
        }
        """
        try:
            self.gql(q, {"usersIds": [user_id]})
            return True
        except Exception as e:
            print(f"[like] {user_id}: {e}")
            return False

    def check_match(self, user_id: int) -> bool:
        q = """
        query ContactsAndMatches {
          contactsAndMatches {
            matches { userId isMatch }
          }
        }
        """
        try:
            data = self.gql(q)
            matches = (data.get("contactsAndMatches") or {}).get("matches") or []
            for m in matches:
                if m.get("userId") == user_id and m.get("isMatch"):
                    return True
            return False
        except Exception as e:
            print(f"[match] {user_id}: {e}")
            return False

    def send_message(self, user_id: int, text: str) -> bool:
        csrf = self._csrf()
        body = json.dumps({"anketaId": user_id, "message": text, "s_post": csrf},
                          ensure_ascii=False).encode()
        r = _req(self.session, "POST", f"{BASE}/mobile/api/v5.17.0.0/users/{user_id}/post",
                 headers={**_headers(self.device_id, csrf, f"{BASE}/ru/"),
                          "Content-Type": "application/json; charset=utf-8"},
                 data=body)
        if r.status_code not in (200, 201, 204):
            print(f"[msg] {user_id}: {r.status_code} {r.text[:200]}")
            return False
        return True

    def search_users(self, limit: int = 20, cursor: str | None = None) -> tuple[list[int], str | None]:
        q = """
        query SearchBasicUsers($criteria: SearchCriteriaInput!, $cursor: Cursor, $limit: Int!) {
          searchBasicUsers(criteria: $criteria, cursor: $cursor, limit: $limit) {
            users { id }
            cursor
          }
        }
        """
        try:
            data = self.gql(q, {"criteria": {}, "cursor": cursor, "limit": limit})
            block = data.get("searchBasicUsers") or {}
            users = block.get("users") or []
            return [u["id"] for u in users], block.get("cursor")
        except Exception as e:
            print(f"[search] {e}")
            return [], None

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass