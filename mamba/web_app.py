"""Веб-интерфейс для автоматизации Mamba: загрузка Telegram-сессий,
регистрация аккаунтов (по пресетам), статистика и логи лайкинга.

Отдельное Flask-приложение (не трогает app.py Twinby). Запуск:
    python web_app.py
по умолчанию слушает http://127.0.0.1:5050 (порт можно сменить переменной PORT).
"""
import asyncio
import io
import json
import os
import random
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

import autopilot_actions
import cities
import profile_actions
import proxy_pool
import register_and_verify
from mamba_actions import (
    MambaAccount, MESSAGE_TEXT, LIKE_DELAY_MIN, LIKE_DELAY_MAX,
    MSG_DELAY_MIN, MSG_DELAY_MAX, AGE_DAYS_MAX,
    ENABLE_LIKES, ENABLE_MESSAGES,
)
from profile_actions import (
    PHOTO_POOL_DIR, EXTRA_PHOTO_POOL_DIR, MIME as PHOTO_MIME,
    ABOUT_ME, LOOK_FOR, DATING_GOALS, AGE_FROM, AGE_TO, HEIGHT,
)

BASE_DIR = Path(__file__).parent
ACCOUNTS_FILE = BASE_DIR / "accounts.json"
LIKES_LOG_FILE = BASE_DIR / "likes_log.json"
SESSIONS_DIR = BASE_DIR / "tg_sessions"
SESSIONS_POOL_FILE = BASE_DIR / "tg_sessions_pool.json"
PRESETS_FILE = BASE_DIR / "presets.json"
SETTINGS_FILE = BASE_DIR / "mamba_settings.json"
PROXY_POOL_FILE = BASE_DIR / "proxy_pool.json"
SESSIONS_DIR.mkdir(exist_ok=True)
PHOTO_POOLS = {"main": PHOTO_POOL_DIR, "extra": EXTRA_PHOTO_POOL_DIR}

_load_json = autopilot_actions._load_json
_save_json = autopilot_actions._save_json

app = Flask(__name__)


# ---------- thread-aware лог: у каждой фоновой джобы (регистрация / лайкинг) -------
# свой поток, и print() в нём должен попадать только в её собственный job["log"],
# а не смешиваться с логом другой одновременно запущенной джобы.
_log_tls = threading.local()
_real_stdout = sys.stdout


class _ThreadAwareStdout:
    def write(self, s):
        job = getattr(_log_tls, "job", None)
        if job is not None:
            acc = getattr(_log_tls, "acc", "") + s
            while "\n" in acc:
                line, acc = acc.split("\n", 1)
                if line.strip():
                    job["log"].append(line)
            _log_tls.acc = acc
        _real_stdout.write(s)

    def flush(self):
        _real_stdout.flush()


sys.stdout = _ThreadAwareStdout()


def _bind_job_log(job):
    _log_tls.job = job
    _log_tls.acc = ""


# ---------------------------- пул Telegram-сессий ----------------------------------
_pool_lock = threading.Lock()


def _load_pool():
    return _load_json(SESSIONS_POOL_FILE, {})


def _save_pool(pool):
    _save_json(SESSIONS_POOL_FILE, pool)


def _session_is_alive(fname: str) -> bool:
    """Реальная проверка через Telethon: авторизована ли TG-сессия на сервере.
    Нужна отдельно от register_and_verify.send_deeplink_to_bot, потому что та
    функция узнаёт о мёртвой сессии только в момент верификации — а к тому
    моменту аккаунт Mamba уже зарегистрирован и профиль впустую потрачен."""
    session_path = str(SESSIONS_DIR / fname[:-len(".session")])
    api_id, api_hash = register_and_verify._tg_api_creds(session_path)
    proxy = proxy_pool.get_next_proxy()

    async def _check():
        client = await register_and_verify._connect_tg_client(session_path, api_id, api_hash, proxy)
        try:
            return await client.is_user_authorized()
        finally:
            await client.disconnect()

    try:
        return asyncio.run(_check())
    except Exception as e:
        print(f"[!] проверка сессии {fname} упала: {type(e).__name__}: {e}")
        return False


