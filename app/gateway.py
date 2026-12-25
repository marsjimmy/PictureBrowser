#!/usr/bin/env python3
"""图片浏览器 · 飞牛统一网关适配（Unix Socket → 本机 Web 服务，流式转发图片）。"""
from __future__ import annotations

import hmac
import http.client
import os
import re
import socket
import struct
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer

PREFIX = os.environ.get("GATEWAY_PREFIX", "/app/PictureBrowser").rstrip("/")
SOCKET_PATH = Path(os.environ["SOCKET_PATH"])
UPSTREAM_HOST = os.environ.get("UPSTREAM_HOST", "127.0.0.1")
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "18766"))
TOKEN_FILE = Path(os.environ.get("UI_TOKEN_FILE", "ui-token.txt"))
MAX_BODY = 2_000_000
TRUSTED_UIDS = {0, os.getuid()} | {
    int(value) for value in os.environ.get("PICTURE_BROWSER_GATEWAY_UIDS", "").split(",") if value.strip().isdigit()
}
FORWARD_HEADERS = (
    "Accept", "Accept-Language", "Content-Type", "Cookie", "If-None-Match",
    "If-Modified-Since", "Range", "User-Agent",
)
RESPONSE_HEADERS = (
    "Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "Cache-Control",
    "ETag", "Last-Modified", "Content-Disposition", "X-Content-Type-Options",
    "Content-Security-Policy", "Location",
)


class GatewayHandler(BaseHTTPRequestHandler):
    server_version = "PictureBrowserGateway/1.0"
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.settimeout(300)
        except OSError:
            pass

    def address_string(self) -> str:
        return "fnos-gateway"

    def _token(self) -> str:
        try:
            return TOKEN_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _target_path(self) -> str:
        path = self.path.split("#", 1)[0]
        if path == PREFIX:
            return "/"
        if path.startswith(PREFIX + "/"):
            path = path[len(PREFIX):]
        elif path.startswith(PREFIX + "?"):
            path = "/" + path[len(PREFIX):]
        else:
            # 非前缀路径一律拒绝，避免绕过网关前缀访问内部接口。
            return ""
        if not path.startswith("/"):
            return ""
        return path

    def _simple(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _proxy(self) -> None:
        if not hasattr(socket, "SO_PEERCRED"):
            self._simple(403, "Unable to verify local gateway identity.")
            return
        try:
            _, uid, _ = struct.unpack("3i", self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        except OSError:
            self._simple(403, "Unable to verify local gateway identity.")
            return
        if uid not in TRUSTED_UIDS:
            self.close_connection = True
            self._simple(403, "Local gateway identity is not authorized.")
            return
        token = self._token()
        if len(token) < 32:
            self._simple(503, "图片浏览器正在启动，请稍后重试。")
            return
        if self.path == PREFIX:
            self.send_response(302)
            self.send_header("Location", PREFIX + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        target = self._target_path()
        if not target:
            self._simple(404, "Not Found")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._simple(400, "Invalid request length.")
            return
        body = self.rfile.read(length) if length else None

        headers = {}
        for key in FORWARD_HEADERS:
            value = self.headers.get(key)
            if value is not None:
                headers[key] = value
        headers["Authorization"] = "Bearer " + token
        headers["X-Forwarded-Prefix"] = PREFIX
        headers["X-Forwarded-For"] = self.client_address[0] if self.client_address else ""
        headers["Connection"] = "close"
        if body is not None:
            headers["Content-Length"] = str(len(body))
        elif self.command in ("POST", "PUT"):
            headers["Content-Length"] = "0"

        conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=300)
        try:
            conn.request(self.command, target, body=body, headers=headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for key in RESPONSE_HEADERS:
                value = resp.getheader(key)
                if value is not None:
                    self.send_header(key, value)
            # 上游返回 Content-Length 时按 Content-Length 透传；否则关闭连接表示结束。
            if resp.getheader("Content-Length") is None:
                self.send_header("Connection", "close")
                self.close_connection = True
                self.send_header("Transfer-Encoding", "chunked")
                chunked = True
            else:
                chunked = False
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if chunked:
                        self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii"))
                        self.wfile.write(chunk)
                        self.wfile.write(b"\r\n")
                    else:
                        self.wfile.write(chunk)
                    try:
                        self.wfile.flush()
                    except OSError:
                        break
                if chunked:
                    self.wfile.write(b"0\r\n\r\n")
                    try:
                        self.wfile.flush()
                    except OSError:
                        pass
        except (OSError, http.client.HTTPException):
            try:
                self._simple(502, "图片浏览器服务尚未就绪。")
            except OSError:
                pass
        finally:
            conn.close()

    def do_GET(self) -> None:
        self._proxy()

    def do_HEAD(self) -> None:
        self._proxy()

    def do_POST(self) -> None:
        self._proxy()

    def do_PUT(self) -> None:
        self._simple(405, "Method Not Allowed")

    def do_DELETE(self) -> None:
        self._simple(405, "Method Not Allowed")

    def log_message(self, fmt: str, *args: object) -> None:
        message = re.sub(r"([?&](?:key|token)=)[^&\s\"]+", r"\1[redacted]", fmt % args)
        print(f"[{self.log_date_time_string()}] {self.address_string()} {message}", flush=True)


class GatewayServer(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        SOCKET_PATH.unlink()
    except FileNotFoundError:
        pass
    with GatewayServer(str(SOCKET_PATH), GatewayHandler) as httpd:
        os.chmod(SOCKET_PATH, 0o660)
        print(f"gateway listening on {SOCKET_PATH} -> {UPSTREAM_HOST}:{UPSTREAM_PORT}", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())