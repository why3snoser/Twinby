"""Автопокупка VK-аккаунтов на govno.to (API v1, https://govno.to/api/, Bearer-токен).

Модуль не знает про Flask и про пул софта: всё общение с пулом идёт через колбэк.
Токен берётся из окружения (GOVNO_API_TOKEN), нигде не логируется и не пишется на диск.

Что подтверждено документацией API (docs.json):
  GET  /users/me                      -> data.free_balance
  GET  /accounts, /accounts/count     -> фильтры filter[...], пагинация cursor
  POST /account_purchases             -> {count, mark, need_token, ..., filter{...}}, статус pending|process|completed|failed
  GET  /account_purchases/{id}        -> статус покупки
  GET  /accounts?filter[account_purchase_id]=ID -> купленные аккаунты (login, password, token, price)
  GET  /account_countries             -> [{id, title}]
Не подтверждено (проверяется первым пробным запуском): что именно придёт в login/token купленного аккаунта.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx

API_BASE = "https://govno.to/api"
MIN_PRICE = 10  # минимум для max_price по схеме API

CONFIG_VERSION = 2

DEFAULT_CONFIG: dict[str, Any] = {
    "v": CONFIG_VERSION,
    "buy_on_register": False,  # True: «Регистрация» сама покупает новые аккаунты и регистрирует только их
    "dry_run": False,         # пробного режима больше нет (оставлено для совместимости со старым конфигом)
    "auto_enabled": False,    # автодокупка по порогу (в интерфейсе убрана, заменена buy_on_register)
    "auto_threshold": 5,      # докупать, когда свободных токенов в пуле меньше этого
    "auto_target": 20,        # докупать до этого числа свободных
    "auto_interval_min": 10,
    "gender": "",             # "", "male", "female"
    "age_from": None,
    "age_to": None,
    "country_title": "",      # «Страна» аккаунта, как в govno.to (например «Россия»); id подставляется автоматически
    "country_ids": [],
    "mobile_countries": ["Россия", "Польша"],  # «Страна телефона» (названия; id подставляются автоматически)
    "was_used_in_services": False,  # «После подписок/спама»: False = «Нет»; None = неважно
    "is_on_sale": False,      # «Продаётся мной»
    "was_on_sale": False,     # «Продавался мной»
    "sold_from": None,        # «Продавался раз» от
    "sold_to": 1,             # «Продавался раз» до
    "price_from": None,       # цена от (None = от 0)
    "sort": "cheap",          # cheap | expensive | old | new
    "has_mobile": None,       # None = неважно
    "has_email": None,
    "has_2fa": None,
    "is_closed": None,
    "is_resell": False,       # «Перепродажа: нет» — меньше аккаунтов, которыми уже пользовались другие покупатели
    "need_token": True,
    "login_types": [],        # password | token | password_token | cookies | no
    "friends_from": None,
    "max_price": 44,          # «Цена до», ₽ — потолок за 1 аккаунт (не меньше 10)
    "batch_size": 10,         # максимум за одну покупку
    "daily_cap": 1000,        # потолок трат за сутки, ₽ (0 = покупки запрещены)
    "total_cap": 10000,       # потолок трат за всё время, ₽ (0 = покупки запрещены)
    "reserve": 0,             # сколько ₽ всегда оставлять на балансе
    "mark": "twinby-soft",
    "resell_enabled": True,   # после успешной регистрации в Twinby всегда выставлять аккаунт на продажу в govno.to
    "resell_price": None,     # цена перепродажи, ₽ (от 10); пусто — продавать по цене, за которую купили
}

_LOGIN_TYPES = {"password", "token", "password_token", "cookies", "no"}


class GovnoError(Exception):
    def __init__(self, message: str, status: int | None = None, definite_failure: bool = False):
        super().__init__(message)
        self.status = status
        # True — сервер однозначно отказал (4xx), деньги не списаны. False — исход неизвестен.
        self.definite_failure = definite_failure


# ---------------------------------------------------------------- конфиг (чистые функции)

def _int_or_none(value: Any, lo: int, hi: int) -> int | None:
    if value is None or value == "":
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return max(lo, min(hi, number))


def _int(value: Any, default: int, lo: int, hi: int) -> int:
    got = _int_or_none(value, lo, hi)
    return default if got is None else got


def _tri(value: Any) -> bool | None:
    if value is None or value == "" or value == "any":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "да"}:
            return True
        if low in {"0", "false", "no", "нет"}:
            return False
        return None
    return bool(value)


def sanitize_config(raw: dict | None) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    cfg["v"] = CONFIG_VERSION
    gender = str(raw.get("gender", cfg["gender"]) or "").strip().lower()
    cfg["gender"] = gender if gender in {"male", "female"} else ""
    cfg["dry_run"] = False
    cfg["auto_enabled"] = False
    cfg["buy_on_register"] = bool(raw.get("buy_on_register", False))
    cfg["auto_threshold"] = _int(raw.get("auto_threshold"), cfg["auto_threshold"], 0, 10000)
    cfg["auto_target"] = _int(raw.get("auto_target"), cfg["auto_target"], 1, 1000)
    cfg["auto_interval_min"] = _int(raw.get("auto_interval_min"), cfg["auto_interval_min"], 5, 1440)
    cfg["age_from"] = _int_or_none(raw.get("age_from"), 14, 99)
    cfg["age_to"] = _int_or_none(raw.get("age_to"), 14, 99)
    if cfg["age_from"] is not None and cfg["age_to"] is not None and cfg["age_from"] > cfg["age_to"]:
        cfg["age_from"], cfg["age_to"] = cfg["age_to"], cfg["age_from"]
    cfg["country_title"] = str(raw.get("country_title") or "").strip()[:60]
    ids = raw.get("country_ids")
    cfg["country_ids"] = [str(i) for i in ids if str(i).strip().isdigit()][:20] if isinstance(ids, list) else []
    for key in ("has_mobile", "has_email", "has_2fa", "is_closed"):
        cfg[key] = _tri(raw.get(key))
    cfg["is_resell"] = _tri(raw["is_resell"]) if "is_resell" in raw else DEFAULT_CONFIG["is_resell"]
    for key in ("was_used_in_services", "is_on_sale", "was_on_sale"):
        cfg[key] = _tri(raw.get(key, DEFAULT_CONFIG[key])) if key in raw else DEFAULT_CONFIG[key]
    mc = raw.get("mobile_countries", DEFAULT_CONFIG["mobile_countries"])
    if isinstance(mc, str):
        mc = mc.split(",")
    cfg["mobile_countries"] = [str(x).strip()[:60] for x in mc if str(x).strip()][:30] if isinstance(mc, list) else []
    cfg["sold_from"] = _int_or_none(raw.get("sold_from"), 0, 100000)
    cfg["sold_to"] = _int_or_none(raw["sold_to"], 0, 100000) if "sold_to" in raw else DEFAULT_CONFIG["sold_to"]
    if cfg["sold_from"] is not None and cfg["sold_to"] is not None and cfg["sold_from"] > cfg["sold_to"]:
        cfg["sold_from"], cfg["sold_to"] = cfg["sold_to"], cfg["sold_from"]
    cfg["price_from"] = _int_or_none(raw.get("price_from"), 0, 10000)
    sort = str(raw.get("sort") or "cheap").strip()
    cfg["sort"] = sort if sort in {"cheap", "expensive", "old", "new"} else "cheap"
    cfg["need_token"] = True
    types = raw.get("login_types")
    cfg["login_types"] = [t for t in types if t in _LOGIN_TYPES] if isinstance(types, list) else []
    cfg["friends_from"] = _int_or_none(raw.get("friends_from"), 0, 100000)
    cfg["max_price"] = _int(raw.get("max_price"), cfg["max_price"], MIN_PRICE, 10000)
    if cfg["price_from"] is not None and cfg["price_from"] > cfg["max_price"]:
        cfg["price_from"] = None
    cfg["batch_size"] = _int(raw.get("batch_size"), cfg["batch_size"], 1, 100)
    cfg["daily_cap"] = _int(raw.get("daily_cap"), cfg["daily_cap"], 0, 1_000_000)
    cfg["total_cap"] = _int(raw.get("total_cap"), cfg["total_cap"], 0, 10_000_000)
    cfg["reserve"] = _int(raw.get("reserve"), cfg["reserve"], 0, 10_000_000)
    cfg["mark"] = (str(raw.get("mark") or "twinby-soft").strip() or "twinby-soft")[:40]
    cfg["resell_enabled"] = True
    cfg["resell_price"] = _int_or_none(raw.get("resell_price"), MIN_PRICE, 100000)
    return cfg


def load_config(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return sanitize_config({})
    if not isinstance(raw, dict) or raw.get("v") != CONFIG_VERSION:
        return sanitize_config({})  # старый конфиг (с пробным режимом и т.п.) — начинаем с новых настроек по умолчанию
    return sanitize_config(raw)


def build_filter(cfg: dict, country_ids: list[str] | None = None,
                 mobile_country_ids: list[str] | None = None) -> dict[str, Any]:
    """Фильтр в формате API (вложенный dict). Всегда: только активные, цена не выше max_price."""
    price: dict[str, int] = {"to": cfg["max_price"]}
    if cfg.get("price_from") is not None:
        price["from"] = cfg["price_from"]
    flt: dict[str, Any] = {"status": "active", "price": price}
    for key in ("was_used_in_services", "is_on_sale", "was_on_sale"):
        if cfg.get(key) is not None:
            flt[key] = cfg[key]
    sold: dict[str, int] = {}
    if cfg.get("sold_from") is not None:
        sold["from"] = cfg["sold_from"]
    if cfg.get("sold_to") is not None:
        sold["to"] = cfg["sold_to"]
    if sold:
        flt["sold_count"] = sold
    if cfg.get("sort"):
        flt["sort"] = cfg["sort"]
    if cfg.get("is_resell") is not None:
        flt["is_resell"] = cfg["is_resell"]
    if cfg.get("login_types"):
        flt["login_types"] = list(cfg["login_types"])
    extra: dict[str, Any] = {}
    if cfg.get("gender"):
        extra["gender"] = cfg["gender"]
    age: dict[str, int] = {}
    if cfg.get("age_from") is not None:
        age["from"] = cfg["age_from"]
    if cfg.get("age_to") is not None:
        age["to"] = cfg["age_to"]
    if age:
        extra["age"] = age
    ids = country_ids if country_ids is not None else cfg.get("country_ids") or []
    if ids:
        extra["country_ids"] = [str(i) for i in ids]
    if mobile_country_ids:
        extra["mobile_country_ids"] = [str(i) for i in mobile_country_ids]
    for key in ("has_mobile", "has_email", "has_2fa", "is_closed"):
        if cfg.get(key) is not None:
            extra[key] = cfg[key]
    if cfg.get("friends_from") is not None:
        extra["friends_count"] = {"from": cfg["friends_from"]}
    if extra:
        flt["extra"] = extra
    return flt


def flatten_query(prefix: str, value: Any, out: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
    out = [] if out is None else out
    if isinstance(value, dict):
        for key, item in value.items():
            flatten_query(f"{prefix}[{key}]", item, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.append((f"{prefix}[]", str(item)))
    elif isinstance(value, bool):
        out.append((prefix, "1" if value else "0"))
    elif value is not None:
        out.append((prefix, str(value)))
    return out


def plan_count(cfg: dict, balance: float, spent_today: float, spent_total: float, want: int) -> tuple[int, str]:
    """Сколько штук можно купить, если каждая стоит не больше max_price. 0 + причина, если нельзя."""
    price = cfg["max_price"]
    limits = {
        "хочу": want,
        "размер пачки": cfg["batch_size"],
        "баланс (за вычетом резерва)": math.floor((balance - cfg["reserve"]) / price),
        "суточный лимит": math.floor((cfg["daily_cap"] - spent_today) / price),
        "общий лимит": math.floor((cfg["total_cap"] - spent_total) / price),
    }
    name, value = min(limits.items(), key=lambda kv: kv[1])
    count = max(0, int(value))
    return count, ("" if count > 0 else f"упёрлись в лимит: {name}")


# ---------------------------------------------------------------- журнал трат

class Ledger:
    """Журнал покупок. Резерв (pending/unknown) считается потраченным, пока исход не подтверждён."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write(self, rows: list[dict]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows[-500:], ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def counted(row: dict) -> float:
        status = row.get("status")
        if status == "done":
            spent = float(row.get("spent") or 0)
            reserved = float(row.get("reserved") or 0)
            # цена каждого аккаунта ограничена фильтром price.to, поэтому сумма не может превышать резерв
            return min(spent, reserved) if reserved > 0 else spent
        if status in {"pending", "unknown"}:
            return float(row.get("reserved") or 0)
        return 0.0

    def totals(self, day: str) -> tuple[float, float]:
        with self.lock:
            rows = self._read()
        today = sum(self.counted(r) for r in rows if r.get("day") == day)
        return today, sum(self.counted(r) for r in rows)

    def add(self, row: dict) -> None:
        with self.lock:
            rows = self._read()
            rows.append(row)
            self._write(rows)

    def update(self, entry_id: str, **fields: Any) -> None:
        with self.lock:
            rows = self._read()
            for row in rows:
                if row.get("id") == entry_id:
                    row.update(fields)
            self._write(rows)

    def find_by_purchase(self, purchase_id: int) -> dict | None:
        with self.lock:
            for row in self._read():
                if row.get("purchase_id") == purchase_id:
                    return row
        return None

    def recent(self, limit: int = 10) -> list[dict]:
        with self.lock:
            return self._read()[-limit:][::-1]


