"""
Конвертирует видео в формат, максимально близкий к Android MediaRecorder.
Выходной файл должен пройти быструю метаданные-проверку сервера Twinby.

Использование:
    from convert_to_android import convert_for_liveness
    output_bytes = convert_for_liveness(input_path_or_bytes)
"""

import shutil
import struct
import subprocess
import tempfile
import os
import time

_FFMPEG_EXE = None


_FFMPEG_EXE = None

def _ffmpeg_path() -> str:
    global _FFMPEG_EXE
    if _FFMPEG_EXE:
        return _FFMPEG_EXE
    candidates = [
        shutil.which("ffmpeg"),
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"D:\Twinby-main\1\Twinby\ffmpeg.exe",
        r"D:\Twinby-main\ffmpeg.exe",
        r"C:\Users\SystemX\Downloads\ffmpeg.exe",
    ]
    for exe in candidates:
        if exe and os.path.exists(exe):
            _FFMPEG_EXE = exe
            return exe
    raise RuntimeError(
        "ffmpeg.exe не найден. Положи ffmpeg.exe рядом с convert_to_android.py "
        "или укажи полный путь в списке candidates."
    )


_ANDROID_AVC1_HEX = (
    "000000a461766331000000000000000100000000000000000000000000000000"
    "028001e0004800000048000000000000000100000000000000000000000000000000"
    "000000000000000000000000000000000018ffff"
    "0000002b617663430142c029ffe100126742c0298d680a03da42000003000f08846a"
    "01000668ce01a835c8"
    "0000001070617370000100000001000000000013636f6c726e636c7800010001000180"
)
_ANDROID_AVC1 = bytes.fromhex(_ANDROID_AVC1_HEX)

_TWPD_LATEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "latest_twpd.bin")


def _load_twpd(debug_print=None) -> bytes:
    """Возвращает валидный блок wide+twpd (120 или 176 байт — как есть)."""
    if debug_print is None:
        debug_print = lambda msg: None

    if not os.path.exists(_TWPD_LATEST_PATH):
        raise RuntimeError(f"twpd не найден: {_TWPD_LATEST_PATH}")

    with open(_TWPD_LATEST_PATH, "rb") as f:
        candidate = f.read()

    if len(candidate) < 24 or candidate[4:8] != b"wide" or candidate[12:16] != b"twpd":
        raise RuntimeError(
            f"twpd битый: {len(candidate)} байт, заголовок {candidate[:16].hex()}"
        )

    declared = int.from_bytes(candidate[:4], "big")
    if declared != len(candidate):
        raise RuntimeError(
            f"twpd битый: заявленный размер {declared} != фактическому {len(candidate)}"
        )

    debug_print(f"  twpd: валидный, {len(candidate)} б из {_TWPD_LATEST_PATH}")
    return candidate