def _pick_free_session():
    """Берёт первую свободную сессию из пула и сразу проверяет, что она жива
    (не разлогинена/забанена Телеграмом) — мёртвые помечает dead=True и
    used=True (чтобы не трогать их снова) и переходит к следующей, не тратя
    впустую только что зарегистрированный аккаунт Mamba на заведомо мёртвую
    сессию."""
    with _pool_lock:
        pool = _load_pool()
        picked = None
        changed = False
        for fname, info in pool.items():
            if info.get("used"):
                continue
            if _session_is_alive(fname):
                info["used"] = True
                info["used_at"] = time.time()
                picked = fname
                changed = True
                break
            print(f"[!] сессия {fname} мертва (TG её разлогинил) — пропускаем")
            info["used"] = True
            info["dead"] = True
            info["used_at"] = time.time()
            changed = True
        if changed:
            _save_pool(pool)
        return picked


def _release_session(fname, profile_id=None, ok=None, requeue=False):
    """requeue=True — сессию возвращаем в пул свободных (used=False): для случая, когда
    Telegram вообще не трогали (регистрация Mamba упала раньше, напр. сбой прокси) —
    подтверждено живым тестом (2026-12-29): раньше такая сессия навсегда "сгорала"
    used=True, хотя сама она живая и ни разу не использовалась."""
    with _pool_lock:
        pool = _load_pool()
        info = pool.get(fname)
        if info is not None:
            info["used_for"] = profile_id
            info["verify_ok"] = ok
            if requeue:
                info["used"] = False
                info.pop("used_at", None)
            _save_pool(pool)


def _store_session_file(name: str, data: bytes, pool: dict, saved: list):
    """Сохранить один .session/.json (имя уже без пути — защита от zip-slip) и,
    если это .session, зарегистрировать в пуле. Общая логика для одиночной
    загрузки файлов и для распаковки .zip-архива (как sessions.zip)."""
    name = Path(name).name
    if name.endswith(".json"):
        (SESSIONS_DIR / name).write_bytes(data)
        return
    if not name.endswith(".session"):
        return
    (SESSIONS_DIR / name).write_bytes(data)
    pool.setdefault(name, {"used": False})
    saved.append(name)


@app.route("/api/sessions/upload", methods=["POST"])
def api_sessions_upload():
    files = request.files.getlist("files")
    if not files:
        return jsonify(ok=False, error="нет файлов")
    with _pool_lock:
        pool = _load_pool()
        saved = []
        for f in files:
            name = Path(f.filename).name
            if name.lower().endswith(".zip"):
                # архив вроде sessions.zip — распаковываем .session/.json прямо из него,
                # без ручной распаковки на диске перед загрузкой.
                try:
                    with zipfile.ZipFile(io.BytesIO(f.read())) as zf:
                        for info in zf.infolist():
                            if info.is_dir():
                                continue
                            _store_session_file(info.filename, zf.read(info), pool, saved)
                except zipfile.BadZipFile:
                    return jsonify(ok=False, error=f"{name}: повреждённый .zip")
                continue
            _store_session_file(name, f.read(), pool, saved)
        _save_pool(pool)
    return jsonify(ok=True, saved=saved)


@app.route("/api/sessions", methods=["GET"])
def api_sessions_list():
    pool = _load_pool()
    items = [{"name": k, **v} for k, v in pool.items()]
    items.sort(key=lambda x: x["name"])
    return jsonify(ok=True, sessions=items,
                   free=sum(1 for i in items if not i.get("used")))


# -------------------------------- пресеты -------------------------------------------
# Пресет — набор минимальных фильтров кандидата для ленты лайкинга + параметры
# самого прогона. Город отдельно в пресете не задаётся (как и просили) — лента ищет
# в том же городе, что и сам аккаунт (см. "Город для регистрации анкет" в настройках);
# у Mamba это не радиус, как в Twinby, а прямое совпадение города.
PRESET_DEFAULTS = {
    "gender": "M",          # кого лайкать: M/F
    "age_from": 18,
    "age_to": 45,
    "reg_age_days": AGE_DAYS_MAX,   # анкета зарегистрирована не раньше N дней назад (0 = выкл), как в Twinby
    "max_likes": 50,
    "broadcast_texts": [],  # рассылка мэтчам без ответа — тексты, по одному на строку, как в Twinby
}


def _load_presets():
    return _load_json(PRESETS_FILE, {})


def _save_presets(data):
    _save_json(PRESETS_FILE, data)


def _preset_with_defaults(cfg: dict) -> dict:
    out = dict(PRESET_DEFAULTS)
    out.update({k: v for k, v in (cfg or {}).items() if k in PRESET_DEFAULTS and v not in (None, "")})
    return out


