"""Использует multitempmail, по умолчанию catchmail (локальная генерация адреса, без HTTP)."""
from multitempmail import TempMailClient

_client = None
_mailbox = None


def _get_client():
    global _client
    if _client is None:
        _client = TempMailClient("catchmail")
    return _client


def create_account():
    global _mailbox
    _mailbox = _get_client().create()
    return {
        "address": _mailbox.address,
        "password": "",
        "token": _mailbox.address,
    }


def fetch_messages(token: str):
    # token здесь — адрес; используем сохранённый _mailbox
    return _mailbox.messages()


def fetch_message_text(token: str, message_id: str):
    return _mailbox.message(message_id).body_text