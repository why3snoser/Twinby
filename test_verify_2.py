import os, time, struct, uuid, requests
from Crypto.Cipher import AES

JWT_TOKEN = "eyJhbGciOiJFUzI1NiIsImtpZCI6InQwaFVEaGgwbFYxK285SWhiaTJoQlZ1QnEzeUF6aURRR3RnRnJCdlVWbnMiLCJ0eXAiOiJKV1QifQ.eyJpc3MiOiJhdXRoLXNydiIsInN1YiI6IjEyMzEyMzU5Mzg5NTA1NDU0MDkiLCJleHAiOjE3OTU4MzE3ODksImlhdCI6MTc5NTgxMzcyOSwianRpIjoiYzFlY2YyNTItZDZlZi00M2U2LWEwOWUtZjBmZTlmMjM3MjdkIiwidmVyc2lvbiI6MywidHlwZSI6ImFjY2VzcyIsInNlc3Npb25faWQiOiJjNzE2NWUwMS1iYmQ2LTRjMzctODkzZS1jMzI4OTNjNjEwYzUiLCJjbGllbnRfaWQiOiIiLCJyb2xlIjp7ImlzX3N0YWZmIjpmYWxzZSwiaXNfYWRtaW4iOmZhbHNlfSwidXNlcl9pZCI6MTIzMTIzNTkzODk1MDU0NTQwOSwidXVpZCI6IjY4ODMyOTkzLWIwZWItNDUwNC04N2Q1LWFhMGZiMGZhMDQxZCIsInRlbmFudF9pZCI6IkNJUyJ9.qDGiLYlTpkaO1P1xmQqowXC6d6yekut9Vr0j7sgkj_wGmVVw9xoiv2hSiJ3Y-l8l7HYDSjf3nv3NWZXpt5O1Tw"
VIDEO_FILE = "grok-video-2a8a2b9f-6a6d-4ee1-9c82-7d9f3e5ed7c9.mp4"
API_URL = "https://twinby.ru/api/photo/liveness/v2"

# ВАЖНО: попробуй РАЗНЫЕ ключи, если этот не сработает
# (второй ключ из твоего лога: 2fecf12590caaa5bbc2af720a537278c)
AES_KEY = bytes.fromhex("239efa9b23f8e3372f91741687a22c33")

def generate_twpd():
    ts_ms = int(time.time() * 1000)
    plaintext = struct.pack(">Q", ts_ms) + b"\x01"
    iv = os.urandom(12)
    cipher = AES.new(AES_KEY, AES.MODE_GCM, nonce=iv)
    ct, tag = cipher.encrypt_and_digest(plaintext)
    return (iv + ct + tag).hex()

def main():
    if not os.path.exists(VIDEO_FILE):
        print(f"[-] Файл {VIDEO_FILE} не найден!")
        return

    twpd = generate_twpd()
    print(f"[+] TWPD: {twpd}")

    boundary = f"----WebKitFormBoundary{uuid.uuid4().hex}"
    with open(VIDEO_FILE, "rb") as f:
        video_data = f.read()

    # --- Вариант 1: twpd в теле (как поле формы) ---
    body_with_twpd = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="twpd"\r\n\r\n'
        f"{twpd}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="data"; filename="REC{time.time_ns()}.mp4"\r\n'
        f"Content-Type: video/mp4\r\n\r\n"
    ).encode() + video_data + f"\r\n--{boundary}--\r\n".encode()

    headers = {
        "User-Agent": "Dart/3.11 (dart:io)",
        "Authorization": f"JWT {JWT_TOKEN}",
        "Accept": "application/json",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }

    print("[*] Отправка (twpd в теле)...")
    resp = requests.post(API_URL, headers=headers, data=body_with_twpd, timeout=60)
    print(f"[*] Статус: {resp.status_code}")
    print(f"[*] Ответ: {resp.text}")

if __name__ == "__main__":
    main()