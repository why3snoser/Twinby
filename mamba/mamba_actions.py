"""Лайки (через голосование за фото), матчи, сообщения, фильтр по дате регистрации (ID)
и смена гео для Mamba.

Все GraphQL-запросы и REST-тела ниже сверены построчно с реальными HAR-дампами
(see: SearchBasicUsers, Rating/photoRating, ratings/v2/voting/photos/{id}/like|dislike,
ContactsAndMatches, EventsEncounter, SearchUpdateFilters, dating-profile/change*).
"""
import json
import random
import re
import time
from pathlib import Path

from curl_cffi import requests as creq
from curl_cffi import CurlMime

BASE = "https://www.mamba.ru"
MAMBA_CLIENT = '{"platform":"web","build":852}'
MAMBA_FEATURES = (
    '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
    '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
)
S_POST_RE = re.compile(r'"s_post"\s*:\s*"([A-Za-z0-9]+)"')


class AccountBannedError(Exception):
    """Mamba реально заблокировала анкету (code=user_banned на голосовании) —
    подтверждено живым тестом (2026-12-29): сервер отвечает так на КАЖДЫЙ лайк,
    дальнейшие попытки бессмысленны, нужно остановиться и пометить аккаунт."""

# ===== НАСТРОЙКИ =====
ENABLE_LIKES = True
ENABLE_MESSAGES = True
LIKE_DELAY_MIN = 8
LIKE_DELAY_MAX = 25
MSG_DELAY_MIN = 12
MSG_DELAY_MAX = 40
MESSAGE_TEXT = "Привет) Как настроение? 😉"

# ===== ФИЛЬТР ПО ДАТЕ РЕГИСТРАЦИИ (ID) =====
# Как в Twinby: один параметр "не старше N дней с регистрации" (0 = выкл), без
# отдельного "не младше" — самые свежие анкеты не отсеиваются.
BASE_ID = 1846822310
BASE_DATE_TS = 1798398660
DAYS_PER_ID = 12000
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
        h["csrf-token"] = csrf  # ровно один регистр заголовка — как в реальном трафике
    if referer:
        h["Referer"] = referer
    return h


def _is_variti(resp):
    return resp.status_code == 403 and "<title>Variti</title>" in resp.text[:2000]


def _req(session, method, url, *, headers, data=None, params=None, multipart=None, retries=3):
    for i in range(retries):
        r = session.request(method, url, headers=headers, data=data, params=params, multipart=multipart)
        if not _is_variti(r):
            return r
        time.sleep(1.5 + i * 1.5)
    raise RuntimeError(f"Variti 403 на {method} {url}")


def get_id_min(age_days_max: int, base_id: int = BASE_ID, days_per_id: int = DAYS_PER_ID) -> int:
    """Минимальный ID анкеты, чья примерная дата регистрации не старше age_days_max
    дней назад (0 и меньше — фильтр отключён, вызывающий код get_id_min не зовёт)."""
    return base_id - int(age_days_max * days_per_id)


def filter_by_id_range(user_ids: list[int], id_min: int) -> list[int]:
    return [u for u in user_ids if u >= id_min]