def _ffmpeg_reencode(input_path: str, output_path: str, vflip: bool = False) -> None:
    vf = "scale=640:480,vflip" if vflip else "scale=640:480"
    cmd = [
        _ffmpeg_path(), "-y",
        "-i", input_path,
        "-vf", vf,
        "-r", "30",
        "-c:v", "libx264",
        "-profile:v", "baseline",
        "-level", "4.1",
        "-preset", "fast",
        "-b:v", "3000k",
        "-g", "30",
        "-bf", "0",
        "-refs", "1",
        "-pix_fmt", "yuv420p",
        "-an",
        "-movflags", "+faststart",
        "-brand", "isom",
        "-map_metadata", "-1",
        "-fflags", "+bitexact",
        "-flags:v", "+bitexact",
        "-f", "mp4",
        output_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg ошибка: {result.stderr[-500:]}")


def _find_atom(data, name, start=0, end=None):
    if end is None:
        end = len(data)
    name_bytes = name.encode("ascii") if isinstance(name, str) else name
    offset = start
    while offset < end - 8:
        size = struct.unpack(">I", data[offset:offset + 4])[0]
        aname = data[offset + 4:offset + 8]
        if size < 8 or offset + size > end:
            break
        if aname == name_bytes:
            return offset, size
        offset += size
    return None, None


def _stco_to_co64(data, stbl_offset, stbl_size):
    stco_off, stco_size = _find_atom(data, b"stco", stbl_offset + 8, stbl_offset + stbl_size)
    if stco_off is None:
        return data, 0

    version_flags = data[stco_off + 8:stco_off + 12]
    entry_count = struct.unpack(">I", data[stco_off + 12:stco_off + 16])[0]

    offsets = []
    for i in range(entry_count):
        off = struct.unpack(">I", data[stco_off + 16 + i * 4:stco_off + 16 + i * 4 + 4])[0]
        offsets.append(off)

    co64_size = 16 + entry_count * 8
    co64 = struct.pack(">I", co64_size) + b"co64" + version_flags
    co64 += struct.pack(">I", entry_count)
    for off in offsets:
        co64 += struct.pack(">Q", off)

    size_diff = co64_size - stco_size
    data = data[:stco_off] + bytearray(co64) + data[stco_off + stco_size:]
    return data, size_diff


def _reorder_stbl(data, stbl_off, stbl_size, debug_print=None):
    if debug_print is None:
        debug_print = lambda msg: None

    children = {}
    order_seen = []
    offset = stbl_off + 8
    end = stbl_off + stbl_size
    while offset < end - 8:
        size = struct.unpack(">I", data[offset:offset + 4])[0]
        name = bytes(data[offset + 4:offset + 8])
        if size < 8 or offset + size > end:
            break
        children[name] = bytes(data[offset:offset + size])
        order_seen.append(name)
        offset += size

    target_order = [b"stsd", b"stts", b"stsz", b"stsc", b"co64", b"stss"]
    if order_seen == target_order:
        return data

    new_content = b"".join(children[n] for n in target_order if n in children)
    for n, box in children.items():
        if n not in target_order:
            new_content += box

    if len(new_content) != stbl_size - 8:
        debug_print(f"  ⚠ reorder stbl: длина не совпала ({len(new_content)} vs {stbl_size - 8}), пропускаю")
        return data

    data = data[:stbl_off + 8] + bytearray(new_content) + data[stbl_off + stbl_size:]
    debug_print(f"  stbl: порядок atoms {[n.decode() for n in order_seen]} → "
                f"{[n.decode() for n in target_order if n in children]}")
    return data


def _update_ancestors(data, changed_offset, size_diff):
    containers = [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"edts"]
    for name in containers:
        search = 0
        while True:
            pos = data.find(name, search)
            if pos < 4:
                break
            off = pos - 4
            sz = struct.unpack(">I", data[off:off + 4])[0]
            if off < changed_offset < off + sz:
                data[off:off + 4] = struct.pack(">I", sz + size_diff)
            search = pos + 8


def _patch_mp4_atoms(data: bytearray, debug_print=None, twpd_wide: bytes | None = None) -> bytearray:
    if debug_print is None:
        debug_print = lambda msg: None

    _orig_mdat_off, _ = _find_atom(data, b"mdat")

    ftyp_size = struct.unpack(">I", data[0:4])[0]
    new_ftyp = struct.pack(">I", 28) + b"ftyp" + b"isom"
    new_ftyp += struct.pack(">I", 131072) + b"isom" + b"iso2" + b"mp41"
    data = bytearray(new_ftyp) + data[ftyp_size:]

    moov_off, moov_size = _find_atom(data, b"moov")
    trak_off, trak_size = _find_atom(data, b"trak", moov_off + 8, moov_off + moov_size)
    edts_off, edts_size = _find_atom(data, b"edts", trak_off + 8, trak_off + trak_size)
    if edts_off is not None:
        debug_print(f"  edts удалён ({edts_size} б)")
        data = data[:edts_off] + data[edts_off + edts_size:]
        _update_ancestors(data, edts_off, -edts_size)

    while True:
        moov_off, moov_size = _find_atom(data, b"moov")
        if moov_off is None:
            break
        udta_pos = data.find(b"udta", moov_off, moov_off + moov_size)
        if udta_pos < 4:
            break
        udta_offset = udta_pos - 4
        udta_size = struct.unpack(">I", data[udta_offset:udta_offset + 4])[0]
        if udta_size < 8 or udta_offset + udta_size > len(data):
            break
        debug_print(f"  udta удалён ({udta_size} б)")
        data = data[:udta_offset] + data[udta_offset + udta_size:]
        _update_ancestors(data, udta_offset, -udta_size)

    ffmpeg_vid = b"VideoHandler\x00"
    android_vid = b"VideoHandle\x00"
    hdlr_vid_pos = data.find(ffmpeg_vid)
    if hdlr_vid_pos >= 0:
        data = data[:hdlr_vid_pos] + bytearray(android_vid) + data[hdlr_vid_pos + len(ffmpeg_vid):]
        hdlr_name_pos = data.rfind(b"hdlr", 0, hdlr_vid_pos)
        if hdlr_name_pos > 4:
            hdlr_off = hdlr_name_pos - 4
            old_sz = struct.unpack(">I", data[hdlr_off:hdlr_off + 4])[0]
            data[hdlr_off:hdlr_off + 4] = struct.pack(">I", old_sz - 1)
            _update_ancestors(data, hdlr_off, -1)
        debug_print("  hdlr: VideoHandler→VideoHandle (-1 б)")

    ffmpeg_snd = b"SoundHandler\x00"
    android_snd = b"SoundHandle\x00"
    hdlr_snd_pos = data.find(ffmpeg_snd)
    if hdlr_snd_pos >= 0:
        data = data[:hdlr_snd_pos] + bytearray(android_snd) + data[hdlr_snd_pos + len(ffmpeg_snd):]
        hdlr_name_pos = data.rfind(b"hdlr", 0, hdlr_snd_pos)
        if hdlr_name_pos > 4:
            hdlr_off = hdlr_name_pos - 4
            old_sz = struct.unpack(">I", data[hdlr_off:hdlr_off + 4])[0]
            data[hdlr_off:hdlr_off + 4] = struct.pack(">I", old_sz - 1)
            _update_ancestors(data, hdlr_off, -1)

    lavc_marker = b"\x0cLavc libx264"
    lavc_pos = data.find(lavc_marker)
    if lavc_pos >= 0:
        data[lavc_pos:lavc_pos + 32] = b"\x00" * 32

    mp4_epoch_offset = 2082844800
    now_mp4 = int(time.time()) + mp4_epoch_offset
    for atom_name in [b"mvhd", b"tkhd", b"mdhd"]:
        search_start = 0
        while True:
            pos = data.find(atom_name, search_start)
            if pos < 0:
                break
            version = data[pos + 4]
            if version == 0:
                data[pos + 8:pos + 12] = struct.pack(">I", now_mp4 & 0xFFFFFFFF)
                data[pos + 12:pos + 16] = struct.pack(">I", now_mp4 & 0xFFFFFFFF)
            search_start = pos + 8

    mvhd_pos = data.find(b"mvhd")
    if mvhd_pos > 0 and data[mvhd_pos + 4] == 0:
        old_ts = struct.unpack(">I", data[mvhd_pos + 16:mvhd_pos + 20])[0]
        old_dur = struct.unpack(">I", data[mvhd_pos + 20:mvhd_pos + 24])[0]
        new_ts = 10000
        new_dur = int(old_dur * new_ts / old_ts) if old_ts else old_dur
        data[mvhd_pos + 16:mvhd_pos + 20] = struct.pack(">I", new_ts)
        data[mvhd_pos + 20:mvhd_pos + 24] = struct.pack(">I", new_dur)
        debug_print(f"  mvhd timescale {old_ts}→{new_ts}")

    mdhd_pos = data.find(b"mdhd")
    if mdhd_pos > 0 and data[mdhd_pos + 4] == 0:
        old_ts = struct.unpack(">I", data[mdhd_pos + 16:mdhd_pos + 20])[0]
        old_dur = struct.unpack(">I", data[mdhd_pos + 20:mdhd_pos + 24])[0]
        new_ts = 90000
        new_dur = int(old_dur * new_ts / old_ts) if old_ts else old_dur
        data[mdhd_pos + 16:mdhd_pos + 20] = struct.pack(">I", new_ts)
        data[mdhd_pos + 20:mdhd_pos + 24] = struct.pack(">I", new_dur)
        debug_print(f"  mdhd timescale {old_ts}→{new_ts}")

        moov_off_ts, moov_size_ts = _find_atom(data, b"moov")
        trak_off_ts, trak_size_ts = _find_atom(data, b"trak", moov_off_ts + 8, moov_off_ts + moov_size_ts)
        mdia_off_ts, mdia_size_ts = _find_atom(data, b"mdia", trak_off_ts + 8, trak_off_ts + trak_size_ts)
        minf_off_ts, minf_size_ts = _find_atom(data, b"minf", mdia_off_ts + 8, mdia_off_ts + mdia_size_ts)
        stbl_off_ts, stbl_size_ts = _find_atom(data, b"stbl", minf_off_ts + 8, minf_off_ts + minf_size_ts)
        stts_off_ts, stts_size_ts = _find_atom(data, b"stts", stbl_off_ts + 8, stbl_off_ts + stbl_size_ts)
        if stts_off_ts is not None and old_ts:
            entry_count = struct.unpack(">I", data[stts_off_ts + 12:stts_off_ts + 16])[0]
            for i in range(entry_count):
                eo = stts_off_ts + 16 + i * 8
                sample_delta = struct.unpack(">I", data[eo + 4:eo + 8])[0]
                new_delta = max(1, round(sample_delta * new_ts / old_ts))
                data[eo + 4:eo + 8] = struct.pack(">I", new_delta)
            debug_print(f"  stts: {entry_count} запис(ей) пересчитано под новый timescale")

    moov_off, moov_size = _find_atom(data, b"moov")
    trak_off, trak_size = _find_atom(data, b"trak", moov_off + 8, moov_off + moov_size)
    tkhd_off, tkhd_size = _find_atom(data, b"tkhd", trak_off + 8, trak_off + trak_size)
    if tkhd_off is not None and data[tkhd_off + 8] == 0:
        old_flags = bytes(data[tkhd_off + 9:tkhd_off + 12])
        data[tkhd_off + 9:tkhd_off + 12] = b"\x00\x00\x07"
        debug_print(f"  tkhd flags {old_flags.hex()}→000007")

    mdia_off, mdia_size = _find_atom(data, b"mdia", trak_off + 8, trak_off + trak_size)
    minf_off, minf_size = _find_atom(data, b"minf", mdia_off + 8, mdia_off + mdia_size)
    vmhd_off, vmhd_size = _find_atom(data, b"vmhd", minf_off + 8, minf_off + minf_size)
    if vmhd_off is not None:
        old_flags = bytes(data[vmhd_off + 9:vmhd_off + 12])
        data[vmhd_off + 9:vmhd_off + 12] = b"\x00\x00\x00"
        debug_print(f"  vmhd flags {old_flags.hex()}→000000")

    moov_off, moov_size = _find_atom(data, b"moov")
    trak_off, trak_size = _find_atom(data, b"trak", moov_off + 8, moov_off + moov_size)
    mdia_off, mdia_size = _find_atom(data, b"mdia", trak_off + 8, trak_off + trak_size)
    minf_off, minf_size = _find_atom(data, b"minf", mdia_off + 8, mdia_off + mdia_size)
    stbl_off, stbl_size = _find_atom(data, b"stbl", minf_off + 8, minf_off + minf_size)

    stsd_off, stsd_size = _find_atom(data, b"stsd", stbl_off + 8, stbl_off + stbl_size)
    if stsd_off:
        avc1_off, avc1_size = _find_atom(data, b"avc1", stsd_off + 16, stsd_off + stsd_size)
        if avc1_off:
            real_avcC_off, real_avcC_size = _find_atom(
                data, b"avcC", avc1_off + 8 + 78, avc1_off + avc1_size
            )
            real_avcC = bytes(data[real_avcC_off:real_avcC_off + real_avcC_size]) \
                if real_avcC_off is not None else None

            if real_avcC:
                android_header = _ANDROID_AVC1[:86]
                android_avcC_size = struct.unpack(">I", _ANDROID_AVC1[86:90])[0]
                android_tail = _ANDROID_AVC1[86 + android_avcC_size:]
                new_avc1_content = android_header + real_avcC + android_tail
                new_avc1 = struct.pack(">I", len(new_avc1_content)) + new_avc1_content[4:]
                debug_print(f"  avc1→Android обёртка, SPS/PPS СВОИ ({len(real_avcC)}б), pasp, colr")
            else:
                new_avc1 = _ANDROID_AVC1
                debug_print("  ⚠ не нашёл свой avcC — использую Android SPS/PPS (риск рассинхрона)")

            size_diff = len(new_avc1) - avc1_size
            data = data[:avc1_off] + bytearray(new_avc1) + data[avc1_off + avc1_size:]
            if size_diff != 0:
                _update_ancestors(data, avc1_off, size_diff)
            debug_print(f"  avc1 размер: {avc1_size}→{len(new_avc1)} [{size_diff:+d} б]")

    moov_off, moov_size = _find_atom(data, b"moov")
    trak_off, trak_size = _find_atom(data, b"trak", moov_off + 8, moov_off + moov_size)
    mdia_off, mdia_size = _find_atom(data, b"mdia", trak_off + 8, trak_off + trak_size)
    minf_off, minf_size = _find_atom(data, b"minf", mdia_off + 8, mdia_off + mdia_size)
    stbl_off, stbl_size = _find_atom(data, b"stbl", minf_off + 8, minf_off + minf_size)
    stco_off, _ = _find_atom(data, b"stco", stbl_off + 8, stbl_off + stbl_size)
    if stco_off is not None:
        data, sd = _stco_to_co64(data, stbl_off, stbl_size)
        if sd:
            _update_ancestors(data, stco_off, sd)
            debug_print(f"  stco→co64 (+{sd} б)")

    moov_off, moov_size = _find_atom(data, b"moov")
    trak_off, trak_size = _find_atom(data, b"trak", moov_off + 8, moov_off + moov_size)
    mdia_off, mdia_size = _find_atom(data, b"mdia", trak_off + 8, trak_off + trak_size)
    minf_off, minf_size = _find_atom(data, b"minf", mdia_off + 8, mdia_off + mdia_size)
    stbl_off, stbl_size = _find_atom(data, b"stbl", minf_off + 8, minf_off + minf_size)
    data = _reorder_stbl(data, stbl_off, stbl_size, debug_print=debug_print)

    moov_off, moov_size = _find_atom(data, b"moov")
    moov_end = moov_off + moov_size

    free_off, free_size = _find_atom(data, b"free", moov_end)
    old_free_size = 0
    if free_off is not None and free_off < moov_end + 100:
        old_free_size = free_size
        data = data[:free_off] + data[free_off + free_size:]

    mdat_off, mdat_size = _find_atom(data, b"mdat")
    if mdat_off is None:
        raise RuntimeError("mdat не найден")

    pre_shift = mdat_off - _orig_mdat_off
    if pre_shift != 0:
        co64_pos_pre = data.find(b"co64")
        if co64_pos_pre > 0:
            entry_count_pre = struct.unpack(">I", data[co64_pos_pre + 8:co64_pos_pre + 12])[0]
            for i in range(entry_count_pre):
                eo = co64_pos_pre + 12 + i * 8
                old = struct.unpack(">Q", data[eo:eo + 8])[0]
                data[eo:eo + 8] = struct.pack(">Q", old + pre_shift)
            debug_print(f"  co64: компенсация накопленного сдвига ({pre_shift:+d} б)")

    mdat_data = data[mdat_off + 8:mdat_off + mdat_size]
    ext_mdat_total = 16 + len(mdat_data)
    ext_mdat = struct.pack(">I", 1) + b"mdat" + struct.pack(">Q", ext_mdat_total)
    data = data[:mdat_off] + bytearray(ext_mdat) + bytearray(mdat_data) + data[mdat_off + mdat_size:]
    mdat_header_growth = 8
    debug_print(f"  mdat→extended size (64-бит, +{mdat_header_growth} б)")

    target_free_size = 300 * 1024
    free_atom = struct.pack(">I", target_free_size) + b"free" + (b"\x00" * (target_free_size - 8))
    data = data[:mdat_off] + bytearray(free_atom) + data[mdat_off:]

    offset_shift = target_free_size + mdat_header_growth
    co64_pos = data.find(b"co64")
    if co64_pos > 0:
        entry_count = struct.unpack(">I", data[co64_pos + 8:co64_pos + 12])[0]
        for i in range(entry_count):
            eo = co64_pos + 12 + i * 8
            old = struct.unpack(">Q", data[eo:eo + 8])[0]
            data[eo:eo + 8] = struct.pack(">Q", old + offset_shift)
    debug_print(f"  free {old_free_size}→{target_free_size}")

    if twpd_wide is None:
        twpd_wide = _load_twpd(debug_print=debug_print)
    data += bytearray(twpd_wide)

    return data


def convert_for_liveness(input_data, debug_print=None, vflip: bool = False) -> bytes:
    """
    Принимает путь к файлу (str) или bytes.
    Возвращает bytes MP4 в формате Android MediaRecorder.
    """
    if debug_print is None:
        debug_print = lambda msg: None

    twpd_wide = _load_twpd(debug_print=debug_print)

    with tempfile.TemporaryDirectory() as tmpdir:
        if isinstance(input_data, (str, os.PathLike)):
            input_path = str(input_data)
        else:
            input_path = os.path.join(tmpdir, "input.mp4")
            with open(input_path, "wb") as f:
                f.write(input_data)

        output_path = os.path.join(tmpdir, "output.mp4")

        flip_str = " + vflip" if vflip else ""
        debug_print(f"FFmpeg: 640x480, Baseline, no audio{flip_str}...")
        _ffmpeg_reencode(input_path, output_path, vflip=vflip)

        with open(output_path, "rb") as f:
            raw = bytearray(f.read())
        debug_print(f"FFmpeg: {len(raw)} байт")

        debug_print("Патч atoms → Android MediaRecorder...")
        patched = _patch_mp4_atoms(raw, debug_print=debug_print, twpd_wide=twpd_wide)

        debug_print(f"Итого: {len(patched)} байт")
        return bytes(patched)


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("python convert_to_android.py input.mp4 [output.mp4]")
        sys.exit(1)
    result = convert_for_liveness(sys.argv[1], debug_print=print)
    out = sys.argv[2] if len(sys.argv) > 2 else "android_output.mp4"
    with open(out, "wb") as f:
        f.write(result)
    print(f"→ {out}")