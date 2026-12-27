"""Заполнение профиля (онбординг) после регистрации/скачивания аккаунта."""
import json
import random
from pathlib import Path

from mamba_actions import MambaAccount

ABOUT_ME = "Люблю музыку, прогулки и хорошие разговоры. Ищу интересного человека 😊"
LOOK_FOR = "M"      # кого ищет: M / F / All
DATING_GOALS = "serious"  # цель: serious / dating / chat / etc.
AGE_FROM = 22
AGE_TO = 40
HEIGHT = 170
WEIGHT = 55
EDUCATION = "higher"
SMOKING = "no"
ALCOHOL = "sometimes"


def fill_profile(acc: dict) -> bool:
    """Заполняет анкету через REST-эндпоинты /api/dating-profile/change*."""
    m = MambaAccount(acc)
    try:
        csrf = m._csrf()
        headers = {
            "mamba-client": '{"platform":"web","build":852}',
            "mamba-features": (
                '{"features":"0001000A000C0025000F000300100018001F00200023002400270029'
                '002A002B002D002E002F00320033003400360039003F0040","details":"00180007002A0002"}'
            ),
            "mamba-device-id": acc.get("device_id") or "",
            "Csrf-Token": csrf,
            "csrf-token": csrf,
            "Origin": "https://www.mamba.ru",
            "x-requested-with": "XMLHttpRequest",
            "Content-Type": "application/json; charset=utf-8",
        }
        base = "https://www.mamba.ru"

        def post(path, body):
            r = m.session.post(f"{base}{path}", headers=headers,
                               data=json.dumps(body, ensure_ascii=False).encode(),
                               params={"_loc[locale]": "ru"})
            print(f"[profile] {path}: {r.status_code}")
            return r.status_code in (200, 204)

        ok = True
        ok &= post("/api/dating-profile/changeAboutMe", {"aboutMe": ABOUT_ME})
        ok &= post("/api/dating-profile/changeLookFor", {"lookFor": LOOK_FOR})
        ok &= post("/api/dating-profile/changeDatingGoals", {"datingGoals": DATING_GOALS})
        ok &= post("/api/dating-profile/changeLookForAgeRange",
                   {"ageFrom": AGE_FROM, "ageTo": AGE_TO})
        ok &= post("/api/dating-profile/changeHeight", {"height": HEIGHT})
        ok &= post("/api/dating-profile/changeWeight", {"weight": WEIGHT})
        ok &= post("/api/dating-profile/changeEducation", {"education": EDUCATION})
        ok &= post("/api/dating-profile/changeSmokingAttitude", {"smokingAttitude": SMOKING})
        ok &= post("/api/dating-profile/changeAlcoholAttitude", {"alcoholAttitude": ALCOHOL})
        print(f"[profile] онбординг {'OK' if ok else 'частично'}")
        return ok
    finally:
        m.close()