"""
mitmproxy addon: автоматически вытаскивает свежий twpd (wide/twpd box) из КАЖДОГО
запроса POST /api/photo/liveness/v2, который проходит через прокси (неважно,
с какого аккаунта/видео), и сохраняет его в latest_twpd.bin рядом со скриптом.

Не нужно руками жать "Download request" — файл обновляется сам при каждой
реальной верификации в приложении, под любым залогиненным аккаунтом.

Запуск (вместо обычного mitmweb):
    mitmdump --mode reverse:https://twinby.ru --listen-port 443 -s auto_capture_twpd.py

convert_to_android.py / app.py дальше сами подхватывают latest_twpd.bin
(см. патч в convert_to_android.py).
"""
import os
import time
from mitmproxy import http, ctx

LIVENESS_PATH = "/api/photo/liveness/v2"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_FILE = os.path.join(SCRIPT_DIR, "latest_twpd.bin")

# храним полное тело последнего запроса в памяти, чтобы сохранить его на диск
# только когда придёт ответ 200 (успех) — не плодим файлы на каждый неудачный запрос
_pending_bodies: dict[int, bytes] = {}


def extract_twpd_box(video_bytes: bytes) -> bytes | None:
    idx = video_bytes.rfind(b"wide")
    if idx < 0:
        return None
    size_off = idx - 4
    if size_off < 0:
        return None
    size = int.from_bytes(video_bytes[size_off:size_off + 4], "big")
    if size <= 0 or size_off + size > len(video_bytes):
        return None
    box = video_bytes[size_off:size_off + size]
    if box[4:8] != b"wide":
        return None
    return box


def request(flow: http.HTTPFlow) -> None:
    if flow.request.path != LIVENESS_PATH or flow.request.method != "POST":
        return

    content = flow.request.content or b""
    box = extract_twpd_box(content)
    if box is None:
        ctx.log.warn("[auto_capture_twpd] не нашёл wide/twpd box в этом запросе")
        return

    with open(OUT_FILE, "wb") as f:
        f.write(box)

    ctx.log.info(
        f"[auto_capture_twpd] свежий twpd сохранён ({len(box)} байт) -> {OUT_FILE} "
        f"в {time.strftime('%H:%M:%S')}"
    )

    # content — это уже готовое "сырое" multipart-тело запроса, как было
    # отправлено приложением (с его собственным boundary внутри). Просто
    # запоминаем его целиком, чтобы при успехе (200) сохранить на диск.
    _pending_bodies[id(flow)] = content


def response(flow: http.HTTPFlow) -> None:
    if flow.request.path != LIVENESS_PATH or flow.request.method != "POST":
        return
    status = flow.response.status_code
    body = flow.response.text[:200] if flow.response.text else ""
    ctx.log.info(f"[auto_capture_twpd] ответ сервера: {status} {body}")

    full_request = _pending_bodies.pop(id(flow), None)
    if status == 200 and full_request is not None:
        ts = time.strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(SCRIPT_DIR, f"success_request_{ts}.bin")
        with open(out_path, "wb") as f:
            f.write(full_request)
        ctx.log.info(f"[auto_capture_twpd] *** УСПЕШНЫЙ запрос сохранён целиком -> {out_path} ***")
