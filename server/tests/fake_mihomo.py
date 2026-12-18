"""Local fake mihomo upstreams for tests: HTTP (ThreadingHTTPServer) and WebSocket."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from websockets.sync.server import serve as ws_serve


class FakeMihomo:
    def __init__(self, *, secret: str = "secret-token", auth_mode: str = "require") -> None:
        self.secret = secret
        self.auth_mode = auth_mode
        self.requests: list[dict[str, Any]] = []
        self.redirect_to: str | None = None
        self.delay: float = 0.0
        self.stream_chunks: list[bytes] | None = None
        self.stream_delay: float = 0.0
        self.extra_headers: dict[str, str] = {}
        self.response_status: int | None = None
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self._server.fake = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-mihomo", daemon=True)
        self._thread.start()

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()
        self.redirect_to = None
        self.delay = 0.0
        self.stream_chunks = None
        self.stream_delay = 0.0
        self.extra_headers = {}
        self.response_status = None

    @property
    def last(self) -> dict[str, Any] | None:
        with self._lock:
            return self.requests[-1] if self.requests else None

    def _authorized(self, auth: str | None) -> bool:
        if self.auth_mode == "accept_any":
            return True
        if self.auth_mode == "always_401":
            return False
        if self.auth_mode == "always_403":
            return False
        return auth == f"Bearer {self.secret}"

    def _make_handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "FakeMihomo/1.0"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _read_body(self) -> bytes:
                length = self.headers.get("Content-Length")
                if length:
                    return self.rfile.read(int(length))
                if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                    chunks: list[bytes] = []
                    while True:
                        line = self.rfile.readline().strip()
                        if not line:
                            break
                        try:
                            size = int(line.split(b";", 1)[0], 16)
                        except ValueError:
                            break
                        if size == 0:
                            self.rfile.readline()
                            break
                        chunks.append(self.rfile.read(size))
                        self.rfile.readline()
                    return b"".join(chunks)
                return b""

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self._read_body() if (length or self.headers.get("Transfer-Encoding")) else b""
                record = {
                    "method": self.command,
                    "target": self.path,
                    "requestline": self.requestline,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body.decode("utf-8", errors="replace"),
                }
                with fake._lock:
                    fake.requests.append(record)
                if fake.delay:
                    time.sleep(fake.delay)
                if fake.response_status is not None:
                    # Used to simulate non-auth upstream failures.
                    raw = json.dumps({"status": fake.response_status}).encode("utf-8")
                    self.send_response(fake.response_status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    for key, value in fake.extra_headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                auth = self.headers.get("Authorization")
                if not fake._authorized(auth):
                    status = 403 if fake.auth_mode == "always_403" else 401
                    raw = json.dumps({"message": "Unauthorized"}).encode("utf-8")
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if fake.redirect_to is not None:
                    self.send_response(302)
                    self.send_header("Location", fake.redirect_to)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if fake.stream_chunks is not None:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Connection", "close")
                    for key, value in fake.extra_headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.close_connection = True
                    for chunk in fake.stream_chunks:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        if fake.stream_delay:
                            time.sleep(fake.stream_delay)
                    return
                if self.path.startswith("/version"):
                    payload: Any = {"version": "v1.19.0-fake", "meta": True}
                else:
                    payload = {
                        "method": self.command,
                        "target": self.path,
                        "body": record["body"],
                        "authorization": auth,
                        "headers": record["headers"],
                    }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for key, value in fake.extra_headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._handle()

            def do_POST(self) -> None:  # noqa: N802
                self._handle()

            def do_PUT(self) -> None:  # noqa: N802
                self._handle()

            def do_PATCH(self) -> None:  # noqa: N802
                self._handle()

            def do_DELETE(self) -> None:  # noqa: N802
                self._handle()

            def do_HEAD(self) -> None:  # noqa: N802
                self._handle()

        return Handler

    def close(self) -> None:
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
            self._thread.join(timeout=2)


class FakeMihomoWS:
    """Minimal upstream mihomo WebSocket: validates Bearer auth, records the
    handshake, sends one welcome frame and echoes subsequent frames."""

    def __init__(self, *, secret: str = "secret-token", auth_mode: str = "require") -> None:
        self.secret = secret
        self.auth_mode = auth_mode
        self.records: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server = ws_serve(
            self._handler,
            sock=self._sock,
            process_request=self._process_request,
            ping_interval=None,
            ping_timeout=None,
            max_size=32 * 1024 * 1024,
        )
        self._thread = threading.Thread(target=self._server.serve_forever, name="fake-mihomo-ws", daemon=True)
        self._thread.start()

    @property
    def last(self) -> dict[str, Any] | None:
        with self._lock:
            return self.records[-1] if self.records else None

    def _authorized(self, auth: str | None) -> bool:
        if self.auth_mode == "accept_any":
            return True
        if self.auth_mode == "always_401":
            return False
        return auth == f"Bearer {self.secret}"

    def _process_request(self, connection: Any, request: Any) -> Any:
        record = {
            "path": request.path,
            "headers": {k.lower(): v for k, v in request.headers.items()},
        }
        with self._lock:
            self.records.append(record)
        if not self._authorized(request.headers.get("Authorization")):
            return connection.respond(401, "Unauthorized")
        return None

    def _handler(self, connection: Any) -> None:
        try:
            connection.send("welcome")
            for message in connection:
                if message == "close-me":
                    connection.close(1000, "bye")
                    return
                if message == "big":
                    connection.send("x" * 2_000_000)
                    continue
                connection.send(message)
        except Exception:
            return

    def close(self) -> None:
        try:
            self._server.shutdown()
        finally:
            try:
                self._sock.close()
            except OSError:
                pass
            self._thread.join(timeout=2)
