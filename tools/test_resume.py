"""验证 app.update.download() 的断点续传。

本地起一个支持 Range 的 HTTP 服务，先把半成品写进 dest.part，再调 download()，
确认它用 Range 从断点接着下、最终字节与 sha256 完全一致、.part 被清掉。

用法： python tools/test_resume.py
"""
import hashlib
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.update import download  # noqa: E402

PAYLOAD = bytes(range(256)) * 16384  # 4 MB，可复现
SHA = hashlib.sha256(PAYLOAD).hexdigest()


class RangeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        start = 0
        rng = self.headers.get("Range") or ""
        if rng.startswith("bytes="):
            start = int((rng.split("=", 1)[1].split("-")[0]) or 0)
        body = PAYLOAD[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        for i in range(0, len(body), 65536):
            self.wfile.write(body[i:i + 65536])
        self.server.ranges.append(start)


class Server(ThreadingHTTPServer):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.ranges = []


def main():
    httpd = Server(("127.0.0.1", 0), RangeHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    work = tempfile.mkdtemp(prefix="resume_")
    dest = os.path.join(work, "pkg.zip")
    # download() 给每个候选源分配独立的半成品：第 1 个源 = .part0
    part = dest + ".part0"
    half = len(PAYLOAD) // 2
    with open(part, "wb") as fh:
        fh.write(PAYLOAD[:half])
    print(f"预置半成品：{half} 字节（{half * 100 // len(PAYLOAD)}%）")

    seen = []

    def progress(done, total):
        seen.append(done)

    download(
        f"http://127.0.0.1:{port}/pkg.zip",
        dest,
        progress=progress,
        sha256=SHA,
        size_hint=len(PAYLOAD),
        log=lambda m: print("  log:", m),
    )

    with open(dest, "rb") as fh:
        got = fh.read()

    assert httpd.ranges and httpd.ranges[0] == half, f"服务端没收到断点 Range：{httpd.ranges}"
    assert got == PAYLOAD, "下载内容与源不一致"
    leftover = [n for n in os.listdir(work) if ".part" in n]
    assert not leftover, f"半成品没清干净：{leftover}"
    assert seen and seen[0] >= half, f"进度没从断点起步：{seen[:3]}"
    print(f"服务端收到的 Range 起点：{httpd.ranges}")
    print(f"进度起点：{seen[0]} 字节 → `{len(got)} 字节")
    print("断点续传 OK：206 续传、sha256 一致、半成品已清理")
    return 0


if __name__ == "__main__":
    sys.exit(main())
