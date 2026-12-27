"""Покупка Telegram-аккаунтов на LZT Market через API.

Извлекает auth_key из поля login (HEX), dc_id из поля password,
phone из поля phone (или tg_phone/phone_number).
"""
import json
from pathlib import Path
import httpx

CONFIG_FILE = Path(__file__).parent / "lzt_config.json"


def _cfg():
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def _find_key(obj, keys):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in keys and v not in (None, "", 0):
                return v
        for v in obj.values():
            r = _find_key(v, keys)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find_key(v, keys)
            if r:
                return r
    return None


def buy_cheapest_tg(max_price: float = 20.0) -> dict | None:
    cfg = _cfg()
    headers = {"Authorization": f"Bearer {cfg['api_token']}"}
    base = cfg["api_base"].rstrip("/")

    params = {
        "nsb": 1,
        "password": "no",
        "order_by": "price_to_up",
        "page": 1,
    }

    with httpx.Client(timeout=30) as c:
        # 1) поиск
        r = c.get(f"{base}/telegram", params=params, headers=headers)
        print(f"[lzt] search: {r.status_code}")
        if r.status_code != 200:
            print(f"[lzt] search error: {r.text[:300]}")
            return None

        data = r.json()
        items = data.get("items") or []
        if not items:
            print("[lzt] нет доступных аккаунтов")
            return None

        item = items[0]
        item_id = item["item_id"]
        price = float(item.get("price", 0))
        if price > max_price:
            print(f"[lzt] cheapest {price}₽ > {max_price}₽ — пропуск")
            return None

        print(f"[lzt] покупаю item_id={item_id} за {price}₽")

        # 2) fast-buy
        r = c.post(f"{base}/{item_id}/fast-buy", headers=headers)
        print(f"[lzt] fast-buy: {r.status_code} {r.text[:200]}")
        if r.status_code != 200:
            return None

        # 3) данные аккаунта
        r = c.get(f"{base}/{item_id}", headers=headers)
        print(f"[lzt] item get: {r.status_code}")
        raw = r.json()
        item_data = raw.get("item") or raw

        # auth_key = login (hex), dc_id = password, phone = phone
        auth_key = item_data.get("login") or _find_key(item_data, {"login"})
        dc_id = item_data.get("password") or _find_key(item_data, {"password"})
        phone = (
            item_data.get("phone")
            or item_data.get("tg_phone")
            or item_data.get("phone_number")
            or _find_key(item_data, {"phone", "phone_number", "tg_phone"})
        )

        # fallback: если phone не отдельным полем — ищем в information/description
        if not phone:
            info = (item_data.get("information") or "") + " " + (item_data.get("description") or "")
            import re
            m = re.search(r"\+?\d{10,15}", info)
            if m:
                phone = m.group(0)

        if not all([auth_key, dc_id, phone]):
            print(f"[lzt] неполные: phone={bool(phone)} dc={dc_id} key={bool(auth_key)}")
            print("[lzt] item json:", json.dumps(item_data, ensure_ascii=False)[:1000])
            return None

        # если auth_key — не hex, значит это не то поле
        if not isinstance(auth_key, str) or not all(ch in "0123456789abcdefABCDEF" for ch in auth_key):
            print(f"[lzt] login не похож на hex auth_key: {str(auth_key)[:80]}")
            return None

        print(f"[lzt] получено: phone={phone} dc={dc_id} key_len={len(auth_key)}")
        return {
            "item_id": item_id,
            "price": price,
            "phone": phone,
            "dc_id": int(dc_id),
            "auth_key": auth_key,
        } лк