# Дефолтный набор полей для mutation SearchUpdateFilters (SearchFilterInput) — сверен
# с реальным телом запроса. Сервер требует весь объект целиком (не только location),
# поэтому держим дефолты тут и даём переопределять только нужное.
DEFAULT_SEARCH_FILTER = {
    "ageFrom": 18, "ageTo": 45,
    "alcoholAttitude": [], "appearance": [], "children": [], "constitution": [],
    "datingGoals": ["SeriousRelationship"],
    "education": [], "heightFrom": 150, "heightTo": 220, "homeStatus": [],
    "interests": [], "isNearby": False, "languages": [],
    "lookFor": "M",  # !! строка, не массив — в отличие от SearchCriteriaInput
    "materialStatus": [], "orientation": [], "photo": "With",
    "profileNewness": "All", "smokingAttitude": [],
    "weightFrom": 40, "weightTo": 160, "zodiacSign": [],
}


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
        # Полный cookie jar, сохранённый в момент регистрации (включая mmbsid — реальный
        # ключ серверной сессии). Без него сервер не считает сессию авторизованной, даже
        # если выставлены auth/mmbUID/UID вручную — это и было причиной ошибки csrf на
        # всех GraphQL-запросах у аккаунтов, сохранённых до этого фикса.
        saved_cookies = self.record.get("cookies") or {}
        for name, value in saved_cookies.items():
            if value:
                self.session.cookies.set(name, value, domain=".mamba.ru")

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

    def gql(self, query: str, variables: dict | None = None, operation_name: str | None = None) -> dict:
        csrf = self._csrf()
        csrf_cookie = self.session.cookies.get_dict().get("s_post") or csrf
        payload = {"query": query, "variables": variables or {}}
        if operation_name:
            payload["operationName"] = operation_name
        body = json.dumps(payload).encode()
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
        """my.encounters.voting.limits — реальная схема (не eventsEncounter!)."""
        q = """
        query EventsEncounter {
          my {
            id
            encounters {
              voting {
                limits {
                  dailyLimit
                  numberOfVotesMade
                  limitRenewalIn
                }
              }
            }
          }
        }
        """
        try:
            data = self.gql(q, operation_name="EventsEncounter")
            limits = (((data.get("my") or {}).get("encounters") or {}).get("voting") or {}).get("limits") or {}
            daily = limits.get("dailyLimit")
            made = limits.get("numberOfVotesMade")
            if daily is not None and made is not None:
                limits["left"] = max(0, daily - made)
            return limits
        except Exception as e:
            print(f"[limits] {e}")
            return {}

    def get_rating_feed(self, age_from: int, age_to: int, gender: str,
                        location: str, height_from: int = 150, height_to: int = 220,
                        offset_photo_id: int = 0, limit: int = 15) -> tuple[list[dict], int]:
        """Лента голосования (photoRating) — реальная "лента" для лайков/дизлайков.
        location — строка "countryId_regionId_cityId_metroId" (см. get_location_current).
        Возвращает (candidates, next_offset_photo_id); candidate = {photo_id, user_id, name, age}.
        """
        q = """
        query Rating($ageFrom: Int!, $ageTo: Int!, $gender: String!, $heightFrom: Int,
                     $heightTo: Int, $offsetPhotoId: Int, $location: String, $limit: Int!) {
          photoRating {
            queue(ageFrom: $ageFrom, ageTo: $ageTo, gender: $gender, heightFrom: $heightFrom,
                  heightTo: $heightTo, location: $location, offsetPhotoId: $offsetPhotoId,
                  limit: $limit) {
              offsetPhotoId
              photos {
                photo { photoId: id }
                photoOwner { id name age }
              }
            }
          }
        }
        """
        variables = {
            "ageFrom": age_from, "ageTo": age_to, "gender": gender,
            "heightFrom": height_from, "heightTo": height_to,
            "location": location, "offsetPhotoId": offset_photo_id, "limit": limit,
        }
        try:
            data = self.gql(q, variables, operation_name="Rating")
            queue = ((data.get("photoRating") or {}).get("queue")) or {}
            photos = queue.get("photos") or []
            candidates = []
            for p in photos:
                photo = p.get("photo") or {}
                owner = p.get("photoOwner") or {}
                if photo.get("photoId") is None or owner.get("id") is None:
                    continue
                candidates.append({
                    "photo_id": photo["photoId"], "user_id": owner["id"],
                    "name": owner.get("name"), "age": owner.get("age"),
                })
            return candidates, queue.get("offsetPhotoId") or 0
        except Exception as e:
            print(f"[rating-feed] {e}")
            return [], offset_photo_id

    def vote_photo(self, photo_id: int, like: bool = True) -> dict | None:
        """POST /api/ratings/v2/voting/photos/{id}/like|dislike, body {"voteSource":1}.
        Ответ: {"photoOwnerId": <user_id>, "rewardedWithGift": bool}."""
        action = "like" if like else "dislike"
        csrf = self._csrf()
        body = json.dumps({"voteSource": 1}).encode()
        r = _req(self.session, "POST", f"{BASE}/api/ratings/v2/voting/photos/{photo_id}/{action}",
                 headers={**_headers(self.device_id, csrf, f"{BASE}/ru/"),
                          "Content-Type": "application/json; charset=utf-8"},
                 data=body, params={"_loc[locale]": "ru"})
        if r.status_code != 200:
            print(f"[vote] {action} photo={photo_id}: {r.status_code} {r.text[:200]}")
            try:
                body = r.json()
            except Exception:
                body = {}
            notice = body.get("notice") or {}
            if body.get("code") == "user_banned" or notice.get("noticeId") == "user-banned":
                raise AccountBannedError((notice.get("payload") or {}).get("textTitle") or "профиль заблокирован")
            return None
        try:
            return r.json()
        except Exception:
            return {}

    def like(self, photo_id: int) -> dict | None:
        return self.vote_photo(photo_id, like=True)

    def dislike(self, photo_id: int) -> dict | None:
        return self.vote_photo(photo_id, like=False)

    def check_match(self, user_id: int) -> bool:
        """ContactsAndMatches: матчи лежат в my.messenger.matchesList.contacts.nodes[]
        (поле userId); отдельного isMatch в ответе нет — наличие в этом списке и есть матч."""
        try:
            return any(uid == user_id for uid in self.get_matches())
        except Exception as e:
            print(f"[match] {user_id}: {e}")
            return False

    def get_matches(self, limit: int = 100) -> list[int]:
        """Та же ContactsAndMatches, но отдаёт все userId матчей сразу — для рассылки
        (проверить КАЖДОГО текущего мэтча, кому мы ещё не написали), а не только
        проверить ОДНОГО конкретного (как check_match, которым пользуется лайкинг
        сразу после свайпа)."""
        q = """
        query ContactsAndMatches($matchesLimit: Int) {
          my {
            messenger {
              matchesList: contactsList {
                contacts(limit: $matchesLimit, type: MATCH) {
                  nodes { userId }
                }
              }
            }
          }
        }
        """
        data = self.gql(q, {"matchesLimit": limit}, operation_name="ContactsAndMatches")
        nodes = ((((data.get("my") or {}).get("messenger") or {})
                  .get("matchesList") or {}).get("contacts") or {}).get("nodes") or []
        return [n.get("userId") for n in nodes if n.get("userId") is not None]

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

    def search_users(self, age_from: int = 18, age_to: int = 45, look_for: str = "M",
                     location: dict | None = None, limit: int = 56,
                     cursor: str | None = None) -> tuple[list[dict], str | None, bool]:
        """SearchBasicUsers — явный поиск по фильтрам (не голосование). Возвращает
        (candidates, end_cursor, has_next_page); candidate = {id, name, age, photo_id}."""
        q = """
        query SearchBasicUsers($criteria: SearchCriteriaInput!, $cursor: Cursor, $limit: Int!) {
          search {
            basic {
              users(criteria: $criteria, cursor: $cursor, limit: $limit) {
                nodes {
                  profile {
                    id
                    name
                    age
                    gender
                    incognito
                    deleted
                    photos { default { id } }
                  }
                }
                pageInfo { endCursor hasNextPage }
                totalCount
              }
            }
          }
        }
        """
        criteria = {
            "ageFrom": age_from, "ageTo": age_to,
            "alcoholAttitude": [], "appearance": [], "children": [], "constitution": [],
            "datingGoals": ["SeriousRelationship"], "education": [],
            "heightFrom": 150, "heightTo": 220, "homeStatus": [], "interests": [],
            "isNearby": False, "languages": [],
            "location": location or {"countryId": 3159, "regionId": 4312, "cityId": 4400, "metroId": 0},
            "materialStatus": [], "orientation": [], "photo": "With",
            "profileNewness": "All", "smokingAttitude": [],
            "weightFrom": 40, "weightTo": 160, "zodiacSign": [],
            "lookFor": [look_for],
        }
        try:
            data = self.gql(q, {"criteria": criteria, "cursor": cursor, "limit": limit},
                            operation_name="SearchBasicUsers")
            block = ((data.get("search") or {}).get("basic") or {}).get("users") or {}
            nodes = block.get("nodes") or []
            candidates = []
            for n in nodes:
                profile = n.get("profile") or {}
                if profile.get("deleted") or not profile.get("id"):
                    continue
                photo = (profile.get("photos") or {}).get("default") or {}
                candidates.append({
                    "id": profile["id"], "name": profile.get("name"),
                    "age": profile.get("age"), "photo_id": photo.get("id"),
                })
            page_info = block.get("pageInfo") or {}
            return candidates, page_info.get("endCursor"), bool(page_info.get("hasNextPage"))
        except Exception as e:
            print(f"[search] {e}")
            return [], None, False

    def get_location_current(self) -> dict:
        """GET /api/location/current — гео по IP текущей сессии (прокси).
        {"country":.., "region":.., "city":.., "metro":.., "location":"c_r_ci_m", ...}"""
        r = _req(self.session, "GET", f"{BASE}/api/location/current",
                 headers=_headers(self.device_id), params={"_loc[locale]": "ru"})
        try:
            return r.json()
        except Exception:
            return {}

    def set_coords(self, lat: float, lng: float) -> bool:
        """POST /api/profiles/my/coords — {"lat":.., "lng":..} -> 204. Город в Mamba
        определяется строго по этим координатам, не по IP прокси (сверено живым HAR: сайт
        шлёт сюда geolocation, ровно как антидетект-браузер подставляет Custom geolocation
        для VK/Twinby). get_location_current() эти координаты игнорирует — это отдельный
        от IP-гео канал."""
        csrf = self._csrf()
        headers = {**_headers(self.device_id, csrf, f"{BASE}/ru/search"),
                   "Content-Type": "application/json; charset=utf-8",
                   "Mamba-Client-Mode": "Background"}
        body = json.dumps({"lat": lat, "lng": lng}).encode()
        for attempt in range(3):
            r = _req(self.session, "POST", f"{BASE}/api/profiles/my/coords",
                     headers=headers, data=body, params={"_loc[locale]": "ru"})
            if _is_variti(r):
                time.sleep(2.0)
                continue
            ok = r.status_code in (200, 204)
            if not ok:
                print(f"[coords] {r.status_code} {r.text[:200]}")
            return ok
        return False

    def upload_photo(self, image_bytes: bytes, filename: str = "photo.jpg",
                     content_type: str = "image/jpeg") -> dict | None:
        """Загрузка фото: GET photos/upload -> {"uploadUrl": "...?s_post=.."}, затем
        POST multipart на uploadUrl, поле формы "photo[]" (оба шага сверены с HAR)."""
        csrf = self._csrf()
        r = _req(self.session, "GET", f"{BASE}/mobile/api/v5.17.0.0/photos/upload",
                 headers=_headers(self.device_id), params={"s_post": csrf})
        if r.status_code != 200:
            print(f"[photo] upload (init): {r.status_code} {r.text[:200]}")
            return None
        try:
            info = r.json()
        except Exception:
            print(f"[photo] upload (init): невалидный JSON: {r.text[:200]}")
            return None
        upload_url = info.get("uploadUrl")
        if not upload_url:
            print(f"[photo] uploadUrl отсутствует: {info}")
            return None

        mime = CurlMime()
        mime.addpart(name="photo[]", filename=filename, content_type=content_type, data=image_bytes)
        r2 = _req(self.session, "POST", upload_url,
                  headers=_headers(self.device_id, referer=f"{BASE}/ru/"),
                  multipart=mime)
        if r2.status_code not in (200, 201):
            print(f"[photo] upload (post): {r2.status_code} {r2.text[:300]}")
            return None
        try:
            return r2.json()
        except Exception:
            return {}

    def change_search_location(self, country_id: int, region_id: int, city_id: int,
                               metro_id: int = 0, **filter_overrides) -> bool:
        """Смена гео поиска (аналог смены города в Twinby) — mutation SearchUpdateFilters.
        Сервер требует весь объект фильтра целиком, поэтому берём DEFAULT_SEARCH_FILTER
        и подменяем location (+ что передали в filter_overrides)."""
        q = """
        mutation SearchUpdateFilters($filter: SearchFilterInput!) {
          searchUpdateFilters(filter: $filter) { mutationId }
        }
        """
        filt = {**DEFAULT_SEARCH_FILTER, **filter_overrides,
                "location": {"countryId": country_id, "regionId": region_id,
                            "cityId": city_id, "metroId": metro_id}}
        try:
            self.gql(q, {"filter": filt}, operation_name="SearchUpdateFilters")
            return True
        except Exception as e:
            print(f"[geo] смена локации: {e}")
            return False

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass
