#!/usr/bin/env python3
"""
Issue #197: server/ws_server.py (RFC 6455 サーバー側 WebSocket) 単体テスト

カバー範囲:
- RFC 6455 §1.3 ハンドシェイク応答鍵 (Sec-WebSocket-Accept) およびヘッダ検証
- 非マスクのサーバー送信フレーム生成 (7-bit / 16-bit / 64-bit ペイロード長)
- クライアント → サーバーの MASK ビット強制 (未マスク時 Close 1002 即時切断)
- RSV 非 0・未知オペコード・コントロールフレーム分割/長大ペイロード拒否 (Close 1002)
- 受信フレーム / 再構成メッセージ 64 KiB 上限超過のヘッダ時点即時拒否 (Close 1009)
- 分割フレーム (FIN=0 + 継続フレーム) とコントロールフレーム (Ping) 割り込み再構成
- Ping (0x9) への自動 Pong (0xA) 応答、Pong 受信カウンタ更新、Close (0x8) 対称応答
- 不正 UTF-8 テキスト拒否 (Close 1007)
- BufferedReader (rfile) の先読みバイト吸い出し (extract_buffered_bytes)
- TLS ssl.SSLSocket.pending() > 0 時の select バイパス読み取り (R1)
"""

import os
import socket
import ssl
import struct
import sys
import threading
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import ws_server  # noqa: E402


def _build_client_frame(opcode, payload=b"", *, fin=True, masked=True, rsv=0, mask_key=b"\x12\x34\x56\x78", override_len=None):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    data = bytes(payload)
    first = (0x80 if fin else 0x00) | (rsv & 0x70) | (opcode & 0x0F)
    length = len(data) if override_len is None else int(override_len)
    mask_bit = 0x80 if masked else 0x00
    header = bytearray([first])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack(">Q", length))
    if masked:
        header.extend(mask_key)
        body = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
    else:
        body = data
    return bytes(header) + body


def _read_server_frame(sock, timeout=2.0):
    sock.settimeout(timeout)

    def _recv_exact(n):
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("unexpected EOF reading server frame")
            buf.extend(chunk)
        return bytes(buf)

    hdr = _recv_exact(2)
    fin = bool(hdr[0] & 0x80)
    opcode = hdr[0] & 0x0F
    masked = bool(hdr[1] & 0x80)
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _recv_exact(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _recv_exact(8))[0]
    payload = _recv_exact(length) if length else b""
    return fin, opcode, masked, payload


