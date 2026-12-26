from __future__ import annotations

"""Лёгкий Telegram-бот без внешних SDK — только long-polling через голый Bot API
(httpx), чтобы не тащить ещё одну зависимость. Хранит токен и id чатов в
JSON-файле рядом с остальными данными приложения (НЕ в git — см. .gitignore),
либо берёт токен из переменной окружения TELEGRAM_BOT_TOKEN (так удобнее на
Northflank: не хранить секрет в файле на volume).

Использование со стороны app.py:
    TELEGRAM_BOT = TelegramBot(DATA_DIR, token=os.environ.get("TELEGRAM_BOT_TOKEN"))
    TELEGRAM_BOT.stats_provider = lambda: "...текст отчёта..."
    TELEGRAM_BOT.status_provider = lambda: "...текст статуса..."
    TELEGRAM_BOT.start()
    ...
    TELEGRAM_BOT.send("рассылка для пресета X завершена")
"""

import json
import secrets
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import httpx

API_URL = "https://api.telegram.org/bot{token}/{method}"
POLL_TIMEOUT_SEC = 25


class TelegramBot:
    def __init__(self, data_dir: Path, token: str | None = None):
        self.config_file = data_dir / "telegram_config.json"
        self._lock = threading.RLock()
        self.stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        # Вызываются из бота по командам /stats и /status — app.py подставляет
        # сюда функции, которые собирают текст отчёта из своих данных.
        self.stats_provider = None
        self.status_provider = None
        # Если задан — именно он используется для авто-отчёта в 22:30 вместо
        # stats_provider (чтобы туда можно было добавить план на завтра и т.п.).
        self.evening_provider = None
        # app.py может зарегистрировать свои команды: {"/plan": lambda chat_id, args: "текст ответа"}.
        self.command_handlers: dict[str, "object"] = {}
        # Дописывается в конец /help и приветствия /start.
        self.extra_help = ""

        cfg = self._read_config()
        self.token = (token or cfg.get("token") or "").strip()
        self.chat_ids: set[int] = set(cfg.get("chat_ids") or [])
        self.offset = int(cfg.get("offset") or 0)
        self.last_daily_report_day = cfg.get("last_daily_report_day") or ""
        # Без кода /start просто игнорится — иначе кто угодно, кто угадает имя
        # бота, мог бы сам себя подписать на твои отчёты.
        self.access_code = cfg.get("access_code") or secrets.token_urlsafe(6)
        if not cfg.get("access_code"):
            self._save_config()

    # ---- хранение ----

    def _read_config(self) -> dict:
        try:
            if self.config_file.exists():
                return json.loads(self.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        return {}

    def _save_config(self) -> None:
        data = {
            "token": self.token,
            "chat_ids": sorted(self.chat_ids),
            "offset": self.offset,
            "last_daily_report_day": self.last_daily_report_day,
            "access_code": self.access_code,
        }
        try:
            self.config_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    @property
    def configured(self) -> bool:
        return bool(self.token)

    # ---- низкоуровневые вызовы Bot API ----

    def _call(self, method: str, **params) -> dict:
        url = API_URL.format(token=self.token, method=method)
        resp = httpx.post(url, data=params, timeout=POLL_TIMEOUT_SEC + 10)
        resp.raise_for_status()
        return resp.json()

    def set_menu_button(self, url: str, text: str = "Открыть приложение") -> None:
        """Ставит постоянную кнопку меню (рядом со скрепкой во вводе сообщения) у бота,
        открывающую Mini App по `url` — одинаково для всех чатов. Можно звать повторно,
        Telegram просто перезапишет на тот же/новый URL."""
        if not self.configured or not url:
            return
        try:
            self._call("setChatMenuButton", menu_button=json.dumps(
                {"type": "web_app", "text": text, "web_app": {"url": url}}
            ))
        except Exception:
            traceback.print_exc()

    def send(self, text: str, chat_id: int | None = None) -> None:
        """chat_id=None -> разослать всем, кто писал боту /start."""
        if not self.configured or not text:
            return
        targets = [chat_id] if chat_id is not None else list(self.chat_ids)
        for cid in targets:
            try:
                self._call("sendMessage", chat_id=cid, text=text)
            except Exception:
                pass

    # ---- фоновый поток: long-polling команд + раз в сутки авто-отчёт ----

    def start(self) -> None:
        if not self.configured or self._thread:
            return
        self.stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="telegram-bot")
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._poll_once()
            except Exception:
                traceback.print_exc()
                self.stop_event.wait(5)
            self._maybe_send_daily_report()

    def _poll_once(self) -> None:
        resp = self._call("getUpdates", offset=self.offset + 1, timeout=POLL_TIMEOUT_SEC)
        updates = resp.get("result") or []
        for update in updates:
            self.offset = max(self.offset, int(update.get("update_id") or 0))
            try:
                self._handle_update(update)
            except Exception:
                traceback.print_exc()
        if updates:
            with self._lock:
                self._save_config()

    def _handle_update(self, update: dict) -> None:
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()
        if not chat_id or not text:
            return
        command = text.split()[0].split("@")[0].lower()

        if command == "/start":
            if chat_id in self.chat_ids:
                self.send("Уже подключено.\n\n/status — что происходит сейчас\n/stats — отчёт за сегодня\n/stop — отписаться",
                          chat_id=chat_id)
                return
            parts = text.split(maxsplit=1)
            code = parts[1].strip() if len(parts) > 1 else ""
            if code != self.access_code:
                # Чужой/угадавший имя бота — отвечаем так же, как на неизвестную
                # команду, чтобы не подсказывать, что тут вообще нужен код.
                self.send("Не знаю такую команду. /help — список команд.", chat_id=chat_id)
                return
            with self._lock:
                self.chat_ids.add(chat_id)
                self._save_config()
            self.send("Подключено. Буду слать сюда отчёты и уведомления."
                      "\n\n/status — что происходит сейчас\n/stats — отчёт за сегодня\n/stop — отписаться"
                      + self.extra_help,
                      chat_id=chat_id)
        elif command == "/stop":
            with self._lock:
                self.chat_ids.discard(chat_id)
                self._save_config()
            self.send("Отписал от уведомлений. /start — чтобы подключить обратно.", chat_id=chat_id)
        elif command == "/stats":
            self.send(self._safe_report(self.stats_provider, "статистика пока недоступна"), chat_id=chat_id)
        elif command == "/status":
            self.send(self._safe_report(self.status_provider, "статус пока недоступен"), chat_id=chat_id)
        elif command == "/help":
            self.send("/status — что происходит сейчас\n/stats — отчёт за сегодня\n/stop — отписаться" + self.extra_help,
                      chat_id=chat_id)
        elif command in self.command_handlers:
            parts = text.split(maxsplit=1)
            args = parts[1].strip() if len(parts) > 1 else ""
            try:
                reply = self.command_handlers[command](chat_id, args) or "Готово."
            except Exception:
                traceback.print_exc()
                reply = "Не получилось выполнить команду (ошибка на сервере)."
            self.send(reply, chat_id=chat_id)
        else:
            self.send("Не знаю такую команду. /help — список команд.", chat_id=chat_id)

    @staticmethod
    def _safe_report(provider, fallback: str) -> str:
        if not provider:
            return fallback
        try:
            return provider() or fallback
        except Exception:
            traceback.print_exc()
            return "Не получилось собрать отчёт (ошибка на сервере)."

    def _maybe_send_daily_report(self) -> None:
        """Раз в сутки, около 22:30 (время закрытия смены), шлёт вечерний отчёт
        всем подписанным чатам: evening_provider, если задан, иначе просто stats_provider."""
        now = datetime.now()
        today_key = now.strftime("%d.%m.%Y")
        if now.hour != 22 or now.minute < 30:
            return
        provider = self.evening_provider or self.stats_provider
        if self.last_daily_report_day == today_key or not self.chat_ids or not provider:
            return
        text = self._safe_report(provider, "")
        if text:
            self.send(text)
        with self._lock:
            self.last_daily_report_day = today_key
            self._save_config()
