#!/usr/bin/env python3
"""
Локальный веб-интерфейс поверх twinby_onboard.py (только localhost).
Онбординг + заполнение профиля + лайк/дизлайк по ID. Все варианты выбираются кнопками, город ищется подсказками.
Порядок и тела запросов профиля скопированы из HAR (PATCH /api/users/me/ со страницы /app/profile/info).

Запуск:
    pip install flask httpx curl_cffi
    python app.py
Потом открой: http://127.0.0.1:5000
"""
from __future__ import annotations

import subprocess
import tempfile
import shutil
import os
import io
import json
import random
import re
import time
import traceback
import uuid
import base64
import hashlib
import imaplib
import email as email_lib
import sys
import threading
from datetime import datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parsedate_to_datetime
from functools import wraps
from hmac import compare_digest
from math import ceil
from pathlib import Path


def _run_local_profile_demo(arguments: list[str]) -> None:
    from argparse import ArgumentParser
    from calendar import monthrange
    from datetime import date, timedelta
    from random import choice, randint, sample

    parser = ArgumentParser(prog="app.py --demo-profile", description="Офлайн-предпросмотр тестовой анкеты.")
    parser.add_argument("--age", type=int, required=True, help="исполненный возраст (18–120)")
    parser.add_argument("--height", type=int, required=True, help="рост в сантиметрах (50–250)")
    parser.add_argument("--gender", choices=("m", "f"), required=True, help="пул тестовых интересов")
    parser.add_argument("--extra-photos", type=int, choices=range(1, 6), default=1, help="число доп. фото")
    parser.add_argument("--preview", action="store_true", help="открыть локальную страницу с выбором фото")
    args = parser.parse_args(arguments)
    if not 18 <= args.age <= 120:
        parser.error("возраст должен быть от 18 до 120")
    if not 50 <= args.height <= 250:
        parser.error("рост должен быть от 50 до 250 см")

    today = date.today()

    def years_ago(years: int) -> date:
        year = today.year - years
        day = min(today.day, monthrange(year, today.month)[1])
        return today.replace(year=year, day=day)

    earliest = years_ago(args.age + 1) + timedelta(days=1)
    latest = years_ago(args.age)
    birthday = earliest + timedelta(days=randint(0, (latest - earliest).days))
    height = randint(max(50, args.height - 2), min(250, args.height + 2))
    interest_pool = {
        "m": ("Рок", "Поп", "Тренажёрный зал", "Бильярд", "Велосипед", "Футбол", "Кино", "Путешествия"),
        "f": ("Танцы", "Пение", "Музыка", "Макияж", "Фотография", "Кино", "Йога", "Путешествия"),
    }[args.gender]
    interests = sample(interest_pool, randint(3, 5))
    profile_details = (
        f"Возраст: {args.age} · Дата рождения: {birthday:%d.%m.%Y}",
        f"Рост: {height} см",
        f"Интересы: {', '.join(interests)}",
    )
    if args.preview:
        _open_local_profile_preview(profile_details, args.extra_photos)
        return

    main_photo_pool = [f"Демо: основное №{number}" for number in range(1, 9)]
    extra_photo_pool = [f"Демо: дополнительное №{number}" for number in range(1, 13)]
    photos = [choice(main_photo_pool), *sample(extra_photo_pool, args.extra_photos)]

    print("Тестовая анкета (без загрузки фото и отправки данных)")
    print(*profile_details, sep="\n")
    for position, photo in enumerate(photos, start=1):
        print(f"Фото {position}: {photo}")


def _open_local_profile_preview(profile_details: tuple[str, ...], extra_count: int) -> None:
    from html import escape
    from webbrowser import open as open_browser

    template = r"""<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<title>Офлайн-предпросмотр анкеты</title>
<style>
body { font: 1rem system-ui, sans-serif; max-width: 48rem; margin: 2rem auto; padding: 0 1rem; }
fieldset { margin: 1rem 0; min-width: 0; }
label { display: block; margin: 1rem 0; }
input[type=file] { display: block; margin-top: .35rem; max-width: 100%; }
#count { display: block; margin-top: .35rem; width: min(100%, 16rem); }
#photos { display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: .8rem; }
figure { margin: 0; min-width: 0; }
img { width: 100%; height: 11rem; object-fit: contain; background: #f4f4f4; }
figcaption { overflow-wrap: anywhere; }
</style>
<h1>Офлайн-предпросмотр анкеты</h1>
@@DETAILS@@
<p>Фото остаются в браузере и никуда не отправляются.</p>
<fieldset>
    <legend>Настройки фото</legend>
    <label>Папка основных фото <input id="main-photos" type="file" webkitdirectory multiple></label>
    <label>Отдельная папка дополнительных фото <input id="extra-photos" type="file" webkitdirectory multiple></label>
    <label for="count">Количество дополнительных фото <output id="count-value" for="count" aria-hidden="true">@@COUNT@@</output></label>
    <input id="count" type="range" min="1" max="5" step="1" value="@@COUNT@@">
</fieldset>
<button id="pick" type="button">Выбрать фото случайно</button>
<p id="status" role="status"></p>
<div id="photos"></div>
<script>
const mainInput = document.getElementById("main-photos");
const extraInput = document.getElementById("extra-photos");
const countInput = document.getElementById("count");
const countValue = document.getElementById("count-value");
const status = document.getElementById("status");
const photos = document.getElementById("photos");
const previewUrls = [];

function photoKey(file) {
    return JSON.stringify([file.name, file.size, file.lastModified]);
}

function photoPool(input) {
    const pool = new Map();
    for (const file of input.files) {
        if (file.size > 0 && /\.(jpe?g|png|webp|gif|avif)$/i.test(file.name)) {
            pool.set(photoKey(file), file);
        }
    }
    return pool;
}

function clearPreview() {
    photos.replaceChildren();
    for (const url of previewUrls.splice(0)) URL.revokeObjectURL(url);
    status.textContent = "";
}

for (const input of [mainInput, extraInput]) {
    input.addEventListener("input", clearPreview);
}
countInput.addEventListener("input", () => {
    countValue.value = countInput.value;
    clearPreview();
});

document.getElementById("pick").addEventListener("click", () => {
    clearPreview();
    const count = countInput.valueAsNumber;
    if (!Number.isInteger(count) || count < 1 || count > 5) {
        status.textContent = "Выбери количество дополнительных фото от 1 до 5.";
        return;
    }

    const mainPool = [...photoPool(mainInput).values()];
    const extraPool = photoPool(extraInput);
    if (!mainPool.length || extraPool.size < count) {
        status.textContent = `Нужно хотя бы одно основное и ${count} отдельных дополнительных фото.`;
        return;
    }
    const candidates = extraPool.size === count
        ? mainPool.filter(file => !extraPool.has(photoKey(file)))
        : mainPool;
    if (!candidates.length) {
        status.textContent = "Не хватает разных фото. Выбери отдельные папки.";
        return;
    }

    const main = candidates[Math.floor(Math.random() * candidates.length)];
    extraPool.delete(photoKey(main));
    const remaining = [...extraPool.values()];
    const selected = [main];
    while (selected.length <= count) {
        const index = Math.floor(Math.random() * remaining.length);
        selected.push(remaining.splice(index, 1)[0]);
    }

    for (const [index, file] of selected.entries()) {
        const figure = document.createElement("figure");
        const image = document.createElement("img");
        const caption = document.createElement("figcaption");
        const label = index === 0 ? "Основное" : `Доп. ${index}`;
        const url = URL.createObjectURL(file);
        previewUrls.push(url);
        image.alt = label;
        image.src = url;
        caption.textContent = `${label}: ${file.name}`;
        figure.append(image, caption);
        photos.append(figure);
    }
    status.textContent = `Выбрано фото: ${selected.length}.`;
});
</script>
</html>
"""
    details = "\n".join(f"<p>{escape(text)}</p>" for text in profile_details)
    page = template.replace("@@COUNT@@", str(extra_count)).replace("@@DETAILS@@", details)
    with tempfile.NamedTemporaryFile(
        mode="w", prefix="profile-preview-", suffix=".html", encoding="utf-8", delete=False
    ) as preview:
        preview.write(page)
    path = Path(preview.name)
    print(f"Офлайн-предпросмотр: {path}")
    if not open_browser(path.as_uri()):
        print("Открой этот файл в браузере вручную.")


if __name__ == "__main__" and sys.argv[1:2] == ["--demo-profile"]:
    raise SystemExit(_run_local_profile_demo(sys.argv[2:]))


from flask import Flask, jsonify, render_template_string, request, redirect, send_from_directory
from traffik_roster import ACCOUNT_MODERATION_BLOCKED, PRESET_ALIASES, TraffikRoster, local_account_ref, normalized_name, profile_birthday, soft_profile_id, sync_preset_configs
from traffik_work import TraffikWorkClock
from telegram_bot import TelegramBot
from jinja2.utils import htmlsafe_json_dumps
from curl_cffi import requests as cffi_requests
from curl_cffi import CurlHttpVersion
import httpx
from multitempmail import extract_otp, TempMailClient
try:
    # +7 дополнительных temp-mail сервисов с открытым API (регистрируются в multitempmail при импорте)
    from extra_mail_providers import EXTRA_PROVIDER_LABELS
except Exception as _emp_err:    # не роняем панель, если модуль не подгрузился
    EXTRA_PROVIDER_LABELS = {}
    print(f"[email] extra_mail_providers не загружен: {_emp_err}")

# This copy lives one directory below the shared project helpers.
APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
ON_NORTHFLANK = bool(os.environ.get("NF_RESOURCE_ID"))
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import twinby_onboard as tw
from cities import RUSSIAN_CITIES, canonical_city_name, get_cities_json, get_city_points
from preset_request_limiter import PresetRequestLimiter, PresetRequestStopped
from preset_timing import PresetTimings
import govno_buyer

def _has_persistent_mount(path: Path, mount_table: str) -> bool:
    mount_points = {}
    for row in mount_table.splitlines():
        fields, separator, details = row.partition(" - ")
        if not separator:
            continue
        escaped_path = fields.split()[4]
        mount_path = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), escaped_path)
        mount_points[Path(mount_path)] = details.split()[0]

    for directory in (path, *path.parents):
        if directory == directory.parent:
            break
        if directory in mount_points:
            return mount_points[directory] not in {"tmpfs", "ramfs", "overlay"}
    return False


def _resolve_data_dir() -> Path:
    configured_path = os.environ.get("TWINBY_DATA_DIR", "").strip()
    default_path = "/var/data" if ON_NORTHFLANK else APP_DIR
    directory = Path(configured_path or default_path).expanduser().resolve()
    if ON_NORTHFLANK:
        mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape")
        if not _has_persistent_mount(directory, mounts):
            raise RuntimeError(
                f"Northflank: persistent volume not mounted at {directory}. "
                "Check Volumes and TWINBY_DATA_DIR."
            )
    return directory


DATA_DIR = _resolve_data_dir()


def _initialize_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if ON_NORTHFLANK:
        try:
            with tempfile.TemporaryFile(dir=DATA_DIR):
                pass
        except OSError as exc:
            raise RuntimeError(f"Northflank: cannot write to the volume at {DATA_DIR}: {exc}") from exc
    (DATA_DIR / "seen_users.json").unlink(missing_ok=True)
    if DATA_DIR == APP_DIR:
        return
    for name in (
        "accounts.json",
        "presets.json",
        "onboarding_settings.json",
        "vk_pool.json",
        "proxy_pool.json",
        "messaged_chats.json",
        "telegram_config.json",
    ):
        source, destination = APP_DIR / name, DATA_DIR / name
        if destination.exists() or not source.is_file():
            continue
        with tempfile.TemporaryDirectory(dir=DATA_DIR) as directory:
            staged = Path(directory) / name
            shutil.copyfile(source, staged)
            staged.chmod(0o600)
            try:
                os.link(staged, destination)
            except FileExistsError:
                pass  # Another process populated this file during startup.


_initialize_data_dir()
if ON_NORTHFLANK:
    print(f"Northflank: persistent storage ready at {DATA_DIR}", flush=True)
app = Flask(__name__)

# ---- конфиг (источник: HAR 2026-11-20) -------------------------------------------------------
API_PROFILE = {
    "city": "/api/city/",          # ?name=<строка>   -> [{id,name,cityId,regionName}]
    "religion": "/api/religion/",  # -> [{id,name,icon}]
    "language": "/api/language/",  # -> [{id,code,name,icon}]
    "interest": "/api/interest/",  # -> [{id,group,name,icon}]
}
RELIGIONS = [
    ("1000096204387942411", "Буддизм"), ("1000096763409825800", "Еврейство"),
    ("1000097003157913601", "Индуизм"), ("1000097220562550792", "Ислам"),
    ("1020795595809488907", "Иудаизм"), ("1000097464401821698", "Католицизм"),
    ("1000097877049311242", "Конфуцианство"), ("1000098184962867202", "Православие"),
    ("1000098431279661065", "Протестантизм"), ("1000098728882503684", "Светский гуманизм"),
    ("1000100355977117697", "Агностицизм"), ("1000099600556851210", "Атеизм"),
    ("1020796526629814282", "Деизм"),
]
# ПОДПИСИ взяты со скриншотов сайта (порядок кнопок). ЧИСЛА НЕ ПРОВЕРЕНЫ: в HAR виден только факт
# education=0, children=0, alcohol=1, smoking=1, а соответствие подписям там не записано.
# Предположение: число = номер кнопки сверху вниз, начиная с 0. Проверь на сайте после первого запуска.
EDUCATION = [("0", "Среднее"), ("1", "Высшее"), ("2", "Кандидат наук/PhD")]
CHILDREN = [("0", "Нет"), ("1", "Нет, но хотелось бы"), ("2", "Уже есть")]
HABIT = [("0", "Резко негативно"), ("1", "Нейтрально"), ("2", "Положительно")]
HEIGHT_MIN, HEIGHT_MAX = 50, 250   # из валидатора формы на сайте (Validators.min(50)/max(250))
MIME = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
PHOTO_ORDER = "0"   # НЕ проверено: сервер требует поле order в /api/photo/, значение угадано

# Пул фото для анкет (вкладка Настройки): любое кол-во файлов, при регистрации
# новой анкеты софт случайно берёт одно, если сервер отклоняет ("Bad photo") —
# пробует следующее случайное, пока не найдёт подходящее или не исчерпает пул.
PHOTO_POOL_DIR = DATA_DIR / "photo_pool"
legacy_photo_dir = APP_DIR / PHOTO_POOL_DIR.name
if not PHOTO_POOL_DIR.exists() and legacy_photo_dir.is_dir():
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as temporary_dir:
        staged_photos = Path(temporary_dir) / PHOTO_POOL_DIR.name
        staged_photos.mkdir()
        for photo in legacy_photo_dir.iterdir():
            if photo.suffix.lower() in MIME and not photo.is_symlink() and photo.is_file():
                shutil.copyfile(photo, staged_photos / photo.name)
        try:
            staged_photos.rename(PHOTO_POOL_DIR)
        except OSError:
            if not PHOTO_POOL_DIR.is_dir():
                raise
PHOTO_POOL_DIR.mkdir(exist_ok=True)
# Отдельный пул доп. фото (природа и т.п.): главное фото берётся только из PHOTO_POOL_DIR (там должно быть лицо),
# доп. фото — только отсюда. Сколько доп. фото ставить в анкету — настройка extra_photo_count (0..EXTRA_PHOTO_MAX).
EXTRA_PHOTO_POOL_DIR = DATA_DIR / "extra_photo_pool"
EXTRA_PHOTO_POOL_DIR.mkdir(exist_ok=True)
EXTRA_PHOTO_MAX = 6
# Аватар грузится с order=PHOTO_ORDER ("0"), доп. фото идут следом: 1, 2, ... НЕ проверено на сервере — по тому же
# соглашению /my-photos (avatar.order по умолчанию 0) и /upload-photo (order по умолчанию 1). Ответ сервера на каждое
# доп. фото пишется в журнал регистрации (order/id), чтобы это можно было сверить.
EXTRA_PHOTO_FIRST_ORDER = 1
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
VIDEO_POOL_DIR = Path(__file__).parent / "video_pool"
VIDEO_POOL_DIR.mkdir(exist_ok=True)
# ПОДТВЕРЖДЕНО: снято с реального запроса мобильного приложения (mitmproxy, build 2026-11-20).
# Запрос: POST /api/photo/liveness/v2, multipart с ОДНОЙ частью "data" (video/mp4, filename REC<число>.mp4),
# плюс заголовок idempotency-key: <uuid4>. Доп. полей в форме нет.
LIVENESS_PATH = "/api/photo/liveness/v2"
LIVENESS_MAX_BYTES = 50_000_000
# ПОДТВЕРЖДЕНО: снято в mitmproxy 2026-11-21 через Frida-перехват реального трафика мобильного приложения.
# POST /api/dating/action/from-search-action/ с телом {"user": "<id анкеты>", "type": 0|1}.
# type=0 — лайк, type=1 — дизлайк. Соответствие проверено вручную: оба запроса сняты в момент
# осознанного свайпа вправо/влево в приложении и сверены построчно, не угадано.
DATING_ACTION_PATH = "/api/dating/action/from-search-action/"
# ПОДТВЕРЖДЕНО: снято в mitmproxy 2026-12-24 через Frida-перехват (redirect_and_bypass.js) реального
# трафика вкладки "Likes" (входящие лайки, премиум-фича). GET отдаёт {count, results:[{id,
# user:{id,name,avatar,ages,distance,verified,compatibility,online,gender,isPremium},
# isRead,type,isSuperLike,message,isOpen,createdAt}]}. Ответный лайк — POST на DATING_RESPOND_PATH
# с телом {"user": "<id анкеты>", "type": 0} (type=0 подтверждён для лайка в ответ).
INCOMING_LIKES_PATH = "/api/dating/action/incoming/"
INCOMING_SUPER_LIKES_PATH = "/api/dating/action/incoming-super-like/"
DATING_RESPOND_PATH = "/api/dating/action/"
# Списки для кнопок взяты из ответов сервера в HAR; при отправке id сверяются с живыми списками.
INTEREST_GROUPS = {
 "Социальная активность": [
  [
   "1010901735261667334",
   "Волонтерство"
  ],
  [
   "1010901883795570699",
   "Благотворительность"
  ],
  [
   "1010902400503218186",
   "Экоактивизм"
  ],
  [
   "1010902559097028615",
   "Помощь пожилым"
  ],
  [
   "1010902697893756937",
   "Работа с детьми"
  ],
  [
   "1010902786146205697",
   "Защита животных"
  ],
  [
   "1048846444015484939",
   "Субботники"
  ],
  [
   "1048846581367406598",
   "Социальные проекты"
  ],
  [
   "1048846704971612166",
   "Образовательные проекты"
  ],
  [
   "1048846823464861706",
   "Донорство крови"
  ],
  [
   "1048846922955128836",
   "Карьерное наставничество"
  ],
  [
   "1048847032370200587",
   "Мотивационные лекции"
  ],
  [
   "1048847136946454530",
   "Помощь бездомным"
  ],
  [
   "1048847234531360770",
   "Участие в дискуссионных клубах"
  ],
  [
   "1050181294765441031",
   "Реставрация исторических памятников"
  ]
 ],
 "Спорт и активный отдых": [
  [
   "1010903038438080518",
   "Бег"
  ],
  [
   "1010903517113090054",
   "Плавание"
  ],
  [
   "1010904065047789569",
   "Йога"
  ],
  [
   "1010904526665154567",
   "Велоспорт"
  ],
  [
   "1010904705400930311",
   "Спортзал"
  ],
  [
   "1010904901343641606",
   "Лыжи"
  ],
  [
   "1010905188711497734",
   "Сноуборд"
  ],
  [
   "1010905412107206666",
   "Танцы"
  ],
  [
   "1010905654921265163",
   "Боевые искусства"
  ],
  [
   "1010906009282478082",
   "Серфинг"
  ],
  [
   "1010906166883024905",
   "Хайкинг"
  ],
  [
   "1010906384335372292",
   "Теннис"
  ],
  [
   "1010906912161693700",
   "Скалолазание"
  ],
  [
   "1048837498353287174",
   "Гольф"
  ],
  [
   "1048837613248380930",
   "Кёрлинг"
  ],
  [
   "1048837770439426058",
   "Конный спорт"
  ],
  [
   "1048837874226495496",
   "Дартс"
  ],
  [
   "1048837968004349958",
   "Гимнастика"
  ],
  [
   "1048838098489671687",
   "Парашютный спорт"
  ],
  [
   "1048838189814251521",
   "Гребля"
  ],
  [
   "1048838301663133706",
   "Подводное плавание"
  ],
  [
   "1048838398280138760",
   "Каякинг"
  ],
  [
   "1048838582739402756",
   "Бокс"
  ],
  [
   "1048838671450210315",
   "Бейсбол"
  ],
  [
   "1048838777853018121",
   "Регби"
  ],
  [
   "1048838873505562625",
   "Хоккей"
  ],
  [
   "1048839084513656833",
   "Лёгкая атлетика"
  ],
  [
   "1048839246226817026",
   "Ролики"
  ],
  [
   "1048839530890887174",
   "Велотриал"
  ],
  [
   "1048839864922898440",
   "Настольный теннис"
  ],
  [
   "1048839984907354120",
   "Пляжный волейбол"
  ],
  [
   "1048840073341370378",
   "Скейтбординг"
  ],
  [
   "1048840163854876680",
   "Скандинавская ходьба"
  ],
  [
   "1048840256940965894",
   "Бадминтон"
  ],
  [
   "1097226263167336457",
   "Футбол"
  ],
  [
   "1097232679299416072",
   "Баскетбол"
  ],
  [
   "1097234794704994313",
   "Формула-1"
  ],
  [
   "1097724965119983622",
   "Пилатес"
  ],
  [
   "1097725186525102086",
   "Стретчинг"
  ],
  [
   "1097725516979732487",
   "Картинг"
  ],
  [
   "1097812709786255370",
   "Шахматы"
  ],
  [
   "1098004323540008966",
   "Нарды"
  ],
  [
   "1098004421231149058",
   "Сапсерфинг"
  ],
  [
   "1098080563485573126",
   "Падел"
  ],
  [
   "1103185693815898122",
   "Бильярд"
  ],
  [
   "1103185778302255110",
   "Волейбол"
  ]
 ],
 "Образование и саморазвитие": [
  [
   "1010903053766819851",
   "Изучение языков"
  ],
  [
   "1010903180108824587",
   "Научные лекции"
  ],
  [
   "1010903287063248907",
   "Онлайн-курсы"
  ],
  [
   "1010903380144914442",
   "Самообразование"
  ],
  [
   "1010903476827422730",
   "Медитация"
  ],
  [
   "1010903598708195329",
   "Психология"
  ],
  [
   "1010903700893761540",
   "Философия"
  ],
  [
   "1010903798281109513",
   "История"
  ],
  [
   "1010903881942237185",
   "Технологии"
  ],
  [
   "1010904018580602882",
   "Чтение"
  ],
  [
   "1048845123448471560",
   "Ораторское искусство"
  ],
  [
   "1048845212391440392",
   "Финансовая грамотность"
  ],
  [
   "1048845352834793476",
   "Лидерские навыки"
  ],
  [
   "1048845457875206145",
   "История кино"
  ],
  [
   "1098006918748700679",
   "Нейросети"
  ],
  [
   "1098007703076143106",
   "Культура других стран"
  ],
  [
   "1098007996056698887",
   "Программирование"
  ],
  [
   "1098009167392571398",
   "Инвестиции"
  ],
  [
   "1098009398285074439",
   "Управление финансами"
  ],
  [
   "1098010994835390466",
   "Трейдинг"
  ]
 ],
 "Хобби и развлечения": [
  [
   "1010905094158680075",
   "Литература"
  ],
  [
   "1010905210941014020",
   "Видеоигры"
  ],
  [
   "1010905318983991302",
   "Настольные игры"
  ],
  [
   "1010905441840660490",
   "Путешествия"
  ],
  [
   "1010905551292792833",
   "Выращивание растений"
  ],
  [
   "1010905658919944196",
   "Рыбалка"
  ],
  [
   "1010905753889570820",
   "Прогулки с собаками"
  ],
  [
   "1010905891292512266",
   "Любитель кошек"
  ],
  [
   "1010905992692334598",
   "Автомобили и мотоциклы"
  ],
  [
   "1010906107192541194",
   "Концерты"
  ],
  [
   "1048844028771663878",
   "Караоке"
  ],
  [
   "1048844116746436610",
   "Подкасты"
  ],
  [
   "1048844458906320903",
   "Посещение музеев"
  ],
  [
   "1048844568140677128",
   "Участие в театральных постановках"
  ],
  [
   "1048844673557561351",
   "Ретро-игры"
  ],
  [
   "1048844778201513991",
   "Косплей"
  ],
  [
   "1097236122879721483",
   "Стендап"
  ],
  [
   "1097783958085271556",
   "Астрология"
  ],
  [
   "1097789349476040713",
   "Сериалы"
  ],
  [
   "1097813958000574474",
   "Моделинг"
  ],
  [
   "1097814126608449542",
   "Мода"
  ],
  [
   "1097814455352819713",
   "Диджеинг"
  ],
  [
   "1098005875588923402",
   "Встречи с друзьями"
  ],
  [
   "1098006151453016070",
   "Коллекционирование"
  ],
  [
   "1098006364001271814",
   "Керамика"
  ],
  [
   "1098006520690049026",
   "Тру-крайм"
  ],
  [
   "1098006754306064388",
   "Онлайн-шопинг"
  ],
  [
   "1098065135906193412",
   "Игра на гитаре"
  ],
  [
   "1102278660633919496",
   "Ведение блога"
  ],
  [
   "1115923811809820678",
   "LOUNGE"
  ]
 ],
 "Гастрономия": [
  [
   "1010906641335123976",
   "Приготовление блюд"
  ],
  [
   "1010906739019513858",
   "Дегустация вин"
  ],
  [
   "1010906843597176841",
   "Тур по барам"
  ],
  [
   "1010907068421144586",
   "Кофейный эксперт"
  ],
  [
   "1010907170091663367",
   "Чайные церемонии"
  ],
  [
   "1010907403828985860",
   "Вегетарианская кухня"
  ],
  [
   "1010907535142223873",
   "Ресторанный критик"
  ],
  [
   "1010907649697873926",
   "Любитель сладкого"
  ],
  [
   "1048842367667830790",
   "Любитель пиццы"
  ],
  [
   "1048842539623972866",
   "Мексиканская кухня"
  ],
  [
   "1048842658457419785",
   "Суши и роллы"
  ],
  [
   "1048843400815017995",
   "Любитель сыра"
  ],
  [
   "1048843506196709382",
   "Азиатская кухня (рамен, фо)"
  ],
  [
   "1048843601279877130",
   "Острая кухня"
  ],
  [
   "1048843700383023106",
   "Коктейли своими руками"
  ],
  [
   "1048843788995231754",
   "Кето-кухня"
  ],
  [
   "1097732456320499714",
   "Доставка еды"
  ]
 ],
 "Творчество и искусство": [
  [
   "1010907552103333897",
   "Живопись"
  ],
  [
   "1010907695278587912",
   "Фотография"
  ],
  [
   "1010907851965431814",
   "Музыка"
  ],
  [
   "1010908013444661257",
   "Пение"
  ],
  [
   "1010908248224301063",
   "Писательство"
  ],
  [
   "1010908429118734338",
   "Скульптура"
  ],
  [
   "1010908567611768840",
   "Театр"
  ],
  [
   "1010908720831397892",
   "Кино"
  ],
  [
   "1010908863665537032",
   "Рукоделие"
  ],
  [
   "1048840977801084935",
   "Иллюстрация"
  ],
  [
   "1048841062264340488",
   "Каллиграфия"
  ],
  [
   "1048841180402286594",
   "Вышивка"
  ],
  [
   "1048841281234206722",
   "Создание электронной музыки"
  ],
  [
   "1048841531146665992",
   "Дизайн интерьеров"
  ],
  [
   "1048841639437729796",
   "Графический дизайн"
  ],
  [
   "1048841723098628107",
   "Резьба по дереву"
  ],
  [
   "1048841815774363650",
   "Комиксы и манга"
  ],
  [
   "1048841935779594251",
   "Флористика"
  ],
  [
   "1048842030227324939",
   "Декорирование свечей"
  ],
  [
   "1048842122822418438",
   "Оригами"
  ],
  [
   "1097733357672693768",
   "Архитектура"
  ],
  [
   "1097812496110977035",
   "Стрит-арт"
  ],
  [
   "1098064706459959300",
   "Выставки"
  ],
  [
   "1103185905183096841",
   "Рок-музыка"
  ],
  [
   "1103186134017736712",
   "Поп-музыка"
  ],
  [
   "1103186224638361608",
   "Рэп"
  ],
  [
   "1113903967636094984",
   "Макияж"
  ]
 ]
}
LANGUAGES = [["753298335899156481", "Азербайджанский"], ["753298335914754049", "Албанский"], ["753298335928254465", "Амхарский"], ["753298335940608001", "Английский"], ["753298335953027073", "Арабский"], ["753298335970492417", "Армянский"], ["753298335984877569", "Африкаанс"], ["753298335999787009", "Белорусский"], ["753298336015220737", "Бенгальский"], ["753298336028360705", "Бирманский"], ["753298336040550401", "Болгарский"], ["753298336052674561", "Боснийский"], ["753298336068042753", "Валлийский"], ["753298336083247105", "Венгерский"], ["753298336097435649", "Вьетнамский"], ["753298336113229825", "Голландский"], ["753298336127254529", "Греческий"], ["753298336144916481", "Грузинский"], ["753298336162119681", "Гуджарати"], ["753298336188399617", "Датский"], ["753298336203833345", "Иврит"], ["753298336217792513", "Индонезийский"], ["753298336233979905", "Ирландский"], ["753298336247283713", "Итальянский"], ["753298336264192001", "Исландский"], ["753298336278642689", "Испанский"], ["753298336295059457", "Казахский"], ["753298336309313537", "Каталанский"], ["753298336322912257", "Киргизский"], ["753298336336412673", "Китайский"], ["753298336349650945", "Корейский"], ["753298336363118593", "Кхмерский"], ["753298336378126337", "Лаосский"], ["753298336394706945", "Латышский"], ["753298336409714689", "Литовский"], ["753298336424820737", "Люксембургский"], ["753298336437731329", "Малагасийский"], ["753298336450838529", "Малазийский"], ["753298336465551361", "Мальтийский"], ["753298336485310465", "Македонский"], ["753298336504643585", "Монгольский"], ["753298336517685249", "Немецкий"], ["753298336534921217", "Непальский"], ["753298336548651009", "Норвежский"], ["753298336562511873", "Пенджабский"], ["753298336578076673", "Персидский"], ["753298336592461825", "Польский"], ["753298336605634561", "Португальский"], ["753298336621527041", "Румынский"], ["753298336634404865", "Русский"], ["753298336648462337", "Сербский"], ["753298336662749185", "Сингальский"], ["753298336678182913", "Словацкий"], ["753298336690077697", "Словенский"], ["753298336701808641", "Суахили"], ["753298336715767809", "Таджикский"], ["753298336730218497", "Тайский"], ["753298336746242049", "Филиппинский"], ["753298336759578625", "Тамильский"], ["753298336772685825", "Татарский"], ["753298336786776065", "Телугу"], ["753298336799326209", "Турецкий"], ["753298336817840129", "Узбекский"], ["753298336830914561", "Украинский"], ["753298336843923457", "Урду"], ["753298336896516097", "Финский"], ["753298336957661185", "Французский"], ["753298337057603585", "Хинди"], ["753298337251459073", "Хорватский"], ["753298337451933697", "Чешский"], ["753298337651490817", "Шведский"], ["753298337851015169", "Эстонский"], ["753298338052440065", "Японский"]]
# -----------------------------------------------------------------------------------------------

AUTH_VK_PATH = "/api/auth/v2/oauth/by-token"   # прямой VK access token → JWT
AUTH_EMAIL_INIT_PATH = "/api/auth/v3/auth/init"
AUTH_EMAIL_CONFIRM_PATH = "/api/auth/v2/auth/confirm"

# Свой домен для Email-регистрации + бесплатный Cloudflare Email Routing (catch-all →
# один реальный Gmail-ящик). ПОДТВЕРЖДЕНО (2026-12-29): готовые бесплатные temp-mail
# (catchmail.io, GuerrillaMail, mail.tm) все есть в открытом чёрном списке
# disposable-email-доменов (github.com/disposable-email-domains) — Twinby банит
# такие анкеты сразу после регистрации. Свой домен в этот список не попадает.
EMAIL_REG_DOMAIN = os.environ.get("EMAIL_REG_DOMAIN", "twbreg.xyz")
EMAIL_REG_IMAP_HOST = os.environ.get("EMAIL_REG_IMAP_HOST", "imap.gmail.com")
EMAIL_REG_IMAP_USER = os.environ.get("EMAIL_REG_IMAP_USER", "")
EMAIL_REG_IMAP_PASSWORD = os.environ.get("EMAIL_REG_IMAP_PASSWORD", "")
# Личный API-токен mail.td (personal_full / "Full Account Access", mail.td/pro -> API Tokens).
# Без него provider="mailtd" у multitempmail падает на create() и регистрация тихо
# переключается на свой домен (см. _register_email_code) — не секрет, который должен
# лежать в коде или коммититься, только в переменных окружения (локально/на Northflank).
MAILTD_API_KEY = os.environ.get("MAILTD_API_KEY", "")


def _email_domains_list(settings: dict) -> list[str]:
    raw = settings.get("email_domains")
    if not isinstance(raw, list):
        return []
    out, seen = [], set()
    for d in raw:
        if not isinstance(d, str):
            continue
        d = d.strip().lstrip("@").lower()
        if d and d not in seen:
            out.append(d)
            seen.add(d)
    return out


def _email_domain_pool() -> list[str]:
    """Домены для email-регистрации — пул из Настроек (на случай если Twinby начнёт
    банить по конкретному домену, не только по спискам disposable-доменов из
    github.com/disposable-email-domains), плюс EMAIL_REG_DOMAIN как запасной вариант,
    если пул из Настроек пуст (например сразу после обновления, пока его не заполнили)."""
    domains = _email_domains_list(_load_onboarding_settings())
    return domains or [EMAIL_REG_DOMAIN]


def _email_domains_message(args) -> str | None:
    try:
        if "ed_added" in args:
            return f"Добавлено доменов: {int(args['ed_added'])}. Всего в пуле: {int(args.get('ed_total', 0))}."
    except ValueError:
        return None
    if args.get("ed_removed") == "1":
        return "Домен удалён."
    if args.get("ed_cleared") == "1":
        return "Список доменов очищен."
    return None


# Готовые бесплатные temp-mail сервисы (библиотека multitempmail) — для A/B: "custom" (свой
# домен из _email_domain_pool, через Cloudflare+IMAP) ранее тестировался и подтверждённо
# работает; catchmail.io и mail.tm подтверждённо банятся Twinby сразу (чёрный список
# disposable-доменов, 2026-12-29); mail.cx, mail.td, tempmail.lol ещё не проверялись —
# добавлены специально, чтобы можно было сравнить результат по всем сразу.
EMAIL_PROVIDER_LABELS = {
    "custom": "свой домен",
    "catchmail": "catchmail.io",
    "mailcx": "mail.cx",
    "mailtd": "mail.td",
    "mailtm": "mail.tm",
    "tempmail_lol": "tempmail.lol",
}
# Ещё 7 готовых сервисов без ключа (extra_mail_providers.py) — каждый проверен живым тестом:
# ящик создаётся, Twinby шлёт на него код (init -> 202), код читается и повторно (кнопка "Код с почты").
EMAIL_PROVIDER_LABELS.update(EXTRA_PROVIDER_LABELS)
# Алиас на реальном Gmail (EMAIL_REG_IMAP_USER): домен gmail.com не в чёрных списках disposable-почт.
# Письма читаются тем же IMAP, что и для "custom". Тест "дело в домене или в самом email-методе".
EMAIL_PROVIDER_LABELS["gmail"] = "Gmail (алиас)"
EMAIL_PROVIDER_LABELS["pool"] = "Свой ящик (IMAP)"
# Тест "банит ли Twinby все email или только некоторые": новые анкеты идут ПО КРУГУ по ещё
# не проверенным вариантам (поровну на каждый), а не случайно по всем 14 — иначе на каждый
# вариант выпадает по 1-2 анкеты и выводов не сделать. Уже проверенные и забаненные (свой домен,
# mail.td, temp-mail.io) и неработающие (catchmail, mail.tm, mail.cx, tempmail.lol) сюда не входят.
# Gmail-алиас в круг не входит: Twinby пускает только ПЕРВЫЙ алиас одного ящика (остальные - 422 EmailNotAllowed).
# Пустой список -> как раньше, случайно по всем EMAIL_PROVIDER_LABELS.
EMAIL_TEST_ROTATION = ["guerrilla", "tempmailplus", "maildrop", "tenminutemail", "dropmail", "mailnesia"]
_EMAIL_ROTATION_LOCK = threading.Lock()
_email_rotation_pos = 0


def _next_email_provider() -> str:
    global _email_rotation_pos
    if _mailbox_pool_free() > 0:         # есть свободные настоящие ящики — это самый правдоподобный вариант
        return "pool"
    rotation = [p for p in EMAIL_TEST_ROTATION if p in EMAIL_PROVIDER_LABELS]
    if not rotation:
        return random.choice(list(EMAIL_PROVIDER_LABELS))
    with _EMAIL_ROTATION_LOCK:
        choice = rotation[_email_rotation_pos % len(rotation)]
        _email_rotation_pos += 1
    return choice


IMAP_PROVIDERS = ("custom", "gmail")   # провайдеры, чьи письма лежат в нашем Gmail и читаются по IMAP


def _gmail_alias_address() -> str | None:
    """Новый уникальный адрес-алиас нашего Gmail: те же буквы, но с точками в случайных
    местах (Gmail точки игнорирует, письма всё равно приходят в тот же ящик; для коротких
    имён — +метка). None — если EMAIL_REG_IMAP_USER не gmail.com."""
    user = (EMAIL_REG_IMAP_USER or "").strip().lower()
    local, _, domain = user.partition("@")
    if domain not in ("gmail.com", "googlemail.com") or not local:
        return None
    base = local.replace(".", "").split("+")[0]
    with ACCOUNTS_LOCK:
        used = {(a.get("email") or "").strip().lower() for a in ACCOUNTS.values()}
    for _ in range(60):
        if len(base) >= 6:
            out = base[0] + "".join(("." if random.random() < 0.4 else "") + ch for ch in base[1:])
        else:
            out = f"{base}+{uuid.uuid4().hex[:8]}"
        addr = f"{out}@{domain}"
        if addr not in used and addr != user:
            return addr
    return None


def _imap_connect() -> imaplib.IMAP4_SSL:
    if not (EMAIL_REG_IMAP_USER and EMAIL_REG_IMAP_PASSWORD):
        raise RuntimeError("Не настроены EMAIL_REG_IMAP_USER/EMAIL_REG_IMAP_PASSWORD")
    conn = imaplib.IMAP4_SSL(EMAIL_REG_IMAP_HOST)
    conn.login(EMAIL_REG_IMAP_USER, EMAIL_REG_IMAP_PASSWORD)
    return conn


def _decode_mime_header(value: str) -> str:
    try:
        parts = decode_header(value or "")
    except Exception:
        return value or ""
    out = []
    for part, enc in parts:
        if isinstance(part, bytes):
            try:
                out.append(part.decode(enc or "utf-8", errors="replace"))
            except Exception:
                out.append(part.decode("utf-8", errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def _email_message_body(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() in ("text/plain", "text/html") and not part.get_filename():
                try:
                    payload = part.get_payload(decode=True)
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace") if payload else ""
                except Exception:
                    continue
        return ""
    try:
        payload = msg.get_payload(decode=True)
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace") if payload else ""
    except Exception:
        return ""


def _imap_find_code_for(address: str) -> dict | None:
    """Ищет самое свежее письмо, адресованное на address (все письма с домена
    EMAIL_REG_DOMAIN падают через catch-all в один Gmail-ящик, различаем их по
    заголовку To — Cloudflare Email Routing пересылает оригинальные заголовки),
    и вытаскивает код через extract_otp (тот же парсер, что раньше для catchmail)."""
    conn = _imap_connect()
    try:
        conn.select('"[Gmail]/All Mail"', readonly=True)
        typ, data = conn.search(None, "TO", f'"{address}"')
        if typ != "OK" or not data or not data[0]:
            return None
        ids = data[0].split()
        for msg_id in reversed(ids[-15:]):
            typ, msg_data = conn.fetch(msg_id, "(RFC822)")
            if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            msg = email_lib.message_from_bytes(msg_data[0][1])
            body = _email_message_body(msg)
            code = extract_otp(body)
            if code:
                return {"code": code, "subject": _decode_mime_header(msg.get("Subject", "")),
                        "received_at": msg.get("Date", "")}
        return None
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _imap_wait_for_code(address: str, timeout: float = 180.0, interval: float = 5.0) -> dict | None:
    deadline = time.time() + timeout
    while True:
        found = _imap_find_code_for(address)
        if found:
            return found
        if time.time() >= deadline:
            return None
        time.sleep(interval)


# ───── Пул реальных ящиков (Gmail/Outlook/Яндекс/Mail.ru…) ─────
# ПОДТВЕРЖДЕНО тестом (2026-12-30): Twinby банит анкеты на одноразовых сервисах и на своём домене
# (9 из 9), а анкета на настоящем Gmail прошла. Поэтому — обычные ящики: каждый ящик = одна
# анкета, код читается по IMAP самого ящика (логин/пароль или пароль приложения).
_MAILBOX_POOL_LOCK = threading.Lock()
_IMAP_HOSTS = {
    "gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com",
    "outlook.com": "outlook.office365.com", "hotmail.com": "outlook.office365.com",
    "live.com": "outlook.office365.com", "msn.com": "outlook.office365.com",
    "yandex.ru": "imap.yandex.ru", "yandex.com": "imap.yandex.ru", "ya.ru": "imap.yandex.ru",
    "yandex.ua": "imap.yandex.ru", "yandex.kz": "imap.yandex.ru", "yandex.by": "imap.yandex.ru",
    "mail.ru": "imap.mail.ru", "inbox.ru": "imap.mail.ru", "list.ru": "imap.mail.ru", "bk.ru": "imap.mail.ru",
    "rambler.ru": "imap.rambler.ru", "yahoo.com": "imap.mail.yahoo.com",
    "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com",
    "gmx.com": "imap.gmx.com", "gmx.net": "imap.gmx.net", "web.de": "imap.web.de",
    "aol.com": "imap.aol.com", "zoho.com": "imap.zoho.com",
}


def _imap_host_for(address: str) -> str:
    domain = (address or "").rsplit("@", 1)[-1].strip().lower()
    return _IMAP_HOSTS.get(domain) or (f"imap.{domain}" if domain else "")


def _mailbox_pool_file() -> Path:
    return SETTINGS_FILE.parent / "mailbox_pool.json"


def _mailbox_pool_load() -> list[dict]:
    try:
        data = json.loads(_mailbox_pool_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in data if isinstance(r, dict) and r.get("email")] if isinstance(data, list) else []


def _mailbox_pool_save(rows: list[dict]) -> None:
    _write_json(_mailbox_pool_file(), rows)


def _mailbox_pool_stats() -> dict:
    rows = _mailbox_pool_load()
    used = sum(1 for r in rows if r.get("used"))
    bad = sum(1 for r in rows if r.get("bad"))
    return {"total": len(rows), "free": sum(1 for r in rows if not r.get("used") and not r.get("bad")),
            "used": used, "bad": bad}


def _mailbox_pool_free() -> int:
    return _mailbox_pool_stats()["free"]


def _mailbox_pool_add(text: str) -> tuple[int, int]:
    """Строки "email:пароль" или "email:пароль|imap.хост" (хост по домену определяется сам).
    Повторы email пропускаются. → (добавлено, всего)."""
    with _MAILBOX_POOL_LOCK:
        rows = _mailbox_pool_load()
        seen = {r["email"].lower() for r in rows}
        added = 0
        for line in (text or "").splitlines():
            line = line.strip()
            if not line or "@" not in line:
                continue
            host = ""
            if "|" in line:
                line, host = line.rsplit("|", 1)
                host = host.strip()
            m = re.match(r"^\s*([^\s:;,|]+@[^\s:;,|]+)\s*[:;,|\s]\s*(.+?)\s*$", line)
            if not m:
                continue
            addr, password = m.group(1).strip().lower(), m.group(2)
            if addr in seen:
                continue
            seen.add(addr)
            rows.append({"email": addr, "password": password, "host": host or _imap_host_for(addr),
                         "used": False, "bad": False, "note": ""})
            added += 1
        if added:
            _mailbox_pool_save(rows)
        return added, len(rows)


def _mailbox_pool_take() -> dict | None:
    """Берёт следующий свободный ящик и сразу помечает использованным (один ящик = одна анкета)."""
    with _MAILBOX_POOL_LOCK:
        rows = _mailbox_pool_load()
        for r in rows:
            if not r.get("used") and not r.get("bad"):
                r["used"] = True
                r["taken_at"] = datetime.now().isoformat(timespec="seconds")
                _mailbox_pool_save(rows)
                return dict(r)
    return None


def _mailbox_pool_mark(address: str, note: str, bad: bool = False) -> None:
    with _MAILBOX_POOL_LOCK:
        rows = _mailbox_pool_load()
        for r in rows:
            if r["email"].lower() == (address or "").lower():
                r["note"] = note[:200]
                if bad:
                    r["bad"] = True
        _mailbox_pool_save(rows)


_IMAP_FOLDERS = ("INBOX", "[Gmail]/Spam", "Spam", "Junk", "Junk E-mail", "Bulk Mail", "Спам", "Нежелательная почта")


def _mailbox_imap_find_code(host: str, user: str, password: str) -> dict | None:
    """Самый свежий код Twinby в ящике (входящие, затем папки спама). Исключения (неверный
    логин и т.п.) не глотаются — вызывающий решает, повторять или сдаваться."""
    conn = imaplib.IMAP4_SSL(host, 993, timeout=25)
    try:
        conn.login(user, password)
        for folder in _IMAP_FOLDERS:
            try:
                typ, _ = conn.select(f'"{folder}"', readonly=True)
            except Exception:
                continue
            if typ != "OK":
                continue
            typ, data = conn.search(None, "ALL")
            if typ != "OK" or not data or not data[0]:
                continue
            for msg_id in reversed(data[0].split()[-12:]):
                typ, msg_data = conn.fetch(msg_id, "(RFC822)")
                if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                msg = email_lib.message_from_bytes(msg_data[0][1])
                sender = _decode_mime_header(msg.get("From", "")).lower()
                subject = _decode_mime_header(msg.get("Subject", ""))
                if "twinby" not in sender and "twinby" not in subject.lower():
                    continue
                code = extract_otp(_email_message_body(msg)) or extract_otp(subject)
                if code:
                    return {"code": code, "subject": subject, "received_at": msg.get("Date", ""),
                            "folder": folder}
        return None
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def _pool_wait_for_code(box: dict, timeout: float, interval: float = 5.0) -> tuple[dict | None, str]:
    """→ (письмо с кодом | None, причина неудачи). timeout<=0 — одна проверка. Ошибка входа
    (неверный пароль / IMAP выключен) — сразу, без ожидания таймаута."""
    host = box.get("host") or _imap_host_for(box.get("email", ""))
    deadline = time.time() + max(timeout, 0)
    last_err = ""
    while True:
        try:
            found = _mailbox_imap_find_code(host, box["email"], box.get("password", ""))
            if found:
                return found, ""
            last_err = "письма с кодом нет"
        except imaplib.IMAP4.error as exc:
            msg = str(exc)[:160]
            if any(k in msg.upper() for k in ("AUTH", "LOGIN", "CREDENTIAL", "PASSWORD", "DISABLED", "NOT ENABLED")):
                return None, f"IMAP вход не удался ({host}): {msg}"
            last_err = f"IMAP: {msg}"
        except Exception as exc:
            last_err = f"IMAP {host}: {type(exc).__name__}: {str(exc)[:100]}"
        if time.time() >= deadline:
            return None, last_err
        time.sleep(interval)


def _pool_message(args) -> str | None:
    try:
        if "mp_added" in args:
            return f"Добавлено ящиков: {int(args['mp_added'])}. Всего в пуле: {int(args.get('mp_total', 0))}."
    except ValueError:
        return None
    if args.get("mp_cleared") == "1":
        return "Пул ящиков очищен."
    if args.get("mp_cleared") == "used":
        return "Использованные ящики удалены."
    return None


def _find_account_by_email(email: str) -> dict | None:
    """Анкета по email (без разбора регистра) — нужна, чтобы по одному адресу
    узнать, через какой провайдер его создавали (_register_email_code) и какие
    у него token/password для повторного подключения к ящику."""
    email = (email or "").strip().lower()
    if not email:
        return None
    with ACCOUNTS_LOCK:
        for account in ACCOUNTS.values():
            if (account.get("email") or "").strip().lower() == email:
                return account
    return None


def _provider_find_code_for(email: str, provider: str, token: str = "", password: str = "") -> dict | None:
    """Аналог _imap_find_code_for, но для ящика на готовом temp-mail сервисе
    (не "custom"): письмо лежит не в нашем Gmail, а у самого сервиса — подключаемся
    обратно к уже созданному ящику по сохранённым token/password и смотрим письма,
    самое свежее с кодом."""
    mtm_kw: dict = {"timeout": 20}
    if provider == "mailtd" and MAILTD_API_KEY:
        mtm_kw["api_key"] = MAILTD_API_KEY
    try:
        mailbox = TempMailClient(provider=provider, **mtm_kw).mailbox(
            email, token=token or None, password=password or None)
        messages = list(mailbox.messages())
    except Exception:
        return None
    messages.sort(key=lambda m: getattr(m, "created_at", None) or 0, reverse=True)
    for summary in messages:
        try:
            full = mailbox.message(summary.id)
        except Exception:
            full = summary
        body = full.body_text or full.body_html or ""
        code = extract_otp(body) if body else None
        if not code and full.subject:
            code = extract_otp(full.subject)
        if code:
            return {"code": code, "subject": full.subject or "",
                    "received_at": str(full.created_at or "")}
    return None


def _find_code_for_email(email: str, timeout: float = 0.0, interval: float = 5.0) -> dict | None:
    """Единая точка проверки кода из письма — что для "Код с почты" в карточке
    анкеты (timeout=0, разовая проверка), что для /api/downloader/email-code
    (timeout>0, поллинг): "custom" (свой домен) — через IMAP как раньше, любой
    другой email_provider — через multitempmail с сохранёнными у анкеты
    token/password (см. _register_email_code). Анкета не найдена по email (старая
    запись без email_provider, или это вообще не наш email) — считаем custom/IMAP,
    как было до provider-пула."""
    account = _find_account_by_email(email)
    provider = (account or {}).get("email_provider") or "custom"
    if provider in IMAP_PROVIDERS:
        if timeout <= 0:
            return _imap_find_code_for(email)
        return _imap_wait_for_code(email, timeout=timeout, interval=interval)
    token = (account or {}).get("email_token") or ""
    password = (account or {}).get("email_password") or ""
    if provider == "pool":        # свой ящик: host лежит в email_token, пароль — в email_password
        box = {"email": email, "host": token, "password": password}
        found, _err = _pool_wait_for_code(box, max(timeout, 0.0), interval)
        return found
    if timeout <= 0:
        return _provider_find_code_for(email, provider, token, password)
    deadline = time.time() + timeout
    while True:
        found = _provider_find_code_for(email, provider, token, password)
        if found:
            return found
        if time.time() >= deadline:
            return None
        time.sleep(interval)
DATING_SEARCH_PATH = "/api/users/search/?size=100"  # GET → список анкет для свайпа; 100 — подтверждённый максимум
# сервера (size=150 отвечает 400 "The size must not exceed 100"); на size=50 часть
# кандидатов (в т.ч. самых свежих по регистрации) сервер просто не отдаёт за пачку.
USERS_PUBLIC_PATH = "/api/users/{uid}/"           # GET → публичный профиль по ID

# Чаты/мэтчи — все 3 эндпоинта подтверждены реальным трафиком через mitmproxy
# 2026-11-23 (Frida-редирект на этом же билде Twinby):
CHATS_LIST_PATH = "/api/chats/list/"              # GET ?size=&page= → {count,next,previous,results:[{id,interlocutor,lastMessage:{ownerId,...},unreadMessagesCount,...}]}
CHAT_MESSAGES_PATH_TMPL = "/api/chats/chat/{chat_id}/message/"  # GET ?page=&size= → история; POST {id(uuid),text,attaches:[]} → отправка (201)
# Снято через Frida-перехват 2026-11-26: мэтчи без переписки ("New matches" в
# приложении) НЕ попадают в CHATS_LIST_PATH вообще (проверено — список из
# CHATS_LIST_PATH пустых чатов не содержит). Они отдаются отдельным
# эндпоинтом ниже, формат ответа такой же (results[]), но без lastMessage —
# вместо него есть interlocutor/compatibility/distance/isNew.
EMPTY_CHATS_PATH = "/api/chats/chat/empty/v2/"   # GET ?size=&page= → {count,newEmptyChats,results:[{id,createdAt,interlocutor,compatibility,distance,isNew}]}
# Удаление чата — подтверждено трафиком пользователя 2026-12-17 (mitmproxy/Reqable):
# DELETE .../api/chats/chat/{id}/ → 204 No Content.
CHAT_DELETE_PATH_TMPL = "/api/chats/chat/{chat_id}/"

# Хранилище аккаунтов — файл, переживает рестарт. Формат: {label: {vk_token, jwt, user_id, name}}
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
# Лог момента регистрации нового аккаунта (ID + точное UTC-время ответа /api/auth/v2/oauth/by-token,
# когда Twinby впервые создаёт учётку). Нужен, чтобы по паре (user_id, время) разгадать формат ID Twinby
# (похоже на Snowflake — число растёт со временем) для оценки даты регистрации чужих анкет.
REGISTRATION_ID_LOG_FILE = DATA_DIR / "registration_id_log.jsonl"


def _log_registration_id(user_id: str, name: str = "", source: str = "") -> None:
    if not user_id:
        return
    now = datetime.now(timezone.utc)
    entry = {"user_id": user_id, "name": name, "source": source, "registered_at_utc": now.isoformat()}
    print(f"[REG-ID] {entry['registered_at_utc']} user_id={user_id} name={name!r} source={source}", flush=True)
    try:
        with open(REGISTRATION_ID_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[REG-ID] не удалось записать лог: {exc}", flush=True)


# Грубая калибровка "возраст анкеты Twinby по её числовому id" (id похож на Snowflake —
# растёт почти линейно со временем создания). Калибровка по двум точкам из
# registration_id_log.jsonl, разнесённым всего на ~2.3 минуты — точность низкая
# (ошибка могла быть ~78% против стандартного Snowflake-сдвига на 22 бита), но
# направление и порядок величины верные. Обновить тут числа при появлении анкеров,
# разнесённых на часы/дни — так шум от нижних битов id станет пренебрежимо мал.
_TWINBY_REG_ANCHOR_ID = 1239722841663635457
_TWINBY_REG_ANCHOR_TS_MS = 1798403788858  # 2026-12-27T20:36:28.858593+00:00
_TWINBY_REG_RATE_PER_MS = 3295356.16  # единиц id в 1 мс реального времени


def _twinby_estimated_days_since_registration(user_id) -> float | None:
    """Грубая оценка "сколько дней назад зарегана" анкета Twinby по её id.
    None — если id не распарсился. Отрицательное значение — анкета новее опорной
    точки (точно свежая)."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    delta_ms = (_TWINBY_REG_ANCHOR_ID - uid) / _TWINBY_REG_RATE_PER_MS
    return delta_ms / 86_400_000


def _preset_max_reg_age_days(preset_cfg: dict) -> float:
    """0/отсутствует/некорректно — фильтр выключен (вернёт 0)."""
    try:
        value = float(preset_cfg.get("like_max_reg_age_days") or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if value > 0 else 0.0


TRAFFIK_ROSTER = TraffikRoster(DATA_DIR)
# Время работы лайкинга/рассылки уходит в Traffik (work_record) из этого процесса — вкладка Traffik не нужна.
TRAFFIK_WORK = TraffikWorkClock(DATA_DIR)
# Telegram-бот для отчётов/алертов: токен и id чатов — в telegram_config.json рядом
# с остальными данными (или в переменной окружения TELEGRAM_BOT_TOKEN на Northflank).
TELEGRAM_BOT = TelegramBot(DATA_DIR, token=os.environ.get("TELEGRAM_BOT_TOKEN"))
# Публичный HTTPS-адрес этого сервиса (нужен, чтобы повесить на бота кнопку
# меню с Mini App — Telegram открывает её по прямой ссылке). На Northflank
# берём известный адрес по умолчанию, но можно переопределить переменной окружения.
TELEGRAM_APP_PUBLIC_URL = os.environ.get("TELEGRAM_APP_PUBLIC_URL", "").strip() or (
    "https://site--twinbybycrowley--tbj8qhhhr2h7.code.run" if ON_NORTHFLANK else ""
)
SETTINGS_FILE = DATA_DIR / "onboarding_settings.json"
# Пул сырых VK access token'ов, вставленных в Настройках списком. Формат: список
# {"token": str, "used": bool, "user_id": str, "name": str, "error": str|None}.
# Регистрация (вкладка Пресеты) берёт отсюда неиспользованные токены и превращает их
# в Twinby-аккаунты (JWT) через тот же /api/auth/v2/oauth/by-token, что уже подтверждён
# рабочим в этом инструменте (AUTH_VK_PATH ниже).
VK_POOL_FILE = DATA_DIR / "vk_pool.json"

FEED_GENDERS = {"n": "Мужчины и женщины", "f": "Только женщины", "m": "Только мужчины"}
SETTING_TEXT_FIELDS = ("name", "birthday", "gender", "filter_gender", "target_id", "interview_id", "about", "height",
                      "city_id", "city_name", "religion_id", "education", "children", "alcohol", "smoking",
                      "age_min", "age_max", "height_min", "height_max")

def _load_onboarding_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("cities"), list):
        names = (canonical_city_name(name) for name in data["cities"] if isinstance(name, str))
        data["cities"] = list(dict.fromkeys(names))
    return data

def _write_json(path: Path, data: dict | list) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temp = Path(file.name)
            file.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _save_onboarding_settings(data: dict) -> None:
    _write_json(SETTINGS_FILE, data)

def _load_accounts() -> dict:
    try:
        accounts = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot read saved accounts from {ACCOUNTS_FILE}") from exc
    if not isinstance(accounts, dict) or any(not isinstance(account, dict) for account in accounts.values()):
        raise RuntimeError(f"Invalid account records in {ACCOUNTS_FILE}")
    return accounts

def _save_accounts(data: dict):
    with ACCOUNTS_LOCK:
        snapshot = {label: acc.copy() for label, acc in data.copy().items()}
        _write_json(ACCOUNTS_FILE, snapshot)

ACCOUNTS: dict[str, dict] = _load_accounts()
if ON_NORTHFLANK:
    print(f"Northflank: loaded {len(ACCOUNTS)} account records from {ACCOUNTS_FILE}", flush=True)
ACCOUNTS_LOCK = threading.RLock()


def _sync_traffik_premium(links: dict[str, str], marks: set[tuple[str, str]],
                          emails: dict[tuple[str, str], str], token: str) -> None:
    """Reflect Traffik Premium and subscription email on saved Twinby accounts."""
    with ACCOUNTS_LOCK:
        updates = {}
        for label, account in ACCOUNTS.items():
            preset = account.get("preset")
            worker_id = links.get(normalized_name(preset)) if isinstance(preset, str) else None
            if not worker_id:
                continue
            key = (worker_id, soft_profile_id(label, account, token))
            premium = key in marks
            email = emails.get(key, "")
            if account.get("premium") is not premium or account.get("subscription_email", "") != email:
                updates[label] = {**account, "premium": premium, "subscription_email": email}
        if updates:
            _save_accounts({**ACCOUNTS, **updates})
            for label, record in updates.items():
                ACCOUNTS[label].update(premium=record["premium"], subscription_email=record["subscription_email"])


TRAFFIK_ROSTER.on_premium_sync = _sync_traffik_premium
ACCOUNT_PROXY_CHANGED = threading.Condition(ACCOUNTS_LOCK)
ACCOUNT_STAT_FIELDS = ("likes_done", "skips_done", "messages_sent")
ACCOUNT_IMPORT_LOCK = threading.Lock()
BULK_REGISTER_JOB_LOCK = threading.Lock()
BULK_REGISTER_JOB: dict | None = None  # {"id","done","log","result"} — одна активная задача
# Та же задача (один и тот же dict, мутации видны через обе ссылки) ещё и по имени пресета —
# чтобы лог последней регистрации пресета не терялся, когда стартует регистрация ДРУГОГО
# пресета (раньше BULK_REGISTER_JOB был единственным и затирался), и чтобы при открытии
# пресета (даже после перезагрузки страницы) можно было показать его последний прогон,
# завершённый он или нет.
BULK_REGISTER_JOBS_BY_PRESET: dict[str, dict] = {}
ACCOUNT_BLOCKED_MESSAGE = "Анкета заблокирована."
ACCOUNT_MODERATION_CHECK_INTERVAL = 600
ACCOUNT_MODERATION_CHECKS: dict[str, tuple[int, float]] = {}
ACCOUNT_MODERATION_LOCKS = {}
ACCOUNT_REFRESH_LOCKS = {}


def _preset_number_owner(account: dict) -> str | None:
    return account.get("preset") or account.get("previous_preset")


def _assign_preset_numbers(accounts: dict[str, dict]) -> bool:
    used: dict[str, set[int]] = {}
    unnumbered = []
    # Preserve the order previously shown by /api/accounts for existing presets.
    for label in sorted(accounts):
        account = accounts[label]
        preset = _preset_number_owner(account)
        if not isinstance(preset, str) or not preset:
            continue
        numbers = used.setdefault(preset, set())
        number = account.get("preset_number")
        if type(number) is int and number > 0 and number not in numbers:
            numbers.add(number)
        else:
            unnumbered.append((account, preset))

    next_numbers = {preset: max(numbers, default=0) + 1 for preset, numbers in used.items()}
    for account, preset in unnumbered:
        account["preset_number"] = next_numbers[preset]
        next_numbers[preset] += 1
    return bool(unnumbered)


def _add_preset_account(base_label: str, account: dict) -> str:
    with ACCOUNTS_LOCK:
        label = base_label
        suffix = 2
        while label in ACCOUNTS:
            label = f"{base_label}_{suffix}"
            suffix += 1
        preset = account["preset"]
        numbers = (other["preset_number"] for other in ACCOUNTS.values()
                   if _preset_number_owner(other) == preset)
        account["preset_number"] = max(numbers, default=0) + 1
        ACCOUNTS[label] = account
    return label


def _remove_saved_account(label: str, *, preset: str | None = None) -> bool:
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return False
        if preset is not None and account.get("preset") != preset:
            raise ValueError("Анкета больше не входит в этот пресет.")
        remaining = ACCOUNTS.copy()
        del remaining[label]
        _save_accounts(remaining)
        del ACCOUNTS[label]
    return True


def _profile_moderation_status(profile: object) -> int | None:
    status = profile.get("moderationStatus") if isinstance(profile, dict) else None
    return status if type(status) is int and status in (0, 1, 2, ACCOUNT_MODERATION_BLOCKED) else None


def _account_is_blocked(account: dict) -> bool:
    return account.get("moderation_status") == ACCOUNT_MODERATION_BLOCKED


def _profile_name(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _account_display_name(account: dict, fallback: str = "Аккаунт") -> str:
    name = _profile_name(account.get("profile_name"))
    if name:
        return name
    if _account_is_blocked(account):
        return "Имя анкеты не сохранено"
    return account.get("name") or account.get("preset") or fallback


def _save_account_profile_name(label: str, account: dict, name: str) -> bool:
    with ACCOUNTS_LOCK:
        if ACCOUNTS.get(label) is not account:
            return False
        if account.get("profile_name") != name:
            _save_accounts({**ACCOUNTS, label: {**account, "profile_name": name}})
            account["profile_name"] = name
        return True


def _remember_account_blocked(label: str, account: dict) -> None:
    with ACCOUNTS_LOCK:
        if ACCOUNTS.get(label) is not account or _account_is_blocked(account):
            return
        account["moderation_status"] = ACCOUNT_MODERATION_BLOCKED
        try:
            _save_accounts(ACCOUNTS)
        except OSError:
            app.logger.exception("Не удалось сохранить блокировку анкеты.")


def _record_account_profile(label: str, account: dict, token: str | None, profile: object,
                            previous_name: str | None) -> None:
    if not isinstance(profile, dict):
        return
    with ACCOUNTS_LOCK:
        if ACCOUNTS.get(label) is not account or account.get("jwt") != token or _account_is_blocked(account):
            return
        known_id, profile_id = account.get("user_id"), profile.get("id")
        if known_id and profile_id and str(known_id) != str(profile_id):
            return
        name = _profile_name(profile.get("name"))
        update = {}
        if name and account.get("profile_name") == previous_name and name != previous_name:
            update["profile_name"] = name
        birthday = profile_birthday(profile.get("birthday"))
        if birthday and account.get("profile_birthday") != birthday:
            update["profile_birthday"] = birthday
        age = profile.get("age")
        if type(age) is int and 18 <= age <= 120 and not birthday and account.get("profile_age") != age:
            update["profile_age"] = age
        if _profile_moderation_status(profile) == ACCOUNT_MODERATION_BLOCKED:
            update["moderation_status"] = ACCOUNT_MODERATION_BLOCKED
        if update:
            account.update(update)
            try:
                _save_accounts(ACCOUNTS)
            except OSError:
                app.logger.exception("Не удалось сохранить данные профиля Twinby.")


def _check_account_blocked(label: str, account: dict) -> bool:
    if _account_is_blocked(account):
        return True
    last = ACCOUNT_MODERATION_CHECKS.get(label)
    if last and last[0] == id(account) and time.monotonic() < last[1]:
        return False
    with ACCOUNTS_LOCK:
        lock = ACCOUNT_MODERATION_LOCKS.setdefault(label, threading.Lock())
    with lock:
        if _account_is_blocked(account):
            return True
        last = ACCOUNT_MODERATION_CHECKS.get(label)
        if last and last[0] == id(account) and time.monotonic() < last[1]:
            return False
        token = account.get("jwt")
        if ACCOUNTS.get(label) is not account or not token:
            return False
        previous_name = account.get("profile_name")
        try:
            with httpx.Client(
                base_url=tw.BASE, timeout=10, proxy=_normalize_proxy(account.get("proxy") or "") or None,
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Authorization": f"{tw.AUTH_SCHEME} {token}", **tw.ORIGIN_HEADERS},
            ) as client:
                response = client.get(tw.API["me"])
                if response.is_success:
                    _record_account_profile(label, account, token, response.json(), previous_name)
        except (httpx.RequestError, httpx.InvalidURL, OSError, ValueError, ImportError):
            pass
        ACCOUNT_MODERATION_CHECKS[label] = (id(account), time.monotonic() + ACCOUNT_MODERATION_CHECK_INTERVAL)
        return _account_is_blocked(account)


def _single_account_import(handler):
    @wraps(handler)
    def run(*args, **kwargs):
        if not ACCOUNT_IMPORT_LOCK.acquire(blocking=False):
            return jsonify(ok=True, running=True)
        try:
            return handler(*args, **kwargs)
        finally:
            ACCOUNT_IMPORT_LOCK.release()

    return run


def _find_saved_account(*, user_id="", vk_token="", vk_id="", jwt=""):
    with ACCOUNTS_LOCK:
        accounts = ACCOUNTS.copy()
        for field, value in (("user_id", user_id), ("vk_token", vk_token), ("vk_id", vk_id), ("jwt", jwt)):
            wanted = str(value or "").strip()
            if wanted:
                match = next(((label, account) for label, account in accounts.items()
                              if str(account.get(field) or "").strip() == wanted), None)
                if match is not None:
                    return match
    return None


def _blocked_saved_jwt(token: str) -> bool:
    match = _find_saved_account(jwt=token)
    return bool(match and _account_is_blocked(match[1]))


def _saved_account_result(match) -> dict:
    label, account = match
    return {"ok": True, "existing": True, "label": label, "name": _account_display_name(account),
            "user_id": account.get("user_id", ""), "preset": account.get("preset", ""),
            "city": account.get("city", "")}


def _increment_account_stat(label: str, acc: dict, field: str, tee, *,
                            timings: PresetTimings, amount: int = 1) -> None:
    started = time.perf_counter()
    save_error = None
    try:
        with ACCOUNTS_LOCK:
            if ACCOUNTS.get(label) is not acc:
                return
            acc[field] = (acc.get(field) or 0) + amount
            _save_accounts(ACCOUNTS)
    except OSError as exc:
        save_error = exc
    timings.record_save((time.perf_counter() - started) * 1000)
    if save_error is not None:
        tee(f"Не удалось сохранить статистику аккаунта: {save_error}")


def _load_vk_pool() -> list[dict]:
    if VK_POOL_FILE.exists():
        try:
            data = json.loads(VK_POOL_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def _save_vk_pool(data: list[dict]) -> None:
    _write_json(VK_POOL_FILE, data)


VK_POOL: list[dict] = _load_vk_pool()

# ---- Дневная статистика по пресетам (вкладка «Статистика») --------------------------------
# Файл: {"18.12.2026": {"мамфик": {"likes": 0, "skips": 0, "messages_sent": 0,
#                                  "registered": 0, "like_active_sec": 0.0, "broadcast_active_sec": 0.0}}}
DAILY_STATS_FILE = DATA_DIR / "daily_stats.json"
_DAILY_STATS_LOCK = threading.Lock()


def _today_key() -> str:
    return datetime.now().strftime("%d.%m.%Y")


_ACTIVITY_LOCK = threading.Lock()
_LAST_ACTIVITY_TS = time.time()


def _mark_activity() -> None:
    """Отмечает, что сейчас реально что-то происходит (лайк/скип/сообщение/регистрация
    или старт фоновой задачи) — используется сторожем простоя (_idle_nudge_loop), чтобы
    понять, сколько времени прошло с последнего раза, когда лился трафик."""
    global _LAST_ACTIVITY_TS
    with _ACTIVITY_LOCK:
        _LAST_ACTIVITY_TS = time.time()


def _bump_daily_stat(preset: str | None, field: str, amount: float = 1) -> None:
    """Прибавляет значение в дневную статистику пресета. Вызывается из уже существующих мест,
    где и так инкрементится статистика аккаунта (likes_done/skips_done/messages_sent), плюс из
    _run_job() — там это просто таймер (старт/стоп по времени выполнения фоновой задачи
    лайкинга/рассылки для пресета), без какого-либо вывода — только копится в DAILY_STATS_FILE."""
    _mark_activity()
    preset = (preset or "").strip() or "без пресета"
    with _DAILY_STATS_LOCK:
        try:
            data = json.loads(DAILY_STATS_FILE.read_text(encoding="utf-8")) if DAILY_STATS_FILE.exists() else {}
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        day = data.setdefault(_today_key(), {})
        if not isinstance(day, dict):
            day = data[_today_key()] = {}
        bucket = day.setdefault(preset, {})
        if not isinstance(bucket, dict):
            bucket = day[preset] = {}
        bucket[field] = (bucket.get(field) or 0) + amount
        _write_json(DAILY_STATS_FILE, data)


def _load_daily_stats() -> dict:
    try:
        data = json.loads(DAILY_STATS_FILE.read_text(encoding="utf-8")) if DAILY_STATS_FILE.exists() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _vk_pool_stats() -> dict:
    total = len(VK_POOL)
    used = sum(1 for t in VK_POOL if t.get("used"))
    return {"total": total, "used": used, "available": total - used}


def _parse_vk_pool_line(line: str) -> dict:
    """Формат строки: id:pass:token (как в пуле GitHub-версии сайта). id/pass
    сейчас НЕ используются для регистрации (регаем только по готовому
    vk_token через AUTH_VK_PATH) — держим их просто для совместимости формата
    и на случай если потом добавим вход по логину+паролю.
    Также понимает старые строки "только токен" (для уже добавленных ранее)."""
    line = line.strip().strip('"\'')
    parts = line.split(":")
    if len(parts) >= 3:
        return {"id": parts[0], "pass": parts[1], "token": ":".join(parts[2:])}
    if len(parts) == 2:
        return {"id": parts[0], "pass": "", "token": parts[1]}
    return {"id": "", "pass": "", "token": line}


# ---- Прокси-пул: ip:port:user:pass построчно, round-robin, прокси закрепляется
# за аккаунтом НАВСЕГДА (сохраняется в accounts.json и переиспользуется для
# всех дальнейших действий этого аккаунта — свайпы/лайки/профиль). ------------
PROXY_POOL_FILE = DATA_DIR / "proxy_pool.json"


def _load_proxy_pool() -> list[str]:
    if PROXY_POOL_FILE.exists():
        try:
            data = json.loads(PROXY_POOL_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []
    return []


def _save_proxy_pool(data: list[str]) -> None:
    _write_json(PROXY_POOL_FILE, data)


PROXY_POOL: list[str] = _load_proxy_pool()
_proxy_pool_lock = threading.RLock()
_proxy_rr_index = 0


def _normalize_proxy(raw: str) -> str:
    """ip:port:user:pass -> http://user:pass@ip:port. Уже готовый http(s)/socks — как есть."""
    raw = raw.strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://") or raw.startswith("socks"):
        return raw
    parts = raw.split(":")
    if len(parts) >= 4:
        ip, port, user = parts[0], parts[1], parts[2]
        pwd = ":".join(parts[3:])
        return f"http://{user}:{pwd}@{ip}:{port}"
    if len(parts) == 2:
        return f"http://{parts[0]}:{parts[1]}"
    return raw


def _get_next_proxy() -> str:
    """Round-robin: следующий (нормализованный) прокси из пула, или '' если пуст."""
    global _proxy_rr_index
    with _proxy_pool_lock:
        if not PROXY_POOL:
            return ""
        raw = PROXY_POOL[_proxy_rr_index % len(PROXY_POOL)]
        _proxy_rr_index += 1
    return _normalize_proxy(raw)


def _pick_replacement_proxy(current: str) -> str:
    """Следующий прокси из пула. Если в пуле больше одного — не тот, что уже стоит на аккаунте."""
    current_norm = _normalize_proxy(current) if isinstance(current, str) else ""
    chosen = ""
    with _proxy_pool_lock:
        for _ in range(len(PROXY_POOL)):
            chosen = _get_next_proxy()
            if chosen and chosen != current_norm:
                return chosen
    return chosen


def _proxy_pool_stats() -> dict:
    with _proxy_pool_lock:
        return {"total": len(PROXY_POOL)}


def _proxy_for_jwt(jwt_token: str) -> str:
    """Прокси, закреплённый за аккаунтом (по совпадению JWT) при регистрации."""
    for acc in ACCOUNTS.values():
        if acc.get("jwt") == jwt_token:
            return acc.get("proxy", "") or ""
    return ""


# ---- История рассылки по ID чата и собеседника. -----------------------------
MESSAGED_CHATS_FILE = DATA_DIR / "messaged_chats.json"
_messaged_chats_lock = threading.Lock()


def _load_messaged_chats() -> dict:
    try:
        data = json.loads(MESSAGED_CHATS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Некорректный файл истории сообщений.")
    return data


def _save_messaged_chats(data: dict) -> None:
    _write_json(MESSAGED_CHATS_FILE, data)


MESSAGED_CHATS: dict = _load_messaged_chats()
MESSAGED_RECIPIENTS = {
    entry["recipient_id"] for entry in MESSAGED_CHATS.values()
    if isinstance(entry, dict) and isinstance(entry.get("recipient_id"), str) and entry["recipient_id"]
}

# Старые файлы хранят и отправки, и чаты, в которых ответ уже был.
_existing_reply_notes = {
    "(уже отвечали — lastMessage наш)",
    "(уже отвечали — найдено в истории)",
}
_legacy_message_totals = {}
for _entry in MESSAGED_CHATS.values():
    if (isinstance(_entry, dict) and _entry.get("by") and isinstance(_entry.get("text"), str)
            and _entry["text"] not in _existing_reply_notes):
        _label = _entry["by"]
        _legacy_message_totals[_label] = _legacy_message_totals.get(_label, 0) + 1
for _label, _acc in ACCOUNTS.items():
    _acc.setdefault("messages_sent", _legacy_message_totals.get(_label, 0))


def _remove_identical_account_rows() -> None:
    referenced = {entry.get("by") for entry in MESSAGED_CHATS.values() if isinstance(entry, dict)}
    retained = {}
    signatures = set()
    for label, account in ACCOUNTS.items():
        if any(account.get(field) for field in ("user_id", "vk_id", "vk_token")):
            signature = json.dumps(account, sort_keys=True, ensure_ascii=False)
            if signature in signatures and label not in referenced:
                continue
            signatures.add(signature)
        retained[label] = account
    removed = len(ACCOUNTS) - len(retained)
    if removed:
        _save_accounts(retained)
        ACCOUNTS.clear()
        ACCOUNTS.update(retained)
        print(f"Removed {removed} identical account records.", flush=True)


_remove_identical_account_rows()
if _assign_preset_numbers(ACCOUNTS):
    _save_accounts(ACCOUNTS)


def _mark_messaged(chat_id: str, by: str, text: str, *, recipient_id: str = "",
                    sent: dict | None = None) -> None:
    entry = {"text": text, "ts": datetime.now(timezone.utc).isoformat(), "by": by}
    if sent:
        entry["sent"] = sent
    with _messaged_chats_lock:
        previous = MESSAGED_CHATS.get(chat_id)
        if isinstance(previous, dict):
            recipient_id = recipient_id or previous.get("recipient_id") or ""
            if not sent and previous.get("sent"):
                entry = previous.copy()
        if recipient_id:
            entry["recipient_id"] = recipient_id
        _save_messaged_chats({**MESSAGED_CHATS, chat_id: entry})
        MESSAGED_CHATS[chat_id] = entry
        if recipient_id:
            MESSAGED_RECIPIENTS.add(recipient_id)


def _was_messaged(chat_id: str, recipient_id: str = "") -> bool:
    with _messaged_chats_lock:
        return chat_id in MESSAGED_CHATS or recipient_id in MESSAGED_RECIPIENTS


def _chat_was_messaged(chat_id: str, recipient_id: str, preset: str | None) -> bool:
    """Как _was_messaged, но при включённом временном чекбоксе пресета "лайкать/писать
    даже тем, кому уже писали" игнорирует только кросс-аккаунтный блок по recipient_id
    (этот человек уже получал приветствие с другой анкеты софта когда-то) — сам чат
    (chat_id) всё равно никогда не дублируется, даже с этим чекбоксом."""
    with _messaged_chats_lock:
        if chat_id in MESSAGED_CHATS:
            return True
        if recipient_id in MESSAGED_RECIPIENTS:
            return not (preset and _preset_ignore_messaged_active(preset))
    return False


def _recipient_was_messaged(recipient_id: str) -> bool:
    """Писал ли уже кому-то из анкет софта этому человеку (любой анкетой, хранится в messaged_chats.json)."""
    with _messaged_chats_lock:
        return bool(recipient_id) and recipient_id in MESSAGED_RECIPIENTS


def _backfill_messaged_recipients(recipients: dict[str, str]) -> None:
    with _messaged_chats_lock:
        updates = {
            chat_id: {**entry, "recipient_id": recipient_id}
            for chat_id, recipient_id in recipients.items()
            if isinstance(entry := MESSAGED_CHATS.get(chat_id), dict) and not entry.get("recipient_id")
        }
        if updates:
            _save_messaged_chats({**MESSAGED_CHATS, **updates})
            MESSAGED_CHATS.update(updates)
            MESSAGED_RECIPIENTS.update(entry["recipient_id"] for entry in updates.values())


def _register_vk_token(vk_token: str, proxy: str = "", *, raise_connection_error: bool = False) -> dict:
    """Обменивает один VK access token на Twinby JWT через уже подтверждённый
    рабочим путь /api/auth/v2/oauth/by-token (этот конкретный инструмент его
    использует для токенов, уже полученных иначе — не путать с отдельным
    веб-логином по номеру/паролю, где v2-шорткат был отброшен как неверный).
    Возвращает {"ok": True, "jwt","user_id","name"} или {"ok": False, "error"}.
    """
    client_kw: dict = {"timeout": 30}
    if proxy:
        client_kw["proxy"] = proxy
    try:
        with httpx.Client(**client_kw) as client:
            resp = client.post(
                f"{tw.BASE}{AUTH_VK_PATH}",
                json={"provider": "vk", "token": vk_token},
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Content-Type": "application/json"},
            )
            if resp.status_code >= 400:
                return {"ok": False, "error": f"статус {resp.status_code}: {resp.text[:300]}"}
            try:
                data = resp.json()
            except Exception:
                return {"ok": False, "error": f"не json в ответе: {resp.text[:300]}"}
            jwt_token = data.get("accessToken", "")
            if not jwt_token:
                return {"ok": False, "error": f"нет accessToken: {json.dumps(data, ensure_ascii=False)[:300]}"}

            user_name, user_id, moderation_status = "", "", None
            try:
                me_resp = client.get(
                    f"{tw.BASE}{tw.API['me']}",
                    headers={"User-Agent": tw.UA, "Accept": "application/json",
                             "Authorization": f"JWT {jwt_token}"},
                )
                if me_resp.status_code < 400:
                    me = me_resp.json()
                    user_name = me.get("name", "")
                    user_id = str(me.get("id", ""))
                    moderation_status = _profile_moderation_status(me)
                    _log_registration_id(user_id, user_name, source="bulk_register")
            except Exception:
                pass
    except Exception as e:
        if raise_connection_error and isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
            raise
        return {"ok": False, "error": f"сетевая ошибка: {e}"}

    return {"ok": True, "jwt": jwt_token, "user_id": user_id, "name": user_name,
            "refresh_token": data.get("refreshToken", ""), "moderation_status": moderation_status}


def _register_email_code(proxy: str = "", *, raise_connection_error: bool = False,
                          otp_timeout: float = 180.0, provider: str | None = None) -> dict:
    """Регистрация/вход через email+код — альтернатива VK-токену (когда пул токенов
    пуст, или просто по выбору). ПОДТВЕРЖДЕНО живым HAR (twinby.ru/app, веб-клиент,
    2026-12-29) и дважды живым тестом полного цикла:
      GET  /api/auth/v3/auth/providers/all -> provider "email" (isOAuth=false) есть.
      POST /api/auth/v3/auth/init {"login","provider":"email","codeSender":"email"} -> 202,
           код приходит на почту.
      POST /api/auth/v2/auth/confirm?refreshTokenInCookie=true {"login","provider":"email","code"}
           -> 200 {"accessToken","refreshToken"} — тот же формат JWT, что и у VK-пути,
           дальше весь онбординг идёт один в один (GET /api/users/me/ тоже отдаёт
           такую же НЕобёрнутую форму, без "data", как и для VK-аккаунтов).
    На каждую анкету СЛУЧАЙНО берётся один из EMAIL_PROVIDER_LABELS (если provider не
    задан явно) — специально для A/B: "custom" (свой домен + Cloudflare+IMAP) подтверждённо
    работает, catchmail.io/mail.tm подтверждённо банятся (чёрный список disposable-доменов,
    2026-12-29), mail.cx/mail.td/tempmail.lol — непроверенные кандидаты. ПОДТВЕРЖДЕНО
    (2026-12-30, живой тест create() для всех пяти): mail.cx и mail.td требуют платный
    API-ключ, tempmail.lol с 26 ноября требует аккаунт, mail.tm временно отдаёт "нет
    активных доменов" — то есть реально создать ящик без доп. настройки могут только
    catchmail.io и наш custom. Поэтому создание ящика НЕ падает на одном провайдере:
    перебирает остальных в случайном порядке и в конце гарантированно падает на "custom"
    (ему для создания ничего не нужно — просто генерирует адрес). Какой провайдер
    реально использован — в возврате под ключом "email_provider", сохраняется в
    аккаунте, чтобы потом можно было сравнить, у кого бан, у кого нет. ВАЖНО: выбор —
    это РОВНО один случайный провайдер (равный шанс всем, иначе статистика сравнения
    нечестная); если именно у него не вышло создать ящик (нет API-ключа, сервис лёг) —
    это НЕ повод перебирать остальные готовые сервисы подряд (они сейчас падают почти
    всегда, см. выше, и так мы просто почти никогда не доходили бы до custom) — падаем
    сразу на custom, единственный вариант, который не умеет не создаться."""
    chosen = provider or _next_email_provider()
    client_kw: dict = {"timeout": 30}
    if proxy:
        client_kw["proxy"] = proxy
    email, jwt_token, data = "", "", {}
    mailbox = None
    pool_box = None
    try:
        provider = chosen
        gmail_addr = None
        if provider == "pool":
            pool_box = _mailbox_pool_take()
            if pool_box is None:
                return {"ok": False, "error": "пул ящиков пуст — добавь ящики в Настройках",
                        "email": "", "email_provider": "pool"}
        if provider == "gmail":
            gmail_addr = _gmail_alias_address()
            if gmail_addr is None:
                provider = "custom"      # IMAP не на gmail.com — алиас сделать не из чего
        if provider not in IMAP_PROVIDERS and provider != "pool":
            mtm_kw: dict = {"timeout": 30}
            if proxy:
                mtm_kw["proxy"] = proxy
            if provider == "mailtd" and MAILTD_API_KEY:
                mtm_kw["api_key"] = MAILTD_API_KEY
            try:
                mailbox = TempMailClient(provider=provider, **mtm_kw).create()
            except Exception:
                provider = "custom"  # выбранный сервис не создал ящик — не теряем попытку зря
        if provider == "custom":
            email = f"{uuid.uuid4().hex[:12]}@{random.choice(_email_domain_pool())}"
        elif provider == "gmail":
            email = gmail_addr
        elif provider == "pool":
            email = pool_box["email"]
        else:
            email = mailbox.address

        with httpx.Client(**client_kw) as client:
            resp = client.post(
                f"{tw.BASE}{AUTH_EMAIL_INIT_PATH}",
                json={"login": email, "provider": "email", "codeSender": "email"},
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Content-Type": "application/json"},
            )
            if resp.status_code >= 400:
                return {"ok": False, "error": f"init статус {resp.status_code}: {resp.text[:300]}",
                        "email": email, "email_provider": provider}

            otp_diag = ""
            if provider == "pool":
                found, otp_diag = _pool_wait_for_code(pool_box, otp_timeout)
                code = found["code"] if found else None
                if not code:
                    _mailbox_pool_mark(email, otp_diag or "код не пришёл",
                                       bad=otp_diag.startswith("IMAP вход не удался"))
                    print(f"[email-otp] {email} (pool) нет кода: {otp_diag}", flush=True)
            elif provider in IMAP_PROVIDERS:
                found = _imap_wait_for_code(email, timeout=otp_timeout)
                code = found["code"] if found else None
            else:
                try:
                    code = mailbox.wait_for_otp(timeout=otp_timeout)
                except Exception as otp_exc:
                    code = None
                    otp_diag = f"{type(otp_exc).__name__}: {str(otp_exc)[:120]}"
                if not code:
                    # Диагностика: сервис упал по ошибке или писем просто нет / пришло, но без кода?
                    try:
                        seen = mailbox.messages()
                        otp_diag += f" | писем в ящике: {len(seen)}" + (
                            " [" + "; ".join(f"{(m.sender or '?')[:30]}: {(m.subject or '')[:30]}" for m in seen[:3]) + "]"
                            if seen else "")
                    except Exception as list_exc:
                        otp_diag += f" | ящик не читается: {type(list_exc).__name__}: {str(list_exc)[:80]}"
                    print(f"[email-otp] {email} ({provider}) нет кода: {otp_diag}", flush=True)
            if not code:
                why = f" — {otp_diag.strip(' |')}" if provider not in IMAP_PROVIDERS and otp_diag else ""
                return {"ok": False, "error": f"не дождался кода на {email} ({EMAIL_PROVIDER_LABELS.get(provider, provider)}){why}",
                        "email": email, "email_provider": provider}

            resp = client.post(
                f"{tw.BASE}{AUTH_EMAIL_CONFIRM_PATH}",
                params={"refreshTokenInCookie": "true"},
                json={"login": email, "provider": "email", "code": code},
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Content-Type": "application/json"},
            )
            if resp.status_code >= 400:
                return {"ok": False, "error": f"confirm статус {resp.status_code}: {resp.text[:300]}",
                        "email": email, "email_provider": provider}
            try:
                data = resp.json()
            except Exception:
                return {"ok": False, "error": f"не json в ответе: {resp.text[:300]}",
                        "email": email, "email_provider": provider}
            jwt_token = data.get("accessToken", "")
            if not jwt_token:
                return {"ok": False, "error": f"нет accessToken: {json.dumps(data, ensure_ascii=False)[:300]}",
                        "email": email, "email_provider": provider}

            user_name, user_id, moderation_status = "", "", None
            try:
                me_resp = client.get(
                    f"{tw.BASE}{tw.API['me']}",
                    headers={"User-Agent": tw.UA, "Accept": "application/json",
                             "Authorization": f"JWT {jwt_token}"},
                )
                if me_resp.status_code < 400:
                    me = me_resp.json()
                    user_name = me.get("name", "")
                    user_id = str(me.get("id", ""))
                    moderation_status = _profile_moderation_status(me)
                    _log_registration_id(user_id, user_name, source="bulk_register_email")
            except Exception:
                pass
    except Exception as e:
        if raise_connection_error and isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
            raise
        return {"ok": False, "error": f"сетевая ошибка: {e}", "email": email, "email_provider": provider}

    return {"ok": True, "jwt": jwt_token, "user_id": user_id, "name": user_name,
            "refresh_token": data.get("refreshToken", ""), "moderation_status": moderation_status,
            "email": email, "email_provider": provider,
            "email_token": (pool_box or {}).get("host") or getattr(mailbox, "token", None) or "",
            "email_password": (pool_box or {}).get("password") or getattr(mailbox, "password", None) or ""}


def _page(tab: str, content: str, log: str = None, error: str = None) -> str:
    """Wrap a server-rendered page in the shared navigation and appearance."""
    pages = {"accounts": "Аккаунты", "settings": "Настройки", "presets": "Пресеты", "stats": "Статистика"}
    title = "Настройки анкеты" if tab == "settings" else pages.get(tab, "Онбординг")
    links = []
    for key, label in pages.items():
        current = ' aria-current="page"' if key == tab else ""
        links.append(
            f'<a href="/{key}"{current}><span class="nav-icon icon-{key}" aria-hidden="true"></span>'
            f'<span>{label}</span></a>'
        )
    log_html = f'<h3 style="margin-top:30px">Консоль</h3><pre>{log}</pre>' if log else ""
    err_html = f'<p class="err">{error}</p>' if error else ""
    return (PAGE_LAYOUT.replace("{{PAGE_TITLE}}", title)
            .replace("{{TABS}}", "".join(links))
            .replace("{{CONTENT}}", content)
            .replace("{{LOG}}", log_html)
            .replace("{{ERROR}}", err_html))


PAGE_LAYOUT = """
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#05060a">
<title>{{PAGE_TITLE}} · Twinby Tool</title>
<link rel="stylesheet" href="/static/twinby-theme.css?v=2">
<script>
try {
  if (localStorage.getItem('twinby-theme') === 'light') {
    document.documentElement.dataset.theme = 'light';
    document.querySelector('meta[name="theme-color"]').content = '#f5efe2';
  }
} catch {}
</script>
<script defer src="/static/vendor/three-r128.min.js"></script>
<script defer src="/static/twinby-scene.js?v=2"></script>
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
html { min-height: 100%; background: var(--site-night); scroll-padding-top: 85px; }
body {
  margin: 0;
  min-height: 100vh;
  color: var(--ink);
  font-size: 15px;
  font-weight: 500;
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
a { color: inherit; }
button, input, select, textarea { font: inherit; }
button, select, input[type="checkbox"], input[type="radio"] { cursor: pointer; }
:focus-visible { outline: 2px solid var(--ink); outline-offset: 3px; }
::selection { color: var(--button-ink); background: var(--ink); }
.skip-link {
  position: fixed;
  top: 8px;
  left: 12px;
  z-index: 60;
  padding: 8px 14px;
  border-radius: 12px;
  background: var(--surface);
  transform: translateY(-160%);
}
.skip-link:focus { transform: none; }

.app-shell {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
}
.app-sidebar {
  position: sticky;
  top: 0;
  z-index: 30;
  border-bottom: 1px solid transparent;
  background: linear-gradient(var(--toolbar), var(--toolbar-fade));
  transition: background .3s ease, border-color .3s ease;
}
[data-toolbar-solid] .app-sidebar {
  border-bottom-color: var(--line);
  background: var(--toolbar);
}
.sidebar-inner {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  gap: 14px;
  align-items: center;
  min-height: calc(76px + env(safe-area-inset-top, 0px));
  padding: env(safe-area-inset-top, 0px) var(--site-gutter) 0;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--ink);
  white-space: nowrap;
  font-family: var(--site-display);
  font-size: 14px;
  font-weight: 800;
  letter-spacing: -.035em;
}
.brand-mark {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 36px;
  height: 36px;
  border: 1px solid var(--rim);
  border-radius: 50%;
  font-size: 15px;
  font-weight: 900;
  line-height: 1;
  letter-spacing: 0;
}
.tabs { display: flex; align-items: center; gap: clamp(5px, 1.1vw, 16px); }
.tabs a, .theme-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  min-height: 44px;
  padding: 8px 15px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 13px;
  font-weight: 650;
  line-height: 1.2;
  text-decoration: none;
  transition: background .25s, color .25s, border-color .25s;
}
.tabs a { letter-spacing: .09em; text-transform: uppercase; }
.tabs a[aria-current="page"] {
  background: var(--button-fill);
  color: var(--button-ink);
}
.theme-toggle {
  justify-self: end;
  border-color: var(--rim);
  white-space: nowrap;
}
.nav-icon, .theme-icon {
  position: relative;
  display: inline-block;
  flex: 0 0 20px;
  width: 20px;
  height: 20px;
}
.nav-icon::before, .nav-icon::after {
  content: "";
  position: absolute;
  box-sizing: border-box;
}
.icon-accounts::before {
  top: 1px; left: 6px;
  width: 8px; height: 8px;
  border: 1.7px solid currentColor;
  border-radius: 50%;
}
.icon-accounts::after {
  bottom: 1px; left: 2px;
  width: 16px; height: 8px;
  border: 1.7px solid currentColor;
  border-radius: 8px 8px 3px 3px;
}
.icon-settings {
  background: linear-gradient(currentColor, currentColor) center 5px / 17px 1.6px no-repeat,
              linear-gradient(currentColor, currentColor) center 14px / 17px 1.6px no-repeat;
}
.icon-settings::before, .icon-settings::after {
  width: 3.5px; height: 7px;
  border-radius: 2px;
  background: currentColor;
}
.icon-settings::before { top: 2.5px; left: 5px; }
.icon-settings::after { top: 11.5px; right: 5px; }
.icon-presets::before {
  top: 2px; left: 2px;
  width: 6.5px; height: 6.5px;
  border-radius: 1.8px;
  background: currentColor;
  box-shadow: 9px 0, 0 9px, 9px 9px;
}
.theme-icon::before {
  content: "";
  position: absolute;
  inset: 2px;
  border: 1.6px solid currentColor;
  border-radius: 50%;
  background: linear-gradient(90deg, currentColor 50%, transparent 50%);
}

.app-content {
  --content-bottom: 44px;
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 0 var(--site-gutter) var(--content-bottom);
  overflow-x: clip;
}
.app-content:focus { outline: 0; }
.page-inner {
  flex: 1;
  display: flex;
  flex-direction: column;
  width: 100%;
  max-width: 1800px;
  min-width: 0;
  margin-inline: auto;
}
.page-heading {
  display: grid;
  place-items: center start;
  min-height: clamp(70px, 10svh, 110px);
  padding: clamp(12px, 2vh, 20px) 0;
  text-align: left;
}
.page-heading h1 {
  font-size: clamp(26px, 2.6vw, 38px);
  animation: heading-enter .7s var(--site-ease) backwards;
}
.page-body {
  flex: 1;
  position: relative;
  display: flow-root;
  border-top: 1px solid var(--line);
  padding-top: 18px;
}
:root:not([data-theme="light"]) .page-body::before {
  position: absolute;
  z-index: -1;
  inset: -44px auto calc(-1 * var(--content-bottom)) 50%;
  width: 100vw;
  transform: translateX(-50%);
  content: "";
  pointer-events: none;
  background: linear-gradient(transparent, rgba(5, 6, 10, .7) 44px, rgba(5, 6, 10, .82) 30vh);
}
:root[data-theme="light"] .page-body {
  padding: 18px clamp(14px, 2.5vw, 28px);
  border: 1px solid var(--line);
  border-radius: var(--site-radius);
  background: rgba(245, 239, 226, .94);
}
@keyframes heading-enter { from { opacity: .12; transform: translateY(12px); } }
@keyframes surface-enter { from { opacity: .25; transform: translateY(9px); } }
@keyframes overlay-enter { from { background-color: transparent; } }
h2, h3, h4, legend { color: var(--ink); }
h2, h3 { margin: 24px 0 10px; font-weight: 800; letter-spacing: -.03em; line-height: 1.25; }
h3 { font-size: 19px; }
h4 { margin: 18px 0 5px; font-size: 14px; font-weight: 600; }
p { margin: 10px 0; }
.hint, .subtitle { color: var(--muted); font-size: 13px; line-height: 1.55; }
.page-body > .hint:first-child { max-width: 78ch; margin: 0 0 22px; font-size: 14px; }
.warn { color: var(--warn); }
.err, .danger-text { color: var(--danger); }
.ok, #cityPick { color: var(--success); }
.err, .info, .mrow { overflow-wrap: anywhere; }

fieldset, .form-panel, .acct-card, .swipe-card {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: var(--site-radius);
  background: var(--surface);
}
fieldset {
  min-inline-size: 0;
  margin: 20px 0;
  padding: 12px 22px 22px;
}
legend { max-width: 100%; padding: 0 6px; font-size: 16px; font-weight: 800; letter-spacing: -.02em; }
.form-panel {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(95px, 124px) auto;
  align-items: end;
  gap: 14px;
  padding: 20px;
}
.form-panel > div { min-width: 0; }
.form-panel label.l, .form-panel .go { margin-top: 0; }
label.l { display: block; margin-top: 15px; color: var(--muted); font-size: 13px; font-weight: 550; }
input[type="text"], input[type="number"], input[type="date"], input[type="file"], select, textarea {
  display: block;
  width: 100%;
  min-width: 0;
  min-height: 44px;
  margin-top: 6px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--field);
  color: var(--ink);
  font-size: 15px;
  line-height: 1.4;
}
textarea { min-height: 76px; resize: vertical; }
input[name="name"], input[name="target_id"], input[name="interview_id"], #settingsLangFilter { max-width: 360px; }
input::placeholder, textarea::placeholder { color: var(--quiet); opacity: 1; }
input[type="file"] { padding: 6px; color: var(--muted); }
input[type="file"]::file-selector-button {
  margin-right: 8px; padding: 6px 10px; border: 0; border-radius: 7px;
  background: var(--hover); color: var(--ink); font: inherit;
}
input[type="checkbox"], input[type="radio"] { accent-color: var(--ink); }
button.go, .copy-btn, .sug button {
  display: inline-flex;
  justify-content: center;
  align-items: center;
  min-height: 44px;
  max-width: 100%;
  padding: 8px 16px;
  border: 1px solid var(--line);
  border-radius: 999px;
  color: var(--ink);
  background: var(--field);
  font: inherit;
  font-size: 14px;
  font-weight: 650;
  line-height: 1.25;
  text-align: center;
  text-decoration: none;
  cursor: pointer;
  transition: background-color .2s, border-color .2s, filter .2s, translate .2s;
}
button.go {
  margin-top: 14px;
  background: var(--button-fill);
  color: var(--button-ink);
}
button.go.alt, button.go.danger { background: var(--field); color: var(--ink); box-shadow: none; }
button.go.danger, .copy-btn.danger { color: var(--danger); }
.copy-btn, .sug button { min-height: 36px; padding: 7px 12px; font-size: 13px; }
button:disabled { opacity: .5; cursor: default; }
.chips, .sug, .row, .actions-row { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 8px; }
.row, .actions-row { gap: 12px; }
.row > div { flex: 1 1 180px; min-width: 0; }
.chip { position: relative; max-width: 100%; cursor: pointer; }
.chip input { position: absolute; width: 1px; height: 1px; margin: 0; opacity: 0; }
.chip span {
  display: inline-block; padding: 6px 12px; border: 1px solid var(--line);
  border-radius: 99px; background: var(--field); color: var(--muted); font-size: 13px; overflow-wrap: anywhere;
}
.chip input:checked + span { background: var(--ink); color: var(--button-ink); }
.chip input:focus-visible + span { outline: 2px solid var(--ink); outline-offset: 2px; }
.chip input:disabled + span { opacity: .48; cursor: default; }
.acct-card { display: flex; align-items: center; justify-content: space-between; gap: 14px; flex-wrap: wrap; margin: 9px 0; padding: 16px 18px; transition: border-color .22s; }
.acct-card > .info { min-width: 0; flex: 1 1 210px; }
.preset-avatar { flex: none; display: grid; place-items: center; width: 46px; height: 46px; overflow: hidden; border-radius: 50%; border: 1px solid var(--line); background: var(--field); font-size: 22px; cursor: pointer; }
.preset-avatar img { width: 100%; height: 100%; object-fit: cover; }
.acct-card[data-account-label] { cursor: pointer; }
#presetAccountList .acct-card[data-account-premium="true"] {
  --premium-outline: #b59860; --premium-ink: #f2d394;
  border-color: var(--premium-outline); box-shadow: inset 3px 0 0 var(--premium-outline);
}
:root[data-theme="light"] #presetAccountList .acct-card[data-account-premium="true"] {
  --premium-outline: #a6803b; --premium-ink: #755019;
}
#presetAccountList [data-account-premium="true"] [data-account-flag="premium"] {
  color: var(--premium-ink); border-color: var(--premium-outline);
}
.account-title {
  padding: 0; border: 0; background: none; color: var(--ink); font-weight: 650;
  text-align: start; overflow-wrap: anywhere;
}
.account-number { color: var(--muted); font-variant-numeric: tabular-nums; }
.account-summary, .account-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 8px; }
.account-summary { margin-top: 8px; color: var(--muted); font-size: 13px; }
.account-summary strong { color: var(--ink); font-weight: 600; }
.preset-account-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-bottom: 10px; }
.preset-account-toolbar .account-summary { margin-top: 0; margin-inline-end: auto; }
.account-status {
  display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px;
  border: 1px solid var(--line); border-radius: 99px; background: var(--field);
}
.account-status::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.account-status[data-enabled="true"] { color: var(--success); }
.account-status--blocked { display: none; }
[data-account-blocked="true"] .account-status--blocked {
  display: inline-flex; color: var(--danger); font-weight: 650;
  border-color: color-mix(in srgb, var(--danger) 45%, transparent);
  background: color-mix(in srgb, var(--danger) 11%, var(--field));
}
[data-account-blocked="true"] [data-account-flag],
[data-account-blocked="true"] [data-account-profile-actions],
[data-account-blocked="true"] .account-flag { display: none; }
.account-profile-name { display: none; }
[data-account-blocked="true"] .account-profile-name { display: block; }
.acct-card .jwt {
  display: block; margin-top: 8px; color: var(--quiet); font: 12px/1.4 ui-monospace, monospace;
  overflow: hidden; white-space: nowrap; text-overflow: ellipsis;
}
.account-actions { max-width: 100%; }
.account-actions form { margin: 0; }
.account-overview-title { margin-block: 0 14px; }
.account-overview-group { min-width: 0; margin-block: 14px; padding: 12px 14px; border: 1px solid var(--rim);
  border-radius: var(--site-radius); background: var(--surface); }
.account-overview-group h4 { margin: 0 0 4px; overflow-wrap: anywhere; }
.account-overview-group ul { margin: 0; padding: 0; list-style: none; }
.account-overview-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, .7fr) minmax(0, 1.6fr);
  align-items: baseline; gap: 6px 14px; padding-block: 10px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
.account-overview-name, .account-overview-city { font-size: 14px; }
.account-overview-name .account-number { margin-inline-end: 4px; }
.account-overview-city { color: var(--muted); }
.account-overview-row .account-summary { margin-top: 0; }
@media (max-width: 650px) {
  .account-overview-row { grid-template-columns: minmax(0, 1fr) minmax(0, .85fr); }
  .account-overview-row .account-summary { grid-column: 1 / -1; }
}
.empty-state {
  display: flex; gap: 13px; align-items: center; margin: 20px 0 0; padding: 20px 0;
  border-top: 1px solid var(--line); color: var(--muted); font-size: 14px;
}
.empty-icon { display: grid; flex: 0 0 38px; place-items: center; width: 38px; height: 38px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); color: var(--quiet); }
.swipe-card { margin: 12px 0; padding: 16px; text-align: center; }
.swipe-card img { max-width: min(100%, 200px); max-height: 260px; border-radius: 12px; }
.swipe-card .meta { color: var(--muted); font-size: 13px; }
pre { max-height: 380px; padding: 14px; overflow: auto; border: 1px solid var(--line); border-radius: 12px; background: var(--field); color: var(--ink); font: 13px/1.5 ui-monospace, monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.preset-log, .preset-account-progress {
  --preset-like-ink: #76e4c7; --preset-like-bg: #153630;
  --preset-broadcast-ink: #e6c0ff; --preset-broadcast-bg: #342343;
  --preset-limit-ink: #ffcf8b; --preset-limit-bg: #362818;
  --preset-error-ink: #ffabb5; --preset-error-bg: #391f29;
}
:root[data-theme="light"] :is(.preset-log, .preset-account-progress) {
  --preset-like-ink: #086149; --preset-like-bg: #def6ee;
  --preset-broadcast-ink: #69338d; --preset-broadcast-bg: #f2e7fa;
  --preset-limit-ink: #805006; --preset-limit-bg: #fff2dc;
  --preset-error-ink: #a02742; --preset-error-bg: #fceaf0;
}
.preset-log {
  /* Раньше было .preset-log:not(:empty) — журнал целиком (рамка, фон, скролл)
     пропадал при очистке и выскакивал заново при первой новой строке, что
     выглядело как исчезновение чата. Теперь коробка всегда на месте, просто
     пустая после очистки. */
  display: grid; gap: 3px; margin-top: 12px; padding: 5px 9px;
  max-height: 300px; overflow-y: auto; border: 1px solid var(--line);
  background: var(--field); border-radius: 10px; font-size: 13px; line-height: 1.45;
}
.preset-log-row {
  display: grid; grid-template-columns: 76px minmax(0, 1fr); align-items: baseline; gap: 8px;
  padding: 5px 7px; border-inline-start: 2px solid transparent; border-radius: 5px;
  color: var(--muted); overflow-wrap: anywhere;
}
.preset-log-row:not([data-kind]) { grid-template-columns: minmax(0, 1fr); }
.preset-log-row[data-level="error"], .preset-account-progress[data-state="retrying"] {
  color: var(--preset-error-ink);
}
.preset-log-row[data-level="limit"], .preset-account-progress[data-state="waiting_limit"] {
  color: var(--preset-limit-ink);
}
.preset-log-row[data-level="error"] { background: var(--preset-error-bg); border-inline-start-color: currentColor; }
.preset-log-row[data-level="limit"] { background: var(--preset-limit-bg); border-inline-start-color: currentColor; }
.preset-log-row[data-level="success"] { color: var(--preset-like-ink); }
.preset-log-kind, .preset-limit-countdown {
  width: fit-content; padding: 1px 6px; border-radius: 4px; font-size: 12px; font-weight: 650;
}
[data-kind="like"] > .preset-log-kind { color: var(--preset-like-ink); background: var(--preset-like-bg); }
[data-kind="broadcast"] > .preset-log-kind { color: var(--preset-broadcast-ink); background: var(--preset-broadcast-bg); }
.preset-log-account { color: var(--ink); margin-inline-end: 6px; }
.preset-log-diagnostics { margin-top: 10px; color: var(--muted); font-size: 13px; }
.preset-log-diagnostics > summary { cursor: pointer; width: fit-content; }
.preset-log-diagnostics .preset-log { font: 12px/1.5 ui-monospace, monospace; }
.preset-limit-countdown {
  margin-inline-start: 7px; display: inline-block; color: var(--preset-limit-ink);
  background: var(--preset-limit-bg); font-variant-numeric: tabular-nums;
}
.preset-limit-countdown[hidden] { display: none; }
.log-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.log-table td, .log-table th { padding: 8px; border-bottom: 1px solid var(--line); text-align: left; overflow-wrap: anywhere; }
.modal-overlay { position: fixed; z-index: 40; inset: 0; display: flex; align-items: center; justify-content: center; padding: 16px; background: rgba(5, 6, 10, .74); animation: overlay-enter .25s ease; }
.modal-box { width: min(100%, 470px); max-height: calc(100% - 24px); overflow: auto; padding: 22px; border: 1px solid var(--rim); border-radius: var(--site-radius); background: var(--dock); color: var(--ink); box-shadow: 0 15px 60px rgba(0, 0, 0, .3); animation: surface-enter .32s var(--site-ease); }
.modal-box h3 { margin: 0 52px 14px 0; overflow-wrap: anywhere; }
.modal-box .mrow { margin-top: 10px; font-size: 14px; }
.modal-box .mono { font: 13px/1.5 ui-monospace, monospace; }
.modal-close { float: right; display: grid; place-items: center; width: 44px; height: 44px; padding: 0; border: 1px solid var(--line); border-radius: 50%; background: var(--field); color: var(--ink); font-size: 24px; line-height: 1; }
.account-flags { display: grid; gap: 8px; clear: both; padding-top: 14px; }
.account-flag {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  min-height: 52px; padding: 8px 12px; border: 1px solid var(--line); border-radius: 12px;
  background: var(--field); font-size: 14px; font-weight: 550; cursor: pointer;
}
.account-flag:has(input:checked) { color: var(--success); }
.account-flag input { flex: none; width: 24px; height: 24px; margin: 0; accent-color: var(--success); }
.account-flags .err { margin: 0; font-size: 13px; }
.preset-account-flag { padding: 0; gap: 3px; }
.preset-account-flag label { cursor: pointer; }
.preset-account-flag label::before { content: none; }
.preset-account-flag input { width: 15px; height: 15px; margin: 0; accent-color: var(--success); }
.account-modal-tabs { display: flex; gap: 8px; margin-block: 12px 16px; }
.account-modal-tabs [aria-pressed="true"], .chat-contact[aria-pressed="true"] {
  border-color: var(--quiet); background: var(--active); color: var(--ink);
}
.modal-box.modal-box--chats { width: min(100%, 880px); }
.account-chat-grid {
  display: grid; grid-template-columns: minmax(180px, 1fr) minmax(0, 2fr);
  min-height: min(360px, 48dvh); border: 1px solid var(--line); border-radius: 14px;
  overflow: hidden; background: var(--field);
}
.account-chat-list, .account-chat-thread { min-width: 0; padding: 12px; }
.account-chat-list { border-inline-end: 1px solid var(--line); }
.account-chat-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
.account-chat-name { flex: 1 1 100px; min-width: 0; overflow-wrap: anywhere; }
.account-chat-scroll { max-height: min(440px, 46dvh); overflow: auto; overscroll-behavior: contain; }
.chat-contact {
  display: block; width: 100%; margin-bottom: 5px; padding: 8px 10px; text-align: start;
  border: 1px solid transparent; border-radius: 9px; background: var(--surface); color: var(--ink);
  cursor: pointer; overflow-wrap: anywhere;
}
.chat-contact small { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--muted); }
.account-chat-messages { display: flex; flex-direction: column; gap: 8px; padding: 2px 4px 2px 0; overflow-anchor: none; }
.chat-message {
  align-self: flex-start; max-width: 85%; padding: 8px 11px; border-radius: 12px 12px 12px 4px;
  background: var(--surface); color: var(--ink); white-space: pre-wrap; overflow-wrap: anywhere; font-size: 14px;
}
.chat-message[data-direction="outgoing"] {
  align-self: flex-end; border-radius: 12px 12px 4px 12px; background: #254039;
}
:root[data-theme="light"] .chat-message[data-direction="outgoing"] { background: #dcefe7; }
.chat-message time { display: block; margin-top: 4px; font-size: 11px; color: var(--muted); }
.account-chat-key { margin-bottom: 12px; }
.account-chat-key input { margin-block: 4px 8px; }
.account-chat-key input[type="password"] {
  width: 100%; max-width: 320px; min-height: 36px; padding: 6px 10px;
  border: 1px solid var(--line); border-radius: 8px; background: var(--field); color: var(--ink);
}
.chat-list-back { display: none; }
@media (max-width: 640px) {
  .account-chat-grid { display: block; }
  .account-chat-list { border-inline-end: 0; }
  .account-chat-grid[data-open] .account-chat-list,
  .account-chat-grid:not([data-open]) .account-chat-thread { display: none; }
  .chat-list-back { display: inline-block; }
}

@supports ((-webkit-backdrop-filter: blur(16px)) or (backdrop-filter: blur(16px))) {
  [data-toolbar-solid] .app-sidebar { -webkit-backdrop-filter: blur(12px); backdrop-filter: blur(12px); }
  .modal-box { background: var(--dock-glass); -webkit-backdrop-filter: blur(22px); backdrop-filter: blur(22px); }
}
@media (hover: hover) {
  .tabs a:not([aria-current="page"]):hover, .theme-toggle:hover { color: var(--ink); background-color: var(--active); }
  .copy-btn:hover, .sug button:hover, .chip span:hover { background-color: var(--hover); }
  button.go:not(:disabled):hover { filter: brightness(1.08); translate: 0 -1px; }
  .acct-card[onclick]:hover { border-color: var(--quiet); background: var(--hover); }
  .account-flag:hover, .modal-close:hover { background: var(--hover); }
}
@media (max-width: 819px), (pointer: coarse) and (max-width: 1000px) and (max-height: 520px) {
  html { scroll-padding-bottom: calc(92px + env(safe-area-inset-bottom, 0px)); }
  [data-toolbar-solid] .app-sidebar { -webkit-backdrop-filter: none; backdrop-filter: none; }
  .sidebar-inner {
    grid-template-columns: minmax(0, 1fr) auto;
    min-height: calc(62px + env(safe-area-inset-top, 0px));
    padding: env(safe-area-inset-top, 0px) max(16px, env(safe-area-inset-right, 0px)) 0 max(16px, env(safe-area-inset-left, 0px));
  }
  .brand { gap: 9px; font-size: 13px; }
  .brand-mark { width: 32px; height: 32px; }
  .theme-toggle { justify-content: center; width: 44px; height: 44px; padding: 0; }
  .theme-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .tabs {
    position: fixed; z-index: 20; right: max(12px, env(safe-area-inset-right, 0px)); bottom: max(10px, env(safe-area-inset-bottom, 0px)); left: max(12px, env(safe-area-inset-left, 0px));
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 2px; max-width: 396px;
    margin: 0 auto; padding: 5px; border: 1px solid var(--rim);
    border-radius: 999px; background: var(--dock);
    box-shadow: 0 8px 30px rgba(0, 0, 0, .5);
  }
  .tabs a { flex-direction: column; justify-content: center; gap: 4px; min-height: 49px; padding: 4px; font-size: 11px; line-height: 1.15; letter-spacing: 0; text-transform: none; }
  .app-content {
    --content-bottom: calc(100px + env(safe-area-inset-bottom, 0px));
    padding: 0 max(16px, env(safe-area-inset-right, 0px)) var(--content-bottom) max(16px, env(safe-area-inset-left, 0px));
  }
  .page-heading { min-height: clamp(60px, 14svh, 100px); }
  .page-heading h1 { font-size: clamp(22px, 6vw, 32px); }
  .page-body > .hint:first-child { margin-bottom: 16px; }
  .form-panel { grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr); gap: 13px; padding: 16px; }
  .form-panel > div:first-child { grid-column: 1 / -1; }
  fieldset { margin: 16px 0; padding: 10px 15px 17px; }
  input[type="text"], input[type="number"], input[type="date"], input[type="file"], select, textarea { font-size: 16px; }
  .copy-btn, .chip span, .sug button { min-height: 40px; }
  .chip span { display: inline-flex; align-items: center; }
  .acct-card[data-account-label] { align-items: stretch; flex-flow: column nowrap; gap: 12px; padding: 13px 14px; }
  .acct-card[data-account-label] > .info { flex: none; }
  .account-actions .copy-btn { min-height: 44px; }
  .modal-overlay { padding-bottom: max(16px, env(safe-area-inset-bottom, 0px)); }
  .modal-box .mono { font-size: 16px; }
  @supports ((-webkit-backdrop-filter: blur(16px)) or (backdrop-filter: blur(16px))) {
    .tabs { background: var(--dock-glass); -webkit-backdrop-filter: blur(20px); backdrop-filter: blur(20px); }
  }
}
@media (prefers-reduced-transparency: reduce) {
  .app-sidebar, [data-toolbar-solid] .app-sidebar, .tabs, .modal-box { -webkit-backdrop-filter: none; backdrop-filter: none; }
  .app-sidebar, [data-toolbar-solid] .app-sidebar, .tabs, .modal-box { background: var(--dock); }
}
@media (orientation: landscape) and (pointer: coarse) and (max-width: 1000px) and (max-height: 520px) {
  .page-heading { min-height: 118px; padding-block: 16px; }
  .tabs a { flex-direction: row; gap: 7px; min-height: 44px; font-size: 12px; }
  .form-panel { grid-template-columns: minmax(0, 1fr) minmax(92px, 120px) auto; }
  .form-panel > div:first-child { grid-column: auto; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition: none !important; animation: none !important; }
}
</style>
</head>
<body>
<div class="site-backdrop" aria-hidden="true">
  <div id="valley">
    <video class="valley-video" src="/static/valley-loop.mp4" poster="/static/valley-poster.webp"
           autoplay loop muted playsinline preload="none"></video>
  </div>
  <div id="vignette"></div>
</div>
<a class="skip-link" href="#content">К содержимому</a>
<div class="app-shell">
  <header class="app-sidebar">
    <div class="sidebar-inner">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">T</span>
        <span class="brand-name">Twinby <span>Tool</span></span>
      </div>
      <nav class="tabs" aria-label="Основная навигация">{{TABS}}</nav>
      <button class="theme-toggle" id="themeToggle" type="button" aria-label="Включить светлую тему">
        <span class="theme-icon" aria-hidden="true"></span>
        <span class="theme-label">Светлая тема</span>
      </button>
    </div>
  </header>
  <main class="app-content" id="content" tabindex="-1">
    <div class="page-inner">
      <header class="page-heading display-pool">
        <h1 class="display-title" data-valley-lift>{{PAGE_TITLE}}</h1>
      </header>
      <div class="page-body">
        {{CONTENT}}
        {{LOG}}
        {{ERROR}}
      </div>
    </div>
  </main>
</div>

<div id="acctModal" class="modal-overlay" style="display:none" onclick="if(event.target===this)closeAccountModal()">
  <div class="modal-box" id="acctModalBox" role="dialog" aria-modal="true" aria-labelledby="acctModalTitle"></div>
</div>

<script>
const themeToggle = document.getElementById('themeToggle');
function updateThemeToggle() {
  const light = document.documentElement.dataset.theme === 'light';
  themeToggle.querySelector('.theme-label').textContent = light ? 'Тёмная тема' : 'Светлая тема';
  themeToggle.setAttribute('aria-label', light ? 'Включить тёмную тему' : 'Включить светлую тему');
  document.querySelector('meta[name="theme-color"]').content = light ? '#f5efe2' : '#05060a';
}
themeToggle.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem('twinby-theme', next); } catch {}
  updateThemeToggle();
});
updateThemeToggle();
function esc_(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}

function accountLocation(account) {
  const point = account.city_point;
  const city = esc_(account.city || '—');
  if (!point || !Number.isFinite(point.lat) || !Number.isFinite(point.lon)) return city;
  const coordinates = point.lon+','+point.lat;
  const map = 'https://yandex.ru/maps/?'+new URLSearchParams({ll:coordinates, pt:coordinates+',pm2rdm', z:'15'});
  return city+' · <a href="'+esc_(map)+'" target="_blank" rel="noopener noreferrer">'+esc_(point.name)+'</a>';
}

function accountStatusText(enabled) {
  return enabled ? 'Да' : 'Нет';
}

let latestAccountStats = {};
let accountStatsLoading = false;

function renderLiveAccountStats() {
  for (const card of document.querySelectorAll('[data-account-blocked][data-account-label]')) {
    const stats = latestAccountStats[card.dataset.accountLabel];
    if (!stats) continue;
    if (typeof stats.blocked === 'boolean') card.dataset.accountBlocked = String(stats.blocked);
    const name = card.querySelector('[data-account-name]');
    if (name && stats.display_name && name.textContent !== stats.display_name) name.textContent = stats.display_name;
    const onboarding = card.querySelector('[data-preset-onboarding]');
    if (onboarding && typeof stats.onboarded === 'boolean') {
      onboarding.dataset.enabled = String(stats.onboarded);
      const status = onboarding.querySelector('strong');
      const text = onboardingStatusText(stats.onboarded);
      if (status.textContent !== text) status.textContent = text;
    }
  }
  for (const stat of document.querySelectorAll('[data-account-stat]')) {
    const label = stat.closest('[data-account-label]')?.dataset.accountLabel;
    if (label === undefined || !Object.hasOwn(latestAccountStats, label)) continue;
    const value = String(latestAccountStats[label][stat.dataset.accountStat] ?? 0);
    if (stat.textContent !== value) stat.textContent = value;
  }
  if (typeof renderPresetTotals === 'function') renderPresetTotals();
}

async function refreshAccountStats() {
  if (accountStatsLoading || document.hidden ||
      !document.querySelector('[data-account-label] [data-account-stat]')) return;
  accountStatsLoading = true;
  try {
    const response = await fetch('/api/accounts/stats');
    if (response.ok) {
      latestAccountStats = await response.json();
      renderLiveAccountStats();
    }
  } catch {
    // Keep the last counts visible until the next successful poll.
  } finally {
    accountStatsLoading = false;
  }
}
document.addEventListener('DOMContentLoaded', () => {
  refreshAccountStats();
  setInterval(refreshAccountStats, 1000);
});
document.addEventListener('visibilitychange', refreshAccountStats);

function onboardingErrorText(value){
  const error=String(value||'');
  if (/server disconnected without sending a response/i.test(error)){
    return 'Соединение оборвалось. Результат последнего шага неизвестен. Проверь анкету в Twinby.';
  }
  if (/the read operation timed out|read timed out/i.test(error)){
    return 'Истекло время ожидания ответа. Результат последнего шага неизвестен.';
  }
  return error;
}

function onboardingStatusText(onboarded, error){
  if(onboarded) return 'Пройден';
  return 'Не пройден'+(error?' · '+onboardingErrorText(error):'');
}

let accountModalRequest = 0;
function openAccountModal(label){
  const requestId = ++accountModalRequest;
  fetch('/api/accounts').then(r=>r.json()).then(all=>{
    if (requestId !== accountModalRequest) return;
    const a=all[label];
    if(!a){alert('Аккаунт не найден');return;}
    const box=document.getElementById('acctModalBox');
    stopRedoPoll(box);
    box._chatRequests?.abort();
    box.classList.remove('modal-box--chats');
    box.dataset.accountLabel=label;
    box.dataset.accountBlocked=String(a.moderation_status===3);
    box.innerHTML=''
      +'<button type="button" class="modal-close" id="acctModalCloseBtn" aria-label="Закрыть">&times;</button>'
      +'<h3 id="acctModalTitle" data-account-name>'+esc_(a.display_name||a.name||a.preset||'Аккаунт')+'</h3>'
      +'<div class="account-modal-tabs" role="group" aria-label="Разделы анкеты">'
      +'<button type="button" class="copy-btn" data-profile-tab aria-controls="accountProfilePanel" aria-pressed="true">Анкета</button>'
      +'<button type="button" class="copy-btn" data-chats-tab aria-controls="accountChatsPanel" aria-pressed="false">Чаты</button></div>'
      +'<section id="accountProfilePanel" aria-label="Анкета">'
      +'<div class="mrow"><b>Лайков:</b> <span data-account-stat="likes_done">'+esc_(a.likes_done||'0')+'</span>'
      +' &nbsp; <b>Пропусков:</b> <span data-account-stat="skips_done">'+esc_(a.skips_done||'0')+'</span>'
      +' &nbsp; <b>Отправлено сообщений:</b> <span data-account-stat="messages_sent">'+esc_(a.messages_sent||'0')+'</span></div>'
      +'<span class="account-status account-status--blocked">Заблокирован</span>'
      +'<form class="mrow account-profile-name">'
      +'<label class="l" for="archivedProfileName">Имя анкеты</label>'
      +'<input id="archivedProfileName" name="profile_name" type="text" maxlength="120" required value="'+esc_(a.profile_name||'')+'">'
      +'<div class="actions-row"><button type="submit" class="copy-btn">Сохранить имя</button>'
      +'<span class="hint" role="status"></span></div></form>'
      +'<div class="mrow"><b>Пресет:</b> '+esc_(a.preset||'—')+' &nbsp; <b>Город:</b> <span data-account-location>'+accountLocation(a)+'</span></div>'
      +(a.jwt && a.moderation_status!==3?'<div class="mrow" data-location-controls data-account-profile-actions>'
        +'<label class="l" for="accountCityPoint">Точка в городе</label>'
        +'<select id="accountCityPoint" aria-describedby="accountLocationStatus" disabled></select>'
        +'<div class="actions-row">'
        +'<button type="button" class="copy-btn" data-change-point disabled>Сменить точку</button>'
        +'<button type="button" class="copy-btn" data-change-city disabled>Сменить город</button>'
        +'</div><div id="accountLocationStatus" class="hint" role="status"></div></div>':'')
      +'<div class="mrow"><b>Онбординг:</b> <span data-onboarding-status>'+esc_(onboardingStatusText(a.onboarded,a.onboard_error))+'</span>'
      +' &nbsp; <b>Видео:</b> <span data-video-status>'+(a.video_verified?'Подтверждено':'—')+'</span></div>'
      +(a.jwt && a.moderation_status!==3?'<div class="mrow" data-account-profile-actions>'
        +'<div class="actions-row">'
        +'<button type="button" class="copy-btn" data-check-onboarding>Проверить статус</button>'
        +'<button type="button" class="go" data-redo-onboarding style="margin-top:0">Перепройти онбординг</button>'
        +'<button type="button" class="copy-btn" data-redo-video style="margin-top:0">Перепройти вериф</button>'
        +'</div>'
        +'<div class="hint" role="status" data-onboarding-result hidden></div>'
        +'<pre class="mono" data-onboarding-log hidden style="max-height:180px;overflow:auto;margin:8px 0 0"></pre>'
        +'<div class="hint" role="status" data-video-result hidden></div>'
        +'<pre class="mono" data-video-log hidden style="max-height:180px;overflow:auto;margin:8px 0 0"></pre>'
        +'</div>':'')
      +'<div class="mrow"><label class="l" style="margin-top:12px">VK данные (id:pass:token)</label>'
      +'<textarea class="mono" readonly>'+esc_(a.vk_id||'')+':'+esc_(a.vk_pass||'')+':'+esc_(a.vk_token||'')+'</textarea></div>'
      +'<div class="mrow"><label class="l">JWT</label><textarea class="mono" readonly>'+esc_(a.jwt||'')+'</textarea></div>'
      +'<div class="account-flags">'
      +'<label class="account-flag"><span>Верификация пройдена</span><input type="checkbox" name="verified"></label>'
      +'<div class="account-flag"><span>Премиум (Traffik)</span><strong data-modal-premium>'+accountStatusText(a.premium)+'</strong></div>'
      +'<div class="mrow"><b>Почта подписки:</b> <span data-modal-subscription-email>'+esc_(a.subscription_email||'—')+'</span></div>'
      +'<p class="err" role="status" hidden></p></div></section>'
      +'<section id="accountChatsPanel" aria-label="Чаты" hidden></section>';
    const closeButton=document.getElementById('acctModalCloseBtn');
    closeButton.addEventListener('click', closeAccountModal);
    const nameForm=box.querySelector('.account-profile-name');
    nameForm.addEventListener('submit', event=>{
      event.preventDefault();
      saveArchivedProfileName(label, nameForm);
    });
    mountAccountChats(box, label);
    box._reloadLocation = mountAccountLocation(box, label);
    const checkButton=box.querySelector('[data-check-onboarding]');
    checkButton?.addEventListener('click', ()=>checkAccountOnboarding(label, checkButton));
    const redoButton=box.querySelector('[data-redo-onboarding]');
    redoButton?.addEventListener('click', ()=>redoAccountOnboarding(label, redoButton));
    if(redoButton){
      fetch('/api/accounts/redo-onboarding?label='+encodeURIComponent(label))
        .then(r=>r.json())
        .then(data=>{
          if(!data||!data.running||box.dataset.accountLabel!==label) return;
          const current=box.querySelector('[data-redo-onboarding]');
          if(current) watchRedoOnboarding(label, current);
        })
        .catch(()=>{});
    }
    const redoVideoButton=box.querySelector('[data-redo-video]');
    redoVideoButton?.addEventListener('click', ()=>redoAccountVideo(label, redoVideoButton));
    if(redoVideoButton){
      fetch('/api/accounts/redo-video?label='+encodeURIComponent(label))
        .then(r=>r.json())
        .then(data=>{
          if(!data||!data.running||box.dataset.accountLabel!==label) return;
          const current=box.querySelector('[data-redo-video]');
          if(current) watchRedoVideo(label, current);
        })
        .catch(()=>{});
    }
    for(const checkbox of box.querySelectorAll('.account-flag input')){
      checkbox.checked=!!a[checkbox.name];
      checkbox.addEventListener('change', ()=>saveAccountFlag(label, checkbox));
    }
    accountModalTrigger=document.activeElement;
    document.getElementById('acctModal').style.display='flex';
    refreshAccountStats();
    closeButton.focus();
  });
}

function updateAccountLocation(label, location) {
  for (const accounts of [window._ACCOUNTS, typeof ACCOUNTS_CACHE === 'undefined' ? null : ACCOUNTS_CACHE]) {
    if (accounts && Object.hasOwn(accounts, label)) {
      Object.assign(accounts[label], {city:location.city, city_point:location.city_point});
    }
  }
  for (const card of document.querySelectorAll('.acct-card[data-account-label]')) {
    if (card.dataset.accountLabel !== label) continue;
    const display = card.querySelector('[data-account-location]');
    if (display) {
      display.hidden = !location.city;
      display.innerHTML = accountLocation(location);
    }
  }
}

function mountAccountLocation(box, label) {
  const controls = box.querySelector('[data-location-controls]');
  if (!controls) return null;
  const select = controls.querySelector('select');
  const pointButton = controls.querySelector('[data-change-point]');
  const cityButton = controls.querySelector('[data-change-city]');
  const status = controls.querySelector('[role="status"]');
  let location = null;
  let busy = false;

  const active = () => controls.isConnected && box.dataset.accountLabel === label;
  function syncButtons() {
    const hasChoice = Boolean(location?.points.some(point => !point.current));
    select.disabled = busy || !hasChoice;
    pointButton.disabled = busy || !hasChoice || !select.value;
    cityButton.disabled = busy || !location;
  }

  function showLocation(data) {
    updateAccountLocation(label, data);
    if (!active()) return;
    location = data;
    const display = box.querySelector('[data-account-location]');
    display.innerHTML = accountLocation(data);
    select.replaceChildren(new Option(data.points.length ? 'Выбери другую точку' : 'Нет точек для этого города', ''));
    const sorted = [...data.points].sort((a, b) => Number(a.occupied)-Number(b.occupied));
    for (const point of sorted) {
      const marks = [point.current && 'текущая', point.occupied && 'занята'].filter(Boolean);
      const option = new Option(point.name + (marks.length ? ' · '+marks.join(', ') : ''), point.name);
      option.disabled = point.current;
      select.add(option);
    }
  }

  async function loadLocation() {
    if (!active() || busy) return;
    busy = true;
    status.textContent = 'Загружаю точки…';
    syncButtons();
    try {
      const response = await fetch('/api/accounts/location?'+new URLSearchParams({label}), {cache:'no-store'});
      const data = await response.json();
      if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось загрузить точки.');
      if (!active()) return;
      showLocation(data);
      status.textContent = '';
    } catch (error) {
      if (active()) status.textContent = error.message;
    } finally {
      busy = false;
      if (active()) syncButtons();
    }
  }

  async function changeLocation(action) {
    if (!active() || busy || !location) return;
    busy = true;
    status.textContent = 'Обновляю локацию…';
    syncButtons();
    try {
      const response = await fetch('/api/accounts/location', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({label, action, point:select.value, city:location.city, current_point:location.current_point})
      });
      const data = await response.json();
      if (data.location) showLocation(data.location);
      if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось обновить локацию.');
      if (active()) status.textContent = action === 'city' ? 'Город обновлён.' : 'Точка обновлена.';
    } catch (error) {
      if (active()) status.textContent = error.message;
    } finally {
      busy = false;
      if (active()) syncButtons();
    }
  }

  select.addEventListener('change', syncButtons);
  pointButton.addEventListener('click', () => changeLocation('point'));
  cityButton.addEventListener('click', () => changeLocation('city'));
  loadLocation();
  return loadLocation;
}

let accountModalTrigger=null;
async function saveArchivedProfileName(label, form){
  const button=form.querySelector('button');
  const input=form.elements.profile_name;
  const result=form.querySelector('[role="status"]');
  button.disabled=true;
  result.textContent='';
  try {
    const response=await fetch('/api/accounts/profile-name',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({label,name:input.value})
    });
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось сохранить имя.');
    if (form.isConnected) {
      input.value=data.name;
      form.closest('.modal-box').querySelector('[data-account-name]').textContent=data.name;
      result.textContent='Имя сохранено.';
    }
    refreshAccountStats();
  } catch(error) {
    result.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

function stopRedoPoll(box){
  if(box&&box._redoTimer){
    clearInterval(box._redoTimer);
    box._redoTimer=null;
  }
}

function stopVideoRedoPoll(box){
  if(box&&box._videoRedoTimer){
    clearInterval(box._videoRedoTimer);
    box._videoRedoTimer=null;
  }
}

function closeAccountModal(){
  accountModalRequest++;
  const box=document.getElementById('acctModalBox');
  stopRedoPoll(box);
  stopVideoRedoPoll(box);
  box._chatRequests?.abort();
  box.querySelector('#accountChatsPanel')?.replaceChildren();
  document.getElementById('acctModal').style.display='none';
  delete box.dataset.accountLabel;
  accountModalTrigger?.focus();
  accountModalTrigger=null;
}
document.addEventListener('keydown', event => {
  if(event.key==='Escape' && document.getElementById('acctModal').style.display==='flex') closeAccountModal();
});

let accountChatsKey = '';
const accountChatDate = new Intl.DateTimeFormat('ru-RU', {dateStyle:'short', timeStyle:'short'});

function mountAccountChats(box, label) {
  const panel = box.querySelector('#accountChatsPanel');
  const profile = box.querySelector('#accountProfilePanel');
  const tabs = [box.querySelector('[data-profile-tab]'), box.querySelector('[data-chats-tab]')];
  const controller = new AbortController();
  box._chatRequests = controller;
  let initialized = false;
  let selection = null;
  let listPage = 1;
  let listSaved = false;
  let listPending = false;
  let contactIds = new Set();

  panel.innerHTML = '<form class="account-chat-key" hidden>'
    +'<label class="l" for="accountChatKey">Ключ доступа к чатам</label>'
    +'<input id="accountChatKey" type="password" autocomplete="off" required> '
    +'<button class="copy-btn" type="submit">Открыть</button></form>'
    +'<div class="account-chat-grid">'
    +'<div class="account-chat-list"><div class="account-chat-bar">'
    +'<strong class="account-chat-name">Чаты</strong><button class="copy-btn" type="button" data-refresh-list>Обновить</button></div>'
    +'<p class="hint" data-list-status role="status" hidden></p>'
    +'<div class="account-chat-scroll" data-contacts></div>'
    +'<button class="copy-btn" type="button" data-more-chats hidden>Ещё чаты</button></div>'
    +'<div class="account-chat-thread"><div class="account-chat-bar">'
    +'<button class="copy-btn chat-list-back" type="button">К чатам</button>'
    +'<strong class="account-chat-name" data-thread-title>Выбери чат</strong>'
    +'<button class="copy-btn" type="button" data-refresh-thread hidden>Обновить</button></div>'
    +'<p class="hint" data-thread-status role="status" hidden></p>'
    +'<button class="copy-btn" type="button" data-older-messages hidden>Ранние сообщения</button>'
    +'<div class="account-chat-scroll account-chat-messages" aria-label="Переписка" tabindex="0"></div></div></div>';
  const grid = panel.querySelector('.account-chat-grid');
  const keyForm = panel.querySelector('form');
  const contacts = panel.querySelector('[data-contacts]');
  const listStatus = panel.querySelector('[data-list-status]');
  const threadStatus = panel.querySelector('[data-thread-status]');
  const threadTitle = panel.querySelector('[data-thread-title]');
  const history = panel.querySelector('.account-chat-messages');
  const moreChats = panel.querySelector('[data-more-chats]');
  const olderMessages = panel.querySelector('[data-older-messages]');
  const refreshList = panel.querySelector('[data-refresh-list]');
  const refreshThread = panel.querySelector('[data-refresh-thread]');
  let retryAfterUnlock = null;

  function setStatus(element, text) {
    element.textContent = text;
    element.hidden = !text;
  }

  function showTab(showChats) {
    tabs[0].setAttribute('aria-pressed', String(!showChats));
    tabs[1].setAttribute('aria-pressed', String(showChats));
    profile.hidden = showChats;
    panel.hidden = !showChats;
    box.classList.toggle('modal-box--chats', showChats);
    if (showChats && !initialized) {
      initialized = true;
      loadChats(1);
    }
  }

  async function chatPage(params, retry) {
    const headers = accountChatsKey ? {'X-Twinby-Chats-Key':accountChatsKey} : {};
    const query = new URLSearchParams({label, ...params});
    const response = await fetch('/api/accounts/chats?' + query, {
      headers, cache:'no-store', signal:controller.signal
    });
    const data = await response.json();
    if (data.unlock_required) {
      accountChatsKey = '';
      retryAfterUnlock = retry;
      keyForm.hidden = false;
      if (!panel.hidden) keyForm.querySelector('input').focus();
    }
    if (!response.ok) throw new Error(data.error || 'Не удалось загрузить чаты.');
    return data;
  }

  function contactName(chat) {
    return (chat.name || 'Чат ' + chat.id) + (chat.age ? ', ' + chat.age : '');
  }

  function messageText(message) {
    return message.text || (message.attachment ? 'Вложение' : 'Сообщение без текста');
  }

  async function loadChats(page) {
    if (listPending || controller.signal.aborted) return;
    listPending = true;
    moreChats.disabled = refreshList.disabled = true;
    setStatus(listStatus, 'Загрузка чатов…');
    try {
      const data = await chatPage({page, saved:page > 1 && listSaved ? '1' : '0'}, () => loadChats(page));
      if (page === 1) {
        contacts.replaceChildren();
        contactIds = new Set();
      }
      for (const chat of data.chats) {
        if (contactIds.has(chat.id)) continue;
        contactIds.add(chat.id);
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'chat-contact';
        button.dataset.chatId = chat.id;
        button.setAttribute('aria-pressed', String(selection?.id === chat.id));
        const title = document.createElement('strong');
        title.textContent = contactName(chat);
        button.append(title);
        if (chat.last_message) {
          const preview = document.createElement('small');
          const last = chat.last_message;
          preview.textContent = (last.direction === 'outgoing' ? 'Ты: ' : '') + messageText(last);
          button.append(preview);
        }
        button.addEventListener('click', () => openChat(chat));
        contacts.append(button);
      }
      listPage = page;
      listSaved = data.source === 'saved';
      moreChats.hidden = !data.has_more;
      setStatus(listStatus, listSaved
        ? [data.notice, 'Показаны сохранённые отправки.'].filter(Boolean).join(' ')
        : contactIds.size ? '' : 'Здесь пока нет чатов.');
    } catch (error) {
      if (error.name !== 'AbortError') setStatus(listStatus, error.message);
    } finally {
      listPending = false;
      moreChats.disabled = refreshList.disabled = false;
    }
  }

  function openChat(chat) {
    const button = Array.from(contacts.children).find(row => row.dataset.chatId === chat.id);
    selection = {id:chat.id, page:1, pending:false, messageIds:new Set()};
    for (const row of contacts.children) row.setAttribute('aria-pressed', String(row === button));
    grid.dataset.open = '';
    threadTitle.textContent = contactName(chat);
    refreshThread.hidden = false;
    olderMessages.hidden = true;
    history.replaceChildren();
    history.focus();
    loadMessages(selection, 1);
  }

  async function loadMessages(thread, page) {
    if (!thread || thread.pending || controller.signal.aborted) return;
    thread.pending = true;
    olderMessages.disabled = refreshThread.disabled = true;
    setStatus(threadStatus, 'Загрузка сообщений…');
    try {
      const data = await chatPage({chat_id:thread.id, page}, () => {
        if (selection === thread) loadMessages(thread, page);
      });
      if (selection !== thread) return;
      if (page === 1) thread.messageIds.clear();
      const messages = data.messages.slice().sort((a,b) => (Date.parse(a.timestamp) || 0) - (Date.parse(b.timestamp) || 0));
      const bubbles = document.createDocumentFragment();
      for (const message of messages) {
        if (message.id && thread.messageIds.has(message.id)) continue;
        if (message.id) thread.messageIds.add(message.id);
        const bubble = document.createElement('div');
        bubble.className = 'chat-message';
        bubble.dataset.direction = message.direction;
        bubble.textContent = messageText(message);
        const timestamp = Date.parse(message.timestamp);
        if (Number.isFinite(timestamp)) {
          const time = document.createElement('time');
          time.dateTime = message.timestamp;
          time.textContent = accountChatDate.format(timestamp);
          bubble.append(time);
        }
        bubbles.append(bubble);
      }
      if (page === 1) {
        history.replaceChildren(bubbles);
        history.scrollTop = history.scrollHeight;
      } else {
        const oldHeight = history.scrollHeight;
        history.prepend(bubbles);
        history.scrollTop += history.scrollHeight - oldHeight;
      }
      thread.page = page;
      olderMessages.hidden = !data.has_more;
      setStatus(threadStatus, data.source === 'saved'
        ? [data.notice, 'Показано сохранённое сообщение.'].filter(Boolean).join(' ')
        : history.childElementCount ? '' : 'В чате пока нет сообщений.');
    } catch (error) {
      if (selection === thread && error.name !== 'AbortError') setStatus(threadStatus, error.message);
    } finally {
      thread.pending = false;
      if (selection === thread) olderMessages.disabled = refreshThread.disabled = false;
    }
  }

  tabs[0].addEventListener('click', () => showTab(false));
  tabs[1].addEventListener('click', () => showTab(true));
  refreshList.addEventListener('click', () => loadChats(1));
  moreChats.addEventListener('click', () => loadChats(listPage + 1));
  refreshThread.addEventListener('click', () => loadMessages(selection, 1));
  olderMessages.addEventListener('click', () => loadMessages(selection, selection.page + 1));
  panel.querySelector('.chat-list-back').addEventListener('click', () => {
    delete grid.dataset.open;
    contacts.querySelector('[aria-pressed="true"]')?.focus();
  });
  keyForm.addEventListener('submit', event => {
    event.preventDefault();
    const input = keyForm.querySelector('input');
    accountChatsKey = input.value.trim();
    input.value = '';
    keyForm.hidden = true;
    retryAfterUnlock?.();
  });
}

async function checkAccountOnboarding(label, button){
  const box=button.closest('.modal-box');
  const status=box.querySelector('[data-onboarding-status]');
  const result=box.querySelector('[data-onboarding-result]');
  const failure='Не удалось проверить статус. Попробуй ещё раз.';
  button.disabled=true;
  result.textContent='Проверяю статус в Twinby…';
  result.hidden=false;
  try {
    const response=await fetch('/api/accounts/onboarding-status',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({label})
    });
    const data=await response.json();
    if(data.blocked && box.dataset.accountLabel===label){
      box.dataset.accountBlocked='true';
      refreshAccountStats();
    }
    if(!response.ok || !data.ok){
      result.textContent=data.error||failure;
      return;
    }
    status.textContent=onboardingStatusText(data.onboarded);
    result.textContent=data.onboarded?'Статус обновлён.':'Продолжи онбординг в Twinby под этим аккаунтом и проверь статус снова.';
  } catch {
    result.textContent=failure;
  } finally {
    button.disabled=false;
  }
}

function applyRedoStatus(label, data){
  const box=document.getElementById('acctModalBox');
  if(!box || box.dataset.accountLabel!==label) return;
  const status=box.querySelector('[data-onboarding-status]');
  const result=box.querySelector('[data-onboarding-result]');
  const logBox=box.querySelector('[data-onboarding-log]');
  const button=box.querySelector('[data-redo-onboarding]');
  if(logBox && Array.isArray(data.log) && data.log.length){
    logBox.hidden=false;
    logBox.textContent=data.log.join('\\n');
    logBox.scrollTop=logBox.scrollHeight;
  }
  if(data.running){
    if(result){
      result.hidden=false;
      result.textContent='Меняю прокси и прохожу онбординг с нуля…';
    }
    if(button) button.disabled=true;
    return;
  }
  stopRedoPoll(box);
  if(button) button.disabled=false;
  if(status) status.textContent=onboardingStatusText(data.onboarded, data.error);
  if(result){
    result.hidden=false;
    if(data.onboarded){
      result.textContent='Онбординг пройден'
        +(data.proxy?' · прокси '+data.proxy:'')
        +(data.city?' · '+data.city:'')
        +(data.video_verified?' · видео подтверждено':'');
    }else{
      result.textContent=data.error?onboardingErrorText(data.error):'Онбординг не завершился.';
    }
  }
  if(data.onboarded && data.name){
    const title=box.querySelector('#acctModalTitle');
    if(title) title.textContent=data.name;
  }
  const accounts=typeof ACCOUNTS_CACHE==='undefined'?window._ACCOUNTS:ACCOUNTS_CACHE;
  if(accounts && Object.hasOwn(accounts, label)){
    accounts[label].onboarded=!!data.onboarded;
    accounts[label].onboard_error=data.error||'';
    if(data.name) accounts[label].display_name=data.name;
    if(data.city) {
      const location = {city:data.city, city_point:data.city_point || accounts[label].city_point};
      updateAccountLocation(label, location);
      box.querySelector('[data-account-location]').innerHTML=accountLocation(location);
      box._reloadLocation?.();
    }
    if(data.onboarded) accounts[label].video_verified=!!data.video_verified;
  }
}

function watchRedoOnboarding(label, button){
  const box=button.closest('.modal-box');
  stopRedoPoll(box);
  button.disabled=true;
  const result=box.querySelector('[data-onboarding-result]');
  result.hidden=false;
  result.textContent='Меняю прокси и прохожу онбординг с нуля…';
  box._redoTimer=setInterval(async()=>{
    if(box.dataset.accountLabel!==label){
      stopRedoPoll(box);
      return;
    }
    try{
      const response=await fetch('/api/accounts/redo-onboarding?label='+encodeURIComponent(label));
      const data=await response.json();
      if(!response.ok || data.ok===false){
        stopRedoPoll(box);
        button.disabled=false;
        result.textContent=data.error||'Не удалось пройти онбординг.';
        return;
      }
      applyRedoStatus(label, data);
    }catch{
      stopRedoPoll(box);
      button.disabled=false;
      result.textContent='Не удалось получить статус. Открой аккаунт ещё раз.';
    }
  }, 1000);
}

async function redoAccountOnboarding(label, button){
  if(!confirm('Сменить прокси и пройти онбординг заново для этого аккаунта?')) return;
  const box=button.closest('.modal-box');
  const result=box.querySelector('[data-onboarding-result]');
  const logBox=box.querySelector('[data-onboarding-log]');
  button.disabled=true;
  result.hidden=false;
  result.textContent='Меняю прокси и прохожу онбординг с нуля…';
  if(logBox){
    logBox.hidden=true;
    logBox.textContent='';
  }
  try{
    const response=await fetch('/api/accounts/redo-onboarding',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({label})
    });
    const data=await response.json();
    if(!response.ok || data.ok===false){
      result.textContent=data.error||'Не удалось запустить онбординг.';
      button.disabled=false;
      return;
    }
    watchRedoOnboarding(label, button);
  }catch{
    result.textContent='Не удалось запустить онбординг. Попробуй ещё раз.';
    button.disabled=false;
  }
}

function applyVideoRedoStatus(label, data){
  const box=document.getElementById('acctModalBox');
  if(!box || box.dataset.accountLabel!==label) return;
  const status=box.querySelector('[data-video-status]');
  const result=box.querySelector('[data-video-result]');
  const logBox=box.querySelector('[data-video-log]');
  const button=box.querySelector('[data-redo-video]');
  if(logBox && Array.isArray(data.log) && data.log.length){
    logBox.hidden=false;
    logBox.textContent=data.log.join('\\n');
    logBox.scrollTop=logBox.scrollHeight;
  }
  if(data.running){
    if(result){
      result.hidden=false;
      result.textContent='Пробую видео из пула…';
    }
    if(button) button.disabled=true;
    return;
  }
  stopVideoRedoPoll(box);
  if(button) button.disabled=false;
  if(status) status.textContent=data.video_verified?'Подтверждено':'—';
  if(result){
    result.hidden=false;
    result.textContent=data.video_verified?'Видео подтверждено'
      :(data.error?('Не прошло: '+data.error):'Видео не прошло верификацию (весь пул перебран).');
  }
  const accounts=typeof ACCOUNTS_CACHE==='undefined'?window._ACCOUNTS:ACCOUNTS_CACHE;
  if(accounts && Object.hasOwn(accounts, label)) accounts[label].video_verified=!!data.video_verified;
}

function watchRedoVideo(label, button){
  const box=button.closest('.modal-box');
  stopVideoRedoPoll(box);
  button.disabled=true;
  const result=box.querySelector('[data-video-result]');
  result.hidden=false;
  result.textContent='Пробую видео из пула…';
  box._videoRedoTimer=setInterval(async()=>{
    if(box.dataset.accountLabel!==label){
      stopVideoRedoPoll(box);
      return;
    }
    try{
      const response=await fetch('/api/accounts/redo-video?label='+encodeURIComponent(label));
      const data=await response.json();
      if(!response.ok || data.ok===false){
        stopVideoRedoPoll(box);
        button.disabled=false;
        result.textContent=data.error||'Не удалось пройти верификацию.';
        return;
      }
      applyVideoRedoStatus(label, data);
    }catch{
      stopVideoRedoPoll(box);
      button.disabled=false;
      result.textContent='Не удалось получить статус. Открой аккаунт ещё раз.';
    }
  }, 1000);
}

async function redoAccountVideo(label, button){
  const box=button.closest('.modal-box');
  const result=box.querySelector('[data-video-result]');
  const logBox=box.querySelector('[data-video-log]');
  button.disabled=true;
  result.hidden=false;
  result.textContent='Пробую видео из пула…';
  if(logBox){
    logBox.hidden=true;
    logBox.textContent='';
  }
  try{
    const response=await fetch('/api/accounts/redo-video',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({label})
    });
    const data=await response.json();
    if(!response.ok || data.ok===false){
      result.textContent=data.error||'Не удалось запустить верификацию.';
      button.disabled=false;
      return;
    }
    watchRedoVideo(label, button);
  }catch{
    result.textContent='Не удалось запустить верификацию. Попробуй ещё раз.';
    button.disabled=false;
  }
}

async function saveAccountFlag(label, checkbox){
  const flag=checkbox.name;
  const enabled=checkbox.checked;
  const controls=checkbox.closest('.account-flags');
  const inputs=controls.querySelectorAll('input');
  const error=controls.querySelector('[role="status"]');
  for(const input of inputs) input.disabled=true;
  error.hidden=true;
  try {
    const response=await fetch('/api/accounts/'+encodeURIComponent(label)+'/flags',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({[flag]:enabled})
    });
    if(!response.ok || !(await response.json()).ok) throw new Error();
    const cache=typeof ACCOUNTS_CACHE==='undefined'?null:ACCOUNTS_CACHE;
    for(const accounts of [window._ACCOUNTS, cache]){
      if(accounts && Object.hasOwn(accounts, label)) accounts[label][flag]=enabled;
    }
    for(const view of document.querySelectorAll('[data-account-label]')){
      if(view.dataset.accountLabel!==label) continue;
      const status=view.querySelector('[data-account-flag="'+flag+'"]');
      if(status){
        status.dataset.enabled=String(enabled);
        const value=status.querySelector('strong');
        if(value) value.textContent=accountStatusText(enabled);
      }
      const input=view.querySelector('.account-flags input[name="'+flag+'"]');
      if(input) input.checked=enabled;
    }
    if(flag==='premium' && typeof reorderPresetAccounts === 'function') reorderPresetAccounts();
  } catch {
    checkbox.checked=!enabled;
    error.textContent='Не удалось сохранить статус. Попробуйте ещё раз.';
    error.hidden=false;
  } finally {
    for(const input of inputs) input.disabled=false;
  }
}

function copyVkField(button) {
  const field = button.dataset.vkField;
  if (field !== 'vk_id' && field !== 'vk_pass') return;
  const label = button.closest('[data-account-label]').dataset.accountLabel;
  const accounts = typeof ACCOUNTS_CACHE === 'undefined' ? window._ACCOUNTS : ACCOUNTS_CACHE;
  const value = accounts && Object.hasOwn(accounts, label) ? accounts[label][field] : '';
  if (value) return copyText(button, String(value));
}

function checkAccountEmailCode(button) {
  const label = button.closest('[data-account-label]').dataset.accountLabel;
  const status = button.closest('[data-account-label]').querySelector('[data-email-code-status]');
  const original = button.textContent;
  button.disabled = true;
  button.textContent = 'Проверяю...';
  fetch('/api/accounts/' + encodeURIComponent(label) + '/email-code')
    .then(r => r.json()).then(d => {
      if (!status) return;
      if (!d.ok) { status.textContent = d.error || 'Ошибка'; status.dataset.code = ''; status.hidden = false; return; }
      status.dataset.code = d.code || '';
      status.textContent = d.code ? ('Код: ' + d.code) : (d.note || 'Кода пока нет.');
      status.hidden = false;
    })
    .catch(e => { if (status) { status.textContent = 'Ошибка запроса: ' + e; status.dataset.code = ''; status.hidden = false; } })
    .finally(() => { button.disabled = false; button.textContent = original; });
}

function copyEmailCode(span) {
  if (!span.dataset.code) return;
  copyText(span, span.dataset.code);
}

async function copyText(button, value = button.dataset.copy || '') {
  const original = button.dataset.original || button.textContent;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
    } else {
      throw new Error('clipboard API unavailable');
    }
  } catch (_) {
    const field = document.createElement('textarea');
    field.value = value;
    field.setAttribute('readonly', '');
    field.style.position = 'fixed';
    field.style.opacity = '0';
    document.body.appendChild(field);
    field.select();
    field.setSelectionRange(0, field.value.length);
    const copied = document.execCommand('copy');
    field.remove();
    if (!copied) {
      button.textContent = 'Не удалось';
      setTimeout(() => button.textContent = original, 1800);
      return;
    }
  }
  button.dataset.original = original;
  button.textContent = 'Скопировано';
  setTimeout(() => button.textContent = original, 1200);
}
</script>
</body></html>
"""

PAGE_MAIN = """
<form method="post" action="/" enctype="multipart/form-data">
  <label class="l">Access token (JWT)</label>
  <textarea id="token" name="token" required placeholder="Введите JWT-токен">{{ f.token }}</textarea>

  <label class="l"><input type="checkbox" name="profile_only" {{ 'checked' if f.profile_only }}>
    Только профиль (онбординг на этом аккаунте уже пройден)</label>

  <fieldset><legend>Онбординг</legend>
    <label class="l">Имя</label><input type="text" name="name" value="{{ f.name }}">
    <label class="l">Дата рождения</label><input type="date" name="birthday" value="{{ f.birthday }}">
    <label class="l">Пол</label>
    <div class="chips">
      <label class="chip"><input type="radio" name="gender" value="m" {{ 'checked' if f.gender=='m' }}><span>Мужской</span></label>
      <label class="chip"><input type="radio" name="gender" value="f" {{ 'checked' if f.gender=='f' }}><span>Женский</span></label>
    </div>
    <label class="l">Фото (.webp / .jpg / .png)</label><input type="file" name="photo" accept="image/*">
    <label class="l">Target ID (очисти поле, чтобы получить список в логе)</label>
    <input type="text" name="target_id" value="{{ f.target_id }}">
    <label class="l">Interview ID (очисти поле, чтобы получить список в логе)</label>
    <input type="text" name="interview_id" value="{{ f.interview_id }}">
  </fieldset>

  <fieldset><legend>Видео-верификация (опционально)</legend>
    <label class="l">Видео для /api/photo/liveness/v2 (.mp4, как записывает приложение)</label>
    <input type="file" name="liveness_video" accept="video/mp4,.mp4">
    <label><input type="checkbox" name="vflip"> Перевернуть видео (vflip)</label>
    <p class="hint">Видео автоматически конвертируется в формат Android MediaRecorder (640x480, Baseline, без аудио).
      Если поле пустое — шаг пропускается.</p>
  </fieldset>

  <fieldset><legend>Фото профиля</legend>
    <p class="hint">Загрузи фото для анкеты. Первое фото = аватар. При "Bad photo" автоматически попробует следующее.</p>
    <div id="photoSection">
      <div id="currentPhotos" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px"></div>
      <input type="file" id="photoFiles" multiple accept="image/*" style="margin-bottom:6px">
      <label class="l">Кол-во фото для загрузки (макс)</label>
      <input type="number" id="photoCount" value="3" min="1" max="10" style="max-width:80px">
      <button type="button" class="go" onclick="uploadPhotos()" style="margin-top:6px">Загрузить фото</button>
      <div id="photoLog" style="margin-top:6px;font-size:13px"></div>
    </div>
<script>
function getToken(){
  const t=document.querySelector('textarea[name=token]');
  return t?(t.value||'').trim().replace(/^["']+|["']+$/g,''):'';
}
function loadCurrentPhotos(){
  const token=getToken(); if(!token) return;
  fetch('/my-photos',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token})})
  .then(r=>r.json()).then(data=>{
    const box=document.getElementById('currentPhotos'); box.innerHTML='';
    (data.photos||[]).forEach(p=>{
      const div=document.createElement('div');
      div.style.cssText='position:relative;width:80px;height:80px;border-radius:8px;overflow:hidden;border:2px solid '+(p.is_avatar?'#4f4':'#555');
      div.innerHTML='<img src="'+p.url+'" style="width:100%;height:100%;object-fit:cover">'
        +'<div style="position:absolute;top:0;right:0;background:rgba(0,0,0,.7);color:#f66;cursor:pointer;padding:2px 5px;font-size:11px" onclick="deletePhoto(\''+p.id+'\')">✕</div>'
        +'<div style="position:absolute;bottom:0;left:0;right:0;background:rgba(0,0,0,.7);color:#fff;font-size:10px;text-align:center">'+( p.is_avatar?'аватар':'#'+p.order)+'</div>';
      box.appendChild(div);
    });
  });
}
function deletePhoto(pid){
  if(!confirm('Удалить фото?')) return;
  const token=getToken();
  fetch('/delete-photo',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token,photo_id:pid})})
  .then(r=>r.json()).then(d=>{
    document.getElementById('photoLog').innerText=d.ok?'Удалено':'Ошибка: '+(d.error||d.status);
    loadCurrentPhotos();
  });
}
function uploadPhotos(){
  const token=getToken(); if(!token){alert('Вставь JWT');return;}
  const files=document.getElementById('photoFiles').files;
  const maxCount=parseInt(document.getElementById('photoCount').value)||3;
  if(!files.length){alert('Выбери файлы');return;}
  const log=document.getElementById('photoLog');
  const fd=new FormData();
  fd.append('token',token);
  fd.append('order','1');
  const count=Math.min(files.length,maxCount);
  for(let i=0;i<count;i++) fd.append('photos',files[i]);
  log.innerText='Загружаю '+count+' фото...';
  fetch('/upload-photo',{method:'POST',body:fd}).then(r=>r.json()).then(data=>{
    const res=data.results||[];
    let ok=0,bad=0,badFiles=[];
    res.forEach(r=>{
      if(r.ok) ok++;
      else{ bad++; badFiles.push(r.filename+': '+(r.message||'error')); }
    });
    log.innerHTML='Загружено: '+ok+', отклонено: '+bad+(badFiles.length?'<br>'+badFiles.join('<br>'):'');
    loadCurrentPhotos();
  }).catch(e=>{log.innerText='Ошибка: '+e;});
}
document.addEventListener('DOMContentLoaded',()=>{setTimeout(loadCurrentPhotos,500);});
</script>
  </fieldset>

  <fieldset><legend>Профиль (ничего не выбрано = не трогать)</legend>
    <label class="l">О себе</label><textarea name="about">{{ f.about }}</textarea>

    <label class="l">Рост, см ({{ hmin }}–{{ hmax }})</label>
    <input type="text" name="height" value="{{ f.height }}" inputmode="numeric" style="max-width:140px">

    <label class="l">Город (начни вводить название и выбери из подсказок)</label>
    <input type="text" id="cityQ" autocomplete="off" placeholder="Введите город">
    <input type="hidden" name="city_id" id="cityId" value="{{ f.city_id }}">
    <input type="hidden" name="city_name" id="cityName" value="{{ f.city_name }}">
    <div class="sug" id="citySug"></div>
    <div id="cityPick">{% if f.city_name %}Выбран: {{ f.city_name }}{% endif %}</div>

    <label class="l">Религия</label>
    <div class="chips">
      {% for rid, rname in religions %}
      <label class="chip"><input type="radio" name="religion_id" value="{{ rid }}" {{ 'checked' if f.religion_id==rid }}><span>{{ rname }}</span></label>
      {% endfor %}
      <label class="chip"><input type="radio" name="religion_id" value="" {{ 'checked' if not f.religion_id }}><span>не менять</span></label>
    </div>

    {% for key, title, opts in singles %}
    <label class="l">{{ title }}</label>
    <div class="chips">
      {% for v, t in opts %}
      <label class="chip"><input type="radio" name="{{ key }}" value="{{ v }}" {{ 'checked' if f[key]==v }}><span>{{ t }}</span></label>
      {% endfor %}
      <label class="chip"><input type="radio" name="{{ key }}" value="" {{ 'checked' if not f[key] }}><span>не менять</span></label>
    </div>
    {% endfor %}
    <p class="hint">Числа за кнопками образования, детей, алкоголя и курения из HAR не подтверждены (см. комментарий в app.py).</p>

    <label class="l">Языки</label>
    <input type="text" id="langFilter" placeholder="Поиск языка">
    <div class="chips" id="langs">
      {% for lid, lname in languages %}
      <label class="chip" data-n="{{ lname|lower }}"><input type="checkbox" name="language" value="{{ lid }}" {{ 'checked' if lid in f.language }}><span>{{ lname }}</span></label>
      {% endfor %}
    </div>

    <label class="l">Интересы</label>
    {% for g, items in groups.items() %}
    <h4>{{ g }}</h4>
    <div class="chips">
      {% for iid, iname in items %}
      <label class="chip"><input type="checkbox" name="interest" value="{{ iid }}" {{ 'checked' if iid in f.interest }}><span>{{ iname }}</span></label>
      {% endfor %}
    </div>
    {% endfor %}

    <label class="l"><input type="checkbox" name="zodiac_touch" {{ 'checked' if f.zodiac_touch }}> Отправить настройку знака зодиака</label>
    <label class="l"><input type="checkbox" name="zodiac" {{ 'checked' if f.zodiac }}> Показывать знак зодиака</label>
  </fieldset>

  <label class="l"><input type="checkbox" name="dry_run" {{ 'checked' if f.dry_run }}> dry-run (ничего не отправлять, GET-запросы выполняются)</label>
  <button class="go" type="submit" name="mode" value="full">Запустить (онбординг / профиль / верификация)</button>
</form>
<script>
const $ = id => document.getElementById(id);
let timer = null;
$('cityQ').addEventListener('input', () => {
  clearTimeout(timer);
  const q = $('cityQ').value.trim();
  if (q.length < 2) { $('citySug').textContent = ''; return; }
  timer = setTimeout(async () => {
    const box = $('citySug');
    try {
      const r = await fetch('/city-search', {method: 'POST', headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({token: $('token').value.trim(), q})});
      const j = await r.json();
      box.textContent = '';
      if (j.error) { box.textContent = j.error; return; }
      if (!j.length) { box.textContent = 'ничего не найдено'; return; }
      j.slice(0, 12).forEach(c => {
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = c.name + (c.regionName ? ' (' + c.regionName + ')' : '');
        b.onclick = () => {
          $('cityId').value = c.id; $('cityName').value = c.name;
          $('cityPick').textContent = 'Выбран: ' + c.name + (c.regionName ? ' (' + c.regionName + ')' : '');
          box.textContent = '';
        };
        box.appendChild(b);
      });
    } catch (e) { box.textContent = 'ошибка поиска: ' + e; }
  }, 300);
});
$('langFilter').addEventListener('input', e => {
  const q = e.target.value.trim().toLowerCase();
  document.querySelectorAll('#langs .chip').forEach(l => { l.style.display = l.dataset.n.includes(q) ? '' : 'none'; });
});
</script>
"""

PAGE_MAIN = r"""
<p class="hint">Выбери сохранённый аккаунт. Параметры анкеты настраиваются отдельно во вкладке «Настройки».</p>
{% if accounts %}
<form method="post" action="/_legacy-onboarding" enctype="multipart/form-data">
  <label class="l" for="account_label">Аккаунт</label>
  <select id="account_label" name="account_label" required>
    <option value="">Выбери аккаунт</option>
    {% for label, acc in accounts.items() %}<option value="{{ label|e }}">{{ account_display_name(acc, label) }}{% if acc.user_id %} · {{ acc.user_id }}{% endif %}</option>{% endfor %}
  </select>
  {% for key in ['name','birthday','gender','target_id','interview_id','about','height','city_id','city_name','religion_id','education','children','alcohol','smoking'] %}<input type="hidden" name="{{ key }}" value="{{ f[key] }}">{% endfor %}
  {% for value in f.language %}<input type="hidden" name="language" value="{{ value }}">{% endfor %}
  {% for value in f.interest %}<input type="hidden" name="interest" value="{{ value }}">{% endfor %}
  {% if f.zodiac %}<input type="hidden" name="zodiac" value="1">{% endif %}
  {% if f.zodiac_touch %}<input type="hidden" name="zodiac_touch" value="1">{% endif %}
  <label class="l"><input type="checkbox" name="profile_only" value="1"> Только обновить профиль, без нового онбординга</label>
  <label class="l">Фото анкеты (.webp / .jpg / .png)</label><input type="file" name="photo" accept="image/*">
  <label class="l">Видео проверки (необязательно)</label><input type="file" name="liveness_video" accept="video/mp4,.mp4">
  <label class="l"><input type="checkbox" name="vflip" value="1"> Отразить видео по вертикали</label>
  <label class="l"><input type="checkbox" name="raw_video" value="1"> Без конвертации (raw, диагностика)</label>
  <label class="l"><input type="checkbox" name="dry_run" value="1"> Предпросмотр запросов (dry-run)</label>
  <button class="go" type="submit" name="mode" value="full">Запустить для выбранного аккаунта</button>
</form>
{% else %}<div class="acct-card"><div class="info">Сохранённых аккаунтов пока нет. Добавь аккаунт на вкладке «Аккаунты», затем вернись сюда.</div><a class="copy-btn" href="/accounts">Открыть аккаунты</a></div>{% endif %}
"""

PAGE_SETTINGS = r"""

<fieldset>
  <legend>VK аккаунты (пул для регистрации)</legend>
  {% if vk_added is not none %}<p class="ok">Добавлено новых аккаунтов в пул: {{ vk_added }}.</p>{% endif %}
  {% if vk_existing %}<p class="hint">Уже сохранены в исходных пресетах: {{ vk_existing }}.</p>{% endif %}
  {% if vk_cleared %}<p class="ok">Пул очищен, удалено токенов: {{ vk_cleared }}.</p>{% endif %}
  <p class="hint">В пуле сейчас: {{ vk_stats.total }} всего · {{ vk_stats.available }} доступно ·
    {{ vk_stats.used }} использовано.</p>
  <form method="post" action="/settings/vk-pool">
    <textarea name="vk_tokens_bulk"></textarea>
    <button class="go" type="submit">Добавить VK аккаунты</button>
  </form>
  <form method="post" action="/settings/vk-pool/clear" style="margin-top:10px" onsubmit="return confirm('Удалить ВСЕ VK-токены из пула (включая уже использованные)? Отменить нельзя.');">
    <button class="go danger" type="submit">Удалить все VK-токены из пула</button>
  </form>
</fieldset>

<fieldset id="govnoBox">
  <legend>Покупка аккаунтов (govno.to)</legend>
  <label class="l"><input type="checkbox" id="gv_buy_on_register"> Регистрация сама покупает новые аккаунты и регает только их (вместо пула)</label>
  <p class="hint" id="gvStatus">Загружаю…</p>
  <details id="gvMore">
    <summary style="cursor:pointer;margin:8px 0">Фильтры, лимиты, ручное управление</summary>
    <label class="l">Пароль доступа (только если задан GOVNO_BUY_KEY) <input type="text" id="gvKey" name="gv-pass-x" autocomplete="off" autocapitalize="off" spellcheck="false" style="max-width:260px;-webkit-text-security:disc"></label>
    <div id="gvForm" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:8px 14px;margin:10px 0">
      <label class="l">Цена от, ₽ (пусто = от 0) <input type="number" id="gv_price_from" min="0"></label>
      <label class="l">Цена до, ₽ (от 10) <input type="number" id="gv_max_price" min="10"></label>
      <label class="l">Страна телефона (через запятую) <input type="text" id="gv_mobile_countries" placeholder="Россия, Польша"></label>
      <label class="l">После подписок/спама <select id="gv_was_used_in_services"><option value="">неважно</option><option value="0">нет</option><option value="1">да</option></select></label>
      <label class="l">Перепродажа <select id="gv_is_resell"><option value="">неважно</option><option value="0">нет</option><option value="1">да</option></select></label>
      <label class="l">Продаётся мной <select id="gv_is_on_sale"><option value="">неважно</option><option value="0">нет</option><option value="1">да</option></select></label>
      <label class="l">Продавался мной <select id="gv_was_on_sale"><option value="">неважно</option><option value="0">нет</option><option value="1">да</option></select></label>
      <label class="l">Продавался раз от <input type="number" id="gv_sold_from" min="0"></label>
      <label class="l">Продавался раз до <input type="number" id="gv_sold_to" min="0"></label>
      <label class="l">Сортировка <select id="gv_sort"><option value="cheap">дешевле</option><option value="expensive">дороже</option><option value="new">новее</option><option value="old">старее</option></select></label>
      <label class="l">Пол <select id="gv_gender"><option value="">любой</option><option value="female">женский</option><option value="male">мужской</option></select></label>
      <label class="l">Возраст от <input type="number" id="gv_age_from" min="14" max="99"></label>
      <label class="l">Возраст до <input type="number" id="gv_age_to" min="14" max="99"></label>
      <label class="l">Страна аккаунта (как в govno.to) <input type="text" id="gv_country_title" placeholder="Россия"></label>
      <label class="l">Телефон привязан <select id="gv_has_mobile"><option value="">неважно</option><option value="1">да</option><option value="0">нет</option></select></label>
      <label class="l">Email привязан <select id="gv_has_email"><option value="">неважно</option><option value="1">да</option><option value="0">нет</option></select></label>
      <label class="l">2FA <select id="gv_has_2fa"><option value="">неважно</option><option value="1">да</option><option value="0">нет</option></select></label>
      <label class="l">Закрытый профиль <select id="gv_is_closed"><option value="">неважно</option><option value="1">да</option><option value="0">нет</option></select></label>
      <label class="l">Друзей от <input type="number" id="gv_friends_from" min="0"></label>
      <label class="l">Штук за ручную покупку <input type="number" id="gv_batch_size" min="1" max="100"></label>
      <label class="l">Лимит трат за сутки, ₽ <input type="number" id="gv_daily_cap" min="0"></label>
      <label class="l">Лимит трат всего, ₽ <input type="number" id="gv_total_cap" min="0"></label>
      <label class="l">Всегда оставлять на балансе, ₽ <input type="number" id="gv_reserve" min="0"></label>
      <label class="l">Цена перепродажи, ₽ (пусто = по цене покупки) <input type="number" id="gv_resell_price" min="10"></label>
    </div>
    <p class="hint">Всегда включено: покупка только аккаунтов с VK-токеном и перепродажа после успешной регистрации в Twinby.</p>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <button class="go" type="button" id="gvSave">Сохранить</button>
      <button class="go" type="button" id="gvPreview">Проверить (без покупки)</button>
      <button class="go" type="button" id="gvBuy">Купить в пул</button>
      <button class="go" type="button" id="gvCollect">Забрать последнюю покупку заново</button>
      <button class="go" type="button" id="gvResell">Перепродать сейчас</button>
      <button class="go" type="button" id="gvRefresh">Обновить</button>
      <button class="go" type="button" id="gvReset">Сбросить фильтры</button>
    </div>
    <pre id="gvOut" class="hint" style="white-space:pre-wrap;margin-top:10px"></pre>
  </details>
</fieldset>
<script>
(function(){
  var box=document.getElementById('govnoBox'); if(!box) return;
  var $=function(id){return document.getElementById(id);};
  var keyEl=$('gvKey'), out=$('gvOut'), status=$('gvStatus');
  try{keyEl.value=localStorage.getItem('govnoKey')||'';}catch(e){}
  var TRI=['has_mobile','has_email','has_2fa','is_closed','is_resell','was_used_in_services','is_on_sale','was_on_sale'];
  var NUM=['age_from','age_to','friends_from','price_from','sold_from','sold_to','max_price','batch_size','daily_cap','total_cap','reserve','resell_price'];
  var SEL=['gender','sort'], TXT=['country_title','mobile_countries'];
  function call(path,body){
    try{localStorage.setItem('govnoKey',keyEl.value);}catch(e){}
    var opt={method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-Govno-Key':keyEl.value.trim()}};
    if(body!==undefined) opt.body=JSON.stringify(body);
    return fetch(path,opt).then(function(r){return r.json().catch(function(){return {};}).then(function(d){
      if(!r.ok||d.ok===false) throw new Error(d.error||('HTTP '+r.status));
      return d;});});
  }
  function fill(c){
    TRI.forEach(function(k){$('gv_'+k).value=(c[k]===null||c[k]===undefined)?'':(c[k]?'1':'0');});
    NUM.forEach(function(k){$('gv_'+k).value=(c[k]===null||c[k]===undefined)?'':c[k];});
    $('gv_buy_on_register').checked=!!c.buy_on_register;
    SEL.concat(TXT).forEach(function(k){var v=c[k]; $('gv_'+k).value=Array.isArray(v)?v.join(', '):(v||'');});
  }
  function read(){
    var c={};
    TRI.forEach(function(k){var v=$('gv_'+k).value; c[k]=v===''?null:v==='1';});
    NUM.forEach(function(k){var v=$('gv_'+k).value; c[k]=v===''?null:Number(v);});
    c.buy_on_register=$('gv_buy_on_register').checked;
    SEL.concat(TXT).forEach(function(k){c[k]=$('gv_'+k).value;});
    return c;
  }
  function show(d){
    var head=[];
    if(d.balance!==undefined) head.push('баланс '+d.balance+' ₽');
    if(d.balance_error) head.push('баланс: ошибка '+d.balance_error);
    head.push('потрачено сегодня '+d.spent_today+' ₽');
    head.push('в пуле свободно '+d.pool.available);
    head.push('перепродажа: ждут '+d.resell_waiting+', выставлено '+d.resold);
    if(d.running) head.push('идёт покупка…');
    status.textContent=(d.token_set?'':'Не задан GOVNO_API_TOKEN. ')+head.join(' · ');
    var lines=[];
    if(d.ledger&&d.ledger.length){lines.push('Последние покупки:');
      d.ledger.forEach(function(r){lines.push(' '+r.ts+' · '+r.status+' · заказано '+r.count+' · потрачено '+r.spent+' ₽'+(r.purchase_id?' · #'+r.purchase_id:'')+(r.note?' · '+r.note:''));});}
    if(d.log&&d.log.length){lines.push('','Журнал:');d.log.forEach(function(l){lines.push(' '+l);});}
    out.textContent=lines.join('\n');
  }
  function refresh(remote){
    return call('/api/govno/state'+(remote?'?remote=1':'')).then(function(d){ fill(d.config); show(d); return d; })
      .catch(function(e){status.textContent='Ошибка: '+e.message;});
  }
  function save(msg){
    return call('/api/govno/config',read()).then(function(d){fill(d.config); if(msg) status.textContent=msg; return d;});
  }
  $('gv_buy_on_register').onchange=function(){
    save().then(function(){return refresh(false);}).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvRefresh').onclick=function(){refresh(true);};
  $('gvSave').onclick=function(){
    save('Сохранено.').then(function(){return refresh(false);}).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvReset').onclick=function(){
    if(!confirm('Вернуть фильтры и лимиты к значениям по умолчанию?')) return;
    var keep=$('gv_buy_on_register').checked;
    call('/api/govno/config',{buy_on_register:keep}).then(function(d){fill(d.config);return refresh(false);})
      .catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvPreview').onclick=function(){
    status.textContent='Проверяю…';
    save().then(function(){return call('/api/govno/preview',{});}).then(function(d){
      out.textContent=['Подходит аккаунтов: '+(d.matches===null?'неизвестно':d.matches),
        'Самые дешёвые: '+(d.sample_prices.length?d.sample_prices.join(', ')+' ₽':'нет'),
        'Баланс: '+d.balance+' ₽',
        'Можно купить сейчас: '+d.can_buy+' шт (максимум '+d.max_cost+' ₽)'+(d.reason?' — '+d.reason:''),
        'Потрачено: сегодня '+d.spent_today+' ₽, всего '+d.spent_total+' ₽'].join('\n');
      status.textContent='Проверка готова (ничего не куплено).';
    }).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvBuy').onclick=function(){
    var n=$('gv_batch_size').value||'?';
    if(!confirm('Купить до '+n+' аккаунтов в пул за деньги магазина? Потолок цены: '+$('gv_max_price').value+' ₽ за штуку.')) return;
    save().then(function(){return call('/api/govno/buy',{confirm:true});}).then(function(){
      status.textContent='Покупка запущена, смотри журнал.';
      var t=0, iv=setInterval(function(){refresh(false).then(function(d){ if((d&&!d.running)||++t>60) clearInterval(iv);});},3000);
    }).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvCollect').onclick=function(){
    call('/api/govno/state').then(function(d){
      var row=(d.ledger||[]).filter(function(r){return r.purchase_id;})[0];
      if(!row) throw new Error('Покупок ещё не было.');
      return call('/api/govno/collect',{purchase_id:row.purchase_id,force:true}).then(function(){
        status.textContent='Забираю покупку #'+row.purchase_id+', смотри журнал.'; setTimeout(function(){refresh(false);},4000);});
    }).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  $('gvResell').onclick=function(){
    save().then(function(){return call('/api/govno/resell',{});}).then(function(){
      status.textContent='Перепродажа запущена, смотри журнал.'; setTimeout(function(){refresh(false);},4000);
    }).catch(function(e){status.textContent='Ошибка: '+e.message;});
  };
  refresh(true);
})();
</script>

<fieldset id="proxy-pool">
  <legend>Прокси</legend>
  {% if proxy_added is not none %}<p class="ok">Добавлено новых прокси: {{ proxy_added }}.</p>{% endif %}
  {% if proxy_cleared %}<p class="ok">Пул прокси очищен.</p>{% endif %}
  <p class="hint">В пуле прокси сейчас: {{ proxy_stats.total }}.</p>
  <form method="post" action="/settings/proxy-pool">
    <textarea name="proxies_bulk"></textarea>
    <button class="go" type="submit">Добавить прокси</button>
  </form>
  <form method="post" action="/settings/proxy-pool/clear" style="margin-top:10px" onsubmit="return confirm('Очистить весь пул прокси?');">
    <button class="go danger" type="submit">Очистить пул прокси</button>
  </form>
</fieldset>

<fieldset id="banwords">
  <legend>Бановорды</legend>
  {% if bw_msg %}<p class="ok">{{ bw_msg }}</p>{% endif %}
  <form method="post" action="/settings/banwords">
    <textarea name="banwords_bulk"></textarea>
    <button class="go" type="submit">Добавить бановорды</button>
  </form>
  {% if f.banwords %}
  <p class="hint" style="margin-top:14px">В списке сейчас: {{ f.banwords|length }}. Нажми на слово, чтобы удалить его.</p>
  <div style="display:flex;flex-wrap:wrap;gap:6px">
    {% for w in f.banwords %}
    <form method="post" action="/settings/banwords/delete" style="margin:0">
      <input type="hidden" name="word" value="{{ w }}">
      <button type="submit" class="copy-btn" title="Удалить">{{ w }} ✕</button>
    </form>
    {% endfor %}
  </div>
  {% endif %}
  <form method="post" action="/settings/banwords/clear" style="margin-top:10px" onsubmit="return confirm('Очистить весь список бановорд?');">
    <button class="go danger" type="submit">Очистить бановорды</button>
  </form>
</fieldset>

<fieldset id="email-domains">
  <legend>Свои домены для Email-регистрации</legend>
  <p class="hint">Регистрация (Email+код) случайно берёт один домен из этого списка на каждую анкету —
    если Twinby начнёт банить по конкретному домену, остальные домены продолжат работать.
    Каждый домен должен сам иметь Cloudflare Email Routing (catch-all на тот же Gmail-ящик,
    что уже настроен через EMAIL_REG_IMAP_*), иначе код письма не придёт.
    Кроме своих доменов, регистрация вразнобой пробует и готовые temp-mail сервисы
    (catchmail.io, mail.cx, mail.td, mail.tm, tempmail.lol, GuerrillaMail, tempmail.plus, maildrop.cc,
    temp-mail.io, 10minutemail.net, dropmail.me, mailnesia.com) — сравнить, кто банится, можно
    по подписи "(сервис)" рядом с email в карточке анкеты.</p>
  {% if ed_msg %}<p class="ok">{{ ed_msg }}</p>{% endif %}
  <form method="post" action="/settings/email-domains">
    <textarea name="email_domains_bulk" placeholder="по домену на строку, например twbreg2.xyz"></textarea>
    <button class="go" type="submit">Добавить домены</button>
  </form>
  {% if f.email_domains %}
  <p class="hint" style="margin-top:14px">В пуле сейчас: {{ f.email_domains|length }}. Нажми на домен, чтобы удалить его.</p>
  <div style="display:flex;flex-wrap:wrap;gap:6px">
    {% for d in f.email_domains %}
    <form method="post" action="/settings/email-domains/delete" style="margin:0">
      <input type="hidden" name="domain" value="{{ d }}">
      <button type="submit" class="copy-btn" title="Удалить">{{ d }} ✕</button>
    </form>
    {% endfor %}
  </div>
  {% else %}
  <p class="hint" style="margin-top:14px">Пул пуст — регистрация использует только EMAIL_REG_DOMAIN по умолчанию.</p>
  {% endif %}
  <form method="post" action="/settings/email-domains/clear" style="margin-top:10px" onsubmit="return confirm('Очистить весь пул доменов?');">
    <button class="go danger" type="submit">Очистить пул доменов</button>
  </form>
</fieldset>

<fieldset id="mailbox-pool">
  <legend>Пул настоящих ящиков для Email-регистрации</legend>
  <p class="hint">Twinby банит анкеты на одноразовых почтах и на своём домене, а настоящий Gmail принял.
    Сюда — обычные ящики (Gmail / Outlook / Яндекс / Mail.ru…): один ящик = одна анкета, код читается
    по IMAP. Формат строки: <code>email:пароль</code> или <code>email:пароль|imap.хост</code> (хост по домену
    определяется сам). Gmail, Яндекс и Mail.ru требуют <b>пароль приложения</b> и включённый IMAP; у Outlook
    обычный пароль по IMAP больше не работает. Пока в пуле есть свободные ящики, регистрация берёт
    их, а не одноразовые сервисы. Пароли хранятся в файле на сервере открытым текстом.</p>
  {% if pool_msg %}<p class="ok">{{ pool_msg }}</p>{% endif %}
  <form method="post" action="/settings/mailbox-pool">
    <textarea name="mailbox_pool_bulk" placeholder="по ящику на строку: name@gmail.com:пароль_приложения"></textarea>
    <button class="go" type="submit">Добавить ящики</button>
  </form>
  <p class="hint" style="margin-top:14px">В пуле: {{ pool.total }} · свободно: <b>{{ pool.free }}</b> · использовано: {{ pool.used }} · нерабочих: {{ pool.bad }}</p>
  <div style="display:flex;gap:8px;flex-wrap:wrap">
    <form method="post" action="/settings/mailbox-pool/clear-used" style="margin:0"><button class="copy-btn" type="submit">Удалить использованные</button></form>
    <form method="post" action="/settings/mailbox-pool/clear" style="margin:0" onsubmit="return confirm('Очистить весь пул ящиков?');"><button class="go danger" type="submit">Очистить пул</button></form>
  </div>
</fieldset>

<fieldset>
  <legend>Города</legend>
  <p class="hint">При регистрации анкета получает выбранный город и случайную свободную точку в нём.</p>
  <div class="flex flex-wrap mb" style="gap:6px;display:flex;flex-wrap:wrap">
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

<script>
let CITIES = [];
let CITY_FILTER = 0;
let SELECTED_CITIES = new Set({{ (f.cities or []) | tojson }});

function loadCities(){
  fetch('/api/cities').then(r=>r.json()).then(data=>{ CITIES = data||[]; renderCities(); });
}
function filterCities(min){ CITY_FILTER = min; renderCities(); }
function saveSelectedCities(){
  fetch('/settings/cities',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({cities:Array.from(SELECTED_CITIES)})});
}
function toggleCity(name){
  if(SELECTED_CITIES.has(name)) SELECTED_CITIES.delete(name); else SELECTED_CITIES.add(name);
  saveSelectedCities(); renderCities();
}
function selectAllVisibleCities(){
  CITIES.filter(c=>c.population>=CITY_FILTER).forEach(c=>SELECTED_CITIES.add(c.name));
  saveSelectedCities(); renderCities();
}
function deselectAllVisibleCities(){
  CITIES.filter(c=>c.population>=CITY_FILTER).forEach(c=>SELECTED_CITIES.delete(c.name));
  saveSelectedCities(); renderCities();
}
function renderCities(){
  const vis = CITIES.filter(c=>c.population>=CITY_FILTER);
  const box = document.getElementById('cityChips');
  box.innerHTML = vis.map(c=>{
    const on = SELECTED_CITIES.has(c.name);
    const pop = c.population.toLocaleString('ru-RU');
    const pointLabel = c.point_count === 1 ? '1 точка' : c.point_count < 5 ? c.point_count+' точки' : c.point_count+' точек';
    return '<label class="chip"><input type="checkbox" '+(on?'checked':'')+' onchange="toggleCity(\''+c.name.replace(/'/g,"\\'")+'\')"><span>'+c.name+' <span style="opacity:.7">'+pop+' · '+pointLabel+'</span></span></label>';
  }).join('');
  document.getElementById('cityStats').innerText = 'выбрано: '+SELECTED_CITIES.size+' / показано: '+vis.length;
}
document.addEventListener('DOMContentLoaded', loadCities);
</script>

<fieldset>
  <legend>Пул фото для анкет</legend>
  <p class="hint">Загрузи сколько угодно фото — при регистрации анкеты софт случайно берёт одно из пула;
    если сервер его не примет («Bad photo»), берёт следующее случайное, пока не найдёт подходящее.</p>
  <label class="l"><input type="checkbox" id="photoUniq" onchange="savePhotoUniq()" {{ 'checked' if f.photo_uniq }}> Уникализировать фото перед загрузкой в анкету (зеркало, яркость, контраст, лёгкий кроп, пережатие)</label>
  <div id="photoUniqLog" role="status" style="margin:4px 0 10px;font-size:13px"></div>
  <input type="file" id="photoPoolFiles" multiple accept="image/*">
  <button type="button" class="go" onclick="uploadPhotoPool()" style="margin-top:6px">Добавить фото в пул</button>
  <button type="button" class="go danger" id="photoPoolClear" onclick="clearPhotoPool()" style="margin-top:6px" disabled>Очистить пул фото</button>
  <div id="photoPoolLog" role="status" style="margin-top:6px;font-size:13px"></div>
  <div id="photoPoolGrid" style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px"></div>
</fieldset>

<fieldset>
  <legend>Пул доп. фото для анкет</legend>
  <p class="hint">Главное фото берётся из пула выше — там должно быть нормальное лицо. Доп. фото берутся только из этого
    пула (можно природу и что угодно): при регистрации сразу после главного софт ставит выбранное число разных
    случайных фото; если сервер не примет («Bad photo») — берёт следующее.</p>
  <label class="l" for="extraPhotoCount">Сколько доп. фото ставить в анкету</label>
  <select id="extraPhotoCount" onchange="saveExtraPhotoCount()" style="max-width:220px">
    {% for n in range(0, 7) %}<option value="{{ n }}"{% if (f.extra_photo_count|int) == n %} selected{% endif %}>{{ n if n else "0 — не добавлять" }}</option>{% endfor %}
  </select>
  <div id="extraPhotoCountLog" role="status" style="margin:4px 0 10px;font-size:13px"></div>
  <input type="file" id="extraPhotoPoolFiles" multiple accept="image/*">
  <button type="button" class="go" onclick="uploadExtraPhotoPool()" style="margin-top:6px">Добавить доп. фото в пул</button>
  <button type="button" class="go danger" id="extraPhotoPoolClear" onclick="clearExtraPhotoPool()" style="margin-top:6px" disabled>Очистить пул доп. фото</button>
  <div id="extraPhotoPoolLog" role="status" style="margin-top:6px;font-size:13px"></div>
  <div id="extraPhotoPoolGrid" style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px"></div>
</fieldset>

<script>
(function(){
  let names=[];
  let clearing=false;
  let listRequest=0;
  const $=id=>document.getElementById(id);

  function render(files){
    names=files;
    const grid=$('extraPhotoPoolGrid');
    grid.replaceChildren();
    for(const name of files){
      const tile=document.createElement('div');
      tile.style.cssText='position:relative;width:70px;height:70px;border-radius:8px;overflow:hidden;border:1px solid var(--line)';
      const image=document.createElement('img');
      image.src='/extra-photo-pool-file/'+encodeURIComponent(name);
      image.alt=name;
      image.style.cssText='width:100%;height:100%;object-fit:cover';
      const remove=document.createElement('button');
      remove.type='button';
      remove.textContent='✕';
      remove.setAttribute('aria-label','Удалить '+name);
      remove.style.cssText='position:absolute;top:0;right:0;border:0;background:rgba(0,0,0,.7);color:var(--danger);cursor:pointer;padding:2px 5px;font-size:11px';
      remove.addEventListener('click',()=>removeOne(name));
      tile.append(image,remove);
      grid.appendChild(tile);
    }
    $('extraPhotoPoolClear').disabled=clearing || !files.length;
  }
  function load(){
    const requestNumber=++listRequest;
    return fetch('/api/extra-photo-pool',{cache:'no-store'})
      .then(r=>{ if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); })
      .then(d=>{
        if(requestNumber!==listRequest) return;
        render(d.files||[]);
        $('extraPhotoPoolLog').innerText='В пуле доп. фото: '+names.length;
      })
      .catch(e=>{ if(requestNumber===listRequest) $('extraPhotoPoolLog').innerText='Ошибка загрузки пула: '+e.message; });
  }
  function removeOne(name){
    if(!confirm('Удалить фото из пула?')) return;
    fetch('/settings/extra-photo-pool/'+encodeURIComponent(name),{method:'DELETE'}).then(r=>r.json()).then(()=>load());
  }
  window.uploadExtraPhotoPool=function(){
    const files=$('extraPhotoPoolFiles').files;
    if(!files.length){alert('Выбери файлы');return;}
    const fd=new FormData();
    for(let i=0;i<files.length;i++) fd.append('photos',files[i]);
    $('extraPhotoPoolLog').innerText='Загружаю...';
    fetch('/settings/extra-photo-pool',{method:'POST',body:fd})
      .then(r=>{ if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); })
      .then(d=>{
        $('extraPhotoPoolLog').innerText='Добавлено: '+d.added+(d.skipped?', пропущено: '+d.skipped:'')+'. Всего в пуле: '+d.total;
        $('extraPhotoPoolFiles').value='';
        load();
      })
      .catch(e=>{ $('extraPhotoPoolLog').innerText='Ошибка загрузки: '+e.message; });
  };
  window.clearExtraPhotoPool=async function(){
    const files=names;
    if(clearing || !files.length || !confirm('Удалить все доп. фото из пула? Количество: '+files.length+'.')) return;
    clearing=true;
    $('extraPhotoPoolClear').disabled=true;
    try{
      const response=await fetch('/settings/extra-photo-pool',{
        method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify(files)
      });
      const result=await response.json();
      if(!response.ok) throw new Error(result.error||('HTTP '+response.status));
      ++listRequest;
      render(result.files||[]);
      $('extraPhotoPoolLog').innerText='Удалено: '+result.deleted+(result.failed?', не удалось: '+result.failed:'')+'. В пуле доп. фото: '+names.length;
    }catch(e){
      $('extraPhotoPoolLog').innerText='Ошибка очистки: '+e.message;
      await load();
    }finally{
      clearing=false;
      $('extraPhotoPoolClear').disabled=!names.length;
    }
  };
  window.savePhotoUniq=function(){
    const box=$('photoUniq');
    const log=$('photoUniqLog');
    log.innerText='Сохраняю...';
    fetch('/settings/photo-uniq',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({on:box.checked})})
      .then(r=>r.json().then(d=>{ if(!r.ok) throw new Error(d.error||('HTTP '+r.status)); return d; }))
      .then(d=>{ log.innerText=d.on?'Сохранено: фото уникализируются.':'Сохранено: фото шлются как есть.'; })
      .catch(e=>{ log.innerText='Ошибка сохранения: '+e.message; box.checked=!box.checked; });
  };
  window.saveExtraPhotoCount=function(){
    const select=$('extraPhotoCount');
    const log=$('extraPhotoCountLog');
    log.innerText='Сохраняю...';
    fetch('/settings/extra-photo-count',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({count:parseInt(select.value,10)})})
      .then(r=>r.json().then(d=>{ if(!r.ok) throw new Error(d.error||('HTTP '+r.status)); return d; }))
      .then(d=>{ log.innerText=d.count?('Сохранено: '+d.count+' доп. фото в каждую новую анкету.'):'Сохранено: доп. фото не добавляются.'; })
      .catch(e=>{ log.innerText='Ошибка сохранения: '+e.message; });
  };
  document.addEventListener('DOMContentLoaded',load);
})();
</script>

<fieldset>
  <legend>Пул видео для верификации</legend>
  <p class="hint">Загрузи видео как для верификации лица в приложении. При регистрации софт случайно
    пробует до 3 видео из пула; если ни одно не прошло — анкета всё равно регистрируется, просто без
    верификации (это не критично, можно добавить видео и прогнать верификацию позже).</p>
  <input type="file" id="videoPoolFiles" multiple accept="video/*">
  <button type="button" class="go" onclick="uploadVideoPool()" style="margin-top:6px">Добавить видео в пул</button>
  <div id="videoPoolLog" style="margin-top:6px;font-size:13px"></div>
  <div id="videoPoolList" style="margin-top:8px;font-size:13px"></div>
</fieldset>

<script>
let photoPoolNames=[];
let photoPoolClearing=false;
let photoPoolListRequest=0;

function renderPhotoPool(files){
  photoPoolNames=files;
  const grid=document.getElementById('photoPoolGrid');
  grid.replaceChildren();
  for(const name of files){
    const tile=document.createElement('div');
    tile.style.cssText='position:relative;width:70px;height:70px;border-radius:8px;overflow:hidden;border:1px solid var(--line)';
    const image=document.createElement('img');
    image.src='/photo-pool-file/'+encodeURIComponent(name);
    image.alt=name;
    image.style.cssText='width:100%;height:100%;object-fit:cover';
    const remove=document.createElement('button');
    remove.type='button';
    remove.textContent='✕';
    remove.setAttribute('aria-label','Удалить '+name);
    remove.style.cssText='position:absolute;top:0;right:0;border:0;background:rgba(0,0,0,.7);color:var(--danger);cursor:pointer;padding:2px 5px;font-size:11px';
    remove.addEventListener('click',()=>deletePhotoPoolFile(name));
    tile.append(image,remove);
    grid.appendChild(tile);
  }
  document.getElementById('photoPoolClear').disabled=photoPoolClearing || !files.length;
}

function loadPhotoPool(){
  const requestNumber=++photoPoolListRequest;
  return fetch('/api/photo-pool',{cache:'no-store'})
    .then(r=>{ if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); })
    .then(d=>{
      if(requestNumber!==photoPoolListRequest) return;
      renderPhotoPool(d.files||[]);
      document.getElementById('photoPoolLog').innerText='В пуле фото: '+photoPoolNames.length;
    })
    .catch(e=>{
      if(requestNumber===photoPoolListRequest){
        document.getElementById('photoPoolLog').innerText='Ошибка загрузки пула: '+e.message;
      }
    });
}
function uploadPhotoPool(){
  const files=document.getElementById('photoPoolFiles').files;
  if(!files.length){alert('Выбери файлы');return;}
  const fd=new FormData();
  for(let i=0;i<files.length;i++) fd.append('photos',files[i]);
  document.getElementById('photoPoolLog').innerText='Загружаю...';
  fetch('/settings/photo-pool',{method:'POST',body:fd})
    .then(r=>{ if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); })
    .then(d=>{
      document.getElementById('photoPoolLog').innerText='Добавлено: '+d.added+(d.skipped?', пропущено: '+d.skipped:'')+'. Всего в пуле: '+d.total;
      document.getElementById('photoPoolFiles').value='';
      loadPhotoPool();
    })
    .catch(e=>{ document.getElementById('photoPoolLog').innerText='Ошибка загрузки: '+e.message; });
}
function deletePhotoPoolFile(name){
  if(!confirm('Удалить фото из пула?'))return;
  fetch('/settings/photo-pool/'+encodeURIComponent(name),{method:'DELETE'}).then(r=>r.json()).then(()=>loadPhotoPool());
}

async function clearPhotoPool(){
  const files=photoPoolNames;
  if(photoPoolClearing || !files.length || !confirm('Удалить все фото из пула? Количество: '+files.length+'.')) return;

  const button=document.getElementById('photoPoolClear');
  const log=document.getElementById('photoPoolLog');
  photoPoolClearing=true;
  button.disabled=true;
  log.innerText='Очищаю пул фото...';

  try{
    const response=await fetch('/settings/photo-pool',{
      method:'DELETE',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(files)
    });
    if(!response.ok) throw new Error('HTTP '+response.status);
    const result=await response.json();
    ++photoPoolListRequest;
    renderPhotoPool(result.files);
    const failed=result.failed ? '. Не удалось удалить: '+result.failed : '';
    log.innerText='Удалено фото: '+result.deleted+failed+'. Осталось в пуле: '+result.files.length;
  }catch(e){
    await loadPhotoPool();
    log.innerText='Ошибка очистки пула: '+e.message;
  }finally{
    photoPoolClearing=false;
    button.disabled=!photoPoolNames.length;
  }
}

function loadVideoPool(){
  fetch('/api/video-pool').then(r=>r.json()).then(d=>{
    const list=document.getElementById('videoPoolList');
    const files=d.files||[];
    list.innerHTML=files.length?files.map(name=>
      '<div style="display:flex;justify-content:space-between;align-items:center;padding:4px 0;border-bottom:1px solid #222">'
      +'<span>'+name+'</span>'
      +'<button type="button" class="copy-btn" style="color:var(--danger);border-color:var(--line)" onclick="deleteVideoPoolFile(\''+name.replace(/'/g,"\\'")+'\')">X</button></div>'
    ).join('') : '<span class="hint">Пул пуст</span>';
    document.getElementById('videoPoolLog').innerText='В пуле видео: '+files.length;
  });
}
function uploadVideoPool(){
  const files=document.getElementById('videoPoolFiles').files;
  if(!files.length){alert('Выбери файлы');return;}
  const fd=new FormData();
  for(let i=0;i<files.length;i++) fd.append('videos',files[i]);
  document.getElementById('videoPoolLog').innerText='Загружаю...';
  fetch('/settings/video-pool',{method:'POST',body:fd})
    .then(r=>{ if(!r.ok) throw new Error('HTTP '+r.status); return r.json(); })
    .then(d=>{
      document.getElementById('videoPoolLog').innerText='Добавлено: '+d.added+(d.skipped?', пропущено: '+d.skipped:'')+'. Всего в пуле: '+d.total;
      document.getElementById('videoPoolFiles').value='';
      loadVideoPool();
    })
    .catch(e=>{ document.getElementById('videoPoolLog').innerText='Ошибка загрузки: '+e.message; });
}
function deleteVideoPoolFile(name){
  if(!confirm('Удалить видео из пула?'))return;
  fetch('/settings/video-pool/'+encodeURIComponent(name),{method:'DELETE'}).then(r=>r.json()).then(()=>loadVideoPool());
}
document.addEventListener('DOMContentLoaded',()=>{loadPhotoPool();loadVideoPool();});
</script>

{% if saved %}<p class="ok">Настройки сохранены.</p>{% endif %}
<form method="post" action="/settings">
  <fieldset><legend>Профиль</legend>
    <label class="l">Имя</label><input type="text" name="name" value="{{ f.name }}">
    <label class="l">Пол</label><div class="chips">
      <label class="chip"><input type="radio" name="gender" value="m" {{ 'checked' if f.gender=='m' }}><span>Мужской</span></label>
      <label class="chip"><input type="radio" name="gender" value="f" {{ 'checked' if f.gender=='f' }}><span>Женский</span></label>
    </div>
  </fieldset>
  <fieldset><legend>Кого искать</legend>
    <div class="chips">
      {% for value, label in feed_genders.items() %}
      <label class="chip"><input type="radio" name="filter_gender" value="{{ value }}" required {{ 'checked' if f.filter_gender==value }}><span>{{ label }}</span></label>
      {% endfor %}
    </div>
  </fieldset>
  <fieldset><legend>Случайный профиль для каждой анкеты</legend>
    <p class="hint">Для каждой новой анкеты значения выбираются заново. Пустые поля «от — до» значат: брать обычное значение из блока «Остальное» ниже.</p>
    <label class="l">Возраст, лет (от — до). Число и месяц рождения у каждой анкеты случайные, но возраст всегда целый и в этих пределах</label>
    <div class="rangepair" data-lo="18" data-hi="60" style="max-width:420px">
      <div style="display:flex;gap:8px;align-items:center">
        <input type="number" name="age_min" min="18" max="99" value="{{ f.age_min }}" style="max-width:90px"><span>—</span>
        <input type="number" name="age_max" min="18" max="99" value="{{ f.age_max }}" style="max-width:90px">
      </div>
      <input type="range" class="rp-lo" step="1" style="width:100%"><input type="range" class="rp-hi" step="1" style="width:100%">
    </div>
    <label class="l">Рост, см (от — до)</label>
    <div class="rangepair" data-lo="140" data-hi="220" style="max-width:420px">
      <div style="display:flex;gap:8px;align-items:center">
        <input type="number" name="height_min" min="{{ hmin }}" max="{{ hmax }}" value="{{ f.height_min }}" style="max-width:90px"><span>—</span>
        <input type="number" name="height_max" min="{{ hmin }}" max="{{ hmax }}" value="{{ f.height_max }}" style="max-width:90px">
      </div>
      <input type="range" class="rp-lo" step="1" style="width:100%"><input type="range" class="rp-hi" step="1" style="width:100%">
    </div>
    <label class="l"><input type="checkbox" name="random_profile" value="1" {{ 'checked' if f.random_profile }}> Случайные интересы, религия, языки, дети, алкоголь и курение для каждой анкеты</label>
    <p class="hint">Интересы: 5 случайных из набора по полу (мужской: спортзал, бокс, бег, рыбалка, путешествия, видеоигры…; женский: макияж, музыка, пилатес, йога, танцы…). Религия: Православие или Атеизм. Языки: всегда Русский, иногда плюс 1–2 из английского, французского, испанского. Дети: «Нет» или «Нет, но хотелось бы». Алкоголь и курение: «Резко негативно» или «Нейтрально». Образование берётся из настроек выше. При включённой галочке выбранные выше религия, языки, интересы, дети, алкоголь и курение не используются.</p>
  </fieldset>
  <details style="margin:10px 0"><summary style="cursor:pointer">Остальное (не нужно при случайном профиле)</summary>
  <fieldset><legend>Фиксированные значения</legend>
    <label class="l">Дата рождения</label><input type="date" name="birthday" value="{{ f.birthday }}">
    <label class="l">О себе</label><textarea name="about">{{ f.about }}</textarea>
    <label class="l">Рост, см</label><input type="number" name="height" min="50" max="250" value="{{ f.height }}">
  </fieldset>
  <fieldset><legend>Онбординг</legend>
    <label class="l">Target ID</label><input type="text" name="target_id" value="{{ f.target_id }}">
    <label class="l">Interview ID</label><input type="text" name="interview_id" value="{{ f.interview_id }}">
  </fieldset>
  <fieldset><legend>Религия и прочее</legend>
    <label class="l">Религия</label><div class="chips">{% for rid,rname in religions %}<label class="chip"><input type="radio" name="religion_id" value="{{ rid }}" {{ 'checked' if f.religion_id==rid }}><span>{{ rname }}</span></label>{% endfor %}<label class="chip"><input type="radio" name="religion_id" value="" {{ 'checked' if not f.religion_id }}><span>Не менять</span></label></div>
    {% for key,title,opts in singles %}<label class="l">{{ title }}</label><div class="chips">{% for value,label in opts %}<label class="chip"><input type="radio" name="{{ key }}" value="{{ value }}" {{ 'checked' if f[key]==value }}><span>{{ label }}</span></label>{% endfor %}<label class="chip"><input type="radio" name="{{ key }}" value="" {{ 'checked' if not f[key] }}><span>Не менять</span></label></div>{% endfor %}
  </fieldset>
  <fieldset><legend>Языки и интересы</legend>
    <label class="l">Языки</label><input type="text" id="settingsLangFilter" placeholder="Поиск языка">
    <div class="chips" id="settingsLangs">{% for lid,lname in languages %}<label class="chip" data-n="{{ lname|lower }}"><input type="checkbox" name="language" value="{{ lid }}" {{ 'checked' if lid in f.language }}><span>{{ lname }}</span></label>{% endfor %}</div>
    <label class="l">Интересы <span class="hint">(максимум 5)</span></label><div id="settingsInterests">{% for group,items in groups.items() %}<h4>{{ group }}</h4><div class="chips">{% for iid,iname in items %}<label class="chip"><input type="checkbox" name="interest" value="{{ iid }}" {{ 'checked' if iid in f.interest }}><span>{{ iname }}</span></label>{% endfor %}</div>{% endfor %}</div>
  </fieldset>
  <fieldset><legend>Дополнительно</legend>
    <label class="l"><input type="checkbox" name="zodiac_touch" value="1" {{ 'checked' if f.zodiac_touch }}> Отправлять настройку знака зодиака</label>
    <label class="l"><input type="checkbox" name="zodiac" value="1" {{ 'checked' if f.zodiac }}> Показывать знак зодиака</label>
  </fieldset>
  </details>
  <button class="go" type="submit">Сохранить настройки</button>
</form>
<script>
document.querySelectorAll('.rangepair').forEach(function(box){
  var nums=box.querySelectorAll('input[type=number]'), lo=box.querySelector('.rp-lo'), hi=box.querySelector('.rp-hi');
  var min=+box.dataset.lo, max=+box.dataset.hi;
  [lo,hi].forEach(function(r){r.min=min;r.max=max;});
  function sync(){ lo.value=nums[0].value||min; hi.value=nums[1].value||max; }
  function fix(changed){
    var a=nums[0].value===''?null:+nums[0].value, b=nums[1].value===''?null:+nums[1].value;
    if(a!==null&&b!==null&&a>b){ if(changed===0) nums[1].value=a; else nums[0].value=b; }
  }
  lo.addEventListener('input',function(){nums[0].value=lo.value;fix(0);sync();});
  hi.addEventListener('input',function(){nums[1].value=hi.value;fix(1);sync();});
  nums.forEach(function(n,i){n.addEventListener('input',function(){fix(i);sync();});});
  sync();
});
</script>
<script>document.getElementById('settingsLangFilter').addEventListener('input',e=>{const q=e.target.value.trim().toLowerCase();document.querySelectorAll('#settingsLangs .chip').forEach(x=>x.style.display=x.dataset.n.includes(q)?'':'none')})</script>
<script>
(function(){
  const MAX_INTERESTS=5;
  const boxes=Array.from(document.querySelectorAll('#settingsInterests input[name="interest"]'));
  function refresh(){
    const checkedCount=boxes.filter(b=>b.checked).length;
    boxes.forEach(b=>{ b.disabled = !b.checked && checkedCount>=MAX_INTERESTS; });
  }
  boxes.forEach(b=>b.addEventListener('change',refresh));
  refresh();
})();
</script>
<style>
fieldset.fold{padding:0 16px;overflow:hidden}
fieldset.fold.open{padding-bottom:16px}
fieldset.fold>legend{float:left;box-sizing:border-box;width:calc(100% + 32px);margin:0 -16px;padding:15px 16px;cursor:pointer;user-select:none;display:flex;align-items:center;gap:8px}
fieldset.fold>legend::before{content:"▸";display:inline-block;width:1em;transition:transform .15s}
fieldset.fold.open>legend::before{transform:rotate(90deg)}
fieldset.fold>legend+*{clear:both}
fieldset.fold:not(.open)>*:not(legend){display:none!important}
</style>
<script>
(function(){
  var KEY='settingsOpenTabs', OPEN_BY_DEFAULT=['govnoBox'];
  var state={};
  try{state=JSON.parse(localStorage.getItem(KEY)||'{}')||{};}catch(e){}
  var boxes=[].slice.call(document.querySelectorAll('fieldset')).filter(function(f){
    return !f.closest('form[action="/settings"]') && f.querySelector(':scope>legend');
  });
  boxes.forEach(function(f,idx){
    var legend=f.querySelector(':scope>legend');
    var id=f.id||('tab:'+legend.textContent.trim());
    var open=(id in state)?state[id]:OPEN_BY_DEFAULT.indexOf(f.id)>=0;
    f.classList.add('fold');
    if(open) f.classList.add('open');
    legend.addEventListener('click',function(){
      var now=f.classList.toggle('open');
      state[id]=now;
      try{localStorage.setItem(KEY,JSON.stringify(state));}catch(e){}
    });
  });
})();
</script>

"""

PAGE_ACCOUNTS = """
{% if account_groups %}
<h3 class="account-overview-title">Аккаунты <span class="hint">· {{ account_count }}</span></h3>
{% for preset, rows in account_groups.items() %}
<section class="account-overview-group">
  <h4>{{ preset }} <span class="hint">· {{ rows|length }}</span></h4>
  <ul>
    {% for label, acc in rows %}
    <li class="account-overview-row" data-account-label="{{ label }}" data-account-blocked="{{ 'true' if acc.moderation_status == 3 else 'false' }}">
      <div class="account-overview-name">
        {% if acc.preset_number %}<span class="account-number">№ {{ acc.preset_number }}</span>{% endif %}
        <strong data-account-name>{{ account_display_name(acc) }}</strong>
      </div>
      <span class="account-overview-city">{{ acc.city or 'Город не указан' }}</span>
      <div class="account-summary">
        <span>Лайки <strong data-account-stat="likes_done">{{ acc.likes_done or 0 }}</strong></span>
        <span>Пропуски <strong data-account-stat="skips_done">{{ acc.skips_done or 0 }}</strong></span>
        <span>Сообщения <strong data-account-stat="messages_sent">{{ acc.messages_sent or 0 }}</strong></span>
        {% if acc.verified %}<span class="account-status" data-account-flag="verified" data-enabled="true">Верификация</span>{% endif %}
        {% if acc.premium %}<span class="account-status" data-account-flag="premium" data-enabled="true">Премиум</span>{% endif %}
        <span class="account-status account-status--blocked">Заблокирована</span>
      </div>
    </li>
    {% endfor %}
  </ul>
</section>
{% endfor %}
{% else %}
<p class="empty-state"><span class="empty-icon" aria-hidden="true"><span class="nav-icon icon-accounts"></span></span>В пресетах пока нет анкет.</p>
{% endif %}
"""

DEFAULTS = dict(token="", profile_only=False, name="", birthday="", gender="m",
                target_id="887657566886395905", interview_id="689835470004879361",
                about="", height="", city_id="", city_name="", latitude="", longitude="", religion_id="",
                education="", children="", alcohol="", smoking="",
                language=[], interest=[], cities=[], zodiac=True, zodiac_touch=False, dry_run=False,
                action_user_id="", fetch_count=10, filter_gender="", banwords=[], extra_photo_count=0, photo_uniq=True,
                age_min="", age_max="", height_min="", height_max="", random_profile=False, email_domains=[])


def _default_feed_filter(settings: dict) -> dict:
    values = tw.FILTER_DEFAULT.copy()
    gender = settings.get("filter_gender")
    if isinstance(gender, str) and gender in FEED_GENDERS:
        values["gender"] = gender
    return values


def resolve_by_ids(wanted: list[str], items: list[dict], what: str) -> list[dict]:
    index = {str(i.get("id")): i for i in items}
    missing = [w for w in wanted if w not in index]
    if missing:
        raise RuntimeError(f"{what}: сервер не знает id {missing} (список мог измениться).")
    return [index[w] for w in wanted]


def opt_int(form, key: str, label: str, lo: int, hi: int):
    v = form.get(key, "").strip()
    if not v:
        return None
    if not v.isdigit() or not lo <= int(v) <= hi:
        raise RuntimeError(f"{label}: ожидается целое число {lo}..{hi}")
    return int(v)


_CITY_BY_NAME: dict = {name: {"name": name, "lat": lat, "lon": lon, "population": pop}
                       for name, lat, lon, pop in RUSSIAN_CITIES}


CITY_ASSIGNMENT_LOCK = threading.Lock()


def _city_points(city: str) -> list[dict]:
    if canonical_city_name(city) not in _CITY_BY_NAME:
        return []
    return [dict(name=name, lat=lat, lon=lon) for name, lat, lon in get_city_points(city)]


def _account_point_name(account: dict, city: str, points: list[dict]) -> str | None:
    saved = account.get("city_point")
    if isinstance(saved, dict):
        coords = saved.get("lat"), saved.get("lon")
    elif canonical_city_name(account.get("city") or "") == city and city in _CITY_BY_NAME:
        centre = _CITY_BY_NAME[city]
        coords = centre["lat"], centre["lon"]
    else:
        return None
    return next((point["name"] for point in points if (point["lat"], point["lon"]) == coords), None)


def _pick_city_point(settings: dict, preset: str | None, account: dict) -> tuple[str, dict] | None:
    import random

    names = list(dict.fromkeys(name for name in (settings.get("cities") or [])
                               if isinstance(name, str) and name in _CITY_BY_NAME))
    if not names:
        return None
    points = {name: _city_points(name) for name in names}
    saved_city = account.get("city")
    saved_point = account.get("city_point")
    if saved_point in points.get(saved_city, []):
        return saved_city, saved_point

    used_cities = set()
    used_points = set()
    for other in ACCOUNTS.copy().values():
        if other is account or not preset or other.get("preset") != preset:
            continue
        city = other.get("city")
        if city not in points:
            continue
        used_cities.add(city)
        point_name = _account_point_name(other, city, points[city])
        if point_name is not None:
            used_points.add((city, point_name))

    available = {city: [point for point in options if (city, point["name"]) not in used_points]
                 for city, options in points.items()}
    free_cities = [city for city in names if available[city]]
    unused_cities = [city for city in free_cities if city not in used_cities]
    city = random.choice(unused_cities or free_cities or names)
    return city, random.choice(available[city] or points[city])

def _extract_closer_city_id(closer) -> str | None:
    """Достаёт id города из ответа get_closer_city/, поддерживая варианты формы ответа:
    плоский {"id"|"cityId": ...}, вложенный {"city": {"id"|"cityId": ...}} и список любого из них.
    ПОДТВЕРЖДЕНО дампом 2026-12-30: get_closer_city/ отдаёт {"id": <geo-id>, "cityId": <city-id>,
    "name", "regionName"} — и "id" там НЕ город (PATCH /me {"city": id} падает с HTTP 500),
    а "cityId" — тот самый id, что /api/city/ отдаёт как "id" и что реально принимает PATCH /me.
    Поэтому здесь порядок обратный тому, что в /api/city/: сначала cityId, потом id (запасной вариант
    на случай другой формы ответа)."""
    item = closer[0] if isinstance(closer, list) and closer else closer
    if isinstance(item, dict) and isinstance(item.get("city"), dict):
        item = item["city"]
    city_id = item.get("cityId", item.get("id")) if isinstance(item, dict) else None
    return str(city_id) if city_id is not None else None


def _resolve_closer_city_id(client, tee) -> str | None:
    """GET get_closer_city/ по уже отправленному location и вернуть id города из их справочника
    (то же поле, что PATCH /me ждёт как "city" — см. main["city"] = city_id при ручной смене города).
    Официальное приложение делает этот запрос при входе; софт раньше его не вызывал, из-за чего
    "city" в /me оставался null и анкета не попадала в поиск/ленту, несмотря на валидный location.
    При любом сбое или неожиданном ответе ничего не ломает — просто оставляет city как было."""
    path = tw.API["get_closer_city"]
    tee(f"GET {path}")
    try:
        closer = client.call("GET", path)
    except (_WebClientResponseError, httpx.RequestError) as exc:
        tee(f"GET {path} -> ошибка, city не обновлён: {exc}")
        return None
    dumped = json.dumps(closer, ensure_ascii=False)[:300]
    tee(f"GET {path} -> {dumped}")
    city_id = _extract_closer_city_id(closer)
    if city_id is None:
        tee(f"GET {path}: не нашёл id/cityId в ответе, city не обновлён (полный ответ выше)")
    return city_id


def _device_identity(account: dict) -> tuple[str, str]:
    """ID и push-токен устройства для аккаунта: генерируются один раз и переиспользуются при
    повторных вызовах (как у настоящего устройства — оно не меняет deviceId на каждом запуске)."""
    device_id = account.get("device_id")
    token = account.get("device_token")
    if not device_id or not token:
        device_id = uuid.uuid4().hex
        token = (base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("=") + ":APA91b" +
                 base64.urlsafe_b64encode(os.urandom(100)).decode().rstrip("="))
    return device_id, token


def _register_device(client, tee, account: dict) -> tuple[str, str] | None:
    """POST /api/device/ — регистрация устройства с push-токеном, как это делает официальное
    приложение на каждом запуске (mitm-дамп 2026-12-30, Dart-клиент шлёт это сразу после входа,
    до открытия WS-соединения). Гипотеза: один из сигналов "настоящего устройства", без которого
    анкета может хуже попадать в выдачу у других, даже при корректных city/location. При сбое
    не ломает остальной флоу — просто логирует и возвращает None."""
    device_id, token = _device_identity(account)
    path = tw.API["device"]
    body = {
        "token": token,
        "os": '3.11.4 (stable) (Tue Mar 24 01:02:20 2026 -0700) on "android_x64"',
        "type": "android",
        "deviceId": device_id,
    }
    tee(f"POST {path} (device)")
    try:
        result = client.call("POST", path, json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
    except (_WebClientResponseError, httpx.RequestError) as exc:
        tee(f"POST {path} -> ошибка, устройство не зарегистрировано: {exc}")
        return None
    tee(f"POST {path} -> {json.dumps(result, ensure_ascii=False)[:300]}")
    return device_id, token


def _write_account_location(client, label: str, account: dict, city: str, point: dict,
                             tee=print) -> None:
    patch_path = tw.API["me"]
    device_identity = _register_device(client, tee, account)
    tee(f"PATCH {patch_path} (location)")
    client.call("PATCH", patch_path, json={
        "location": f"POINT({point['lat']} {point['lon']})",
        "nameCity": city,
        "language": "EN",
        "systemLocale": "en_US",
    })
    city_id = _resolve_closer_city_id(client, tee)
    if city_id is not None:
        tee(f"PATCH {patch_path} city={city_id}")
        try:
            result = client.call("PATCH", patch_path, json={"city": city_id})
        except (_WebClientResponseError, httpx.RequestError) as exc:
            tee(f"PATCH {patch_path} city={city_id} -> ошибка, city не обновлён: {exc}")
            city_id = None
        else:
            tee(f"PATCH {patch_path} city={city_id} -> {json.dumps(result, ensure_ascii=False)[:300]}")
    with ACCOUNTS_LOCK:
        if ACCOUNTS.get(label) is not account:
            raise RuntimeError("Анкета изменилась при назначении города.")
        history = [name for name in (account.get("city_history") or []) if isinstance(name, str)]
        for name in (account.get("city"), city):
            if isinstance(name, str) and name and canonical_city_name(name) not in history:
                history.append(canonical_city_name(name))
        account.update(city=city, city_point=point, city_history=history)
        if city_id is not None:
            account["city_id"] = city_id
        if device_identity is not None:
            account["device_id"], account["device_token"] = device_identity
        _save_accounts(ACCOUNTS)


def _set_onboarding_city(client, settings: dict, preset: str | None, label: str, tee) -> str | None:
    with CITY_ASSIGNMENT_LOCK:
        with ACCOUNTS_LOCK:
            account = ACCOUNTS[label]
            selected = _pick_city_point(settings, preset, account)
        if selected is None:
            return None

        city, point = selected
        _write_account_location(client, label, account, city, point, tee=tee)
        tee(f"  город: {city}, точка: {point['name']}")
        return city


def _list_photo_pool() -> list[str]:
    if not PHOTO_POOL_DIR.exists():
        return []
    return sorted(p.name for p in PHOTO_POOL_DIR.iterdir() if p.is_file() and p.suffix.lower() in MIME)


def _list_video_pool() -> list[str]:
    if not VIDEO_POOL_DIR.exists():
        return []
    return sorted(p.name for p in VIDEO_POOL_DIR.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS)


def _uniquify_photo(data: bytes, fname: str, mime: str, tee=None) -> tuple[bytes, str, str]:
    """Слегка меняет картинку, чтобы хэш и пиксели не повторялись между анкетами: случайное зеркало,
    лёгкий кроп с возвратом к исходному размеру, яркость/контраст/насыщенность, мелкий шум, пережатие в JPEG
    (EXIF при этом пропадает). При любой ошибке возвращает файл как был.
    Намеренно на Pillow, а не на OpenCV: opencv-python-headless на некоторых минимальных
    образах (например в облаке) всё равно падает на системных библиотеках (libGL и т.п.) —
    раньше это тихо уходило в except ниже, и фото грузились без изменений, хотя галочка
    "Уникализировать" была включена. Pillow таких проблем не имеет."""
    try:
        import io
        import random
        import numpy as np
        from PIL import Image, ImageEnhance
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGB")
        w, h = img.size
        if min(w, h) < 32:
            return data, fname, mime
        mirrored = random.random() < 0.5
        if mirrored:
            img = img.transpose(Image.FLIP_LEFT_RIGHT)
        x0, x1 = (int(w * random.uniform(0.005, 0.025)) for _ in range(2))
        y0, y1 = (int(h * random.uniform(0.005, 0.025)) for _ in range(2))
        if w - x0 - x1 > 16 and h - y0 - y1 > 16:
            img = img.crop((x0, y0, w - x1, h - y1)).resize((w, h), Image.LANCZOS)
        beta = random.uniform(-8, 8)
        img = ImageEnhance.Brightness(img).enhance(1 + beta / 128)
        alpha = random.uniform(0.94, 1.06)
        img = ImageEnhance.Contrast(img).enhance(alpha)
        img = ImageEnhance.Color(img).enhance(random.uniform(0.93, 1.07))
        arr = np.asarray(img).astype(np.float32)
        noise = np.random.normal(0, random.uniform(0.8, 1.8), arr.shape)
        arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)
        quality = random.randint(88, 95)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if tee:
            tee(f"  уникализация: зеркало={'да' if mirrored else 'нет'}, яркость {beta:+.0f}, контраст x{alpha:.2f}, jpeg q{quality}")
        return buf.getvalue(), Path(fname).stem + ".jpg", "image/jpeg"
    except Exception as e:
        if tee:
            tee(f"  уникализация не удалась ({e}) — шлю фото как есть")
        return data, fname, mime


def _try_random_photo(c, tee, uniq: bool = False, avoid: set[str] | None = None) -> str:
    """Случайно берёт фото из пула (Настройки); если сервер отклоняет ("Bad
    photo", 403 -> RuntimeError из WebClient.call) — пробует следующее
    случайное, пока не найдёт подходящее или не исчерпает пул.
    avoid — имена файлов, уже отданные другим анкетам в этой же пачке регистрации
    (см. _bulk_register_worker); пока в пуле есть ещё нетронутые фото, берём их
    в первую очередь, чтобы 5 анкет пачки не получали одно и то же лицо. Если же
    пул меньше пачки и повтор неизбежен — файл из avoid ВСЕГДА уникализируется
    (зеркало/яркость/шум), даже если галочка "Уникализировать" выключена."""
    import random
    files = _list_photo_pool()
    if not files:
        tee("  пул фото пуст — нечего загружать")
        return False
    if avoid:
        fresh = [f for f in files if f not in avoid]
        stale = [f for f in files if f in avoid]
        random.shuffle(fresh)
        random.shuffle(stale)
        if fresh:
            tee(f"  фото: {len(fresh)} из {len(files)} ещё не использованы в этой пачке — беру из них")
        else:
            tee("  фото: пул пачки исчерпан, беру повтор, но уникализирую")
        files = fresh + stale
    else:
        random.shuffle(files)
    for fname in files:
        path = PHOTO_POOL_DIR / fname
        try:
            data = path.read_bytes()
        except Exception as e:
            tee(f"  не смог прочитать {fname}: {e}")
            continue
        mime = MIME.get(path.suffix.lower())
        if not mime or not data:
            continue
        send_name = fname
        if uniq or (avoid is not None and fname in avoid):
            data, send_name, mime = _uniquify_photo(data, fname, mime, tee)
        try:
            c.call("POST", tw.API["photo"], data={"order": PHOTO_ORDER},
                   files={"file": (send_name, data, mime)})
            tee(f"  фото принято: {fname}")
            return fname
        except _AccountBlockedError:
            raise
        except RuntimeError as e:
            tee(f"  фото отклонено ({fname}): {e}")
            continue
    return ""


def _list_extra_photo_pool() -> list[str]:
    if not EXTRA_PHOTO_POOL_DIR.exists():
        return []
    return sorted(p.name for p in EXTRA_PHOTO_POOL_DIR.iterdir() if p.is_file() and p.suffix.lower() in MIME)


def _extra_photo_count(settings: dict) -> int:
    try:
        count = int(settings.get("extra_photo_count") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(EXTRA_PHOTO_MAX, count))


def _photo_dup_key(name: str) -> str:
    """Имя файла без регистра и без служебного префикса «8hex_», который ставится при коллизии имён."""
    return re.sub(r"^[0-9a-f]{8}_", "", name.lower())


def _photo_sha1(path: Path) -> str:
    import hashlib
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _upload_extra_photos(c, settings: dict, tee, main_photo: str = "", uniq: bool = False,
                          avoid: set[str] | None = None) -> int:
    """После главного фото ставит в анкету extra_photo_count РАЗНЫХ случайных фото из пула доп. фото.
    Отклонённое сервером («Bad photo») пропускается и берётся следующее случайное. Если подходящих
    не хватило — анкета остаётся с тем, что приняли (регистрация из-за этого не падает).
    avoid — как в _try_random_photo: доп. фото, уже использованные другими анкетами этой же
    пачки регистрации, пробуем в последнюю очередь и принудительно уникализируем."""
    import random
    wanted = _extra_photo_count(settings)
    if not wanted:
        return 0
    files = _list_extra_photo_pool()
    if not files:
        tee("  пул доп. фото пуст — доп. фото не добавлены")
        return 0
    if main_photo:
        main_key = _photo_dup_key(main_photo)
        main_sha = _photo_sha1(PHOTO_POOL_DIR / main_photo)
        kept = [f for f in files if _photo_dup_key(f) != main_key
                and not (main_sha and _photo_sha1(EXTRA_PHOTO_POOL_DIR / f) == main_sha)]
        if len(kept) != len(files):
            tee(f"  из доп. пула исключено совпадающих с главным фото: {len(files) - len(kept)}")
        files = kept
        if not files:
            tee("  в доп. пуле остались только копии главного фото — доп. фото не добавлены")
            return 0
    if avoid:
        fresh = [f for f in files if f not in avoid]
        stale = [f for f in files if f in avoid]
        random.shuffle(fresh)
        random.shuffle(stale)
        files = fresh + stale
    else:
        random.shuffle(files)
    accepted = 0
    used_this_account: list[str] = []
    for fname in files:
        if accepted >= wanted:
            break
        path = EXTRA_PHOTO_POOL_DIR / fname
        try:
            data = path.read_bytes()
        except OSError as e:
            tee(f"  не смог прочитать доп. фото {fname}: {e}")
            continue
        mime = MIME.get(path.suffix.lower())
        if not mime or not data:
            continue
        order = EXTRA_PHOTO_FIRST_ORDER + accepted
        send_name = fname
        if uniq or (avoid is not None and fname in avoid):
            data, send_name, mime = _uniquify_photo(data, fname, mime, tee)
        try:
            result = c.call("POST", tw.API["photo"], data={"order": str(order), "type": "photo"},
                            files={"file": (send_name, data, mime)})
        except _AccountBlockedError:
            raise
        except RuntimeError as e:
            tee(f"  доп. фото отклонено ({fname}): {e}")
            continue
        accepted += 1
        used_this_account.append(fname)
        answer = result if isinstance(result, dict) else {}
        tee(f"  доп. фото {accepted}/{wanted} принято: {fname} (order={order}; сервер вернул order={answer.get('order')}, id={answer.get('id')})")
    if avoid is not None:
        avoid.update(used_this_account)
    if accepted < wanted:
        tee(f"  доп. фото: добавлено {accepted} из {wanted} — в пуле не хватило подходящих")
    return accepted


_SENTRY_PUBLIC_KEY = "f40807786be15e964d5d48740fca1b21"
_SENTRY_RELEASE = "com.twinby%402.6.0%2B649"
_SENTRY_ENVIRONMENT = "Release"
_SENTRY_ORG_ID = "4504299660836864"


def _sentry_baggage_header(trace_id: str) -> str:
    """Собирает "baggage" ровно как у реального Dart-клиента (подтверждено рабочим
    PoC-скриптом против /api/photo/liveness/v2). replay_id берём свежим на каждый
    запрос (uuid4, тот же формат, что и в перехваченном трафике) — а не фиксированным
    значением из PoC, чтобы не слать один и тот же replay_id на каждую анкету."""
    replay_id = uuid.uuid4().hex
    return (
        f"sentry-trace_id={trace_id},"
        f"sentry-public_key={_SENTRY_PUBLIC_KEY},"
        f"sentry-release={_SENTRY_RELEASE},"
        f"sentry-environment={_SENTRY_ENVIRONMENT},"
        f"sentry-replay_id={replay_id},"
        f"sentry-org_id={_SENTRY_ORG_ID}"
    )


def _send_liveness_bytes(c, raw_bytes: bytes, tee) -> bool:
    """Шлёт одно видео из пула на верификацию. Возвращает True при успехе
    (статус < 400), False если сервер отклонил — без исключения, чтобы
    вызывающий код мог просто попробовать следующее видео из пула."""
    if not raw_bytes:
        return False
    if len(raw_bytes) > LIVENESS_MAX_BYTES:
        tee(f"  видео больше {LIVENESS_MAX_BYTES // 1_000_000} МБ — пропущено")
        return False

    auth_header = c.http.headers.get("authorization") or c.http.headers.get("Authorization")
    if not auth_header:
        tee("  нет Authorization в сессии — верификация невозможна")
        return False
    if not auth_header.startswith("JWT "):
        auth_header = "JWT " + auth_header.replace("Bearer ", "")
    jwt_token = auth_header.split(" ", 1)[1].strip()

    try:
        video_bytes = _ensure_wide_twpd(raw_bytes, jwt_token, tee)
    except Exception as e:
        tee(f"  не удалось подготовить wide/twpd: {e}")
        return False

    fname = f"REC{time.time_ns()}.mp4"
    idem = str(uuid.uuid4())
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    sentry_trace = f"{trace_id}-{span_id}-0"
    sentry_baggage = _sentry_baggage_header(trace_id)
    raw_b = uuid.uuid4().bytes + uuid.uuid4().bytes + uuid.uuid4().bytes[:5]
    bstr = base64.b64encode(raw_b).rstrip(b"=").decode("ascii").replace("/", ".")
    boundary = f"dart-http-boundary-{bstr}"
    header_part = (
        f"--{boundary}\r\n"
        f"content-type: video/mp4\r\n"
        f'content-disposition: form-data; name="data"; filename="{fname}"\r\n'
        f"\r\n"
    ).encode("utf-8")
    footer_part = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = header_part + video_bytes + footer_part
    url = f"{tw.BASE}{LIVENESS_PATH}"

    from collections import OrderedDict
    # ПОДТВЕРЖДЕНО 2026-11-23 (mitmproxy, реальный успешный запрос, Verification
    # Passed): заголовка "Connection" в реальном запросе НЕТ, порядок другой.
    headers = OrderedDict([
        ("user-agent", "Dart/3.11 (dart:io)"), ("idempotency-key", idem),
        ("accept", "application/json"), ("accept-language", "en"),
        ("accept-encoding", "gzip"), ("content-length", str(len(body))),
        ("host", "twinby.ru"), ("authorization", auth_header),
        ("content-type", f"multipart/form-data; boundary={boundary}"),
        ("sentry-trace", sentry_trace), ("baggage", sentry_baggage),
    ])
    try:
        resp = cffi_requests.post(url, headers=headers, data=body, timeout=60)
    except Exception as e:
        tee(f"  сетевая ошибка верификации: {e}")
        return False
    if resp.status_code < 400:
        tee(f"  ✅ верификация принята (статус {resp.status_code})")
        return True
    tee(f"  ⚠️ верификация отклонена (статус {resp.status_code}): {resp.text[:200]}")
    return False


def _try_random_video(c, tee, max_attempts: int | None = None) -> bool:
    """Пробует видео из пула, пока не найдёт принятое.
    max_attempts=None → перебирает ВЕСЬ пул."""
    import random
    files = _list_video_pool()
    if not files:
        tee("  пул видео пуст — верификация пропущена")
        return False

    random.shuffle(files)
    if max_attempts is not None:
        files = files[:max_attempts]

    for i, fname in enumerate(files, 1):
        path = VIDEO_POOL_DIR / fname
        try:
            raw = path.read_bytes()
        except Exception as e:
            tee(f"  не смог прочитать {fname}: {e}")
            continue
        tee(f"  [{i}/{len(files)}] пробую видео: {fname}")
        if _send_liveness_bytes(c, raw, tee):
            return True
    return False


class _DictForm:
    """Адаптер dict -> интерфейс form.get/getlist, чтобы переиспользовать
    fill_profile() с обычными Settings (а не werkzeug form)."""
    def __init__(self, data: dict):
        self._data = data

    def get(self, key, default=""):
        v = self._data.get(key, default)
        return v if v is not None else default

    def getlist(self, key):
        v = self._data.get(key, [])
        return v if isinstance(v, list) else []


# Случайный профиль для каждой новой анкеты. Названия берутся из списков сайта выше (INTEREST_GROUPS,
# RELIGIONS, LANGUAGES), id подставляются по названию; число-коды детей/алкоголя/курения — из CHILDREN/HABIT.
RANDOM_PROFILE_INTERESTS = {
    "m": ("Спортзал", "Боевые искусства", "Бокс", "Бег", "Рыбалка", "Путешествия", "Видеоигры", "Футбол",
          "Баскетбол", "Хоккей", "Плавание", "Велоспорт", "Автомобили и мотоциклы", "Настольные игры", "Кино",
          "Музыка", "Технологии", "Программирование", "Инвестиции", "Шахматы", "Хайкинг", "Сноуборд", "Лыжи",
          "Теннис", "Бильярд", "Сериалы", "Чтение", "Концерты", "Нейросети", "Рок-музыка", "Суши и роллы",
          "Кофейный эксперт", "Тур по барам", "Прогулки с собаками", "Трейдинг"),
    "f": ("Макияж", "Музыка", "Пилатес", "Йога", "Танцы", "Стретчинг", "Путешествия", "Фотография", "Мода",
          "Кино", "Сериалы", "Чтение", "Живопись", "Пение", "Прогулки с собаками", "Любитель кошек",
          "Приготовление блюд", "Любитель сладкого", "Кофейный эксперт", "Концерты", "Выставки", "Психология",
          "Астрология", "Караоке", "Поп-музыка", "Дизайн интерьеров", "Флористика", "Посещение музеев", "Театр",
          "Изучение языков", "Медитация", "Плавание", "Выращивание растений", "Литература", "Рукоделие"),
}
RANDOM_PROFILE_INTEREST_COUNT = 5
RANDOM_PROFILE_RELIGIONS = ("Православие", "Атеизм")
RANDOM_PROFILE_EXTRA_LANGUAGES = ("Английский", "Французский", "Испанский")
RANDOM_PROFILE_CHILDREN = ("0", "1")     # Нет / Нет, но хотелось бы
RANDOM_PROFILE_ALCOHOL = ("0", "1")      # Резко негативно / Нейтрально
RANDOM_PROFILE_SMOKING = ("0", "1")      # Резко негативно / Нейтрально


def _id_by_name(pairs, name: str) -> str | None:
    return next((str(item_id) for item_id, item_name in pairs if item_name == name), None)


def _all_interest_pairs() -> list:
    return [(item_id, item_name) for group in INTEREST_GROUPS.values() for item_id, item_name in group]


def _setting_int_range(settings: dict, lo_key: str, hi_key: str, lo_limit: int, hi_limit: int):
    """(от, до) из двух полей настроек; одно пустое поле значит «ровно это число», оба пустых — None."""
    def parse(key):
        raw = str(settings.get(key) or "").strip()
        return max(lo_limit, min(hi_limit, int(raw))) if raw.isdigit() else None

    lo, hi = parse(lo_key), parse(hi_key)
    if lo is None and hi is None:
        return None
    lo = hi if lo is None else lo
    hi = lo if hi is None else hi
    return (lo, hi) if lo <= hi else (hi, lo)


def _years_before(day, years: int):
    try:
        return day.replace(year=day.year - years)
    except ValueError:               # 29 февраля
        return day.replace(year=day.year - years, day=28)


def _random_birthday_for_age(age_min: int, age_max: int, today=None) -> str:
    """Случайная дата рождения YYYY-MM-DD, при которой сегодня человеку ровно age лет (age в [age_min, age_max])."""
    import random
    from datetime import date as _date

    today = today or _date.today()
    age = random.randint(age_min, age_max)
    newest = _years_before(today, age)
    oldest = _years_before(today, age + 1) + timedelta(days=1)
    return (oldest + timedelta(days=random.randint(0, (newest - oldest).days))).isoformat()


def _randomize_profile_settings(settings: dict, gender: str, tee) -> dict:
    """Копия настроек со случайными значениями профиля для одной анкеты (рост по диапазону; при галочке
    «случайный профиль» — интересы по полу, религия, языки, дети, алкоголь, курение)."""
    import random

    profile = dict(settings)
    notes = []
    height_range = _setting_int_range(settings, "height_min", "height_max", HEIGHT_MIN, HEIGHT_MAX)
    if height_range:
        profile["height"] = str(random.randint(*height_range))
        notes.append(f"рост {profile['height']}")
    if settings.get("random_profile"):
        religion = random.choice(RANDOM_PROFILE_RELIGIONS)
        religion_id = _id_by_name(RELIGIONS, religion)
        if religion_id:
            profile["religion_id"] = religion_id
            notes.append(f"религия {religion}")

        russian_id = _id_by_name(LANGUAGES, "Русский")
        if russian_id:
            roll = random.random()
            extra = 0 if roll < 0.35 else 1 if roll < 0.75 else 2
            names = ["Русский", *random.sample(RANDOM_PROFILE_EXTRA_LANGUAGES, extra)]
            profile["language"] = [lang_id for lang_id in (_id_by_name(LANGUAGES, name) for name in names) if lang_id]
            notes.append("языки " + "+".join(names))

        profile["children"] = random.choice(RANDOM_PROFILE_CHILDREN)
        profile["alcohol"] = random.choice(RANDOM_PROFILE_ALCOHOL)
        profile["smoking"] = random.choice(RANDOM_PROFILE_SMOKING)

        pairs = _all_interest_pairs()
        pool_ids = [interest_id for interest_id in (_id_by_name(pairs, name)
                    for name in RANDOM_PROFILE_INTERESTS["f" if gender == "f" else "m"]) if interest_id]
        if pool_ids:
            chosen = random.sample(pool_ids, min(RANDOM_PROFILE_INTEREST_COUNT, len(pool_ids)))
            profile["interest"] = chosen
            notes.append("интересов " + str(len(chosen)))
    if notes:
        tee("  случайный профиль: " + ", ".join(notes))
    return profile


_TRANSIENT_MARKERS = ("timed out", "timeout", "disconnected", "proxyerror", "unexpected_eof", "eof occurred",
                      "connection reset", "connecterror", "502", "503", "504", "истекло время",
                      "результат последнего шага неизвестен", "сетевая ошибка", "429", "too many")


def _is_transient_text(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _TRANSIENT_MARKERS)


ONBOARDING_ATTEMPTS = 3


def _run_full_onboarding(c, settings: dict, tee, *, preset: str, label: str, feed_filter: dict,
                          photo_usage: dict | None = None) -> dict:
    """Полный онбординг с повтором при таймаутах/сетевых сбоях прокси (до ONBOARDING_ATTEMPTS раз).
    Если все попытки упали, спрашивает у Twinby реальный статус: onboardingCompleted=true → считаем пройденным.
    photo_usage — общий на всю пачку регистрации {"main": set(), "extra": set()} (см. _bulk_register_worker),
    чтобы разные анкеты одной пачки не получали одинаковые фото."""
    last_error = ""
    for attempt in range(1, ONBOARDING_ATTEMPTS + 1):
        try:
            res = _run_full_onboarding_once(c, settings, tee, preset=preset, label=label, feed_filter=feed_filter,
                                             photo_usage=photo_usage)
        except _AccountBlockedError:
            raise
        except Exception as exc:
            res, last_error = None, str(exc)
        else:
            if res.get("ok"):
                return res
            last_error = str(res.get("error") or "")
        if not _is_transient_text(last_error):
            if res is not None:
                return res
            raise RuntimeError(last_error)
        if attempt < ONBOARDING_ATTEMPTS:
            tee(f"  онбординг: сбой сети/таймаут ({last_error[:120]}), повтор {attempt + 1}/{ONBOARDING_ATTEMPTS}")
            time.sleep(4 * attempt)
    try:
        profile = c.call("GET", tw.API["me"])
        if isinstance(profile, dict) and profile.get("onboardingCompleted") is True:
            tee("  онбординг: Twinby подтвердил onboardingCompleted=true, считаю пройденным")
            return {"ok": True, "video_verified": False, "city": None, "birthday": None}
    except Exception:
        pass
    return {"ok": False, "error": last_error or "Онбординг не завершился."}


def _run_full_onboarding_once(c, settings: dict, tee, *, preset: str, label: str, feed_filter: dict,
                               photo_usage: dict | None = None) -> dict:
    """Полная регистрация анкеты (как раньше делала вкладка «Онбординг»),
    но данные берутся из Settings (одинаковые для всех анкет пресета), фото —
    случайное из пула с ретраями, видео-верификация — тоже из пула, до 3
    попыток, если не прошла — не критично, просто логируем и продолжаем."""
    name = (settings.get("name") or "").strip()
    birthday_raw = (settings.get("birthday") or "").strip()
    gender = (settings.get("gender") or "m").strip()
    target_id = (settings.get("target_id") or "").strip()
    interview_id = (settings.get("interview_id") or "").strip()
    age_range = _setting_int_range(settings, "age_min", "age_max", 18, 99)
    if age_range:
        birthday_raw = _random_birthday_for_age(*age_range)
        tee(f"  дата рождения (случайная в пределах {age_range[0]}–{age_range[1]} лет): {birthday_raw}")
    if not name or not birthday_raw:
        return {"ok": False, "error": "В Настройках не заданы имя и/или дата рождения (или возраст от/до)."}
    if not target_id or not interview_id:
        return {"ok": False, "error": "В Настройках не заданы target_id/interview_id."}
    try:
        birthday_iso = tw.valid_birthday(birthday_raw)
    except (SystemExit, ValueError) as e:
        return {"ok": False, "error": f"Дата рождения: {e}"}

    cfg = c.call("GET", tw.API["captcha_cfg"])
    if isinstance(cfg, dict) and cfg.get("isActive"):
        return {"ok": False, "error": "Капча включена на сайте, этот путь её не проходит."}

    c.call("POST", tw.API["agreement"])
    c.call("PATCH", tw.API["me"], json={"name": name, "language": "RU"})
    try:
        c.call("PATCH", tw.API["me"], json={"birthday": birthday_iso})
    except _WebClientResponseError as e:
        if e.status_code == 400 and "not editable" in e.response.text.lower():
            tee("  дата рождения уже зафиксирована у Twinby (повторный онбординг), пропускаю смену")
        else:
            raise
    c.call("PATCH", tw.API["me"], json={"onboardingStep": 1})
    c.call("PATCH", tw.API["me"], json={"gender": gender})
    c.call("PATCH", tw.API["me"], json={"onboardingStep": 2})
    c.call("PATCH", tw.API["me"], json={"onboardingStep": 3})
    c.call("PATCH", tw.API["me"], json={"targetId": target_id})
    c.call("PATCH", tw.API["me"], json={"onboardingStep": 4})

    city = _set_onboarding_city(c, settings, preset, label, tee)

    uniq = bool(settings.get("photo_uniq"))
    main_avoid = photo_usage.get("main") if photo_usage is not None else None
    extra_avoid = photo_usage.get("extra") if photo_usage is not None else None
    main_photo = _try_random_photo(c, tee, uniq, avoid=main_avoid)
    if not main_photo:
        return {"ok": False, "error": "Ни одно фото из пула не было принято сервером (или пул пуст)."}
    if main_avoid is not None:
        main_avoid.add(main_photo)
    try:
        _upload_extra_photos(c, settings, tee, main_photo, uniq, avoid=extra_avoid)
    except (PresetRequestStopped, _AccountBlockedError):
        raise
    except Exception as e:
        tee(f"  доп. фото не добавлены: {e}")

    c.call("PATCH", tw.API["me"], json={"onboardingStep": 5})
    c.call("PATCH", tw.API["me"], json={"onboardingStep": 6})

    qs = c.call("GET", tw.API["questions"].format(iid=interview_id))
    if not isinstance(qs, list) or not qs:
        return {"ok": False, "error": "Пустой список вопросов интервью (проверь interview_id в Настройках)."}
    c.call("POST", tw.API["answers"], json={"test": [{"question": q["id"], "answer": 4} for q in qs]})
    _finish_onboarding(c, {**_default_feed_filter(settings), **feed_filter}, tee)

    profile_settings = _randomize_profile_settings({**settings, "city_id": ""} if city else settings, gender, tee)
    fill_profile(c, _DictForm(profile_settings), tee)

    video_ok = _try_random_video(c, tee, max_attempts=None)
    tee("  видео-верификация: " + ("пройдена" if video_ok else "не пройдена/пропущена (не критично)"))

    return {"ok": True, "video_verified": video_ok, "city": city, "birthday": birthday_raw}


def _finish_onboarding(c, filter_body: dict, tee) -> None:
    result = c.call("PATCH", tw.API["me"], json={"onboardingCompleted": True})
    if isinstance(result, dict) and result.get("onboardingCompleted") is False:
        raise RuntimeError("Twinby не подтвердил завершение онбординга.")
    try:
        c.call("PATCH", tw.API["filter"], json=filter_body)
    except (_WebClientResponseError, httpx.RequestError, ValueError) as exc:
        tee(f"  Ошибка применения фильтра ленты после онбординга. {exc}")


def fill_profile(c, form, tee) -> None:
    """Порядок как в HAR: один PATCH с атрибутами, затем interests, затем about."""
    main: dict = {}
    about = form.get("about", "").strip()

    height = opt_int(form, "height", "Рост", HEIGHT_MIN, HEIGHT_MAX)
    if height is not None:
        main["height"] = str(height)                # HAR: строка "176"
    for key, label in (("education", "Образование"), ("children", "Дети"),
                       ("alcohol", "Алкоголь"), ("smoking", "Курение")):
        v = opt_int(form, key, label, 0, 9)
        if v is not None:
            main[key] = v
    if form.get("zodiac_touch"):
        main["showZodiacSign"] = bool(form.get("zodiac"))

    city_id, city_name = form.get("city_id", "").strip(), form.get("city_name", "").strip()
    if city_id:
        if not city_id.isdigit() or not city_name:
            raise RuntimeError("Город: выбери вариант из подсказок.")
        main["city"] = city_id
        main["nameCity"] = city_name
        tee(f"город: {city_name} id={city_id}")

    rid = form.get("religion_id", "").strip()
    if rid:
        rels = c.call("GET", API_PROFILE["religion"])
        main["religion"] = resolve_by_ids([rid], rels if isinstance(rels, list) else [], "Религия")[0]
        main["religionId"] = rid

    lang_ids = form.getlist("language")
    if lang_ids:
        langs = c.call("GET", API_PROFILE["language"])
        picked = resolve_by_ids(lang_ids, langs if isinstance(langs, list) else [], "Языки")
        main["languages"] = [{**x, "isSelected": False} for x in picked]   # форма как в HAR

    interests_body = None
    int_ids = form.getlist("interest")
    if int_ids:
        ints = c.call("GET", API_PROFILE["interest"])
        picked = resolve_by_ids(int_ids, ints if isinstance(ints, list) else [], "Интересы")
        interests_body = {"interests": [{"id": x["id"]} for x in picked]}

    if main:
        c.call("PATCH", tw.API["me"], json=main)
    if interests_body:
        c.call("PATCH", tw.API["me"], json=interests_body)
    if about:
        c.call("PATCH", tw.API["me"], json={"about": about})
    if not (main or interests_body or about):
        tee("профиль: ничего не выбрано, пропускаю")


def process_liveness_video(video_bytes: bytes, tee) -> bytes:
    """Обрезает видео по лицу (по центру) и приводит к формату 720x1280 (9:16)."""
    tee("Анализ видео для верификации (поиск лица)...")

    with tempfile.NamedTemporaryFile(delete=False, suffix=".mp4") as tmp_in:
        tmp_in.write(video_bytes)
        tmp_in_path = tmp_in.name
    tmp_out_path = tmp_in_path + "_out.mp4"

    try:
        # 1. Пытаемся найти лицо через OpenCV/Mediapipe
        face_crop_cmd = None
        try:
            import cv2
            import mediapipe as mp

            cap = cv2.VideoCapture(tmp_in_path)
            ret, frame = cap.read()
            if ret:
                mp_face = mp.solutions.face_detection
                with mp_face.FaceDetection(model_selection=0, min_detection_confidence=0.5) as fd:
                    res = fd.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                    if res.detections:
                        bbox = res.detections[0].location_data.relative_bounding_box
                        h, w = frame.shape[:2]

                        # Берем лицо и добавляем отступы (чтобы было видно плечи, как в овале)
                        cx, cy = int((bbox.xmin + bbox.width/2) * w), int((bbox.ymin + bbox.height/2) * h)
                        size = int(max(bbox.width * w, bbox.height * h) * 2.2) # Масштаб лица в кадре

                        x1 = max(0, cx - size // 2)
                        y1 = max(0, cy - size // 2)
                        x2 = min(w, cx + size // 2)
                        y2 = min(h, cy + size // 2)

                        # Обрезаем квадрат и масштабируем в 720x1280
                        face_crop_cmd = f"crop={x2-x1}:{y2-y1}:{x1}:{y1},scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"
                        tee(f"Лицо найдено. Будет обрезано по координатам.")
            cap.release()
        except ImportError:
            tee("OpenCV/Mediapipe не установлены, пропускаю поиск лица.")
        except Exception as e:
            tee(f"Ошибка при поиске лица: {e}. Будет просто изменен размер.")

        # 2. Запускаем FFmpeg
        if face_crop_cmd:
            # Если лицо найдено — используем кастомный кроп
            vf = face_crop_cmd
        else:
            # Если лицо не найдено — просто растягиваем/подгоняем без искажений пропорций
            vf = "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2"

        cmd = [
            "ffmpeg", "-y", "-i", tmp_in_path,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac",
            tmp_out_path
        ]

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        with open(tmp_out_path, "rb") as f:
            return f.read()

    finally:
        try:
            if os.path.exists(tmp_in_path):
                os.remove(tmp_in_path)
        except PermissionError:
            pass

        if os.path.exists(tmp_out_path):
            os.remove(tmp_out_path)



def _xor_bytes(b: bytes) -> int:
    r = 0
    for x in b:
        r ^= x
    return r

def _parse_top_boxes(data: bytes):
    out, i = [], 0
    while i + 8 <= len(data):
        size = int.from_bytes(data[i:i+4], "big")
        typ = data[i+4:i+8]
        if size < 8 or i + size > len(data):
            break
        out.append((i, size, typ))
        i += size
    return out

def _strip_wide(video: bytes) -> bytes:
    data = video
    while True:
        boxes = _parse_top_boxes(data)
        if not boxes:
            break
        off, size, typ = boxes[-1]
        if typ == b"wide":
            data = data[:off]
        else:
            break
    return data

def _build_wide(h32: bytes, flag: int = 0, pad_len: int = 59) -> bytes:
    mini = bytes([flag, 1]) + h32
    chk = 36 ^ _xor_bytes(h32)
    body = (
        (36).to_bytes(2, "big") + (1).to_bytes(2, "big")
        + mini + bytes([chk]) + b"\x00" * pad_len
    )
    twpd_size = 8 + len(body) + 4
    wide_size = 8 + twpd_size
    twpd_box = twpd_size.to_bytes(4, "big") + b"twpd" + body + wide_size.to_bytes(4, "big")
    return wide_size.to_bytes(4, "big") + b"wide" + twpd_box

def _jwt_uuid(jwt_token: str) -> str:
    p = jwt_token.split(".")[1]
    p += "=" * (-len(p) % 4)
    return str(json.loads(base64.urlsafe_b64decode(p))["uuid"])

def _ensure_wide_twpd(video: bytes, jwt_token: str, tee) -> bytes:
    """Если в конце уже есть wide — шлём как есть.
    Иначе добавляем wide/twpd с h = sha256(uuid из JWT)."""
    boxes = _parse_top_boxes(video)
    has_wide = bool(boxes) and boxes[-1][2] == b"wide"
    if has_wide:
        tee("[wide] в видео уже есть wide/twpd — отправляю как есть")
        return video

    h32 = hashlib.sha256(_jwt_uuid(jwt_token).encode()).digest()
    wb = _build_wide(h32)
    tee(f"[wide] добавлен wide/twpd (h={h32.hex()[:16]}..., pad=59)")
    return _strip_wide(video) + wb


def send_liveness(c, video_file, tee) -> None:
    """Отправка готового (запатченного) liveness-видео.

    Файл берётся из базы/формы как есть:
    - если в конце уже есть wide/twpd — шлём без изменений;
    - если нет — добавляем wide/twpd с h = sha256(uuid) из JWT.
    Никакой FFmpeg-конвертации здесь нет.
    """
    if not video_file or not video_file.filename:
        return

    raw_bytes = video_file.read()
    if not raw_bytes:
        raise RuntimeError("Видео для верификации пустое.")
    if len(raw_bytes) > LIVENESS_MAX_BYTES:
        raise RuntimeError(f"Видео больше {LIVENESS_MAX_BYTES // 1_000_000} МБ.")

    # --- авторизация ---
    auth_header = c.http.headers.get("authorization") or c.http.headers.get("Authorization")
    if not auth_header:
        raise RuntimeError("Нет Authorization в сессии — сначала авторизуйся.")
    if not auth_header.startswith("JWT "):
        auth_header = "JWT " + auth_header.replace("Bearer ", "")
    jwt_token = auth_header.split(" ", 1)[1].strip()

    # --- подставляем wide/twpd, если его ещё нет ---
    video_bytes = _ensure_wide_twpd(raw_bytes, jwt_token, tee)

    # --- имя файла и idempotency ---
    fname = f"REC{time.time_ns()}.mp4"
    idem = str(uuid.uuid4())

    # --- sentry-trace ---
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    sentry_trace = f"{trace_id}-{span_id}-0"
    sentry_baggage = _sentry_baggage_header(trace_id)

    # --- boundary в стиле Dart ---
    raw_b = uuid.uuid4().bytes + uuid.uuid4().bytes + uuid.uuid4().bytes[:5]
    bstr = base64.b64encode(raw_b).rstrip(b"=").decode("ascii").replace("/", ".")
    boundary = f"dart-http-boundary-{bstr}"

    # --- multipart body ---
    header_part = (
        f"--{boundary}\r\n"
        f"content-type: video/mp4\r\n"
        f'content-disposition: form-data; name="data"; filename="{fname}"\r\n'
        f"\r\n"
    ).encode("utf-8")
    footer_part = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = header_part + video_bytes + footer_part

    url = f"{tw.BASE}{LIVENESS_PATH}"

    tee(f"POST {LIVENESS_PATH} ({len(video_bytes)//1024} КБ, idem {idem})")

    if getattr(c, "dry", False):
        tee("[dry-run] верификация не отправлена по-настоящему")
        return

    from collections import OrderedDict
    headers = OrderedDict([
        ("user-agent", "Dart/3.11 (dart:io)"),
        ("idempotency-key", idem),
        ("accept", "application/json"),
        ("accept-language", "en"),
        ("accept-encoding", "gzip"),
        ("content-length", str(len(body))),
        ("host", "twinby.ru"),
        ("authorization", auth_header),
        ("content-type", f"multipart/form-data; boundary={boundary}"),
        ("sentry-trace", sentry_trace), ("baggage", sentry_baggage),
    ])

    _proxy = os.environ.get("LIVENESS_PROXY")
    _proxies = {"https": _proxy, "http": _proxy} if _proxy else None

    max_attempts = 1 if _proxy else 3
    for attempt in range(1, max_attempts + 1):
        try:
            resp = cffi_requests.post(
                url, headers=headers, data=body, timeout=60,
                proxies=_proxies, verify=not bool(_proxy),
            )
            status = resp.status_code
            resp_body = resp.text
            proc_time = resp.headers.get("x-process-time", "?")
        except Exception as e:
            tee(f"⚠️ Попытка {attempt}/{max_attempts}: сетевая ошибка: {e}")
            if attempt < max_attempts:
                time.sleep(3)
            continue

        if status < 400:
            tee(f"✅ Верификация пройдена (попытка {attempt}/{max_attempts}, статус {status}), "
                f"process-time {proc_time}s, ответ: {resp_body[:300]}")
            return

        tee(f"⚠️ Попытка {attempt}/{max_attempts}: статус {status} "
            f"(process-time {proc_time}s): {resp_body[:300]}")
        if attempt < max_attempts:
            time.sleep(3)

    tee(f"❌ Верификация НЕ пройдена после {max_attempts} попыток")


class _WebClientResponseError(RuntimeError):
    def __init__(self, method: str, path: str, response: httpx.Response) -> None:
        self.status_code = response.status_code
        self.response = response
        super().__init__(f"{method} {path} -> {response.status_code}: {response.text[:300]}")


class _AccountBlockedError(RuntimeError):
    pass


def _make_web_client(token: str, dry: bool, tee, proxy: str = "", *, log_requests: bool = True):
    """Создаёт WebClient с логированием. proxy (если задан) — закреплённый за
    аккаунтом прокси (ip:port:user:pass или уже готовый http://...)."""
    saved = _find_saved_account(jwt=token)
    if saved and _account_is_blocked(saved[1]):
        raise _AccountBlockedError(ACCOUNT_BLOCKED_MESSAGE)

    class WebClient(tw.Client):
        def call(self, method, path, **kw):
            if saved and _account_is_blocked(saved[1]):
                raise _AccountBlockedError(ACCOUNT_BLOCKED_MESSAGE)
            # Задачи лайков и рассылки уже пишут результаты в журнал.
            if log_requests and not path.startswith("/api/chats/") and path not in (DATING_SEARCH_PATH, DATING_ACTION_PATH):
                shown = path + ("?" + "&".join(f"{k}={v}" for k, v in kw["params"].items()) if kw.get("params") else "")
                tee(f"{method} {shown}" + (" [dry-run]" if self.dry and method != "GET" else ""))
            if self.dry and method != "GET":
                return {}
            profile_request = saved and path == tw.API["me"]
            previous_name = saved[1].get("profile_name") if profile_request else None
            r = self.http.request(method, path, **kw)
            if not r.is_success:
                raise _WebClientResponseError(method, path, r)
            result = r.json() if r.content else {}
            if profile_request:
                if method == "GET":
                    _record_account_profile(*saved, token, result, previous_name)
                elif method == "PATCH":
                    payload = kw.get("json")
                    name = _profile_name(payload.get("name")) if isinstance(payload, dict) else ""
                    if name:
                        returned_name = _profile_name(result.get("name")) if isinstance(result, dict) else ""
                        with ACCOUNTS_LOCK:
                            if saved[1].get("jwt") == token and not _account_is_blocked(saved[1]):
                                _save_account_profile_name(*saved, returned_name or name)
            return result

    if "refreshToken" in token or '"' in token:
        raise RuntimeError("В поле токена попал лишний хвост (refreshToken). Вставь только первый JWT.")
    c = WebClient(dry)
    norm_proxy = _normalize_proxy(proxy) if proxy else ""
    if norm_proxy:
        c.http.close()
        c.http = httpx.Client(base_url=tw.BASE, timeout=30,
                               headers={"User-Agent": tw.UA,
                                        "Accept": "application/json, text/plain, */*",
                                        **tw.ORIGIN_HEADERS},
                               proxy=norm_proxy)
    c.auth(token)
    return c


_preset_request_limiter = PresetRequestLimiter()


_PROXY_AUTOSWAP_FAILS = 3  # подряд оборванных (сетевых) запросов на одном прокси — после этого берём другой из пула


class _PresetClient:
    def __init__(self, token, proxy, stop_event, tee, timings: PresetTimings, *, label: str, account: dict):
        self._client = None
        self._client_lock = threading.Lock()
        self._label = label
        self._account = account
        self._stop_event = stop_event
        self._tee = tee
        self._timings = timings
        self._network_fail_streak = 0
        self.reconfigure(token, proxy)

    def reconfigure(self, token, proxy):
        self.close()
        self._token = token
        self._proxy = proxy
        url = httpx.URL(_normalize_proxy(proxy)) if proxy else None
        self._gateway = url.host if url is not None else ""
        self.proxy_address = url.netloc.decode("ascii") if url is not None else ""

    def run(self, request, *args, **kwargs):
        return _preset_request_limiter.call(
            self._stop_event, self._gateway, request, *args, count_success=False, **kwargs,
        )

    def call(self, method, path, **kwargs):
        return _preset_request_limiter.call(
            self._stop_event, self._gateway, self._request, method, path,
            on_timing=self._record_timing, **kwargs,
        )

    def _record_timing(self, queue_ms: float, request_ms: float) -> None:
        self._timings.record_request(self.proxy_address, queue_ms, request_ms)

    def _request(self, method, path, **kwargs):
        if ACCOUNTS.get(self._label) is not self._account:
            raise PresetRequestStopped
        with self._client_lock:
            if self._client is None:
                self._client = _make_web_client(self._token, False, self._tee, proxy=self._proxy, log_requests=False)
            client = self._client
        try:
            result = client.call(method, path, **kwargs)
        except httpx.RequestError:
            self._network_fail_streak += 1
            if self._network_fail_streak >= _PROXY_AUTOSWAP_FAILS:
                self._network_fail_streak = 0
                self._autoswap_proxy()
            raise
        self._network_fail_streak = 0
        return result

    def _autoswap_proxy(self) -> None:
        """Несколько сетевых обрывов подряд (таймаут/обрыв соединения, не ответ сервера) —
        прокси на этом аккаунте, скорее всего, лёг; берём следующий из пула, как при ручной
        кнопке «Обновить прокси». Лайк-/рассылка-цикл подхватят замену на следующей итерации —
        у них уже есть своя проверка acc.get("proxy") на каждый проход."""
        current = _normalize_proxy(self._proxy) if isinstance(self._proxy, str) else ""
        proxy = _pick_replacement_proxy(current)
        if not proxy or proxy == current:
            return
        with ACCOUNT_PROXY_CHANGED:
            self._account["proxy"] = proxy
            try:
                _save_accounts(ACCOUNTS)
            except OSError:
                pass
            ACCOUNT_PROXY_CHANGED.notify_all()
        shown = proxy.split("@")[-1] if "@" in proxy else proxy
        self._tee(f"Прокси {self.proxy_address or current} не отвечает подряд — автозамена на {shown}.")

    def close(self):
        if self._client is not None:
            self._client.http.close()
            self._client = None


def _render(template_str: str, tab: str, log_buf, error=None, **extra):
    """Рендерит страницу: сначала Jinja2 для контента, потом вставляет в layout."""
    from markupsafe import Markup
    singles = [("education", "Образование", EDUCATION), ("children", "Дети", CHILDREN),
               ("alcohol", "Алкоголь", HABIT), ("smoking", "Курение", HABIT)]
    content_html = render_template_string(
        template_str,
        religions=RELIGIONS, singles=singles,
        languages=LANGUAGES, groups=INTEREST_GROUPS,
        feed_genders=FEED_GENDERS,
        hmin=HEIGHT_MIN, hmax=HEIGHT_MAX,
        accounts=ACCOUNTS, account_display_name=_account_display_name,
        **extra
    )
    log_text = log_buf.getvalue() if log_buf else None
    return _page(tab, Markup(content_html), log=log_text, error=error)


# ---- Вкладка: Аккаунты ----
@app.route("/accounts", methods=["GET", "POST"])
def accounts_page():
    log_buf = io.StringIO()
    tee = lambda msg: log_buf.write(msg + "\n")
    error = None

    if request.method == "POST":
        action = request.form.get("action")
        label = request.form.get("label", "").strip()

        if action == "remove" and _remove_saved_account(label):
            tee(f"Аккаунт '{label}' удалён")

    presets = _load_presets()
    if not isinstance(presets, dict):
        presets = {}
    with ACCOUNTS_LOCK:
        groups = {}
        for label, account in ACCOUNTS.items():
            preset = account.get("preset")
            if not isinstance(preset, str) or not preset or preset not in presets:
                continue
            row = account.copy()
            number = row.get("preset_number")
            row["preset_number"] = number if type(number) is int and number > 0 else None
            groups.setdefault(preset, []).append((label, row))
    for rows in groups.values():
        rows.sort(key=lambda item: (item[1]["preset_number"] is None, item[1]["preset_number"] or 0,
                                    item[0].casefold()))
    groups = dict(sorted(groups.items(), key=lambda item: item[0].casefold()))
    return _render(PAGE_ACCOUNTS, "accounts", log_buf, error, account_groups=groups,
                   account_count=sum(map(len, groups.values())))


def _parse_feed(result) -> list[dict]:
    """Парсит ответ /api/users/search/ в унифицированный список.
    Формат подтверждён mitmproxy 2026-11-21:
      {"results": [{"id","name","ages","nameCity","avatar":{"preview":url},...}]}
    """
    items = []
    if isinstance(result, list):
        raw = result
    elif isinstance(result, dict):
        raw = result.get("results", result.get("data", []))
        if not isinstance(raw, list):
            raw = []
    else:
        raw = []
    for item in raw:
        u = item if isinstance(item, dict) else {}
        uid = str(u.get("id", u.get("userId", "")))
        if not uid:
            continue
        name = u.get("name", "")
        age = u.get("ages", u.get("age", ""))  # API отдаёт "ages"
        city = u.get("nameCity", u.get("city", ""))
        compat = u.get("compatibility", "")

        # Аватар: avatar.preview (основная), fallback на photos[0]
        photo_url = ""
        avatar = u.get("avatar")
        if isinstance(avatar, dict):
            photo_url = avatar.get("preview", avatar.get("file", ""))
        if not photo_url:
            photos = u.get("photos", [])
            if photos and isinstance(photos, list) and isinstance(photos[0], dict):
                photo_url = photos[0].get("url", photos[0].get("src", ""))

        items.append({
            "id": uid, "name": name, "age": age, "city": city,
            "photo": photo_url, "compatibility": compat,
        })
    return items


# ---- Вкладка: Свайпы ----
# ---- Вкладка: Онбординг (главная) ----
@app.route("/", methods=["GET"])
def root_redirect():
    # Вкладка "Онбординг" убрана из навигации — регистрация анкет теперь
    # делается через Пресеты (кнопка "Начать регу"), профиль настраивается
    # в Настройках. Старый роут оставлен ниже на всякий случай, но из UI
    # больше не достижим напрямую.
    return redirect("/presets")


@app.route("/_legacy-onboarding", methods=["GET", "POST"])
def index():
    f = dict(DEFAULTS)
    f.update(_load_onboarding_settings())
    log_buf = io.StringIO()
    tee = lambda msg: log_buf.write(msg + "\n")

    if request.method == "GET":
        return _render(PAGE_MAIN, "main", log_buf, f=f)

    form = request.form
    for k in ("token", "name", "birthday", "gender", "target_id", "interview_id", "about", "height",
              "city_id", "city_name", "religion_id", "education", "children", "alcohol", "smoking",
              "action_user_id"):
        f[k] = form.get(k, "").strip()
    f["token"] = f["token"].strip('"\'')
    account_label = form.get("account_label", "").strip()
    if account_label:
        account = ACCOUNTS.get(account_label)
        f["token"] = (account or {}).get("jwt", "")
        if not f["token"]:
            return _render(PAGE_MAIN, "main", log_buf, error="Выбранный аккаунт не найден или у него нет JWT. Открой вкладку «Аккаунты».", f=f)
    f["language"] = form.getlist("language")
    f["interest"] = form.getlist("interest")
    for k in ("profile_only", "zodiac", "zodiac_touch", "dry_run"):
        f[k] = bool(form.get(k))
    dry = f["dry_run"]
    mode = form.get("mode", "full")

    try:
        c = _make_web_client(f["token"], dry, tee, proxy=_proxy_for_jwt(f["token"]))

        if not f["profile_only"]:
            photo_file = request.files.get("photo")
            if not f["name"] or not f["birthday"] or not photo_file or not photo_file.filename:
                raise RuntimeError("Для онбординга нужны имя, дата рождения и фото.")
            mime = MIME.get(Path(photo_file.filename).suffix.lower())
            if not mime:
                raise RuntimeError("Фото должно быть .webp/.jpg/.png")
            photo_bytes = photo_file.read()
            if not photo_bytes or len(photo_bytes) > 10_000_000:
                raise RuntimeError("Фото пустое или больше 10 МБ.")
            photo_name = Path(photo_file.filename).name
            try:
                birthday_iso = tw.valid_birthday(f["birthday"])
            except (SystemExit, ValueError) as e:
                raise RuntimeError(f"Дата рождения: {e}")

            cfg = c.call("GET", tw.API["captcha_cfg"])
            if isinstance(cfg, dict) and cfg.get("isActive"):
                raise RuntimeError("Капча включена на сайте, этот путь её не проходит.")

            if not f["target_id"] or not f["interview_id"]:
                tee("targets: " + json.dumps(c.call("GET", tw.API["targets"]), ensure_ascii=False)[:1500])
                tee("interviews: " + json.dumps(c.call("GET", tw.API["interviews"]), ensure_ascii=False)[:1500])
                return _render(PAGE_MAIN, "main", log_buf, error="Укажи target_id и interview_id из списков выше и запусти снова.", f=f)

            c.call("POST", tw.API["agreement"])
            c.call("PATCH", tw.API["me"], json={"name": f["name"], "language": "RU"})
            c.call("PATCH", tw.API["me"], json={"birthday": birthday_iso})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 1})
            c.call("PATCH", tw.API["me"], json={"gender": f["gender"]})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 2})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 3})
            c.call("PATCH", tw.API["me"], json={"targetId": f["target_id"]})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 4})
            c.call("POST", tw.API["photo"], data={"order": PHOTO_ORDER},
                   files={"file": (photo_name, photo_bytes, mime)})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 5})
            c.call("PATCH", tw.API["me"], json={"onboardingStep": 6})

            qs = c.call("GET", tw.API["questions"].format(iid=f["interview_id"]))
            if not dry:
                if not isinstance(qs, list) or not qs:
                    raise RuntimeError("Пустой список вопросов интервью.")
                c.call("POST", tw.API["answers"],
                       json={"test": [{"question": q["id"], "answer": 4} for q in qs]})
            _finish_onboarding(c, _default_feed_filter(f), tee)

        fill_profile(c, form, tee)
        c._vflip = bool(form.get("vflip"))
        c._raw_video = bool(form.get("raw_video"))
        send_liveness(c, request.files.get("liveness_video"), tee)

        me = c.call("GET", tw.API["me"])
        if isinstance(me, dict) and me:
            keys = ("id", "name", "onboardingCompleted", "profileProgress", "height", "nameCity",
                    "education", "children", "alcohol", "smoking", "moderationStatus")
            tee("done: " + json.dumps({k: me.get(k) for k in keys}, ensure_ascii=False))
    except Exception as e:
        tee("ERROR: " + str(e))
        tee(traceback.format_exc(limit=3))

    return _render(PAGE_MAIN, "main", log_buf, f=f)


@app.route("/city-search", methods=["POST"])
def city_search():
    data = request.get_json(force=True)
    token = (data.get("token") or "").strip().strip('"\'')
    q = (data.get("q") or "").strip()
    if not token or not q:
        return jsonify({"error": "need token and q"})
    try:
        import httpx
        resp = httpx.get(
            f"{tw.BASE}{API_PROFILE['city']}",
            params={"name": q, "hasUsers": "false"},
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Authorization": f"JWT {token}"},
            timeout=15,
        )
        if resp.status_code >= 400:
            return jsonify({"error": f"status {resp.status_code}"})
        return jsonify(resp.json())
    except Exception as e:
        return jsonify({"error": str(e)})


# ---- API: загрузка фото ----
@app.route("/upload-photo", methods=["POST"])
def upload_photo():
    """Загрузить фото в анкету. multipart: token, order, file(s)"""
    token = (request.form.get("token") or "").strip().strip('"\'')
    if not token:
        return jsonify({"error": "need token"})
    if _blocked_saved_jwt(token):
        return jsonify(error=ACCOUNT_BLOCKED_MESSAGE), 409
    order = int(request.form.get("order", 1))
    files = request.files.getlist("photos")
    if not files:
        return jsonify({"error": "no files"})

    import httpx
    results = []
    for i, f in enumerate(files):
        cur_order = order + i
        try:
            file_bytes = f.read()
            resp = httpx.post(
                f"{tw.BASE}/api/photo/",
                headers={"User-Agent": tw.UA, "Authorization": f"JWT {token}"},
                files={"file": (f.filename or f"photo_{cur_order}.jpg", file_bytes, f.content_type or "image/jpeg")},
                data={"order": str(cur_order), "type": "photo"},
                timeout=30,
            )
            if resp.status_code == 201:
                r = resp.json()
                results.append({"ok": True, "id": r.get("id"), "order": r.get("order"),
                                "file": r.get("file"), "filename": f.filename})
            elif resp.status_code == 403:
                body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                results.append({"ok": False, "status": 403,
                                "message": body.get("Message", "Bad photo"),
                                "filename": f.filename, "order": cur_order})
            else:
                results.append({"ok": False, "status": resp.status_code,
                                "message": resp.text[:200], "filename": f.filename})
        except Exception as e:
            results.append({"ok": False, "message": str(e), "filename": f.filename})

    return jsonify({"results": results})


@app.route("/delete-photo", methods=["POST"])
def delete_photo():
    """Удалить фото. JSON: {token, photo_id}"""
    data = request.get_json(force=True)
    token = (data.get("token") or "").strip().strip('"\'')
    photo_id = (data.get("photo_id") or "").strip()
    if not token or not photo_id:
        return jsonify({"error": "need token and photo_id"})
    if _blocked_saved_jwt(token):
        return jsonify(error=ACCOUNT_BLOCKED_MESSAGE), 409
    import httpx
    try:
        resp = httpx.delete(
            f"{tw.BASE}/api/photo/{photo_id}/",
            headers={"User-Agent": tw.UA, "Authorization": f"JWT {token}"},
            timeout=15,
        )
        return jsonify({"ok": resp.status_code == 204, "status": resp.status_code})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/reorder-photo", methods=["POST"])
def reorder_photo():
    """Сменить порядок / заменить фото. multipart: token, photo_id, order, file (optional)"""
    token = (request.form.get("token") or "").strip().strip('"\'')
    photo_id = (request.form.get("photo_id") or "").strip()
    new_order = request.form.get("order", "0")
    if not token or not photo_id:
        return jsonify({"error": "need token and photo_id"})
    if _blocked_saved_jwt(token):
        return jsonify(ok=False, message=ACCOUNT_BLOCKED_MESSAGE), 409
    import httpx
    try:
        kw = {"data": {"order": new_order, "type": "photo"}}
        f = request.files.get("file")
        if f:
            kw["files"] = {"file": (f.filename, f.read(), f.content_type or "image/jpeg")}
        resp = httpx.patch(
            f"{tw.BASE}/api/photo/{photo_id}/",
            headers={"User-Agent": tw.UA, "Authorization": f"JWT {token}"},
            timeout=30, **kw,
        )
        if resp.status_code in (200, 201):
            return jsonify({"ok": True, **resp.json()})
        else:
            body = {}
            try:
                body = resp.json()
            except Exception:
                pass
            return jsonify({"ok": False, "status": resp.status_code,
                            "message": body.get("Message", resp.text[:200])})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/my-photos", methods=["POST"])
def my_photos():
    """Получить список фото анкеты. JSON: {token}"""
    data = request.get_json(force=True)
    token = (data.get("token") or "").strip().strip('"\'')
    if not token:
        return jsonify({"error": "need token"})
    saved = _find_saved_account(jwt=token)
    if saved and _account_is_blocked(saved[1]):
        return jsonify(error=ACCOUNT_BLOCKED_MESSAGE), 409
    previous_name = saved[1].get("profile_name") if saved else None
    import httpx
    try:
        resp = httpx.get(
            f"{tw.BASE}/api/users/me/",
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Authorization": f"JWT {token}"},
            timeout=15,
        )
        me = resp.json()
        if resp.is_success and saved:
            _record_account_profile(*saved, token, me, previous_name)
        if resp.is_success and _profile_moderation_status(me) == ACCOUNT_MODERATION_BLOCKED:
            return jsonify(error=ACCOUNT_BLOCKED_MESSAGE), 409
        avatar = me.get("avatar")
        photos = me.get("photos", [])
        result = []
        if avatar and isinstance(avatar, dict):
            result.append({"id": avatar.get("id"), "url": avatar.get("preview") or avatar.get("file"),
                           "order": avatar.get("order", 0), "is_avatar": True})
        for p in photos:
            if isinstance(p, dict):
                result.append({"id": p.get("id"), "url": p.get("preview") or p.get("file"),
                               "order": p.get("order"), "is_avatar": False})
        return jsonify({"photos": result})
    except Exception as e:
        return jsonify({"error": str(e)})


# ---- API: пресеты (server-side JSON storage) ----
PRESETS_FILE = DATA_DIR / "presets.json"
PRESETS_LOCK = threading.RLock()
TRAFFIK_ROSTER.presets_lock = PRESETS_LOCK


def _preset_worker_name(preset: str) -> str | None:
    members = TRAFFIK_ROSTER.view().get("members", [])
    by_name = {normalized_name(member["name"]): member["name"] for member in members}
    key = normalized_name(preset)
    return by_name.get(PRESET_ALIASES.get(key, key))


def _same_preset_group(actual: object, selected: str) -> bool:
    if not isinstance(actual, str) or not actual:
        return False
    worker = _preset_worker_name(selected)
    if worker:
        return _preset_worker_name(actual) == worker
    selected_key = normalized_name(selected)
    actual_key = normalized_name(actual)
    return PRESET_ALIASES.get(actual_key, actual_key) == PRESET_ALIASES.get(selected_key, selected_key)


def _preset_config(preset: str) -> dict:
    presets = _load_presets()
    if preset in presets:
        return presets[preset]
    for name, config in presets.items():
        if _same_preset_group(name, preset):
            return config
    return {}


def _preset_ignore_messaged_active(preset: str) -> bool:
    """Временный чекбокс в Пресетах «лайкать даже тех, кому уже писали»: пока
    not expired, отключает фильтр _recipient_was_messaged в лайк-цикле."""
    try:
        deadline = float(_preset_config(preset).get("like_ignore_messaged_until") or 0)
    except (TypeError, ValueError):
        return False
    return deadline > time.time()


def _load_presets():
    with PRESETS_LOCK:
        if not PRESETS_FILE.exists():
            return {}
        try:
            return json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}


def _save_presets(data):
    with PRESETS_LOCK:
        _write_json(PRESETS_FILE, data)


def _preset_delay(preset_cfg: dict, min_key: str, max_key: str,
                   default_min: float, default_max: float) -> tuple[float, float]:
    """Достаёт пару delay_min/delay_max из настроек пресета (поля из формы —
    строки, могут быть пустыми/некорректными), с отказом на дефолт при любой
    ошибке парсинга. Если min > max после парсинга — меняет местами, чтобы
    random.uniform не упал."""
    try:
        dmin = float(preset_cfg.get(min_key, default_min))
    except (TypeError, ValueError):
        dmin = default_min
    try:
        dmax = float(preset_cfg.get(max_key, default_max))
    except (TypeError, ValueError):
        dmax = default_max
    if dmin < 0:
        dmin = 0.0
    if dmax < dmin:
        dmin, dmax = dmax, dmin
    return dmin, dmax

FEED_FILTER_FIELDS = (
    ("distance", 10, 100, "Радиус поиска"),
    ("minAges", 18, 80, "Возраст от"),
    ("maxAges", 18, 80, "Возраст до"),
)


def _preset_feed_filter(preset_cfg: dict) -> dict:
    if "feed_filter" not in preset_cfg:
        return {}
    data = preset_cfg["feed_filter"]
    if not isinstance(data, dict):
        raise ValueError("Укажи радиус и обе границы возраста.")
    values = {}
    for key, minimum, maximum, label in FEED_FILTER_FIELDS:
        value = data.get(key)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{label} — целое число от {minimum} до {maximum}.")
        values[key] = value
    if values["minAges"] > values["maxAges"]:
        raise ValueError("Возраст «от» должен быть не больше возраста «до».")
    return values


def _preset_onboarding_filter(preset_cfg: dict) -> dict:
    values = _preset_feed_filter(preset_cfg)
    gender = preset_cfg.get("gender_filter")
    if isinstance(gender, str) and gender in FEED_GENDERS:
        values["gender"] = gender
    return values


@app.route("/api/presets", methods=["GET"])
def get_presets():
    with PRESETS_LOCK:
        return jsonify(_load_presets())

@app.route("/api/presets", methods=["POST"])
def save_presets():
    with PRESETS_LOCK:
        data = request.get_json(force=True)
        if not isinstance(data, dict) or any(not isinstance(config, dict) for config in data.values()):
            return jsonify(ok=False, error="Некорректные настройки пресетов."), 400
        if any(not isinstance(name, str) or not name.strip() or name.strip() != name or len(name) > 120
               for name in data):
            return jsonify(ok=False, error="Некорректное имя пресета."), 400
        for name, config in data.items():
            try:
                _preset_feed_filter(config)
            except ValueError as exc:
                return jsonify(ok=False, error=f"{name}: {exc}"), 400
        current = _load_presets()
        members = TRAFFIK_ROSTER.view().get("members", [])
        merged, _ = sync_preset_configs(data, members)
        for name, config in current.items():
            linked_member = any(
                normalized_name(name) == normalized_name(member["name"])
                or PRESET_ALIASES.get(normalized_name(name), normalized_name(name))
                    == PRESET_ALIASES.get(normalized_name(member["name"]), normalized_name(member["name"]))
                for member in members
            )
            if name not in data and linked_member:
                merged[name] = config
        _save_presets(merged)
    return jsonify({"ok": True})


def _preset_has_traffik_member(name: str, members: list[dict]) -> bool:
    key = normalized_name(name)
    canonical = PRESET_ALIASES.get(key, key)
    return any(PRESET_ALIASES.get(normalized_name(member["name"]), normalized_name(member["name"])) == canonical
               for member in members)


@app.post("/api/presets/cleanup")
def api_presets_cleanup():
    """Убирает из списка пресеты, у которых нет ни мембера в Traffik, ни анкет. dry_run (по умолчанию) только
    показывает, что будет убрано. Анкеты и мемберы Traffik не трогаются. Без свежего списка мемберов не работает:
    иначе пресеты реальных мемберов выглядели бы «лишними»."""
    data = request.get_json(silent=True)
    dry_run = bool(data.get("dry_run", True)) if isinstance(data, dict) else True
    roster = TRAFFIK_ROSTER.view()
    if roster.get("status") not in ("ready", "summary_only", "publishing"):
        return jsonify(ok=False, error="Traffik сейчас недоступен: не знаю, каких мемберов там нет. Попробуй позже."), 409
    members = roster.get("members", [])

    with ACCOUNTS_LOCK:
        owners = [owner for owner in (_preset_number_owner(account) for account in ACCOUNTS.values())
                  if isinstance(owner, str) and owner]

    with PRESETS_LOCK:
        presets = _load_presets()
        removed, kept_with_accounts = [], []
        for name in presets:
            if _preset_has_traffik_member(name, members):
                continue
            if any(_same_preset_group(owner, name) for owner in owners):
                kept_with_accounts.append(name)
            else:
                removed.append(name)
        if removed and not dry_run:
            _save_presets({name: config for name, config in presets.items() if name not in removed})
    return jsonify(ok=True, dry_run=dry_run, removed=removed, kept_with_accounts=kept_with_accounts)


@app.post("/api/presets/delete-with-accounts")
def api_preset_delete_with_accounts():
    """Удаляет пресет вместе с анкетами, которые сейчас в нём (поле preset; отвязанные previous_preset не трогаются).
    Анкеты удаляются из софта безвозвратно. Мемберов Traffik это не касается: пресет с мембером не удаляется."""
    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    expected = data.get("expected_accounts") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400
    roster = TRAFFIK_ROSTER.view()
    if roster.get("status") not in ("ready", "summary_only", "publishing"):
        return jsonify(ok=False, error="Traffik сейчас недоступен: не знаю, какие пресеты — мемберы. Попробуй позже."), 409
    if _preset_has_traffik_member(preset, roster.get("members", [])):
        return jsonify(ok=False, error="Это мембер Traffik. Сначала удали его в Traffik."), 409
    with LIKE_JOBS_LOCK:
        like_job = LIKE_JOBS.get(preset)
    with BROADCAST_JOBS_LOCK:
        broadcast_job = BROADCAST_JOBS.get(preset)
    if any(job and job.get("running") for job in (like_job, broadcast_job)):
        return jsonify(ok=False, error="У пресета идут лайки или рассылка. Останови их."), 409

    with ACCOUNTS_LOCK:
        labels = [label for label, account in ACCOUNTS.items() if _same_preset_group(account.get("preset"), preset)]
        if isinstance(expected, int) and expected != len(labels):
            return jsonify(ok=False, error=f"Число анкет изменилось ({len(labels)}, а не {expected}). Обнови страницу."), 409
        if labels:
            try:
                _save_accounts({label: account for label, account in ACCOUNTS.items() if label not in labels})
            except OSError:
                app.logger.exception("Не удалось удалить анкеты пресета.")
                return jsonify(ok=False, error="Не удалось сохранить список анкет."), 500
            for label in labels:
                del ACCOUNTS[label]

    def group(name: str) -> str:
        key = normalized_name(name)
        return PRESET_ALIASES.get(key, key)
    with PRESETS_LOCK:
        presets = _load_presets()
        _save_presets({name: config for name, config in presets.items() if group(name) != group(preset)})
    return jsonify(ok=True, removed_accounts=len(labels))


@app.post("/api/presets/remove-blocked")
def api_preset_remove_blocked():
    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400

    with ACCOUNTS_LOCK:
        detached = {label: {**account, "preset": "", "previous_preset": account.get("preset")}
                    for label, account in ACCOUNTS.items()
                    if _same_preset_group(account.get("preset"), preset) and _account_is_blocked(account)}
        if detached:
            try:
                _save_accounts({**ACCOUNTS, **detached})
            except OSError:
                return jsonify(ok=False, error="Не удалось сохранить список анкет."), 500
            for label, record in detached.items():
                ACCOUNTS[label].update(preset="", previous_preset=record["previous_preset"])

    return jsonify(ok=True, removed=list(detached))


PRESET_AVATARS_FILE = DATA_DIR / "preset_avatars.json"
PRESET_AVATARS_LOCK = threading.Lock()
PRESET_AVATAR_MAX_CHARS = 250_000
_AVATAR_DATA_URL = re.compile(r"data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+")


def _load_preset_avatars() -> dict:
    with PRESET_AVATARS_LOCK:
        try:
            data = json.loads(PRESET_AVATARS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) else {}


@app.get("/api/preset-avatars")
def api_preset_avatars_get():
    response = jsonify(_load_preset_avatars())
    response.cache_control.no_store = True
    return response


@app.post("/api/preset-avatars")
def api_preset_avatars_set():
    """Аватарка пресета (локально, квадрат ~128 px, data URL). Пустая строка — убрать."""
    data = request.get_json(silent=True)
    name = data.get("name") if isinstance(data, dict) else None
    image = data.get("image") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or not isinstance(image, str):
        return jsonify(ok=False, error="Укажи пресет и картинку."), 400
    if image and (len(image) > PRESET_AVATAR_MAX_CHARS or not _AVATAR_DATA_URL.fullmatch(image)):
        return jsonify(ok=False, error="Картинка должна быть png, jpeg или webp не больше ~180 КБ."), 400
    with PRESET_AVATARS_LOCK:
        try:
            current = json.loads(PRESET_AVATARS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {}
        if not isinstance(current, dict):
            current = {}
        if image:
            current[name] = image
        else:
            current.pop(name, None)
        try:
            _write_json(PRESET_AVATARS_FILE, current)
        except OSError:
            return jsonify(ok=False, error="Не удалось сохранить аватарку."), 500
    return jsonify(ok=True)


@app.post("/api/presets/broadcast-preview")
def api_presets_broadcast_preview():
    """Сколько человек получит сообщение, если запустить рассылку прямо сейчас:
    мэтчи без переписки (EMPTY_CHATS_PATH), которым ещё не писали. Только чтение, ничего не отправляет."""
    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset.strip():
        return jsonify(ok=False, error="Укажи пресет."), 400
    active, _dead, _blocked = _preset_job_accounts(preset)
    if not active:
        return jsonify(ok=False, error="В пресете нет активных анкет с JWT."), 409
    from concurrent.futures import ThreadPoolExecutor

    def count_one(item):
        label, number = item
        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            jwt, proxy, my_id = ((account.get("jwt"), account.get("proxy", ""), str(account.get("user_id") or ""))
                                 if account else ("", "", ""))
        row = {"number": number, "free": 0, "total": 0, "error": ""}
        if not jwt:
            row["error"] = "нет JWT"
            return row
        client = None
        try:
            client = _make_web_client(jwt, False, lambda message: None, proxy=proxy, log_requests=False)
            for chat in _broadcast_pages(client.call, EMPTY_CHATS_PATH, _CHAT_LIST_PAGE_SIZE):
                row["total"] += 1
                chat_id = str(chat.get("id") or "")
                if not _chat_was_messaged(chat_id, _chat_recipient_id(chat, my_id), preset):
                    row["free"] += 1
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        finally:
            if client is not None:
                try:
                    client.http.close()
                except Exception:
                    pass
        return row

    with ThreadPoolExecutor(max_workers=min(8, len(active))) as pool:
        rows = sorted(pool.map(count_one, active), key=lambda row: row["number"])
    return jsonify(ok=True, free=sum(r["free"] for r in rows), total=sum(r["total"] for r in rows), accounts=rows)


@app.post("/api/presets/refresh-proxies")
def api_preset_refresh_proxies():
    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400
    if preset not in _load_presets() and not _preset_worker_name(preset):
        return jsonify(ok=False, error="Пресет не найден."), 404

    with ACCOUNT_PROXY_CHANGED:
        accounts, _, _ = _preset_job_accounts(preset)
        if not accounts:
            return jsonify(ok=False, error="В пресете нет доступных анкет."), 400

        updates = {}
        with _proxy_pool_lock:
            if not PROXY_POOL:
                return jsonify(ok=False, error="Пул прокси пуст. Добавь прокси в «Настройках»."), 400
            for label, _ in sorted(accounts, key=lambda item: item[1]):
                account = ACCOUNTS[label]
                stored_proxy = account.get("proxy")
                current = _normalize_proxy(stored_proxy) if isinstance(stored_proxy, str) else ""
                proxy = _pick_replacement_proxy(current)
                if proxy and proxy != current:
                    updates[label] = {**account, "proxy": proxy}

        if updates:
            try:
                _save_accounts({**ACCOUNTS, **updates})
            except OSError:
                return jsonify(ok=False, error="Не удалось сохранить прокси анкет."), 500
            for label, account in updates.items():
                ACCOUNTS[label]["proxy"] = account["proxy"]
            ACCOUNT_PROXY_CHANGED.notify_all()

    return jsonify(ok=True, updated=len(updates), total=len(accounts))


@app.post("/api/presets/check-verification")
def api_preset_check_verification():
    """Кнопка «Проверить верификацию»: по одному запросу ленты на каждую анкету
    пресета без отметки «Верификация» — если Twinby не отвечает verification_required,
    анкету реально можно лайкать, и чек-бокс можно смело проставить (см.
    _check_account_verification / _mark_account_verified)."""
    from concurrent.futures import ThreadPoolExecutor

    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400
    if preset not in _load_presets() and not _preset_worker_name(preset):
        return jsonify(ok=False, error="Пресет не найден."), 404

    accounts, _, _ = _preset_job_accounts(preset)
    with ACCOUNTS_LOCK:
        targets = [(label, ACCOUNTS[label].copy()) for label, _ in accounts if not ACCOUNTS[label].get("verified")]
    if not targets:
        return jsonify(ok=True, checked=0, verified=[], needs_verification=0, errors=0)

    def worker(item):
        label, account = item
        return label, _check_account_verification(label, account)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, targets))

    verified_labels = []
    needs_verification = 0
    errors = 0
    for label, res in results:
        if not res.get("ok"):
            errors += 1
            continue
        if res.get("requires_verification"):
            needs_verification += 1
            continue
        with ACCOUNTS_LOCK:
            current = ACCOUNTS.get(label)
            if current is not None and not current.get("verified"):
                current["verified"] = True
                verified_labels.append(label)
    if verified_labels:
        try:
            _save_accounts(ACCOUNTS)
        except OSError:
            return jsonify(ok=False, error="Не удалось сохранить отметки верификации."), 500

    return jsonify(ok=True, checked=len(targets), verified=verified_labels,
                   needs_verification=needs_verification, errors=errors)


@app.route("/preset-register", methods=["POST"])
def preset_register():
    """Зарегать анкету через VK токен, вернуть JWT + user info."""
    import httpx
    data = request.get_json(force=True)
    vk_token = (data.get("vk_token") or "").strip()
    if not vk_token:
        return jsonify({"ok": False, "error": "Нет VK токена"})
    saved = _find_saved_account(vk_token=vk_token)
    if saved and _account_is_blocked(saved[1]):
        return jsonify(ok=False, error=ACCOUNT_BLOCKED_MESSAGE), 409

    try:
        resp = httpx.post(
            f"{tw.BASE}{AUTH_VK_PATH}",
            json={"provider": "vk", "token": vk_token},
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Content-Type": "application/json"},
            timeout=30,
        )
        if resp.status_code >= 400:
            return jsonify({"ok": False, "error": f"Статус {resp.status_code}: {resp.text[:300]}"})
        rd = resp.json()
        jwt_token = rd.get("accessToken", "")
        if not jwt_token:
            return jsonify({"ok": False, "error": f"Нет accessToken: {json.dumps(rd, ensure_ascii=False)[:300]}"})

        # Получим имя и ID
        user_name = ""
        user_id = ""
        moderation_status = None
        try:
            me_resp = httpx.get(
                f"{tw.BASE}{tw.API['me']}",
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Authorization": f"JWT {jwt_token}"},
                timeout=15,
            )
            if me_resp.status_code < 400:
                me = me_resp.json()
                user_name = me.get("name", "")
                user_id = str(me.get("id", ""))
                moderation_status = _profile_moderation_status(me)
                _log_registration_id(user_id, user_name, source="preset_register")
        except Exception:
            pass

        if moderation_status == ACCOUNT_MODERATION_BLOCKED:
            saved = _find_saved_account(user_id=user_id, jwt=jwt_token)
            if saved:
                _remember_account_blocked(*saved)
            return jsonify(ok=False, error=ACCOUNT_BLOCKED_MESSAGE), 409

        # Если переданы координаты — сразу ставим локацию
        lat_s = str(data.get("latitude", "")).strip()
        lon_s = str(data.get("longitude", "")).strip()
        if lat_s and lon_s:
            try:
                httpx.patch(
                    f"{tw.BASE}/api/users/me/",
                    headers={"User-Agent": tw.UA, "Authorization": f"JWT {jwt_token}",
                             "Content-Type": "application/json"},
                    json={"location": f"POINT({lat_s} {lon_s})"},
                    timeout=15,
                )
            except Exception:
                pass

        return jsonify({"ok": True, "jwt": jwt_token, "user_id": user_id, "name": user_name})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/apply-preset", methods=["POST"])
def apply_preset():
    """Применить пресет: location + city + filter через Flask-прокси (обход CORS)."""
    import httpx
    data = request.get_json(force=True)
    token = (data.get("token") or "").strip().strip('"\'')
    p = data.get("preset", {})
    if not token:
        return jsonify({"ok": False, "log": "Нет токена"})
    if _blocked_saved_jwt(token):
        return jsonify(ok=False, log=ACCOUNT_BLOCKED_MESSAGE), 409

    headers = {"User-Agent": tw.UA, "Authorization": f"JWT {token}",
               "Content-Type": "application/json", "Accept": "application/json"}
    log_lines = []

    # 1) PATCH /api/users/me/ — location + city
    me_body = {}
    lat_s = str(p.get("latitude", "")).strip()
    lon_s = str(p.get("longitude", "")).strip()
    if lat_s and lon_s:
        me_body["location"] = f"POINT({lat_s} {lon_s})"
    city_name = p.get("city_name", "")
    if city_name:
        me_body["nameCity"] = city_name
    if me_body:
        try:
            r = httpx.patch(f"{tw.BASE}/api/users/me/", headers=headers,
                            json=me_body, timeout=15)
            log_lines.append(f"Профиль: {r.status_code}")
        except Exception as e:
            log_lines.append(f"Профиль ошибка: {e}")

    # 2) PATCH /api/users/me/filter/ — фильтры
    filter_body = {}
    if p.get("min_age"):
        filter_body["minAges"] = int(p["min_age"])
    if p.get("max_age"):
        filter_body["maxAges"] = int(p["max_age"])
    if p.get("distance"):
        filter_body["distance"] = int(p["distance"])
    if p.get("filter_gender"):
        filter_body["gender"] = p["filter_gender"]
    if filter_body:
        try:
            r = httpx.patch(f"{tw.BASE}/api/users/me/filter/", headers=headers,
                            json=filter_body, timeout=15)
            log_lines.append(f"Фильтр: {r.status_code}")
        except Exception as e:
            log_lines.append(f"Фильтр ошибка: {e}")

    log_lines.append("Готово!")
    return jsonify({"ok": True, "log": "\n".join(log_lines)})


# ---- Вкладка: Пресеты ----
PAGE_PRESETS = r"""
<p class="hint">Пресет = персона (имя + возраст + пометка). Укажи имя и сколько анкет зарегать —
  софт возьмёт VK-токены из пула (вкладка «Настройки»), прогонит полный онбординг и покажет результат в логе ниже.</p>

<div class="form-panel">
  <div><label class="l" for="newPresetName">Имя пресета</label>
    <input type="text" id="newPresetName" placeholder="Название пресета"></div>
  <div><label class="l" for="newPresetCount">Кол-во анкет</label>
    <input type="number" id="newPresetCount" value="1" min="1"></div>
  <label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--quiet);margin-bottom:9px">
    <input type="checkbox" id="newPresetUseEmail"> через Email+код вместо VK</label>
  <button class="go" onclick="createAndRegister()">Зарегать</button>
</div>
<p class="hint" id="poolStatsLine">Пул VK-токенов: загрузка...</p>

<section id="traffikRoster">
  <style>
    #traffikRoster {margin-bottom:16px}
    #traffikRoster [data-roster-status] {margin:3px 0 10px;color:var(--muted);font-size:12px}
    #traffikRoster .traffik-roster-card {display:block}
    #traffikRoster summary {cursor:pointer;overflow-wrap:anywhere}
    #traffikRoster small {margin-left:8px;color:var(--muted)}
    #traffikRoster .traffik-roster-profiles {display:grid;gap:6px;list-style:none;margin:10px 0 0;padding:0}
    #traffikRoster .traffik-roster-card p {font-size:13px;overflow-wrap:anywhere}
    #traffikRoster .traffik-roster-profiles .acct-card {margin:0}
  </style>
  <h3>Пресеты Traffik</h3>
  <p data-roster-status aria-live="polite">Загружаем мемберов…</p>
</section>
<script src="{{ url_for('static', filename='traffik-roster.js', v=4) }}" defer></script>
<button type="button" class="go danger" onclick="cleanupPresets()" style="margin-bottom:6px">Убрать пресеты без мембера и без анкет</button>
<div id="presetCleanupLog" class="hint" role="status" style="margin-bottom:10px"></div>
<div id="presetsList"></div>
<div id="presetDetail" style="display:none"></div>
<button type="button" class="go" onclick="clearPresetLog()" style="margin-bottom:6px">Очистить лог</button>
<button type="button" onclick="stopBulkRegister()" title="Остановить регистрацию анкет этого пресета (если идёт) — уже пройденные токены остаются занятыми, оставшиеся свободными, следующий запуск продолжит с них"
  style="margin-bottom:6px;margin-inline-start:6px;background:none;border:1px solid var(--line);color:var(--muted);font-size:12px;padding:4px 9px;border-radius:8px;cursor:pointer">
  ⏸ Стоп регистрации
</button>
<div id="presetLog" class="preset-log" aria-label="Журнал пресета"></div>
<details id="presetDiagnostics" class="preset-log-diagnostics" hidden>
  <summary>Замеры скорости</summary>
  <div id="presetTimingLog" class="preset-log"></div>
</details>

<script>
const DEFAULT_FEED_FILTER={{ default_feed_filter|tojson }};
const PRESET_CITY_POPULATIONS={{ city_populations|tojson }};
const FEED_GENDER_OPTIONS={{ feed_genders.items()|list|tojson }};
const EMAIL_PROVIDER_LABELS_JS={{ email_provider_labels|tojson }};
let PRESETS={};
let PRESET_AVATARS={};
let TRAFFIK_MEMBERS=[];
let PRESET_ALIASES={{ preset_aliases|tojson }};
function presetWorker(name){
  const key=String(name||'').normalize('NFKC').trim().toLocaleLowerCase().replace(/\s+/g,' ');
  const canonical=PRESET_ALIASES[key]||key;
  return TRAFFIK_MEMBERS.find(member=>member.name.normalize('NFKC').trim().toLocaleLowerCase().replace(/\s+/g,' ')===canonical)?.name||null;
}
function presetGroup(name){
  const worker=presetWorker(name);
  if(worker) return worker;
  const key=String(name||'').normalize('NFKC').trim().toLocaleLowerCase().replace(/\s+/g,' ');
  return PRESET_ALIASES[key]||name;
}
function presetConfig(name){
  return PRESETS[name]||PRESETS[Object.keys(PRESETS).find(key=>presetGroup(key)===name)]||{};
}
let ACCOUNTS_CACHE={};
let OPEN_PRESET=null;
let VK_POOL_STATS={total:0,available:0,used:0};

function loadVkPoolStats(){
  fetch('/api/vk-pool-stats').then(r=>r.json()).then(d=>{
    VK_POOL_STATS=d;
    const line=document.getElementById('poolStatsLine');
    if(line) line.innerText='Пул VK-токенов: '+d.total+' всего · '+d.available+' доступно · '+d.used+' использовано.';
    renderPresetDetail();
  });
}

let accountsCacheRequest = null;

async function loadAccountsCache(cb){
  if(!accountsCacheRequest){
    accountsCacheRequest = fetch('/api/accounts?include_traffik_id=1', {cache:'no-store'})
      .then(response=>{
        if(!response.ok) throw new Error('Не удалось загрузить анкеты.');
        return response.json();
      })
      .then(data=>{ACCOUNTS_CACHE=data||{};})
      .finally(()=>{accountsCacheRequest=null;});
  }
  await accountsCacheRequest;
  if(cb) cb();
}

function accountsForPreset(name){
  return Object.entries(ACCOUNTS_CACHE).filter(([,account])=>account.preset && presetGroup(account.preset)===presetGroup(name))
    .sort(([,left],[,right])=>(right.preset_number||0)-(left.preset_number||0));
}

function reorderPresetAccounts(){
  const list=document.getElementById('presetAccountList');
  if(!list || !OPEN_PRESET) return;
  const cards=new Map(Array.from(list.children, card=>[card.dataset.accountLabel,card]));
  let next=list.firstElementChild;
  for(const [label,account] of accountsForPreset(OPEN_PRESET)){
    const card=cards.get(label);
    if(!card) continue;
    card.dataset.accountPremium=String(Boolean(account.premium));
    if(card===next) next=next.nextElementSibling;
    else list.insertBefore(card,next);
  }
}

const presetCountFormat = new Intl.NumberFormat('ru-RU');

function renderPresetTotals(){
  if(!OPEN_PRESET) return;
  const accounts=accountsForPreset(OPEN_PRESET);
  for(const output of document.querySelectorAll('#presetDetail [data-preset-total]')){
    const key=output.dataset.presetTotal;
    const count=accounts.reduce((sum,[label,account])=>{
      const value=Number(latestAccountStats[label]?.[key] ?? account[key]);
      return sum+(Number.isSafeInteger(value) && value>=0 ? value : 0);
    },0);
    const text=presetCountFormat.format(count);
    if(output.textContent!==text) output.textContent=text;
  }
}

async function removeBlockedPresetAccounts(button){
  const preset=OPEN_PRESET;
  if(!preset || !confirm('Удалить заблокированные анкеты из этого пресета?')) return;
  const status=document.getElementById('removeBlockedStatus');
  button.disabled=true;
  status.textContent='Обновляю список…';
  try {
    const response=await fetch('/api/presets/remove-blocked',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось обновить список.');
    const removed = new Set(data.removed);
    for(const view of document.querySelectorAll('#traffikRoster [data-account-label]')){
      if(removed.has(view.dataset.accountLabel)) view.closest('li')?.remove();
    }
    for(const label of data.removed){
      for(const accounts of [ACCOUNTS_CACHE, window._ACCOUNTS]){
        if(accounts?.[label] && presetGroup(accounts[label].preset)===preset) accounts[label].preset='';
      }
    }
    renderPresets();
    if(OPEN_PRESET===preset){
      document.getElementById('removeBlockedStatus').textContent=data.removed.length
        ?'Удалено из пресета '+data.removed.length+'.':'Заблокированных анкет нет.';
    }
  } catch(error) {
    status.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

async function checkPresetVerification(button){
  const preset=OPEN_PRESET;
  if(!preset) return;
  const status=document.getElementById('checkVerificationStatus');
  button.disabled=true;
  status.textContent='Проверяю ленту у анкет без отметки...';
  try {
    const response=await fetch('/api/presets/check-verification',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось проверить верификацию.');
    for(const label of data.verified){
      for(const accounts of [ACCOUNTS_CACHE, window._ACCOUNTS]){
        if(accounts?.[label]) accounts[label].verified=true;
      }
    }
    if(data.checked===0) status.textContent='Все анкеты уже отмечены.';
    else status.textContent='Проверено '+data.checked+': отмечено '+data.verified.length
      +', требуют верификации '+data.needs_verification
      +(data.errors?', ошибок '+data.errors:'')+'.';
    if(OPEN_PRESET===preset && data.verified.length) renderPresetDetail();
  } catch(error) {
    status.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

async function checkPresetStatus(button){
  const preset=OPEN_PRESET;
  if(!preset) return;
  const status=document.getElementById('checkPresetStatusLine');
  button.disabled=true;
  status.textContent='Сверяю статус со всеми анкетами в Twinby...';
  try {
    const response=await fetch('/api/presets/check-status',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось проверить статус.');
    for(const label of data.newly_blocked){
      for(const accounts of [ACCOUNTS_CACHE, window._ACCOUNTS]){
        if(accounts?.[label]) accounts[label].moderation_status=3;
      }
    }
    if(data.checked===0) status.textContent='Нет активных анкет для проверки.';
    else status.textContent='Проверено '+data.checked+': онбординг пройден у '+data.onboarded
      +(data.newly_blocked.length?', заблокировано '+data.newly_blocked.length:'')
      +(data.errors?', ошибок '+data.errors:'')+'.';
    if(OPEN_PRESET===preset) renderPresetDetail();
  } catch(error) {
    status.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

async function fixPresetLocations(button){
  const preset=OPEN_PRESET;
  if(!preset) return;
  const status=document.getElementById('fixLocationsStatusLine');
  button.disabled=true;
  status.textContent='Переотправляю геопозицию всем анкетам...';
  try {
    const response=await fetch('/api/presets/fix-locations',{
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось исправить геопозицию.');
    if(data.checked===0) status.textContent='Нет анкет с сохранённой точкой.';
    else status.textContent='Проверено '+data.checked+': исправлено '+data.fixed
      +(data.skipped?', пропущено '+data.skipped:'')
      +(data.errors?', ошибок '+data.errors:'')+'.';
  } catch(error) {
    status.textContent=error.message;
  } finally {
    button.disabled=false;
  }
}

async function deletePresetAccount(button){
  const card=button.closest('[data-account-label]');
  const label=card.dataset.accountLabel;
  const account=ACCOUNTS_CACHE[label];
  const preset=account?.preset;
  if(!preset || presetGroup(preset)!==OPEN_PRESET) return;
  const number=(card.querySelector('.account-number')?.textContent || '').trim() || ('№ '+account.preset_number);
  if(!confirm('Удалить сохранённую анкету '+number+' из «'+preset+'»?')) return;
  const status=card.querySelector('[data-remove-account-status]');
  button.disabled=true;
  status.hidden=true;
  try {
    const query=new URLSearchParams({preset});
    const response=await fetch('/api/accounts/'+encodeURIComponent(label)+'?'+query,{method:'DELETE'});
    const data=await response.json();
    if(!response.ok || !data.ok) throw new Error(data.error || 'Не удалось удалить анкету.');
    for(const accounts of [ACCOUNTS_CACHE, window._ACCOUNTS]){
      if(accounts?.[label]?.preset===preset) delete accounts[label];
    }
    delete latestAccountStats[label];
    for(const view of document.querySelectorAll('#traffikRoster [data-account-label]')){
      if(view.dataset.accountLabel===label) view.closest('li')?.remove();
    }
    renderPresets();
    logMsg('Анкета '+number+' удалена из «'+preset+'».');
  } catch(error) {
    const message=error.message || 'Не удалось удалить анкету.';
    if(status.isConnected){
      status.textContent=message;
      status.hidden=false;
    } else {
      logMsg(message);
    }
  } finally {
    button.disabled=false;
  }
}

function renderAccountStatus(flag, label, enabled){
  return '<span class="account-status" data-account-flag="'+flag+'" data-enabled="'+Boolean(enabled)+'">'
    +label+' <strong>'+accountStatusText(enabled)+'</strong></span>';
}

let accountImportPending=false;

function createAndRegister(){
  if(accountImportPending){logMsg('Добавление аккаунтов уже выполняется.');return;}
  const name=document.getElementById('newPresetName').value.trim();
  const count=parseInt(document.getElementById('newPresetCount').value)||0;
  if(!name){alert('Введи имя пресета');return;}
  if(count<=0){alert('Укажи количество анкет для регистрации');return;}
  if(!PRESETS[name]){PRESETS[name]={};savePresets(renderPresets);}
  document.getElementById('newPresetName').value='';
  const useEmail=!!(document.getElementById('newPresetUseEmail')||{}).checked;
  runBulkRegister(name,count,useEmail);
}

let ACTIVE_BULK_JOB=null;  // {job_id,preset} — не null, пока фоновая регистрация идёт (переживает reload)

function pollBulkJob(jobId,preset,count,shown){
  shown=shown||0;
  fetch('/api/bulk-register/status?job_id='+encodeURIComponent(jobId)).then(r=>r.json()).then(st=>{
    (st.log||[]).slice(shown).forEach(line=>logMsg('  '+line));
    shown=(st.log||[]).length;
    if(!st.done){setTimeout(()=>pollBulkJob(jobId,preset,count,shown),1500);return;}
    const d=st.result||{};
    logMsg('Зарегано '+(d.registered||0)+' из '+(d.requested||count||'?')+' запрошенных.');
    if(d.bought) logMsg('Куплено новых аккаунтов: '+d.bought);
    (d.buy_notes||[]).forEach(n=>logMsg('  ⚠️ '+n));
    (d.results||[]).forEach(r=>{
      if(r.existing){logSavedAccount(r);return;}
      if(r.ok){
        const onb=r.onboarded?'онбординг ✅':'онбординг ❌ ('+(onboardingErrorText(r.onboard_error)||'?')+')';
        const vid=r.video_verified?'видео ✅':'видео —';
        logMsg('  '+(r.onboarded?'✅':'⚠️')+' '+r.label+' — '+(r.name||'без имени')+' (id='+r.user_id+') · '+(r.city||'город не задан')+' · '+onb+' · '+vid+' · proxy '+(r.proxy||'—'));
      } else {
        logMsg('  ❌ '+(r.token||'')+' — '+(r.error||'ошибка'));
      }
    });
    loadVkPoolStats();
    void loadAccountsCache(renderPresets).catch(error=>logMsg(error.message));
    accountImportPending=false;
    ACTIVE_BULK_JOB=null;
    renderPresets();
  }).catch(e=>{logMsg('Ошибка опроса: '+e);setTimeout(()=>pollBulkJob(jobId,preset,count,shown),3000);});
}

function checkActiveBulkJob(){
  fetch('/api/bulk-register/status').then(r=>r.json()).then(st=>{
    if(!st.job_id||st.done){return;}
    ACTIVE_BULK_JOB={job_id:st.job_id,preset:st.preset};
    accountImportPending=true;
    logMsg('--- '+(st.preset||'?')+': регистрация продолжается в фоне (началась ещё до перезагрузки страницы) ---');
    renderPresets();
    pollBulkJob(st.job_id,st.preset,null,0);
  }).catch(()=>{});
}

function runBulkRegister(name,count,useEmail){
  if(accountImportPending){logMsg('Добавление аккаунтов уже выполняется.');return;}
  accountImportPending=true;
  logMsg('--- '+name+': регистрирую '+count+(useEmail
    ?' анкет(у) через Email+код (без VK)'
    :' анкет(у) из пула VK-токенов (VK→JWT)')+', онбординг, фото, видео ---');
  fetch('/api/bulk-register',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({count:count,label_prefix:name,use_email:!!useEmail})})
  .then(r=>r.json()).then(d=>{
    if(!d.ok){logMsg('Ошибка: '+(d.error||'unknown'));accountImportPending=false;return;}
    if(d.running){logMsg('Предыдущий запуск ещё выполняется.');accountImportPending=false;return;}
    ACTIVE_BULK_JOB={job_id:d.job_id,preset:name};
    renderPresets();
    pollBulkJob(d.job_id,name,count,0);
  }).catch(e=>{logMsg('Ошибка запроса: '+e);accountImportPending=false;});
}

function stopBulkRegister(){
  const preset=(ACTIVE_BULK_JOB&&ACTIVE_BULK_JOB.preset)||OPEN_PRESET||'';
  fetch('/api/bulk-register/stop',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({preset:preset})})
  .then(r=>r.json()).then(d=>{
    logMsg(d.ok?'--- Остановка регистрации запрошена (дойдёт до конца текущей анкеты и встанет) ---'
                :(d.error||'Нечего останавливать.'));
  }).catch(e=>logMsg('Ошибка запроса: '+e));
}

const shownPresetRegLog={};
function loadPresetRegistrationLog(name){
  if(!name||shownPresetRegLog[name]) return;
  fetch('/api/bulk-register/preset-log?preset='+encodeURIComponent(name)).then(r=>r.json()).then(st=>{
    if(!st.job_id) return;
    shownPresetRegLog[name]=true;
    logMsg('--- '+name+': '+(st.done?'лог последней регистрации':'регистрация идёт, продолжаю показывать лог')+' ---');
    (st.log||[]).forEach(line=>logMsg('  '+line));
    if(!st.done){
      accountImportPending=true;
      ACTIVE_BULK_JOB={job_id:st.job_id,preset:name};
      renderPresets();
      pollBulkJob(st.job_id,name,null,(st.log||[]).length);
    }
  }).catch(()=>{});
}

function logSavedAccount(account){
  logMsg('Уже в списке: '+account.label+(account.preset?' · пресет '+account.preset:'')
    +(account.city?' · '+account.city:''));
}

function pickPresetAvatar(name, event){
  if(!name) return;
  if(event && event.shiftKey){
    fetch('/api/preset-avatars',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,image:''})})
      .then(()=>{delete PRESET_AVATARS[name];renderPresets();});
    return;
  }
  const input=document.createElement('input');
  input.type='file'; input.accept='image/png,image/jpeg,image/webp';
  input.onchange=()=>{
    const file=input.files&&input.files[0];
    if(!file) return;
    const img=new Image();
    const url=URL.createObjectURL(file);
    img.onload=async()=>{
      URL.revokeObjectURL(url);
      const size=128, canvas=document.createElement('canvas');
      canvas.width=canvas.height=size;
      const side=Math.min(img.width,img.height);
      canvas.getContext('2d').drawImage(img,(img.width-side)/2,(img.height-side)/2,side,side,0,0,size,size);
      let image=canvas.toDataURL('image/webp',0.86);
      if(!image.startsWith('data:image/webp')) image=canvas.toDataURL('image/jpeg',0.86);
      try{
        const response=await fetch('/api/preset-avatars',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,image})});
        const data=await response.json();
        if(!response.ok||!data.ok) throw new Error(data.error||'Не удалось сохранить аватарку.');
        PRESET_AVATARS[name]=image; renderPresets();
      }catch(error){ logMsg(error.message); }
    };
    img.onerror=()=>{URL.revokeObjectURL(url);logMsg('Не удалось открыть картинку.');};
    img.src=url;
  };
  input.click();
}

async function previewPresetBroadcast(button){
  const preset=OPEN_PRESET;
  if(!preset) return;
  const line=document.getElementById('broadcastStatusLine');
  button.disabled=true; button.textContent='Считаю…'; if(line) line.textContent='';
  try{
    const response=await fetch('/api/presets/broadcast-preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({preset})});
    const data=await response.json();
    if(!response.ok||!data.ok) throw new Error(data.error||'Не удалось посчитать.');
    const parts=data.accounts.map(a=>'№'+a.number+': '+(a.error?'ошибка':a.free)).join(' · ');
    const text='Рассылка сейчас достанется '+data.free+' чел. (мэтчей без переписки: '+data.total+') · '+parts;
    if(line) line.textContent=text;
    logMsg('['+preset+'] '+text);
    data.accounts.filter(a=>a.error).forEach(a=>logMsg('['+preset+'] №'+a.number+': '+a.error));
  }catch(error){
    if(line) line.textContent=error.message;
    logMsg('['+preset+'] '+error.message);
  }finally{
    button.disabled=false; button.textContent='Сколько напишу сейчас';
  }
}

function loadPresets(){
  Promise.all([
    fetch('/api/presets').then(r=>r.json()),
    fetch('/api/preset-avatars').then(r=>r.ok?r.json():{}).catch(()=>({}))
  ]).then(([data,avatars])=>{
    PRESETS=data||{};
    PRESET_AVATARS=avatars||{};
    return loadAccountsCache(renderPresets);
  }).catch(error=>logMsg(error.message));
}

let pendingPresetSave = Promise.resolve();
function savePresets(cb){
  const body = JSON.stringify(PRESETS);
  pendingPresetSave = pendingPresetSave.catch(()=>{}).then(async () => {
    const response = await fetch('/api/presets', {
      method:'POST', headers:{'Content-Type':'application/json'}, body
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось сохранить пресеты');
  });
  pendingPresetSave.then(() => { if (cb) cb(); }, error => logMsg(error.message));
  return pendingPresetSave;
}

function esc(s){return String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');}

async function postPresetCleanup(dryRun){
  const response=await fetch('/api/presets/cleanup',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dry_run:dryRun})
  });
  const data=await response.json();
  if(!response.ok||!data.ok) throw new Error(data.error||('HTTP '+response.status));
  return data;
}
async function cleanupPresets(){
  const log=document.getElementById('presetCleanupLog');
  log.innerText='Проверяю...';
  try{
    const preview=await postPresetCleanup(true);
    const kept=preview.kept_with_accounts.length
      ?' Остаются из-за анкет ('+preview.kept_with_accounts.length+'): '+preview.kept_with_accounts.join(', ')+'.':'';
    if(!preview.removed.length){ log.innerText='Нечего убирать.'+kept; return; }
    if(!confirm('Убрать пресеты ('+preview.removed.length+'): '+preview.removed.join(', ')+'?\nАнкеты и мемберы Traffik не затрагиваются.')){
      log.innerText='';
      return;
    }
    const done=await postPresetCleanup(false);
    if(OPEN_PRESET && done.removed.includes(OPEN_PRESET)){OPEN_PRESET=null;document.getElementById('presetDetail').style.display='none';}
    log.innerText='Убрано пресетов: '+done.removed.length+'.'+kept;
    loadPresets();
  }catch(e){
    log.innerText='Ошибка: '+e.message;
  }
}

async function deletePresetWithAccounts(name,count){
  if(!confirm('Удалить пресет "'+name+'" ВМЕСТЕ с анкетами: '+count+' шт.?\nАнкеты будут удалены из софта безвозвратно.'))return;
  try{
    const response=await fetch('/api/presets/delete-with-accounts',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({preset:name,expected_accounts:count})
    });
    const data=await response.json();
    if(!response.ok||!data.ok) throw new Error(data.error||('HTTP '+response.status));
    if(OPEN_PRESET===name){OPEN_PRESET=null;document.getElementById('presetDetail').style.display='none';}
    document.getElementById('presetCleanupLog').innerText='Удалён пресет "'+name+'" и анкет: '+data.removed_accounts+'.';
    loadPresets();
  }catch(e){
    alert('Не удалось удалить: '+e.message);
  }
}

function deletePreset(name){
  const accountCount=accountsForPreset(name).length;
  if(accountCount){ deletePresetWithAccounts(name,accountCount); return; }
  if(!confirm('Удалить пресет "'+name+'"? Уже зарегистрированные анкеты останутся во вкладке «Аккаунты».'))return;
  delete PRESETS[name];
  if(OPEN_PRESET===name){OPEN_PRESET=null;document.getElementById('presetDetail').style.display='none';}
  savePresets(renderPresets);
}

function openPreset(name){
  OPEN_PRESET=name;
  renderPresetDetail();
  loadPresetRegistrationLog(name);
}

function renderPresets(){
  const box=document.getElementById('presetsList');
  let html='';
  const names=[...new Set([...TRAFFIK_MEMBERS.map(member=>member.name),
    ...Object.keys(PRESETS).map(presetGroup),...Object.values(ACCOUNTS_CACHE).filter(a=>a.preset).map(a=>presetGroup(a.preset))])];
  for(const name of names){
    const cnt=accountsForPreset(name).length;
    const cls=OPEN_PRESET===name?'border-color:var(--quiet)':'';
    const member=TRAFFIK_MEMBERS.find(item=>item.name===name);
    const avatar=PRESET_AVATARS[name];
    const face='<span class="preset-avatar" title="Клик — сменить аватарку, Shift+клик — убрать" onclick="event.stopPropagation();pickPresetAvatar(this.closest(\'[data-preset-card]\').dataset.presetCard,event)">'
      +(avatar?'<img src="'+esc(avatar)+'" alt="">':esc(member?member.emoji:'👤'))+'</span>';
    const regBadge=(ACTIVE_BULK_JOB&&ACTIVE_BULK_JOB.preset===name)?' · <span style="color:var(--accent)">⏳ регистрация идёт</span>':'';
    html+='<div class="acct-card" data-preset-card="'+esc(name)+'" style="cursor:pointer;'+cls+'" onclick="openPreset(\''+esc(name)+'\')">'
      +'<div class="info" style="display:flex;align-items:center;gap:12px">'+face+'<div><b>'+esc(name)+'</b>'
      +'<br><span style="font-size:12px;color:var(--muted)">Анкет: '+cnt+regBadge+'</span></div></div>'
      +'<div style="display:flex;gap:6px;align-items:center">'
      +(member?'':'<button class="copy-btn" onclick="event.stopPropagation();deletePreset(\''+esc(name)+'\')" style="color:var(--danger);border-color:var(--line)">X</button>')
      +'</div></div>';
  }
  if(!html) html='<p class="empty-state"><span class="empty-icon" aria-hidden="true"><span class="nav-icon icon-presets"></span></span>Нет пресетов. Создай первый сверху страницы.</p>';
  box.innerHTML=html;
  if(OPEN_PRESET && names.includes(OPEN_PRESET)) renderPresetDetail();
  else document.getElementById('presetDetail').style.display='none';
}

function renderPresetAccountCard(label,a,displayNumber){
  const onboarded=a.onboarded===true;
  const jwt=a.jwt||'';
  return '<div class="acct-card" data-account-label="'+esc(label)+'" data-account-blocked="'+(a.moderation_status===3)+'"'
    +' data-account-premium="'+Boolean(a.premium)+'"'
    +(a.dead && a.moderation_status!==3?' style="opacity:.55"':'')
    +' onclick="openAccountModal(this.dataset.accountLabel)">'
    +'<div class="info"><button class="account-title" type="button" aria-haspopup="dialog">'
    +'<span class="account-number">№ '+esc(displayNumber??a.preset_number)+' · </span>'
    +'<span data-account-name>'+esc(a.display_name||a.name||a.preset||'Аккаунт')+'</span></button>'
    +'<div class="hint" data-account-location'+(a.city?'':' hidden')+' onclick="if(event.target.closest(\'a\'))event.stopPropagation()">'+accountLocation(a)+'</div>'
    +'<div class="account-summary">'
    +'<span>Лайки <strong data-account-stat="likes_done">'+esc(a.likes_done||'0')+'</strong></span>'
    +'<span>Пропуски <strong data-account-stat="skips_done">'+esc(a.skips_done||'0')+'</strong></span>'
    +'<span>Отправлено сообщений <strong data-account-stat="messages_sent">'+esc(a.messages_sent||'0')+'</strong></span>'
    +'<span class="account-status" data-preset-onboarding data-enabled="'+onboarded+'">Онбординг <strong>'+onboardingStatusText(onboarded)+'</strong></span>'
    +'<div class="account-flags preset-account-flag" onclick="event.stopPropagation()">'
    +'<label class="account-status" data-account-flag="verified" data-enabled="'+Boolean(a.verified)+'" title="Ручная отметка верификации">'
    +'<input type="checkbox" name="verified" '+(a.verified?'checked ':'')
    +'onchange="saveAccountFlag(this.closest(\'.acct-card\').dataset.accountLabel,this)">Верификация</label>'
    +'<p class="err" role="status" hidden></p></div>'
    +renderAccountStatus('premium', 'Премиум', a.premium)
    +(a.subscription_email?'<span class="account-status">Почта: '+esc(a.subscription_email)+'</span>':'')
    +'<span class="account-status account-status--blocked">Заблокирован</span>'
    +'</div><div class="hint preset-account-progress" data-like-progress hidden>'
    +'<span data-like-status></span><span class="preset-limit-countdown" data-like-countdown hidden></span></div>'
    +'<div class="hint" data-broadcast-progress hidden></div>'
    +(a.vk_id?'<span class="jwt">Номер: '+esc(a.vk_id)+'</span>':'')
    +(a.email?'<span class="jwt">Email: '+esc(a.email)+(a.email_provider?' ('+esc(EMAIL_PROVIDER_LABELS_JS[a.email_provider]||a.email_provider)+')':'')+'</span><span class="jwt" data-email-code-status hidden style="cursor:pointer" title="Нажми, чтобы скопировать код" onclick="event.stopPropagation();copyEmailCode(this)"></span>':'')+'</div>'
    +'<div class="account-actions" onclick="event.stopPropagation()">'
    +'<button class="copy-btn" type="button" data-copy="'+esc(jwt)+'" onclick="copyText(this)"'
    +(jwt?'':' disabled')+'>Copy JWT</button>'
    +(a.email?'':'<button class="copy-btn" type="button" data-vk-field="vk_id" onclick="copyVkField(this)"'
    +(a.vk_id?'':' disabled')+'>Копировать номер</button>')
    +(a.email?'':'<button class="copy-btn" type="button" data-vk-field="vk_pass" onclick="copyVkField(this)"'
    +(a.vk_pass?'':' disabled')+'>Копировать пароль</button>')
    +(a.email?'<button class="copy-btn" type="button" data-copy="'+esc(a.email)+'" onclick="copyText(this)">Копировать email</button>':'')
    +(a.email?'<button class="copy-btn" type="button" onclick="checkAccountEmailCode(this)">Код с почты</button>':'')
    +'<button class="copy-btn danger" type="button" onclick="deletePresetAccount(this)">Удалить анкету</button>'
    +'<span class="err" data-remove-account-status role="status" hidden></span>'
    +'</div></div>';
}

function renderPresetDetail(){
  const d=document.getElementById('presetDetail');
  if(!OPEN_PRESET){d.style.display='none';return;}
  if(!PRESETS[OPEN_PRESET]) PRESETS[OPEN_PRESET]={...presetConfig(OPEN_PRESET)};
  d.style.display='block';
  const accs=accountsForPreset(OPEN_PRESET);

  let html='<fieldset><legend>'+esc(OPEN_PRESET)+'</legend>';
  html+='<div style="display:flex;gap:8px;align-items:end;flex-wrap:wrap">'
    +'<div><label class="l">Докинуть ещё анкет</label><input type="number" id="bulkRegCount" value="1" min="1" max="'+(Math.max(1,VK_POOL_STATS.available)||50)+'" style="max-width:120px"></div>'
    +'<button type="button" class="go" style="margin-top:0;height:38px" onclick="bulkRegisterMore()">Зарегать ещё</button>'
    +'<label style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--quiet);margin-bottom:9px">'
    +'<input type="checkbox" id="bulkRegUseEmail" onchange="toggleBulkRegEmailMode()"> через Email+код вместо VK</label>'
    +'</div>';

  html+='<div style="margin-top:6px"><a href="#" onclick="toggleQuickAdd(event)" style="font-size:11px;color:var(--quiet);text-decoration:none">+ добавить готовый аккаунт по VK-токену (без регистрации)</a>'
    +'<div id="quickAddBox" style="display:none;margin-top:6px">'
    +'<textarea id="quickAddTokens" rows="2" placeholder="Введите VK-токены" style="width:100%;font-size:12px"></textarea>'
    +'<button type="button" class="go" style="margin-top:4px;height:32px;font-size:12px" onclick="quickAddAccounts()">Добавить</button>'
    +'</div></div>';

  const pcfg=PRESETS[OPEN_PRESET]||{};
  const genderVal=FEED_GENDER_OPTIONS.some(([value])=>value===pcfg.gender_filter)
    ?pcfg.gender_filter:DEFAULT_FEED_FILTER.gender;
  const feed=pcfg.feed_filter||DEFAULT_FEED_FILTER;
  html+='<form onsubmit="saveFeedFilter(event)" style="margin-top:14px;display:flex;gap:8px;align-items:end;flex-wrap:wrap">'
    +'<div><label class="l" for="feedDistance">Радиус поиска, км</label><input type="number" id="feedDistance" min="10" max="100" required value="'+esc(feed.distance??DEFAULT_FEED_FILTER.distance)+'" style="max-width:110px"></div>'
    +'<div><label class="l" for="feedMinAge">Возраст от</label><input type="number" id="feedMinAge" min="18" max="80" required value="'+esc(feed.minAges??DEFAULT_FEED_FILTER.minAges)+'" style="max-width:90px"></div>'
    +'<div><label class="l" for="feedMaxAge">Возраст до</label><input type="number" id="feedMaxAge" min="18" max="80" required value="'+esc(feed.maxAges??DEFAULT_FEED_FILTER.maxAges)+'" style="max-width:90px"></div>'
    +'<button type="submit" class="go" style="margin-top:0;height:38px">Сохранить фильтр</button>'
    +'<span class="hint" id="feedFilterStatus" role="status"></span></form>';
  html+='<div style="margin-top:8px;display:flex;gap:8px;align-items:end;flex-wrap:wrap">'
    +'<div><label class="l" for="likeMaxRegAgeDays">Не старше N дней с регистрации (0 = выкл)</label><input type="number" step="1" min="0" id="likeMaxRegAgeDays" value="'+esc(pcfg.like_max_reg_age_days||'0')+'" style="max-width:110px" onchange="saveDelaySetting(\'like_max_reg_age_days\',\'likeMaxRegAgeDays\')"></div>'
    +'<span class="hint">Оценка грубая, по id анкеты — не точная дата.</span>'
    +'</div>';
  html+='<div style="margin-top:14px;display:flex;gap:8px;align-items:end;flex-wrap:wrap">'
    +'<div><label class="l" for="genderFilterSelect">Кого искать</label><select id="genderFilterSelect" style="max-width:190px">'
    +FEED_GENDER_OPTIONS.map(([value,label])=>'<option value="'+value+'"'+(genderVal===value?' selected':'')+'>'+esc(label)+'</option>').join('')
    +'</select></div>'
    +'<button type="button" class="go" style="margin-top:0;height:38px" onclick="applyGenderFilter(this)">Применить ко всем анкетам</button>'
    +'<span class="hint" id="genderFilterStatusLine" role="status"></span>'
    +'</div>';
  html+='<div style="margin-top:14px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<div><label class="l">Пауза лайков, сек (от)</label><input type="number" step="0.1" min="0" id="likeDelayMin" value="'+esc(pcfg.like_delay_min||'0.5')+'" style="max-width:90px" onchange="saveDelaySetting(\'like_delay_min\',\'likeDelayMin\')"></div>'
    +'<div><label class="l">до</label><input type="number" step="0.1" min="0" id="likeDelayMax" value="'+esc(pcfg.like_delay_max||'1.5')+'" style="max-width:90px" onchange="saveDelaySetting(\'like_delay_max\',\'likeDelayMax\')"></div>'
    +'<div><label class="l">Лайков одновременно (1-8)</label><input type="number" step="1" min="1" max="8" id="likeParallel" value="'+esc(pcfg.like_parallel||'1')+'" style="max-width:90px" onchange="saveDelaySetting(\'like_parallel\',\'likeParallel\')"></div>'
    +'<div><label class="l">Менять город, если кончились люди</label><label style="display:flex;gap:6px;align-items:center;height:38px"><input type="checkbox" id="likeAutoCity" '+(String(pcfg.like_auto_city)==='1'?'checked ':'')+'onchange="saveAutoCity()"> после <input type="number" step="1" min="2" max="60" id="likeAutoCityAfter" value="'+esc(pcfg.like_auto_city_after||'5')+'" style="max-width:70px" onchange="saveAutoCity()"> пустых проверок</label></div>'
    +'</div>';
  html+='<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<div><label class="l">Лайкать даже тех, кому уже писали</label><label style="display:flex;gap:6px;align-items:center;height:38px"><input type="checkbox" id="likeIgnoreMessaged" '
    +((Number(pcfg.like_ignore_messaged_until)||0) > Date.now()/1000 ? 'checked ' : '')
    +'onchange="toggleIgnoreMessaged()"> на <input type="number" step="1" min="1" max="180" id="likeIgnoreMessagedMinutes" value="30" style="max-width:70px" onchange="toggleIgnoreMessaged()"> мин</label></div>'
    +'<span class="hint" id="likeIgnoreMessagedStatus"></span>'
    +'</div>';
  html+='<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<button type="button" class="go alt" id="likeBtn" onclick="startPresetLike()" style="margin-top:0">Лайкать</button>'
    +'<button type="button" class="go danger" id="stopLikeBtn" onclick="stopPresetLike()" style="margin-top:0;display:none">Стоп</button>'
    +'<span class="hint" id="likeStatusLine"></span>'
    +'</div>';
  html+='<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<button type="button" class="go alt" id="like_incomingBtn" onclick="startPresetLikeIncoming()" style="margin-top:0">Лайкнуть всех, кто лайкнул</button>'
    +'<button type="button" class="go danger" id="stopLike_incomingBtn" onclick="stopPresetLikeIncoming()" style="margin-top:0;display:none">Стоп</button>'
    +'<span class="hint" id="like_incomingStatusLine"></span>'
    +'</div>';

  html+='<div style="margin-top:16px"><label class="l" for="broadcastMessages">Сообщения для рассылки (по одному на строку — при мэтче без нашего ответа уйдёт случайное)</label>'
    +'<textarea id="broadcastMessages" aria-describedby="broadcastMessageHint" rows="4" style="width:100%" onchange="saveBroadcastMessages()">'+esc(pcfg.messages||'')+'</textarea>'
    +'<div id="broadcastMessageHint" class="hint">Вставь <code>{name}</code>, чтобы подставить имя собеседника.</div></div>';
  html+='<div style="margin-top:10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<div><label class="l">Пауза рассылки, сек (от)</label><input type="number" step="0.1" min="0" id="msgDelayMin" value="'+esc(pcfg.msg_delay_min||'0.5')+'" style="max-width:90px" onchange="saveDelaySetting(\'msg_delay_min\',\'msgDelayMin\')"></div>'
    +'<div><label class="l">до</label><input type="number" step="0.1" min="0" id="msgDelayMax" value="'+esc(pcfg.msg_delay_max||'1.5')+'" style="max-width:90px" onchange="saveDelaySetting(\'msg_delay_max\',\'msgDelayMax\')"></div>'
    +'</div>';
  html+='<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">'
    +'<button type="button" class="go alt" id="broadcastBtn" onclick="startPresetBroadcast()" style="margin-top:0">Рассылка</button>'
    +'<button type="button" class="go danger" id="stopBroadcastBtn" onclick="stopPresetBroadcast()" style="margin-top:0;display:none">Стоп</button>'
    +'<button type="button" class="copy-btn" onclick="previewPresetBroadcast(this)"'
    +(accs.length?'':' disabled')+'>Сколько напишу сейчас</button>'
    +'<button type="button" class="copy-btn" onclick="refreshPresetProxies(this)"'
    +(accs.length?'':' disabled')+'>Обновить прокси</button>'
    +'<span class="hint" id="broadcastStatusLine"></span>'
    +'</div>';

  html+='<h4 style="margin-top:16px">Анкеты этого пресета ('+accs.length+')</h4>';
  html+='<div class="preset-account-toolbar">'
    +'<div class="account-summary" aria-label="Статистика пресета">'
    +'<span>Всего лайков <strong data-preset-total="likes_done">0</strong></span>'
    +'<span>Всего пропусков <strong data-preset-total="skips_done">0</strong></span>'
    +'<span>Отправлено сообщений <strong data-preset-total="messages_sent">0</strong></span></div>'
    +'<button type="button" class="copy-btn danger" onclick="removeBlockedPresetAccounts(this)"'
    +(accs.length?'':' disabled')+'>Удалить заблокированные</button>'
    +'<span id="removeBlockedStatus" class="hint" role="status"></span>'
    +'<button type="button" class="copy-btn" onclick="checkPresetVerification(this)"'
    +(accs.length?'':' disabled')+'>Проверить верификацию</button>'
    +'<span id="checkVerificationStatus" class="hint" role="status"></span>'
    +'<button type="button" class="copy-btn" onclick="checkPresetStatus(this)"'
    +(accs.length?'':' disabled')+'>Проверить статус у всех</button>'
    +'<span id="checkPresetStatusLine" class="hint" role="status"></span>'
    +'<button type="button" class="copy-btn" onclick="fixPresetLocations(this)"'
    +(accs.length?'':' disabled')+'>Исправить геопозицию у всех</button>'
    +'<span id="fixLocationsStatusLine" class="hint" role="status"></span></div>';
  html+='<div class="account-summary" aria-label="Статистика за запуск">'
    +'<span>За запуск</span>'
    +'<span>Лайки <strong data-preset-run-job="like" data-preset-run-total="liked">0</strong></span>'
    +'<span>Пропуски <strong data-preset-run-job="like" data-preset-run-total="unique_skipped">0</strong></span>'
    +'<span>Сообщения <strong data-preset-run-job="broadcast" data-preset-run-total="sent">0</strong></span></div>';
  if(!accs.length){
    html+='<p class="hint">Пока ни одной анкеты. Нажми «Зарегать ещё» выше.</p>';
  }
  html+='<div id="presetAccountList">';
  accs.forEach(([label,account],index)=>{html+=renderPresetAccountCard(label,account,accs.length-index);});

  html+='</div></fieldset>';
  d.innerHTML=html;
  renderLiveAccountStats();
  refreshAccountStats();
  watchPresetJobs();
  updateIgnoreMessagedStatus();
}

function saveBroadcastMessages(){
  if(!OPEN_PRESET)return;
  if(!PRESETS[OPEN_PRESET]) PRESETS[OPEN_PRESET]={};
  PRESETS[OPEN_PRESET].messages=document.getElementById('broadcastMessages').value;
  return savePresets();
}

function saveAutoCity(){
  if(!OPEN_PRESET)return;
  if(!PRESETS[OPEN_PRESET]) PRESETS[OPEN_PRESET]={};
  PRESETS[OPEN_PRESET].like_auto_city=document.getElementById('likeAutoCity').checked?'1':'0';
  PRESETS[OPEN_PRESET].like_auto_city_after=document.getElementById('likeAutoCityAfter').value||'5';
  savePresets();
}

function saveDelaySetting(key,inputId){
  if(!OPEN_PRESET)return;
  if(!PRESETS[OPEN_PRESET]) PRESETS[OPEN_PRESET]={};
  PRESETS[OPEN_PRESET][key]=document.getElementById(inputId).value;
  savePresets();
}

function toggleIgnoreMessaged(){
  if(!OPEN_PRESET)return;
  if(!PRESETS[OPEN_PRESET]) PRESETS[OPEN_PRESET]={};
  const checkbox=document.getElementById('likeIgnoreMessaged');
  const minutesInput=document.getElementById('likeIgnoreMessagedMinutes');
  let minutes=minutesInput.valueAsNumber;
  if(!Number.isFinite(minutes)||minutes<1) minutes=30;
  if(minutes>180) minutes=180;
  minutesInput.value=minutes;
  PRESETS[OPEN_PRESET].like_ignore_messaged_until=checkbox.checked?(Date.now()/1000+minutes*60):0;
  savePresets();
  updateIgnoreMessagedStatus();
}

function updateIgnoreMessagedStatus(){
  const status=document.getElementById('likeIgnoreMessagedStatus');
  const checkbox=document.getElementById('likeIgnoreMessaged');
  if(!status||!checkbox||!OPEN_PRESET) return;
  const until=Number((PRESETS[OPEN_PRESET]||{}).like_ignore_messaged_until)||0;
  const remaining=Math.max(0,Math.round(until-Date.now()/1000));
  if(remaining<=0){
    checkbox.checked=false;
    status.textContent='';
    return;
  }
  checkbox.checked=true;
  const minutes=String(Math.floor(remaining/60)).padStart(2,'0');
  const seconds=String(remaining%60).padStart(2,'0');
  status.textContent='включено, выключится через '+minutes+':'+seconds;
}
setInterval(updateIgnoreMessagedStatus,1000);

async function saveFeedFilter(event){
  event.preventDefault();
  const config = PRESETS[OPEN_PRESET];
  const status = document.getElementById('feedFilterStatus');
  const button = event.submitter;
  const feed = {
    distance:document.getElementById('feedDistance').valueAsNumber,
    minAges:document.getElementById('feedMinAge').valueAsNumber,
    maxAges:document.getElementById('feedMaxAge').valueAsNumber
  };
  if(feed.minAges>feed.maxAges){
    status.textContent='Возраст «от» должен быть не больше возраста «до».';
    return;
  }
  const previous = config.feed_filter;
  config.feed_filter = feed;
  button.disabled = true;
  try {
    await savePresets();
    status.textContent='Сохранено. Применится при запуске ленты или регистрации.';
  } catch(error) {
    if(previous === undefined) delete config.feed_filter;
    else config.feed_filter = previous;
    status.textContent=error.message;
  } finally {
    button.disabled = false;
  }
}

async function applyGenderFilter(button){
  const preset=OPEN_PRESET;
  if(!preset)return;
  const select=document.getElementById('genderFilterSelect');
  const gender=select.value;
  const config=PRESETS[preset];
  const previous=config.gender_filter;
  const status=document.getElementById('genderFilterStatusLine');
  config.gender_filter=gender;
  button.disabled=true;
  select.disabled=true;
  status.textContent='Сохраняю…';
  let saved=false;
  try {
    await savePresets();
    saved=true;
    status.textContent='Применяю…';
    const response=await fetch('/api/preset-set-gender',{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({preset,gender})
    });
    const data=await response.json();
    if(!response.ok||!data.ok)throw new Error(data.error||'Не удалось обновить анкеты.');
    status.textContent='Сохранено. Анкет обновлено '+data.ok_count+'.'
      +(data.fail_count?' Ошибок '+data.fail_count+'.':'');
  } catch(error) {
    if(!saved){
      if(previous === undefined) delete config.gender_filter;
      else config.gender_filter=previous;
    }
    status.textContent=saved?'Пресет сохранён. '+error.message:error.message;
  } finally {
    button.disabled=false;
    select.disabled=false;
  }
}

function toggleBulkRegEmailMode(){
  const box=document.getElementById('bulkRegUseEmail');
  const input=document.getElementById('bulkRegCount');
  if(!box||!input) return;
  input.max=box.checked?500:(Math.max(1,VK_POOL_STATS.available)||50);
}

function bulkRegisterMore(){
  if(!OPEN_PRESET){alert('Сначала открой пресет');return;}
  const input=document.getElementById('bulkRegCount');
  const count=parseInt(input.value)||0;
  if(count<=0){alert('Укажи количество анкет для регистрации');return;}
  const useEmail=!!(document.getElementById('bulkRegUseEmail')||{}).checked;
  runBulkRegister(OPEN_PRESET,count,useEmail);
}

function toggleQuickAdd(ev){
  ev.preventDefault();
  const box=document.getElementById('quickAddBox');
  if(box) box.style.display=(box.style.display==='none')?'block':'none';
}

function quickAddAccounts(){
  if(accountImportPending){logMsg('Добавление аккаунтов уже выполняется.');return;}
  if(!OPEN_PRESET){alert('Сначала открой пресет');return;}
  const raw=document.getElementById('quickAddTokens').value;
  const tokens=raw.split('\n').map(s=>s.trim()).filter(s=>s);
  if(!tokens.length){alert('Вставь хотя бы один VK-токен');return;}
  accountImportPending=true;
  logMsg('--- '+OPEN_PRESET+': добавляю '+tokens.length+' готовый(х) аккаунт(ов) по VK-токену, без регистрации ---');
  fetch('/api/accounts/quick-add',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({preset:OPEN_PRESET,tokens:tokens})})
  .then(r=>r.json()).then(d=>{
    if(!d.ok){logMsg('Ошибка: '+(d.error||'unknown'));return;}
    if(d.running){logMsg('Предыдущий запуск ещё выполняется.');return;}
    logMsg('Добавлено '+d.added+' из '+d.requested+':');
    (d.results||[]).forEach(r=>{
      if(r.existing){logSavedAccount(r);return;}
      if(r.ok) logMsg('  ✅ '+r.label+' — '+(r.name||'без имени')+' (id='+r.user_id+')');
      else logMsg('  ❌ '+(r.token||'')+' — '+(r.error||'ошибка'));
    });
    document.getElementById('quickAddTokens').value='';
    void loadAccountsCache(renderPresets).catch(error=>logMsg(error.message));
  }).catch(e=>logMsg('Ошибка запроса: '+e))
    .finally(()=>{accountImportPending=false;});
}

function logMsg(msg, kind){
  appendPresetLog([msg], kind);
}

function clearPresetLog(){
  const el = document.getElementById('presetLog');
  const timings = document.getElementById('presetTimingLog');
  if (el) el.innerHTML = '';
  if (timings) timings.innerHTML = '';
}

function presetLogLevel(message){
  if (message.startsWith('Лимит Twinby')) return 'limit';
  if (/^Стоп:|ошибк|сбой|заблокирован|Conflict|Timeout|ProtocolError|ProxyError|ConnectError|ReadError|HTTP [45]\d{2}/iu.test(message)) {
    return 'error';
  }
  if (/^(Лайкинг возобновлён|Отправлено сообщений)/u.test(message)) return 'success';
  return 'info';
}

function appendPresetLog(lines, kind){
  if (!lines.length) return;
  const el = document.getElementById('presetLog');
  const timings = document.getElementById('presetTimingLog');
  const atBottom = el.scrollHeight - el.clientHeight - el.scrollTop <= 1;
  const entries = document.createDocumentFragment();
  const timingEntries = document.createDocumentFragment();
  for (const line of lines) {
    const row = document.createElement('div');
    row.className = 'preset-log-row';
    if (kind) {
      row.dataset.kind = kind;
      const label = document.createElement('strong');
      label.className = 'preset-log-kind';
      label.textContent = kind === 'broadcast' ? 'Рассылка' : 'Лайки';
      row.append(label);
    }
    const content = document.createElement('span');
    const accountMatch = kind && /^\[.*?, анкета (№\d+)\] ([\s\S]*)$/u.exec(line);
    const message = accountMatch ? accountMatch[2] : line;
    if (accountMatch) {
      const account = document.createElement('strong');
      account.className = 'preset-log-account';
      account.textContent = accountMatch[1];
      content.append(account);
    }
    content.append(message);
    row.append(content);
    if (line.startsWith('preset-timing ')) {
      timingEntries.append(row);
    } else {
      row.dataset.level = presetLogLevel(message);
      entries.append(row);
    }
  }
  if (timingEntries.childElementCount) {
    document.getElementById('presetDiagnostics').hidden = false;
    timings.append(timingEntries);
  }
  el.append(entries);
  if (atBottom) el.scrollTop = el.scrollHeight;
}

const presetJobLabels = {like: 'лайкает...', broadcast: 'рассылка работает...', like_incoming: 'лайкает входящие...'};
const likeAccountStates = {
  polling:'проверяет ленту', liking:'лайкает', waiting_feed:'ждёт новых кандидатов',
  waiting_limit:'лимит Twinby', retrying:'повтор после ошибки', stopped:'остановлено'
};
const presetJobStates = new Map();
let presetJobMonitor = null;

function updateLikeCountdowns(){
  if (!presetJobMonitor || presetJobMonitor.preset !== OPEN_PRESET) return;
  const state = presetJobMonitor.jobs.like;
  const now = Date.now() + (state.serverClockOffset || 0);
  for (const timer of document.querySelectorAll('#presetDetail [data-like-countdown][data-deadline]')) {
    const seconds = Math.max(0, Math.ceil((Number(timer.dataset.deadline) - now) / 1000));
    if (!seconds) {
      timer.textContent = 'Проверяем ленту…';
      continue;
    }
    const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
    const remainder = String(seconds % 60).padStart(2, '0');
    timer.textContent = 'До повтора ' + minutes + ':' + remainder;
  }
}

setInterval(updateLikeCountdowns, 1000);

function watchPresetJobs(){
  if (presetJobMonitor?.preset !== OPEN_PRESET) {
    if (!presetJobStates.has(OPEN_PRESET)) {
      presetJobStates.set(OPEN_PRESET, {
        like: {id:'', cursor:0, running:false},
        broadcast: {id:'', cursor:0, running:false},
        like_incoming: {id:'', cursor:0, running:false}
      });
    }
    presetJobMonitor = {preset:OPEN_PRESET, jobs:presetJobStates.get(OPEN_PRESET)};
    for (const kind of Object.keys(presetJobLabels)) pollPresetJob(presetJobMonitor, kind);
  }
  for (const kind of Object.keys(presetJobLabels)) renderPresetJob(kind, presetJobMonitor.jobs[kind]);
}

function renderPresetJob(kind, state){
  const stopId = 'stop' + kind[0].toUpperCase() + kind.slice(1) + 'Btn';
  const line = document.getElementById(kind + 'StatusLine');
  if (!line) return;
  let status = state.running ? presetJobLabels[kind] : 'остановлено';
  const accounts = Object.values(state.accounts || {});
  for (const output of document.querySelectorAll('#presetDetail [data-preset-run-job="' + kind + '"]')) {
    const key = output.dataset.presetRunTotal;
    const total = accounts.reduce((sum, account) => sum + (account[key] || 0), 0);
    output.textContent = presetCountFormat.format(total);
  }
  if (kind === 'broadcast') {
    if (state.running && accounts.length) {
      const active = accounts.filter(account => account.state !== 'stopped');
      const retrying = active.filter(account => account.state === 'retrying');
      const lastPoll = accounts.map(account => account.last_poll_at).filter(Boolean).sort().pop();
      status = 'работают ' + (active.length - retrying.length) + ' из ' + accounts.length;
      if (retrying.length) status += ' · ждут повтора: ' + retrying.length;
      if (active.length < accounts.length) status += ' · остановлено ' + (accounts.length - active.length);
      if (lastPoll) status += ' · последний опрос: ' + new Date(lastPoll).toLocaleTimeString();
    } else if (!state.running && accounts.length === 1 && accounts[0].stopped_reason) {
      status += ' · ' + accounts[0].stopped_reason;
    }
    if (state.unavailable) status = 'статус рассылки недоступен';
    for (const indicator of document.querySelectorAll('[data-broadcast-progress]')) {
      const label = indicator.closest('[data-account-label]').dataset.accountLabel;
      const account = presetGroup(ACCOUNTS_CACHE[label]?.preset) === OPEN_PRESET ? state.accounts?.[label] : null;
      indicator.hidden = !Number.isSafeInteger(account?.sent);
      if (indicator.hidden) continue;
      const reason = account.stopped_reason || account.last_error || '';
      indicator.textContent = 'Сообщений за запуск ' + presetCountFormat.format(account.sent)
        + (account.state === 'stopped' && reason ? ' · ' + reason : '');
      indicator.title = reason;
    }
  } else {
    if (state.running && accounts.some(account => account.state)) {
      const working = accounts.filter(account => account.state === 'polling' || account.state === 'liking').length;
      const waiting = accounts.filter(account => account.state === 'waiting_feed' || account.state === 'retrying').length;
      const limited = accounts.filter(account => account.state === 'waiting_limit').length;
      const stopped = accounts.filter(account => account.state === 'stopped').length;
      status = 'работают ' + working + ' из ' + accounts.length;
      if (waiting) status += ' · ждут проверки ' + waiting;
      if (limited) status += ' · на лимите ' + limited;
      if (stopped) status += ' · остановлено ' + stopped;
    }
    if (state.unavailable) status = 'статус лайков недоступен';
    if (kind === 'like') {
      for (const indicator of document.querySelectorAll('[data-like-progress]')) {
        const label = indicator.closest('[data-account-label]').dataset.accountLabel;
        const account = presetGroup(ACCOUNTS_CACHE[label]?.preset) === OPEN_PRESET ? state.accounts?.[label] : null;
        const activity = account?.state === 'stopped' && account.stopped_reason
          ? account.stopped_reason : likeAccountStates[account?.state];
        const timer = indicator.querySelector('[data-like-countdown]');
        const deadline = account?.state === 'waiting_limit' ? Date.parse(account.next_check_at) : NaN;
        timer.hidden = !Number.isFinite(deadline);
        if (timer.hidden) {
          delete timer.dataset.deadline;
        } else {
          timer.dataset.deadline = String(deadline);
        }
        indicator.hidden = !activity;
        if (!activity) continue;
        indicator.dataset.state = account.state;
        indicator.querySelector('[data-like-status]').textContent = 'Лайков за запуск '
          + presetCountFormat.format(account.liked || 0) + ' · ' + activity;
        indicator.title = account.stopped_reason || account.reason || '';
      }
      updateLikeCountdowns();
    }
  }
  line.textContent = status;
  document.getElementById(kind + 'Btn').style.display = state.running ? 'none' : '';
  document.getElementById(stopId).style.display = state.running ? '' : 'none';
}

async function pollPresetJob(monitor, kind){
  if (monitor !== presetJobMonitor || monitor.preset !== OPEN_PRESET) return;
  const state = monitor.jobs[kind];
  let delay = 1000;
  try {
    const query = new URLSearchParams({preset:monitor.preset, job_id:state.id, after:state.cursor});
    const response = await fetch('/api/preset-' + kind + '/status?' + query, {
      cache:'no-store', signal:AbortSignal.timeout?.(10000)
    });
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (monitor !== presetJobMonitor || monitor.preset !== OPEN_PRESET) return;
    state.id = data.job_id;
    state.cursor = data.next_cursor;
    state.running = data.running || (kind === 'like' && data.has_more);
    state.accounts = data.accounts;
    if (Number.isFinite(data.server_now_ms)) state.serverClockOffset = data.server_now_ms - Date.now();
    state.unavailable = false;
    appendPresetLog(data.log, kind);
    renderPresetJob(kind, state);
    if (data.has_more) delay = 0;
  } catch {
    if (monitor === presetJobMonitor && monitor.preset === OPEN_PRESET) {
      state.unavailable = true;
      renderPresetJob(kind, state);
    }
  } finally {
    if (monitor === presetJobMonitor && monitor.preset === OPEN_PRESET) {
      setTimeout(() => pollPresetJob(monitor, kind), delay);
    }
  }
}

function startPresetLike(){ requestPresetJob('like', 'start'); }
function stopPresetLike(){ requestPresetJob('like', 'stop'); }
function startPresetLikeIncoming(){ requestPresetJob('like_incoming', 'start'); }
function stopPresetLikeIncoming(){ requestPresetJob('like_incoming', 'stop'); }
function startPresetBroadcast(){ requestPresetJob('broadcast', 'start'); }
function stopPresetBroadcast(){ requestPresetJob('broadcast', 'stop'); }

async function refreshPresetProxies(button){
  const preset = OPEN_PRESET;
  if (!preset) return;
  button.disabled = true;
  button.textContent = 'Обновляю…';
  try {
    const response = await fetch('/api/presets/refresh-proxies', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Не удалось обновить прокси.');
    logMsg('[' + preset + '] Прокси обновлены у ' + data.updated + ' из ' + data.total + ' анкет.');
  } catch (error) {
    logMsg('[' + preset + '] ' + error.message);
  } finally {
    button.disabled = false;
    button.textContent = 'Обновить прокси';
  }
}

async function requestPresetJob(kind, action){
  const preset = OPEN_PRESET;
  if (!preset) return;
  const button = document.activeElement;
  if (button?.tagName === 'BUTTON') button.disabled = true;
  try {
    if (action === 'start') {
      if (kind === 'broadcast') await saveBroadcastMessages();
      else await savePresets();
    }
    const response = await fetch('/api/preset-' + kind + '/' + action, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({preset})
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Ошибка запроса');
    if (action === 'start' && OPEN_PRESET === preset) {
      const state = presetJobMonitor.jobs[kind];
      state.running = true;
      state.accounts = {};
      state.unavailable = false;
      renderPresetJob(kind, state);
    }
  } catch (error) {
    logMsg(error.message, kind);
  } finally {
    if (button?.tagName === 'BUTTON') button.disabled = false;
  }
}

document.addEventListener('DOMContentLoaded',()=>{loadPresets();loadVkPoolStats();checkActiveBulkJob();});
</script>
"""

PAGE_STATS = """
<fieldset>
  <legend>Бан по способу регистрации (почта / VK)</legend>
  <p class="hint">Сколько анкет каждого способа заблокировал Twinby — чтобы понять, банит ли он
    ВСЕ email-анкеты или только некоторые сервисы/домены. «VK» — контрольная группа.
    Статус берётся из сохранённых данных анкеты: чтобы цифры были свежими, нажми
    «Проверить статус у всех» в пресете. Мало анкет (меньше 3) — выводов делать рано.</p>
  {% if email_stats %}
  <table class="stat-table" style="width:100%;border-collapse:collapse;margin-bottom:14px">
    <tr style="text-align:left;opacity:.7"><th>Способ</th><th>Всего</th><th>Заблокировано</th><th>Живых</th><th>% бана</th><th>Верифицировано</th></tr>
    {% for r in email_stats %}
    <tr style="border-top:1px solid rgba(255,255,255,.08)">
      <td>{{ r.label }}</td><td>{{ r.total }}</td><td>{{ r.blocked }}</td><td>{{ r.alive }}</td>
      <td style="color:{{ '#ff8a8a' if r.pct >= 50 else ('#e8c36a' if r.pct > 0 else '#8fd19e') }}"><b>{{ r.pct }}%</b>{% if r.total < 3 %} <span style="opacity:.6">(мало данных)</span>{% endif %}</td>
      <td>{{ r.verified }}</td>
    </tr>
    {% endfor %}
  </table>
  {% if domain_stats %}
  <p class="hint"><b>По домену почты</b> (только анкеты с email):</p>
  <table class="stat-table" style="width:100%;border-collapse:collapse">
    <tr style="text-align:left;opacity:.7"><th>Домен</th><th>Всего</th><th>Заблокировано</th><th>% бана</th></tr>
    {% for r in domain_stats %}
    <tr style="border-top:1px solid rgba(255,255,255,.08)">
      <td>{{ r.label }}</td><td>{{ r.total }}</td><td>{{ r.blocked }}</td>
      <td style="color:{{ '#ff8a8a' if r.pct >= 50 else ('#e8c36a' if r.pct > 0 else '#8fd19e') }}"><b>{{ r.pct }}%</b></td>
    </tr>
    {% endfor %}
  </table>
  {% endif %}
  {% else %}<p class="hint">Пока нет анкет.</p>{% endif %}
</fieldset>

<fieldset>
  <legend>Статистика по дням</legend>
  <p class="hint">Копится сама по себе из уже идущих процессов (лайкинг/рассылка/регистрация) —
    ничего отдельно запускать не нужно. «Время на лайкинге/рассылке» — сколько реально шёл
    соответствующий процесс у этого пресета за день (таймер, который просто тикает в фоне,
    без отдельного индикатора).</p>
  {% if not days %}<p class="hint">Пока пусто — появится после первого запуска лайкинга, рассылки
    или регистрации анкет.</p>{% endif %}
  {% for day in days %}
    <h3 style="margin:18px 0 8px">{{ day.date }}</h3>
    {% for p in day.presets %}
    <fieldset style="margin-bottom:10px">
      <legend>{{ p.name }}</legend>
      <p class="hint">
        Лайков: <b>{{ p.likes }}</b> &nbsp;·&nbsp; Скипов: <b>{{ p.skips }}</b> &nbsp;·&nbsp;
        Сообщений отправлено: <b>{{ p.messages_sent }}</b> &nbsp;·&nbsp;
        Анкет зарегано: <b>{{ p.registered }}</b><br>
        Время на лайкинге: <b>{{ p.like_active }}</b> &nbsp;·&nbsp;
        Время на рассылке: <b>{{ p.broadcast_active }}</b>
      </p>
    </fieldset>
    {% endfor %}
  {% endfor %}
</fieldset>
"""


def _format_hms(seconds) -> str:
    try:
        total = int(seconds or 0)
    except (TypeError, ValueError):
        total = 0
    h, rem = divmod(max(total, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def _registration_method_stats() -> tuple[list[dict], list[dict]]:
    """(по способу регистрации, по домену почты): всего / заблокировано (бан Twinby или
    пометка dead) / живых / верифицировано. Способ — email_provider анкеты (EMAIL_PROVIDER_LABELS),
    "VK" — анкеты без email (контрольная группа), старые email-анкеты без записанного провайдера
    попадают в "Email (провайдер не записан)"."""
    with ACCOUNTS_LOCK:
        items = [a.copy() for a in ACCOUNTS.values()]
    by_method: dict[str, dict] = {}
    by_domain: dict[str, dict] = {}

    def bump(table: dict, key: str, account: dict) -> None:
        row = table.setdefault(key, {"label": key, "total": 0, "blocked": 0, "verified": 0})
        row["total"] += 1
        if _account_is_blocked(account) or account.get("dead"):
            row["blocked"] += 1
        if account.get("verified"):
            row["verified"] += 1

    for account in items:
        email = (account.get("email") or "").strip().lower()
        provider = account.get("email_provider") or ""
        if email:
            method = EMAIL_PROVIDER_LABELS.get(provider, provider) if provider else "Email (провайдер не записан)"
            bump(by_domain, email.rsplit("@", 1)[-1], account)
        else:
            method = "VK"
        bump(by_method, method, account)

    def finish(table: dict) -> list[dict]:
        rows = []
        for row in table.values():
            row["alive"] = row["total"] - row["blocked"]
            row["pct"] = round(100 * row["blocked"] / row["total"]) if row["total"] else 0
            rows.append(row)
        rows.sort(key=lambda r: (-r["total"], r["label"].casefold()))
        return rows

    return finish(by_method), finish(by_domain)


@app.route("/stats")
def stats_page():
    """Дневная статистика по пресетам: лайки/скипы/сообщения/регистрации + время,
    в течение которого у пресета реально шёл лайкинг/рассылка (см. _bump_daily_stat/_run_job)."""
    raw = _load_daily_stats()

    def _day_sort_key(day_str):
        try:
            return datetime.strptime(day_str, "%d.%m.%Y")
        except ValueError:
            return datetime.min

    days = []
    for day_key in sorted(raw.keys(), key=_day_sort_key, reverse=True):
        presets = raw.get(day_key)
        if not isinstance(presets, dict):
            continue
        rows = []
        for preset_name in sorted(presets.keys(), key=str.casefold):
            s = presets[preset_name]
            if not isinstance(s, dict):
                continue
            rows.append({
                "name": preset_name,
                "likes": int(s.get("likes") or 0),
                "skips": int(s.get("skips") or 0),
                "messages_sent": int(s.get("messages_sent") or 0),
                "registered": int(s.get("registered") or 0),
                "like_active": _format_hms(s.get("like_active_sec")),
                "broadcast_active": _format_hms(s.get("broadcast_active_sec")),
            })
        days.append({"date": day_key, "presets": rows})
    email_stats, domain_stats = _registration_method_stats()
    return _render(PAGE_STATS, "stats", None, days=days, email_stats=email_stats, domain_stats=domain_stats)


def _telegram_stats_report() -> str:
    """Текстовая версия /stats за сегодня — для команды /stats бота и вечернего авто-отчёта."""
    raw = _load_daily_stats()
    presets = raw.get(_today_key())
    if not isinstance(presets, dict) or not presets:
        return f"{_today_key()}: пока нет активности."
    lines = [f"Отчёт за {_today_key()}:"]
    for preset_name in sorted(presets.keys(), key=str.casefold):
        s = presets[preset_name]
        if not isinstance(s, dict):
            continue
        lines.append(
            f"• {preset_name}: лайков {int(s.get('likes') or 0)}, "
            f"скипов {int(s.get('skips') or 0)}, "
            f"сообщений {int(s.get('messages_sent') or 0)}, "
            f"зарегано {int(s.get('registered') or 0)} "
            f"(лайкинг {_format_hms(s.get('like_active_sec'))}, "
            f"рассылка {_format_hms(s.get('broadcast_active_sec'))})"
        )
    return "\n".join(lines)


def _telegram_status_report() -> str:
    """Текст для команды /status бота — что происходит прямо сейчас.
    Общее число анкет по ACCOUNTS не показываем: туда попадают и те, что уже
    отвязаны от пресета (например, после удаления заблокированной анкеты из
    пресета она остаётся в ACCOUNTS как "без пресета") — по пресетам честнее."""
    by_preset: dict[str, dict] = {}
    for acc in ACCOUNTS.values():
        preset = (acc.get("preset") or "").strip() or "без пресета"
        bucket = by_preset.setdefault(preset, {"total": 0, "verified": 0, "dead": 0})
        bucket["total"] += 1
        if acc.get("verified"):
            bucket["verified"] += 1
        if acc.get("dead"):
            bucket["dead"] += 1
    for preset_name in _load_presets().keys():
        by_preset.setdefault(preset_name, {"total": 0, "verified": 0, "dead": 0})

    lines = ["Пресеты:"]
    for name in sorted(by_preset.keys(), key=str.casefold):
        b = by_preset[name]
        dead_note = f", мёртвых {b['dead']}" if b["dead"] else ""
        lines.append(f"• {name}: {b['total']} анкет (верифицировано {b['verified']}{dead_note})")
    lines.append(f"VK-пул: {_vk_pool_stats()['available']} свободно из {_vk_pool_stats()['total']}")
    lines.append(f"Прокси-пул: {_proxy_pool_stats()['total']} шт.")

    running = []
    for jobs, kind in ((LIKE_JOBS, "лайкинг"), (BROADCAST_JOBS, "рассылка"), (LIKE_INCOMING_JOBS, "входящие лайки")):
        for preset, job in jobs.items():
            if job.get("running"):
                running.append(f"{preset} ({kind})")
    lines.append("Сейчас работает: " + (", ".join(running) if running else "ничего"))
    return "\n".join(lines)


PRESET_SKIP_FILE = DATA_DIR / "preset_skip.json"
_PRESET_SKIP_LOCK = threading.RLock()
IDEAL_SLEEP_HOURS = 7.5


def _load_preset_skip() -> set[str]:
    """Пресеты, которые сегодня попросили не трогать (команда /skip в боте) —
    список сам обнуляется с приходом нового дня, так что включать руками обратно не надо."""
    with _PRESET_SKIP_LOCK:
        try:
            data = json.loads(PRESET_SKIP_FILE.read_text(encoding="utf-8")) if PRESET_SKIP_FILE.exists() else {}
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or data.get("date") != _today_key():
            return set()
        return set(data.get("skipped") or [])


def _save_preset_skip(names: set[str]) -> None:
    with _PRESET_SKIP_LOCK:
        _write_json(PRESET_SKIP_FILE, {"date": _today_key(), "skipped": sorted(names)})


def _toggle_preset_skip(name: str) -> bool:
    """Переключает «не лить сегодня» для пресета. Возвращает True, если теперь пропущен."""
    with _PRESET_SKIP_LOCK:
        names = _load_preset_skip()
        if name in names:
            names.discard(name)
            now_skipped = False
        else:
            names.add(name)
            now_skipped = True
        _save_preset_skip(names)
    return now_skipped


def _preset_traffic_totals() -> dict[str, dict]:
    """Суммарный трафик (лайки+сообщения) и дата последнего раза, когда пресету
    реально что-то лили — по всей истории daily_stats.json, а не только за сегодня.
    Это и есть «у одного 800 отписей, у другого 300» для сортировки плана."""
    raw = _load_daily_stats()
    totals: dict[str, dict] = {}
    for day_key, presets in raw.items():
        if not isinstance(presets, dict):
            continue
        try:
            day_dt = datetime.strptime(day_key, "%d.%m.%Y")
        except ValueError:
            day_dt = None
        for preset_name, s in presets.items():
            if not isinstance(s, dict):
                continue
            amount = int(s.get("likes") or 0) + int(s.get("messages_sent") or 0)
            had_activity = amount > 0 or int(s.get("registered") or 0) > 0
            bucket = totals.setdefault(preset_name, {"total": 0, "last_day": None, "_last_dt": None})
            bucket["total"] += amount
            if had_activity and day_dt and (bucket["_last_dt"] is None or day_dt > bucket["_last_dt"]):
                bucket["_last_dt"] = day_dt
                bucket["last_day"] = day_key
    return totals


def _preset_done_today(name: str) -> bool:
    raw = _load_daily_stats()
    s = (raw.get(_today_key()) or {}).get(name)
    if not isinstance(s, dict):
        return False
    return any(int(s.get(field) or 0) > 0 for field in ("likes", "messages_sent", "registered"))


# Сколько в среднем занимает полный цикл одного мембера (твоя оценка:
# ~40 мин регистрация + ~20-25 мин лайкинг + ~5-10 мин рассылка). Используется
# только чтобы прикинуть график по часам — поправь, если считаешь иначе.
CYCLE_MINUTES = 75


def _priority_order(names: list[str]) -> list[str]:
    """Сортирует пресеты по возрастанию накопленного трафика за всю историю —
    кому лили меньше всего (или вообще ни разу — total=0), тот первый."""
    totals = _preset_traffic_totals()
    return sorted(names, key=lambda n: totals.get(n, {}).get("total", 0))


def _pending_queue(exclude: str | None = None) -> list[str]:
    """Кому сегодня ещё нужно лить: не пропущен (/skip), ещё не сделан сегодня,
    и не тот, кому трафик только что поставили (exclude)."""
    skipped = _load_preset_skip()
    pending = [n for n in _load_presets().keys()
               if n != exclude and n not in skipped and not _preset_done_today(n)]
    return _priority_order(pending)


def _format_schedule(queue: list[str], start: datetime, current: str | None = None) -> str:
    """График по часам начиная с `start`: если `current` задан — он идёт первым
    как уже идущий сейчас, остальные — по CYCLE_MINUTES друг за другом."""
    if not queue and not current:
        return "На сегодня больше никого нет."
    lines = []
    t = start
    if current:
        lines.append(f"сейчас — {current} (идёт, ~{CYCLE_MINUTES} мин)")
        t = start + timedelta(minutes=CYCLE_MINUTES)
    for name in queue:
        lines.append(f"{t.strftime('%H:%M')} — {name} (~{CYCLE_MINUTES} мин)")
        t += timedelta(minutes=CYCLE_MINUTES)
    lines.append(f"Конец: ~{t.strftime('%H:%M')}")
    return "\n".join(lines)


def _telegram_plan_report() -> str:
    """Кому сегодня ещё нужно лить трафик — график по часам от текущего момента,
    кто уже сделан, кто пропущен через /skip."""
    presets = sorted(_load_presets().keys(), key=str.casefold)
    if not presets:
        return "Пресетов пока нет."
    skipped = _load_preset_skip()
    done = [n for n in presets if n not in skipped and _preset_done_today(n)]
    queue = _pending_queue()

    lines = ["График с текущего момента:", _format_schedule(queue, datetime.now())]
    if done:
        lines.append("")
        lines.append("Сделано сегодня: " + ", ".join(done))
    if skipped:
        lines.append("")
        lines.append("Пропущены сегодня (/skip): " + ", ".join(sorted(skipped)))
    return "\n".join(lines)


def _notify_traffic_started(preset: str) -> None:
    """Вызывается при старте РАССЫЛКИ (не лайкинга) для пресета — без единой
    команды от пользователя: подтверждение + кто остался + график по часам."""
    queue = _pending_queue(exclude=preset)
    schedule = _format_schedule(queue, datetime.now(), current=preset)
    remaining = f"Осталось сегодня: {', '.join(queue)}." if queue else "Это был последний на сегодня."
    TELEGRAM_BOT.send(
        f"✅ Вы поставили трафик: «{preset}» (пошла рассылка).\n\n{remaining}\n\n"
        f"График с текущего момента:\n{schedule}"
    )


def _telegram_evening_report() -> str:
    """Вечерний авто-отчёт в 22:30: итоги дня + когда лечь спать, чтобы успеть
    встать отдохнувшим + график на завтра с подъёма (приоритет сбрасывается
    с новым днём, поэтому тут — все активные пресеты по общему приоритету,
    а не только недоделанные сегодня)."""
    now = datetime.now()
    wake = now + timedelta(hours=IDEAL_SLEEP_HOURS)
    sleep_line = (f"Если лечь спать прямо сейчас — проспишь {IDEAL_SLEEP_HOURS:g} ч, "
                  f"подъём в {wake.strftime('%H:%M')}, чтобы успеть залить всем трафик отдохнувшим.")
    tomorrow_queue = _priority_order(list(_load_presets().keys()))
    schedule = _format_schedule(tomorrow_queue, wake)
    return (_telegram_stats_report() + "\n\n" + sleep_line
            + "\n\nГрафик на завтра с подъёма:\n" + schedule)


def _telegram_skip_command(chat_id: int, args: str) -> str:
    name = args.strip()
    presets = _load_presets()
    if not name:
        skipped = _load_preset_skip()
        return ("Сегодня пропущены: " + (", ".join(sorted(skipped)) if skipped else "никто")
                + "\n\nЧтобы переключить: /skip <имя пресета>")
    if name not in presets:
        match = next((p for p in presets if p.casefold() == name.casefold()), None)
        if not match:
            return f"Нет такого пресета: «{name}». Есть: " + ", ".join(sorted(presets.keys(), key=str.casefold))
        name = match
    now_skipped = _toggle_preset_skip(name)
    return f"«{name}» {'пропускаем сегодня' if now_skipped else 'снова в деле сегодня'}."


TG_APP_HTML = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<title>Трафик</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {
    --bg: var(--tg-theme-bg-color, #0f1115);
    --bg2: var(--tg-theme-secondary-bg-color, #181b21);
    --text: var(--tg-theme-text-color, #e9e9ec);
    --hint: var(--tg-theme-hint-color, #8b8f99);
    --accent: var(--tg-theme-button-color, #4c8bf5);
    --accent-text: var(--tg-theme-button-text-color, #ffffff);
    --line: rgba(255,255,255,.07);
    --green: #35c76e;
    --amber: #e0a63a;
    --red: #e5534b;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  html, body { margin: 0; padding: 0; }
  body {
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif;
    font-size: 15px; line-height: 1.4;
    padding: 14px 14px 32px;
  }
  .top { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 14px; }
  .top h1 { font-size: 20px; margin: 0; font-weight: 700; letter-spacing: .2px; }
  .top .clock { color: var(--hint); font-size: 13px; }
  .card {
    background: var(--bg2); border: 1px solid var(--line); border-radius: 16px;
    padding: 14px 14px 12px; margin-bottom: 12px;
  }
  .card h2 {
    font-size: 12px; text-transform: uppercase; letter-spacing: .6px;
    color: var(--hint); margin: 0 0 10px; font-weight: 600;
  }
  .hero {
    display: flex; align-items: center; gap: 10px; padding: 2px 0 4px;
  }
  .hero .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--hint); flex: none; }
  .hero .dot.live { background: var(--accent); box-shadow: 0 0 0 0 rgba(76,139,245,.6); animation: pulse 1.6s infinite; }
  @keyframes pulse {
    0% { box-shadow: 0 0 0 0 rgba(76,139,245,.5); }
    70% { box-shadow: 0 0 0 8px rgba(76,139,245,0); }
    100% { box-shadow: 0 0 0 0 rgba(76,139,245,0); }
  }
  .hero .main { font-size: 16px; font-weight: 600; }
  .hero .sub { color: var(--hint); font-size: 13px; }
  .sched-row {
    display: flex; align-items: center; gap: 10px; padding: 7px 0;
    border-bottom: 1px solid var(--line);
  }
  .sched-row:last-child { border-bottom: none; }
  .sched-row .time { width: 58px; flex: none; font-variant-numeric: tabular-nums; color: var(--hint); font-size: 13px; }
  .sched-row.live .time { color: var(--accent); font-weight: 700; }
  .sched-row .name { flex: 1; font-weight: 500; }
  .sched-row .dur { color: var(--hint); font-size: 12px; }
  .presets { display: flex; flex-wrap: wrap; gap: 8px; }
  .chip {
    display: flex; flex-direction: column; gap: 2px;
    border-radius: 12px; padding: 8px 10px; min-width: 92px;
    border: 1px solid var(--line); background: rgba(255,255,255,.02);
    cursor: pointer; user-select: none; transition: transform .1s ease;
  }
  .chip:active { transform: scale(.96); }
  .chip .name { font-weight: 600; font-size: 13.5px; }
  .chip .meta { font-size: 11px; color: var(--hint); }
  .chip .pill {
    display: inline-block; margin-top: 3px; font-size: 10.5px; padding: 1px 7px;
    border-radius: 100px; width: fit-content; font-weight: 600;
  }
  .pill.done { background: rgba(53,199,110,.16); color: var(--green); }
  .pill.running { background: rgba(76,139,245,.18); color: var(--accent); }
  .pill.pending { background: rgba(255,255,255,.08); color: var(--hint); }
  .pill.skipped { background: rgba(224,166,58,.16); color: var(--amber); }
  .chip.skipped { opacity: .55; }
  .stat-row {
    display: flex; justify-content: space-between; padding: 5px 0;
    border-bottom: 1px solid var(--line); font-size: 13.5px;
  }
  .stat-row:last-child { border-bottom: none; }
  .stat-row .k { font-weight: 500; }
  .stat-row .v { color: var(--hint); }
  .res-grid { display: flex; gap: 10px; }
  .res-grid .box { flex: 1; background: rgba(255,255,255,.03); border-radius: 12px; padding: 10px; text-align: center; }
  .res-grid .box .n { font-size: 19px; font-weight: 700; }
  .res-grid .box .l { font-size: 11px; color: var(--hint); margin-top: 2px; }
  .sleep { display: flex; align-items: center; gap: 10px; }
  .sleep .n { font-size: 22px; font-weight: 700; color: var(--accent); }
  .sleep .l { color: var(--hint); font-size: 13px; }
  .empty { color: var(--hint); font-size: 13.5px; padding: 4px 0; }
  .toast {
    position: fixed; left: 14px; right: 14px; bottom: 14px; padding: 10px 14px;
    background: var(--accent); color: var(--accent-text); border-radius: 12px;
    font-size: 13.5px; text-align: center; opacity: 0; pointer-events: none;
    transform: translateY(8px); transition: all .25s ease;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
</style>
</head>
<body>
  <div class="top">
    <h1>Трафик</h1>
    <div class="clock" id="clock">—</div>
  </div>

  <div class="card">
    <h2>Сейчас</h2>
    <div class="hero">
      <div class="dot" id="heroDot"></div>
      <div>
        <div class="main" id="heroMain">Загрузка…</div>
        <div class="sub" id="heroSub"></div>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>График</h2>
    <div id="schedule"><div class="empty">—</div></div>
  </div>

  <div class="card">
    <h2>Пресеты <span style="font-weight:400;text-transform:none;">(тап — пропустить/вернуть)</span></h2>
    <div class="presets" id="presets"></div>
  </div>

  <div class="card" id="statsCard" style="display:none;">
    <h2>Сегодня</h2>
    <div id="todayStats"></div>
  </div>

  <div class="card">
    <h2>Ресурсы</h2>
    <div class="res-grid">
      <div class="box"><div class="n" id="vkN">—</div><div class="l">VK-токенов своб.</div></div>
      <div class="box"><div class="n" id="proxyN">—</div><div class="l">прокси</div></div>
    </div>
  </div>

  <div class="card">
    <h2>Сон</h2>
    <div class="sleep">
      <div class="n" id="wakeN">—</div>
      <div class="l">подъём, если лечь спать прямо сейчас (<span id="sleepH">7.5</span> ч)</div>
    </div>
  </div>

  <div class="toast" id="toast"></div>

<script>
const tg = window.Telegram ? window.Telegram.WebApp : null;
if (tg) { tg.ready(); tg.expand(); }

const params = new URLSearchParams(location.search);
const AUTH = params.get("auth") || "";

function fmtClock() {
  const d = new Date();
  document.getElementById("clock").textContent =
    d.toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit"});
}
fmtClock();
setInterval(fmtClock, 15000);

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 1800);
}

function statusLabel(s) {
  return {done: "Сделано", running: "Идёт", pending: "Ждёт", skipped: "Пропущен"}[s] || s;
}

function render(data) {
  if (!data || !data.ok) return;

  const running = data.presets.find(p => p.status === "running");
  const dot = document.getElementById("heroDot");
  const main = document.getElementById("heroMain");
  const sub = document.getElementById("heroSub");
  if (running) {
    dot.className = "dot live";
    main.textContent = `Идёт: ${running.name} (${running.running_kind})`;
    const pendingLeft = data.presets.filter(p => p.status === "pending").length;
    sub.textContent = pendingLeft ? `Осталось сегодня: ${pendingLeft}` : "Это последний на сегодня";
  } else {
    dot.className = "dot";
    const pendingLeft = data.presets.filter(p => p.status === "pending").length;
    main.textContent = pendingLeft ? "Простой" : "Всё полито на сегодня";
    sub.textContent = pendingLeft ? `Ждут: ${pendingLeft}` : "Можно отдыхать";
  }

  const schedEl = document.getElementById("schedule");
  if (!data.schedule.length) {
    schedEl.innerHTML = '<div class="empty">На сегодня больше никого нет.</div>';
  } else {
    schedEl.innerHTML = data.schedule.map(row => `
      <div class="sched-row ${row.running ? "live" : ""}">
        <div class="time">${row.time}</div>
        <div class="name">${row.name}</div>
        <div class="dur">~${row.duration_min} мин</div>
      </div>
    `).join("");
  }

  const presetsEl = document.getElementById("presets");
  presetsEl.innerHTML = data.presets.map(p => `
    <div class="chip ${p.status === "skipped" ? "skipped" : ""}" data-name="${p.name}" data-status="${p.status}">
      <div class="name">${p.name}</div>
      <div class="meta">${p.accounts} анкет · ${p.verified} вериф.</div>
      <div class="meta">всего трафика ${p.total_traffic}</div>
      <span class="pill ${p.status}">${statusLabel(p.status)}</span>
    </div>
  `).join("");
  presetsEl.querySelectorAll(".chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const status = chip.dataset.status;
      if (status === "running" || status === "done") {
        toast(status === "running" ? "Уже идёт — не трогаем" : "Уже сделано сегодня");
        return;
      }
      toggleSkip(chip.dataset.name);
    });
  });

  const statsCard = document.getElementById("statsCard");
  const statsEl = document.getElementById("todayStats");
  const entries = Object.entries(data.today_stats || {});
  if (entries.length) {
    statsCard.style.display = "";
    statsEl.innerHTML = entries.map(([name, s]) => `
      <div class="stat-row">
        <div class="k">${name}</div>
        <div class="v">лайков ${s.likes} · сообщ. ${s.messages_sent} · регано ${s.registered}</div>
      </div>
    `).join("");
  } else {
    statsCard.style.display = "none";
  }

  document.getElementById("vkN").textContent = data.vk_pool.available + " / " + data.vk_pool.total;
  document.getElementById("proxyN").textContent = data.proxy_pool.total;
  document.getElementById("wakeN").textContent = data.sleep.wake_if_now;
  document.getElementById("sleepH").textContent = data.sleep.hours;
}

async function load() {
  try {
    const res = await fetch(`/tg/api/state?auth=${encodeURIComponent(AUTH)}`);
    const data = await res.json();
    render(data);
  } catch (e) {
    document.getElementById("heroMain").textContent = "Нет связи с сервером";
  }
}

async function toggleSkip(name) {
  try {
    const res = await fetch(`/tg/api/skip?auth=${encodeURIComponent(AUTH)}`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({preset: name}),
    });
    const data = await res.json();
    if (data.ok) {
      toast(data.skipped ? `«${name}» пропускаем сегодня` : `«${name}» снова в деле`);
      if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred("light");
      load();
    }
  } catch (e) {
    toast("Не получилось, попробуй ещё раз");
  }
}

load();
setInterval(load, 15000);
</script>
</body>
</html>
"""


def _telegram_app_state() -> dict:
    """Всё состояние для Mini App одним JSON: пресеты со статусом на сегодня
    (running/done/pending/skipped), график по часам, сегодняшняя статистика,
    пулы, расчёт сна. Те же данные, что в /status, /plan, /stats — просто
    в структурированном виде для красивого отображения вместо текста."""
    presets_cfg = _load_presets()
    totals = _preset_traffic_totals()
    skipped = _load_preset_skip()

    by_preset: dict[str, dict] = {}
    for acc in ACCOUNTS.values():
        preset = (acc.get("preset") or "").strip()
        if not preset:
            continue
        bucket = by_preset.setdefault(preset, {"accounts": 0, "verified": 0, "dead": 0})
        bucket["accounts"] += 1
        if acc.get("verified"):
            bucket["verified"] += 1
        if acc.get("dead"):
            bucket["dead"] += 1

    running_presets: dict[str, str] = {}
    for jobs, kind in ((LIKE_JOBS, "лайкинг"), (BROADCAST_JOBS, "рассылка"), (LIKE_INCOMING_JOBS, "входящие лайки")):
        for preset_name, job in jobs.items():
            if job.get("running"):
                running_presets[preset_name] = kind

    names = sorted(presets_cfg.keys(), key=str.casefold)
    presets_out = []
    for name in names:
        acc_info = by_preset.get(name, {"accounts": 0, "verified": 0, "dead": 0})
        total_info = totals.get(name, {"total": 0, "last_day": None})
        if name in running_presets:
            status = "running"
        elif name in skipped:
            status = "skipped"
        elif _preset_done_today(name):
            status = "done"
        else:
            status = "pending"
        presets_out.append({
            "name": name,
            "status": status,
            "running_kind": running_presets.get(name),
            "accounts": acc_info["accounts"],
            "verified": acc_info["verified"],
            "dead": acc_info["dead"],
            "total_traffic": total_info.get("total", 0),
            "last_day": total_info.get("last_day"),
        })

    pending_names = _priority_order([p["name"] for p in presets_out if p["status"] == "pending"])
    running_name = next((p["name"] for p in presets_out if p["status"] == "running"), None)
    schedule = []
    t = datetime.now()
    if running_name:
        schedule.append({"name": running_name, "time": "сейчас", "duration_min": CYCLE_MINUTES, "running": True})
        t += timedelta(minutes=CYCLE_MINUTES)
    for name in pending_names:
        schedule.append({"name": name, "time": t.strftime("%H:%M"), "duration_min": CYCLE_MINUTES, "running": False})
        t += timedelta(minutes=CYCLE_MINUTES)

    today_raw = _load_daily_stats().get(_today_key()) or {}
    today_stats = {}
    for name in names:
        s = today_raw.get(name)
        if isinstance(s, dict) and any(s.get(f) for f in ("likes", "skips", "messages_sent", "registered")):
            today_stats[name] = {
                "likes": int(s.get("likes") or 0),
                "skips": int(s.get("skips") or 0),
                "messages_sent": int(s.get("messages_sent") or 0),
                "registered": int(s.get("registered") or 0),
            }

    wake = datetime.now() + timedelta(hours=IDEAL_SLEEP_HOURS)
    return {
        "ok": True,
        "generated_at": datetime.now().strftime("%H:%M:%S"),
        "presets": presets_out,
        "schedule": schedule,
        "today_stats": today_stats,
        "vk_pool": _vk_pool_stats(),
        "proxy_pool": _proxy_pool_stats(),
        "sleep": {"hours": IDEAL_SLEEP_HOURS, "wake_if_now": wake.strftime("%H:%M")},
    }


def _tg_app_authorized() -> bool:
    code = request.args.get("auth") or request.headers.get("X-Tg-Auth") or ""
    return bool(TELEGRAM_BOT.access_code) and bool(code) and compare_digest(code, TELEGRAM_BOT.access_code)


@app.get("/tg/app")
def tg_app_page():
    if not _tg_app_authorized():
        return "Not found", 404
    return TG_APP_HTML


@app.get("/tg/api/state")
def tg_app_state():
    if not _tg_app_authorized():
        return jsonify(ok=False, error="unauthorized"), 403
    return jsonify(_telegram_app_state())


@app.post("/tg/api/skip")
def tg_app_skip():
    if not _tg_app_authorized():
        return jsonify(ok=False, error="unauthorized"), 403
    data = request.get_json(silent=True) or {}
    name = (data.get("preset") or "").strip()
    presets = _load_presets()
    if name not in presets:
        match = next((p for p in presets if p.casefold() == name.casefold()), None)
        if not match:
            return jsonify(ok=False, error="unknown preset"), 400
        name = match
    now_skipped = _toggle_preset_skip(name)
    return jsonify(ok=True, preset=name, skipped=now_skipped)


TELEGRAM_BOT.stats_provider = _telegram_stats_report
TELEGRAM_BOT.status_provider = _telegram_status_report
TELEGRAM_BOT.evening_provider = _telegram_evening_report
TELEGRAM_BOT.command_handlers["/plan"] = lambda chat_id, args: _telegram_plan_report()
TELEGRAM_BOT.command_handlers["/skip"] = _telegram_skip_command
TELEGRAM_BOT.extra_help = ("\n/plan — кому сегодня ещё лить трафик"
                          "\n/skip <пресет> — пропустить/вернуть пресет на сегодня"
                          "\n\nИли жми «Открыть приложение» в меню внизу — там то же самое, но красиво.")

LOW_POOL_THRESHOLD = 5
LOW_POOL_WARN_COOLDOWN_SEC = 3600
_LOW_POOL_LOCK = threading.Lock()
_LAST_LOW_POOL_WARN = 0.0


def _maybe_warn_low_pools() -> None:
    """Шлёт в Telegram предупреждение, если VK-токены или прокси почти кончились —
    не чаще раза в час, чтобы не спамить при каждой регистрации подряд."""
    global _LAST_LOW_POOL_WARN
    vk_free = _vk_pool_stats()["available"]
    proxy_total = _proxy_pool_stats()["total"]
    problems = []
    if vk_free < LOW_POOL_THRESHOLD:
        problems.append(f"VK-токенов осталось {vk_free}")
    if proxy_total < LOW_POOL_THRESHOLD:
        problems.append(f"прокси осталось {proxy_total}")
    if not problems:
        return
    with _LOW_POOL_LOCK:
        if time.time() - _LAST_LOW_POOL_WARN < LOW_POOL_WARN_COOLDOWN_SEC:
            return
        _LAST_LOW_POOL_WARN = time.time()
    TELEGRAM_BOT.send("⚠️ Пул заканчивается: " + ", ".join(problems) + ".")


IDLE_NUDGE_THRESHOLD_SEC = 2 * 3600
IDLE_NUDGE_COOLDOWN_SEC = 2 * 3600
_LAST_IDLE_NUDGE_TS = 0.0

MOTIVATION_LINES = [
    "Два часа тишины — это два часа, которые уже не вернуть. Поехали.",
    "Пока сомневаешься — график не двигается сам. Запусти хотя бы один пресет.",
    "Догонять всегда тяжелее, чем просто не отставать.",
    "Самый простой способ не жалеть вечером — начать сейчас.",
    "Маленький шаг лучше нуля.",
    "Ты сам ставил этот график — он не против тебя, он для тебя.",
    "Отдых — это то, что после работы, а не вместо неё.",
    "Полчаса сейчас сэкономят час вечером.",
    "Никто не придёт и не сделает это за тебя.",
    "Сдвинься с места — дальше будет легче.",
]


def _idle_nudge_loop() -> None:
    """Раз в 5 минут проверяет, сколько времени прошло с последнего лайка/скипа/сообщения/
    регистрации (см. _mark_activity). Если тишина дольше IDLE_NUDGE_THRESHOLD_SEC — шлёт
    подпинывание в Telegram, но не чаще, чем раз в IDLE_NUDGE_COOLDOWN_SEC, пока тишина длится."""
    global _LAST_IDLE_NUDGE_TS
    while True:
        time.sleep(300)
        with _ACTIVITY_LOCK:
            idle_for = time.time() - _LAST_ACTIVITY_TS
        if idle_for < IDLE_NUDGE_THRESHOLD_SEC:
            continue
        if time.time() - _LAST_IDLE_NUDGE_TS < IDLE_NUDGE_COOLDOWN_SEC:
            continue
        _LAST_IDLE_NUDGE_TS = time.time()
        hours = int(idle_for // 3600)
        TELEGRAM_BOT.send(f"⏰ Уже {hours} ч. без трафика. {random.choice(MOTIVATION_LINES)}")


@app.get("/api/traffik-roster")
def api_traffik_roster():
    response = jsonify(TRAFFIK_ROSTER.view())
    response.cache_control.no_store = True
    return response


@app.route("/presets")
def presets_page():
    return _render(PAGE_PRESETS, "presets", None, f={},
                   preset_aliases=PRESET_ALIASES,
                   city_populations={name.casefold(): population for name, _, _, population in RUSSIAN_CITIES},
                   default_feed_filter=_default_feed_filter(_load_onboarding_settings()),
                   email_provider_labels=EMAIL_PROVIDER_LABELS)


@app.route("/api/vk-pool-stats", methods=["GET"])
def api_vk_pool_stats():
    return jsonify(_vk_pool_stats())


@app.route("/api/bulk-register", methods=["POST"])
def api_bulk_register():
    """Берёт из пула VK-токенов (Настройки) до `count` неиспользованных,
    превращает каждый в Twinby JWT (_register_vk_token) и добавляет как
    новый аккаунт в ACCOUNTS (видно во вкладке «Аккаунты»).
    Запускается в фоновом потоке (может идти несколько минут — покупка
    в govno.to и онбординг с фото/видео не влезают в один HTTP-запрос),
    прогресс читается через GET /api/bulk-register/status?job_id=...
    JSON: {count: int, label_prefix?: str, use_email?: bool}
    use_email=true — регистрация через Email+код (multitempmail/catchmail) вместо
    VK-токена, независимо от того, пуст пул VK-токенов или нет (переключатель в UI).
    """
    data = request.get_json(force=True)
    try:
        count = int(data.get("count", 0))
    except (TypeError, ValueError):
        count = 0
    label_prefix = (data.get("label_prefix") or "acc").strip() or "acc"
    use_email = bool(data.get("use_email"))
    if count <= 0:
        return jsonify({"ok": False, "error": "count должен быть больше 0"})

    buy_mode = False
    if not use_email:
        buy_mode = bool(_govno_buyer().config().get("buy_on_register")) and bool(os.environ.get("GOVNO_API_TOKEN", "").strip())
        free_tokens = [t for t in VK_POOL if not t.get("used")]
        if not free_tokens and not buy_mode:
            return jsonify({"ok": False, "error": "В пуле нет свободных VK-токенов. Добавь их в Настройках."})

    settings = dict(DEFAULTS)
    settings.update(_load_onboarding_settings())
    try:
        feed_filter = _preset_onboarding_filter(_load_presets().get(label_prefix) or {})
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400

    if not ACCOUNT_IMPORT_LOCK.acquire(blocking=False):
        return jsonify(ok=True, running=True)

    global BULK_REGISTER_JOB
    job = {"id": uuid.uuid4().hex, "done": False, "log": [], "result": None, "preset": label_prefix,
           "stop_event": threading.Event()}
    with BULK_REGISTER_JOB_LOCK:
        BULK_REGISTER_JOB = job
        BULK_REGISTER_JOBS_BY_PRESET[label_prefix] = job  # тот же dict — мутации видны через обе ссылки

    def _run():
        _mark_activity()
        try:
            _bulk_register_worker(job, count, label_prefix, settings, feed_filter, buy_mode, use_email=use_email)
        finally:
            ACCOUNT_IMPORT_LOCK.release()

    threading.Thread(target=_run, daemon=True, name="bulk-register").start()
    return jsonify(ok=True, job_id=job["id"])


@app.route("/api/bulk-register/stop", methods=["POST"])
def api_bulk_register_stop():
    """Останавливает текущую регистрацию (после анкеты, которая сейчас онбордится —
    не бросает её на середине). Токены, до которых очередь не дошла, остаются
    неиспользованными в пуле — следующий запуск «Зарегать» продолжит именно с них,
    так что по факту это равно и «пауза»: прогресс не теряется, просто встаёт."""
    data = request.get_json(force=True, silent=True) or {}
    preset = (data.get("preset") or "").strip()
    with BULK_REGISTER_JOB_LOCK:
        job = BULK_REGISTER_JOBS_BY_PRESET.get(preset) if preset else BULK_REGISTER_JOB
    if not job or job.get("done"):
        return jsonify(ok=False, error="Сейчас ничего не регистрируется.")
    job["stop_event"].set()
    return jsonify(ok=True)


@app.route("/api/bulk-register/status", methods=["GET"])
def api_bulk_register_status():
    """job_id не передан — используется для восстановления после перезагрузки страницы:
    отдаёт состояние текущей/последней задачи, если она есть, какой бы ни был её id."""
    job_id = request.args.get("job_id", "")
    with BULK_REGISTER_JOB_LOCK:
        job = BULK_REGISTER_JOB
    if not job or (job_id and job["id"] != job_id):
        return jsonify(ok=True, done=True, log=[], result=None, job_id="", preset="")
    return jsonify(ok=True, done=job["done"], log=list(job["log"]), result=job["result"],
                   job_id=job["id"], preset=job.get("preset", ""))


@app.route("/api/bulk-register/preset-log", methods=["GET"])
def api_bulk_register_preset_log():
    """Лог последней регистрации КОНКРЕТНОГО пресета, завершённой или ещё идущей —
    не теряется, когда стартует регистрация другого пресета, и переживает
    перезагрузку страницы (пока жив сам процесс сервера)."""
    preset = request.args.get("preset", "").strip()
    with BULK_REGISTER_JOB_LOCK:
        job = BULK_REGISTER_JOBS_BY_PRESET.get(preset)
    if not job:
        return jsonify(ok=True, done=True, log=[], result=None, job_id="", preset=preset)
    return jsonify(ok=True, done=job["done"], log=list(job["log"]), result=job["result"],
                   job_id=job["id"], preset=preset)


def _bulk_register_worker(job: dict, count: int, label_prefix: str, settings: dict, feed_filter, buy_mode: bool,
                           use_email: bool = False) -> None:
    import random as _random
    log = job["log"]
    stop_event: threading.Event = job.get("stop_event") or threading.Event()
    # Общий на всю пачку трекер уже отданных фото — чтобы 5 анкет одного запуска
    # не получали одно и то же главное фото (регистрация тут всегда последовательная,
    # поток один, гонок за это множество нет).
    photo_usage = {"main": set(), "extra": set()}

    def say(msg: str) -> None:
        log.append(msg)

    # ПОДТВЕРЖДЕНО багом (сессия 2026-11-23): раньше брался фиксированный
    # срез free_tokens[:count] — если хоть один токен в этом срезе оказывался
    # плохим (401 Authentication error и т.п.), счётчик "зарегано" просто
    # уменьшался, а СЛЕДУЮЩИЙ свободный токен из пула не подхватывался.
    # Теперь идём по ВСЕМ свободным токенам по очереди и останавливаемся,
    # когда либо наберём `count` успешных регистраций, либо пул свободных
    # токенов закончится — плохой токен просто пропускается, идём дальше.
    results = []
    registered = 0
    buy_notes: list[str] = []
    bought_total = 0
    try:
        if use_email:
            # Регистрация через email+код (confirm HAR twinby.ru/app, 2026-12-29) —
            # вместо пула VK-токенов. Каждая анкета — отдельный свежий email
            # (multitempmail/catchmail), пул токенов тут вообще не трогаем.
            say(f"Регистрация через Email+код: {count} шт.")
            for i in range(count):
                if registered >= count:
                    break
                if stop_event.is_set():
                    say("Остановлено по запросу.")
                    break
                proxy = _get_next_proxy()
                r = None
                for attempt in range(1, 4):
                    r = _register_email_code(proxy=proxy)
                    err = str(r.get("error") or "")
                    busy = _is_transient_text(err)
                    if r.get("ok") or not busy or attempt == 3:
                        break
                    time.sleep(4 * attempt)
                    proxy = _get_next_proxy() or proxy
                if not r.get("ok"):
                    results.append({"ok": False, "error": r.get("error")})
                    say(f"❌ {r.get('email') or 'email'} — {r.get('error') or 'ошибка'}")
                    continue

                label = _add_preset_account(f"{label_prefix}_{r.get('user_id') or uuid.uuid4().hex[:8]}", {
                    "email": r.get("email", ""),
                    "email_provider": r.get("email_provider", ""),
                    "email_token": r.get("email_token", ""),
                    "email_password": r.get("email_password", ""),
                    "jwt": r["jwt"],
                    "moderation_status": r.get("moderation_status"),
                    "user_id": r.get("user_id", ""),
                    "name": r.get("name", ""),
                    "proxy": proxy,
                    "preset": label_prefix,
                    "verified": False,
                    "premium": False,
                    "likes_done": 0,
                    "skips_done": 0,
                    "messages_sent": 0,
                })
                registered += 1
                _bump_daily_stat(label_prefix, "registered")
                provider_label = EMAIL_PROVIDER_LABELS.get(r.get("email_provider", ""), r.get("email_provider", ""))
                say(f"зарегистрирован {label} (id={r.get('user_id')}, email={r.get('email')} [{provider_label}]), запускаю онбординг...")

                log_lines: list = []
                tee = lambda m: log_lines.append(m)
                onboard_ok, onboard_error, video_ok, city_name = True, "", False, None
                try:
                    if _account_is_blocked(ACCOUNTS[label]):
                        raise _AccountBlockedError(ACCOUNT_BLOCKED_MESSAGE)
                    c = _make_web_client(r["jwt"], False, tee, proxy=proxy)
                    res = _run_full_onboarding(c, settings, tee, preset=label_prefix,
                                               label=label, feed_filter=feed_filter, photo_usage=photo_usage)
                    onboard_ok = bool(res.get("ok"))
                    onboard_error = res.get("error", "") if not onboard_ok else ""
                    video_ok = bool(res.get("video_verified"))
                    city_name = res.get("city")
                except Exception as e:
                    onboard_ok = False
                    onboard_error = str(e)

                ACCOUNTS[label]["onboarded"] = onboard_ok
                ACCOUNTS[label]["onboard_error"] = onboard_error
                ACCOUNTS[label]["video_verified"] = video_ok
                if onboard_ok:
                    ACCOUNTS[label]["profile_name"] = _profile_name(settings.get("name"))
                    ACCOUNTS[label]["profile_birthday"] = profile_birthday(res.get("birthday") or settings.get("birthday"))
                city_name = city_name or ACCOUNTS[label].get("city")
                if city_name:
                    ACCOUNTS[label]["city"] = city_name
                results.append({
                    "ok": True, "label": label, "user_id": r.get("user_id"), "name": _account_display_name(ACCOUNTS[label]),
                    "onboarded": onboard_ok, "onboard_error": onboard_error, "video_verified": video_ok,
                    "city": city_name, "proxy": (proxy.split("@")[-1] if "@" in proxy else proxy),
                    "log": log_lines,
                })
                say(("✅ " if onboard_ok else "⚠️ ") + f"{label} — {_account_display_name(ACCOUNTS[label])}"
                    + (f" · онбординг не прошёл: {onboard_error}" if not onboard_ok else " · онбординг пройден"))
                if not onboard_ok:
                    for ln in log_lines[-8:]:
                        say("    " + str(ln).strip())

                _save_accounts(ACCOUNTS)
                time.sleep(_random.uniform(1.0, 2.5))
            return

        free_tokens = [t for t in VK_POOL if not t.get("used")]
        rounds = 3 if buy_mode else 1
        stop_logged = False
        for round_no in range(rounds):
            if stop_event.is_set():
                if not stop_logged:
                    say("Остановлено по запросу (до конца пула токенов не дошли — они остались свободными).")
                    stop_logged = True
                break
            if buy_mode:
                need = count - registered
                if need <= 0:
                    break
                say(f"покупаю до {need} шт в govno.to (раунд {round_no + 1}/{rounds})" + (", без учёта «Перепродажа»" if round_no else ""))
                try:
                    bought = _govno_buyer().buy(need, relax=round_no > 0)
                except govno_buyer.GovnoError as exc:
                    note = f"покупка: {exc}"
                    buy_notes.append(note)
                    say(note)
                    break
                fresh = set(bought.get("tokens") or [])
                bought_total += len(fresh)
                if bought.get("pending"):
                    # покупка не успела завершиться за ~3 минуты ожидания в govno.to —
                    # деньги зарезервированы, аккаунты придут позже сами (см. _govno_boot
                    # фоновый reconcile) или через кнопку «Забрать последнюю покупку заново»
                    note = f"покупка #{bought.get('purchase_id')} долго обрабатывается в govno.to, забери её позже кнопкой «Забрать»"
                    buy_notes.append(note)
                    say(note)
                    continue
                if not fresh:
                    note = bought.get("reason") or "магазин ничего не продал по фильтру"
                    buy_notes.append(note)
                    say(note)
                    continue
                say(f"куплено {len(fresh)} шт с токеном, регистрирую их")
                free_tokens = [t for t in VK_POOL if not t.get("used") and t.get("token") in fresh]
                if not free_tokens:
                    say("купленные аккаунты уже не в пуле (заняты раньше) — пропускаю раунд")
                    continue
            for entry in free_tokens:
                if registered >= count:
                    break
                if stop_event.is_set():
                    if not stop_logged:
                        say("Остановлено по запросу (до конца пула токенов не дошли — они остались свободными).")
                        stop_logged = True
                    break
                token = entry["token"]
                r = None
                known = _find_saved_account(vk_token=token, vk_id=entry.get("id"))
                if known is None:
                    proxy = _get_next_proxy()  # закрепляется за аккаунтом навсегда

                    for attempt in range(1, 4):
                        r = _register_vk_token(token, proxy=proxy)
                        err = str(r.get("error") or "")
                        busy = _is_transient_text(err) or any(w in err.lower() for w in ("занят", "busy", "conflict", " 409", " 423"))
                        if r.get("ok") or not busy or attempt == 3:
                            break
                        time.sleep(4 * attempt)
                        proxy = _get_next_proxy() or proxy
                    if not r.get("ok"):
                        entry["error"] = r.get("error")
                        if not busy:
                            entry["used"] = True  # плохой/протухший токен — больше не пробуем его повторно
                        results.append({"ok": False, "error": r.get("error"), "token": token[:24] + "..."})
                        say(f"❌ {token[:24]}... — {r.get('error') or 'ошибка'}")
                        _save_vk_pool(VK_POOL)
                        continue
                    known = _find_saved_account(user_id=r.get("user_id"))
                if known is not None:
                    if r and r.get("moderation_status") == ACCOUNT_MODERATION_BLOCKED:
                        _remember_account_blocked(*known)
                    result = _saved_account_result(known)
                    entry.update(used=True, user_id=result["user_id"], name=result["name"], error=None)
                    results.append(result)
                    say(f"уже в списке: {result['label']}")
                    _save_vk_pool(VK_POOL)
                    continue

                label = _add_preset_account(f"{label_prefix}_{r.get('user_id') or uuid.uuid4().hex[:8]}", {
                    "vk_token": token,
                    "vk_id": entry.get("id", ""),
                    "vk_pass": entry.get("pass", ""),
                    "jwt": r["jwt"],
                    "moderation_status": r.get("moderation_status"),
                    "user_id": r.get("user_id", ""),
                    "name": r.get("name", ""),
                    "proxy": proxy,
                    "preset": label_prefix,
                    "verified": False,
                    "premium": False,
                    "likes_done": 0,
                    "skips_done": 0,
                    "messages_sent": 0,
                })
                entry["used"] = True
                entry["user_id"] = r.get("user_id", "")
                entry["name"] = r.get("name", "")
                entry["error"] = None
                registered += 1
                _bump_daily_stat(label_prefix, "registered")
                say(f"зарегистрирован {label} (id={r.get('user_id')}), запускаю онбординг...")

                log_lines: list = []
                tee = lambda m: log_lines.append(m)
                onboard_ok, onboard_error, video_ok, city_name = True, "", False, None
                try:
                    if _account_is_blocked(ACCOUNTS[label]):
                        raise _AccountBlockedError(ACCOUNT_BLOCKED_MESSAGE)
                    c = _make_web_client(r["jwt"], False, tee, proxy=proxy)
                    res = _run_full_onboarding(c, settings, tee, preset=label_prefix,
                                               label=label, feed_filter=feed_filter, photo_usage=photo_usage)
                    onboard_ok = bool(res.get("ok"))
                    onboard_error = res.get("error", "") if not onboard_ok else ""
                    video_ok = bool(res.get("video_verified"))
                    city_name = res.get("city")
                except Exception as e:
                    onboard_ok = False
                    onboard_error = str(e)

                ACCOUNTS[label]["onboarded"] = onboard_ok
                ACCOUNTS[label]["onboard_error"] = onboard_error
                ACCOUNTS[label]["video_verified"] = video_ok
                if onboard_ok:
                    ACCOUNTS[label]["profile_name"] = _profile_name(settings.get("name"))
                    ACCOUNTS[label]["profile_birthday"] = profile_birthday(res.get("birthday") or settings.get("birthday"))
                city_name = city_name or ACCOUNTS[label].get("city")
                if city_name:
                    ACCOUNTS[label]["city"] = city_name
                results.append({
                    "ok": True, "label": label, "user_id": r.get("user_id"), "name": _account_display_name(ACCOUNTS[label]),
                    "onboarded": onboard_ok, "onboard_error": onboard_error, "video_verified": video_ok,
                    "city": city_name, "proxy": (proxy.split("@")[-1] if "@" in proxy else proxy),
                    "log": log_lines,
                })
                say(("✅ " if onboard_ok else "⚠️ ") + f"{label} — {_account_display_name(ACCOUNTS[label])}"
                    + (f" · онбординг не прошёл: {onboard_error}" if not onboard_ok else " · онбординг пройден"))
                if not onboard_ok:
                    for ln in log_lines[-8:]:
                        say("    " + str(ln).strip())

                _save_accounts(ACCOUNTS)
                _save_vk_pool(VK_POOL)

                # небольшая случайная пауза между регистрациями, чтобы не долбить одновременно
                time.sleep(_random.uniform(1.0, 2.5))
    except Exception as exc:
        say(f"Ошибка фоновой задачи: {exc}")
    finally:
        _save_accounts(ACCOUNTS)
        _save_vk_pool(VK_POOL)
        job["result"] = {"ok": True, "registered": registered, "requested": count,
                          "results": results, "pool_stats": _vk_pool_stats(),
                          "proxy_stats": _proxy_pool_stats(),
                          "bought": bought_total, "buy_notes": buy_notes}
        job["done"] = True
        TELEGRAM_BOT.send(f"Пресет «{label_prefix}»: зарегистрировано {registered} из {count} анкет.")
        _maybe_warn_low_pools()

@app.route("/api/accounts/quick-add", methods=["POST"])
@_single_account_import
def api_accounts_quick_add():
    """Добавляет УЖЕ готовый (зарегистрированный и настроенный где-то ранее)
    Twinby-аккаунт по голому VK access token'у — БЕЗ прогона онбординга,
    сразу доступен для Лайкать/Рассылка этого пресета.
    JSON: {preset: str, tokens: [str, ...]}  (один или несколько токенов разом)

    ВАЖНО, предположение (не подтверждено трафиком): поле onboarded
    выставляется True просто потому, что аккаунт назван "готовым" — реальная
    заполненность профиля на стороне Twinby этим не проверяется и не
    гарантируется. Если профиль там на деле не дозаполнен — это не всплывёт
    тут, вылезет только при использовании (Лайкать/Рассылка используют лишь
    jwt, им заполненность профиля не важна)."""
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    tokens = data.get("tokens") or []
    if not preset:
        return jsonify({"ok": False, "error": "preset обязателен"})
    tokens = [(t or "").strip() for t in tokens if (t or "").strip()]
    if not tokens:
        return jsonify({"ok": False, "error": "Список VK-токенов пуст"})

    results = []
    added = 0
    for token in tokens:
        r = None
        known = _find_saved_account(vk_token=token)
        if known is None:
            proxy = _get_next_proxy()  # закрепляется за аккаунтом навсегда, как и при обычной регистрации
            r = _register_vk_token(token, proxy=proxy)
            if not r.get("ok"):
                results.append({"ok": False, "error": r.get("error"), "token": token[:24] + "..."})
                continue
            known = _find_saved_account(user_id=r.get("user_id"))
        if known is not None:
            if r and r.get("moderation_status") == ACCOUNT_MODERATION_BLOCKED:
                _remember_account_blocked(*known)
            results.append(_saved_account_result(known))
            continue
        label = _add_preset_account(f"{preset}_{r.get('user_id') or uuid.uuid4().hex[:8]}", {
            "vk_token": token,
            "vk_id": "",
            "vk_pass": "",
            "jwt": r["jwt"],
            "moderation_status": r.get("moderation_status"),
            "user_id": r.get("user_id", ""),
            "name": r.get("name", ""),
            "profile_name": _profile_name(r.get("name")),
            "proxy": proxy,
            "preset": preset,
            "onboarded": True,
            "verified": False,
            "premium": False,
            "likes_done": 0,
            "skips_done": 0,
            "messages_sent": 0,
        })
        added += 1
        results.append({"ok": True, "label": label, "name": r.get("name", ""), "user_id": r.get("user_id", "")})

    if added:
        _save_accounts(ACCOUNTS)
    return jsonify({"ok": True, "added": added, "requested": len(tokens), "results": results,
                     "proxy_stats": _proxy_pool_stats()})


@app.route("/settings", methods=["GET", "POST"])
def settings_page():
    f = dict(DEFAULTS)
    f.update(_load_onboarding_settings())
    saved = False
    error = None
    if request.method == "POST":
        for key in SETTING_TEXT_FIELDS:
            f[key] = request.form.get(key, "").strip()
        f["language"] = request.form.getlist("language")
        f["interest"] = request.form.getlist("interest")
        f["zodiac"] = bool(request.form.get("zodiac"))
        f["zodiac_touch"] = bool(request.form.get("zodiac_touch"))
        f["random_profile"] = bool(request.form.get("random_profile"))
        if f["filter_gender"] in FEED_GENDERS:
            # banwords сюда не входят в SETTING_TEXT_FIELDS/форму — берём текущее сохранённое
            # значение из f, иначе эта полная перезапись файла стёрла бы список бановорд.
            _save_onboarding_settings({key: f[key] for key in (*SETTING_TEXT_FIELDS, "language", "interest", "cities", "zodiac", "zodiac_touch", "banwords", "extra_photo_count", "photo_uniq", "random_profile", "email_domains")})
            saved = True
        else:
            error = "Выбери, кого искать."
    f["banwords"] = _banwords_list(f)
    f["email_domains"] = _email_domains_list(f)
    page = _render(PAGE_SETTINGS, "settings", None, error=error, f=f, saved=saved,
                   vk_added=None, vk_stats=_vk_pool_stats(), proxy_added=None,
                   proxy_stats=_proxy_pool_stats(), proxy_cleared=request.args.get("proxy_cleared") == "1",
                   bw_msg=_banwords_message(request.args), ed_msg=_email_domains_message(request.args),
                   pool=_mailbox_pool_stats(), pool_msg=_pool_message(request.args))
    return page, 400 if error else 200


@app.route("/api/cities", methods=["GET"])
def api_cities():
    return jsonify(get_cities_json())


@app.route("/settings/cities", methods=["POST"])
def settings_cities_save():
    """Сохраняет список выбранных городов (по именам) для случайного выбора при регистрации."""
    data = request.get_json(force=True)
    names = data.get("cities", [])
    if not isinstance(names, list):
        return jsonify({"ok": False, "error": "cities должен быть списком"})
    normalized = (canonical_city_name(name) for name in names if isinstance(name, str))
    valid = list(dict.fromkeys(name for name in normalized if name in _CITY_BY_NAME))
    s = _load_onboarding_settings()
    s["cities"] = valid
    _save_onboarding_settings(s)
    return jsonify({"ok": True, "count": len(valid)})


_SETTINGS_WRITE_LOCK = threading.Lock()


def _banwords_list(settings: dict) -> list[str]:
    raw = settings.get("banwords")
    if not isinstance(raw, list):
        return []
    return [w.strip() for w in raw if isinstance(w, str) and w.strip()]


def _banwords_message(args) -> str | None:
    try:
        if "bw_added" in args:
            return f"Добавлено новых бановорд: {int(args['bw_added'])}. Всего в списке: {int(args.get('bw_total', 0))}."
    except ValueError:
        return None
    if args.get("bw_removed") == "1":
        return "Бановорд удалён."
    if args.get("bw_cleared") == "1":
        return "Список бановорд очищен."
    return None


@app.route("/settings/banwords", methods=["POST"])
def settings_banwords_save():
    """Дописывает бановорды (по одному слову/фразе на строку) к общему списку, как пул прокси:
    повторы без учёта регистра пропускаются. Список используется из _check_banwords_and_delete()
    во время работающей рассылки — см. ту функцию."""
    raw = request.form.get("banwords_bulk", "")
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        words = _banwords_list(s)
        seen = {w.casefold() for w in words}
        added = 0
        for line in raw.splitlines():
            word = line.strip()
            if not word or word.casefold() in seen:
                continue
            words.append(word)
            seen.add(word.casefold())
            added += 1
        if added:
            s["banwords"] = words
            _save_onboarding_settings(s)
    return redirect(f"/settings?bw_added={added}&bw_total={len(words)}#banwords", code=303)


@app.route("/settings/banwords/delete", methods=["POST"])
def settings_banwords_delete():
    target = request.form.get("word", "").strip().casefold()
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        words = _banwords_list(s)
        kept = [w for w in words if w.casefold() != target]
        if len(kept) != len(words):
            s["banwords"] = kept
            _save_onboarding_settings(s)
    return redirect("/settings?bw_removed=1#banwords", code=303)


@app.route("/settings/banwords/clear", methods=["POST"])
def settings_banwords_clear():
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        s["banwords"] = []
        _save_onboarding_settings(s)
    return redirect("/settings?bw_cleared=1#banwords", code=303)


@app.route("/settings/mailbox-pool", methods=["POST"])
def settings_mailbox_pool_add():
    added, total = _mailbox_pool_add(request.form.get("mailbox_pool_bulk", ""))
    return redirect(f"/settings?mp_added={added}&mp_total={total}#mailbox-pool", code=303)


@app.route("/settings/mailbox-pool/clear-used", methods=["POST"])
def settings_mailbox_pool_clear_used():
    with _MAILBOX_POOL_LOCK:
        _mailbox_pool_save([r for r in _mailbox_pool_load() if not r.get("used") and not r.get("bad")])
    return redirect("/settings?mp_cleared=used#mailbox-pool", code=303)


@app.route("/settings/mailbox-pool/clear", methods=["POST"])
def settings_mailbox_pool_clear():
    with _MAILBOX_POOL_LOCK:
        _mailbox_pool_save([])
    return redirect("/settings?mp_cleared=1#mailbox-pool", code=303)


@app.route("/settings/email-domains", methods=["POST"])
def settings_email_domains_add():
    """Дописывает домены для email-регистрации (по одному на строку) к пулу — регистрация
    берёт случайный домен из пула на каждую анкету (см. _email_domain_pool). Каждый домен
    должен сам иметь Cloudflare Email Routing catch-all на тот же Gmail-ящик, что и
    EMAIL_REG_DOMAIN, иначе код письма не придёт."""
    raw = request.form.get("email_domains_bulk", "")
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        domains = _email_domains_list(s)
        seen = set(domains)
        added = 0
        for line in raw.splitlines():
            domain = line.strip().lstrip("@").lower()
            if not domain or domain in seen:
                continue
            domains.append(domain)
            seen.add(domain)
            added += 1
        if added:
            s["email_domains"] = domains
            _save_onboarding_settings(s)
    return redirect(f"/settings?ed_added={added}&ed_total={len(domains)}#email-domains", code=303)


@app.route("/settings/email-domains/delete", methods=["POST"])
def settings_email_domains_delete():
    target = request.form.get("domain", "").strip().lstrip("@").lower()
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        domains = _email_domains_list(s)
        kept = [d for d in domains if d != target]
        if len(kept) != len(domains):
            s["email_domains"] = kept
            _save_onboarding_settings(s)
    return redirect("/settings?ed_removed=1#email-domains", code=303)


@app.route("/settings/email-domains/clear", methods=["POST"])
def settings_email_domains_clear():
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        s["email_domains"] = []
        _save_onboarding_settings(s)
    return redirect("/settings?ed_cleared=1#email-domains", code=303)


@app.route("/settings/vk-pool", methods=["POST"])
def settings_vk_pool_add():
    """Добавляет VK-аккаунты (строки id:pass:token, допускается и просто token) в пул для Пресетов."""
    raw = request.form.get("vk_tokens_bulk", "")
    added = 0
    already_saved = set()
    with ACCOUNTS_LOCK:
        existing = {entry.get("token") for entry in VK_POOL}
        pending_ids = {entry["id"] for entry in VK_POOL if entry.get("id") and not entry.get("used")}
        for line in raw.splitlines():
            entry = _parse_vk_pool_line(line)
            token, vk_id = entry["token"].strip(), entry["id"].strip()
            if not token:
                continue
            known = _find_saved_account(vk_token=token, vk_id=vk_id)
            if known is not None:
                already_saved.add(known[0])
                continue
            if token in existing or vk_id in pending_ids:
                continue
            VK_POOL.append({"id": vk_id, "pass": entry["pass"], "token": token,
                            "used": False, "user_id": "", "name": "", "error": None})
            existing.add(token)
            if vk_id:
                pending_ids.add(vk_id)
            added += 1
        if added:
            _save_vk_pool(VK_POOL)

    f = dict(DEFAULTS)
    f.update(_load_onboarding_settings())
    return _render(PAGE_SETTINGS, "settings", None, f=f, saved=False, vk_added=added, vk_stats=_vk_pool_stats(),
                   proxy_added=None, proxy_stats=_proxy_pool_stats(), vk_existing=len(already_saved),
                   pool=_mailbox_pool_stats(), pool_msg=None)


@app.route("/settings/vk-pool/clear", methods=["POST"])
def settings_vk_pool_clear():
    """Полностью очищает пул VK-токенов (и использованные, и свободные),
    чтобы можно было вставить список заново с чистого листа."""
    removed = len(VK_POOL)
    VK_POOL.clear()
    _save_vk_pool(VK_POOL)

    f = dict(DEFAULTS)
    f.update(_load_onboarding_settings())
    return _render(PAGE_SETTINGS, "settings", None, f=f, saved=False, vk_added=None,
                   vk_stats=_vk_pool_stats(), proxy_added=None, proxy_stats=_proxy_pool_stats(),
                   vk_cleared=removed, pool=_mailbox_pool_stats(), pool_msg=None)


@app.route("/settings/proxy-pool", methods=["POST"])
def settings_proxy_pool_add():
    """Добавляет прокси (ip:port:user:pass построчно) в пул."""
    raw = request.form.get("proxies_bulk", "")
    new_proxies = []
    with _proxy_pool_lock:
        existing = set(PROXY_POOL)
        for line in raw.splitlines():
            proxy = line.strip().strip('"\'')
            if not proxy or proxy in existing:
                continue
            new_proxies.append(proxy)
            existing.add(proxy)
        if new_proxies:
            _save_proxy_pool(PROXY_POOL + new_proxies)
            PROXY_POOL.extend(new_proxies)

    f = dict(DEFAULTS)
    f.update(_load_onboarding_settings())
    return _render(PAGE_SETTINGS, "settings", None, f=f, saved=False, vk_added=None, vk_stats=_vk_pool_stats(),
                   proxy_added=len(new_proxies), proxy_stats=_proxy_pool_stats(),
                   pool=_mailbox_pool_stats(), pool_msg=None)


@app.route("/settings/proxy-pool/clear", methods=["POST"])
def settings_proxy_pool_clear():
    global _proxy_rr_index
    with _proxy_pool_lock:
        _save_proxy_pool([])
        PROXY_POOL.clear()
        _proxy_rr_index = 0
    return redirect("/settings?proxy_cleared=1#proxy-pool", code=303)


@app.route("/api/photo-pool", methods=["GET"])
def api_photo_pool_list():
    return jsonify({"files": _list_photo_pool()})


@app.route("/settings/photo-pool", methods=["POST"])
def settings_photo_pool_upload():
    files = request.files.getlist("photos")
    added, skipped = 0, 0
    for f in files:
        if not f or not f.filename:
            continue
        suffix = Path(f.filename).suffix.lower()
        if suffix not in MIME:
            skipped += 1
            continue
        dest_name = Path(f.filename).name
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=PHOTO_POOL_DIR, delete=False) as file:
                temp = Path(file.name)
                f.save(file)
            try:
                os.link(temp, PHOTO_POOL_DIR / dest_name)
            except FileExistsError:
                os.link(temp, PHOTO_POOL_DIR / f"{uuid.uuid4().hex[:8]}_{dest_name}")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        added += 1
    return jsonify({"ok": True, "added": added, "skipped": skipped, "total": len(_list_photo_pool())})


@app.route("/settings/photo-pool", methods=["DELETE"])
def settings_photo_pool_clear():
    confirmed_files = request.get_json(silent=True)
    if not isinstance(confirmed_files, list) or any(not isinstance(name, str) for name in confirmed_files):
        return jsonify({"error": "Ожидается список фото для удаления"}), 400

    names = set(confirmed_files)
    deleted, failed = 0, 0
    for name in _list_photo_pool():
        if name not in names:
            continue
        try:
            (PHOTO_POOL_DIR / name).unlink()
        except FileNotFoundError:
            continue
        except OSError:
            failed += 1
        else:
            deleted += 1

    return jsonify({"deleted": deleted, "failed": failed, "files": _list_photo_pool()})


@app.route("/settings/photo-pool/<path:filename>", methods=["DELETE"])
def settings_photo_pool_delete(filename):
    safe_name = Path(filename).name
    dest = PHOTO_POOL_DIR / safe_name
    if dest.exists() and dest.is_file():
        dest.unlink()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "не найдено"})


@app.route("/photo-pool-file/<path:filename>", methods=["GET"])
def photo_pool_file(filename):
    return send_from_directory(PHOTO_POOL_DIR, Path(filename).name)


@app.route("/api/extra-photo-pool", methods=["GET"])
def api_extra_photo_pool_list():
    return jsonify({"files": _list_extra_photo_pool()})


@app.route("/settings/extra-photo-pool", methods=["POST"])
def settings_extra_photo_pool_upload():
    added, skipped = 0, 0
    for f in request.files.getlist("photos"):
        if not f or not f.filename:
            continue
        suffix = Path(f.filename).suffix.lower()
        if suffix not in MIME:
            skipped += 1
            continue
        dest_name = Path(f.filename).name
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=EXTRA_PHOTO_POOL_DIR, delete=False) as file:
                temp = Path(file.name)
                f.save(file)
            try:
                os.link(temp, EXTRA_PHOTO_POOL_DIR / dest_name)
            except FileExistsError:
                os.link(temp, EXTRA_PHOTO_POOL_DIR / f"{uuid.uuid4().hex[:8]}_{dest_name}")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        added += 1
    return jsonify({"ok": True, "added": added, "skipped": skipped, "total": len(_list_extra_photo_pool())})


@app.route("/settings/extra-photo-pool", methods=["DELETE"])
def settings_extra_photo_pool_clear():
    confirmed_files = request.get_json(silent=True)
    if not isinstance(confirmed_files, list) or any(not isinstance(name, str) for name in confirmed_files):
        return jsonify({"error": "Ожидается список фото для удаления"}), 400
    names = set(confirmed_files)
    deleted, failed = 0, 0
    for name in _list_extra_photo_pool():
        if name not in names:
            continue
        try:
            (EXTRA_PHOTO_POOL_DIR / name).unlink()
        except FileNotFoundError:
            continue
        except OSError:
            failed += 1
        else:
            deleted += 1
    return jsonify({"deleted": deleted, "failed": failed, "files": _list_extra_photo_pool()})


@app.route("/settings/extra-photo-pool/<path:filename>", methods=["DELETE"])
def settings_extra_photo_pool_delete(filename):
    dest = EXTRA_PHOTO_POOL_DIR / Path(filename).name
    if dest.exists() and dest.is_file():
        dest.unlink()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "не найдено"})


@app.route("/extra-photo-pool-file/<path:filename>", methods=["GET"])
def extra_photo_pool_file(filename):
    return send_from_directory(EXTRA_PHOTO_POOL_DIR, Path(filename).name)


@app.route("/settings/photo-uniq", methods=["POST"])
def settings_photo_uniq_save():
    data = request.get_json(silent=True)
    value = data.get("on") if isinstance(data, dict) else None
    if not isinstance(value, bool):
        return jsonify({"ok": False, "error": "Нужно true или false"}), 400
    with _SETTINGS_WRITE_LOCK:
        st = _load_onboarding_settings()
        st["photo_uniq"] = value
        _save_onboarding_settings(st)
    return jsonify({"ok": True, "on": value})


@app.route("/settings/extra-photo-count", methods=["POST"])
def settings_extra_photo_count_save():
    data = request.get_json(silent=True)
    value = data.get("count") if isinstance(data, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= EXTRA_PHOTO_MAX:
        return jsonify({"ok": False, "error": f"Нужно целое число от 0 до {EXTRA_PHOTO_MAX}"}), 400
    with _SETTINGS_WRITE_LOCK:
        s = _load_onboarding_settings()
        s["extra_photo_count"] = value
        _save_onboarding_settings(s)
    return jsonify({"ok": True, "count": value})


@app.route("/api/video-pool", methods=["GET"])
def api_video_pool_list():
    return jsonify({"files": _list_video_pool()})


@app.route("/settings/video-pool", methods=["POST"])
def settings_video_pool_upload():
    files = request.files.getlist("videos")
    added, skipped = 0, 0
    for f in files:
        if not f or not f.filename:
            continue
        suffix = Path(f.filename).suffix.lower()
        if suffix not in VIDEO_EXTS:
            skipped += 1
            continue
        dest_name = Path(f.filename).name
        dest = VIDEO_POOL_DIR / dest_name
        if dest.exists():
            dest = VIDEO_POOL_DIR / f"{uuid.uuid4().hex[:8]}_{dest_name}"
        f.save(dest)
        added += 1
    return jsonify({"ok": True, "added": added, "skipped": skipped, "total": len(_list_video_pool())})


@app.route("/settings/video-pool/<path:filename>", methods=["DELETE"])
def settings_video_pool_delete(filename):
    safe_name = Path(filename).name
    dest = VIDEO_POOL_DIR / safe_name
    if dest.exists() and dest.is_file():
        dest.unlink()
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "не найдено"})


# ---- Передаём ACCOUNTS в JS для пресетов ----
_orig_render = _render.__wrapped__ if hasattr(_render, '__wrapped__') else None

@app.after_request
def inject_accounts_js(response):
    if request.endpoint != "accounts_page" and response.content_type and 'text/html' in response.content_type:
        js = f'<script>window._ACCOUNTS={htmlsafe_json_dumps(ACCOUNTS, ensure_ascii=False)};</script>'
        data = response.get_data(as_text=True)
        data = data.replace('</body>', js + '</body>')
        response.set_data(data)
    return response


# ===================== JSON API для нового фронта =====================

@app.route("/api/accounts", methods=["GET"])
def api_accounts_list():
    """Список всех аккаунтов."""
    with ACCOUNTS_LOCK:
        accounts = {label: {**acc, "display_name": _account_display_name(acc)} for label, acc in ACCOUNTS.copy().items()}
    if request.args.get("include_traffik_id") == "1" and TRAFFIK_ROSTER.token:
        for label, account in accounts.items():
            account["traffik_account_ref"] = local_account_ref(label, TRAFFIK_ROSTER.token)
            account["traffik_profile_id"] = soft_profile_id(label, account, TRAFFIK_ROSTER.token)
    response = jsonify(accounts)
    response.cache_control.no_store = True
    return response


@app.route("/api/accounts/stats", methods=["GET"])
def api_accounts_stats():
    with ACCOUNTS_LOCK:
        stats = {
            label: {**{key: acc.get(key) or 0 for key in ACCOUNT_STAT_FIELDS},
                    "blocked": _account_is_blocked(acc), "display_name": _account_display_name(acc),
                    "onboarded": acc.get("onboarded") is True}
            for label, acc in ACCOUNTS.copy().items()
        }
    response = jsonify(stats)
    response.cache_control.no_store = True
    return response


@app.route("/api/accounts", methods=["POST"])
def api_accounts_add():
    """Добавить аккаунт через VK токен. JSON: {label, vk_token}"""
    import httpx
    data = request.get_json(force=True)
    label = (data.get("label") or "").strip()
    vk_token = (data.get("vk_token") or "").strip()
    if not label or not vk_token:
        return jsonify({"ok": False, "error": "need label and vk_token"})
    saved = _find_saved_account(vk_token=vk_token)
    if saved and _account_is_blocked(saved[1]):
        return jsonify(ok=False, error=ACCOUNT_BLOCKED_MESSAGE), 409
    try:
        resp = httpx.post(
            f"{tw.BASE}{AUTH_VK_PATH}",
            json={"provider": "vk", "token": vk_token},
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Content-Type": "application/json"},
            timeout=30,
        )
        if resp.status_code >= 400:
            return jsonify({"ok": False, "error": f"Статус {resp.status_code}: {resp.text[:300]}"})
        rd = resp.json()
        jwt_token = rd.get("accessToken", "")
        if not jwt_token:
            return jsonify({"ok": False, "error": "Нет accessToken в ответе"})
        user_name, user_id, moderation_status = "", "", None
        try:
            me_resp = httpx.get(
                f"{tw.BASE}{tw.API['me']}",
                headers={"User-Agent": tw.UA, "Accept": "application/json",
                         "Authorization": f"JWT {jwt_token}"},
                timeout=15,
            )
            if me_resp.status_code < 400:
                me = me_resp.json()
                user_name = me.get("name", "")
                user_id = str(me.get("id", ""))
                moderation_status = _profile_moderation_status(me)
        except Exception:
            pass
        account = {"vk_token": vk_token, "jwt": jwt_token,
                   "user_id": user_id, "name": user_name, "profile_name": _profile_name(user_name),
                   "moderation_status": moderation_status}
        with ACCOUNTS_LOCK:
            _save_accounts({**ACCOUNTS, label: account})
            ACCOUNTS[label] = account
        return jsonify({"ok": True, "jwt": jwt_token, "user_id": user_id, "name": user_name})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/accounts/<path:label>", methods=["DELETE"])
def api_accounts_remove(label):
    try:
        _remove_saved_account(label, preset=request.args.get("preset"))
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 409
    except OSError:
        app.logger.exception("Не удалось удалить анкету.")
        return jsonify(ok=False, error="Не удалось сохранить список аккаунтов."), 500
    return jsonify(ok=True)


@app.route("/api/accounts/profile-name", methods=["POST"])
def api_save_archived_profile_name():
    data = request.get_json(silent=True)
    label = data.get("label") if isinstance(data, dict) else None
    name = _profile_name(data.get("name")) if isinstance(data, dict) else ""
    if not isinstance(label, str) or not label or not name or len(name) > 120:
        return jsonify(ok=False, error="Укажи имя анкеты длиной до 120 символов."), 400
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return jsonify(ok=False, error="Аккаунт не найден."), 404
        if not _account_is_blocked(account):
            return jsonify(ok=False, error="Имя активной анкеты обновляется из Twinby."), 409
        try:
            _save_account_profile_name(label, account, name)
        except OSError:
            return jsonify(ok=False, error="Не удалось сохранить имя анкеты."), 500
    return jsonify(ok=True, name=name)


def _read_account_city(account: dict) -> str:
    city = account.get("city")
    if isinstance(city, str) and city.strip():
        return canonical_city_name(city.strip())
    token = account.get("jwt")
    if not isinstance(token, str) or not token:
        return ""
    client = _make_web_client(token, False, lambda _: None, proxy=account.get("proxy") or "")
    try:
        profile = client.call("GET", tw.API["me"])
    finally:
        client.http.close()
    if not isinstance(profile, dict) or "nameCity" not in profile:
        raise ValueError("Twinby не вернул город анкеты.")
    known_id, returned_id = account.get("user_id"), profile.get("id")
    if known_id and returned_id and str(known_id) != str(returned_id):
        raise ValueError("Twinby вернул другую анкету.")
    name = profile["nameCity"]
    if name is None:
        return ""
    if not isinstance(name, str):
        raise ValueError("Twinby вернул некорректный город анкеты.")
    return name.strip()


def _account_location_options(account: dict, city: str, peers: list[dict]) -> dict:
    points = _city_points(city)
    current = _account_point_name(account, city, points)
    occupied = {_account_point_name(other, city, points) for other in peers if other.get("city") == city}
    return {
        "city": city,
        "city_point": account.get("city_point"),
        "current_point": current,
        "points": [{**point, "current": point["name"] == current, "occupied": point["name"] in occupied}
                   for point in points],
    }


@app.route("/api/accounts/location", methods=["GET", "POST"])
def api_account_location():
    import random

    data = request.args if request.method == "GET" else request.get_json(silent=True)
    if data is None or (request.method == "POST" and not isinstance(data, dict)):
        return jsonify(ok=False, error="Некорректные данные локации."), 400
    label = data.get("label")
    if not isinstance(label, str) or not label:
        return jsonify(ok=False, error="Укажи аккаунт."), 400

    action = data.get("action")
    if request.method == "POST" and action not in ("point", "city"):
        return jsonify(ok=False, error="Выбери смену города или точки."), 400

    with CITY_ASSIGNMENT_LOCK:
        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            if account is None:
                return jsonify(ok=False, error="Аккаунт не найден."), 404
            if _account_is_blocked(account):
                return jsonify(ok=False, error=ACCOUNT_BLOCKED_MESSAGE), 409
            token = account.get("jwt")
            if not isinstance(token, str) or not token:
                return jsonify(ok=False, error="У аккаунта нет JWT."), 409
            proxy = account.get("proxy") or ""
            peers = [other.copy() for other in ACCOUNTS.copy().values()
                     if other is not account and other.get("preset") == account.get("preset")]

        try:
            city = _read_account_city(account)
            options = _account_location_options(account, city, peers)
            if request.method == "GET":
                return jsonify(ok=True, **options)
            if data.get("city") != city or data.get("current_point") != options["current_point"]:
                return jsonify(ok=False, error="Локация изменилась, выбери ещё раз.", location=options), 409

            if action == "point":
                point = next((point for point in _city_points(city) if point["name"] == data.get("point")), None)
                if point is None or point["name"] == options["current_point"]:
                    return jsonify(ok=False, error="Выбери другую точку текущего города."), 400
            else:
                selected = _load_onboarding_settings().get("cities") or []
                eligible = {name for name in selected if isinstance(name, str) and name in _CITY_BY_NAME}
                eligible.discard(city)
                eligible.difference_update(other["city"] for other in peers if isinstance(other.get("city"), str))
                for other in peers:
                    if not eligible:
                        break
                    if other.get("city"):
                        continue
                    if _account_is_blocked(other):
                        return jsonify(ok=False, error="Город одной из заблокированных анкет пресета неизвестен."), 409
                    eligible.discard(_read_account_city(other))
                if not eligible:
                    return jsonify(ok=False, error="В настройках нет свободного города для этого пресета."), 409
                city = min(eligible, key=lambda name: (-_CITY_BY_NAME[name]["population"], name))
                point = random.choice(_city_points(city))

            with ACCOUNTS_LOCK:
                if ACCOUNTS.get(label) is not account or account.get("jwt") != token or (account.get("proxy") or "") != proxy:
                    return jsonify(ok=False, error="Данные аккаунта изменились. Открой карточку ещё раз."), 409
            client = _make_web_client(token, False, lambda _: None, proxy=proxy)
            try:
                _write_account_location(client, label, account, city, point)
            finally:
                client.http.close()
        except _AccountBlockedError:
            return jsonify(ok=False, error=ACCOUNT_BLOCKED_MESSAGE), 409
        except _WebClientResponseError as exc:
            return jsonify(ok=False, error=f"Twinby вернул HTTP {exc.status_code}."), 502
        except httpx.TimeoutException:
            return jsonify(ok=False, error="Истекло время ожидания ответа Twinby."), 504
        except (httpx.RequestError, httpx.InvalidURL):
            return jsonify(ok=False, error="Не удалось подключиться к Twinby. Проверь сеть и прокси."), 502
        except ValueError:
            return jsonify(ok=False, error="Не удалось прочитать локацию из ответа Twinby."), 502
        except RuntimeError:
            return jsonify(ok=False, error="Не удалось обновить локацию анкеты."), 409
        except OSError:
            current = _account_location_options(account, account.get("city") or "", peers)
            return jsonify(ok=False, error="Не удалось записать локацию в accounts.json.", location=current), 500

        return jsonify(ok=True, location=_account_location_options(account, city, peers))


@app.route("/api/accounts/<label>/flags", methods=["POST"])
def api_accounts_set_flags(label):
    """Ручная верификация; Premium и почта поступают только из Traffik."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="Укажи статус анкеты."), 400
    if "premium" in data:
        return jsonify(ok=False, error="Премиум управляется в Traffik; Twinby показывает его статус."), 409
    updates = {key: data[key] for key in ("verified",) if key in data}
    if any(type(value) is not bool for value in updates.values()):
        return jsonify(ok=False, error="Ожидалось значение true или false."), 400

    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return jsonify(ok=False, error="Аккаунт не найден."), 404
        try:
            _save_accounts({**ACCOUNTS, label: {**account, **updates}})
        except OSError:
            return jsonify(ok=False, error="Не удалось сохранить статус анкеты."), 500
        account.update(updates)

    return jsonify(ok=True)


@app.route("/api/accounts/<label>/email-code", methods=["GET"])
def api_account_email_code(label):
    """Для анкет, зарегистрированных через Email+код: смотрит, не прислал ли Twinby
    НОВЫЙ код на эту же почту (например, когда заходишь на анкету заново с симулятора,
    чтобы пройти верификацию). Для "custom" (свой домен) письмо лежит в Gmail-ящике по
    catch-all, доступном только по IMAP; для остальных email_provider (mail.td,
    catchmail и т.п.) — у самого temp-mail сервиса, читается через _find_code_for_email
    по сохранённым token/password анкеты. Почта не "протухает" сама по себе — код
    читается по сохранённому адресу в любой момент, сколько бы времени ни прошло."""
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
    if account is None:
        return jsonify(ok=False, error="Аккаунт не найден."), 404
    email = (account or {}).get("email") or ""
    if not email:
        return jsonify(ok=False, error="У этой анкеты нет почты (регистрировалась не через Email+код)."), 400

    try:
        found = _find_code_for_email(email)
    except Exception as e:
        return jsonify(ok=False, error=f"Не удалось получить письма: {e}"), 502

    if found:
        return jsonify(ok=True, email=email, code=found["code"], subject=found.get("subject") or "",
                       received_at=found.get("received_at") or "")
    return jsonify(ok=True, email=email, code=None, note="Новых писем с кодом пока нет.")


# ---- Автопокупка VK-аккаунтов на govno.to ----
# Нужна переменная окружения GOVNO_API_TOKEN (API-токен магазина: права «список аккаунтов» + «покупка»).
# Необязательно: GOVNO_BUY_KEY (пароль от 12 символов) — если задан, все /api/govno/* требуют заголовок X-Govno-Key.
GOVNO_CONFIG_FILE = DATA_DIR / "govno_config.json"
GOVNO_LEDGER_FILE = DATA_DIR / "govno_ledger.json"
_GOVNO_BUYER = None
_GOVNO_BUYER_LOCK = threading.Lock()


def _govno_pool_add(entries: list[dict]) -> int:
    """Кладёт купленные аккаунты (id/pass/token) в пул VK-токенов так же, как форма в Настройках."""
    added = 0
    changed = False
    with ACCOUNTS_LOCK:
        existing = {entry.get("token") for entry in VK_POOL}
        pending_ids = {entry["id"] for entry in VK_POOL if entry.get("id") and not entry.get("used")}
        for item in entries:
            token = str(item.get("token") or "").strip()
            vk_id = str(item.get("id") or "").strip()
            if not token:
                continue
            if _find_saved_account(vk_token=token, vk_id=vk_id) is not None:
                continue
            if token in existing or (vk_id and vk_id in pending_ids):
                for old in VK_POOL:  # уже в пуле: только дописываем данные магазина
                    if old.get("token") == token:
                        if item.get("govno_id") and not old.get("govno_id"):
                            old["govno_id"] = item["govno_id"]
                            changed = True
                        if item.get("govno_price") and not old.get("govno_price"):
                            old["govno_price"] = item["govno_price"]
                            changed = True
                continue
            row = {"id": vk_id, "pass": str(item.get("pass") or ""), "token": token,
                   "used": False, "user_id": "", "name": "", "error": None}
            if item.get("govno_id"):
                row["govno_id"] = item["govno_id"]
            if item.get("govno_price"):
                row["govno_price"] = item["govno_price"]
            VK_POOL.append(row)
            existing.add(token)
            if vk_id:
                pending_ids.add(vk_id)
            added += 1
        if added or changed:
            _save_vk_pool(VK_POOL)
    return added


def _govno_resell_candidates() -> list[dict]:
    """Купленные в govno.to аккаунты, по которым регистрация в Twinby прошла успешно и перепродажа ещё не сделана."""
    with ACCOUNTS_LOCK:
        return [dict(e) for e in VK_POOL
                if e.get("govno_id") and e.get("used") and e.get("user_id") and not e.get("error")
                and not e.get("resold") and not e.get("resell_failed")]


def _govno_pool_mark(govno_id, **fields) -> None:
    with ACCOUNTS_LOCK:
        for entry in VK_POOL:
            if entry.get("govno_id") == govno_id:
                entry.update(fields)
        _save_vk_pool(VK_POOL)


def _govno_buyer() -> "govno_buyer.Buyer":
    global _GOVNO_BUYER
    with _GOVNO_BUYER_LOCK:
        if _GOVNO_BUYER is None:
            _GOVNO_BUYER = govno_buyer.Buyer(
                token=os.environ.get("GOVNO_API_TOKEN", "").strip(),
                config_path=GOVNO_CONFIG_FILE, ledger_path=GOVNO_LEDGER_FILE,
                pool_add=_govno_pool_add, pool_free=lambda: _vk_pool_stats()["available"],
                pool_resell_candidates=_govno_resell_candidates, pool_mark=_govno_pool_mark,
                today=_today_key_iso)
        return _GOVNO_BUYER


def _today_key_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _govno_gate():
    import hmac

    expected = os.environ.get("GOVNO_BUY_KEY", "").strip()
    if len(expected) < 12:
        return None  # ключ не задан — без пароля; защищают лимиты трат и пробный режим
    given = request.headers.get("X-Govno-Key", "")
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        return jsonify(ok=False, error="Неверный ключ покупки."), 401
    return None


def _govno_need_token():
    if not os.environ.get("GOVNO_API_TOKEN", "").strip():
        return jsonify(ok=False, error="Не задана переменная GOVNO_API_TOKEN."), 400
    return None


def _govno_boot() -> None:
    if os.environ.get("GOVNO_API_TOKEN", "").strip():
        _govno_buyer().start_auto()
        _govno_buyer().start_resell_loop()


@app.route("/api/govno/state", methods=["GET"])
def api_govno_state():
    denied = _govno_gate()
    if denied is not None:
        return denied
    buyer = _govno_buyer()
    today, total = buyer.ledger.totals(_today_key_iso())
    out = {"ok": True, "token_set": bool(os.environ.get("GOVNO_API_TOKEN", "").strip()),
           "config": buyer.config(), "pool": _vk_pool_stats(), "running": buyer.running,
           "log": list(buyer.log)[-25:], "ledger": buyer.ledger.recent(8),
           "spent_today": today, "spent_total": total,
           "resell_waiting": len(_govno_resell_candidates()),
           "resold": sum(1 for e in VK_POOL if e.get("resold"))}
    if request.args.get("remote") == "1" and out["token_set"]:
        try:
            client = govno_buyer.Client(os.environ["GOVNO_API_TOKEN"])
            try:
                out["balance"] = client.balance()
            finally:
                client.close()
        except govno_buyer.GovnoError as exc:
            out["balance_error"] = str(exc)
    return jsonify(out)


@app.route("/api/govno/config", methods=["POST"])
def api_govno_config():
    denied = _govno_gate()
    if denied is not None:
        return denied
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="Ожидался JSON."), 400
    try:
        cfg = _govno_buyer().save_config(data)
    except OSError:
        return jsonify(ok=False, error="Не удалось сохранить настройки."), 500
    return jsonify(ok=True, config=cfg)


@app.route("/api/govno/preview", methods=["POST"])
def api_govno_preview():
    """Только чтение: сколько аккаунтов подходит, цены самых дешёвых, сколько можно купить по лимитам."""
    denied = _govno_gate() or _govno_need_token()
    if denied is not None:
        return denied
    try:
        return jsonify(ok=True, **_govno_buyer().preview())
    except govno_buyer.GovnoError as exc:
        return jsonify(ok=False, error=str(exc)), 502


def _govno_background(label: str, func, *args) -> None:
    buyer = _govno_buyer()

    def work():
        try:
            func(*args)
        except govno_buyer.GovnoError as exc:
            buyer._say(f"{label}: {exc}")
        except Exception as exc:
            buyer._say(f"{label}: ошибка {type(exc).__name__}")

    threading.Thread(target=work, name="govno-" + label, daemon=True).start()


@app.route("/api/govno/buy", methods=["POST"])
def api_govno_buy():
    denied = _govno_gate() or _govno_need_token()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify(ok=False, error="Нужно подтверждение покупки."), 400
    buyer = _govno_buyer()
    if buyer.config()["dry_run"]:
        return jsonify(ok=False, error="Включён пробный режим — сними галку и сохрани настройки."), 400
    if buyer.running:
        return jsonify(ok=False, error="Покупка уже идёт."), 409
    try:
        want = max(1, min(100, int(data.get("count") or 0))) if data.get("count") else None
    except (TypeError, ValueError):
        want = None
    _govno_background("покупка", buyer.buy, want)
    return jsonify(ok=True, started=True)


@app.route("/api/govno/resell", methods=["POST"])
def api_govno_resell():
    denied = _govno_gate() or _govno_need_token()
    if denied is not None:
        return denied
    buyer = _govno_buyer()
    cfg = buyer.config()
    if not cfg["resell_enabled"]:
        return jsonify(ok=False, error="Включи перепродажу и сохрани настройки."), 400
    _govno_background("перепродажа", buyer.resell_sweep)
    return jsonify(ok=True, started=True)


@app.route("/api/govno/collect", methods=["POST"])
def api_govno_collect():
    denied = _govno_gate() or _govno_need_token()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    try:
        purchase_id = int(data.get("purchase_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="Нужен purchase_id."), 400
    buyer = _govno_buyer()
    if buyer.running:
        return jsonify(ok=False, error="Покупка уже идёт."), 409
    _govno_background("забрать", buyer.collect, purchase_id, bool(data.get("force")))
    return jsonify(ok=True, started=True)


# ---- Связь с TWINBY DOWNLOADER (эмуляторы BlueStacks) ----
# Включается переменной окружения TWINBY_DOWNLOADER_KEY (не короче 16 символов); без неё эндпоинты отвечают 404.
# Downloader шлёт ключ в заголовке X-Downloader-Key.
def _downloader_gate():
    import hmac

    expected = os.environ.get("TWINBY_DOWNLOADER_KEY", "").strip()
    if len(expected) < 16:
        return jsonify(ok=False, error="Связь с downloader не включена."), 404
    given = request.headers.get("X-Downloader-Key", "")
    if not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
        return jsonify(ok=False, error="Неверный ключ."), 401
    return None


@app.route("/api/debug/registration-log", methods=["GET"])
def api_debug_registration_log():
    """Отдаёт содержимое registration_id_log.jsonl (нужно читать с удалённого деплоя,
    где нет доступа к файловой системе напрямую). Защищено тем же ключом, что и downloader."""
    denied = _downloader_gate()
    if denied is not None:
        return denied
    try:
        raw = REGISTRATION_ID_LOG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw = ""
    entries = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except Exception:
            entries.append({"raw": line})
    return jsonify(ok=True, entries=entries)


def _phone_digits(value: object) -> str:
    return re.sub(r"\D", "", value) if isinstance(value, str) else ""


@app.route("/api/downloader/pending", methods=["GET"])
def api_downloader_pending():
    """Анкеты без верификации — их downloader раздаёт новым эмуляторам.
    Два вида логина: vk (номер+пароль, login_type="vk") и email (login_type="email",
    код на вход запрашивается самим приложением и читается через /api/downloader/email-code)."""
    denied = _downloader_gate()
    if denied is not None:
        return denied
    rows = []
    stats = {"total": 0, "unverified": 0, "no_vk_login": 0}

    def canonical(name: object) -> str:
        return (_preset_worker_name(name) or name) if isinstance(name, str) and name else ""

    preset_stats = {}
    for member in TRAFFIK_ROSTER.view().get("members", []):
        preset_stats.setdefault(member["name"], {"name": member["name"], "unverified": 0, "ready": 0, "total": 0})
    for saved_name in _load_presets():
        preset_stats.setdefault(canonical(saved_name), {"name": canonical(saved_name), "unverified": 0, "ready": 0, "total": 0})
    with ACCOUNTS_LOCK:
        items = [(label, account.copy()) for label, account in ACCOUNTS.items()]
    for label, account in items:
        phone, password = _phone_digits(account.get("vk_id")), account.get("vk_pass")
        email = (account.get("email") or "").strip()
        is_email_account = bool(email) and not phone
        stats["total"] += 1
        group = canonical(account.get("preset"))
        entry = preset_stats.setdefault(group or "—", {"name": group or "—", "unverified": 0, "ready": 0, "total": 0})
        entry["total"] += 1
        if account.get("verified") or account.get("dead") or _account_is_blocked(account):
            continue
        stats["unverified"] += 1
        entry["unverified"] += 1
        if not is_email_account and (len(phone) < 8 or not isinstance(password, str) or not password):
            stats["no_vk_login"] += 1
            continue
        entry["ready"] += 1
        birthday = profile_birthday(account.get("profile_birthday"))
        age = 0
        if birthday:
            born, today = datetime.fromisoformat(birthday).date(), datetime.now().date()
            age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
        row = {"label": label, "preset": group or "—",
               "name": account.get("profile_name") or account.get("name") or "",
               "age": age if 18 <= age <= 80 else 0}
        if is_email_account:
            row.update(login_type="email", email=email)
        else:
            row.update(login_type="vk", phone=phone, password=password)
        rows.append(row)
    presets = sorted(preset_stats.values(), key=lambda item: (-item["ready"], item["name"].casefold()))
    return jsonify(ok=True, accounts=rows, stats=stats, presets=presets)


@app.route("/api/downloader/verified", methods=["POST"])
def api_downloader_verified():
    """Downloader сообщает, что на эмуляторе верификация этого номера (или email-аккаунта) пройдена."""
    denied = _downloader_gate()
    if denied is not None:
        return denied
    data = request.get_json(silent=True)
    phones = data.get("phones") if isinstance(data, dict) else None
    if isinstance(data, dict) and isinstance(data.get("phone"), str):
        phones = [data["phone"]]
    wanted = {_phone_digits(item) for item in phones} if isinstance(phones, list) else set()
    wanted.discard("")
    emails = data.get("emails") if isinstance(data, dict) else None
    if isinstance(data, dict) and isinstance(data.get("email"), str):
        emails = [data["email"]]
    wanted_emails = {str(item).strip().lower() for item in emails} if isinstance(emails, list) else set()
    wanted_emails.discard("")
    if (not wanted and not wanted_emails) or len(wanted) + len(wanted_emails) > 200:
        return jsonify(ok=False, error="Укажи номер/email или список номеров/email."), 400
    with ACCOUNTS_LOCK:
        matched = [label for label, account in ACCOUNTS.items()
                   if _phone_digits(account.get("vk_id")) in wanted
                   or (account.get("email") or "").strip().lower() in wanted_emails]
        updated = {label: {**ACCOUNTS[label], "verified": True} for label in matched}
        if updated:
            try:
                _save_accounts({**ACCOUNTS, **updated})
            except OSError:
                return jsonify(ok=False, error="Не удалось сохранить статус анкет."), 500
            for label in updated:
                ACCOUNTS[label]["verified"] = True
    found_phones = {_phone_digits(ACCOUNTS[label].get("vk_id")) for label in matched}
    found_emails = {(ACCOUNTS[label].get("email") or "").strip().lower() for label in matched}
    unknown = sorted((wanted - found_phones) | (wanted_emails - found_emails))
    return jsonify(ok=True, updated=len(matched), unknown=unknown)


@app.route("/api/downloader/dead", methods=["POST"])
def api_downloader_dead():
    """Downloader сообщает, что аккаунт забанен (экран Twinby с Account ID/Log out/
    Support вместо обычного профиля) — помечаем мёртвым, чтобы больше не раздавать."""
    denied = _downloader_gate()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    phone = _phone_digits(data.get("phone")) if isinstance(data, dict) else ""
    email = str(data.get("email") or "").strip().lower() if isinstance(data, dict) else ""
    reason = str(data.get("reason") or "заблокирован (Twinby)")[:200]
    if not phone and not email:
        return jsonify(ok=False, error="Укажи номер или email."), 400
    with ACCOUNTS_LOCK:
        matched = [label for label, account in ACCOUNTS.items()
                   if (phone and _phone_digits(account.get("vk_id")) == phone)
                   or (email and (account.get("email") or "").strip().lower() == email)]
        if matched:
            for label in matched:
                _mark_account_dead(label, reason, lambda *_a, **_k: None)
    return jsonify(ok=True, updated=len(matched))


@app.route("/api/downloader/email-code", methods=["POST"])
def api_downloader_email_code():
    """Downloader уже запустил отправку кода входа на email в самом приложении — тут
    читаем почтовый ящик и отдаём код: "custom" (свой домен) — тот же IMAP catch-all,
    что и при регистрации, остальные email_provider (mail.td, catchmail и т.п.) — у
    самого temp-mail сервиса, по сохранённым у анкеты token/password (см.
    _find_code_for_email). JSON: {email: str, timeout?: float (сек, по умолчанию 170)}."""
    denied = _downloader_gate()
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip()
    if not email or "@" not in email:
        return jsonify(ok=False, error="Укажи email."), 400
    try:
        timeout = float(data.get("timeout") or 170.0)
    except (TypeError, ValueError):
        timeout = 170.0
    timeout = max(10.0, min(timeout, 280.0))
    try:
        found = _find_code_for_email(email, timeout=timeout)
    except Exception as exc:
        return jsonify(ok=False, error=str(exc)), 502
    if not found or not found.get("code"):
        return jsonify(ok=False, error="Код не пришёл за отведённое время."), 504
    return jsonify(ok=True, code=found["code"], email=email)


def _check_account_onboarding_status(label: str, account: dict) -> dict:
    """Сверяет локальный статус онбординга с профилем в Twinby. Общая логика для
    одиночной кнопки «Проверить статус» в карточке анкеты и кнопки «Проверить
    статус у всех» в пресете. Возвращает dict с ключом 'status' — HTTP-код для
    одиночного роута; массовая проверка смотрит только на ok/blocked/onboarded."""
    with ACCOUNTS_LOCK:
        if _account_is_blocked(account):
            return {"ok": False, "blocked": True, "error": ACCOUNT_BLOCKED_MESSAGE, "status": 409}
        before = account.copy()

    token = before.get("jwt")
    if not isinstance(token, str) or not token:
        return {"ok": False, "error": "У аккаунта нет JWT.", "status": 409}
    proxy = before.get("proxy") or ""
    if not isinstance(proxy, str):
        return {"ok": False, "error": "В аккаунте сохранён некорректный прокси.", "status": 409}

    try:
        with httpx.Client(
            base_url=tw.BASE, timeout=15, proxy=_normalize_proxy(proxy) or None,
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Authorization": f"{tw.AUTH_SCHEME} {token}", **tw.ORIGIN_HEADERS},
        ) as client:
            response = client.get(tw.API["me"])
            response.raise_for_status()
    except httpx.TimeoutException:
        return {"ok": False, "error": "Истекло время ожидания ответа Twinby. Попробуй ещё раз.", "status": 504}
    except httpx.HTTPStatusError as exc:
        return {"ok": False, "error": f"Twinby вернул HTTP {exc.response.status_code}.", "status": 502}
    except (httpx.RequestError, httpx.InvalidURL, ImportError, ValueError):
        return {"ok": False, "error": "Не удалось подключиться к Twinby. Проверь сеть и прокси аккаунта.", "status": 502}

    try:
        profile = response.json()
    except ValueError:
        profile = None
    if not isinstance(profile, dict):
        return {"ok": False, "error": "В ответе Twinby нет статуса онбординга.", "status": 502}

    saved_id, returned_id = before.get("user_id"), profile.get("id")
    if saved_id and returned_id and str(saved_id) != str(returned_id):
        return {"ok": False, "error": "Twinby вернул профиль другого аккаунта.", "status": 409}

    with ACCOUNTS_LOCK:
        if ACCOUNTS.get(label) is not account or any(
            account.get(key) != before.get(key)
            for key in ("jwt", "proxy", "user_id", "onboarded", "onboard_error")
        ):
            return {"ok": False, "error": "Данные аккаунта изменились. Проверь статус снова.", "status": 409}
        _record_account_profile(label, account, token, profile, before.get("profile_name"))
        if _account_is_blocked(account):
            return {"ok": False, "blocked": True, "error": ACCOUNT_BLOCKED_MESSAGE, "status": 409}
        onboarded = profile.get("onboardingCompleted")
        if not isinstance(onboarded, bool):
            return {"ok": False, "error": "В ответе Twinby нет статуса онбординга.", "status": 502}
        if account.get("onboarded") is not onboarded or account.get("onboard_error"):
            update = {"onboarded": onboarded, "onboard_error": ""}
            try:
                _save_accounts({**ACCOUNTS, label: {**account, **update}})
            except OSError:
                return {"ok": False, "error": "Не удалось сохранить статус аккаунта.", "status": 500}
            account.update(update)
    return {"ok": True, "onboarded": onboarded, "name": _account_display_name(account), "status": 200}


@app.route("/api/accounts/onboarding-status", methods=["POST"])
def api_accounts_check_onboarding():
    data = request.get_json(silent=True)
    label = data.get("label") if isinstance(data, dict) else None
    if not isinstance(label, str) or not label:
        return jsonify(ok=False, error="Укажи аккаунт."), 400
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
    if account is None:
        return jsonify(ok=False, error="Аккаунт не найден."), 404
    result = _check_account_onboarding_status(label, account)
    status = result.pop("status")
    return jsonify(result), status


@app.get("/api/debug/incoming-likes")
def api_debug_incoming_likes():
    """Диагностика (временная): сколько реальных входящих лайков видно у одного
    аккаунта через GET /api/dating/action/incoming/, плюс moderationStatus/
    onboardingCompleted/isPremium/verified из GET /me. Ничего не меняет на Twinby."""
    label = request.args.get("label", "").strip()
    if not label:
        return jsonify(ok=False, error="Укажи ?label=."), 400
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
    if account is None:
        return jsonify(ok=False, error="Аккаунт не найден."), 404
    token = account.get("jwt") or ""
    if not token:
        return jsonify(ok=False, error="У аккаунта нет JWT."), 409
    try:
        client = _make_web_client(token, False, lambda _msg: None, proxy=account.get("proxy") or "")
    except _AccountBlockedError as exc:
        return jsonify(ok=False, error=str(exc)), 409
    try:
        me = client.call("GET", tw.API["me"])
        incoming = client.call("GET", INCOMING_LIKES_PATH)
    except (_WebClientResponseError, httpx.RequestError) as exc:
        return jsonify(ok=False, error=str(exc)), 502
    finally:
        client.http.close()
    me_keys = ("city", "nameCity", "location", "moderationStatus", "onboardingCompleted", "isPremium", "verified",
               "dateJoined", "birthday", "gender", "targetId", "height", "about")
    results = incoming.get("results") if isinstance(incoming, dict) else None
    likers = [{k: item.get("user", {}).get(k) for k in ("name", "isPremium", "online", "distance", "compatibility")}
              for item in results] if isinstance(results, list) else []
    return jsonify(ok=True,
                   me={k: me.get(k) for k in me_keys} if isinstance(me, dict) else me,
                   incoming_count=incoming.get("count") if isinstance(incoming, dict) else incoming,
                   likers=likers,
                   local_city=account.get("city"), local_city_point=account.get("city_point"),
                   local_city_id=account.get("city_id"))


@app.post("/api/presets/check-status")
def api_preset_check_status():
    """Кнопка «Проверить статус у всех»: та же сверка с Twinby, что и одиночная
    кнопка «Проверить статус», сразу для всех ещё активных анкет пресета — ловит
    анкеты, которых Twinby заблокировал уже после регистрации."""
    from concurrent.futures import ThreadPoolExecutor

    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400
    if preset not in _load_presets() and not _preset_worker_name(preset):
        return jsonify(ok=False, error="Пресет не найден."), 404

    accounts, _, _ = _preset_job_accounts(preset)
    with ACCOUNTS_LOCK:
        targets = [(label, ACCOUNTS[label]) for label, _ in accounts]
    if not targets:
        return jsonify(ok=True, checked=0, onboarded=0, newly_blocked=[], errors=0)

    def worker(item):
        label, account = item
        return label, _check_account_onboarding_status(label, account)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, targets))

    onboarded_count = 0
    newly_blocked = []
    errors = 0
    for label, res in results:
        if res.get("blocked"):
            newly_blocked.append(label)
            continue
        if not res.get("ok"):
            errors += 1
            continue
        if res.get("onboarded"):
            onboarded_count += 1

    return jsonify(ok=True, checked=len(targets), onboarded=onboarded_count,
                   newly_blocked=newly_blocked, errors=errors)


def _fix_account_location(label: str, account: dict) -> dict:
    """Пере-отправляет location уже назначенной city_point этого аккаунта —
    с правильным порядком координат (POINT(lat lon); ПОДТВЕРЖДЕНО дампом 2026-12-30
    через get_closer_city/: Twinby не следует конвенции WKT/PostGIS POINT(lon lat),
    а ждёт POINT(lat lon) — POINT(lon lat) резолвился в город в сотнях км от нужного).
    Нужно для анкет, зарегистрированных до этого фикса (см. _write_account_location)."""
    point = account.get("city_point")
    city = account.get("city")
    token = account.get("jwt") or ""
    if not isinstance(point, dict) or point.get("lat") is None or point.get("lon") is None:
        return {"ok": False, "skipped": True, "error": "нет сохранённой точки"}
    if not city or not token:
        return {"ok": False, "skipped": True, "error": "нет города/JWT"}
    if _account_is_blocked(account):
        return {"ok": False, "skipped": True, "error": ACCOUNT_BLOCKED_MESSAGE}

    log_lines: list[str] = []

    def tee(message):
        log_lines.append(str(message))

    def send(jwt_token: str) -> None:
        client = _make_web_client(jwt_token, False, tee)
        _write_account_location(client, label, account, city, point, tee=tee)

    try:
        send(token)
    except Exception as exc:
        message = str(exc)
        if not _is_token_expired_error(message):
            return {"ok": False, "error": message, "log": log_lines}
        if not _refresh_account_jwt(label, tee):
            return {"ok": False, "error": message, "log": log_lines}
        with ACCOUNTS_LOCK:
            refreshed = ACCOUNTS.get(label)
            new_token = refreshed.get("jwt") if refreshed else ""
        if not new_token:
            return {"ok": False, "error": "нет JWT после обновления", "log": log_lines}
        try:
            send(new_token)
        except Exception as exc2:
            return {"ok": False, "error": str(exc2), "log": log_lines}
    return {"ok": True, "log": log_lines}


@app.post("/api/presets/fix-locations")
def api_preset_fix_locations():
    """Кнопка «Исправить геопозицию у всех»: пере-PATCHит location уже
    зарегистрированных анкет пресета в их же город/точку, но с правильным
    порядком координат (POINT(lat lon), см. _fix_account_location) — чтобы фикс
    применился и к анкетам, зарегистрированным ДО него, а не только к новым."""
    from concurrent.futures import ThreadPoolExecutor

    data = request.get_json(silent=True)
    preset = data.get("preset") if isinstance(data, dict) else None
    if not isinstance(preset, str) or not preset:
        return jsonify(ok=False, error="Укажи пресет."), 400
    if preset not in _load_presets() and not _preset_worker_name(preset):
        return jsonify(ok=False, error="Пресет не найден."), 404

    accounts, _, _ = _preset_job_accounts(preset)
    with ACCOUNTS_LOCK:
        targets = [(label, ACCOUNTS[label]) for label, _ in accounts]
    if not targets:
        return jsonify(ok=True, fixed=0, skipped=0, errors=0, checked=0)

    def worker(item):
        label, account = item
        result = _fix_account_location(label, account)
        result["label"] = label
        return result

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(worker, targets))

    fixed = sum(1 for r in results if r.get("ok"))
    skipped = sum(1 for r in results if r.get("skipped"))
    failed = [r for r in results if not r.get("ok") and not r.get("skipped")]
    sample_errors = [f"{r['label']}: {r.get('error', '')}" for r in failed[:3]]
    return jsonify(ok=True, fixed=fixed, skipped=skipped, errors=len(failed), checked=len(targets),
                   sample_errors=sample_errors)


REDO_JOBS_LOCK = threading.Lock()
REDO_JOBS: dict[str, dict] = {}


def _store_redo_result(label: str, onboard_ok: bool, onboard_error: str,
                       video_ok: bool, city_name, settings: dict) -> None:
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return
        account["onboarded"] = onboard_ok
        account["onboard_error"] = onboard_error
        if city_name:
            account["city"] = city_name
        if onboard_ok:
            account["video_verified"] = video_ok
            settings_name = (settings.get("name") or "").strip()
            if settings_name:
                account["name"] = settings_name
                account["profile_name"] = _profile_name(settings_name)
            account["profile_birthday"] = profile_birthday(settings.get("birthday"))
        _save_accounts(ACCOUNTS)


def _redo_onboarding_worker(label: str, job: dict) -> None:
    """Новый прокси и полный онбординг для уже сохранённого аккаунта."""
    def tee(message):
        with REDO_JOBS_LOCK:
            job["log"].append(str(message))

    settings = dict(DEFAULTS)
    try:
        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            if account is None:
                job["error"] = "Аккаунт не найден."
                return
            token = account.get("jwt") or ""
            current_proxy = account.get("proxy") or ""
            preset = account.get("preset") or None
        if not isinstance(token, str) or not token:
            job["error"] = "У аккаунта нет JWT."
            return
        if _check_account_blocked(label, account):
            job["error"] = ACCOUNT_BLOCKED_MESSAGE
            return

        proxy = _pick_replacement_proxy(current_proxy if isinstance(current_proxy, str) else "")
        if not proxy:
            job["error"] = "В пуле нет прокси. Добавь прокси во вкладке «Настройки»."
            return
        proxy_label = proxy.split("@")[-1] if "@" in proxy else proxy
        job["proxy"] = proxy_label
        tee(f"новый прокси: {proxy_label}")

        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            if account is None or (account.get("jwt") or "") != token:
                job["error"] = "Данные аккаунта изменились. Открой его ещё раз."
                return
            account["proxy"] = proxy
            account["onboard_error"] = ""
            _save_accounts(ACCOUNTS)

        settings.update(_load_onboarding_settings())

        feed_filter = _preset_onboarding_filter(_load_presets().get(preset) or {})

        def run(jwt_token: str) -> dict:
            client = _make_web_client(jwt_token, False, tee, proxy=proxy)
            return _run_full_onboarding(client, settings, tee, preset=preset,
                                        label=label, feed_filter=feed_filter)

        try:
            result = run(token)
        except Exception as exc:
            message = str(exc)
            if not _is_token_expired_error(message):
                _store_redo_result(label, False, message, False, None, settings)
                job["error"] = message
                return
            tee("JWT истёк, обновляю через сохранённый VK-токен")
            if not _refresh_account_jwt(label, tee):
                _store_redo_result(label, False, message, False, None, settings)
                job["error"] = message
                return
            with ACCOUNTS_LOCK:
                account = ACCOUNTS.get(label)
                if account is None:
                    job["error"] = "Аккаунт не найден."
                    return
                account["proxy"] = proxy
                token = account.get("jwt") or ""
                _save_accounts(ACCOUNTS)
            try:
                result = run(token)
            except Exception as exc:
                message = str(exc)
                _store_redo_result(label, False, message, False, None, settings)
                job["error"] = message
                return

        onboard_ok = bool(result.get("ok"))
        onboard_error = "" if onboard_ok else (result.get("error") or "Онбординг не завершился.")
        video_ok = bool(result.get("video_verified"))
        city_name = result.get("city")
        _store_redo_result(label, onboard_ok, onboard_error, video_ok, city_name,
                           {**settings, "birthday": result.get("birthday") or settings.get("birthday")})
        job["onboarded"] = onboard_ok
        job["error"] = onboard_error
        job["video_verified"] = video_ok
        job["city"] = city_name or ""
        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            job["name"] = _account_display_name(account) if account else ""
    except Exception as exc:
        job["error"] = str(exc)
        try:
            _store_redo_result(label, False, str(exc), False, None, settings)
        except Exception:
            pass
    finally:
        with REDO_JOBS_LOCK:
            job["running"] = False


def _redo_job_payload(job: dict | None, label: str = "") -> dict:
    """Снимок задачи. Вызывать только под REDO_JOBS_LOCK, если job не None."""
    if not job:
        return {"ok": True, "running": False, "log": [], "onboarded": False, "error": "",
                "proxy": "", "city": "", "name": "", "video_verified": False}
    return {
        "ok": True,
        "running": bool(job["running"]),
        "log": list(job["log"]),
        "onboarded": bool(job.get("onboarded")),
        "error": job.get("error") or "",
        "proxy": job.get("proxy") or "",
        "city": job.get("city") or "",
        "city_point": (ACCOUNTS.get(label) or {}).get("city_point"),
        "name": job.get("name") or "",
        "video_verified": bool(job.get("video_verified")),
    }


@app.route("/api/accounts/redo-onboarding", methods=["GET", "POST"])
def api_accounts_redo_onboarding():
    """Меняет прокси и заново проходит онбординг уже сохранённого аккаунта.
    POST запускает задачу, GET отдаёт её статус и лог."""
    if request.method == "GET":
        label = (request.args.get("label") or "").strip()
        if not label:
            return jsonify(ok=False, error="Укажи аккаунт."), 400
        with REDO_JOBS_LOCK:
            return jsonify(_redo_job_payload(REDO_JOBS.get(label), label))

    data = request.get_json(silent=True) or {}
    label = data.get("label") if isinstance(data, dict) else None
    if not isinstance(label, str) or not label.strip():
        return jsonify(ok=False, error="Укажи аккаунт."), 400
    label = label.strip()

    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return jsonify(ok=False, error="Аккаунт не найден."), 404
        if _account_is_blocked(account):
            return jsonify(ok=False, blocked=True, error=ACCOUNT_BLOCKED_MESSAGE), 409
        if not account.get("jwt"):
            return jsonify(ok=False, error="У аккаунта нет JWT."), 409

    with REDO_JOBS_LOCK:
        current = REDO_JOBS.get(label)
        if current and current.get("running"):
            return jsonify(ok=True, running=True)
        job = {
            "running": True,
            "log": [],
            "onboarded": False,
            "error": "",
            "proxy": "",
            "city": "",
            "name": "",
            "video_verified": False,
        }
        REDO_JOBS[label] = job

    threading.Thread(target=_redo_onboarding_worker, args=(label, job), daemon=True).start()
    return jsonify(ok=True, running=True)


REDO_VIDEO_JOBS_LOCK = threading.Lock()
REDO_VIDEO_JOBS: dict[str, dict] = {}


def _redo_video_worker(label: str, job: dict) -> None:
    """Только видео-верификация уже онбордченного аккаунта: тот же прокси, тот
    же JWT, без полного онбординга заново — перебирает video_pool/ так же,
    как это делает _run_full_onboarding_once (_try_random_video, до 3 попыток)."""
    def tee(message):
        with REDO_VIDEO_JOBS_LOCK:
            job["log"].append(str(message))

    try:
        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            if account is None:
                job["error"] = "Аккаунт не найден."
                return
            token = account.get("jwt") or ""
            proxy = account.get("proxy") or ""
        if not isinstance(token, str) or not token:
            job["error"] = "У аккаунта нет JWT."
            return
        if _check_account_blocked(label, account):
            job["error"] = ACCOUNT_BLOCKED_MESSAGE
            return

        def run(jwt_token: str) -> bool:
            client = _make_web_client(jwt_token, False, tee, proxy=proxy)
            return _try_random_video(client, tee, max_attempts=3)

        try:
            video_ok = run(token)
        except Exception as exc:
            message = str(exc)
            if not _is_token_expired_error(message):
                job["error"] = message
                return
            tee("JWT истёк, обновляю через сохранённый VK-токен")
            if not _refresh_account_jwt(label, tee):
                job["error"] = message
                return
            with ACCOUNTS_LOCK:
                account = ACCOUNTS.get(label)
                if account is None:
                    job["error"] = "Аккаунт не найден."
                    return
                token = account.get("jwt") or ""
            try:
                video_ok = run(token)
            except Exception as exc:
                job["error"] = str(exc)
                return

        with ACCOUNTS_LOCK:
            account = ACCOUNTS.get(label)
            if account is not None:
                account["video_verified"] = video_ok
                _save_accounts(ACCOUNTS)
        job["video_verified"] = video_ok
    except Exception as exc:
        job["error"] = str(exc)
    finally:
        with REDO_VIDEO_JOBS_LOCK:
            job["running"] = False


def _redo_video_job_payload(job: dict | None) -> dict:
    """Снимок задачи. Вызывать только под REDO_VIDEO_JOBS_LOCK, если job не None."""
    if not job:
        return {"ok": True, "running": False, "log": [], "error": "", "video_verified": False}
    return {
        "ok": True,
        "running": bool(job["running"]),
        "log": list(job["log"]),
        "error": job.get("error") or "",
        "video_verified": bool(job.get("video_verified")),
    }


@app.route("/api/accounts/redo-video", methods=["GET", "POST"])
def api_accounts_redo_video():
    """Перепроходит только видео-верификацию (video_pool/, без смены прокси и
    без полного онбординга заново) для уже сохранённого аккаунта.
    POST запускает задачу, GET отдаёт её статус и лог."""
    if request.method == "GET":
        label = (request.args.get("label") or "").strip()
        if not label:
            return jsonify(ok=False, error="Укажи аккаунт."), 400
        with REDO_VIDEO_JOBS_LOCK:
            return jsonify(_redo_video_job_payload(REDO_VIDEO_JOBS.get(label)))

    data = request.get_json(silent=True) or {}
    label = data.get("label") if isinstance(data, dict) else None
    if not isinstance(label, str) or not label.strip():
        return jsonify(ok=False, error="Укажи аккаунт."), 400
    label = label.strip()

    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return jsonify(ok=False, error="Аккаунт не найден."), 404
        if _account_is_blocked(account):
            return jsonify(ok=False, blocked=True, error=ACCOUNT_BLOCKED_MESSAGE), 409
        if not account.get("jwt"):
            return jsonify(ok=False, error="У аккаунта нет JWT."), 409

    with REDO_VIDEO_JOBS_LOCK:
        current = REDO_VIDEO_JOBS.get(label)
        if current and current.get("running"):
            return jsonify(ok=True, running=True)
        job = {"running": True, "log": [], "error": "", "video_verified": False}
        REDO_VIDEO_JOBS[label] = job

    threading.Thread(target=_redo_video_worker, args=(label, job), daemon=True).start()
    return jsonify(ok=True, running=True)


# ---- Массовое лайканье по пресету. -----------------------------------------
LIKE_COOLDOWN_SEC = 20 * 60
LIKE_FEED_RECHECK_SEC = 10
LIKE_FEED_RECHECK_MAX_SEC = 60
LIKE_MAX_NO_PROGRESS_BATCHES = 10
LIKE_NETWORK_RETRY_SEC = 5
LIKE_NETWORK_RETRY_MAX_SEC = 120
LIKE_CONFLICT_DEFER_SEC = 60
LIKE_CONFLICTS_BEFORE_RELOAD = 3
LIKE_SKIPPED_BATCH_PAUSE_SEC = 1
LIKE_LOG_MAX_LINES = 3000
LIKE_PARALLEL_MAX = 8


def _pick_replacement_city(settings: dict, preset: str | None, account: dict) -> tuple[str, dict] | None:
    """Свободный город из пула настроек: не текущий, не бывший у анкеты раньше и не занятый другой анкетой пресета."""
    import random

    pool = [name for name in dict.fromkeys(settings.get("cities") or [])
            if isinstance(name, str) and name in _CITY_BY_NAME]
    history = {canonical_city_name(name) for name in (account.get("city_history") or []) if isinstance(name, str)}
    current = account.get("city")
    if isinstance(current, str) and current:
        history.add(canonical_city_name(current))
    taken = {canonical_city_name(other["city"]) for other in ACCOUNTS.copy().values()
             if other is not account and preset and other.get("preset") == preset
             and isinstance(other.get("city"), str) and other["city"]}
    eligible = [name for name in pool if name not in history and name not in taken]
    if not eligible:
        return None
    city = min(eligible, key=lambda name: (-_CITY_BY_NAME[name]["population"], name))
    points = _city_points(city) or [dict(name=city, lat=_CITY_BY_NAME[city]["lat"], lon=_CITY_BY_NAME[city]["lon"])]
    return city, random.choice(points)


def _preset_auto_city_after(preset_cfg: dict) -> int:
    """0 — смена города выключена, иначе число пустых проверок ленты до смены."""
    if str(preset_cfg.get("like_auto_city", "0")).strip().lower() not in ("1", "true", "on"):
        return 0
    try:
        value = int(float(preset_cfg.get("like_auto_city_after", 5)))
    except (TypeError, ValueError):
        value = 5
    return max(2, min(60, value))


def _is_transient_like_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx.RequestError):
        return True
    if isinstance(exc, _WebClientResponseError):
        status = exc.status_code
        return status == 408 or (type(status) is int and status >= 500)
    return False


def _preset_like_parallel(preset_cfg: dict) -> int:
    """Сколько лайков одна анкета шлёт одновременно (1..LIKE_PARALLEL_MAX)."""
    try:
        value = int(float(preset_cfg.get("like_parallel", 1)))
    except (TypeError, ValueError):
        value = 1
    return max(1, min(LIKE_PARALLEL_MAX, value))

LIKE_JOBS_LOCK = threading.Lock()
LIKE_JOBS: dict[str, dict] = {}  # preset -> {"running","stop_event","log","accounts"}


def _preset_job_accounts(preset: str) -> tuple[list[tuple[str, int]], list[str], list[str]]:
    with ACCOUNTS_LOCK:
        accounts = [(label, acc.copy()) for label, acc in ACCOUNTS.items() if _same_preset_group(acc.get("preset"), preset)]
    active, dead, blocked = [], [], []
    for label, acc in accounts:
        number = acc["preset_number"]
        if _account_is_blocked(acc):
            blocked.append(f"№{number}")
        elif acc.get("dead"):
            dead.append(f"№{number}")
        elif acc.get("jwt"):
            active.append((label, number))
    return active, dead, blocked


# Единая точка запуска фоновых пресет-задач (лайкинг/рассылка) — заодно тут просто
# тикает таймер активности на весь срок run(*args), без какого-либо вывода:
# по завершении прибавляет прошедшее время в дневную статистику пресета
# ({preset}.{kind}_active_sec в DAILY_STATS_FILE). preset — всегда args[0].
_JOB_KIND_BY_RUNNER = {
    "_run_preset_like_job": "like",
    "_run_preset_broadcast_job": "broadcast",
    "_run_preset_like_incoming_job": "like_incoming",
}


def _run_job(job: dict, lock, run, *args) -> None:
    kind = _JOB_KIND_BY_RUNNER.get(getattr(run, "__name__", ""))
    preset = args[0] if args else None
    started = time.monotonic()
    error = None
    if kind:
        _mark_activity()
        TRAFFIK_WORK.job_started()
        if kind == "broadcast" and preset:
            _notify_traffic_started(preset)
    try:
        run(*args)
    except Exception as exc:
        error = str(exc)
        job["log"].append(f"Ошибка фоновой задачи: {exc}")
    finally:
        with lock:
            job["running"] = False
        if kind:
            TRAFFIK_WORK.job_finished()
            elapsed = time.monotonic() - started
            if elapsed > 0:
                _bump_daily_stat(preset, f"{kind}_active_sec", elapsed)
            if kind == "broadcast":
                if error:
                    TELEGRAM_BOT.send(f"Рассылка «{preset}» упала с ошибкой: {error}")
                else:
                    TELEGRAM_BOT.send(f"Рассылка «{preset}» завершена за {_format_hms(elapsed)}.")


def _preset_job_status(jobs: dict, lock):
    preset = request.args.get("preset", "").strip()
    cursor = request.args.get("after", type=int)
    job_id = request.args.get("job_id", "")
    with lock:
        job = jobs.get(preset)
        server_now_ms = time.time_ns() // 1_000_000
        if not job:
            return jsonify(ok=True, running=False, log=[], accounts={},
                           job_id="", next_cursor=0, has_more=False, server_now_ms=server_now_ms)
        offset = job.get("log_offset", 0)
        total = offset + len(job["log"])
        if cursor is None:
            start = max(offset, total - 300)
        else:
            start = min(total, max(offset, cursor)) if job_id == job["id"] else offset
        end = min(total, start + 300)
        return jsonify(ok=True, running=job["running"], log=job["log"][start - offset:end - offset],
                       accounts=job["accounts"], job_id=job["id"],
                       next_cursor=end, has_more=end < total, server_now_ms=server_now_ms)


def _is_token_expired_error(msg: str) -> bool:
    low = msg.lower()
    return "token_expired" in low or ("401" in msg and "expired" in low)


def _is_auth_rejected_error(err: str) -> bool:
    """Отличает подтверждённый отказ АУТЕНТИФИКАЦИИ от Twinby (сервер явно
    вернул 4xx на сам обмен VK-токена на JWT — статус "статус 4.." из
    _register_vk_token) от транзитных сетевых сбоев ("сетевая ошибка: ...",
    SSL/timeout/прокси) или 5xx сервера. Используется только чтобы пометить
    аккаунт как "мёртвый" и больше не дёргать его зря — НЕ утверждает, что
    причина именно бан (может быть и то, что VK-токен одноразовый и уже
    использован — обе версии подтверждённым трафиком не различить, но для
    практической цели "хватит пытаться" это не важно)."""
    err = err or ""
    return err.startswith("статус 4")


def _mark_account_dead(label: str, reason: str, tee) -> None:
    acc = ACCOUNTS.get(label)
    if not acc:
        return
    acc["dead"] = True
    acc["dead_reason"] = reason
    _save_accounts(ACCOUNTS)
    tee(f"аккаунт помечен как мёртвый (больше не будет пытаться): {reason}")


def _refresh_account_jwt(label: str, tee, *, expected_token: str | None = None,
                         raise_connection_error: bool = False) -> bool:
    """Обменивает сохранённый VK-токен после истечения JWT."""
    with ACCOUNTS_LOCK:
        lock = ACCOUNT_REFRESH_LOCKS.setdefault(label, threading.Lock())
    with lock:
        acc = ACCOUNTS.get(label)
        if acc and (_account_is_blocked(acc) or (expected_token is not None and acc.get("dead"))):
            return False
        previous_token = acc.get("jwt") if acc else None
        if expected_token is not None and previous_token and previous_token != expected_token:
            return True
        if not acc or not acc.get("vk_token"):
            tee("обновить JWT нечем — нет сохранённого vk_token")
            return False
        previous_name = acc.get("profile_name")
        r = _register_vk_token(acc["vk_token"], proxy=acc.get("proxy", ""),
                               raise_connection_error=raise_connection_error)
        with ACCOUNTS_LOCK:
            if ACCOUNTS.get(label) is not acc or _account_is_blocked(acc):
                return False
            if acc.get("jwt") != previous_token:
                return bool(acc.get("jwt"))
            if not r.get("ok"):
                err = r.get("error") or ""
                tee(f"не удалось обновить JWT повторным VK-обменом: {err}")
                if _is_auth_rejected_error(err):
                    _mark_account_dead(label, err, tee)
                return False
            _record_account_profile(label, acc, previous_token, {
                "id": r.get("user_id"), "name": r.get("name"), "moderationStatus": r.get("moderation_status"),
            }, previous_name)
            if _account_is_blocked(acc) or r.get("moderation_status") == ACCOUNT_MODERATION_BLOCKED:
                tee(ACCOUNT_BLOCKED_MESSAGE)
                return False
            _save_accounts({**ACCOUNTS, label: {**acc, "jwt": r["jwt"]}})
            acc["jwt"] = r["jwt"]
        tee("JWT обновлён (повторный обмен сохранённого VK-токена)")
        return True


def _web_error_payload(error: _WebClientResponseError) -> dict:
    try:
        payload = error.response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _preset_access_stop_reason(error: _WebClientResponseError) -> str:
    if error.status_code != 403:
        return ""
    code = _web_error_payload(error).get("code")
    if isinstance(code, str):
        return {
            "user_inactive": "Анкета неактивна в Twinby",
            "verification_required": "Twinby требует верификацию",
        }.get(code.casefold(), "")
    return ""


def _check_account_verification(label: str, account: dict) -> dict:
    """Один запрос ленты (тот же эндпоинт, что и первый шаг лайк-цикла) — чтобы
    понять, требует ли Twinby верификацию аккаунта прямо сейчас. Используется и
    кнопкой «Проверить верификацию» в пресете, и фоновым лайк-циклом (одноразовая
    авто-отметка при первом успешном проходе ленты — см. _mark_account_verified)."""
    token = account.get("jwt")
    if not isinstance(token, str) or not token:
        return {"ok": False, "error": "нет JWT"}
    try:
        client = _make_web_client(token, False, lambda _: None, proxy=account.get("proxy") or "",
                                   log_requests=False)
    except _AccountBlockedError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        client.call("GET", DATING_SEARCH_PATH)
    except _WebClientResponseError as exc:
        if exc.status_code == 403 and (_web_error_payload(exc).get("code") or "").casefold() == "verification_required":
            return {"ok": True, "requires_verification": True}
        return {"ok": False, "error": f"HTTP {exc.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        client.http.close()
    return {"ok": True, "requires_verification": False}


def _mark_account_verified(label: str, account: dict, tee) -> None:
    """Лента загрузилась без ошибки verification_required — значит Twinby не
    требует верификацию прямо сейчас, чек-бокс можно смело проставить
    автоматически (чтобы не забывать делать это руками после симулятора)."""
    with ACCOUNTS_LOCK:
        current = ACCOUNTS.get(label)
        if current is not account or current.get("verified"):
            return
        current["verified"] = True
        try:
            _save_accounts(ACCOUNTS)
        except OSError:
            return
    tee("Верификация Twinby не требуется — анкета автоматически отмечена верифицированной.")


def _like_limit_delay(error: _WebClientResponseError) -> int | None:
    if error.status_code not in (403, 429):
        return None
    payload = _web_error_payload(error)

    messages = (payload.get("Message"), payload.get("message"))
    if error.status_code == 403 and not any(
        isinstance(message, str) and message.strip().partition("\n")[0].strip().casefold() == "like limit"
        for message in messages
    ):
        return None

    now = datetime.now(timezone.utc)
    delays = []
    value = error.response.headers.get("Retry-After", "").strip()
    try:
        if value.isascii() and value.isdecimal():
            delays.append(int(value))
        elif value:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            delays.append(ceil((retry_at - now).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        pass

    remaining = payload.get("RemainingSeconds")
    if type(remaining) is int and remaining >= 0:
        delays.append(remaining)
    for value in (payload.get("Available"), payload.get("Avaliable")):
        if isinstance(value, str):
            try:
                retry_at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
                if retry_at.tzinfo is not None:
                    delays.append(ceil((retry_at - now).total_seconds()))
            except (ValueError, OverflowError):
                continue
    return max(1, max(delays, default=LIKE_COOLDOWN_SEC))


def _like_loop_for_account(label: str, stop_event: threading.Event, tee,
                           delay_min: float = 0.5, delay_max: float = 1.5, *,
                           timings: PresetTimings, feed_filter: dict | None = None, report=None,
                           parallel: int = 1, auto_city_after: int = 0) -> dict:
    """Проверяет ленту одной анкеты до остановки или отказа в доступе."""
    import random
    from concurrent.futures import ThreadPoolExecutor

    acc = ACCOUNTS.get(label)
    if not acc or not acc.get("jwt"):
        return {"liked": 0, "skipped": 0, "unique_skipped": 0, "rounds": 0, "errors": 0,
                "stopped_reason": "нет JWT"}
    preset = acc.get("preset")
    proxy = acc.get("proxy", "")
    jwt = acc["jwt"]
    c = _PresetClient(jwt, proxy, stop_event, tee, timings, label=label, account=acc)

    liked = skipped = errors = rounds = 0
    handled_candidates: set[str] = set()
    skipped_candidate_ids: set[str] = set()
    stopped_reason = "остановлено"
    refresh_attempted = False
    filter_pending = bool(feed_filter)
    feed_recheck = LIKE_FEED_RECHECK_SEC
    retry_delay = LIKE_NETWORK_RETRY_SEC
    last_poll_at = ""
    no_progress_batches: set[frozenset[str]] = set()
    deferred_candidates: dict[str, float] = {}
    conflict_streak = 0
    resume_after_limit = False
    parallel = max(1, min(LIKE_PARALLEL_MAX, parallel))
    pool = ThreadPoolExecutor(max_workers=parallel) if parallel > 1 else None
    empty_feed_streak = 0
    auto_city_next_try = 0.0

    def send_like(candidate_id):
        try:
            c.call("POST", DATING_ACTION_PATH, json={"user": candidate_id, "type": 0})
        except _WebClientResponseError as exc:
            payload = _web_error_payload(exc) if exc.status_code in (400, 403) else {}
            if exc.status_code == 400 and any(
                isinstance(message, str) and message.strip().casefold() == "conflict"
                for message in (payload.get("Message"), payload.get("message"))
            ):
                return "conflict"
            hidden_candidate = payload.get("reason") == "user is exist and (user is invisible or user is not active)"
            if exc.status_code not in (404, 410) and not hidden_candidate:
                raise
            return "hidden"
        return "ok"

    def send_likes(ids):
        """Шлёт лайки пачкой параллельно; возвращает исход или исключение для каждого id."""
        if pool is None or len(ids) == 1:
            futures = None
        else:
            futures = [pool.submit(send_like, candidate_id) for candidate_id in ids]
        outcomes = []
        for index, candidate_id in enumerate(ids):
            try:
                outcomes.append(send_like(candidate_id) if futures is None else futures[index].result())
            except Exception as exc:
                outcomes.append(exc)
        return outcomes

    def publish(state, *, reason="", next_check_at=""):
        if report is not None:
            report(state=state, reason=reason, next_check_at=next_check_at, last_poll_at=last_poll_at,
                   liked=liked, skipped=skipped, unique_skipped=len(skipped_candidate_ids), rounds=rounds, errors=errors)

    def wait_for_check(state, reason, seconds):
        c.close()
        next_check = datetime.now(timezone.utc) + timedelta(seconds=seconds)
        publish(state, reason=reason, next_check_at=next_check.isoformat())
        if state == "waiting_limit":
            minutes, remainder = divmod(seconds, 60)
            tee(f"{reason} · повтор через {minutes:02d}:{remainder:02d}")
        elif state == "retrying":
            tee(f"{reason} · повтор через {seconds} сек.")
        return stop_event.wait(seconds)

    def change_city() -> str:
        """Переезд анкеты в свободный город из пула. 'ok' | 'none' | 'error'."""
        old_city = acc.get("city") or "?"
        try:
            with CITY_ASSIGNMENT_LOCK:
                selected = _pick_replacement_city(_load_onboarding_settings(), preset, acc)
                if selected is None:
                    return "none"
                city, point = selected
                _write_account_location(c, label, acc, city, point, tee=tee)
        except (PresetRequestStopped, _AccountBlockedError):
            raise
        except Exception as exc:
            tee(f"Не удалось сменить город: {type(exc).__name__}: {str(exc)[:150]}")
            return "error"
        tee(f"Кончились люди в ленте · город сменён: {old_city} → {city} ({point['name']})")
        return "ok"

    def wait_for_feed(reason):
        nonlocal feed_recheck, empty_feed_streak, auto_city_next_try, filter_pending
        empty_feed_streak += 1
        if auto_city_after and empty_feed_streak >= auto_city_after and time.monotonic() >= auto_city_next_try:
            outcome = change_city()
            if outcome == "ok":
                empty_feed_streak = 0
                feed_recheck = LIKE_FEED_RECHECK_SEC
                handled_candidates.clear()
                deferred_candidates.clear()
                no_progress_batches.clear()
                filter_pending = bool(feed_filter)
                return stop_event.is_set()
            if outcome == "none":
                tee("Кончились люди в ленте, но в пуле городов нет свободного, который ещё не использовала анкета")
                auto_city_next_try = time.monotonic() + 600
            else:
                auto_city_next_try = time.monotonic() + 120
        delay = feed_recheck
        feed_recheck = min(feed_recheck * 2, LIKE_FEED_RECHECK_MAX_SEC)
        return wait_for_check("waiting_feed", reason, delay)

    try:
        while not stop_event.is_set():
            if (ACCOUNTS.get(label) is not acc or acc.get("dead") or not acc.get("jwt")
                    or acc.get("preset") != preset):
                stopped_reason = "аккаунт удалён или недоступен"
                break
            next_proxy, next_token = acc.get("proxy", ""), acc["jwt"]
            if next_proxy != proxy or next_token != jwt:
                c.reconfigure(next_token, next_proxy)
                if next_proxy != proxy:
                    tee("Прокси обновлён перед проверкой ленты.")
                proxy, jwt = next_proxy, next_token
            if c.run(_check_account_blocked, label, acc):
                stopped_reason = ACCOUNT_BLOCKED_MESSAGE
                break

            publish("polling")
            operation = "загрузка ленты"
            try:
                if filter_pending:
                    operation = "настройка фильтра"
                    c.call("PATCH", tw.API["filter"], json=feed_filter)
                    filter_pending = False
                    if stop_event.is_set():
                        break
                    operation = "загрузка ленты"
                result = c.call("GET", DATING_SEARCH_PATH)
                rounds += 1
                last_poll_at = datetime.now(timezone.utc).isoformat()
                if not acc.get("verified"):
                    _mark_account_verified(label, acc, tee)
                batch = _parse_feed(result)
                if not batch:
                    retry_delay = LIKE_NETWORK_RETRY_SEC
                    refresh_attempted = False
                    no_progress_batches.clear()
                    if wait_for_feed("Лента пуста"):
                        break
                    continue

                publish("liking")
                liked_before, skipped_before = liked, skipped
                unique_skipped_before = len(skipped_candidate_ids)
                deferred_in_batch = conflicts_in_batch = 0
                operation = "отправка лайка"
                now = time.monotonic()
                deferred_candidates = {candidate_id: until for candidate_id, until in deferred_candidates.items()
                                       if until > now}
                try:
                    ignore_messaged = _preset_ignore_messaged_active(preset)
                    max_reg_age_days = _preset_max_reg_age_days(_preset_config(preset))
                    todo = []
                    seen_in_batch = set()
                    for candidate in batch:
                        if stop_event.is_set():
                            break
                        candidate_id = candidate["id"]
                        if (max_reg_age_days and candidate_id not in handled_candidates
                                and (age_days := _twinby_estimated_days_since_registration(candidate_id)) is not None
                                and age_days > max_reg_age_days):
                            # Фильтр "не старше N дней с регистрации" (грубая оценка по id, см.
                            # _twinby_estimated_days_since_registration) — анкета зарегана давно.
                            # Дизлайкаем явно (не просто скип): без этого Twinby продолжает
                            # предлагать её в ленте снова и снова (сервер не знает, что её отклонили),
                            # и лента быстро упирается в один и тот же повторяющийся набор кандидатов.
                            # "Conflict" (400) значит "решение по этой анкете уже есть" — это не
                            # ошибка и не повод спамить лог на каждого кандидата, молча пропускаем.
                            try:
                                c.call("POST", DATING_ACTION_PATH, json={"user": candidate_id, "type": 1})
                            except Exception as exc:
                                if "Conflict" not in str(exc):
                                    tee(f"Не удалось дизлайкнуть старую анкету {candidate_id}: "
                                        f"{type(exc).__name__}: {str(exc)[:120]}")
                            handled_candidates.add(candidate_id)
                            skipped_candidate_ids.add(candidate_id)
                            skipped += 1
                            continue
                        if (not ignore_messaged and candidate_id not in handled_candidates
                                and _recipient_was_messaged(candidate_id)):
                            # Лайкаем всех подряд, кроме тех, кому софт уже писал (любой анкетой) —
                            # если не включён временный чекбокс "лайкать даже тех, кому уже писали".
                            # Дизлайкаем по той же причине, что и выше — чтобы не зависала в ленте.
                            try:
                                c.call("POST", DATING_ACTION_PATH, json={"user": candidate_id, "type": 1})
                            except Exception as exc:
                                if "Conflict" not in str(exc):
                                    tee(f"Не удалось дизлайкнуть анкету {candidate_id}: "
                                        f"{type(exc).__name__}: {str(exc)[:120]}")
                            handled_candidates.add(candidate_id)
                            skipped_candidate_ids.add(candidate_id)
                            skipped += 1
                            continue
                        if candidate_id in handled_candidates or candidate_id in seen_in_batch:
                            skipped += 1
                            skipped_candidate_ids.add(candidate_id)
                            continue
                        if deferred_candidates.get(candidate_id, 0) > time.monotonic():
                            deferred_in_batch += 1
                            continue
                        seen_in_batch.add(candidate_id)
                        todo.append(candidate_id)

                    for chunk_start in range(0, len(todo), parallel):
                        if stop_event.is_set():
                            break
                        chunk = todo[chunk_start:chunk_start + parallel]
                        outcomes = send_likes(chunk)
                        pending_error = None
                        liked_in_chunk = 0
                        transient_failures = 0
                        for candidate_id, outcome in zip(chunk, outcomes):
                            if isinstance(outcome, BaseException):
                                if (len(chunk) > 1 and _is_transient_like_error(outcome)
                                        and any(not isinstance(other, BaseException) for other in outcomes)):
                                    # Сбой одного запроса из пачки (прокси/сеть) не останавливает анкету:
                                    # кандидат придёт в ленте снова, остальные лайки уже прошли.
                                    transient_failures += 1
                                    errors += 1
                                    continue
                                if pending_error is None:
                                    pending_error = outcome
                                continue
                            if outcome == "conflict":
                                errors += 1
                                conflict_streak += 1
                                deferred_candidates[candidate_id] = time.monotonic() + LIKE_CONFLICT_DEFER_SEC
                                deferred_in_batch += 1
                                conflicts_in_batch += 1
                                continue
                            conflict_streak = 0
                            if outcome == "hidden":
                                errors += 1
                                handled_candidates.add(candidate_id)
                                skipped_candidate_ids.add(candidate_id)
                                skipped += 1
                                continue
                            handled_candidates.add(candidate_id)
                            liked += 1
                            liked_in_chunk += 1
                            _increment_account_stat(label, acc, "likes_done", tee, timings=timings)
                            _bump_daily_stat(preset, "likes")
                            if resume_after_limit:
                                tee(f"Лайкинг возобновлён · лайков за запуск {liked}")
                                resume_after_limit = False
                            publish("liking")
                        if transient_failures:
                            tee(f"Сбой сети/прокси у {transient_failures} из {len(chunk)} запросов пачки · пропущены, повторю позже")
                        if pending_error is not None:
                            raise pending_error
                        if conflict_streak >= LIKE_CONFLICTS_BEFORE_RELOAD:
                            break
                        if liked_in_chunk and stop_event.wait(random.uniform(delay_min, delay_max)):
                            break
                finally:
                    skipped_in_batch = skipped - skipped_before
                    new_skips = len(skipped_candidate_ids) - unique_skipped_before
                    if new_skips:
                        _increment_account_stat(label, acc, "skips_done", tee, timings=timings, amount=new_skips)
                        _bump_daily_stat(preset, "skips", new_skips)
                    if 0 < conflicts_in_batch and conflict_streak < LIKE_CONFLICTS_BEFORE_RELOAD:
                        tee(f"HTTP 400 Conflict · отложено кандидатов {conflicts_in_batch}")

            except _AccountBlockedError:
                stopped_reason = ACCOUNT_BLOCKED_MESSAGE
                break
            except (_WebClientResponseError, httpx.RequestError) as exc:
                conflict_streak = 0
                status = exc.status_code if isinstance(exc, _WebClientResponseError) else None
                if status == 401 and _is_token_expired_error(str(exc)):
                    try:
                        refreshed = not refresh_attempted and c.run(
                            _refresh_account_jwt, label, tee, expected_token=jwt, raise_connection_error=True,
                        )
                    except (httpx.ConnectError, httpx.ConnectTimeout) as refresh_error:
                        errors += 1
                        delay = retry_delay
                        retry_delay = min(retry_delay * 2, LIKE_NETWORK_RETRY_MAX_SEC)
                        reason = f"Сбой (обновление JWT): {type(refresh_error).__name__}: {str(refresh_error)[:150]}"
                        if wait_for_check("retrying", reason, delay):
                            break
                        continue
                    if refreshed:
                        refresh_attempted = True
                        jwt = acc["jwt"]
                        c.reconfigure(jwt, proxy)
                        continue
                    stopped_reason = ACCOUNT_BLOCKED_MESSAGE if _account_is_blocked(acc) else "токен истёк, обновить не удалось"
                    break
                delay = _like_limit_delay(exc) if isinstance(exc, _WebClientResponseError) else None
                if delay is not None:
                    no_progress_batches.clear()
                    reason = f"Лимит Twinby (HTTP {status}) · лайков за запуск {liked}"
                    if wait_for_check("waiting_limit", reason, delay):
                        break
                    resume_after_limit = True
                    tee("Пауза по лимиту закончилась · проверяю ленту")
                    continue
                errors += 1
                owner_timeout = False
                if status == 400 and operation == "отправка лайка":
                    payload = _web_error_payload(exc)
                    message = payload.get("Message") or payload.get("message")
                    owner_timeout = (
                        isinstance(message, str)
                        and message.startswith("Internal Server Error: failed to get owner profile:")
                        and "context deadline exceeded" in message
                    )
                if status is not None and status != 408 and status < 500 and not owner_timeout:
                    reason = _preset_access_stop_reason(exc)
                    stopped_reason = reason or f"ошибка ({operation}): {exc}"
                    break
                delay = retry_delay
                retry_delay = min(retry_delay * 2, LIKE_NETWORK_RETRY_MAX_SEC)
                via = f", прокси {c.proxy_address}" if c.proxy_address and isinstance(exc, httpx.RequestError) else ""
                reason = f"Сбой ({operation}{via}): {type(exc).__name__}: {str(exc)[:150]}"
                if wait_for_check("retrying", reason, delay):
                    break
                continue

            if stop_event.is_set():
                break
            if conflict_streak >= LIKE_CONFLICTS_BEFORE_RELOAD:
                conflict_streak = 0
                delay = retry_delay
                retry_delay = min(retry_delay * 2, LIKE_NETWORK_RETRY_MAX_SEC)
                if wait_for_check("retrying", "Несколько ответов HTTP 400 Conflict подряд", delay):
                    break
                continue

            retry_delay = LIKE_NETWORK_RETRY_SEC
            refresh_attempted = False
            if liked > liked_before:
                feed_recheck = LIKE_FEED_RECHECK_SEC
                no_progress_batches.clear()
                if liked - liked_before >= 3:
                    empty_feed_streak = 0
                continue

            candidate_ids = frozenset(candidate["id"] for candidate in batch)
            known_no_progress_ids = set().union(*no_progress_batches) if no_progress_batches else set()
            repeated = candidate_ids in no_progress_batches
            if not repeated and skipped_in_batch == len(batch):
                repeated = bool(known_no_progress_ids) and candidate_ids.issubset(known_no_progress_ids)
            if not repeated and known_no_progress_ids and not (candidate_ids & known_no_progress_ids):
                # Пачка целиком из кандидатов, которых мы ещё не видели среди "пустых" —
                # лента не исчерпана, просто этим конкретным анкетам не повезло с фильтрами
                # (уже писали/старая регистрация и т.п.). Не копим это в счётчик застревания,
                # иначе LIKE_MAX_NO_PROGRESS_BATCHES подряд свежих, но непродуктивных пачек
                # ошибочно уводили анкету в waiting_feed, хотя новые кандидаты ещё есть.
                no_progress_batches.clear()
            no_progress_batches.add(candidate_ids)
            if repeated or len(no_progress_batches) >= LIKE_MAX_NO_PROGRESS_BATCHES:
                reason = "Лента повторяется, новых кандидатов нет" if repeated else "Несколько пачек без новых кандидатов"
                if deferred_in_batch:
                    reason += " · есть временно отложенные кандидаты"
                no_progress_batches.clear()
                if wait_for_feed(reason):
                    break
            elif stop_event.wait(LIKE_SKIPPED_BATCH_PAUSE_SEC):
                break
    except PresetRequestStopped:
        if ACCOUNTS.get(label) is not acc:
            stopped_reason = "анкета удалена или заменена"
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
        c.close()

    return {"liked": liked, "skipped": skipped, "unique_skipped": len(skipped_candidate_ids),
            "rounds": rounds, "errors": errors,
            "stopped_reason": stopped_reason}


def _run_preset_like_job(preset: str) -> None:
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS[preset]
        stop_event = job["stop_event"]
    accs, dead, blocked = _preset_job_accounts(preset)
    if blocked:
        job["log"].append(f"[{preset}] Пропускаю заблокированные анкеты {', '.join(blocked)}.")
    if dead:
        job["log"].append(f"[{preset}] Пропускаю помеченные мёртвыми анкеты {', '.join(dead)}.")
    if not accs:
        job["log"].append("Нет доступных анкет с JWT в этом пресете.")
        return
    preset_cfg = _preset_config(preset)
    feed_filter = _preset_feed_filter(preset_cfg)
    delay_min, delay_max = _preset_delay(preset_cfg, "like_delay_min", "like_delay_max", 0.5, 1.5)
    parallel = _preset_like_parallel(preset_cfg)
    auto_city_after = _preset_auto_city_after(preset_cfg)

    def log(message):
        with LIKE_JOBS_LOCK:
            job["log"].append(message)
            excess = len(job["log"]) - LIKE_LOG_MAX_LINES
            if excess > 0:
                del job["log"][:excess]
                job["log_offset"] = job.get("log_offset", 0) + excess

    timings = PresetTimings("like", preset, len(accs), on_report=log)
    job["log"].append(f"Старт: {len(accs)} анкет(ы), лайкаю параллельно (пауза {delay_min}-{delay_max} сек, одновременно с анкеты: {parallel}"
                      + (f", смена города после {auto_city_after} пустых проверок" if auto_city_after else "") + ")...")
    with LIKE_JOBS_LOCK:
        job["accounts"] = {
            label: {"state": "polling", "liked": 0, "skipped": 0, "unique_skipped": 0} for label, _ in accs
        }

    def worker(label, number):
        prefix = f"[{preset}, анкета №{number}]"

        def tee(message):
            log(f"{prefix} {message}")

        def report(**changes):
            with LIKE_JOBS_LOCK:
                job["accounts"][label].update(changes)

        try:
            res = _like_loop_for_account(label, stop_event, tee, delay_min=delay_min, delay_max=delay_max,
                                         feed_filter=feed_filter, report=report, timings=timings,
                                         parallel=parallel, auto_city_after=auto_city_after)
        except Exception as exc:
            reason = f"Ошибка фоновой задачи: {exc}"
            report(state="stopped", stopped_reason=reason, next_check_at="")
            tee(reason)
            return
        report(**res, state="stopped", next_check_at="")
        if not stop_event.is_set() or res["stopped_reason"] != "остановлено":
            tee(f"Стоп: {res['stopped_reason']} · лайков за запуск {res['liked']}")

    threads = []
    try:
        for label, number in accs:
            thread = threading.Thread(target=worker, args=(label, number), daemon=True)
            thread.start()
            threads.append(thread)
    except (RuntimeError, OSError) as exc:
        stop_event.set()
        with LIKE_JOBS_LOCK:
            for label, _ in accs[len(threads):]:
                job["accounts"][label].update(state="stopped", stopped_reason=f"Не удалось запустить поток: {exc}")
        raise
    finally:
        for thread in threads:
            thread.join()
        timings.flush()

    _save_accounts(ACCOUNTS)
    total_likes = sum(account["liked"] for account in job["accounts"].values())
    log(f"Лайкинг завершён · лайков за запуск {total_likes}")


def _fetch_incoming_batch(c: "_PresetClient", path: str, size: int) -> list[dict]:
    """Первая страница входящих лайков/суперлайков (size с запасом покрывает весь список —
    при реальных объёмах пагинация не нужна, а повторный вызов сам подхватит тех, кто появился
    после предыдущего ответа лайком)."""
    result = c.call("GET", path, params={"page": 1, "size": size})
    results = result.get("results") if isinstance(result, dict) else None
    return [item for item in results if isinstance(item, dict)] if isinstance(results, list) else []


def _like_incoming_for_account(label: str, stop_event: threading.Event, tee, *,
                               timings: PresetTimings, report=None) -> dict:
    """Лайкает в ответ всех, кто уже лайкнул эту анкету (вкладка Likes, премиум),
    включая суперлайки. Конечная задача: проходит текущий список и останавливается сама."""
    acc = ACCOUNTS.get(label)
    if not acc or not acc.get("jwt"):
        return {"liked": 0, "errors": 0, "stopped_reason": "нет JWT"}
    proxy = acc.get("proxy", "")
    jwt = acc["jwt"]
    c = _PresetClient(jwt, proxy, stop_event, tee, timings, label=label, account=acc)
    liked = errors = 0
    handled: set[str] = set()
    stopped_reason = "готово"

    def publish(state):
        if report is not None:
            report(state=state, liked=liked, errors=errors)

    try:
        for path in (INCOMING_LIKES_PATH, INCOMING_SUPER_LIKES_PATH):
            empty_rounds = 0
            while not stop_event.is_set() and empty_rounds < 2:
                current_proxy = acc.get("proxy", "")
                if current_proxy != proxy:
                    c.reconfigure(jwt, current_proxy)
                    proxy = current_proxy
                publish("polling")
                batch = None
                for attempt in range(3):
                    try:
                        batch = _fetch_incoming_batch(c, path, 200)
                        break
                    except (_WebClientResponseError, httpx.RequestError) as exc:
                        if attempt == 2:
                            errors += 1
                            tee(f"Не удалось загрузить входящие лайки ({path}): {exc}")
                            break
                        tee(f"Сетевая ошибка при загрузке входящих лайков, повтор через 3 сек: {exc}")
                        if stop_event.wait(3):
                            break
                if batch is None:
                    break
                fresh = [item for item in batch
                         if isinstance(item.get("user"), dict) and item["user"].get("id")
                         and str(item["user"]["id"]) not in handled]
                if not fresh:
                    empty_rounds += 1
                    continue
                empty_rounds = 0
                for item in fresh:
                    if stop_event.is_set():
                        break
                    user_id = str(item["user"]["id"])
                    handled.add(user_id)
                    publish("liking")
                    try:
                        c.call("POST", DATING_RESPOND_PATH, json={"user": user_id, "type": 0})
                    except _WebClientResponseError as exc:
                        if exc.status_code not in (400, 404, 409, 410):
                            errors += 1
                            tee(f"Не удалось лайкнуть {user_id}: {exc}")
                        continue
                    except httpx.RequestError as exc:
                        errors += 1
                        tee(f"Сетевая ошибка при лайке {user_id}: {exc}")
                        continue
                    liked += 1
                    _increment_account_stat(label, acc, "likes_done", tee, timings=timings)
                    _bump_daily_stat(acc.get("preset"), "likes")
    except _AccountBlockedError:
        stopped_reason = ACCOUNT_BLOCKED_MESSAGE
    except PresetRequestStopped:
        stopped_reason = "остановлено"
    finally:
        c.close()
    if stop_event.is_set() and stopped_reason == "готово":
        stopped_reason = "остановлено"
    return {"liked": liked, "errors": errors, "stopped_reason": stopped_reason}


LIKE_INCOMING_JOBS_LOCK = threading.Lock()
LIKE_INCOMING_JOBS: dict[str, dict] = {}


def _run_preset_like_incoming_job(preset: str) -> None:
    with LIKE_INCOMING_JOBS_LOCK:
        job = LIKE_INCOMING_JOBS[preset]
        stop_event = job["stop_event"]
    accs, dead, blocked = _preset_job_accounts(preset)
    if blocked:
        job["log"].append(f"[{preset}] Пропускаю заблокированные анкеты {', '.join(blocked)}.")
    if dead:
        job["log"].append(f"[{preset}] Пропускаю помеченные мёртвыми анкеты {', '.join(dead)}.")
    if not accs:
        job["log"].append("Нет доступных анкет с JWT в этом пресете.")
        return

    def log(message):
        with LIKE_INCOMING_JOBS_LOCK:
            job["log"].append(message)
            excess = len(job["log"]) - LIKE_LOG_MAX_LINES
            if excess > 0:
                del job["log"][:excess]
                job["log_offset"] = job.get("log_offset", 0) + excess

    timings = PresetTimings("like_incoming", preset, len(accs), on_report=log)
    job["log"].append(f"Старт: {len(accs)} анкет(ы), лайкаю всех, кто уже лайкнул (включая суперлайки)...")
    with LIKE_INCOMING_JOBS_LOCK:
        job["accounts"] = {label: {"state": "polling", "liked": 0} for label, _ in accs}

    def worker(label, number):
        prefix = f"[{preset}, анкета №{number}]"

        def tee(message):
            log(f"{prefix} {message}")

        def report(**changes):
            with LIKE_INCOMING_JOBS_LOCK:
                job["accounts"][label].update(changes)

        try:
            res = _like_incoming_for_account(label, stop_event, tee, timings=timings, report=report)
        except Exception as exc:
            reason = f"Ошибка фоновой задачи: {exc}"
            report(state="stopped", stopped_reason=reason)
            tee(reason)
            return
        report(**res, state="stopped")
        tee(f"Готово: {res['stopped_reason']} · лайков за запуск {res['liked']}")

    threads = []
    try:
        for label, number in accs:
            thread = threading.Thread(target=worker, args=(label, number), daemon=True)
            thread.start()
            threads.append(thread)
    except (RuntimeError, OSError) as exc:
        stop_event.set()
        with LIKE_INCOMING_JOBS_LOCK:
            for label, _ in accs[len(threads):]:
                job["accounts"][label].update(state="stopped", stopped_reason=f"Не удалось запустить поток: {exc}")
        raise
    finally:
        for thread in threads:
            thread.join()
        timings.flush()

    _save_accounts(ACCOUNTS)
    total_likes = sum(account["liked"] for account in job["accounts"].values())
    log(f"Лайканье входящих завершено · лайков за запуск {total_likes}")


@app.route("/api/preset-like_incoming/start", methods=["POST"])
def api_preset_like_incoming_start():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    if not preset:
        return jsonify({"ok": False, "error": "preset обязателен"})
    with LIKE_INCOMING_JOBS_LOCK:
        existing = LIKE_INCOMING_JOBS.get(preset)
        if existing and existing.get("running"):
            return jsonify({"ok": False, "error": "Этот пресет уже лайкает входящие."})
        job = {"id": uuid.uuid4().hex, "running": True, "stop_event": threading.Event(),
               "log": [], "accounts": {}}
        LIKE_INCOMING_JOBS[preset] = job
    th = threading.Thread(target=_run_job, args=(job, LIKE_INCOMING_JOBS_LOCK, _run_preset_like_incoming_job, preset),
                          daemon=True)
    th.start()
    return jsonify({"ok": True})


@app.route("/api/preset-like_incoming/stop", methods=["POST"])
def api_preset_like_incoming_stop():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    with LIKE_INCOMING_JOBS_LOCK:
        job = LIKE_INCOMING_JOBS.get(preset)
        if job:
            job["stop_event"].set()
    return jsonify({"ok": True})


@app.route("/api/preset-like_incoming/status", methods=["GET"])
def api_preset_like_incoming_status():
    return _preset_job_status(LIKE_INCOMING_JOBS, LIKE_INCOMING_JOBS_LOCK)


@app.route("/api/preset-set-gender", methods=["POST"])
def api_preset_set_gender():
    """PATCH /api/users/me/filter/ {"gender": "m"|"f"|"n"} для каждой анкеты пресета.
    Значение "n" (любой пол) подтверждено HAR-думпом из twinby_onboard.FILTER_DEFAULT."""
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    gender = data.get("gender")
    gender = gender.strip() if isinstance(gender, str) else ""
    if not preset:
        return jsonify({"ok": False, "error": "preset обязателен"})
    if gender not in FEED_GENDERS:
        return jsonify({"ok": False, "error": "gender должен быть m/f/n"})
    accs = [(label, acc) for label, acc in ACCOUNTS.copy().items()
            if _same_preset_group(acc.get("preset"), preset) and acc.get("jwt") and not acc.get("dead") and not _account_is_blocked(acc)]
    if not accs:
        return jsonify({"ok": True, "ok_count": 0, "fail_count": 0, "errors": [], "note": "нет анкет с JWT в этом пресете"})
    ok_count, fail_count, errors = 0, 0, []
    for label, acc in accs:
        if _account_is_blocked(acc):
            continue
        try:
            r = httpx.patch(
                f"{tw.BASE}{tw.API['filter']}",
                headers={"User-Agent": tw.UA, "Authorization": f"JWT {acc['jwt']}",
                         "Content-Type": "application/json", "Accept": "application/json"},
                json={"gender": gender}, timeout=15,
            )
            if r.is_success:
                ok_count += 1
            else:
                fail_count += 1
                errors.append(f"{label}: {r.status_code} {r.text[:150]}")
        except Exception as e:
            fail_count += 1
            errors.append(f"{label}: {e}")
    return jsonify({"ok": True, "ok_count": ok_count, "fail_count": fail_count, "errors": errors[:20]})


@app.route("/api/preset-like/start", methods=["POST"])
def api_preset_like_start():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    if not preset:
        return jsonify({"ok": False, "error": "preset обязателен"})
    with LIKE_JOBS_LOCK:
        existing = LIKE_JOBS.get(preset)
        if existing and existing.get("running"):
            return jsonify({"ok": False, "error": "Этот пресет уже лайкает."})
        job = {"id": uuid.uuid4().hex, "running": True, "stop_event": threading.Event(),
               "log": [], "accounts": {}}
        LIKE_JOBS[preset] = job
    th = threading.Thread(target=_run_job, args=(job, LIKE_JOBS_LOCK, _run_preset_like_job, preset),
                          daemon=True)
    th.start()
    return jsonify({"ok": True})


@app.route("/api/preset-like/stop", methods=["POST"])
def api_preset_like_stop():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    with LIKE_JOBS_LOCK:
        job = LIKE_JOBS.get(preset)
        if job:
            job["stop_event"].set()
    return jsonify({"ok": True})


@app.route("/api/preset-like/status", methods=["GET"])
def api_preset_like_status():
    return _preset_job_status(LIKE_JOBS, LIKE_JOBS_LOCK)


# ---- Рассылка: при мэтче без нашего ответа — отправить одно случайное -----
# сообщение из списка, заданного в настройках пресета. Непрерывный фоновый
# опрос списка чатов (/api/chats/list/), пока не остановят вручную — новые
# мэтчи могут появляться в любой момент, это не разовая задача как Лайкать.
# Все 3 эндпоинта (список чатов, история сообщений, отправка) подтверждены
# реальным трафиком через mitmproxy 2026-11-23. Поведение этого же эндпоинта
# отправки на 429/401 отдельно НЕ проверялось живьём — предполагаем ту же
# схему лимитов/протухания JWT, что и везде в Twinby API, и переиспользуем
# те же проверки HTTP и обновление JWT. Если
# окажется иначе — лог покажет точную ошибку с сервера.
BROADCAST_POLL_SEC = 20  # пауза между проходами по списку чатов одного аккаунта
BROADCAST_MAX_RETRY_SEC = 5 * 60
BROADCAST_MAX_PAGES = 10_000
BROADCAST_START_SPREAD_SEC = 4

BROADCAST_JOBS_LOCK = threading.Lock()
BROADCAST_JOBS: dict[str, dict] = {}  # preset -> {"running","stop_event","log","accounts"}
BROADCAST_PENDING_FILE = DATA_DIR / "broadcast_pending.json"
BROADCAST_PENDING_LOCK = threading.RLock()
BROADCAST_ACTIVE_CHATS: set[str] = set()
BROADCAST_BUSINESS_CHATS: set[str] = set()


def _load_broadcast_pending() -> dict:
    try:
        entries = json.loads(BROADCAST_PENDING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(entries, dict) or any(not isinstance(entry, dict) for entry in entries.values()):
        raise ValueError("Некорректный файл очереди рассылки.")
    return entries


BROADCAST_PENDING = _load_broadcast_pending()


def _queue_broadcast_chats(label: str, user_id: str, chats: dict, preset: str | None = None) -> dict:
    recipients = {
        chat_id: recipient_id for chat_id, chat in chats.items()
        if (recipient_id := _chat_recipient_id(chat, user_id))
    }
    with BROADCAST_PENDING_LOCK:
        _backfill_messaged_recipients(recipients)
        updates = {}
        for chat_id, chat in chats.items():
            if chat_id in BROADCAST_BUSINESS_CHATS:
                continue
            recipient_id = recipients.get(chat_id, "")
            entry = BROADCAST_PENDING.get(chat_id)
            if entry is None and not _chat_was_messaged(chat_id, recipient_id, preset):
                updates[chat_id] = {
                    "by": label, "user_id": user_id, "person": _chat_view_person(chat.get("interlocutor")),
                    "recipient_id": recipient_id,
                }
            elif (entry is not None and recipient_id and not entry.get("recipient_id")
                  and entry.get("by") == label and entry.get("user_id") == user_id
                  and chat_id not in BROADCAST_ACTIVE_CHATS):
                updates[chat_id] = {**entry, "recipient_id": recipient_id}
        if updates:
            _write_json(BROADCAST_PENDING_FILE, {**BROADCAST_PENDING, **updates})
            BROADCAST_PENDING.update(updates)
        return {chat_id: entry for chat_id, entry in BROADCAST_PENDING.items()
                if entry.get("by") == label and entry.get("user_id") == user_id}


def _save_broadcast_pending(chat_id: str, entry: dict | None) -> None:
    with BROADCAST_PENDING_LOCK:
        snapshot = BROADCAST_PENDING.copy()
        if entry is None:
            snapshot.pop(chat_id, None)
        else:
            snapshot[chat_id] = entry
        _write_json(BROADCAST_PENDING_FILE, snapshot)
        BROADCAST_PENDING.clear()
        BROADCAST_PENDING.update(snapshot)


def _claim_broadcast_chat(chat_id: str, entry: dict) -> bool:
    with BROADCAST_PENDING_LOCK:
        if chat_id in BROADCAST_ACTIVE_CHATS or BROADCAST_PENDING.get(chat_id) is not entry:
            return False
        BROADCAST_ACTIVE_CHATS.add(chat_id)
        return True


def _reserve_broadcast_send(chat_id: str, entry: dict, preset: str | None = None) -> bool:
    recipient_id = entry["recipient_id"]
    with BROADCAST_PENDING_LOCK:
        if _chat_was_messaged(chat_id, recipient_id, preset) or any(
            key != chat_id and pending.get("recipient_id") == recipient_id and pending.get("message_id")
            for key, pending in BROADCAST_PENDING.items()
        ):
            return False
        _save_broadcast_pending(chat_id, entry)
        return True


def _stop_broadcast_workers(stop_event: threading.Event) -> None:
    with ACCOUNT_PROXY_CHANGED:
        stop_event.set()
        ACCOUNT_PROXY_CHANGED.notify_all()


def _chat_page_results(result: object) -> list[dict]:
    if not isinstance(result, dict):
        raise ValueError("В ответе чатов ожидался объект JSON")
    results = result.get("results")
    if results is None:
        return []
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        raise ValueError("Неожиданный формат results в ответе чатов")
    return results


_CHAT_VIEW_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_CHAT_LIST_PAGE_SIZE = 20
_CHAT_HISTORY_PAGE_SIZE = 40


def _chat_peer_id(value: object, user_id: str) -> str:
    if type(value) not in (str, int):
        return ""
    candidate = str(value)
    return candidate if candidate != user_id and _CHAT_VIEW_ID.fullmatch(candidate) else ""


def _chat_recipient_id(chat: dict, user_id: str) -> str:
    interlocutor = chat.get("interlocutor")
    if isinstance(interlocutor, dict) and (recipient_id := _chat_peer_id(interlocutor.get("id"), user_id)):
        return recipient_id
    last = chat.get("lastMessage")
    return _chat_peer_id(last.get("ownerId"), user_id) if isinstance(last, dict) else ""


def _chat_view_person(interlocutor: object) -> dict:
    if not isinstance(interlocutor, dict):
        return {"name": "", "age": None}
    name = interlocutor.get("name")
    age = interlocutor.get("age")
    return {"name": name.strip() if isinstance(name, str) else "",
            "age": age if type(age) is int and age > 0 else None}


def _chat_view_time(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp.astimezone(timezone.utc).isoformat() if timestamp.tzinfo is not None else None


def _chat_view_message(raw: dict, user_id: str) -> dict:
    owner_id = str(raw.get("ownerId") or "")
    text = raw.get("text")
    timestamp = next((parsed for field in ("createdAt", "sentAt", "date", "timestamp")
                      if (parsed := _chat_view_time(raw.get(field)))), None)
    direction = "unknown"
    if owner_id and user_id:
        direction = "outgoing" if owner_id == user_id else "incoming"
    return {"id": str(raw.get("id") or ""), "text": text if isinstance(text, str) else "",
            "timestamp": timestamp, "direction": direction, "attachment": bool(raw.get("attaches"))}


def _chat_view_summary(chat: dict, user_id: str) -> dict:
    last = chat.get("lastMessage")
    return {"id": str(chat.get("id") or ""), **_chat_view_person(chat.get("interlocutor")),
            "last_message": _chat_view_message(last, user_id) if isinstance(last, dict) else None}


def _saved_chat_view(chat_id: str, entry: object, label: str, user_id: str) -> dict | None:
    if not isinstance(entry, dict) or entry.get("by") != label:
        return None
    text = entry.get("text")
    if not isinstance(text, str) or not text.strip() or text in _existing_reply_notes:
        return None
    sent = entry.get("sent") or {}
    if not isinstance(sent, dict) or (sent.get("user_id") and sent["user_id"] != user_id):
        return None
    message = {"id": sent.get("message_id", ""), "text": text, "direction": "outgoing",
               "timestamp": _chat_view_time(entry.get("ts")), "attachment": False}
    return {"id": chat_id, **_chat_view_person(sent.get("person")), "last_message": message}


def _saved_chat_page(label: str, user_id: str, chat_id: str, page: int) -> dict:
    if chat_id:
        with _messaged_chats_lock:
            saved = _saved_chat_view(chat_id, MESSAGED_CHATS.get(chat_id), label, user_id)
        return {"messages": [saved["last_message"]] if saved and page == 1 else [], "has_more": False}
    with _messaged_chats_lock:
        chats = [view for key, entry in MESSAGED_CHATS.items()
                 if _CHAT_VIEW_ID.fullmatch(key) and (view := _saved_chat_view(key, entry, label, user_id))]
    chats.sort(key=lambda view: view["last_message"]["timestamp"] or "", reverse=True)
    start = (page - 1) * _CHAT_LIST_PAGE_SIZE
    end = start + _CHAT_LIST_PAGE_SIZE
    return {"chats": chats[start:end], "has_more": len(chats) > end}


def _account_chats_json(status=200, **data):
    response = jsonify(data)
    response.cache_control.no_store = True
    return response, status


@app.route("/api/accounts/chats", methods=["GET"])
def api_account_chats():
    key = os.environ.get("TWINBY_CHATS_KEY", "").strip()
    if key:
        supplied = request.headers.get("X-Twinby-Chats-Key", "")
        if not compare_digest(key.encode("utf-8"), supplied.encode("utf-8")):
            return _account_chats_json(401, unlock_required=True, error="Введи ключ доступа к чатам.")
    elif ON_NORTHFLANK or request.remote_addr not in {"127.0.0.1", "::1"}:
        return _account_chats_json(503, error="Для просмотра чатов задай TWINBY_CHATS_KEY в настройках сервиса.")

    label = request.args.get("label", "")
    chat_id = request.args.get("chat_id", "")
    page = request.args.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", page) or (chat_id and not _CHAT_VIEW_ID.fullmatch(chat_id)):
        return _account_chats_json(400, error="Некорректный чат или номер страницы.")
    page = int(page)
    with ACCOUNTS_LOCK:
        account = ACCOUNTS.get(label)
        if account is None:
            return _account_chats_json(404, error="Анкета не найдена.")
        jwt, proxy = account.get("jwt"), account.get("proxy") or ""
        user_id = str(account.get("user_id") or "")

    if _account_is_blocked(account):
        return _account_chats_json(source="saved", notice=ACCOUNT_BLOCKED_MESSAGE,
                                   **_saved_chat_page(label, user_id, chat_id, page))
    if request.args.get("saved") == "1":
        return _account_chats_json(source="saved", **_saved_chat_page(label, user_id, chat_id, page))

    if jwt:
        url = CHAT_MESSAGES_PATH_TMPL.format(chat_id=chat_id) if chat_id else CHATS_LIST_PATH
        size = _CHAT_HISTORY_PAGE_SIZE if chat_id else _CHAT_LIST_PAGE_SIZE
        try:
            client = _make_web_client(jwt, False, lambda _: None, proxy=proxy)
            try:
                result = client.call("GET", f"{url}?size={size}&page={page}")
            finally:
                client.http.close()
            rows = _chat_page_results(result)
            count = result.get("count")
            if "next" in result:
                has_more = bool(result["next"])
            elif type(count) is int:
                has_more = page * size < count
            else:
                has_more = len(rows) >= size
            if chat_id:
                messages = [_chat_view_message(row, user_id) for row in rows]
                if messages or has_more or page != 1:
                    return _account_chats_json(source="twinby", messages=messages, has_more=has_more)
                saved = _saved_chat_page(label, user_id, chat_id, page)
                if saved["messages"]:
                    return _account_chats_json(source="saved", **saved)
                return _account_chats_json(source="twinby", messages=[], has_more=False)
            chats = [_chat_view_summary(row, user_id) for row in rows]
            chats = [chat for chat in chats if _CHAT_VIEW_ID.fullmatch(chat["id"])]
            if not chats and not has_more and page == 1:
                saved = _saved_chat_page(label, user_id, chat_id, page)
                if saved["chats"]:
                    return _account_chats_json(source="saved", **saved)
            return _account_chats_json(source="twinby", chats=chats, has_more=has_more)
        except _AccountBlockedError:
            return _account_chats_json(source="saved", notice=ACCOUNT_BLOCKED_MESSAGE,
                                       **_saved_chat_page(label, user_id, chat_id, page))
        except _WebClientResponseError as exc:
            reason = f"Twinby вернул HTTP {exc.status_code}."
        except (httpx.RequestError, httpx.InvalidURL, OSError, ValueError, RuntimeError):
            reason = "Не удалось загрузить данные из Twinby."
    else:
        reason = "Для анкеты не сохранён JWT."

    if page == 1:
        saved = _saved_chat_page(label, user_id, chat_id, page)
        if saved.get("messages") or saved.get("chats"):
            return _account_chats_json(source="saved", notice=reason, **saved)
    return _account_chats_json(502, error=reason)


def _broadcast_pages(request_chat, path: str, size: int):
    seen_pages = set()
    for page in range(1, BROADCAST_MAX_PAGES + 1):
        result = request_chat("GET", f"{path}?size={size}&page={page}")
        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            raise ValueError("В ответе Twinby отсутствует список results.")
        batch = _chat_page_results(result)
        count = result.get("count")
        if "next" in result:
            has_more = bool(result["next"])
        elif type(count) is int:
            has_more = page * size < count
        else:
            has_more = len(batch) >= size
        page_ids = frozenset(str(row.get("id") or json.dumps(row, sort_keys=True)) for row in batch)
        if page_ids in seen_pages or (has_more and not batch):
            raise ValueError(f"Twinby вернул повторяющуюся или пустую страницу {page} с продолжением.")
        seen_pages.add(page_ids)
        yield from batch
        if not has_more:
            return
    raise ValueError(f"Достигнут предел пагинации Twinby в {BROADCAST_MAX_PAGES} страниц.")


def _load_banwords() -> list[str]:
    """Общий список бановорд (один на все анкеты/пресеты), настраивается на /settings."""
    words = _load_onboarding_settings().get("banwords")
    if not isinstance(words, list):
        return []
    return [w.strip().casefold() for w in words if isinstance(w, str) and w.strip()]


def _banword_hit(text: str, words: list[str]) -> str | None:
    if not text or not words:
        return None
    low = text.casefold()
    return next((w for w in words if w in low), None)


def _check_banwords_and_delete(request_chat, chats: dict, my_id: str, label: str, tee) -> set[str]:
    """Вызывается из _broadcast_loop_for_account() на каждом опросе, пока у анкеты крутится
    рассылка. chats — уже сделанный на этом же проходе дамп CHATS_LIST_PATH+EMPTY_CHATS_PATH
    (без лишнего запроса). Проверяет lastMessage каждого чата: если последнее сообщение входящее
    (не от нас) и содержит бановорд — чат удаляется через DELETE {CHAT_DELETE_PATH_TMPL}.
    Намеренно смотрит только lastMessage (не всю историю) — это бесплатно по запросам и ловит
    бановорд сразу в сообщении, которое его принесло; старое плохое сообщение в середине истории,
    после которого человек написал что-то безобидное, этим не ловится — компромисс в пользу
    скорости и нулевой лишней нагрузки, по просьбе пользователя."""
    words = _load_banwords()
    if not words:
        return set()
    city = ACCOUNTS.get(label, {}).get("city") or label
    deleted = set()
    for chat_id, chat in chats.items():
        last = chat.get("lastMessage")
        if not isinstance(last, dict):
            continue
        msg = _chat_view_message(last, my_id)
        if msg["direction"] != "incoming":
            continue
        hit = _banword_hit(msg["text"], words)
        if not hit:
            continue
        try:
            request_chat("DELETE", CHAT_DELETE_PATH_TMPL.format(chat_id=chat_id))
        except (_WebClientResponseError, httpx.RequestError, ValueError) as exc:
            status = exc.status_code if isinstance(exc, _WebClientResponseError) else None
            if status not in (404, 410):
                tee(f"[{city}] бановорд «{hit}» в чате {chat_id}, но удалить не удалось: {exc}")
                continue
        with BROADCAST_PENDING_LOCK:
            _save_broadcast_pending(chat_id, None)
            BROADCAST_ACTIVE_CHATS.discard(chat_id)
        deleted.add(chat_id)
        tee(f"[{city}] бановорд «{hit}» → чат {chat_id} удалён")
    return deleted


def _broadcast_loop_for_account(label: str, messages: list[str], stop_event: threading.Event, tee, report,
                                delay_min: float = 0.5, delay_max: float = 1.5, *, timings: PresetTimings) -> dict:
    """Сохраняет найденные чаты и сверяет историю перед отправкой."""
    import random

    acc = ACCOUNTS.get(label)
    if not acc or not acc.get("jwt"):
        return {"sent": 0, "checked": 0, "errors": 0, "stopped_reason": "нет JWT"}
    preset = acc.get("preset")
    proxy = acc.get("proxy", "")
    my_id = str(acc.get("user_id") or "")
    jwt = acc["jwt"]
    c = _PresetClient(jwt, proxy, stop_event, tee, timings, label=label, account=acc)
    sent = checked = errors = 0
    stopped_reason = "остановлено"
    retry_delay = BROADCAST_POLL_SEC
    refresh_attempted = False
    last_unidentified_recipients = 0

    request_chat = c.call

    def describe_error(operation, exc):
        via = ""
        if c.proxy_address and isinstance(exc, httpx.RequestError):
            via = f" [прокси {c.proxy_address}]"
        return f"{operation}{via}: {type(exc).__name__}: {str(exc)[:150]}"

    try:
        while not stop_event.is_set():
            if (ACCOUNTS.get(label) is not acc or acc.get("dead") or not acc.get("jwt")
                    or acc.get("preset") != preset):
                stopped_reason = "аккаунт удалён или недоступен"
                break
            next_proxy, next_token = acc.get("proxy", ""), acc["jwt"]
            if next_proxy != proxy or next_token != jwt:
                c.reconfigure(next_token, next_proxy)
                if next_proxy != proxy:
                    tee("Прокси обновлён, продолжаю опрос.")
                proxy, jwt = next_proxy, next_token
                retry_delay = BROADCAST_POLL_SEC
            if c.run(_check_account_blocked, label, acc):
                stopped_reason = ACCOUNT_BLOCKED_MESSAGE
                break

            report(state="polling")
            delay = BROADCAST_POLL_SEC
            retry_reason = ""
            operation = "профиль анкеты"
            try:
                if not my_id:
                    profile = request_chat("GET", tw.API["me"])
                    my_id = str(profile.get("id") or "") if isinstance(profile, dict) else ""
                    if not my_id:
                        raise ValueError("Twinby не вернул ID анкеты для сверки истории.")

                chats: dict[str, dict] = {}
                try:
                    for path, operation in ((CHATS_LIST_PATH, "список чатов"),
                                            (EMPTY_CHATS_PATH, "мэтчи без переписки")):
                        try:
                            for chat in _broadcast_pages(request_chat, path, _CHAT_LIST_PAGE_SIZE):
                                chat_id = str(chat.get("id") or "")
                                if not _CHAT_VIEW_ID.fullmatch(chat_id):
                                    tee(f"{operation}: запись без корректного ID чата.")
                                    continue
                                chats.setdefault(chat_id, chat)
                        except (_WebClientResponseError, httpx.RequestError, ValueError) as exc:
                            status = exc.status_code if isinstance(exc, _WebClientResponseError) else None
                            if status in (401, 429) or (path == CHATS_LIST_PATH and status is not None
                                                       and 400 <= status < 500 and status != 408):
                                raise
                            if retry_reason:
                                tee(retry_reason)
                            retry_reason = describe_error(operation, exc)
                finally:
                    pending = _queue_broadcast_chats(label, my_id, chats, preset)

                checked += len(chats)
                banned_now = _check_banwords_and_delete(request_chat, chats, my_id, label, tee)
                unidentified_recipients = 0
                for chat_id, entry in pending.items():
                    if chat_id in banned_now:
                        continue
                    if stop_event.is_set():
                        break
                    if not _claim_broadcast_chat(chat_id, entry):
                        continue
                    try:
                        recipient_id = _chat_peer_id(entry.get("recipient_id"), my_id)
                        if _chat_was_messaged(chat_id, recipient_id, preset):
                            _save_broadcast_pending(chat_id, None)
                            continue
                        operation = f"проверка чата {chat_id}"
                        path = CHAT_MESSAGES_PATH_TMPL.format(chat_id=chat_id)
                        try:
                            last = chats.get(chat_id, {}).get("lastMessage") or {}
                            if not isinstance(last, dict):
                                raise ValueError("Неожиданный формат lastMessage")
                            message_id = entry.get("message_id")
                            confirmed = bool(message_id and str(last.get("id") or "") == message_id)
                            replied = str(last.get("ownerId") or "") == my_id
                            if not recipient_id or (not confirmed and (message_id or not replied)):
                                for message in _broadcast_pages(request_chat, path, _CHAT_HISTORY_PAGE_SIZE):
                                    if not recipient_id:
                                        recipient_id = _chat_peer_id(message.get("ownerId"), my_id)
                                    if message_id and str(message.get("id") or "") == message_id:
                                        confirmed = True
                                    if str(message.get("ownerId") or "") == my_id:
                                        replied = True
                                    if recipient_id and (confirmed or (replied and not message_id)):
                                        break
                            if replied and not confirmed:
                                _mark_messaged(chat_id, label, "(уже отвечали — найдено в истории)",
                                                recipient_id=recipient_id)
                                _save_broadcast_pending(chat_id, None)
                                continue

                            person = entry["person"]
                            name = person["name"]
                            if message_id:
                                text = entry["text"]
                            else:
                                if not messages:
                                    continue
                                text = random.choice(messages).replace("{name}", name).strip()
                                if not text:
                                    continue
                                message_id = str(uuid.uuid4())
                            if not confirmed:
                                if not recipient_id:
                                    unidentified_recipients += 1
                                    continue
                                if entry.get("message_id") and not entry.get("recipient_id"):
                                    entry = {**entry, "recipient_id": recipient_id}
                                    _save_broadcast_pending(chat_id, entry)
                                if time.time() - entry.get("attempted_at", 0) < BROADCAST_POLL_SEC:
                                    continue
                                operation = f"отправка в чат {chat_id}"
                                if not _reserve_broadcast_send(chat_id, {
                                    **entry, "recipient_id": recipient_id, "message_id": message_id,
                                    "text": text, "attempted_at": time.time(),
                                }, preset):
                                    continue
                                request_chat("POST", path, json={"id": message_id, "text": text, "attaches": []})
                        except (_WebClientResponseError, httpx.RequestError, ValueError) as exc:
                            status = exc.status_code if isinstance(exc, _WebClientResponseError) else None
                            if status == 405 and operation == f"отправка в чат {chat_id}":
                                detail = _web_error_payload(exc).get("detail")
                                if isinstance(detail, str) and detail.strip().casefold() == "creating messages in business chat is forbidden":
                                    with BROADCAST_PENDING_LOCK:
                                        _save_broadcast_pending(chat_id, None)
                                        BROADCAST_BUSINESS_CHATS.add(chat_id)
                                    errors += 1
                                    tee(f"Бизнес-чат {chat_id} пропущен. Twinby запрещает отправку.")
                                    continue
                            if status in (404, 410):
                                if not entry.get("message_id"):
                                    _save_broadcast_pending(chat_id, None)
                                errors += 1
                                tee(f"{operation}: чат недоступен ({status})")
                                continue
                            if status is not None and 400 <= status < 500 and status not in (408, 409):
                                raise
                            if retry_reason:
                                tee(retry_reason)
                            retry_reason = describe_error(operation, exc)
                            continue

                        _mark_messaged(chat_id, label, text, recipient_id=recipient_id, sent={
                            "message_id": message_id, "user_id": my_id, "person": person,
                        })
                        sent += 1
                        _increment_account_stat(label, acc, "messages_sent", tee, timings=timings)
                        _bump_daily_stat(preset, "messages_sent")
                        _save_broadcast_pending(chat_id, None)
                        tee(f"Отправлено сообщений за запуск {sent}")
                        report(sent=sent)
                        if stop_event.wait(random.uniform(delay_min, delay_max)):
                            break
                    finally:
                        with BROADCAST_PENDING_LOCK:
                            BROADCAST_ACTIVE_CHATS.discard(chat_id)
                if unidentified_recipients and unidentified_recipients != last_unidentified_recipients:
                    tee(f"Пропущено чатов без ID собеседника: {unidentified_recipients}")
                last_unidentified_recipients = unidentified_recipients
            except _AccountBlockedError:
                stopped_reason = ACCOUNT_BLOCKED_MESSAGE
                break
            except (_WebClientResponseError, httpx.RequestError, ValueError, OSError) as exc:
                if stop_event.is_set():
                    break
                status = exc.status_code if isinstance(exc, _WebClientResponseError) else None
                reason = describe_error(operation, exc)
                if status == 401:
                    expired = _is_token_expired_error(str(exc))
                    token_changed = acc["jwt"] != jwt
                    try:
                        refreshed = not refresh_attempted and (token_changed or (expired and c.run(
                            _refresh_account_jwt, label, tee, expected_token=jwt, raise_connection_error=True,
                        )))
                    except (httpx.ConnectError, httpx.ConnectTimeout) as refresh_error:
                        reason = describe_error("обновление JWT", refresh_error)
                    else:
                        if refreshed:
                            refresh_attempted = True
                            jwt = acc["jwt"]
                            c.reconfigure(jwt, proxy)
                            continue
                        errors += 1
                        stopped_reason = "токен истёк, обновить не удалось" if expired else reason
                        if _account_is_blocked(acc):
                            stopped_reason = ACCOUNT_BLOCKED_MESSAGE
                        break
                elif status == 429:
                    delay = LIKE_COOLDOWN_SEC
                elif status is not None and 400 <= status < 500 and status != 408:
                    errors += 1
                    stopped_reason = _preset_access_stop_reason(exc) or reason
                    break
                if retry_reason:
                    tee(retry_reason)
                retry_reason = reason

            if stop_event.is_set():
                break
            if retry_reason:
                errors += 1
                if delay == BROADCAST_POLL_SEC:
                    delay = retry_delay
                    retry_delay = min(retry_delay * 2, BROADCAST_MAX_RETRY_SEC)
                tee(f"{retry_reason}. Следующий опрос через {delay} сек.")
                report(state="retrying", sent=sent, checked=checked, errors=errors,
                       last_error=retry_reason, retry_in=delay)
            else:
                retry_delay = BROADCAST_POLL_SEC
                refresh_attempted = False
                report(state="waiting", sent=sent, checked=checked, errors=errors,
                       last_poll_at=datetime.now(timezone.utc).isoformat(),
                       last_error="", retry_in=0)
            c.close()
            if delay == LIKE_COOLDOWN_SEC:
                stop_event.wait(delay)
            else:
                with ACCOUNT_PROXY_CHANGED:
                    ACCOUNT_PROXY_CHANGED.wait_for(
                        lambda: stop_event.is_set() or acc.get("proxy", "") != proxy,
                        timeout=delay,
                    )
    except PresetRequestStopped:
        if ACCOUNTS.get(label) is not acc:
            stopped_reason = "анкета удалена или заменена"
    finally:
        c.close()

    return {"sent": sent, "checked": checked, "errors": errors, "stopped_reason": stopped_reason}


def _run_preset_broadcast_job(preset: str, messages: list[str]) -> None:
    with BROADCAST_JOBS_LOCK:
        job = BROADCAST_JOBS[preset]
        stop_event = job["stop_event"]
    accs, dead, blocked = _preset_job_accounts(preset)
    if blocked:
        job["log"].append(f"[{preset}] Пропускаю заблокированные анкеты {', '.join(blocked)}.")
    if dead:
        job["log"].append(f"[{preset}] Пропускаю помеченные мёртвыми анкеты {', '.join(dead)}.")
    if not accs:
        job["log"].append("Нет доступных анкет с JWT в этом пресете.")
        return
    preset_cfg = _preset_config(preset)
    delay_min, delay_max = _preset_delay(preset_cfg, "msg_delay_min", "msg_delay_max", 0.5, 1.5)

    def log(message):
        with BROADCAST_JOBS_LOCK:
            job["log"].append(message)

    timings = PresetTimings("broadcast", preset, len(accs), on_report=log)
    job["log"].append(f"Старт рассылки: {len(accs)} анкет(ы), сообщений в списке: {len(messages)}, пауза {delay_min}-{delay_max} сек.")
    with BROADCAST_JOBS_LOCK:
        job["accounts"].update({label: {"state": "polling", "sent": 0, "checked": 0, "errors": 0} for label, _ in accs})

    def worker(label, number, start_delay):
        prefix = f"[{preset}, анкета №{number}]"

        def tee(message):
            log(f"{prefix} {message}")

        def report(**changes):
            with BROADCAST_JOBS_LOCK:
                job["accounts"][label].update(changes)

        if stop_event.wait(start_delay):
            report(state="stopped", stopped_reason="остановлено", retry_in=0)
            return
        try:
            res = _broadcast_loop_for_account(label, messages, stop_event, tee, report,
                                              delay_min=delay_min, delay_max=delay_max, timings=timings)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            tee(f"Ошибка фоновой задачи: {reason}")
            report(state="stopped", stopped_reason=reason, retry_in=0)
            return
        report(**res, state="stopped", retry_in=0)
        if not stop_event.is_set() or res["stopped_reason"] != "остановлено":
            tee(f"Стоп: {res['stopped_reason']} · сообщений за запуск {res['sent']}")

    threads = []
    try:
        for index, (label, number) in enumerate(accs):
            start_delay = BROADCAST_START_SPREAD_SEC * index / len(accs)
            thread = threading.Thread(target=worker, args=(label, number, start_delay), daemon=True)
            thread.start()
            threads.append(thread)
    except Exception as exc:
        _stop_broadcast_workers(stop_event)
        with BROADCAST_JOBS_LOCK:
            for label, _ in accs[len(threads):]:
                job["accounts"][label].update(state="stopped", stopped_reason=f"Не удалось запустить поток: {exc}")
        raise
    finally:
        for thread in threads:
            thread.join()
        timings.flush()

    total_sent = sum(account["sent"] for account in job["accounts"].values())
    log(f"Рассылка завершена · сообщений за запуск {total_sent}")


@app.route("/api/preset-broadcast/start", methods=["POST"])
def api_preset_broadcast_start():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    if not preset:
        return jsonify({"ok": False, "error": "preset обязателен"})
    presets = _load_presets()
    raw = (presets.get(preset) or {}).get("messages", "")
    messages = [m.strip() for m in raw.splitlines() if m.strip()]
    if not messages:
        return jsonify({"ok": False, "error": "Список сообщений для рассылки пуст — заполни его ниже и сохрани."})
    with BROADCAST_JOBS_LOCK:
        existing = BROADCAST_JOBS.get(preset)
        if existing and existing.get("running"):
            return jsonify({"ok": False, "error": "Рассылка для этого пресета уже идёт."})
        job = {"id": uuid.uuid4().hex, "running": True, "stop_event": threading.Event(),
               "log": [], "accounts": {}}
        BROADCAST_JOBS[preset] = job
    try:
        thread = threading.Thread(
            target=_run_job, args=(job, BROADCAST_JOBS_LOCK, _run_preset_broadcast_job, preset, messages),
            daemon=True,
        )
        thread.start()
    except (OSError, RuntimeError) as exc:
        error = f"Не удалось запустить рассылку: {exc}"
        with BROADCAST_JOBS_LOCK:
            job["log"].append(error)
            job["running"] = False
        return jsonify(ok=False, error=error), 503
    return jsonify({"ok": True})


@app.route("/api/preset-broadcast/stop", methods=["POST"])
def api_preset_broadcast_stop():
    data = request.get_json(force=True)
    preset = (data.get("preset") or "").strip()
    with BROADCAST_JOBS_LOCK:
        job = BROADCAST_JOBS.get(preset)
    if job:
        _stop_broadcast_workers(job["stop_event"])
    return jsonify({"ok": True})


@app.route("/api/preset-broadcast/status", methods=["GET"])
def api_preset_broadcast_status():
    return _preset_job_status(BROADCAST_JOBS, BROADCAST_JOBS_LOCK)


@app.route("/api/profile", methods=["POST"])
def api_profile():
    """Получить профиль. JSON: {token}"""
    import httpx
    data = request.get_json(force=True)
    token = (data.get("token") or "").strip().strip('"\'')
    if not token:
        return jsonify({"ok": False, "error": "need token"})
    saved = _find_saved_account(jwt=token)
    if saved and _account_is_blocked(saved[1]):
        return jsonify(ok=False, blocked=True, error=ACCOUNT_BLOCKED_MESSAGE), 409
    previous_name = saved[1].get("profile_name") if saved else None
    try:
        resp = httpx.get(
            f"{tw.BASE}{tw.API['me']}",
            headers={"User-Agent": tw.UA, "Accept": "application/json",
                     "Authorization": f"JWT {token}"},
            timeout=15,
        )
        if resp.status_code >= 400:
            return jsonify({"ok": False, "error": f"Статус {resp.status_code}"})
        profile = resp.json()
        if resp.is_success and saved:
            _record_account_profile(*saved, token, profile, previous_name)
        return jsonify(ok=True, profile=profile)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


# ---- Новый SPA-фронт ----
@app.route("/spa")
def spa_page():
    """Отдаём index.html из корня проекта."""
    html_path = Path(__file__).parent / "index.html"
    return html_path.read_text(encoding="utf-8"), 200, {"Content-Type": "text/html; charset=utf-8"}


if __name__ == "__main__":
    TRAFFIK_ROSTER.start()
    TELEGRAM_BOT.start()
    if TELEGRAM_APP_PUBLIC_URL:
        TELEGRAM_BOT.set_menu_button(f"{TELEGRAM_APP_PUBLIC_URL}/tg/app?auth={TELEGRAM_BOT.access_code}")
    threading.Thread(target=_idle_nudge_loop, daemon=True, name="idle-nudge").start()
    _govno_boot()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