@app.route("/api/presets", methods=["GET"])
def api_presets_list():
    presets = _load_presets()
    accounts = _load_json(ACCOUNTS_FILE, {})
    likes_log = _load_json(LIKES_LOG_FILE, {})
    with LIKE_JOBS_LOCK:
        running_ids = {pid for pid, j in LIKE_JOBS.items() if j.get("running")}
    counts, verified_counts, running_counts, likes_counts = {}, {}, {}, {}
    for pid, acc in accounts.items():
        p = acc.get("preset")
        if not p:
            continue
        counts[p] = counts.get(p, 0) + 1
        if acc.get("telegram_verified"):
            verified_counts[p] = verified_counts.get(p, 0) + 1
        if pid in running_ids:
            running_counts[p] = running_counts.get(p, 0) + 1
        likes_counts[p] = likes_counts.get(p, 0) + len(likes_log.get(pid, []))
    with PRESET_REG_LOCK:
        registering = {name for name, job in PRESET_REG_JOBS.items() if job.get("running")}
    with BROADCAST_JOBS_LOCK:
        broadcasting = {name for name, job in BROADCAST_JOBS.items() if job.get("running")}
    return jsonify(ok=True, presets={name: _preset_with_defaults(cfg) for name, cfg in presets.items()},
                   account_counts=counts, verified_counts=verified_counts,
                   running_counts=running_counts, likes_counts=likes_counts,
                   registering=list(registering), broadcasting=list(broadcasting))


@app.route("/api/presets/save", methods=["POST"])
def api_presets_save():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify(ok=False, error="укажи имя пресета")
    cfg = _preset_with_defaults(data.get("config") or {})
    presets = _load_presets()
    presets[name] = cfg
    _save_presets(presets)
    return jsonify(ok=True)


@app.route("/api/presets/delete", methods=["POST"])
def api_presets_delete():
    data = request.get_json(force=True) or {}
    name = (data.get("name") or "").strip()
    accounts = _load_json(ACCOUNTS_FILE, {})
    if any(acc.get("preset") == name for acc in accounts.values()):
        return jsonify(ok=False, error="у пресета есть аккаунты — сначала переназначь их")
    presets = _load_presets()
    presets.pop(name, None)
    _save_presets(presets)
    return jsonify(ok=True)


@app.route("/api/accounts/<pid>/preset", methods=["POST"])
def api_account_set_preset(pid):
    data = request.get_json(force=True) or {}
    preset = (data.get("preset") or "").strip()
    # тот же lock, что register_and_verify._save_record — иначе параллельное назначение
    # пресета двум аккаунтам подряд может затереть друг друга в accounts.json.
    with register_and_verify._lock:
        accounts = _load_json(ACCOUNTS_FILE, {})
        acc = accounts.get(pid)
        if not acc:
            return jsonify(ok=False, error="аккаунт не найден")
        acc["preset"] = preset or None
        _save_json(ACCOUNTS_FILE, accounts)
    return jsonify(ok=True)


@app.route("/api/accounts/<pid>/delete", methods=["POST"])
def api_account_delete(pid):
    with register_and_verify._lock:
        accounts = _load_json(ACCOUNTS_FILE, {})
        if pid not in accounts:
            return jsonify(ok=False, error="аккаунт не найден")
        with LIKE_JOBS_LOCK:
            job = LIKE_JOBS.get(pid)
            if job:
                job["stop_event"].set()
        del accounts[pid]
        _save_json(ACCOUNTS_FILE, accounts)
    return jsonify(ok=True)


@app.route("/api/proxies", methods=["GET"])
def api_proxies_list():
    proxies = _load_json(PROXY_POOL_FILE, [])
    return jsonify(ok=True, proxies=proxies, count=len(proxies))


@app.route("/api/proxies/add", methods=["POST"])
def api_proxies_add():
    data = request.get_json(force=True) or {}
    raw = data.get("text") or ""
    proxies = _load_json(PROXY_POOL_FILE, [])
    existing = set(proxies)
    added = 0
    for line in raw.splitlines():
        line = line.strip().strip("\"'")
        if not line or line in existing:
            continue
        proxies.append(line)
        existing.add(line)
        added += 1
    _save_json(PROXY_POOL_FILE, proxies)
    return jsonify(ok=True, added=added, count=len(proxies))


@app.route("/api/proxies/clear", methods=["POST"])
def api_proxies_clear():
    _save_json(PROXY_POOL_FILE, [])
    return jsonify(ok=True)


