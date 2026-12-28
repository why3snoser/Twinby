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

from flask import Flask, jsonify, render_template_string, request, send_from_directory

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


def _pick_free_session():
    with _pool_lock:
        pool = _load_pool()
        for fname, info in pool.items():
            if not info.get("used"):
                info["used"] = True
                info["used_at"] = time.time()
                _save_pool(pool)
                return fname
        return None


def _release_session(fname, profile_id=None, ok=None):
    with _pool_lock:
        pool = _load_pool()
        info = pool.get(fname)
        if info is not None:
            info["used_for"] = profile_id
            info["verify_ok"] = ok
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
    return jsonify(ok=True, presets={name: _preset_with_defaults(cfg) for name, cfg in presets.items()},
                   account_counts=counts, verified_counts=verified_counts,
                   running_counts=running_counts, likes_counts=likes_counts,
                   registering=list(registering))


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
        print(f"[+] Зарегистрирован {record['profile_id']} ({record.get('name')})")
        if preset_name:
            record["preset"] = preset_name
            print(f"[+] Привязан к пресету «{preset_name}»")
        register_and_verify._save_record(record)

        if not deeplink:
            print("[!] deeplink не получен — регистрация прошла, но без верификации")
            return False

        ok = asyncio.run(register_and_verify.send_deeplink_to_bot(deeplink, tg_session=session_path))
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
            _release_session(session_name, None, False)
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


def _run_preset_registration(name: str, count: int):
    job = PRESET_REG_JOBS[name]
    _bind_job_log(job)
    done = 0
    for i in range(count):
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
    with PRESET_REG_LOCK:
        job = PRESET_REG_JOBS.get(name)
        if job and job.get("running"):
            return jsonify(ok=False, error="регистрация для этого пресета уже идёт")
        job = {"running": True, "log": [], "id": uuid.uuid4().hex}
        PRESET_REG_JOBS[name] = job
    threading.Thread(target=_run_preset_registration, args=(name, count), daemon=True).start()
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


