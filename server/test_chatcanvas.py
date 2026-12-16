#!/usr/bin/env python3
"""
ChatCanvas (Issue #122) の単体・HTTP テスト:
- server/chatcanvas.py: import 時スレッド非起動、初期オフ、PNG/JPEG 検証・寸法抽出、
  サイズ上限、SSE 登録上限・通知・stop 抜け
- server/handler.py: /api/chatcanvas/{share,unshare,state,stream,image} の正常系・
  認証/Origin 拒否系（副作用なし）・SSE 同時接続上限 503・モジュール無効時 404 縮退
"""

import http.client
import importlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import chatcanvas  # noqa: E402
from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402


def _make_minimal_png(width=320, height=180):
    """IHDR チャンクを持つ最小限の有効 PNG バイト列を生成する。"""
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend_chunk = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + iend_chunk


def _make_minimal_jpeg(width=640, height=360):
    """SOF0 セグメントを持つ最小限の有効 JPEG バイト列を生成する。"""
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    sof0_seg = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    return b"\xff\xd8\xff\xe0\x00\x02" + sof0_seg + b"\xff\xd9"


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    resp = None
    try:
        req_headers = dict(headers or {})
        if body is not None and "Content-Length" not in {k.title() for k in req_headers}:
            req_headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        if resp is not None:
            resp.close()
        conn.close()


class TestChatCanvasStore(unittest.TestCase):
    def setUp(self):
        self.store = chatcanvas.ChatCanvasStore(max_streams=2)

    def test_import_does_not_start_threads(self):
        before = {t.ident for t in threading.enumerate()}
        importlib.reload(chatcanvas)
        after = {t.ident for t in threading.enumerate()}
        self.assertEqual(after - before, set())

    def test_initial_state_is_inactive(self):
        st = self.store.get_state()
        self.assertFalse(st["active"])
        self.assertEqual(st["seq"], 0)
        self.assertEqual(st["width"], 0)
        self.assertEqual(st["height"], 0)
        self.assertEqual(self.store.get_image(), (None, None))

    def test_share_png_and_jpeg_and_unshare(self):
        png = _make_minimal_png(1280, 720)
        st1 = self.store.share_image(png, "image/png")
        self.assertTrue(st1["active"])
        self.assertEqual(st1["seq"], 1)
        self.assertEqual(st1["width"], 1280)
        self.assertEqual(st1["height"], 720)
        self.assertEqual(self.store.get_image(), (png, "image/png"))

        jpg = _make_minimal_jpeg(800, 600)
        st2 = self.store.share_image(jpg, "image/jpeg")
        self.assertTrue(st2["active"])
        self.assertEqual(st2["seq"], 2)
        self.assertEqual(st2["width"], 800)
        self.assertEqual(st2["height"], 600)
        self.assertEqual(self.store.get_image(), (jpg, "image/jpeg"))

        st3 = self.store.unshare_image()
        self.assertFalse(st3["active"])
        self.assertEqual(st3["seq"], 3)
        self.assertEqual(self.store.get_image(), (None, None))

    def test_invalid_inputs_do_not_mutate_state(self):
        png = _make_minimal_png(320, 180)
        before_state = self.store.share_image(png, "image/png")

        with self.assertRaises(ValueError):
            self.store.share_image(b"", "image/png")
        with self.assertRaises(ValueError):
            self.store.share_image(b"not-a-png", "image/png")
        with self.assertRaises(ValueError):
            self.store.share_image(png, "image/jpeg")
        with self.assertRaises(ValueError):
            self.store.share_image(png, "image/webp")
        with self.assertRaises(chatcanvas.ImageTooLargeError):
            self.store.share_image(
                b"\x89PNG\r\n\x1a\n" + b"\x00" * chatcanvas.MAX_IMAGE_BYTES,
                "image/png",
            )

        self.assertEqual(self.store.get_state(), before_state)
        self.assertEqual(self.store.get_image(), (png, "image/png"))

    def test_stream_limit_and_stop_unblocks_waiter(self):
        self.assertTrue(self.store.register_stream())
        self.assertTrue(self.store.register_stream())
        self.assertFalse(self.store.register_stream())
        self.store.unregister_stream()
        self.assertTrue(self.store.register_stream())

        # wait_stream_update は初回 (last_seq=None) で即座に現在状態を返す
        changed, seq, payload = self.store.wait_stream_update(last_seq=None, timeout=1.0)
        self.assertTrue(changed)
        self.assertEqual(seq, 0)
        self.assertFalse(payload["active"])

        # stop() が待機中スレッドを即座に起こす
        finished = threading.Event()
        result_holder = []

        def waiter():
            result_holder.append(self.store.wait_stream_update(last_seq=seq, timeout=5.0))
            finished.set()

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.05)
        self.store.stop()
        self.assertTrue(finished.wait(timeout=2.0))
        self.assertTrue(self.store.is_stopped())
        self.assertEqual(result_holder[0][0], False)