# -------------------------------- пулы фото ------------------------------------------
def _list_pool(pool_dir: Path) -> list[str]:
    return sorted(p.name for p in pool_dir.iterdir() if p.is_file() and p.suffix.lower() in PHOTO_MIME)


@app.route("/api/photos/<pool>", methods=["GET"])
def api_photos_list(pool):
    pool_dir = PHOTO_POOLS.get(pool)
    if pool_dir is None:
        return jsonify(ok=False, error="неизвестный пул")
    return jsonify(ok=True, files=_list_pool(pool_dir))


@app.route("/api/photos/<pool>/upload", methods=["POST"])
def api_photos_upload(pool):
    pool_dir = PHOTO_POOLS.get(pool)
    if pool_dir is None:
        return jsonify(ok=False, error="неизвестный пул")
    files = request.files.getlist("files")
    added, skipped = 0, 0
    for f in files:
        if not f or not f.filename:
            continue
        suffix = Path(f.filename).suffix.lower()
        if suffix not in PHOTO_MIME:
            skipped += 1
            continue
        dest = pool_dir / Path(f.filename).name
        if dest.exists():
            dest = pool_dir / f"{uuid.uuid4().hex[:8]}_{Path(f.filename).name}"
        f.save(dest)
        added += 1
    return jsonify(ok=True, added=added, skipped=skipped, files=_list_pool(pool_dir))


@app.route("/api/photos/<pool>/delete", methods=["POST"])
def api_photos_delete(pool):
    pool_dir = PHOTO_POOLS.get(pool)
    if pool_dir is None:
        return jsonify(ok=False, error="неизвестный пул")
    data = request.get_json(force=True) or {}
    name = Path(data.get("name") or "").name
    dest = pool_dir / name
    if dest.exists():
        dest.unlink()
        return jsonify(ok=True)
    return jsonify(ok=False, error="не найдено")


@app.route("/photo-pool-file/<pool>/<path:filename>", methods=["GET"])
def photo_pool_file(pool, filename):
    pool_dir = PHOTO_POOLS.get(pool)
    if pool_dir is None:
        return "не найдено", 404
    return send_from_directory(pool_dir, Path(filename).name)


@app.route("/api/geo/detect", methods=["GET"])
def api_geo_detect():
    """Подсматривает текущую гео (по прокси) любого верифицированного аккаунта —
    чтобы заполнить поле "город" пресета реальным значением, не зная кодов руками."""
    accounts = _load_json(ACCOUNTS_FILE, {})
    for acc in accounts.values():
        if acc.get("auth_secret") and acc.get("telegram_verified"):
            m = MambaAccount(acc)
            try:
                loc = m.get_location_current()
                if loc.get("location"):
                    return jsonify(ok=True, location=loc["location"], city=loc.get("cityName"))
            except Exception as e:
                return jsonify(ok=False, error=str(e))
            finally:
                m.close()
    return jsonify(ok=False, error="нет верифицированного аккаунта, чтобы определить гео")


# -------------------------------- настройки -----------------------------------------
SETTINGS_DEFAULTS = {
    "message_texts": [MESSAGE_TEXT],  # несколько шаблонов — при матче уйдёт случайный, {name} подставится
    "like_delay_min": LIKE_DELAY_MIN,
    "like_delay_max": LIKE_DELAY_MAX,
    "msg_delay_min": MSG_DELAY_MIN,
    "msg_delay_max": MSG_DELAY_MAX,
    "enable_likes": ENABLE_LIKES,
    "enable_messages": ENABLE_MESSAGES,
    # Профиль/онбординг новых анкет (как в Twinby: случайный профиль на каждую анкету)
    "register_location": "",     # город регистрации; пусто = авто по гео прокси
    "cities": [],                 # выбранные города (1 в 1 с Twinby): координаты анкеты
                                   # при регистрации берутся отсюда по кругу, а не по IP
                                   # прокси — город в Mamba определяется строго по coords
    "register_min_age": 20,
    "register_max_age": 30,
    "about_me": ABOUT_ME,
    "look_for": LOOK_FOR,         # кого ищет: M / F / All
    "dating_goals": DATING_GOALS,
    "search_age_from": AGE_FROM,  # возрастной диапазон "кого ищет" в самой анкете
    "search_age_to": AGE_TO,
    "height_min": HEIGHT,
    "height_max": HEIGHT,
    "random_profile": False,      # случайные курение/алкоголь (см. profile_actions.py)
    "extra_photo_count": 0,
}


