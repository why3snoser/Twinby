import sys
video_path = sys.argv[1] if len(sys.argv) > 1 else "2.mp4"
out_path = sys.argv[2] if len(sys.argv) > 2 else "2_with_twpd.mp4"

data = open(video_path, "rb").read()
twpd = open("latest_twpd.bin", "rb").read()
open(out_path, "wb").write(data + twpd)
print(f"ok: {out_path} ({len(data) + len(twpd)} bytes)")
