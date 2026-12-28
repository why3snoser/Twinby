"""Заполнение профиля (онбординг) после регистрации/скачивания аккаунта.

Поддерживает переопределение из веб-панели (пресет/настройки): возраст "кого ищет",
рост (как фиксированный, так и случайный диапазон "от-до" — как в Twinby), случайный
профиль (курение/алкоголь из допустимых вариантов — у Mamba нет подтверждённых трафиком
полей религии/языков/детей/интересов, в отличие от Twinby, поэтому туда не лезем) и
загрузку фото из пулов (основной + доп.), 1 главное + N доп., со случайным выбором и
дедупликацией по содержимому — та же логика, что в app.py Twinby."""
import hashlib
import json
import random
from pathlib import Path

from mamba_actions import MambaAccount

BASE_DIR = Path(__file__).parent
PHOTO_POOL_DIR = BASE_DIR / "photo_pool"
EXTRA_PHOTO_POOL_DIR = BASE_DIR / "extra_photo_pool"
PHOTO_POOL_DIR.mkdir(exist_ok=True)
EXTRA_PHOTO_POOL_DIR.mkdir(exist_ok=True)

MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

ABOUT_ME = "Люблю музыку, прогулки и хорошие разговоры. Ищу интересного человека 😊"
LOOK_FOR = "M"      # кого ищет: M / F / All
DATING_GOALS = "serious"  # ключ в DATING_GOALS_MAP ниже
# Реально подтверждён HAR-дампом только "SeriousRelationship"; остальные — предположительно
# (сервер их не проверял в капчуре), используем как лучшее приближение к реальному enum'у.
DATING_GOALS_MAP = {
    "serious": ["SeriousRelationship"],
    "dating": ["Dating"],
    "chat": ["Chat"],
}
AGE_FROM = 22
AGE_TO = 40
HEIGHT = 170
WEIGHT = 55
EDUCATION = "higher"
SMOKING = "no"
ALCOHOL = "sometimes"

# "Случайный профиль" — у Mamba из подтверждённых трафиком полей под рандомизацию
# подходят только курение и алкоголь (двух правдоподобных вариантов каждое); в отличие
# от Twinby здесь нет подтверждённых endpoint'ов для религии/языков/детей/интересов.
RANDOM_SMOKING_OPTIONS = ("no", "sometimes")
RANDOM_ALCOHOL_OPTIONS = ("no", "sometimes")


def _list_photo_pool() -> list[str]:
    return sorted(p.name for p in PHOTO_POOL_DIR.iterdir() if p.is_file() and p.suffix.lower() in MIME)


def _list_extra_photo_pool() -> list[str]:
    return sorted(p.name for p in EXTRA_PHOTO_POOL_DIR.iterdir() if p.is_file() and p.suffix.lower() in MIME)


def _sha1(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def upload_photos(m: MambaAccount, extra_count: int = 0) -> tuple[str, int]:
    """1 случайное главное фото из PHOTO_POOL_DIR (пробует следующее при отказе сервера) +
    до extra_count РАЗНЫХ доп. фото из EXTRA_PHOTO_POOL_DIR (дубликаты главного исключаются
    по sha1 содержимого). Возвращает (имя принятого главного фото или "", сколько доп. принято)."""
    main_files = _list_photo_pool()
    if not main_files:
        print("[photo] пул основных фото пуст — нечего загружать")
        return "", 0
    random.shuffle(main_files)
    main_name = ""
    main_sha = ""
    for fname in main_files:
        path = PHOTO_POOL_DIR / fname
        data = path.read_bytes()
        mime = MIME.get(path.suffix.lower())
        res = m.upload_photo(data, fname, mime)
        if res is not None:
            main_name = fname
            main_sha = _sha1(path)
            print(f"[photo] главное фото принято: {fname}")
            break
        print(f"[photo] главное фото отклонено: {fname}")
    if not main_name:
        print("[photo] ни одно фото из пула не принято")

    accepted = 0
    if extra_count > 0:
        extra_files = _list_extra_photo_pool()
        if main_sha:
            extra_files = [f for f in extra_files if _sha1(EXTRA_PHOTO_POOL_DIR / f) != main_sha]
        random.shuffle(extra_files)
        for fname in extra_files:
            if accepted >= extra_count:
                break
            path = EXTRA_PHOTO_POOL_DIR / fname
            mime = MIME.get(path.suffix.lower())
            res = m.upload_photo(path.read_bytes(), fname, mime)
            if res is not None:
                accepted += 1
                print(f"[photo] доп. фото принято: {fname}")
            else:
                print(f"[photo] доп. фото отклонено: {fname}")
    return main_name, accepted


def fill_profile(acc: dict, *, about_me: str = ABOUT_ME, look_for: str = LOOK_FOR,
                 dating_goals: str = DATING_GOALS, age_from: int = AGE_FROM, age_to: int = AGE_TO,
                 height: int | None = HEIGHT, height_range: tuple[int, int] | None = None,
                 weight: int = WEIGHT, education: str = EDUCATION,
                 smoking: str = SMOKING, alcohol: str = ALCOHOL, random_profile: bool = False,
                 extra_photo_count: int = 0) -> bool:
    """Заполняет анкету через REST-эндпоинты /api/dating-profile/change* и грузит фото из пулов.
    height_range=(min,max) — случайный рост в диапазоне (как в Twinby); если задан, переопределяет height.
    random_profile=True — курение/алкоголь берутся случайно из RANDOM_*_OPTIONS вместо smoking/alcohol."""
    if height_range:
        height = random.randint(*height_range)
    if random_profile:
        smoking = random.choice(RANDOM_SMOKING_OPTIONS)
        alcohol = random.choice(RANDOM_ALCOHOL_OPTIONS)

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
        ok &= post("/api/dating-profile/changeAboutMe", {"aboutMe": about_me})
        # lookFor/datingGoals — массивы (сверено с реальными запросами), не строки.
        ok &= post("/api/dating-profile/changeLookFor", {"lookFor": [look_for]})
        goals = DATING_GOALS_MAP.get(dating_goals, DATING_GOALS_MAP["serious"])
        ok &= post("/api/dating-profile/changeDatingGoals", {"datingGoals": goals})
        ok &= post("/api/dating-profile/changeLookForAgeRange",
                   {"lookForAgeRange": {"from": age_from, "to": age_to}})
        # Имена полей тела НЕ совпадают с именем в пути (сверено живыми запросами:
        # голый "height"/"weight"/"education"/"smokingAttitude"/"alcoholAttitude" даёт
        # 400 invalid_input, а "{}" — 204, т.е. сервер молча игнорирует неизвестные поля).
        ok &= post("/api/dating-profile/changeHeight", {"heightCm": height})
        ok &= post("/api/dating-profile/changeWeight", {"weightKg": weight})
        ok &= post("/api/dating-profile/changeEducation", {"educationLevel": education})
        ok &= post("/api/dating-profile/changeSmokingAttitude", {"smokingAttitudeLevel": smoking})
        ok &= post("/api/dating-profile/changeAlcoholAttitude", {"alcoholAttitudeLevel": alcohol})
        print(f"[profile] онбординг {'OK' if ok else 'частично'}")

        main_photo, extra_accepted = upload_photos(m, extra_photo_count)
        if main_photo or extra_accepted:
            print(f"[profile] фото: главное={'да' if main_photo else 'нет'}, доп.={extra_accepted}")
        return ok
    finally:
        m.close()