def _load_settings():
    out = dict(SETTINGS_DEFAULTS)
    raw = _load_json(SETTINGS_FILE, {})
    out.update({k: v for k, v in raw.items() if k in SETTINGS_DEFAULTS})
    if "message_texts" not in raw and raw.get("message_text"):
        out["message_texts"] = [raw["message_text"]]  # миграция со старого формата (1 текст)
    return out


@app.route("/api/settings", methods=["GET"])
def api_settings_get():
    return jsonify(ok=True, settings=_load_settings())


@app.route("/api/cities", methods=["GET"])
def api_cities():
    return jsonify(ok=True, cities=cities.get_cities_json())


_CITY_RR_LOCK = threading.Lock()
_city_rr_index = 0


def _next_city(selected: list[str]) -> str | None:
    """Город по кругу из выбранных в настройках — чтобы N регистраций подряд
    распределились по всем N выбранным городам (как и просили), а не рандомом."""
    global _city_rr_index
    if not selected:
        return None
    with _CITY_RR_LOCK:
        city = selected[_city_rr_index % len(selected)]
        _city_rr_index += 1
    return city


@app.route("/api/settings", methods=["POST"])
def api_settings_save():
    data = request.get_json(force=True) or {}
    cfg = _load_settings()
    cfg.update({k: v for k, v in data.items() if k in SETTINGS_DEFAULTS})
    _save_json(SETTINGS_FILE, cfg)
    return jsonify(ok=True)


# ------------------------------- регистрация ----------------------------------------
REG_JOB = {"running": False, "log": [], "id": "", "preset": ""}
REG_LOCK = threading.Lock()


def _register_one_account(preset_name: str) -> bool | None:
    """Регистрация + Telegram-верификация + заполнение анкеты ОДНОГО аккаунта.
    Профиль всегда берётся из общих настроек (вкладка «Настройки») — как и просили,
    "рега анкет из пресета должна быть по настройкам в настройках". Возвращает True/False
    (верифицирован или нет), либо None, если свободных TG-сессий не осталось вовсе."""
    session_name = None
    registered = False
    try:
        settings = _load_settings()
        session_name = _pick_free_session()
        if not session_name:
            print("[!] Нет свободных Telegram-сессий — загрузите .session файл")
            return None
        session_path = str(SESSIONS_DIR / session_name[:-len(".session")])

        record, deeplink = register_and_verify.register_only(
            use_proxy=True, location=settings["register_location"],
            min_age=settings["register_min_age"], max_age=settings["register_max_age"])
        registered = True
        print(f"[+] Зарегистрирован {record['profile_id']} ({record.get('name')})")
        if preset_name:
            record["preset"] = preset_name
            print(f"[+] Привязан к пресету «{preset_name}»")
        register_and_verify._save_record(record)

        if not deeplink:
            print("[!] deeplink не получен — регистрация прошла, но без верификации")
            return False

        ok = asyncio.run(register_and_verify.send_deeplink_to_bot(
            deeplink, tg_session=session_path, proxy=record.get("proxy")))
        record["telegram_verified"] = bool(ok)
        register_and_verify._save_record(record)
        print(f"[{'+' if ok else '!'}] Telegram verified: {ok}")
        _release_session(session_name, record["profile_id"], ok)

        if ok:
            # Координаты ставятся только ПОСЛЕ Telegram-верификации — до неё сервер
            # отвечает 403 {"code":"real_status"} (не даёт заявлять гео неподтверждённой
            # анкете), сверено живым тестом.
            city = _next_city(settings["cities"])
            if city:
                point_name, lat, lon = random.choice(cities.get_city_points(city))
                m = MambaAccount(record)
                try:
                    coords_ok = m.set_coords(lat, lon)
                finally:
                    m.close()
                print(f"[{'+' if coords_ok else '!'}] Город «{city}» ({point_name}): coords {'OK' if coords_ok else 'не удались'}")
                if coords_ok:
                    # Запоминаем, в какой город реально поставили GPS-координаты —
                    # иначе при лайкинге гео берётся заново по IP прокси, который может
                    # не совпасть с этим городом (прокси и анкета — разные источники гео).
                    record["city"] = city
                    register_and_verify._save_record(record)

            height_range = (settings["height_min"], settings["height_max"])
            profile_actions.fill_profile(
                record, about_me=settings["about_me"], look_for=settings["look_for"],
                dating_goals=settings["dating_goals"], age_from=settings["search_age_from"],
                age_to=settings["search_age_to"], height_range=height_range,
                random_profile=settings["random_profile"],
                extra_photo_count=settings["extra_photo_count"],
            )
        return ok
    except Exception as e:
        print(f"[!] Ошибка регистрации: {e}")
        if session_name:
            _release_session(session_name, None, False, requeue=not registered)
        return False