# ------------------------------------- страница -----------------------------------------
# Оформление 1:1 позаимствовано у панели Twinby (app.py: PAGE_LAYOUT) — тот же
# twinby-theme.css (шрифты Onest/Unbounded, переменные --site-*), та же структура
# шапки/вкладок/карточек/кнопок. Сами же данные и JS-логика — свои, Mamba-шные:
# никаких VK-токенов/траффик-пресетов и прочего, чего у Mamba нет.
PAGE = """
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#05060a">
<title>Mamba — панель</title>
<link rel="stylesheet" href="/static/twinby-theme.css">
<script>
try {
  if (localStorage.getItem('mamba-theme') === 'light') {
    document.documentElement.dataset.theme = 'light';
    document.querySelector('meta[name="theme-color"]').content = '#f5efe2';
  }
} catch {}
</script>
<style>
:root {
  color-scheme: dark;
  --toolbar: rgba(5, 6, 10, .86);
  --toolbar-fade: rgba(5, 6, 10, .2);
  --dock: #0c0c10;
  --dock-glass: rgba(8, 9, 14, .95);
  --surface: rgba(12, 12, 16, .84);
  --field: #101014;
  --hover: #242328;
  --ink: var(--site-cream);
  --muted: var(--site-muted);
  --quiet: #a9a296;
  --line: var(--site-line);
  --rim: var(--site-rim);
  --active: rgba(245, 239, 226, .12);
  --button-fill: var(--site-cream);
  --button-ink: var(--site-ink);
  --danger: #ffacac;
  --warn: #eccd8d;
  --success: #a6ceba;
  font-family: var(--site-text);
}
:root[data-theme="light"] {
  color-scheme: light;
  --toolbar: rgba(245, 239, 226, .96);
  --toolbar-fade: rgba(245, 239, 226, .9);
  --dock: #f5efe2;
  --dock-glass: rgba(245, 239, 226, .96);
  --surface: #fffcf6;
  --field: #f8f3e9;
  --hover: #ede6d8;
  --ink: var(--site-ink);
  --muted: #4c473e;
  --quiet: #5e574c;
  --line: rgba(18, 18, 16, .16);
  --rim: rgba(18, 18, 16, .28);
  --active: rgba(18, 18, 16, .08);
  --button-fill: var(--site-ink);
  --button-ink: var(--site-cream);
  --danger: #a02d35;
  --warn: #785816;
  --success: #306445;
}
* { box-sizing: border-box; }
html { min-height: 100%; background: var(--site-night); }
body { margin: 0; min-height: 100vh; color: var(--ink); font-size: 15px; font-weight: 500; line-height: 1.5; -webkit-font-smoothing: antialiased; }
button, input, select, textarea { font: inherit; }
button, select, input[type="checkbox"] { cursor: pointer; }
.skip-link { position: fixed; top: 8px; left: 12px; z-index: 60; padding: 8px 14px; border-radius: 12px; background: var(--surface); transform: translateY(-160%); }
.skip-link:focus { transform: none; }
.site-backdrop { position: fixed; inset: 0; z-index: -1; overflow: hidden; pointer-events: none;
  background: radial-gradient(120% 60% at 50% 62%, #241a36 0%, #120f1f 38%, transparent 70%), linear-gradient(#030408 0%, #0b0a14 55%, var(--site-night) 100%); }
:root[data-theme="light"] .site-backdrop { background: var(--site-cream); }
.app-shell { display: flex; flex-direction: column; min-height: 100vh; }
.app-sidebar { position: sticky; top: 0; z-index: 30; border-bottom: 1px solid var(--line); background: var(--toolbar); }
.sidebar-inner { display: grid; grid-template-columns: minmax(0,1fr) auto minmax(0,1fr); gap: 14px; align-items: center; min-height: 76px; padding: 0 clamp(16px,3vw,44px); }
.brand { display: flex; align-items: center; gap: 10px; color: var(--ink); white-space: nowrap; font-family: var(--site-display); font-size: 14px; font-weight: 800; letter-spacing: -.035em; }
.brand-mark { display: grid; flex: 0 0 auto; place-items: center; width: 36px; height: 36px; border: 1px solid var(--rim); border-radius: 50%; font-size: 15px; font-weight: 900; }
.tabs { display: flex; align-items: center; gap: clamp(5px,1.1vw,16px); }
.tabs a { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 44px; padding: 8px 15px; border: 1px solid transparent; border-radius: 999px; background: transparent; color: var(--muted); font-size: 13px; font-weight: 650; text-decoration: none; letter-spacing: .09em; text-transform: uppercase; transition: background .25s, color .25s; cursor: pointer; }
.tabs a[aria-current="page"] { background: var(--button-fill); color: var(--button-ink); }
.theme-toggle { justify-self: end; display: flex; align-items: center; gap: 8px; min-height: 44px; padding: 8px 15px; border: 1px solid var(--rim); border-radius: 999px; background: transparent; color: var(--muted); font-size: 13px; font-weight: 650; white-space: nowrap; }
.nav-icon, .theme-icon { position: relative; display: inline-block; flex: 0 0 20px; width: 20px; height: 20px; }
.nav-icon::before, .nav-icon::after { content: ""; position: absolute; box-sizing: border-box; }
.icon-accounts::before { top: 1px; left: 6px; width: 8px; height: 8px; border: 1.7px solid currentColor; border-radius: 50%; }
.icon-accounts::after { bottom: 1px; left: 2px; width: 16px; height: 8px; border: 1.7px solid currentColor; border-radius: 8px 8px 3px 3px; }
.icon-settings { background: linear-gradient(currentColor,currentColor) center 5px/17px 1.6px no-repeat, linear-gradient(currentColor,currentColor) center 14px/17px 1.6px no-repeat; }
.icon-settings::before, .icon-settings::after { width: 3.5px; height: 7px; border-radius: 2px; background: currentColor; }
.icon-settings::before { top: 2.5px; left: 5px; }
.icon-settings::after { top: 11.5px; right: 5px; }
.icon-presets::before { top: 2px; left: 2px; width: 6.5px; height: 6.5px; border-radius: 1.8px; background: currentColor; box-shadow: 9px 0, 0 9px, 9px 9px; }
.theme-icon::before { content: ""; position: absolute; inset: 2px; border: 1.6px solid currentColor; border-radius: 50%; background: linear-gradient(90deg, currentColor 50%, transparent 50%); }
.app-content { flex: 1; display: flex; flex-direction: column; min-width: 0; padding: 0 clamp(16px,3vw,44px) 60px; }
.page-inner { flex: 1; display: flex; flex-direction: column; width: 100%; max-width: 1400px; margin-inline: auto; }
.page-heading { display: grid; place-items: center start; min-height: clamp(70px,10svh,110px); padding: clamp(12px,2vh,20px) 0; }
.page-heading h1 { margin: 0; font-size: clamp(26px,2.6vw,38px); font-family: var(--site-display); font-weight: 900; letter-spacing: -.045em; color: var(--ink); }
.page-body { flex: 1; border-top: 1px solid var(--line); padding-top: 18px; }
.view[hidden] { display: none; }
h2, h3 { margin: 24px 0 10px; font-weight: 800; letter-spacing: -.03em; color: var(--ink); }
h3 { font-size: 19px; }
p { margin: 10px 0; }
.hint { color: var(--muted); font-size: 13px; line-height: 1.55; }
.hint.first { max-width: 78ch; margin: 0 0 22px; font-size: 14px; }
fieldset, .form-panel, .acct-card { min-width: 0; border: 1px solid var(--line); border-radius: var(--site-radius); background: var(--surface); }
fieldset { margin: 20px 0; padding: 12px 22px 22px; }
legend { max-width: 100%; padding: 0 6px; font-size: 16px; font-weight: 800; letter-spacing: -.02em; color: var(--ink); }
.form-panel { display: grid; grid-template-columns: minmax(0,1fr) minmax(95px,170px) auto; align-items: end; gap: 14px; padding: 20px; }
.form-panel.wide { grid-template-columns: repeat(auto-fit, minmax(140px,1fr)) auto; }
label.l { display: block; margin-top: 15px; color: var(--muted); font-size: 13px; font-weight: 550; }
input[type="text"], input[type="number"], input[type="file"], select, textarea {
  display: block; width: 100%; min-width: 0; min-height: 44px; margin-top: 6px; padding: 10px 12px;
  border: 1px solid var(--line); border-radius: 11px; background: var(--field); color: var(--ink); font-size: 15px; line-height: 1.4;
}
textarea { min-height: 76px; resize: vertical; }
input::placeholder, textarea::placeholder { color: var(--quiet); opacity: 1; }
input[type="file"] { padding: 6px; color: var(--muted); }
input[type="checkbox"] { accent-color: var(--ink); width: 18px; height: 18px; }
button.go { display: inline-flex; justify-content: center; align-items: center; min-height: 44px; padding: 8px 16px; margin-top: 14px;
  border: 1px solid var(--line); border-radius: 999px; background: var(--button-fill); color: var(--button-ink); font-size: 14px; font-weight: 650; cursor: pointer; transition: filter .2s, translate .2s; }
button.go.alt { background: var(--field); color: var(--ink); }
button.go.danger { background: var(--field); color: var(--danger); }
button.go.small { min-height: 36px; margin-top: 0; padding: 7px 12px; font-size: 13px; }
button.go:disabled { opacity: .5; cursor: default; }
button.go:not(:disabled):hover { filter: brightness(1.08); }
.row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-top: 8px; }
.row.end { align-items: end; }
.copy-btn { display: inline-flex; justify-content: center; align-items: center; min-height: 36px; padding: 7px 12px;
  border: 1px solid var(--line); border-radius: 999px; background: var(--field); color: var(--ink); font-size: 13px; font-weight: 650; cursor: pointer; }
.copy-btn:hover { background-color: var(--hover); }
.chips { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 8px; }
.chip { position: relative; max-width: 100%; cursor: pointer; }
.chip input { position: absolute; width: 1px; height: 1px; margin: 0; opacity: 0; }
.chip span { display: inline-block; padding: 6px 12px; border: 1px solid var(--line); border-radius: 99px; background: var(--field); color: var(--muted); font-size: 13px; overflow-wrap: anywhere; }
.chip input:checked + span { background: var(--ink); color: var(--button-ink); }
.chip input:focus-visible + span { outline: 2px solid var(--ink); outline-offset: 2px; }
.grid-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px,1fr)); gap: 12px; margin-bottom: 10px; }
.stat-tile { border: 1px solid var(--line); border-radius: var(--site-radius); background: var(--surface); padding: 14px 16px; }
.stat-tile .n { font-size: 24px; font-weight: 800; color: var(--ink); }
.stat-tile .l { color: var(--muted); font-size: 12px; margin-top: 2px; }
.acct-card { display: flex; align-items: center; justify-content: space-between; gap: 14px; flex-wrap: wrap; margin: 9px 0; padding: 16px 18px; }
.acct-card > .info { min-width: 0; flex: 1 1 220px; }
.account-title { font-weight: 650; color: var(--ink); }
.account-number { color: var(--muted); font-variant-numeric: tabular-nums; margin-left: 6px; }
.account-summary, .account-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; }
.account-summary { margin-top: 8px; color: var(--muted); font-size: 13px; }
.account-status { display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px; border: 1px solid var(--line); border-radius: 99px; background: var(--field); }
.account-status::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.account-status[data-state="ok"] { color: var(--success); }
.account-status[data-state="no"] { color: var(--muted); }
.account-status[data-state="run"] { color: var(--warn); }
select.preset-select { min-width: 160px; }
pre { max-height: 300px; padding: 14px; overflow: auto; border: 1px solid var(--line); border-radius: 12px; background: var(--field); color: var(--ink); font: 13px/1.5 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 10px; }
.drop { border: 1px dashed var(--line); border-radius: var(--site-radius); padding: 16px; text-align: center; color: var(--muted); cursor: pointer; font-size: 13px; transition: border-color .2s, color .2s; }
.drop.over { border-color: var(--ink); color: var(--ink); }
.photo-thumb { position: relative; }
.photo-thumb img { width: 84px; height: 84px; object-fit: cover; border-radius: 8px; border: 1px solid var(--line); }
.photo-thumb button { position: absolute; top: -6px; right: -6px; width: 20px; height: 20px; padding: 0; border-radius: 50%; font-size: 11px; line-height: 1; }
.preset-card { margin: 16px 0; }
.preset-card .pc-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }
.preset-card .pc-name { font-size: 17px; font-weight: 800; color: var(--ink); }
.preset-stats { display: flex; flex-wrap: wrap; gap: 14px; margin: 4px 0 2px; font-size: 12px; color: var(--muted); }
.preset-stats b { color: var(--ink); }
@media (max-width: 760px) {
  .sidebar-inner { grid-template-columns: minmax(0,1fr) auto; min-height: 62px; }
  .brand { font-size: 13px; }
  .theme-toggle .theme-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .tabs { position: fixed; z-index: 20; right: 12px; bottom: 10px; left: 12px; display: grid; grid-template-columns: repeat(3,minmax(0,1fr)); gap: 2px; max-width: 396px; margin: 0 auto; padding: 5px; border: 1px solid var(--rim); border-radius: 999px; background: var(--dock); box-shadow: 0 8px 30px rgba(0,0,0,.5); }
  .tabs a { flex-direction: column; justify-content: center; gap: 4px; min-height: 49px; padding: 4px; font-size: 11px; letter-spacing: 0; text-transform: none; }
  .form-panel { grid-template-columns: minmax(0,1fr); }
}
</style>
</head>
<body>
<div class="site-backdrop" aria-hidden="true"></div>
<a class="skip-link" href="#content">К содержимому</a>
<div class="app-shell">
  <header class="app-sidebar">
    <div class="sidebar-inner">
      <div class="brand"><span class="brand-mark" aria-hidden="true">M</span><span class="brand-name">Mamba <span>Tool</span></span></div>
      <nav class="tabs" aria-label="Основная навигация">
        <a href="#" data-view="accounts" aria-current="page"><span class="nav-icon icon-accounts" aria-hidden="true"></span><span>Аккаунты</span></a>
        <a href="#" data-view="presets"><span class="nav-icon icon-presets" aria-hidden="true"></span><span>Пресеты</span></a>
        <a href="#" data-view="settings"><span class="nav-icon icon-settings" aria-hidden="true"></span><span>Настройки</span></a>
      </nav>
      <button class="theme-toggle" id="themeToggle" type="button" aria-label="Включить светлую тему">
        <span class="theme-icon" aria-hidden="true"></span><span class="theme-label">Светлая тема</span>
      </button>
    </div>
  </header>
  <main class="app-content" id="content" tabindex="-1">
    <div class="page-inner">
      <header class="page-heading"><h1 id="pageTitle">Аккаунты</h1></header>
      <div class="page-body">

        <!-- ===================== АККАУНТЫ ===================== -->
        <div class="view" id="view-accounts">
          <div class="grid-stats">
            <div class="stat-tile"><div class="n" id="stAccounts">—</div><div class="l">аккаунтов</div></div>
            <div class="stat-tile"><div class="n" id="stVerified">—</div><div class="l">verified</div></div>
            <div class="stat-tile"><div class="n" id="stLikes">—</div><div class="l">лайков всего</div></div>
            <div class="stat-tile"><div class="n" id="stFreeSessions">—</div><div class="l">свободных TG-сессий</div></div>
          </div>
          <div id="accRows"></div>
          <pre id="likeLog" style="display:none"></pre>
        </div>

        <!-- ===================== ПРЕСЕТЫ ===================== -->
        <div class="view" id="view-presets" hidden>
          <p class="hint first">Пресет — фильтр кандидатов для лайкинга (возраст, пол, дата регистрации анкеты) плюс
            лимит лайков за прогон. Город не задаётся в пресете — лента ищет в городе самого аккаунта
            (см. «Город для регистрации анкет» в настройках). Регистрация анкет под пресет настраивается
            на вкладке «Настройки» — профиль анкеты общий для всех пресетов, пресет лишь определяет, кого лайкать.</p>
          <fieldset>
            <legend>Новый пресет</legend>
            <div class="form-panel wide">
              <div><label class="l" for="npName">Имя пресета</label><input type="text" id="npName" placeholder="например: msk-m-18-30"></div>
              <div><label class="l" for="npGender">Лайкать</label>
                <select id="npGender"><option value="M">мужчин</option><option value="F">женщин</option></select></div>
              <div><label class="l" for="npAgeFrom">Возраст от</label><input type="number" id="npAgeFrom" placeholder="18"></div>
              <div><label class="l" for="npAgeTo">До</label><input type="number" id="npAgeTo" placeholder="45"></div>
              <div><label class="l" for="npRegDays">Анкета зарегистрирована не раньше, дней назад (0 = выкл)</label><input type="number" id="npRegDays" placeholder="40"></div>
              <div><label class="l" for="npMax">Лимит лайков за прогон</label><input type="number" id="npMax" placeholder="50"></div>
              <button class="go" onclick="createPreset()">Создать пресет</button>
            </div>
            <p class="hint" id="presetHint"></p>
          </fieldset>
          <div id="presetList"></div>
        </div>

        <!-- ===================== НАСТРОЙКИ ===================== -->
        <div class="view" id="view-settings" hidden>
          <fieldset>
            <legend>Telegram-сессии</legend>
            <p class="hint">Можно загрузить россыпью .session(+.json) файлы или сразу .zip-архивом (как sessions.zip) — архив распаковывается автоматически.</p>
            <div class="drop" id="drop">Перетащи .session/.zip сюда, или нажми, чтобы выбрать</div>
            <input type="file" id="fileInput" multiple accept=".session,.json,.zip" style="display:none">
            <div id="sessionsList" class="hint" style="margin-top:10px"></div>
          </fieldset>

          <fieldset>
            <legend>Прокси</legend>
            <p class="hint">в пуле: <span id="proxyCount">—</span>. Формат построчно: ip:port:user:pass (как в Twinby)</p>
            <textarea id="proxyBulk" placeholder="74.81.81.81:10000:user:pass"></textarea>
            <div class="row">
              <button class="go alt" onclick="addProxies()">Добавить</button>
              <button class="go danger" onclick="clearProxies()">Очистить пул</button>
              <span class="hint" id="proxyHint"></span>
            </div>
          </fieldset>

          <fieldset>
            <legend>Город для регистрации анкет</legend>
            <p class="hint">Используется, только если ниже не выбрано ни одного города — тогда гео определяется автоматически по IP прокси</p>
            <div class="row">
              <input type="text" id="stRegisterLocation" placeholder="авто по прокси" style="flex:1;min-width:200px">
              <button class="go alt small" onclick="detectGeo('stRegisterLocation')">Определить</button>
            </div>
          </fieldset>

          <fieldset>
            <legend>Города</legend>
            <p class="hint">При регистрации анкета получает один из выбранных городов по кругу (и случайную точку внутри него) — координатами, 1 в 1 как в Twinby. Если выбрано 5 городов — 5 анкет подряд распределятся по всем пяти.</p>
            <div class="row" style="gap:6px">
              <button type="button" class="copy-btn" onclick="filterCities(0)">Все</button>
              <button type="button" class="copy-btn" onclick="filterCities(100000)">100k+</button>
              <button type="button" class="copy-btn" onclick="filterCities(200000)">200k+</button>
              <button type="button" class="copy-btn" onclick="filterCities(500000)">500k+</button>
              <button type="button" class="copy-btn" onclick="filterCities(1000000)">1M+</button>
              <button type="button" class="copy-btn" onclick="selectAllVisibleCities()">Выбрать всё</button>
              <button type="button" class="copy-btn" onclick="deselectAllVisibleCities()">Снять всё</button>
              <span class="hint" id="cityStats" style="align-self:center"></span>
            </div>
            <div id="cityChips" class="chips"></div>
          </fieldset>

          <fieldset>
            <legend>Профиль новой анкеты</legend>
            <div class="form-panel wide" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
              <div><label class="l">Возраст анкеты от</label><input type="number" id="stRegAgeMin" placeholder="20"></div>
              <div><label class="l">До</label><input type="number" id="stRegAgeMax" placeholder="30"></div>
              <div><label class="l">Рост, см от</label><input type="number" id="stHeightMin" placeholder="165"></div>
              <div><label class="l">До</label><input type="number" id="stHeightMax" placeholder="175"></div>
              <div><label class="l">Кого ищет</label>
                <select id="stLookFor"><option value="M">мужчин</option><option value="F">женщин</option><option value="All">всех</option></select></div>
              <div><label class="l">Цель знакомства</label>
                <select id="stDatingGoals"><option value="serious">серьёзные отношения</option><option value="dating">свидания</option><option value="chat">общение</option></select></div>
              <div><label class="l">Возраст "кого ищет" от</label><input type="number" id="stSearchAgeFrom" placeholder="18"></div>
              <div><label class="l">До</label><input type="number" id="stSearchAgeTo" placeholder="40"></div>
              <div><label class="l">Доп. фото в анкету, шт</label><input type="number" id="stExtraPhotoCount" min="0" max="6" placeholder="0"></div>
            </div>
            <label class="l" for="stAboutMe">Текст «о себе»</label>
            <textarea id="stAboutMe" placeholder="О себе..."></textarea>
            <div class="row"><label class="row" style="gap:8px"><input type="checkbox" id="stRandomProfile"> Случайные курение и алкоголь для каждой анкеты</label></div>
            <p class="hint">Пока подтверждено трафиком Mamba только для курения/алкоголя — в отличие от Twinby, подтверждённых
              полей религии/языков/детей/интересов у Mamba нет, поэтому их тут нет.</p>
          </fieldset>

          <fieldset>
            <legend>Пул основных фото</legend>
            <p class="hint">1 случайное фото отсюда ставится как главное у каждой новой анкеты</p>
            <div class="drop" id="dropMain">Перетащи фото сюда, или нажми, чтобы выбрать</div>
            <input type="file" id="fileInputMain" multiple accept="image/*" style="display:none">
            <div id="poolMain" class="row"></div>
          </fieldset>

          <fieldset>
            <legend>Пул доп. фото</legend>
            <p class="hint">доп. фото (природа и т.п.) — сколько штук ставить, см. «доп. фото в анкету» выше</p>
            <div class="drop" id="dropExtra">Перетащи фото сюда, или нажми, чтобы выбрать</div>
            <input type="file" id="fileInputExtra" multiple accept="image/*" style="display:none">
            <div id="poolExtra" class="row"></div>
          </fieldset>

          <fieldset>
            <legend>Общие настройки лайкинга/сообщений</legend>
            <div class="form-panel wide" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
              <div><label class="l">Задержка между лайками, сек от</label><input type="number" id="stLikeMin" placeholder="8"></div>
              <div><label class="l">До</label><input type="number" id="stLikeMax" placeholder="25"></div>
              <div><label class="l">Задержка перед сообщением, сек от</label><input type="number" id="stMsgMin" placeholder="12"></div>
              <div><label class="l">До</label><input type="number" id="stMsgMax" placeholder="40"></div>
            </div>
            <div class="row">
              <label class="row" style="gap:8px"><input type="checkbox" id="stEnableLikes"> лайки включены</label>
              <label class="row" style="gap:8px"><input type="checkbox" id="stEnableMessages"> сообщения при матче включены</label>
            </div>
            <label class="l" for="stMessageText">Тексты сообщений при матче — по одному на строку, при матче уйдёт случайный. {name} подставит имя собеседника</label>
            <textarea id="stMessageText" rows="4" placeholder="Привет! Как дела?&#10;Привет, {name}! Что интересного?"></textarea>
            <div class="row"><button class="go" onclick="saveSettings()">Сохранить настройки</button><span class="hint" id="settingsHint"></span></div>
          </fieldset>

          <fieldset>
            <legend>Регистрация аккаунта</legend>
            <div class="row end">
              <div><label class="l" for="regPreset">Пресет</label><select id="regPreset" class="preset-select"><option value="">без пресета</option></select></div>
              <button class="go" id="btnRegister" onclick="startRegister()">Зарегистрировать аккаунт</button>
              <span class="hint" id="regHint"></span>
            </div>
            <pre id="regLog" style="display:none"></pre>
          </fieldset>
        </div>

      </div>
    </div>
  </main>
</div>

<script>
const themeToggle = document.getElementById('themeToggle');
function updateThemeToggle() {
  const light = document.documentElement.dataset.theme === 'light';
  themeToggle.querySelector('.theme-label').textContent = light ? 'Тёмная тема' : 'Светлая тема';
  document.querySelector('meta[name="theme-color"]').content = light ? '#f5efe2' : '#05060a';
}
themeToggle.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('mamba-theme', next); } catch {}
  updateThemeToggle();
});
updateThemeToggle();

let regPollTimer = null;
let likePollTimer = null;
let activeLikePid = null;
let presetsCache = {};
const PAGE_TITLES = {accounts: "Аккаунты", presets: "Пресеты", settings: "Настройки"};

async function j(url, opts) {
  const r = await fetch(url, opts);
  return r.json();
}

function esc(s) { return (s ?? "").toString().replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }
function numOrUndef(id) { const v = document.getElementById(id).value; return v === "" ? undefined : +v; }

// ---------------- вкладки ----------------
document.querySelectorAll(".tabs a").forEach(a => a.onclick = (e) => {
  e.preventDefault();
  document.querySelectorAll(".tabs a").forEach(x => x.removeAttribute("aria-current"));
  document.querySelectorAll(".view").forEach(x => x.hidden = true);
  a.setAttribute("aria-current", "page");
  document.getElementById("view-" + a.dataset.view).hidden = false;
  document.getElementById("pageTitle").textContent = PAGE_TITLES[a.dataset.view];
});

// ---------------- сессии ----------------
async function refreshSessions() {
  const d = await j("/api/sessions");
  document.getElementById("stFreeSessions").textContent = d.free;
  document.getElementById("sessionsList").innerHTML = d.sessions.length
    ? d.sessions.map(s => `${esc(s.name)} — ${s.used ? "использована" : "свободна"}`).join("<br>")
    : "сессий нет";
}

const drop = document.getElementById("drop");
const fileInput = document.getElementById("fileInput");
drop.onclick = () => fileInput.click();
drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); uploadSessions(e.dataTransfer.files); };
fileInput.onchange = () => uploadSessions(fileInput.files);

async function uploadSessions(files) {
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const r = await j("/api/sessions/upload", {method: "POST", body: fd});
  if (!r.ok) alert(r.error);
  refreshSessions();
}

// ---------------- аккаунты ----------------
async function refreshAccounts() {
  const d = await j("/api/accounts");
  document.getElementById("stAccounts").textContent = d.total_accounts;
  document.getElementById("stVerified").textContent = d.verified_count;
  document.getElementById("stLikes").textContent = d.total_likes;
  const presetNames = Object.keys(presetsCache);
  const rows = d.accounts.map(a => {
    const options = ['<option value="">без пресета</option>']
      .concat(presetNames.map(p => `<option value="${esc(p)}" ${p === a.preset ? "selected" : ""}>${esc(p)}</option>`));
    const status = a.running
      ? '<span class="account-status" data-state="run">лайкает</span>'
      : (a.telegram_verified ? '<span class="account-status" data-state="ok">verified</span>' : '<span class="account-status" data-state="no">не verified</span>');
    return `
    <div class="acct-card">
      <div class="info">
        <span class="account-title">${esc(a.name)}</span><span class="account-number">#${esc(a.profile_id)}</span>
        <div class="account-summary">${status} <span>лайков: <b>${a.likes}</b></span></div>
      </div>
      <div class="account-actions">
        <select class="preset-select" onchange="setPreset('${a.profile_id}', this.value)">${options.join("")}</select>
        ${a.running
          ? `<button class="go danger small" onclick="stopLike('${a.profile_id}')">Стоп</button>`
          : `<button class="go alt small" onclick="startLike('${a.profile_id}')" ${a.telegram_verified ? '' : 'disabled'}>Лайкать</button>`}
        <button class="go alt small" onclick="showLog('${a.profile_id}')">Логи</button>
      </div>
    </div>`;
  }).join("");
  document.getElementById("accRows").innerHTML = rows || '<p class="hint">аккаунтов пока нет</p>';
}

async function setPreset(pid, preset) {
  await j(`/api/accounts/${pid}/preset`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({preset})});
}

async function startLike(pid) {
  const r = await j("/api/like/start", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({profile_id: pid})});
  if (!r.ok) { alert(r.error); return; }
  showLog(pid);
  refreshAccounts();
}

async function stopLike(pid) {
  await j("/api/like/stop", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({profile_id: pid})});
  refreshAccounts();
}

function showLog(pid) {
  activeLikePid = pid;
  document.getElementById("likeLog").style.display = "block";
  pollLike();
}

function pollLike() {
  clearInterval(likePollTimer);
  likePollTimer = setInterval(async () => {
    if (!activeLikePid) return;
    const d = await j("/api/like/status?profile_id=" + encodeURIComponent(activeLikePid));
    const box = document.getElementById("likeLog");
    box.textContent = d.log.join("\\n");
    box.scrollTop = box.scrollHeight;
    if (!d.running) refreshAccounts();
  }, 1500);
}

// ---------------- регистрация ----------------
async function startRegister() {
  const btn = document.getElementById("btnRegister");
  const preset = document.getElementById("regPreset").value;
  const r = await j("/api/register", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({preset})});
  if (!r.ok) { document.getElementById("regHint").textContent = r.error; return; }
  btn.disabled = true;
  document.getElementById("regLog").style.display = "block";
  document.getElementById("regHint").textContent = "";
  pollRegister();
}

function pollRegister() {
  clearInterval(regPollTimer);
  regPollTimer = setInterval(async () => {
    const d = await j("/api/register/status");
    const box = document.getElementById("regLog");
    box.textContent = d.log.join("\\n");
    box.scrollTop = box.scrollHeight;
    if (!d.running) {
      clearInterval(regPollTimer);
      document.getElementById("btnRegister").disabled = false;
      refreshAccounts();
      refreshSessions();
    }
  }, 1500);
}

// ---------------- пресеты ----------------
let presetPollTimers = {};

async function refreshPresets() {
  const d = await j("/api/presets");
  presetsCache = d.presets;
  const regSelect = document.getElementById("regPreset");
  regSelect.innerHTML = '<option value="">без пресета</option>' +
    Object.keys(d.presets).map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("");

  const list = document.getElementById("presetList");
  const names = Object.keys(d.presets);
  if (!names.length) { list.innerHTML = '<p class="hint">пресетов пока нет</p>'; return; }
  list.innerHTML = names.map(name => {
    const c = d.presets[name];
    const count = d.account_counts[name] || 0;
    const verified = d.verified_counts[name] || 0;
    const running = d.running_counts[name] || 0;
    const likes = d.likes_counts[name] || 0;
    const registering = (d.registering || []).includes(name);
    const id = "p_" + name.replace(/[^a-zA-Z0-9]/g, "_");
    return `
    <fieldset class="preset-card">
      <legend>${esc(name)}</legend>
      <div class="preset-stats" id="${id}_stats">
        <span>анкет: <b id="${id}_nCount">${count}</b></span>
        <span>verified: <b id="${id}_nVerified">${verified}</b></span>
        <span>лайкает сейчас: <b id="${id}_nRunning">${running}</b></span>
        <span>лайков всего: <b id="${id}_nLikes">${likes}</b></span>
      </div>

      <div class="row end">
        <div><label class="l">Докинуть ещё анкет</label><input type="number" id="${id}_regCount" min="1" max="20" placeholder="1" style="width:90px"></div>
        <button class="go alt small" id="${id}_regBtn" ${registering ? "disabled" : ""} onclick="registerPreset('${name}','${id}')">Зарегать</button>
        <span id="${id}_likeBtnWrap">${running > 0
          ? `<button class="go danger small" onclick="stopPresetLike('${name}')">Стоп (${running})</button>`
          : `<button class="go small" onclick="startPresetLike('${name}')" ${verified ? "" : "disabled"}>Лайкать всеми анкетами пресета</button>`}</span>
      </div>
      <pre id="${id}_regLog" style="display:${registering ? "block" : "none"}"></pre>

      <div class="form-panel wide" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr));margin-top:12px">
        <div><label class="l">Лайкать</label>
          <select id="${id}_gender"><option value="M" ${c.gender==="M"?"selected":""}>мужчин</option><option value="F" ${c.gender==="F"?"selected":""}>женщин</option></select></div>
        <div><label class="l">Возраст от</label><input type="number" id="${id}_ageFrom" value="${c.age_from}"></div>
        <div><label class="l">До</label><input type="number" id="${id}_ageTo" value="${c.age_to}"></div>
        <div><label class="l">Анкета зарегистрирована не раньше, дней назад (0 = выкл)</label><input type="number" id="${id}_regDays" value="${c.reg_age_days}"></div>
        <div><label class="l">Лимит лайков за прогон</label><input type="number" id="${id}_max" value="${c.max_likes}"></div>
      </div>
      <div class="row">
        <button class="go alt small" onclick="savePreset('${name}', '${id}')">Сохранить фильтр</button>
        <button class="go danger small" onclick="deletePreset('${name}')">Удалить пресет</button>
      </div>
    </fieldset>`;
  }).join("");

  names.forEach(name => {
    if ((d.registering || []).includes(name)) pollPresetRegister(name);
  });
}

async function refreshPresetStatsOnly() {
  // лёгкое обновление цифр/кнопок без полной перерисовки карточек — иначе ввод
  // в полях фильтра или счётчика "докинуть анкет" сбивался бы каждые 5 секунд.
  const d = await j("/api/presets");
  const names = Object.keys(d.presets);
  if (names.length !== Object.keys(presetsCache || {}).length) { refreshPresets(); return; }
  presetsCache = d.presets;
  names.forEach(name => {
    const id = "p_" + name.replace(/[^a-zA-Z0-9]/g, "_");
    const running = d.running_counts[name] || 0;
    const verified = d.verified_counts[name] || 0;
    const set = (suffix, val) => { const el = document.getElementById(id + suffix); if (el) el.textContent = val; };
    set("_nCount", d.account_counts[name] || 0);
    set("_nVerified", verified);
    set("_nRunning", running);
    set("_nLikes", d.likes_counts[name] || 0);
    const wrap = document.getElementById(id + "_likeBtnWrap");
    if (wrap) {
      wrap.innerHTML = running > 0
        ? `<button class="go danger small" onclick="stopPresetLike('${name}')">Стоп (${running})</button>`
        : `<button class="go small" onclick="startPresetLike('${name}')" ${verified ? "" : "disabled"}>Лайкать всеми анкетами пресета</button>`;
    }
    const regBtn = document.getElementById(id + "_regBtn");
    if (regBtn) regBtn.disabled = (d.registering || []).includes(name);
  });
}

function pollPresetRegister(name) {
  const id = "p_" + name.replace(/[^a-zA-Z0-9]/g, "_");
  clearInterval(presetPollTimers[name]);
  presetPollTimers[name] = setInterval(async () => {
    const d = await j(`/api/presets/${encodeURIComponent(name)}/register/status`);
    const box = document.getElementById(id + "_regLog");
    if (!box) { clearInterval(presetPollTimers[name]); return; }
    box.textContent = d.log.join("\\n");
    box.scrollTop = box.scrollHeight;
    if (!d.running) {
      clearInterval(presetPollTimers[name]);
      refreshPresets();
      refreshAccounts();
      refreshSessions();
    }
  }, 1500);
}

async function registerPreset(name, id) {
  const count = numOrUndef(id + "_regCount") || 1;
  const r = await j(`/api/presets/${encodeURIComponent(name)}/register`,
    {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({count})});
  if (!r.ok) { alert(r.error); return; }
  refreshPresets();
}

async function startPresetLike(name) {
  const r = await j(`/api/presets/${encodeURIComponent(name)}/like/start`, {method: "POST"});
  if (!r.ok) { alert(r.error); return; }
  refreshPresets();
}

async function stopPresetLike(name) {
  await j(`/api/presets/${encodeURIComponent(name)}/like/stop`, {method: "POST"});
  refreshPresets();
}

function readPresetForm(id) {
  return {
    gender: document.getElementById(id + "_gender").value,
    age_from: numOrUndef(id + "_ageFrom"),
    age_to: numOrUndef(id + "_ageTo"),
    reg_age_days: numOrUndef(id + "_regDays"),
    max_likes: numOrUndef(id + "_max"),
  };
}

async function createPreset() {
  const name = document.getElementById("npName").value.trim();
  if (!name) { document.getElementById("presetHint").textContent = "укажи имя"; return; }
  const config = {
    gender: document.getElementById("npGender").value,
    age_from: numOrUndef("npAgeFrom"),
    age_to: numOrUndef("npAgeTo"),
    reg_age_days: numOrUndef("npRegDays"),
    max_likes: numOrUndef("npMax"),
  };
  const r = await j("/api/presets/save", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name, config})});
  document.getElementById("presetHint").textContent = r.ok ? "создан" : r.error;
  if (r.ok) { document.getElementById("npName").value = ""; refreshPresets(); }
}

async function savePreset(name, id) {
  const config = readPresetForm(id);
  await j("/api/presets/save", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name, config})});
  refreshPresets();
}

async function deletePreset(name) {
  const r = await j("/api/presets/delete", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name})});
  if (!r.ok) { alert(r.error); return; }
  refreshPresets();
}

async function detectGeo(inputId) {
  const r = await j("/api/geo/detect");
  if (!r.ok) { alert(r.error); return; }
  document.getElementById(inputId).value = r.location;
}

// ---------------- настройки ----------------
async function refreshSettings() {
  const d = await j("/api/settings");
  const s = d.settings;
  document.getElementById("stLikeMin").value = s.like_delay_min;
  document.getElementById("stLikeMax").value = s.like_delay_max;
  document.getElementById("stMsgMin").value = s.msg_delay_min;
  document.getElementById("stMsgMax").value = s.msg_delay_max;
  document.getElementById("stEnableLikes").checked = s.enable_likes;
  document.getElementById("stEnableMessages").checked = s.enable_messages;
  document.getElementById("stMessageText").value = (s.message_texts || []).join("\\n");
  document.getElementById("stRegisterLocation").value = s.register_location;
  document.getElementById("stRegAgeMin").value = s.register_min_age;
  document.getElementById("stRegAgeMax").value = s.register_max_age;
  document.getElementById("stHeightMin").value = s.height_min;
  document.getElementById("stHeightMax").value = s.height_max;
  document.getElementById("stLookFor").value = s.look_for;
  document.getElementById("stDatingGoals").value = s.dating_goals;
  document.getElementById("stSearchAgeFrom").value = s.search_age_from;
  document.getElementById("stSearchAgeTo").value = s.search_age_to;
  document.getElementById("stExtraPhotoCount").value = s.extra_photo_count;
  document.getElementById("stAboutMe").value = s.about_me;
  document.getElementById("stRandomProfile").checked = s.random_profile;
  SELECTED_CITIES = new Set(s.cities || []);
  loadCities();
}

// ---------------- города (1 в 1 с Twinby) ----------------
let CITIES = [];
let CITY_FILTER = 0;
let SELECTED_CITIES = new Set();

async function loadCities() {
  const d = await j("/api/cities");
  CITIES = d.cities || [];
  renderCities();
}
function filterCities(min) { CITY_FILTER = min; renderCities(); }
async function saveSelectedCities() {
  await j("/api/settings", {method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({cities: Array.from(SELECTED_CITIES)})});
}
function toggleCity(name) {
  if (SELECTED_CITIES.has(name)) SELECTED_CITIES.delete(name); else SELECTED_CITIES.add(name);
  saveSelectedCities(); renderCities();
}
function selectAllVisibleCities() {
  CITIES.filter(c => c.population >= CITY_FILTER).forEach(c => SELECTED_CITIES.add(c.name));
  saveSelectedCities(); renderCities();
}
function deselectAllVisibleCities() {
  CITIES.filter(c => c.population >= CITY_FILTER).forEach(c => SELECTED_CITIES.delete(c.name));
  saveSelectedCities(); renderCities();
}
function renderCities() {
  const vis = CITIES.filter(c => c.population >= CITY_FILTER);
  const box = document.getElementById("cityChips");
  box.innerHTML = vis.map(c => {
    const on = SELECTED_CITIES.has(c.name);
    const pop = c.population.toLocaleString("ru-RU");
    const pointLabel = c.point_count === 1 ? "1 точка" : c.point_count < 5 ? c.point_count + " точки" : c.point_count + " точек";
    return '<label class="chip"><input type="checkbox" ' + (on ? "checked" : "") + ' onchange="toggleCity(\\'' + c.name.replace(/'/g, "\\\\'") + '\\')"><span>' + c.name + ' <span style="opacity:.7">' + pop + " · " + pointLabel + '</span></span></label>';
  }).join("");
  document.getElementById("cityStats").textContent = "выбрано: " + SELECTED_CITIES.size + " / показано: " + vis.length;
}

async function saveSettings() {
  const body = {
    like_delay_min: +document.getElementById("stLikeMin").value,
    like_delay_max: +document.getElementById("stLikeMax").value,
    msg_delay_min: +document.getElementById("stMsgMin").value,
    msg_delay_max: +document.getElementById("stMsgMax").value,
    enable_likes: document.getElementById("stEnableLikes").checked,
    enable_messages: document.getElementById("stEnableMessages").checked,
    message_texts: document.getElementById("stMessageText").value.split("\\n").map(s => s.trim()).filter(Boolean),
    register_location: document.getElementById("stRegisterLocation").value.trim(),
    register_min_age: +document.getElementById("stRegAgeMin").value,
    register_max_age: +document.getElementById("stRegAgeMax").value,
    height_min: +document.getElementById("stHeightMin").value,
    height_max: +document.getElementById("stHeightMax").value,
    look_for: document.getElementById("stLookFor").value,
    dating_goals: document.getElementById("stDatingGoals").value,
    search_age_from: +document.getElementById("stSearchAgeFrom").value,
    search_age_to: +document.getElementById("stSearchAgeTo").value,
    extra_photo_count: +document.getElementById("stExtraPhotoCount").value,
    about_me: document.getElementById("stAboutMe").value,
    random_profile: document.getElementById("stRandomProfile").checked,
  };
  const r = await j("/api/settings", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  document.getElementById("settingsHint").textContent = r.ok ? "сохранено" : r.error;
}

// ---------------- прокси ----------------
async function refreshProxies() {
  const d = await j("/api/proxies");
  document.getElementById("proxyCount").textContent = d.count;
}

async function addProxies() {
  const text = document.getElementById("proxyBulk").value;
  const r = await j("/api/proxies/add", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({text})});
  document.getElementById("proxyHint").textContent = `добавлено: ${r.added}`;
  document.getElementById("proxyBulk").value = "";
  refreshProxies();
}

async function clearProxies() {
  if (!confirm("Очистить весь пул прокси?")) return;
  await j("/api/proxies/clear", {method: "POST"});
  refreshProxies();
}

// ---------------- пулы фото ----------------
async function refreshPhotoPool(pool) {
  const d = await j(`/api/photos/${pool}`);
  const el = document.getElementById(pool === "main" ? "poolMain" : "poolExtra");
  el.innerHTML = d.files.length ? d.files.map(name => `
    <div class="photo-thumb">
      <img src="/photo-pool-file/${pool}/${encodeURIComponent(name)}">
      <button class="go danger small" onclick="deletePhoto('${pool}','${name}')">×</button>
    </div>`).join("") : '<span class="hint">пул пуст</span>';
}

async function uploadPhotos(pool, files) {
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  await j(`/api/photos/${pool}/upload`, {method: "POST", body: fd});
  refreshPhotoPool(pool);
}

async function deletePhoto(pool, name) {
  await j(`/api/photos/${pool}/delete`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({name})});
  refreshPhotoPool(pool);
}

function wirePhotoDrop(dropId, inputId, pool) {
  const drop = document.getElementById(dropId);
  const input = document.getElementById(inputId);
  drop.onclick = () => input.click();
  drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); uploadPhotos(pool, e.dataTransfer.files); };
  input.onchange = () => uploadPhotos(pool, input.files);
}
wirePhotoDrop("dropMain", "fileInputMain", "main");
wirePhotoDrop("dropExtra", "fileInputExtra", "extra");

async function init() {
  await refreshPresets();
  await refreshSettings();
  await refreshSessions();
  await refreshAccounts();
  await refreshProxies();
  await refreshPhotoPool("main");
  await refreshPhotoPool("extra");
  setInterval(refreshAccounts, 5000);
  setInterval(refreshPresetStatsOnly, 5000);
}
init();
</script>
</body>
</html>
"""


@app.route("/", methods=["GET"])
def index():
    return render_template_string(PAGE)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5050)), debug=False, threaded=True)