# ---------------------------------------------------------------- клиент API

class Client:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None, timeout: float = 25.0):
        self._token = token.strip()
        self._http = httpx.Client(base_url=API_BASE, timeout=timeout, transport=transport,
                                  headers={"Accept": "application/json"})

    def close(self) -> None:
        self._http.close()

    def request(self, method: str, path: str, *, params: list[tuple[str, str]] | None = None,
                body: dict | None = None) -> Any:
        try:
            resp = self._http.request(method, path, params=params, json=body,
                                      headers={"Authorization": f"Bearer {self._token}"})
        except httpx.HTTPError as exc:
            raise GovnoError(f"сеть: {type(exc).__name__}", None, False) from None
        if resp.status_code >= 400:
            try:
                detail = str(resp.json().get("message") or "")[:200]
            except Exception:
                detail = ""
            definite = 400 <= resp.status_code < 500 and resp.status_code != 429
            raise GovnoError(f"HTTP {resp.status_code} {detail}".strip(), resp.status_code, definite)
        try:
            return resp.json()
        except ValueError:
            raise GovnoError("ответ не JSON", resp.status_code, False) from None

    # --- чтение
    def balance(self) -> float:
        data = (self.request("GET", "/users/me") or {}).get("data") or {}
        try:
            return float(str(data.get("free_balance") or "0").replace(",", ".").replace(" ", ""))
        except ValueError:
            raise GovnoError("не разобрал free_balance", None, False) from None

    def countries(self) -> list[dict]:
        out: list[dict] = []
        cursor = None
        for _ in range(20):
            params = [("cursor", cursor)] if cursor else None
            page = self.request("GET", "/account_countries", params=params) or {}
            out.extend(x for x in (page.get("data") or []) if isinstance(x, dict))
            cursor = ((page.get("meta") or {}).get("next_cursor"))
            if not cursor:
                break
        return out

    def list_accounts(self, flt: dict, *, sort: str | None = "cheap", pages: int = 1) -> list[dict]:
        out: list[dict] = []
        cursor = None
        for _ in range(max(1, pages)):
            params = flatten_query("filter", flt)
            if sort and "sort" not in flt:
                params.append(("filter[sort]", sort))
            if cursor:
                params.append(("cursor", cursor))
            page = self.request("GET", "/accounts", params=params) or {}
            out.extend(x for x in (page.get("data") or []) if isinstance(x, dict))
            cursor = (page.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        return out

    def count_accounts(self, flt: dict) -> int | None:
        try:
            data = (self.request("GET", "/accounts/count", params=flatten_query("filter", flt)) or {}).get("data")
        except GovnoError:
            return None  # счётчик — только подсказка, покупку из-за него не рвём
        if isinstance(data, bool):
            return None
        if isinstance(data, (int, float)):
            return int(data)
        if isinstance(data, dict):
            for key in ("count", "total"):
                if isinstance(data.get(key), (int, float)):
                    return int(data[key])
        if isinstance(data, list) and len(data) == 1 and isinstance(data[0], (int, float)):
            return int(data[0])
        return None  # формат не подтверждён — не гадаем


def _resolve_titles(items: list[dict], titles: list[str]) -> list[str]:
    out: list[str] = []
    for raw in titles:
        title = raw.strip().casefold()
        if not title:
            continue
        exact = [c for c in items if str(c.get("title", "")).strip().casefold() == title]
        found = exact or [c for c in items if title in str(c.get("title", "")).casefold()]
        if not found:
            raise GovnoError(f"страна «{raw}» не найдена в govno.to", None, True)
        if len(found) > 1 and not exact:
            names = ", ".join(str(c.get("title")) for c in found[:5])
            raise GovnoError(f"под «{raw}» подходит несколько стран: {names}", None, True)
        cid = str(found[0]["id"])
        if cid not in out:
            out.append(cid)
    return out


def resolve_mobile_country_ids(client: Client, cfg: dict) -> list[str]:
    titles = cfg.get("mobile_countries") or []
    return _resolve_titles(client.countries(), titles) if titles else []


def resolve_country_ids(client: Client, cfg: dict) -> list[str]:
    if cfg.get("country_ids"):
        return list(cfg["country_ids"])
    title = (cfg.get("country_title") or "").strip().casefold()
    if not title:
        return []
    items = client.countries()
    exact = [c for c in items if str(c.get("title", "")).strip().casefold() == title]
    found = exact or [c for c in items if title in str(c.get("title", "")).casefold()]
    if not found:
        raise GovnoError(f"страна «{cfg['country_title']}» не найдена в govno.to", None, True)
    if len(found) > 1 and not exact:
        names = ", ".join(str(c.get("title")) for c in found[:5])
        raise GovnoError(f"под «{cfg['country_title']}» подходит несколько стран: {names}", None, True)
    return [str(found[0]["id"])]


# ---------------------------------------------------------------- сервис покупки

class Buyer:
    def __init__(self, *, token: str, config_path: Path, ledger_path: Path,
                 pool_add: Callable[[list[dict]], int], pool_free: Callable[[], int],
                 pool_resell_candidates: Callable[[], list[dict]] | None = None,
                 pool_mark: Callable[..., None] | None = None,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 today: Callable[[], str] | None = None):
        self._token = token
        self.config_path = config_path
        self.ledger = Ledger(ledger_path)
        self._pool_add = pool_add
        self._pool_free = pool_free
        self._pool_resell_candidates = pool_resell_candidates or (lambda: [])
        self._pool_mark = pool_mark or (lambda govno_id, **fields: None)
        self._transport = transport
        self._sleep = sleep
        self._today = today or (lambda: datetime.now().strftime("%Y-%m-%d"))
        self._run_lock = threading.Lock()
        self.log: deque[str] = deque(maxlen=60)
        self.running = False

    # --- мелочи
    def _say(self, text: str) -> None:
        self.log.append(f"{datetime.now().strftime('%H:%M:%S')} {text}")

    def _client(self) -> Client:
        return Client(self._token, self._transport)

    def config(self) -> dict:
        return load_config(self.config_path)

    def save_config(self, raw: dict) -> dict:
        cfg = sanitize_config(raw)
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.config_path)
        return cfg

    # --- подбор без покупки
    def preview(self, want: int | None = None) -> dict:
        cfg = self.config()
        client = self._client()
        try:
            self.reconcile(client)
            ids = resolve_country_ids(client, cfg)
            flt = build_filter(cfg, ids, resolve_mobile_country_ids(client, cfg))
            balance = client.balance()
            matches = client.count_accounts(flt)
            sample = client.list_accounts(flt, pages=1)[:10]
        finally:
            client.close()
        today, total = self.ledger.totals(self._today())
        count, why = plan_count(cfg, balance, today, total, want or cfg["batch_size"])
        prices = [int(a.get("price") or 0) for a in sample]
        return {
            "balance": balance, "matches": matches, "sample_prices": prices,
            "sample_ids": [a.get("id") for a in sample],
            "can_buy": count, "reason": why, "max_cost": count * cfg["max_price"],
            "spent_today": today, "spent_total": total,
        }

    # --- реальная покупка
    def buy(self, want: int | None = None, *, auto: bool = False, relax: bool = False) -> dict:
        cfg = self.config()
        if not self._run_lock.acquire(blocking=False):
            raise GovnoError("Другая покупка уже идёт.", None, True)
        self.running = True
        client = self._client()
        try:
            self.reconcile(client)
            ids = resolve_country_ids(client, cfg)
            flt = build_filter(cfg, ids, resolve_mobile_country_ids(client, cfg))
            if relax and "is_resell" in flt:
                del flt["is_resell"]
                self._say("ослабляю фильтр: «Перепродажа» не учитываю")
            elif "is_resell" in flt and client.count_accounts(flt) == 0:
                del flt["is_resell"]
                self._say("по строгому фильтру пусто — «Перепродажа» не учитываю")
            balance = client.balance()
            today, total = self.ledger.totals(self._today())
            count, why = plan_count(cfg, balance, today, total, want or cfg["batch_size"])
            if count <= 0:
                self._say(f"покупка отменена: {why}")
                return {"bought": 0, "reason": why}
            entry_id = f"{int(time.time() * 1000)}"
            reserved = count * cfg["max_price"]
            self.ledger.add({"id": entry_id, "ts": datetime.now().isoformat(timespec="seconds"),
                             "day": self._today(), "count": count, "reserved": reserved, "spent": 0,
                             "status": "pending", "purchase_id": None, "auto": auto, "note": ""})
            self._say(f"{'авто: ' if auto else ''}заказываю {count} шт, цена до {cfg['max_price']} ₽ (резерв {reserved} ₽)")
            body = {"count": count, "mark": cfg["mark"], "need_token": bool(cfg["need_token"]), "filter": flt}
            try:
                resp = client.request("POST", "/account_purchases", body=body)
            except GovnoError as exc:
                if exc.definite_failure:
                    self.ledger.update(entry_id, status="failed", note=str(exc))
                else:
                    self.ledger.update(entry_id, status="unknown", note=str(exc))
                    self._say(f"исход покупки неизвестен ({exc}) — резерв {reserved} ₽ удержан, проверь govno.to")
                self._say(f"покупка не удалась: {exc}")
                raise
            purchase_id = int(((resp or {}).get("data") or {}).get("id") or 0)
            if not purchase_id:
                self.ledger.update(entry_id, status="unknown", note="нет id покупки в ответе")
                raise GovnoError("в ответе нет id покупки — резерв удержан, проверь govno.to", None, False)
            self.ledger.update(entry_id, purchase_id=purchase_id)
            return self._finish(client, entry_id, purchase_id, reserved, count)
        finally:
            client.close()
            self.running = False
            self._run_lock.release()

    def collect(self, purchase_id: int, force: bool = False) -> dict:
        """Забрать результат уже созданной покупки (если ждать не дождались или нужно перечитать)."""
        row = self.ledger.find_by_purchase(purchase_id)
        if row is None:
            raise GovnoError("такой покупки нет в журнале софта", None, True)
        if row.get("status") == "done" and not force:
            raise GovnoError("эта покупка уже забрана", None, True)
        if not self._run_lock.acquire(blocking=False):
            raise GovnoError("Другая покупка уже идёт.", None, True)
        self.running = True
        client = self._client()
        try:
            return self._finish(client, row["id"], purchase_id, float(row.get("reserved") or 0),
                                int(row.get("count") or 1))
        finally:
            client.close()
            self.running = False
            self._run_lock.release()

    @staticmethod
    def _bought_count(info: dict) -> int | None:
        match = re.match(r"\s*(\d+)", str(info.get("accounts_count") if isinstance(info, dict) else ""))
        return int(match.group(1)) if match else None

    def reconcile(self, client: Client) -> None:
        """Дозакрывает записи журнала, у которых исход был неизвестен, но магазин уже закончил покупку."""
        for row in self.ledger.recent(50):
            if row.get("status") in {"pending", "unknown"} and row.get("purchase_id"):
                try:
                    self._finish(client, row["id"], int(row["purchase_id"]), float(row.get("reserved") or 0),
                                 int(row.get("count") or 1), wait=False)
                except GovnoError:
                    continue

    def _purchased_accounts(self, client: Client, purchase_id: int, expected: int) -> list[dict]:
        """Аккаунты именно этой покупки: через логи покупки (надёжно), запасной путь — список с локальной проверкой purchase_id."""
        ids: list[int] = []
        try:
            logs = client.request("GET", f"/account_purchases/{purchase_id}/logs") or {}
            for row in logs.get("data") or []:
                if isinstance(row, dict) and row.get("status") == "completed" and row.get("account_id"):
                    ids.append(int(row["account_id"]))
        except GovnoError:
            ids = []
        accounts: list[dict] = []
        for aid in ids[:expected]:
            resp = client.request("GET", f"/accounts/{aid}")
            acc = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else resp
            if isinstance(acc, dict):
                accounts.append(acc)
        if accounts:
            return accounts
        for extra_status in (None, "purchased", "sold"):
            flt: dict[str, Any] = {"account_purchase_id": purchase_id}
            if extra_status:
                flt["status"] = extra_status
            # фильтр на стороне магазина мог не сработать — берём только то, что явно принадлежит покупке
            found = [a for a in client.list_accounts(flt, sort=None, pages=3) if a.get("purchase_id") == purchase_id]
            if found:
                return found[:expected]
        return []

    def _finish(self, client: Client, entry_id: str, purchase_id: int, reserved: float, expected: int = 1,
                wait: bool = True) -> dict:
        status = ""
        info: dict = {}
        for _ in range(60 if wait else 1):  # до ~3 минут
            info = ((client.request("GET", f"/account_purchases/{purchase_id}") or {}).get("data") or {})
            status = str(info.get("status") or "")
            if status in {"completed", "failed"}:
                break
            if wait:
                self._sleep(3)
        if status == "failed":
            reason = str((info or {}).get("reason") or "")[:200]
            self._say(f"покупка #{purchase_id} провалилась на стороне магазина: {reason}")
            # частично выполненная покупка тоже может иметь аккаунты — забираем что есть
        elif status != "completed":
            if wait:
                self.ledger.update(entry_id, status="unknown", note=f"статус {status or '?'} после ожидания")
                self._say(f"покупка #{purchase_id} ещё не завершена — нажми «Забрать» позже")
            return {"bought": 0, "purchase_id": purchase_id, "pending": True}

        accounts = [] if self._bought_count(info) == 0 else self._purchased_accounts(client, purchase_id, expected)
        entries: list[dict] = []
        spent = 0
        no_token = 0
        for acc in accounts:
            spent += int(acc.get("price") or 0)
            token = str(acc.get("token") or "").strip()
            login = str(acc.get("login") or "").strip()
            if not token:
                no_token += 1
                continue
            password = str(acc.get("password") or acc.get("original_password") or "")
            entries.append({"id": login, "pass": password, "token": token, "govno_id": acc.get("id"), "govno_price": int(acc.get("price") or 0) or None})
        added = self._pool_add(entries) if entries else 0
        spent = min(spent, reserved) if reserved > 0 else spent
        if accounts or status == "failed":
            self.ledger.update(entry_id, status="done", spent=spent,
                               note=f"получено {len(accounts)}, в пул {added}, без токена {no_token}")
        elif self._bought_count(info) == 0:
            # магазин сам пишет «0 из N»: ничего не куплено, деньги не списаны — резерв снимаем
            self.ledger.update(entry_id, status="done", spent=0, note="магазин ничего не купил (0 аккаунтов)")
        else:
            self.ledger.update(entry_id, status="unknown", note="покупка завершена, но аккаунтов не вернулось")
        self._say(f"покупка #{purchase_id}: получено {len(accounts)}, в пул добавлено {added}, "
                  f"без токена {no_token}, потрачено {spent} ₽")
        return {"bought": len(accounts), "added_to_pool": added, "no_token": no_token,
                "tokens": [e["token"] for e in entries],
                "spent": spent, "purchase_id": purchase_id}

    # --- перепродажа после регистрации
    def resell_sweep(self) -> dict:
        """Выставляет на продажу в govno.to купленные аккаунты, которые уже успешно зарегистрированы в Twinby."""
        cfg = self.config()
        fixed = cfg["resell_price"]
        if not cfg["resell_enabled"]:
            return {"resold": 0, "failed": 0, "skipped": "перепродажа выключена"}
        items = self._pool_resell_candidates()
        if not items:
            return {"resold": 0, "failed": 0}
        client = self._client()
        resold = failed = 0
        try:
            for item in items:
                gid = item.get("govno_id")
                if not gid:
                    continue
                try:
                    price = fixed if fixed is not None else item.get("govno_price")
                    if price is None:  # запись без цены покупки — спросим магазин
                        resp = client.request("GET", f"/accounts/{int(gid)}")
                        acc = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else resp
                        price = int((acc or {}).get("price") or 0) or None
                    if price is None:
                        raise GovnoError("не знаю цену покупки", None, True)
                    price = max(MIN_PRICE, int(price))
                    body = {"price": price, "was_used_in_services": True, "mark": cfg["mark"]}
                    client.request("POST", f"/accounts/{int(gid)}/resell", body=body)
                except GovnoError as exc:
                    attempts = int(item.get("resell_attempts") or 0) + 1
                    if exc.definite_failure or attempts >= 3:
                        self._pool_mark(gid, resell_failed=True, resell_error=str(exc)[:200], resell_attempts=attempts)
                        self._say(f"перепродажа #{gid} не удалась: {exc}")
                    else:
                        self._pool_mark(gid, resell_attempts=attempts)
                    failed += 1
                    continue
                self._pool_mark(gid, resold=True, resold_price=price)
                resold += 1
                self._say(f"аккаунт #{gid} выставлен на продажу за {price} ₽")
        finally:
            client.close()
        return {"resold": resold, "failed": failed}

    def start_resell_loop(self) -> threading.Thread:
        def loop() -> None:
            while True:
                try:
                    self.resell_sweep()
                except Exception as exc:
                    self._say(f"перепродажа: ошибка {type(exc).__name__}")
                self._sleep(60)

        thread = threading.Thread(target=loop, name="govno-resell", daemon=True)
        thread.start()
        return thread

    # --- автодокупка
    def auto_tick(self) -> None:
        cfg = self.config()
        if not cfg["auto_enabled"] or cfg["dry_run"] or self.running:
            return
        free = self._pool_free()
        if free >= cfg["auto_threshold"]:
            return
        want = max(1, cfg["auto_target"] - free)
        try:
            self.buy(want, auto=True)
        except GovnoError as exc:
            self._say(f"авто: {exc}")

    def start_auto(self) -> threading.Thread:
        def loop() -> None:
            while True:
                try:
                    self.auto_tick()
                except Exception as exc:  # поток не должен умереть
                    self._say(f"авто: ошибка {type(exc).__name__}")
                self._sleep(max(5, self.config()["auto_interval_min"]) * 60)

        thread = threading.Thread(target=loop, name="govno-auto", daemon=True)
        thread.start()
        return thread