def _run_registration(preset_name):
    job = REG_JOB
    _bind_job_log(job)
    try:
        _register_one_account(preset_name)
    finally:
        with REG_LOCK:
            job["running"] = False


@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json(silent=True) or {}
    preset_name = (data.get("preset") or "").strip()
    with REG_LOCK:
        if REG_JOB["running"]:
            return jsonify(ok=False, error="регистрация уже идёт")
        REG_JOB["running"] = True
        REG_JOB["log"] = []
        REG_JOB["id"] = uuid.uuid4().hex
        REG_JOB["preset"] = preset_name
    threading.Thread(target=_run_registration, args=(preset_name,), daemon=True).start()
    return jsonify(ok=True, job_id=REG_JOB["id"])


@app.route("/api/register/status", methods=["GET"])
def api_register_status():
    with REG_LOCK:
        return jsonify(ok=True, running=REG_JOB["running"], log=list(REG_JOB["log"]), job_id=REG_JOB["id"])


# ---------------------- массовая регистрация анкет ИЗ пресета -------------------------
PRESET_REG_JOBS = {}   # имя пресета -> {running, log, id}
PRESET_REG_LOCK = threading.Lock()


def _run_preset_registration(name: str, count: int, delay_minutes: float = 0):
    """delay_minutes — пауза МЕЖДУ регистрациями анкет одного пресета (не перед первой).
    Нужна, чтобы не плодить N анкет подряд за секунды с одного пула прокси/городов —
    по ощущениям юзера именно так Mamba чаще палит и банит свежие анкеты."""
    job = PRESET_REG_JOBS[name]
    _bind_job_log(job)
    done = 0
    for i in range(count):
        if i > 0 and delay_minutes > 0:
            print(f"[~] пауза {delay_minutes} мин. перед следующей анкетой...")
            time.sleep(delay_minutes * 60)
        print(f"--- анкета {i + 1}/{count} для пресета «{name}» ---")
        result = _register_one_account(name)
        if result is None:
            print("[!] свободные TG-сессии закончились — останавливаюсь")
            break
        done += 1
    print(f"[=] готово: {done}/{count}")
    with PRESET_REG_LOCK:
        job["running"] = False


@app.route("/api/presets/<name>/register", methods=["POST"])
def api_preset_register(name):
    data = request.get_json(silent=True) or {}
    count = max(1, min(int(data.get("count") or 1), 20))
    delay_minutes = max(0, min(float(data.get("delay_minutes") or 0), 1440))
    with PRESET_REG_LOCK:
        job = PRESET_REG_JOBS.get(name)
        if job and job.get("running"):
            return jsonify(ok=False, error="регистрация для этого пресета уже идёт")
        job = {"running": True, "log": [], "id": uuid.uuid4().hex}
        PRESET_REG_JOBS[name] = job
    threading.Thread(target=_run_preset_registration, args=(name, count, delay_minutes), daemon=True).start()
    return jsonify(ok=True, job_id=job["id"])


@app.route("/api/presets/<name>/register/status", methods=["GET"])
def api_preset_register_status(name):
    with PRESET_REG_LOCK:
        job = PRESET_REG_JOBS.get(name)
        if not job:
            return jsonify(ok=True, running=False, log=[])
        return jsonify(ok=True, running=job["running"], log=list(job["log"][-400:]), job_id=job["id"])


# -------------------------------- лайкинг ---------------------------------------------
LIKE_JOBS = {}
LIKE_JOBS_LOCK = threading.Lock()


def _run_like_job(job, acc, cfg, settings):
    _bind_job_log(job)
    try:
        autopilot_actions.run_account(
            acc, max_likes=cfg["max_likes"], age_from=cfg["age_from"], age_to=cfg["age_to"],
            gender=cfg["gender"], stop_event=job["stop_event"],
            reg_age_days=cfg["reg_age_days"],
            message_texts=settings["message_texts"],
            like_delay=(settings["like_delay_min"], settings["like_delay_max"]),
            msg_delay=(settings["msg_delay_min"], settings["msg_delay_max"]),
            enable_likes=settings["enable_likes"], enable_messages=settings["enable_messages"],
        )
    except Exception as e:
        print(f"[!] Ошибка: {e}")
    finally:
        with LIKE_JOBS_LOCK:
            job["running"] = False


