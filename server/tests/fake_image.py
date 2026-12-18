"""Local fake image origin for image-proxy tests."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32
GIF = b"GIF89a" + b"0" * 32
WEBP = b"RIFF" + b"\x20\x00\x00\x00" + b"WEBP" + b"0" * 32
AVIF = b"\x00\x00\x00\x18ftypavif" + b"0" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'


class FakeImageServer:
    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.last_headers: dict[str, str] | None = None
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.image = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-image", daemon=True)
        self._thread.start()

    def _make_handler(self):
        img = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "FakeImage/1.0"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send(self, status: int, content_type: str | None, body: bytes, extra: dict[str, str] | None = None) -> None:
                self.send_response(status)
                if content_type is not None:
                    self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                under = self.path.split("?", 1)[0]
                with img._lock:
                    img.hits[under] = img.hits.get(under, 0) + 1
                    img.last_headers = {k.lower(): v for k, v in self.headers.items()}
                if under == "/png":
                    self._send(200, "image/png", PNG)
                elif under == "/jpeg":
                    self._send(200, "image/jpeg", JPEG)
                elif under == "/gif":
                    self._send(200, "image/gif", GIF)
                elif under == "/webp":
                    self._send(200, "image/webp", WEBP)
                elif under == "/avif":
                    self._send(200, "image/avif", AVIF)
                elif under == "/svg":
                    self._send(200, "image/svg+xml", SVG)
                elif under == "/html":
                    self._send(200, "text/html", b"<html>nope</html>")
                elif under == "/spoof":
                    self._send(200, "image/png", b"<html>not a png</html>")
                elif under == "/empty":
                    self._send(200, "image/png", b"")
                elif under == "/redirect":
                    self._send(302, None, b"", {"Location": f"{img.base_url}/png"})
                elif under == "/redirect-metadata":
                    self._send(302, None, b"", {"Location": "http://169.254.169.254/latest/meta-data/"})
                elif under == "/large":
                    self._send(200, "image/png", PNG + b"x" * 4096)
                elif under == "/large-chunked":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    for _ in range(8):
                        self.wfile.write(PNG + b"x" * 512)
                        self.wfile.flush()
                elif under == "/slow":
                    time.sleep(2.0)
                    try:
                        self._send(200, "image/png", PNG)
                    except OSError:
                        return
                elif under == "/notype":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(PNG)))
                    self.end_headers()
                    self.wfile.write(PNG)
                elif under == "/nosniff":
                    self._send(200, "image/png", PNG, {"X-Upstream": "should-not-pass"})
                else:
                    self._send(404, "text/plain", b"not found")

        return Handler

    def close(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2)
