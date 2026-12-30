"""Дополнительные temp-mail провайдеры для multitempmail (подключаются через @register).

Библиотека из коробки знает 5 сервисов (mail.tm, catchmail.io, tempmail.lol, mail.cx,
mail.td), из которых без платного ключа реально работают один-два. Здесь — ещё 7 сервисов
с открытым API без ключей. ПРОВЕРЕНО живым тестом (2026-12-30): на каждый создан ящик,
на него отправлен настоящий запрос кода Twinby (POST /api/auth/v3/auth/init -> 202) и
письмо "Подтверди авторизацию" с кодом реально пришло и прочиталось через API:

    guerrilla     GuerrillaMail            (sharklasers / guerrillamailblock)
    tempmailplus  tempmail.plus            (fexpost.com, fexbox.org, mailto.plus, merepost.com)
    maildrop      maildrop.cc
    tempmailio    temp-mail.io             (много своих доменов)
    tenminutemail 10minutemail.net         (живёт 10 минут — на регистрацию хватает)
    dropmail      dropmail.me              (GraphQL)
    mailnesia     mailnesia.com            (HTML-скрейп)

Все они реализуют тот же контракт BaseProvider (create/attach/messages/message), поэтому
в app.py работают через те же TempMailClient(provider=...).create() / .mailbox(...), что
и встроенные. Для провайдеров, у которых для повторного подключения нужна сессия
(guerrilla, 10minutemail, dropmail), она кладётся в Mailbox.token — app.py уже сохраняет
его в анкете (email_token), так что кнопка "Код с почты" продолжает работать.

ВАЖНО про результат: Twinby принимает запрос кода на любой из этих доменов (202), но
баны приходят уже после регистрации (см. EMAIL_PROVIDER_LABELS в app.py) — какие из них
банятся, покажет A/B по подписи сервиса рядом с email в карточке анкеты.
"""

from __future__ import annotations

import html as _html
import random
import re
import string
import time
from typing import Any
from urllib.parse import quote

from multitempmail.base import BaseProvider, register
from multitempmail.caps import Cap
from multitempmail.errors import AuthenticationError, ProviderError
from multitempmail.models import Mailbox, Message
from multitempmail.utils import parse_dt, random_local_part

_ALNUM = string.ascii_lowercase + string.digits