@app.route("/api/like/start", methods=["POST"])
def api_like_start():
    data = request.get_json(force=True) or {}
    pid = str(data.get("profile_id") or "")
    accounts = _load_json(ACCOUNTS_FILE, {})
    acc = accounts.get(pid)
    if not acc:
        return jsonify(ok=False, error="аккаунт не найден")
    if not acc.get("telegram_verified"):
        return jsonify(ok=False, error="аккаунт не верифицирован через Telegram")
    presets = _load_presets()
    cfg = _preset_with_defaults(presets.get(acc.get("preset") or ""))
    settings = _load_settings()
    with LIKE_JOBS_LOCK:
        existing = LIKE_JOBS.get(pid)
        if existing and existing.get("running"):
            return jsonify(ok=False, error="этот аккаунт уже лайкает")
        job = {"id": uuid.uuid4().hex, "running": True, "log": [], "stop_event": threading.Event()}
        LIKE_JOBS[pid] = job
    th = threading.Thread(target=_run_like_job, args=(job, acc, cfg, settings), daemon=True)
    th.start()
    return jsonify(ok=True, job_id=job["id"])


@app.route("/api/like/stop", methods=["POST"])
def api_like_stop():
    data = request.get_json(force=True) or {}
    pid = str(data.get("profile_id") or "")
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS.get(pid)
        if job:
            job["stop_event"].set()
    return jsonify(ok=True)


@app.route("/api/like/status", methods=["GET"])
def api_like_status():
    pid = str(request.args.get("profile_id") or "")
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS.get(pid)
        if not job:
            return jsonify(ok=True, running=False, log=[])
        return jsonify(ok=True, running=job["running"], log=list(job["log"][-400:]), job_id=job["id"])


# ---------------------- лайкинг ВСЕМИ анкетами пресета сразу (1 кнопка) ----------------
@app.route("/api/presets/<name>/like/start", methods=["POST"])
def api_preset_like_start(name):
    presets = _load_presets()
    if name not in presets:
        return jsonify(ok=False, error="пресет не найден")
    cfg = _preset_with_defaults(presets.get(name))
    settings = _load_settings()
    accounts = _load_json(ACCOUNTS_FILE, {})
    started, skipped = 0, 0
    for pid, acc in accounts.items():
        if not acc.get("auth_secret") or acc.get("preset") != name:
            continue
        if not acc.get("telegram_verified"):
            skipped += 1
            continue
        with LIKE_JOBS_LOCK:
            existing = LIKE_JOBS.get(pid)
            if existing and existing.get("running"):
                skipped += 1
                continue
            job = {"id": uuid.uuid4().hex, "running": True, "log": [], "stop_event": threading.Event()}
            LIKE_JOBS[pid] = job
        threading.Thread(target=_run_like_job, args=(job, acc, cfg, settings), daemon=True).start()
        started += 1
    if started == 0 and skipped == 0:
        return jsonify(ok=False, error="у пресета нет анкет — зарегистрируй выше")
    return jsonify(ok=True, started=started, skipped=skipped)


@app.route("/api/presets/<name>/like/log", methods=["GET"])
def api_preset_like_log(name):
    """Сводный лог лайкинга по всем анкетам пресета сразу (у каждого аккаунта свой
    LIKE_JOBS[pid], поштучно их видно только через /api/like/status?profile_id=.. —
    здесь просто собираем все в одну ленту с подписью, чья анкета)."""
    accounts = _load_json(ACCOUNTS_FILE, {})
    members = [(pid, acc) for pid, acc in accounts.items() if acc.get("preset") == name]
    any_running = False
    chunks = []
    with LIKE_JOBS_LOCK:
        for pid, acc in members:
            job = LIKE_JOBS.get(pid)
            if not job:
                continue
            label = f"{acc.get('name') or acc.get('first_name') or pid} (#{pid})"
            if job.get("running"):
                any_running = True
                label += " [активна]"
            lines = list(job["log"][-200:])
            if lines:
                chunks.append(f"— {label} —\n" + "\n".join(lines))
    return jsonify(ok=True, running=any_running, text="\n\n".join(chunks))


@app.route("/api/presets/<name>/like/stop", methods=["POST"])
def api_preset_like_stop(name):
    accounts = _load_json(ACCOUNTS_FILE, {})
    stopped = 0
    with LIKE_JOBS_LOCK:
        for pid, acc in accounts.items():
            if acc.get("preset") != name:
                continue
            job = LIKE_JOBS.get(pid)
            if job and job.get("running"):
                job["stop_event"].set()
                stopped += 1
    return jsonify(ok=True, stopped=stopped)