class TestChatCanvasHttpApi(unittest.TestCase):
    def setUp(self):
        chatcanvas.reset()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        chatcanvas.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        chatcanvas.reset()

    def test_initial_state_and_image_404(self):
        st, _, raw = _http_request(self.port, "GET", "/api/chatcanvas/state")
        self.assertEqual(st, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertFalse(data["active"])
        self.assertEqual(data["seq"], 0)
        self.assertNotIn("image_bytes", data)

        st_img, _, _ = _http_request(self.port, "GET", "/api/chatcanvas/image")
        self.assertEqual(st_img, 404)

    def test_share_state_image_unshare_lifecycle(self):
        png = _make_minimal_png(1920, 1080)
        st, _, raw = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=png,
            headers={"Content-Type": "image/png"},
        )
        self.assertEqual(st, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["status"], "shared")
        self.assertTrue(body["state"]["active"])
        self.assertEqual(body["state"]["width"], 1920)
        self.assertEqual(body["state"]["height"], 1080)

        st_state, _, raw_state = _http_request(self.port, "GET", "/api/chatcanvas/state")
        self.assertEqual(st_state, 200)
        state = json.loads(raw_state.decode("utf-8"))
        self.assertTrue(state["active"])
        self.assertEqual(state["seq"], body["state"]["seq"])

        st_img, headers_img, raw_img = _http_request(self.port, "GET", "/api/chatcanvas/image")
        self.assertEqual(st_img, 200)
        self.assertEqual(headers_img.get("content-type"), "image/png")
        self.assertEqual(headers_img.get("x-content-type-options"), "nosniff")
        self.assertIn("no-store", headers_img.get("cache-control", ""))
        self.assertEqual(raw_img, png)

        st_un, _, raw_un = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/unshare",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_un, 200)
        un_body = json.loads(raw_un.decode("utf-8"))
        self.assertEqual(un_body["status"], "unshared")
        self.assertFalse(un_body["state"]["active"])

        st_img2, _, _ = _http_request(self.port, "GET", "/api/chatcanvas/image")
        self.assertEqual(st_img2, 404)

    def test_rejection_cases_have_no_side_effects(self):
        # 初期状態（未共有）のまま各種拒否系を叩き、状態不変を確認
        before = chatcanvas.get_state()

        # Origin: null -> 403
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=_make_minimal_png(),
            headers={"Content-Type": "image/png", "Origin": "null"},
        )
        self.assertEqual(st, 403)
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/unshare",
            body=b"{}",
            headers={"Content-Type": "application/json", "Origin": "null"},
        )
        self.assertEqual(st, 403)

        # 越境 Origin（トークンなし）-> 403
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=_make_minimal_png(),
            headers={"Content-Type": "image/png", "Origin": "https://evil.example"},
        )
        self.assertEqual(st, 403)
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/unshare",
            body=b"{}",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
        )
        self.assertEqual(st, 403)

        # 未認証（非ローカル発信 + トークンなし）-> 401
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/share",
                body=_make_minimal_png(),
                headers={"Content-Type": "image/png"},
            )
            self.assertEqual(st, 401)
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/unshare",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 401)

        # 空ボディ -> 400
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=b"",
            headers={"Content-Type": "image/png"},
        )
        self.assertEqual(st, 400)

        # 不正 Content-Type -> 415
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=_make_minimal_png(),
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st, 415)

        # 不正マジックバイト -> 400
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/chatcanvas/share",
            body=b"<html>not an image</html>",
            headers={"Content-Type": "image/png"},
        )
        self.assertEqual(st, 400)

        # サイズ超過 -> 413（Content-Length ヘッダで即拒否）
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            oversize = chatcanvas.MAX_IMAGE_BYTES + 1
            req = (
                f"POST /api/chatcanvas/share HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"Content-Type: image/png\r\n"
                f"Content-Length: {oversize}\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(req)
            resp_head = sock.recv(4096).decode("iso-8859-1", "replace")
            self.assertIn("413", resp_head.splitlines()[0])
        finally:
            sock.close()

        self.assertEqual(chatcanvas.get_state(), before)
        self.assertEqual(chatcanvas.get_image(), (None, None))

    def test_remote_client_with_valid_api_token_succeeds(self):
        token = server_config.get_or_create_api_token()
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/share",
                body=_make_minimal_jpeg(400, 300),
                headers={"Content-Type": "image/jpeg", "X-Widget-Token": token},
            )
            self.assertEqual(st, 200)
            st_un, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/unshare",
                body=b"{}",
                headers={"Content-Type": "application/json", "X-Widget-Token": token},
            )
            self.assertEqual(st_un, 200)

    def test_sse_stream_delivers_updates_and_enforces_limit(self):
        # 1. SSE 接続して初期イベント＋share 更新を受信
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        resp = None
        try:
            conn.request("GET", "/api/chatcanvas/stream")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.getheader("Content-Type", ""))
            self.assertEqual(resp.getheader("Connection", "").lower(), "close")

            line1 = resp.fp.readline().decode("utf-8")
            self.assertTrue(line1.startswith("data: "))
            first = json.loads(line1[len("data: "):])
            self.assertFalse(first["active"])
            resp.fp.readline()  # 空行

            # 共有を実行すると即座に SSE 通知が届く
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/share",
                body=_make_minimal_png(100, 100),
                headers={"Content-Type": "image/png"},
            )
            self.assertEqual(st, 200)

            line2 = resp.fp.readline().decode("utf-8")
            self.assertTrue(line2.startswith("data: "))
            second = json.loads(line2[len("data: "):])
            self.assertTrue(second["active"])
            self.assertEqual(second["seq"], 1)
        finally:
            if resp is not None:
                resp.close()
            conn.close()

        # 2. 同時接続上限超過時に 503 + Retry-After: 2 + Connection: close を返す
        with mock.patch.object(server_handler, "_register_chatcanvas_stream", return_value=False):
            st503, hdrs503, _ = _http_request(self.port, "GET", "/api/chatcanvas/stream")
            self.assertEqual(st503, 503)
            self.assertEqual(hdrs503.get("retry-after"), "2")
            self.assertEqual(hdrs503.get("connection", "").lower(), "close")

    def test_disabled_module_returns_404(self):
        with mock.patch.object(server_handler, "_CHATCANVAS_ENABLED", False):
            for path in ("/api/chatcanvas/state", "/api/chatcanvas/image", "/api/chatcanvas/stream"):
                st, _, _ = _http_request(self.port, "GET", path)
                self.assertEqual(st, 404, f"GET {path} should be 404 when disabled")
            st_share, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/share",
                body=_make_minimal_png(),
                headers={"Content-Type": "image/png"},
            )
            self.assertEqual(st_share, 404)
            st_unshare, _, _ = _http_request(
                self.port,
                "POST",
                "/api/chatcanvas/unshare",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_unshare, 404)


class TestChatCanvasAnnotateJs(unittest.TestCase):
    """統合版 ChatCanvas/WebCanvas の JS 構文検査・注記モジュール単体テスト (Issue #161)。"""

    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available")

    def test_chatcanvas_js_syntax_check(self):
        js_files = (
            "ChatCanvas/js/annotate.js",
            "ChatCanvas/js/overlay.js",
            "ChatCanvas/js/pad.js",
            "Admin/js/admin.js",
        )
        for rel_path in js_files:
            proc = subprocess.run(
                [self.node_bin, "--check", os.path.join(REPO_ROOT, rel_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"node --check failed for {rel_path}:\n{proc.stderr}",
            )

    def test_annotate_unit_tests_pass(self):
        proc = subprocess.run(
            [self.node_bin, "--test", os.path.join(REPO_ROOT, "ChatCanvas/test/annotate.test.js")],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"annotate.test.js failed:\n{proc.stdout}\n{proc.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