def _html_to_text(raw: str | None) -> str:
    """HTML -> простой текст. Нужен, чтобы extract_otp не цеплял шестизначные цвета из CSS
    (#212121 и т.п.) раньше настоящего кода в теле письма."""
    if not raw:
        return ""
    raw = re.sub(r"(?is)<(style|script|head|title)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<\s*(br|/p|/div|/tr|/h\d)\b[^>]*>", "\n", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    raw = _html.unescape(raw)
    return re.sub(r"[ \t\r\f\v]+", " ", raw).strip()


def _local(address: str) -> str:
    return address.split("@", 1)[0]


def _strip_angle(sender: str | None) -> str | None:
    if not sender:
        return None
    m = re.search(r"<([^>]+)>", sender)
    return (m.group(1) if m else sender).strip() or None


_READ_CAPS = frozenset({Cap.CREATE, Cap.LIST, Cap.READ})


# ─────────────────────────────── GuerrillaMail ───────────────────────────────
@register("guerrilla")
class GuerrillaProvider(BaseProvider):
    """GuerrillaMail (https://www.guerrillamail.com/GuerrillaMailAPI.html).

    Ящик живёт в сессии: ``sid_token`` кладём в Mailbox.token."""

    name = "guerrilla"
    display_name = "GuerrillaMail"
    base_url = "https://api.guerrillamail.com"
    default_priority = 60
    known_domains = ("guerrillamailblock.com", "sharklasers.com")
    capabilities = _READ_CAPS

    def _api(self, func: str, sid: str | None = None, **params: Any) -> dict[str, Any]:
        q: dict[str, Any] = {"f": func, "ip": "127.0.0.1", "agent": "Mozilla/5.0"}
        if sid:
            q["sid_token"] = sid
        q.update(params)
        data = self._request("GET", "/ajax.php", params=q).json()
        return data if isinstance(data, dict) else {}

    def create(self, **_: Any) -> Mailbox:  # type: ignore[override]
        data = self._api("get_email_address", lang="en")
        address, sid = data.get("email_addr"), data.get("sid_token")
        if not address or not sid:
            raise ProviderError("guerrillamail не отдал адрес/сессию")
        return Mailbox(provider=self.name, address=address, token=sid, raw=data, _provider=self)

    def attach(self, address: str, token: str | None = None, password: str | None = None,
               **extra: Any) -> Mailbox:  # type: ignore[override]
        if not token:
            # Сессии нет — заводим новую и переключаем её на нужное имя ящика.
            data = self._api("get_email_address", lang="en")
            token = data.get("sid_token")
            if not token:
                raise AuthenticationError("guerrillamail не отдал сессию")
            self._api("set_email_user", token, email_user=_local(address), lang="en")
        return Mailbox(provider=self.name, address=address, token=token, _provider=self)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        data = self._api("get_email_list", mailbox.token, offset=0)   # check_email отдаёт только новое с прошлого опроса
        out = []
        for item in data.get("list") or []:
            ts = int(item.get("mail_timestamp") or 0)
            out.append(Message(
                id=str(item.get("mail_id")), sender=item.get("mail_from") or None,
                subject=item.get("mail_subject"),
                created_at=parse_dt(ts) if ts > 0 else None, raw=item))
        return out

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        item = self._api("fetch_email", mailbox.token, email_id=message_id)
        body = item.get("mail_body") or ""
        ts = int(item.get("mail_timestamp") or 0)
        return Message(
            id=str(item.get("mail_id") or message_id), sender=item.get("mail_from") or None,
            subject=item.get("mail_subject"), body_text=_html_to_text(body) or None,
            body_html=body or None, created_at=parse_dt(ts) if ts > 0 else None, raw=item)


# ─────────────────────────────── tempmail.plus ───────────────────────────────
@register("tempmailplus")
class TempMailPlusProvider(BaseProvider):
    """tempmail.plus — адрес любой на их доменах, ящик неявный (как catchmail)."""

    name = "tempmailplus"
    display_name = "tempmail.plus"
    base_url = "https://tempmail.plus"
    default_priority = 60
    known_domains = ("fexpost.com", "fexbox.org", "mailto.plus", "merepost.com")
    capabilities = _READ_CAPS

    def create(self, *, domain: str | None = None, local_part: str | None = None,
               **_: Any) -> Mailbox:  # type: ignore[override]
        domain = domain or random.choice(self.known_domains)
        return Mailbox(provider=self.name, address=f"{local_part or random_local_part(length=10)}@{domain}",
                       _provider=self)

    def attach(self, address: str, **extra: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name, address=address, _provider=self)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        data = self._request("GET", "/api/mails",
                             params={"email": mailbox.address, "limit": 30, "epin": ""}).json()
        return [Message(
            id=str(m["mail_id"]), sender=m.get("from_mail") or None, subject=m.get("subject"),
            created_at=parse_dt(m.get("timestamp")), raw=m) for m in (data.get("mail_list") or [])]

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        d = self._request("GET", f"/api/mails/{message_id}",
                          params={"email": mailbox.address, "epin": ""}).json()
        html_body = d.get("html") or ""
        return Message(
            id=str(message_id), sender=d.get("from_mail") or None, subject=d.get("subject"),
            body_text=(d.get("text") or _html_to_text(html_body) or None),
            body_html=html_body or None, raw=d)


# ───────────────────────────────── maildrop.cc ───────────────────────────────
@register("maildrop")
class MaildropProvider(BaseProvider):
    """maildrop.cc — GraphQL, ящик неявный (любое имя @maildrop.cc)."""

    name = "maildrop"
    display_name = "maildrop.cc"
    base_url = "https://api.maildrop.cc"
    default_priority = 60
    known_domains = ("maildrop.cc",)
    capabilities = _READ_CAPS

    def _gql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        data = self._request("POST", "/graphql", json={"query": query, "variables": variables}).json()
        if data.get("errors"):
            raise ProviderError(f"maildrop: {str(data['errors'])[:200]}")
        return data.get("data") or {}

    def create(self, *, local_part: str | None = None, **_: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name,
                       address=f"{local_part or random_local_part(length=10)}@maildrop.cc", _provider=self)

    def attach(self, address: str, **extra: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name, address=address, _provider=self)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        data = self._gql(
            "query($m:String!){inbox(mailbox:$m){id headerfrom subject date}}",
            {"m": _local(mailbox.address)})
        return [Message(id=str(m["id"]), sender=m.get("headerfrom") or None, subject=m.get("subject"),
                        created_at=parse_dt(m.get("date")), raw=m) for m in (data.get("inbox") or [])]

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        data = self._gql(
            "query($m:String!,$i:String!){message(mailbox:$m,id:$i){id headerfrom subject date html data}}",
            {"m": _local(mailbox.address), "i": message_id})
        m = data.get("message") or {}
        html_body = m.get("html") or ""
        return Message(
            id=str(message_id), sender=m.get("headerfrom") or None, subject=m.get("subject"),
            body_text=_html_to_text(html_body) or None, body_html=html_body or None,
            created_at=parse_dt(m.get("date")), raw={k: v for k, v in m.items() if k != "data"})


# ─────────────────────────────────── temp-mail.io ────────────────────────────
@register("tempmailio")
class TempMailIoProvider(BaseProvider):
    """temp-mail.io (внутренний API сайта). В списке писем уже есть тела."""

    name = "tempmailio"
    display_name = "temp-mail.io"
    base_url = "https://api.internal.temp-mail.io"
    default_priority = 60
    capabilities = _READ_CAPS

    def create(self, *, domain: str | None = None, **_: Any) -> Mailbox:  # type: ignore[override]
        payload: dict[str, Any] = {"min_name_length": 10, "max_name_length": 10}
        if domain:
            payload["domain"] = domain
        data = self._request("POST", "/api/v3/email/new", json=payload).json()
        if not data.get("email"):
            raise ProviderError("temp-mail.io не отдал адрес")
        return Mailbox(provider=self.name, address=data["email"], token=data.get("token"),
                       raw=data, _provider=self)

    def attach(self, address: str, token: str | None = None, password: str | None = None,
               **extra: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name, address=address, token=token, _provider=self)

    @staticmethod
    def _map(m: dict[str, Any]) -> Message:
        html_body = m.get("body_html") or ""
        return Message(
            id=str(m["id"]), sender=_strip_angle(m.get("from")), subject=m.get("subject"),
            body_text=(m.get("body_text") or _html_to_text(html_body) or None),
            body_html=html_body or None, created_at=parse_dt(m.get("created_at")), raw=m)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        data = self._request("GET", f"/api/v3/email/{quote(mailbox.address, safe='@')}/messages").json()
        return [self._map(m) for m in (data if isinstance(data, list) else [])]

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        for m in self.messages(mailbox):
            if m.id == str(message_id):
                return m
        raise ProviderError(f"temp-mail.io: письмо {message_id} не найдено")


# ─────────────────────────────── 10minutemail.net ────────────────────────────
@register("tenminutemail")
class TenMinuteMailProvider(BaseProvider):
    """10minutemail.net — ящик привязан к cookie-сессии TENMM_G1_SESSION (кладём в token)."""

    name = "tenminutemail"
    display_name = "10minutemail.net"
    base_url = "https://10minutemail.net"
    default_priority = 60
    capabilities = _READ_CAPS

    @staticmethod
    def _cookie(sess: str | None) -> dict[str, str]:
        return {"Cookie": f"TENMM_G1_SESSION={sess}; lang=en"}

    def create(self, **_: Any) -> Mailbox:  # type: ignore[override]
        self.http._client.cookies.clear()          # общий cookie-jar не должен подмешивать чужую сессию
        data = self._request("GET", "/address.api.php", params={"new": 1}).json()
        self.http._client.cookies.clear()
        address, sess = data.get("mail_get_mail"), data.get("session_id")
        if not address or not sess:
            raise ProviderError("10minutemail не отдал адрес/сессию")
        return Mailbox(provider=self.name, address=address, token=sess, raw=data, _provider=self)

    def attach(self, address: str, token: str | None = None, password: str | None = None,
               **extra: Any) -> Mailbox:  # type: ignore[override]
        if not token:
            raise AuthenticationError("10minutemail: нужна сессия (token), по адресу ящик не открыть")
        return Mailbox(provider=self.name, address=address, token=token, _provider=self)

    def _get(self, path: str, mailbox: Mailbox, **params: Any) -> Any:
        self.http._client.cookies.clear()
        return self._request("GET", path, params=params or None, headers=self._cookie(mailbox.token)).json()

    def messages(self, mailbox: Mailbox) -> list[Message]:
        data = self._get("/address.api.php", mailbox)
        return [Message(
            id=str(m["mail_id"]), sender=_strip_angle(m.get("from")), subject=m.get("subject"),
            created_at=parse_dt(m.get("datetime")), raw=m) for m in (data.get("mail_list") or [])]

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        d = self._get("/mail.api.php", mailbox, mailid=message_id)
        plain = d.get("plain") or []
        html_parts = d.get("html") or []
        plain_text = "\n".join(plain) if isinstance(plain, list) else str(plain)
        html_text = "".join(html_parts) if isinstance(html_parts, list) else str(html_parts)
        return Message(
            id=str(message_id), sender=_strip_angle(d.get("from")), subject=d.get("subject"),
            body_text=(plain_text.strip() or _html_to_text(html_text) or None),
            body_html=html_text or None, created_at=parse_dt(d.get("datetime")),
            raw={k: v for k, v in d.items() if k not in ("html", "plain", "plain_link", "html_to_plain")})


# ───────────────────────────────── dropmail.me ───────────────────────────────
@register("dropmail")
class DropmailProvider(BaseProvider):
    """dropmail.me — GraphQL. token = "<api_token>|<session_id>"."""

    name = "dropmail"
    display_name = "dropmail.me"
    base_url = "https://dropmail.me"
    default_priority = 60
    capabilities = _READ_CAPS

    def _gql(self, token: str, query: str) -> dict[str, Any]:
        data = self._request("POST", f"/api/graphql/{token}", json={"query": query}).json()
        if data.get("errors"):
            raise ProviderError(f"dropmail: {str(data['errors'])[:200]}")
        return data.get("data") or {}

    def create(self, **_: Any) -> Mailbox:  # type: ignore[override]
        api_token = self._request("POST", "/api/token/generate",
                                  json={"type": "af", "lifetime": "1d"}).json().get("token")
        if not api_token:
            raise ProviderError("dropmail не выдал токен")
        sess = self._gql(api_token, "mutation{introduceSession{id expiresAt addresses{address}}}"
                         ).get("introduceSession") or {}
        addrs = sess.get("addresses") or []
        if not sess.get("id") or not addrs:
            raise ProviderError("dropmail не создал сессию")
        return Mailbox(provider=self.name, address=addrs[0]["address"],
                       token=f"{api_token}|{sess['id']}", expires_at=parse_dt(sess.get("expiresAt")),
                       raw=sess, _provider=self)

    def attach(self, address: str, token: str | None = None, password: str | None = None,
               **extra: Any) -> Mailbox:  # type: ignore[override]
        if not token or "|" not in token:
            raise AuthenticationError("dropmail: нужна сессия (token), по адресу ящик не открыть")
        return Mailbox(provider=self.name, address=address, token=token, _provider=self)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        api_token, sid = (mailbox.token or "").split("|", 1)
        data = self._gql(api_token, 'query{session(id:"%s"){mails{id fromAddr headerSubject '
                                    'text html receivedAt}}}' % sid)
        out = []
        for m in ((data.get("session") or {}).get("mails") or []):
            html_body = m.get("html") or ""
            out.append(Message(
                id=str(m["id"]), sender=m.get("fromAddr") or None, subject=m.get("headerSubject"),
                body_text=(m.get("text") or _html_to_text(html_body) or None),
                body_html=html_body or None, created_at=parse_dt(m.get("receivedAt")), raw={}))
        return out

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        for m in self.messages(mailbox):
            if m.id == str(message_id):
                return m
        raise ProviderError(f"dropmail: письмо {message_id} не найдено")


# ────────────────────────────────── mailnesia.com ────────────────────────────
@register("mailnesia")
class MailnesiaProvider(BaseProvider):
    """mailnesia.com — любое имя @mailnesia.com, API нет: разбираем HTML."""

    name = "mailnesia"
    display_name = "mailnesia.com"
    base_url = "https://mailnesia.com"
    default_priority = 60
    known_domains = ("mailnesia.com",)
    capabilities = _READ_CAPS

    def create(self, *, local_part: str | None = None, **_: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name,
                       address=f"{local_part or random_local_part(length=10)}@mailnesia.com", _provider=self)

    def attach(self, address: str, **extra: Any) -> Mailbox:  # type: ignore[override]
        return Mailbox(provider=self.name, address=address, _provider=self)

    def messages(self, mailbox: Mailbox) -> list[Message]:
        page = self._request("GET", f"/mailbox/{quote(_local(mailbox.address))}").text
        out = []
        for chunk in page.split('<tr id="')[1:]:
            mid = re.match(r"(\d+)", chunk)
            if not mid or 'class="emailheader"' not in chunk[:80]:
                continue
            cells = re.findall(r'title="Open email">(.*?)</a>', chunk, flags=re.S)
            when = re.search(r'<time datetime="([^"]*)"', chunk)
            out.append(Message(
                id=mid.group(1), sender=_html.unescape(cells[0]).strip() if cells else None,
                subject=_html.unescape(cells[2]).strip() if len(cells) > 2 else None,
                created_at=parse_dt(when.group(1)) if when else None, raw={}))
        return out

    def message(self, mailbox: Mailbox, message_id: str) -> Message:
        page = self._request("GET", f"/mailbox/{quote(_local(mailbox.address))}/{message_id}",
                             params={"noheadernofooter": "ajax"}).text
        return Message(id=str(message_id), body_text=_html_to_text(page) or None,
                       body_html=page, raw={})


EXTRA_PROVIDER_LABELS = {
    "guerrilla": "GuerrillaMail",
    "tempmailplus": "tempmail.plus",
    "maildrop": "maildrop.cc",
    "tempmailio": "temp-mail.io",
    "tenminutemail": "10minutemail.net",
    "dropmail": "dropmail.me",
    "mailnesia": "mailnesia.com",
}