# ------------------- рассылка мэтчам без ответа (1 в 1 как в Twinby) -------------------
BROADCAST_JOBS = {}
BROADCAST_JOBS_LOCK = threading.Lock()


def _run_broadcast_job(job, name, texts):
    _bind_job_log(job)
    try:
        accounts = _load_json(ACCOUNTS_FILE, {})
        autopilot_actions.run_broadcast_for_preset(accounts, name, texts, stop_event=job["stop_event"])
    except Exception as e:
        print(f"[!] Ошибка рассылки: {e}")
    finally:
        with BROADCAST_JOBS_LOCK:
            job["running"] = False


@app.route("/api/presets/<name>/broadcast/start", methods=["POST"])
def api_preset_broadcast_start(name):
    presets = _load_presets()
    if name not in presets:
        return jsonify(ok=False, error="пресет не найден")
    cfg = _preset_with_defaults(presets.get(name))
    texts = [t for t in (cfg.get("broadcast_texts") or []) if t.strip()]
    if not texts:
        return jsonify(ok=False, error="сначала впиши тексты рассылки в фильтре пресета")
    with BROADCAST_JOBS_LOCK:
        existing = BROADCAST_JOBS.get(name)
        if existing and existing.get("running"):
            return jsonify(ok=False, error="рассылка для этого пресета уже идёт")
        job = {"id": uuid.uuid4().hex, "running": True, "log": [], "stop_event": threading.Event()}
        BROADCAST_JOBS[name] = job
    threading.Thread(target=_run_broadcast_job, args=(job, name, texts), daemon=True).start()
    return jsonify(ok=True, job_id=job["id"])


@app.route("/api/presets/<name>/broadcast/stop", methods=["POST"])
def api_preset_broadcast_stop(name):
    with BROADCAST_JOBS_LOCK:
        job = BROADCAST_JOBS.get(name)
        if job:
            job["stop_event"].set()
    return jsonify(ok=True)


@app.route("/api/presets/<name>/broadcast/status", methods=["GET"])
def api_preset_broadcast_status(name):
    with BROADCAST_JOBS_LOCK:
        job = BROADCAST_JOBS.get(name)
        if not job:
            return jsonify(ok=True, running=False, log=[])
        return jsonify(ok=True, running=job["running"], log=list(job["log"][-400:]), job_id=job["id"])


# -------------------------------- аккаунты + статистика --------------------------------
@app.route("/api/accounts", methods=["GET"])
def api_accounts():
    accounts = _load_json(ACCOUNTS_FILE, {})
    likes_log = _load_json(LIKES_LOG_FILE, {})
    out = []
    with LIKE_JOBS_LOCK:
        running_ids = {pid for pid, j in LIKE_JOBS.items() if j.get("running")}
    for pid, acc in accounts.items():
        if not acc.get("auth_secret"):
            continue  # заглушка (например from_session) — не настоящий Mamba-аккаунт
        out.append({
            "profile_id": pid,
            "name": acc.get("name"),
            "login": acc.get("login"),
            "preset": acc.get("preset") or "",
            "telegram_verified": bool(acc.get("telegram_verified")),
            "banned": bool(acc.get("banned")),
            "registered_at": acc.get("registered_at"),
            "likes": len(likes_log.get(pid, [])),
            "running": pid in running_ids,
        })
    out.sort(key=lambda a: a.get("registered_at") or "", reverse=True)
    return jsonify(ok=True, accounts=out, total_accounts=len(out),
                   verified_count=sum(1 for a in out if a["telegram_verified"]),
                   total_likes=sum(a["likes"] for a in out))


@app.route("/api/accounts/<pid>/location", methods=["GET"])
def api_account_location(pid):
    accounts = _load_json(ACCOUNTS_FILE, {})
    acc = accounts.get(pid)
    if not acc:
        return jsonify(ok=False, error="аккаунт не найден")
    m = MambaAccount(acc)
    try:
        loc = m.get_location_current()
        limits = m.get_limits()
        return jsonify(ok=True, location=loc, limits=limits)
    except Exception as e:
        return jsonify(ok=False, error=str(e))
    finally:
        m.close()


@app.route("/", methods=["GET"])
def index():
    return app.send_static_file("panel.html")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5050)), debug=False, threaded=True)
