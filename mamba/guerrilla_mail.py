"""Клиент GuerrillaMail — бесплатная временная почта, без ключа.

mail.tm на момент теста отдавал 0 доменов (api.mail.tm/domains пустой) —
нерабочий, заменён на этот. https://api.guerrillamail.com
"""
import httpx

API_BASE = "https://api.guerrillamail.com/ajax.php"


def create_account(client: httpx.Client | None = None) -> dict:
    """Создаёт временный ящик. Возвращает {address, password(пусто), token=sid_token}."""
    c = client or httpx.Client(timeout=15)
    try:
        resp = c.get(API_BASE, params={"f": "get_email_address"})
        resp.raise_for_status()
        data = resp.json()
        return {"address": data["email_addr"], "password": "", "token": data["sid_token"]}
    finally:
        if client is None:
            c.close()


def fetch_messages(token: str, client: httpx.Client | None = None) -> list[dict]:
    c = client or httpx.Client(timeout=15)
    try:
        resp = c.get(API_BASE, params={"f": "check_email", "seq": 0, "sid_token": token})
        resp.raise_for_status()
        return resp.json().get("list", [])
    finally:
        if client is None:
            c.close()
