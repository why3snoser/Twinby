import os
import time
import struct
import uuid
import base64
import requests
from Crypto.Cipher import AES

# --- НАСТРОЙКИ ---
JWT_TOKEN = "eyJhbGciOiJFUzI1NiIsImtpZCI6InQwaFVEaGgwbFYxK285SWhiaTJoQlZ1QnEzeUF6aURRR3RnRnJCdlVWbnMiLCJ0eXAiOiJKV1QifQ.eyJpc3MiOiJhdXRoLXNydiIsInN1YiI6IjEyMzEyMzU5Mzg5NTA1NDU0MDkiLCJleHAiOjE3OTU4MzE3ODksImlhdCI6MTc5NTgxMzcyOSwianRpIjoiYzFlY2YyNTItZDZlZi00M2U2LWEwOWUtZjBmZTlmMjM3MjdkIiwidmVyc2lvbiI6MywidHlwZSI6ImFjY2VzcyIsInNlc3Npb25faWQiOiJjNzE2NWUwMS1iYmQ2LTRjMzctODkzZS1jMzI4OTNjNjEwYzUiLCJjbGllbnRfaWQiOiIiLCJyb2xlIjp7ImlzX3N0YWZmIjpmYWxzZSwiaXNfYWRtaW4iOmZhbHNlfSwidXNlcl9pZCI6MTIzMTIzNTkzODk1MDU0NTQwOSwidXVpZCI6IjY4ODMyOTkzLWIwZWItNDUwNC04N2Q1LWFhMGZiMGZhMDQxZCIsInRlbmFudF9pZCI6IkNJUyJ9.qDGiLYlTpkaO1P1xmQqowXC6d6yekut9Vr0j7sgkj_wGmVVw9xoiv2hSiJ3Y-l8l7HYDSjf3nv3NWZXpt5O1Tw"
VIDEO_FILE = "grok-video-2a8a2b9f-6a6d-4ee1-9c82-7d9f3e5ed7c9.mp4"
API_URL = "https://twinby.ru/api/photo/liveness/v2"

# Ключ, который мы поймали через Frida
AES_KEY = bytes.fromhex("239efa9b23f8e3372f91741687a22c33")

def generate_twpd():
    """Генерирует twpd (IV + Ciphertext + Tag) по нашей теории"""
    ts_ms = int(time.time() * 1000)
    # plaintext: timestamp (8 байт, big-endian) + версия (1 байт)
    plaintext = struct.pack(">Q", ts_ms) + b"\x01"
    
    iv = os.urandom(12)
    cipher = AES.new(AES_KEY, AES.MODE_GCM, nonce=iv)
    ct, tag = cipher.encrypt_and_digest(plaintext)
    
    return (iv + ct + tag).hex()

def main():
    if not os.path.exists(VIDEO_FILE):
        print(f"[-] Файл {VIDEO_FILE} не найден в текущей папке!")
        return

    print("[*] Генерация twpd...")
    twpd = generate_twpd()
    print(f"[+] TWPD: {twpd}")

    # Подготовка multipart-запроса (как в оригинале)
    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
    with open(VIDEO_FILE, "rb") as f:
        video_data = f.read()

    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="data"; filename="REC{time.time_ns()}.mp4"\r\n'
        f"Content-Type: video/mp4\r\n\r\n"
    ).encode() + video_data + f"\r\n--{boundary}--\r\n".encode()

    headers = {
        "User-Agent": "Dart/3.11 (dart:io)",
        "Authorization": f"JWT {JWT_TOKEN}",
        "Accept": "application/json",
        "Accept-Language": "en",
        "Accept-Encoding": "gzip",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "twpd": twpd, # <--- Передаем сгенерированный twpd
    }

    print("[*] Отправка видео на сервер...")
    try:
        resp = requests.post(API_URL, headers=headers, data=body, timeout=60)
        print(f"[*] Статус ответа: {resp.status_code}")
        print(f"[*] Тело ответа: {resp.text}")
        
        if resp.status_code < 400:
            print("\n[✅] УСПЕХ! Верификация пройдена!")
        elif resp.status_code == 422:
            print("\n[❌] Ошибка 422. Значит, twpd неверный (не тот ключ, не тот формат или не тот заголовок).")
        else:
            print("\n[⚠️] Другая ошибка. Возможно, проблема в самом видео (Bad video) или токен протух.")
            
    except Exception as e:
        print(f"[-] Ошибка сети: {e}")

if __name__ == "__main__":
    main()