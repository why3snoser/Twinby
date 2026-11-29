import argparse
import os
import time
import uuid
import base64
from collections import OrderedDict
import requests

API_URL = "https://twinby.ru/api/photo/liveness/v2"

# Твой токен из test_verify.py
JWT_TOKEN = "eyJhbGciOiJFUzI1NiIsImtpZCI6InQwaFVEaGgwbFYxK285SWhiaTJoQlZ1QnEzeUF6aURRR3RnRnJCdlVWbnMiLCJ0eXAiOiJKV1QifQ.eyJpc3MiOiJhdXRoLXNydiIsInN1YiI6IjEyMzEyMzU5Mzg5NTA1NDU0MDkiLCJleHAiOjE3OTU4MzE3ODksImlhdCI6MTc5NTgxMzcyOSwianRpIjoiYzFlY2YyNTItZDZlZi00M2U2LWEwOWUtZjBmZTlmMjM3MjdkIiwidmVyc2lvbiI6MywidHlwZSI6ImFjY2VzcyIsInNlc3Npb25faWQiOiJjNzE2NWUwMS1iYmQ2LTRjMzctODkzZS1jMzI4OTNjNjEwYzUiLCJjbGllbnRfaWQiOiIiLCJyb2xlIjp7ImlzX3N0YWZmIjpmYWxzZSwiaXNfYWRtaW4iOmZhbHNlfSwidXNlcl9pZCI6MTIzMTIzNTkzODk1MDU0NTQwOSwidXVpZCI6IjY4ODMyOTkzLWIwZWItNDUwNC04N2Q1LWFhMGZiMGZhMDQxZCIsInRlbmFudF9pZCI6IkNJUyJ9.qDGiLYlTpkaO1P1xmQqowXC6d6yekut9Vr0j7sgkj_wGmVVw9xoiv2hSiJ3Y-l8l7HYDSjf3nv3NWZXpt5O1Tw"

def build_multipart(raw_bytes: bytes):
    fname = f"REC{time.time_ns()}.mp4"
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
    body = header_part + raw_bytes + footer_part
    return body, boundary

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--twpd", required=True, help="RSA OUTPUT из Frida")
    args = ap.parse_args()

    if not os.path.exists(args.video):
        print(f"[-] Файл {args.video} не найден!")
        return

    with open(args.video, "rb") as f:
        raw_bytes = f.read()

    body, boundary = build_multipart(raw_bytes)
    idem = str(uuid.uuid4())
    trace_id = uuid.uuid4().hex
    span_id = uuid.uuid4().hex[:16]
    sentry_trace = f"{trace_id}-{span_id}-0"

    headers = OrderedDict([
        ("user-agent", "Dart/3.11 (dart:io)"),
        ("idempotency-key", idem),
        ("accept", "application/json"),
        ("accept-language", "en"),
        ("accept-encoding", "gzip"),
        ("content-length", str(len(body))),
        ("host", "twinby.ru"),
        ("authorization", f"JWT {JWT_TOKEN}"),
        ("content-type", f"multipart/form-data; boundary={boundary}"),
        ("sentry-trace", sentry_trace),
        ("twpd", args.twpd),  # <--- Наш RSA
    ])

    print(f"[*] Отправка на {API_URL}...")
    try:
        resp = requests.post(API_URL, headers=headers, data=body, timeout=60)
        print(f"\n=== РЕЗУЛЬТАТ ===")
        print(f"status: {resp.status_code}")
        print(f"body: {resp.text}")
    except Exception as e:
        print(f"[-] Ошибка: {e}")

if __name__ == "__main__":
    main()