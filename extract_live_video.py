#!/usr/bin/env python3
"""
Извлекает видео-часть (поле multipart с видео) из сырого тела запроса,
сохранённого auto_capture_twpd.py в success_request_*.bin.
Отрезает старый wide/twpd box в конце (если есть), чтобы потом приклеить свежий.

Использование:
    python extract_live_video.py success_request_20261217_002621.bin out.mp4
"""
import sys
import re


def main():
    if len(sys.argv) != 3:
        print("usage: extract_live_video.py <success_request.bin> <out.mp4>", file=sys.stderr)
        sys.exit(1)

    src, out = sys.argv[1], sys.argv[2]
    with open(src, "rb") as f:
        data = f.read()

    # первая строка файла — "--<boundary>\r\n" (или просто boundary без ведущих --)
    first_line_end = data.index(b"\r\n")
    first_line = data[:first_line_end]
    boundary = first_line.lstrip(b"-")
    delim = b"--" + boundary

    parts = data.split(delim)
    video_part = None
    for part in parts:
        if not part.strip():
            continue
        # заголовки части отделены от тела \r\n\r\n
        header_end = part.find(b"\r\n\r\n")
        if header_end < 0:
            continue
        headers = part[:header_end]
        body = part[header_end + 4:]
        if b"video" in headers.lower() or b"mp4" in headers.lower() or b"octet-stream" in headers.lower():
            # убираем конечный \r\n перед следующим boundary
            if body.endswith(b"\r\n"):
                body = body[:-2]
            if len(body) > (video_part[1] if video_part else 0):
                video_part = (headers, len(body), body)

    if video_part is None:
        print("[!] не нашёл видео-часть в multipart", file=sys.stderr)
        sys.exit(1)

    headers, _, body = video_part
    print(f"[*] найдена видео-часть: {len(body)} байт")
    print(f"[*] заголовки части:\n{headers.decode(errors='replace')}")

    # отрезаем старый wide/twpd box в конце, если есть
    idx = body.rfind(b"wide")
    if idx > 4:
        size_off = idx - 4
        size = int.from_bytes(body[size_off:size_off + 4], "big")
        if 0 < size <= len(body) - size_off and body[size_off + 4:size_off + 8] == b"wide":
            print(f"[*] отрезаю старый wide/twpd box ({size} б) с конца")
            body = body[:size_off]

    with open(out, "wb") as f:
        f.write(body)
    print(f"[*] сохранено (без твпд): {out} ({len(body)} байт)")


if __name__ == "__main__":
    main()
