#!/usr/bin/env python3
"""
Контрольный тест: берёт ОРИГИНАЛЬНЫЙ сырой файл, скачанный через mitmweb
"Download request" (это уже готовое multipart-тело целиком, с его собственным
boundary, как было в настоящем запросе от приложения), и отправляет его
БЕЗ единого изменения на сервер через curl_cffi.

Единственное, что приходится заменить — Authorization (токен мог устареть)
и Idempotency-Key (чтобы не словить дедуп по уже отправленному запросу).
Всё остальное тело (включая video + twpd) остаётся как было записано.

Нужно для проверки: работает ли сам транспорт/набор заголовков сейчас,
если взять заведомо настоящий (ранее успешный) payload. Если этот реплей
тоже упадёт в 418/401 — значит дело не в твпд, а в одноразовости запроса
(idempotency-key / токен / сессия). Если даст 200 — значит твпд из
настоящего запроса рабочий, и проблема в том, как мы его переупаковываем.

Запуск:
  python replay_raw.py --token-file token.txt --raw "v2 (6)"
"""
import argparse
import re
import sys
import uuid

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    print("Нужен curl_cffi: pip install curl_cffi", file=sys.stderr)
    sys.exit(1)

BASE = "https://twinby.ru"
LIVENESS_PATH = "/api/photo/liveness/v2"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", help="JWT (без 'JWT ' спереди)")
    ap.add_argument("--token-file", help="файл с JWT токеном")
    ap.add_argument("--raw", required=True,
                     help="скачанный через mitmweb 'Download request' файл (готовое multipart-тело)")
    args = ap.parse_args()

    if args.token_file:
        args.token = open(args.token_file, "r", encoding="utf-8").read().strip()
    if not args.token:
        print("[!] нужен --token или --token-file", file=sys.stderr)
        sys.exit(1)

    with open(args.raw, "rb") as f:
        body = f.read()

    print(f"[*] Прочитал тело: {len(body)} байт")

    # Достаём boundary из первой строки тела (вида --dart-http-boundary-XXXX)
    first_line = body.split(b"\r\n", 1)[0]
    if not first_line.startswith(b"--"):
        print(f"[!] Не нашёл boundary в начале файла, первая строка: {first_line[:80]!r}", file=sys.stderr)
        sys.exit(1)
    boundary = first_line[2:].decode("latin1")
    print(f"[*] boundary: {boundary}")

    headers = {
        "Host": "twinby.ru",
        "authorization": f"JWT {args.token}",
        "content-type": f"multipart/form-data; boundary={boundary}",
        "user-agent": "Dart/3.11 (dart:io)",
        "accept": "application/json",
        "accept-language": "en",
        "accept-encoding": "gzip",
        "idempotency-key": str(uuid.uuid4()),  # новый, старый мог быть уже использован
        "sentry-trace": f"{uuid.uuid4().hex}-{uuid.uuid4().hex[:16]}-0",
    }

    print(f"[*] POST {BASE + LIVENESS_PATH} (тело без изменений, только Authorization/Idempotency-Key свежие)")
    resp = cffi_requests.post(BASE + LIVENESS_PATH, data=body, headers=headers, timeout=60)

    print(f"\n=== РЕЗУЛЬТАТ ===")
    print(f"status: {resp.status_code}")
    print(f"body  : {resp.text[:1000]}")


if __name__ == "__main__":
    main()
