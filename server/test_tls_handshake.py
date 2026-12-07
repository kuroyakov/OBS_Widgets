#!/usr/bin/env python3
"""TLS 非同期ハンドシェイクおよびタイムアウト・セマフォ回復テスト (Issue #109)。"""

import http.client
import importlib.util
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

_SERVER_PY_PATH = os.path.join(REPO_ROOT, "server.py")
_SPEC = importlib.util.spec_from_file_location("obs_widgets_server_entry", _SERVER_PY_PATH)
server_entry = importlib.util.module_from_spec(_SPEC)
assert _SPEC is not None and _SPEC.loader is not None
_SPEC.loader.exec_module(server_entry)


class _OkHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def do_GET(self):
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class TestTlsHandshakeMocked(unittest.TestCase):
    def test_do_handshake_success_sets_and_restores_timeout_and_releases_slot(self):
        srv = server_entry.ResilientThreadingHTTPServer.__new__(
            server_entry.ResilientThreadingHTTPServer
        )
        srv._request_slots = threading.Semaphore(1)
        srv.TLS_HANDSHAKE_TIMEOUT_SEC = 10.0
        self.assertTrue(srv._request_slots.acquire(blocking=False))

        events = []
        fake_req = mock.MagicMock(spec=ssl.SSLSocket)
        fake_req.gettimeout.return_value = None
        fake_req.settimeout.side_effect = lambda val: events.append(("settimeout", val))
        fake_req.do_handshake.side_effect = lambda: events.append(("do_handshake",))

        with mock.patch.object(
            server_entry.ThreadingHTTPServer,
            "process_request_thread",
            side_effect=lambda req, addr: events.append(("super_process", req)),
        ) as super_mock, mock.patch.object(srv, "shutdown_request") as shutdown_mock:
            srv.process_request_thread(fake_req, ("127.0.0.1", 50000))

        self.assertEqual(
            events,
            [
                ("settimeout", 10.0),
                ("do_handshake",),
                ("settimeout", None),
                ("super_process", fake_req),
            ],
        )
        super_mock.assert_called_once()
        shutdown_mock.assert_not_called()
        self.assertTrue(srv._request_slots.acquire(blocking=False))

    def test_do_handshake_failure_closes_request_and_releases_slot(self):
        for exc in (TimeoutError("handshake timed out"), ssl.SSLError("bad client hello")):
            with self.subTest(exc=type(exc).__name__):
                srv = server_entry.ResilientThreadingHTTPServer.__new__(
                    server_entry.ResilientThreadingHTTPServer
                )
                srv._request_slots = threading.Semaphore(1)
                srv.TLS_HANDSHAKE_TIMEOUT_SEC = 0.2
                self.assertTrue(srv._request_slots.acquire(blocking=False))

                fake_req = mock.MagicMock(spec=ssl.SSLSocket)
                fake_req.gettimeout.return_value = None
                fake_req.do_handshake.side_effect = exc

                with mock.patch.object(
                    server_entry.ThreadingHTTPServer,
                    "process_request_thread",
                ) as super_mock, mock.patch.object(srv, "shutdown_request") as shutdown_mock:
                    srv.process_request_thread(fake_req, ("127.0.0.1", 50001))

                shutdown_mock.assert_called_once_with(fake_req)
                super_mock.assert_not_called()
                fake_req.settimeout.assert_any_call(0.2)
                fake_req.settimeout.assert_any_call(None)
                self.assertTrue(srv._request_slots.acquire(blocking=False))


class TestTlsHandshakeRealServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("openssl"):
            raise unittest.SkipTest("openssl binary is required for real TLS test")

    def _create_self_signed_cert(self, tmp_dir):
        cert_path = os.path.join(tmp_dir, "cert.pem")
        key_path = os.path.join(tmp_dir, "key.pem")
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-keyout",
                key_path,
                "-out",
                cert_path,
                "-days",
                "1",
                "-nodes",
                "-subj",
                "/CN=127.0.0.1",
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        return cert_path, key_path

    def test_non_blocking_handshake_timeout_and_non_tls_recovery(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            cert_path, key_path = self._create_self_signed_cert(tmp_dir)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cert_path, key_path)

            httpd = server_entry.ResilientThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
            httpd.TLS_HANDSHAKE_TIMEOUT_SEC = 0.2
            httpd.socket = ctx.wrap_socket(
                httpd.socket, server_side=True, do_handshake_on_connect=False
            )
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            client_ctx = ssl.create_default_context(cafile=cert_path)
            client_ctx.check_hostname = False
            try:
                # 1) ClientHello を送らない生 TCP 接続を保持したまま別クライアントが即応答すること
                idle_sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                try:
                    conn = http.client.HTTPSConnection(
                        "127.0.0.1", port, context=client_ctx, timeout=2.0
                    )
                    try:
                        conn.request("GET", "/health")
                        resp = conn.getresponse()
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(resp.read(), b"ok")
                    finally:
                        conn.close()

                    # 2) idle_sock がタイムアウトで閉じられること
                    idle_sock.settimeout(2.0)
                    self.assertEqual(idle_sock.recv(1024), b"")
                finally:
                    idle_sock.close()

                # 3) 非 TLS データ送信 (SSLError) 後も継続稼働すること
                plain_sock = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                try:
                    plain_sock.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                    plain_sock.settimeout(2.0)
                    try:
                        plain_sock.recv(1024)
                    except OSError:
                        pass
                finally:
                    plain_sock.close()

                # セマフォ枠がすべて回復していること
                deadline = time.monotonic() + 2.0
                recovered = False
                while time.monotonic() < deadline:
                    acquired = 0
                    for _ in range(httpd.MAX_CONCURRENT_REQUESTS):
                        if not httpd._request_slots.acquire(blocking=False):
                            break
                        acquired += 1
                    for _ in range(acquired):
                        httpd._request_slots.release()
                    if acquired == httpd.MAX_CONCURRENT_REQUESTS:
                        recovered = True
                        break
                    time.sleep(0.01)
                self.assertTrue(recovered, "semaphore slots did not recover")

                conn2 = http.client.HTTPSConnection(
                    "127.0.0.1", port, context=client_ctx, timeout=2.0
                )
                try:
                    conn2.request("GET", "/health")
                    resp2 = conn2.getresponse()
                    self.assertEqual(resp2.status, 200)
                finally:
                    conn2.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