class TestWsServerHandshakeAndEncoding(unittest.TestCase):
    def test_rfc6455_accept_key_vector(self):
        # RFC 6455 §1.3 公式テストベクタ
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        self.assertEqual(ws_server.compute_accept_key(key), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
        resp = ws_server.build_handshake_response(key).decode("ascii")
        self.assertTrue(resp.startswith("HTTP/1.1 101 Switching Protocols\r\n"))
        self.assertIn("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n", resp)
        self.assertTrue(resp.endswith("\r\n\r\n"))

    def test_validate_handshake_headers(self):
        valid = {
            "Upgrade": "WebSocket",
            "Connection": "keep-alive, Upgrade",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        ok, key = ws_server.validate_handshake_headers(valid)
        self.assertTrue(ok)
        self.assertEqual(key, "dGhlIHNhbXBsZSBub25jZQ==")

        bad_cases = [
            dict(valid, Upgrade="h2c"),
            dict(valid, Connection="keep-alive"),
            dict(valid, **{"Sec-WebSocket-Version": "8"}),
            dict(valid, **{"Sec-WebSocket-Key": ""}),
            dict(valid, **{"Sec-WebSocket-Key": "bad key with spaces"}),
            dict(valid, **{"Sec-WebSocket-Key": "bad\r\nInjected: 1"}),
        ]
        for hdrs in bad_cases:
            ok_case, _ = ws_server.validate_handshake_headers(hdrs)
            self.assertFalse(ok_case, f"expected failure for {hdrs}")

    def test_encode_server_frame_lengths(self):
        # < 126
        f_small = ws_server.encode_server_frame(ws_server.OPCODE_TEXT, b"hi")
        self.assertEqual(f_small[:2], bytes([0x81, 2]))
        self.assertEqual(f_small[2:], b"hi")

        # 126..65535
        payload_mid = b"a" * 300
        f_mid = ws_server.encode_server_frame(ws_server.OPCODE_TEXT, payload_mid)
        self.assertEqual(f_mid[0], 0x81)
        self.assertEqual(f_mid[1], 126)
        self.assertEqual(struct.unpack(">H", f_mid[2:4])[0], 300)
        self.assertEqual(f_mid[4:], payload_mid)

        # >= 65536
        payload_big = b"b" * 70000
        f_big = ws_server.encode_server_frame(ws_server.OPCODE_BINARY, payload_big)
        self.assertEqual(f_big[0], 0x82)
        self.assertEqual(f_big[1], 127)
        self.assertEqual(struct.unpack(">Q", f_big[2:10])[0], 70000)
        self.assertEqual(len(f_big), 10 + 70000)


class TestWsServerFraming(unittest.TestCase):
    def setUp(self):
        self.client_sock, self.server_sock = socket.socketpair()
        self.client_sock.settimeout(2.0)
        self.server_sock.settimeout(2.0)

    def tearDown(self):
        for s in (self.client_sock, self.server_sock):
            try:
                s.close()
            except OSError:
                pass

    def test_text_binary_and_json_roundtrip(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        conn.send_json({"event": "snapshot", "data": {"scene": "配信中"}})
        fin, op, masked, payload = _read_server_frame(self.client_sock)
        self.assertTrue(fin)
        self.assertEqual(op, ws_server.OPCODE_TEXT)
        self.assertFalse(masked)
        self.assertIn("配信中", payload.decode("utf-8"))

        # クライアント → サーバーのマスク付きテキスト & バイナリ
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, '{"type":"auth","token":"abc"}'))
        self.assertEqual(conn.recv_json(timeout=1.0), {"type": "auth", "token": "abc"})

        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_BINARY, b"\x00\x01\x02"))
        self.assertEqual(conn.recv_message(timeout=1.0), (ws_server.OPCODE_BINARY, b"\x00\x01\x02"))

    def test_unmasked_client_frame_rejected_with_1002(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, "hello", masked=False))
        with self.assertRaises(ws_server.WebSocketProtocolError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, ws_server.CLOSE_PROTOCOL_ERROR)
        fin, op, masked, payload = _read_server_frame(self.client_sock)
        self.assertTrue(fin)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertFalse(masked)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1002)

    def test_rsv_and_invalid_control_frames_rejected_with_1002(self):
        # RSV1 != 0
        conn = ws_server.WebSocketConnection(self.server_sock)
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, "x", rsv=0x40))
        with self.assertRaises(ws_server.WebSocketProtocolError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, 1002)
        _, op, _, payload = _read_server_frame(self.client_sock)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1002)

    def test_fragmented_control_frame_rejected_with_1002(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_PING, b"p", fin=False))
        with self.assertRaises(ws_server.WebSocketProtocolError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, 1002)

    def test_oversized_frame_header_rejected_immediately_with_1009(self):
        # 64 KiB + 1 を宣言するヘッダのみ送り、本体を送らなくても即 1009 で拒否すること (メモリ DoS 防止)
        conn = ws_server.WebSocketConnection(self.server_sock, max_frame_bytes=64 * 1024, max_message_bytes=64 * 1024)
        fake_header_only = _build_client_frame(
            ws_server.OPCODE_TEXT,
            b"",
            override_len=(64 * 1024) + 1,
        )
        self.client_sock.sendall(fake_header_only)
        with self.assertRaises(ws_server.WebSocketMessageTooBigError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, ws_server.CLOSE_MESSAGE_TOO_BIG)
        _, op, masked, payload = _read_server_frame(self.client_sock)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertFalse(masked)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1009)

    def test_oversized_fragmented_message_rejected_with_1009(self):
        conn = ws_server.WebSocketConnection(self.server_sock, max_frame_bytes=256, max_message_bytes=300)
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, b"a" * 200, fin=False))
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_CONT, b"b" * 200, fin=True))
        with self.assertRaises(ws_server.WebSocketMessageTooBigError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, 1009)
        _, op, _, payload = _read_server_frame(self.client_sock)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1009)

    def test_fragmented_text_with_interleaved_ping_and_pong(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        # UTF-8 マルチバイト文字をチャンク境界で分割し、途中に Ping と Pong を挟む
        raw = "こんにちはWebSocket".encode("utf-8")
        part1 = raw[:5]
        part2 = raw[5:]
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, part1, fin=False))
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_PING, b"ping-1", fin=True))
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_PONG, b"hb", fin=True))
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_CONT, part2, fin=True))

        msg = conn.recv_message(timeout=1.0)
        self.assertEqual(msg, (ws_server.OPCODE_TEXT, "こんにちはWebSocket"))
        self.assertEqual(conn.pong_count, 1)

        # Ping に対する自動 Pong 返信を確認
        fin, op, masked, payload = _read_server_frame(self.client_sock)
        self.assertTrue(fin)
        self.assertEqual(op, ws_server.OPCODE_PONG)
        self.assertFalse(masked)
        self.assertEqual(payload, b"ping-1")

    def test_invalid_utf8_text_rejected_with_1007(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_TEXT, b"\xff\xfe\xfd", fin=True))
        with self.assertRaises(ws_server.WebSocketProtocolError) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, ws_server.CLOSE_INVALID_PAYLOAD)
        _, op, _, payload = _read_server_frame(self.client_sock)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1007)

    def test_close_frame_echoed_symmetrically(self):
        conn = ws_server.WebSocketConnection(self.server_sock)
        close_payload = struct.pack(">H", 1000) + b"bye"
        self.client_sock.sendall(_build_client_frame(ws_server.OPCODE_CLOSE, close_payload, fin=True))
        with self.assertRaises(ws_server.WebSocketClosed) as ctx:
            conn.recv_message(timeout=1.0)
        self.assertEqual(ctx.exception.code, 1000)
        self.assertEqual(ctx.exception.reason, "bye")
        _, op, masked, payload = _read_server_frame(self.client_sock)
        self.assertEqual(op, ws_server.OPCODE_CLOSE)
        self.assertFalse(masked)
        self.assertEqual(struct.unpack(">H", payload[:2])[0], 1000)

    def test_extract_buffered_bytes_drains_pipelined_frame_without_blocking(self):
        # 1. パイプライン到着データあり -> 取り出せる
        pipelined = _build_client_frame(ws_server.OPCODE_TEXT, '{"type":"auth","token":"t"}')
        self.client_sock.sendall(b"GET /api/obs/hub/ws HTTP/1.1\r\nHost: localhost\r\n\r\n" + pipelined)
        rfile = self.server_sock.makefile("rb", -1)
        try:
            while rfile.readline() not in (b"\r\n", b""):
                pass
            extra = ws_server.extract_buffered_bytes(self.server_sock, rfile)
            self.assertEqual(extra, pipelined)
            # 2. バッファ空 -> ブロックせず即 b"" を返す
            self.assertEqual(ws_server.extract_buffered_bytes(self.server_sock, rfile), b"")
        finally:
            rfile.close()

    def test_tls_pending_bypasses_select_wait(self):
        # ssl.SSLSocket.pending() > 0 のとき select.select を待たずに recv すること (R1)
        frame = _build_client_frame(ws_server.OPCODE_TEXT, "tls-ok")

        class _FakeTlsSock:
            def __init__(self):
                self._chunks = [frame]
                self.select_called = False

            def pending(self):
                return len(self._chunks[0]) if self._chunks else 0

            def recv(self, n):
                if self._chunks:
                    return self._chunks.pop(0)
                return b""

            def fileno(self):
                self.select_called = True
                raise AssertionError("select.select must not be called when TLS pending() > 0")

        fake_tls = _FakeTlsSock()
        with unittest.mock.patch.object(ws_server.ssl, "SSLSocket", _FakeTlsSock):
            conn = ws_server.WebSocketConnection(fake_tls)
            self.assertTrue(conn.has_tls_pending())
            self.assertTrue(conn.has_buffered_data())
            msg = conn.recv_message(timeout=0.5)
            self.assertEqual(msg, (ws_server.OPCODE_TEXT, "tls-ok"))
            self.assertFalse(conn.has_tls_pending())
            self.assertFalse(fake_tls.select_called)

    def test_incomplete_frame_nonblocking_does_not_loop_and_has_tls_pending_false(self):
        # Audit R1 回帰テスト: 不完全フレーム到着後の timeout=0 受信で冗長反復しないこと、
        # および平文ソケットで has_tls_pending() が False であること
        conn = ws_server.WebSocketConnection(self.server_sock)
        full_frame = _build_client_frame(ws_server.OPCODE_TEXT, "hello")
        self.client_sock.sendall(full_frame[:2])

        orig_read_some = conn._read_some
        read_calls = 0

        def _counting_read_some(timeout):
            nonlocal read_calls
            read_calls += 1
            return orig_read_some(timeout)

        with unittest.mock.patch.object(conn, "_read_some", side_effect=_counting_read_some):
            self.assertIsNone(conn.recv_message(timeout=0))

        # 1 回の _read_some で先頭 2 バイトを読んだ後、has_tls_pending() == False のため即座に返却される
        self.assertEqual(read_calls, 1)
        self.assertTrue(conn.has_buffered_data())
        self.assertFalse(conn.has_tls_pending())

        # 残りのバイトを送信すると正常にフレームを復元できること
        self.client_sock.sendall(full_frame[2:])
        self.assertEqual(conn.recv_message(timeout=1.0), (ws_server.OPCODE_TEXT, "hello"))
        self.assertFalse(conn.has_buffered_data())


if __name__ == "__main__":
    unittest.main()
