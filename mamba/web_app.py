"""Веб-интерфейс для автоматизации Mamba: загрузка Telegram-сессий,
регистрация аккаунтов (по пресетам), статистика и логи лайкинга.

Отдельное Flask-приложение (не трогает app.py Twinby). Запуск:
    python web_app.py
по умолчанию слушает http://127.0.0.1:5050 (порт можно сменить переменной PORT).
"""
import asyncio
import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, jsonify, render_template_string, request, send_from_directory

import autopilot_actions
import profile_actions
import proxy_pool
import register_and_verify
from mamba_actions import (
    MambaAccount, MESSAGE_TEXT, LIKE_DELAY_MIN, LIKE_DELAY_MAX,
    MSG_DELAY_MIN, MSG_DELAY_MAX, AGE_DAYS_MIN, AGE_DAYS_MAX,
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
            # .json рядом с .session (например из выгрузки маркетплейса сессий) — там
            # может лежать "родной" api_id/api_hash этого аккаунта; see register_and_verify._tg_api_creds.
            if name.endswith(".json"):
                f.save(SESSIONS_DIR / name)
                continue
            if not name.endswith(".session"):
                continue
            f.save(SESSIONS_DIR / name)
            pool.setdefault(name, {"used": False})
            saved.append(name)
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
# самого прогона. "Расстояние" у Mamba не отдельный радиус (в отличие от VK/Twinby) —
# подтверждённый трафиком API фильтрует кандидатов только по городу (location),
# поэтому вместо радиуса тут "город (гео)": пусто = авто по прокси аккаунта.
PRESET_DEFAULTS = {
    "gender": "M",          # кого лайкать: M/F
    "age_from": 18,
    "age_to": 45,
    "reg_age_min_days": AGE_DAYS_MIN,   # дата регистрации анкеты кандидата — не младше N дней
    "reg_age_max_days": AGE_DAYS_MAX,   # и не старше N дней
    "location": "",         # "countryId_regionId_cityId_metroId"; пусто = авто по прокси
    "max_likes": 50,
}


def _load_presets():
    return _load_json(PRESETS_FILE, {})


def _save_presets(data):
    _save_json(PRESETS_FILE, data)


def _preset_with_defaults(cfg: dict) -> dict:
    out = dict(PRESET_DEFAULTS)
    out.update({k: v for k, v in (cfg or {}).items() if k in PRESET_DEFAULTS})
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
            gender=cfg["gender"], location=cfg["location"] or None, stop_event=job["stop_event"],
            reg_age_min_days=cfg["reg_age_min_days"], reg_age_max_days=cfg["reg_age_max_days"],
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
PAGE = """
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mamba — панель</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0c0c10; --surface: #121217; --field: #16161c; --line: #27272f;
    --ink: #f1ece0; --muted: #9b968b; --accent: #a6ceba; --danger: #ffacac; --warn: #eccd8d;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--ink);
    font: 14px/1.5 -apple-system, "Segoe UI", sans-serif; padding: 24px;
  }
  h1 { font-size: 20px; margin: 0 0 4px; }
  h2 { font-size: 15px; margin: 0 0 12px; color: var(--muted); font-weight: 600; }
  .sub { color: var(--muted); margin-bottom: 20px; }
  .tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--line); margin-bottom: 20px; }
  .tab {
    padding: 9px 16px; cursor: pointer; color: var(--muted); font-size: 13px; font-weight: 600;
    border-bottom: 2px solid transparent; user-select: none;
  }
  .tab.active { color: var(--ink); border-bottom-color: var(--accent); }
  .view { display: none; }
  .view.active { display: block; }
  .grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 24px; }
  .stat { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }
  .stat .n { font-size: 24px; font-weight: 700; }
  .stat .l { color: var(--muted); font-size: 12px; }
  .card { background: var(--surface); border: 1px solid var(--line); border-radius: 12px; padding: 18px; margin-bottom: 18px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  input[type=text], input[type=number], select, textarea {
    background: var(--field); border: 1px solid var(--line); color: var(--ink);
    border-radius: 7px; padding: 7px 10px; font-size: 13px; font-family: inherit;
  }
  input[type=number] { width: 70px; }
  input[type=text] { width: 180px; }
  label { color: var(--muted); font-size: 12px; margin-right: 4px; }
  button {
    background: var(--ink); color: #15151a; border: none; border-radius: 7px;
    padding: 7px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  button.secondary { background: var(--field); color: var(--ink); border: 1px solid var(--line); }
  button.danger { background: var(--danger); color: #3a0d0d; }
  button:disabled { opacity: .45; cursor: default; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--line); }
  th { color: var(--muted); font-weight: 500; font-size: 12px; }
  .badge { padding: 2px 8px; border-radius: 20px; font-size: 11px; font-weight: 600; }
  .badge.ok { background: rgba(166,206,186,.18); color: var(--accent); }
  .badge.no { background: rgba(255,172,172,.15); color: var(--danger); }
  .badge.run { background: rgba(236,205,141,.18); color: var(--warn); }
  .log {
    background: #08080a; border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px;
    font: 12px/1.5 "SF Mono", Consolas, monospace; max-height: 260px; overflow-y: auto;
    white-space: pre-wrap; margin-top: 10px; color: #c9c4b6;
  }
  .drop {
    border: 1px dashed var(--line); border-radius: 8px; padding: 16px; text-align: center;
    color: var(--muted); cursor: pointer; font-size: 13px;
  }
  .drop.over { border-color: var(--accent); color: var(--accent); }
  .muted { color: var(--muted); }
  .preset-card { border: 1px solid var(--line); border-radius: 10px; padding: 14px; margin-bottom: 12px; background: var(--field); }
  .preset-card .name { font-weight: 700; margin-bottom: 8px; }
  .fieldset { display: flex; gap: 14px; flex-wrap: wrap; align-items: flex-end; }
  .fieldset .f { display: flex; flex-direction: column; gap: 3px; }
  .fieldset .f label { margin: 0; }
  textarea { width: 100%; min-height: 60px; resize: vertical; }
  .toggle-row { display: flex; align-items: center; gap: 8px; }
</style>
</head>
<body>
  <h1>Mamba — панель управления</h1>
  <div class="sub">Регистрация аккаунтов, Telegram-верификация, лайкинг и статистика</div>

  <div class="tabs">
    <div class="tab active" data-view="accounts">Аккаунты</div>
    <div class="tab" data-view="presets">Пресеты</div>
    <div class="tab" data-view="settings">Настройки</div>
  </div>

  <!-- ===================== АККАУНТЫ ===================== -->
  <div class="view active" id="view-accounts">
    <div class="grid" id="stats">
      <div class="stat"><div class="n" id="stAccounts">—</div><div class="l">аккаунтов</div></div>
      <div class="stat"><div class="n" id="stVerified">—</div><div class="l">verified</div></div>
      <div class="stat"><div class="n" id="stLikes">—</div><div class="l">лайков всего</div></div>
      <div class="stat"><div class="n" id="stFreeSessions">—</div><div class="l">свободных TG-сессий</div></div>
    </div>

    <div class="card">
      <h2>Аккаунты</h2>
      <table>
        <thead><tr><th>ID</th><th>Имя</th><th>Пресет</th><th>Verified</th><th>Лайков</th><th></th></tr></thead>
        <tbody id="accRows"></tbody>
      </table>
      <div class="log" id="likeLog" style="display:none"></div>
    </div>
  </div>

  <!-- ===================== ПРЕСЕТЫ ===================== -->
  <div class="view" id="view-presets">
    <div class="card">
      <h2>Новый пресет</h2>
      <div class="fieldset">
        <div class="f"><label>имя</label><input type="text" id="npName" placeholder="например: msk-m-18-30"></div>
        <div class="f"><label>лайкать</label>
          <select id="npGender"><option value="M">мужчин</option><option value="F">женщин</option></select></div>
        <div class="f"><label>возраст от</label><input type="number" id="npAgeFrom" value="18"></div>
        <div class="f"><label>до</label><input type="number" id="npAgeTo" value="45"></div>
        <div class="f"><label>регистрация не младше (дней)</label><input type="number" id="npRegMin" value="0"></div>
        <div class="f"><label>не старше (дней)</label><input type="number" id="npRegMax" value="40"></div>
        <div class="f"><label>лимит лайков за прогон</label><input type="number" id="npMax" value="50"></div>
        <div class="f"><label>город (гео, пусто = авто по прокси)</label>
          <div class="row"><input type="text" id="npLocation" placeholder="3159_4312_4400_0">
          <button class="secondary" onclick="detectGeo('npLocation')">Определить</button></div></div>
      </div>
      <div class="row" style="margin-top:12px">
        <button onclick="createPreset()">Создать пресет</button>
        <span class="muted" id="presetHint"></span>
      </div>
    </div>

    <div id="presetList"></div>
  </div>

  <style>
    .preset-stats { display: flex; gap: 16px; margin: 6px 0 12px; font-size: 12px; color: var(--muted); }
    .preset-stats b { color: var(--ink); }
  </style>

  <!-- ===================== НАСТРОЙКИ ===================== -->
  <div class="view" id="view-settings">
    <div class="card">
      <h2>Telegram-сессии</h2>
      <div class="drop" id="drop">Перетащи .session файлы сюда, или нажми, чтобы выбрать</div>
      <input type="file" id="fileInput" multiple accept=".session,.json" style="display:none">
      <div id="sessionsList" class="muted" style="margin-top:10px; font-size:12px;"></div>
    </div>

    <div class="card">
      <h2>Прокси</h2>
      <div class="muted" style="margin-bottom:6px">в пуле: <span id="proxyCount">—</span>. Формат построчно: ip:port:user:pass (как в Twinby)</div>
      <textarea id="proxyBulk" placeholder="74.81.81.81:10000:user:pass"></textarea>
      <div class="row" style="margin-top:8px">
        <button class="secondary" onclick="addProxies()">Добавить</button>
        <button class="danger" onclick="clearProxies()">Очистить пул</button>
        <span class="muted" id="proxyHint"></span>
      </div>
    </div>

    <div class="card">
      <h2>Город для регистрации анкет</h2>
      <div class="muted" style="margin-bottom:6px">пусто = гео определяется автоматически по IP прокси (как сейчас)</div>
      <div class="row">
        <input type="text" id="stRegisterLocation" placeholder="авто по прокси">
        <button class="secondary" onclick="detectGeo('stRegisterLocation')">Определить</button>
      </div>
    </div>

    <div class="card">
      <h2>Профиль новой анкеты</h2>
      <div class="fieldset">
        <div class="f"><label>возраст анкеты, лет (от — до)</label>
          <div class="row"><input type="number" id="stRegAgeMin"> — <input type="number" id="stRegAgeMax"></div></div>
        <div class="f"><label>рост, см (от — до)</label>
          <div class="row"><input type="number" id="stHeightMin"> — <input type="number" id="stHeightMax"></div></div>
        <div class="f"><label>кого ищет</label>
          <select id="stLookFor"><option value="M">мужчин</option><option value="F">женщин</option><option value="All">всех</option></select></div>
        <div class="f"><label>цель знакомства</label>
          <select id="stDatingGoals"><option value="serious">серьёзные отношения</option><option value="dating">свидания</option><option value="chat">общение</option></select></div>
        <div class="f"><label>возраст "кого ищет" в анкете (от — до)</label>
          <div class="row"><input type="number" id="stSearchAgeFrom"> — <input type="number" id="stSearchAgeTo"></div></div>
        <div class="f"><label>доп. фото в анкету, шт</label><input type="number" id="stExtraPhotoCount" min="0" max="6"></div>
      </div>
      <div style="margin-top:10px">
        <label>Текст "о себе"</label>
        <textarea id="stAboutMe"></textarea>
      </div>
      <div class="row" style="margin-top:10px">
        <label class="toggle-row"><input type="checkbox" id="stRandomProfile"> Случайные курение и алкоголь для каждой анкеты</label>
      </div>
      <div class="muted" style="margin-top:6px; font-size:12px">
        Пока подтверждено трафиком Mamba только для курения/алкоголя — в отличие от Twinby, подтверждённых
        полей религии/языков/детей/интересов у Mamba нет, поэтому их тут нет.
      </div>
    </div>

    <div class="card">
      <h2>Пул основных фото</h2>
      <div class="muted" style="margin-bottom:6px">1 случайное фото отсюда ставится как главное у каждой новой анкеты</div>
      <div class="drop" id="dropMain">Перетащи фото сюда, или нажми, чтобы выбрать</div>
      <input type="file" id="fileInputMain" multiple accept="image/*" style="display:none">
      <div id="poolMain" style="display:flex; flex-wrap:wrap; gap:8px; margin-top:10px"></div>
    </div>

    <div class="card">
      <h2>Пул доп. фото</h2>
      <div class="muted" style="margin-bottom:6px">сюда идут доп. фото (природа и т.п.) — сколько штук ставить, см. "доп. фото в анкету" выше</div>
      <div class="drop" id="dropExtra">Перетащи фото сюда, или нажми, чтобы выбрать</div>
      <input type="file" id="fileInputExtra" multiple accept="image/*" style="display:none">
      <div id="poolExtra" style="display:flex; flex-wrap:wrap; gap:8px; margin-top:10px"></div>
    </div>

    <div class="card">
      <h2>Общие настройки лайкинга/сообщений</h2>
      <div class="fieldset">
        <div class="f"><label>задержка между лайками, сек: от</label><input type="number" id="stLikeMin"></div>
        <div class="f"><label>до</label><input type="number" id="stLikeMax"></div>
        <div class="f"><label>задержка перед сообщением, сек: от</label><input type="number" id="stMsgMin"></div>
        <div class="f"><label>до</label><input type="number" id="stMsgMax"></div>
      </div>
      <div class="row" style="margin-top:10px">
        <label class="toggle-row"><input type="checkbox" id="stEnableLikes"> лайки включены</label>
        <label class="toggle-row"><input type="checkbox" id="stEnableMessages"> сообщения при матче включены</label>
      </div>
      <div style="margin-top:10px">
        <label>Тексты сообщений при матче — по одному на строку, при матче уйдёт случайный. {name} подставит имя собеседника</label>
        <textarea id="stMessageText" rows="4"></textarea>
      </div>
      <div class="row" style="margin-top:12px">
        <button onclick="saveSettings()">Сохранить настройки</button>
        <span class="muted" id="settingsHint"></span>
      </div>
    </div>

    <div class="card">
      <h2>Регистрация аккаунта</h2>
      <div class="row">
        <label>пресет</label>
        <select id="regPreset"><option value="">без пресета</option></select>
        <button id="btnRegister" onclick="startRegister()">Зарегистрировать аккаунт</button>
        <span class="muted" id="regHint"></span>
      </div>
      <div class="log" id="regLog" style="display:none"></div>
    </div>
  </div>

<script>
let regPollTimer = null;
let likePollTimer = null;
let activeLikePid = null;
let presetsCache = {};

async function j(url, opts) {
  const r = await fetch(url, opts);
  return r.json();
}

function esc(s) { return (s ?? "").toString().replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c])); }

// ---------------- вкладки ----------------
document.querySelectorAll(".tab").forEach(t => t.onclick = () => {
  document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
  document.querySelectorAll(".view").forEach(x => x.classList.remove("active"));
  t.classList.add("active");
  document.getElementById("view-" + t.dataset.view).classList.add("active");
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
    return `
    <tr>
      <td>${esc(a.profile_id)}</td>
      <td>${esc(a.name)}</td>
      <td><select onchange="setPreset('${a.profile_id}', this.value)">${options.join("")}</select></td>
      <td>${a.telegram_verified ? '<span class="badge ok">verified</span>' : '<span class="badge no">нет</span>'}</td>
      <td>${a.likes}</td>
      <td>
        ${a.running
          ? `<span class="badge run">лайкает</span> <button class="danger" onclick="stopLike('${a.profile_id}')">Стоп</button>`
          : `<button class="secondary" onclick="startLike('${a.profile_id}')" ${a.telegram_verified ? '' : 'disabled'}>Лайкать</button>`}
        <button class="secondary" onclick="showLog('${a.profile_id}')">Логи</button>
      </td>
    </tr>`;
  }).join("");
  document.getElementById("accRows").innerHTML = rows || '<tr><td colspan="6" class="muted">аккаунтов пока нет</td></tr>';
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
  if (!names.length) { list.innerHTML = '<div class="muted">пресетов пока нет</div>'; return; }
  list.innerHTML = names.map(name => {
    const c = d.presets[name];
    const count = d.account_counts[name] || 0;
    const verified = d.verified_counts[name] || 0;
    const running = d.running_counts[name] || 0;
    const likes = d.likes_counts[name] || 0;
    const registering = (d.registering || []).includes(name);
    const id = "p_" + name.replace(/[^a-zA-Z0-9]/g, "_");
    return `
    <div class="preset-card">
      <div class="name">${esc(name)}</div>
      <div class="preset-stats" id="${id}_stats">
        <span>анкет: <b id="${id}_nCount">${count}</b></span>
        <span>verified: <b id="${id}_nVerified">${verified}</b></span>
        <span>лайкает сейчас: <b id="${id}_nRunning">${running}</b></span>
        <span>лайков всего: <b id="${id}_nLikes">${likes}</b></span>
      </div>

      <div class="row" style="margin-bottom:10px">
        <label>докинуть ещё анкет</label>
        <input type="number" id="${id}_regCount" value="1" min="1" max="20" style="width:60px">
        <button class="secondary" id="${id}_regBtn" ${registering ? "disabled" : ""} onclick="registerPreset('${name}','${id}')">Зарегать</button>
        <span id="${id}_likeBtnWrap">${running > 0
          ? `<button class="danger" onclick="stopPresetLike('${name}')">Стоп (${running})</button>`
          : `<button onclick="startPresetLike('${name}')" ${verified ? "" : "disabled"}>Лайкать всеми анкетами пресета</button>`}</span>
      </div>
      <div class="log" id="${id}_regLog" style="display:${registering ? "block" : "none"}"></div>

      <div class="fieldset" style="margin-top:12px">
        <div class="f"><label>лайкать</label>
          <select id="${id}_gender"><option value="M" ${c.gender==="M"?"selected":""}>мужчин</option><option value="F" ${c.gender==="F"?"selected":""}>женщин</option></select></div>
        <div class="f"><label>возраст от</label><input type="number" id="${id}_ageFrom" value="${c.age_from}"></div>
        <div class="f"><label>до</label><input type="number" id="${id}_ageTo" value="${c.age_to}"></div>
        <div class="f"><label>регистрация не младше (дней)</label><input type="number" id="${id}_regMin" value="${c.reg_age_min_days}"></div>
        <div class="f"><label>не старше (дней)</label><input type="number" id="${id}_regMax" value="${c.reg_age_max_days}"></div>
        <div class="f"><label>лимит лайков за прогон (на анкету)</label><input type="number" id="${id}_max" value="${c.max_likes}"></div>
        <div class="f"><label>город (гео, он же для поиска кандидатов — не радиус: у Mamba только город)</label>
          <div class="row"><input type="text" id="${id}_location" value="${esc(c.location)}" placeholder="авто по прокси">
          <button class="secondary" onclick="detectGeo('${id}_location')">Определить</button></div></div>
      </div>
      <div class="row" style="margin-top:10px">
        <button class="secondary" onclick="savePreset('${name}', '${id}')">Сохранить фильтр</button>
        <button class="danger" onclick="deletePreset('${name}')">Удалить пресет</button>
      </div>
    </div>`;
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
        ? `<button class="danger" onclick="stopPresetLike('${name}')">Стоп (${running})</button>`
        : `<button onclick="startPresetLike('${name}')" ${verified ? "" : "disabled"}>Лайкать всеми анкетами пресета</button>`;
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
  const count = +document.getElementById(id + "_regCount").value || 1;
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
    age_from: +document.getElementById(id + "_ageFrom").value,
    age_to: +document.getElementById(id + "_ageTo").value,
    reg_age_min_days: +document.getElementById(id + "_regMin").value,
    reg_age_max_days: +document.getElementById(id + "_regMax").value,
    max_likes: +document.getElementById(id + "_max").value,
    location: document.getElementById(id + "_location").value.trim(),
  };
}

async function createPreset() {
  const name = document.getElementById("npName").value.trim();
  if (!name) { document.getElementById("presetHint").textContent = "укажи имя"; return; }
  const config = {
    gender: document.getElementById("npGender").value,
    age_from: +document.getElementById("npAgeFrom").value,
    age_to: +document.getElementById("npAgeTo").value,
    reg_age_min_days: +document.getElementById("npRegMin").value,
    reg_age_max_days: +document.getElementById("npRegMax").value,
    max_likes: +document.getElementById("npMax").value,
    location: document.getElementById("npLocation").value.trim(),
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
    <div style="position:relative">
      <img src="/photo-pool-file/${pool}/${encodeURIComponent(name)}" style="width:84px;height:84px;object-fit:cover;border-radius:6px;border:1px solid var(--line)">
      <button class="danger" style="position:absolute;top:-6px;right:-6px;padding:2px 6px;font-size:10px;border-radius:50%" onclick="deletePhoto('${pool}','${name}')">×</button>
    </div>`).join("") : '<span class="muted">пул пуст</span>';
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
