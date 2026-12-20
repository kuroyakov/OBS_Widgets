"""
Python 標準ライブラリのみによる最小 RFC 6455 サーバー側 WebSocket 実装 (server/ws_server.py, Issue #197)

機能:
- HTTP/1.1 WebSocket Upgrade ハンドシェイク検証 (Upgrade / Connection / Sec-WebSocket-Version: 13 / Sec-WebSocket-Key)
- RFC 6455 フレーミング送受信:
  - クライアント → サーバーの MASK ビット強制 (未マスク時は Close 1002 で即時切断)
  - サーバー → クライアントの非マスク送信
  - 単一フレーム・分割フレーム再構成 (FIN=0 + 継続フレーム) とコントロールフレーム割り込み対応
  - 受信フレーム / メッセージサイズ上限 (既定 64 KiB、ヘッダ解析時点で超過を検知し Close 1009 で切断)
  - Ping (0x9) への自動 Pong (0xA) 応答、Pong 受信時刻・回数の記録、Close (0x8) の対称終了
  - TLS (ssl.SSLSocket) の pending() 確認による select 読み残しデッドロック防止
  - SimpleHTTPRequestHandler.rfile (BufferedReader) 内の先行到着バイト吸い出し

他ウィジェット（PNGTuber / ChatCanvas 等）の将来の WS 化にもそのまま再利用できる汎用設計。
"""

import base64
import hashlib
import json
import select
import socket
import ssl
import struct
import threading
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

DEFAULT_MAX_FRAME_BYTES = 64 * 1024
DEFAULT_MAX_MESSAGE_BYTES = 64 * 1024
MAX_CONTROL_PAYLOAD_BYTES = 125

OPCODE_CONT = 0x0
OPCODE_TEXT = 0x1
OPCODE_BINARY = 0x2
OPCODE_CLOSE = 0x8
OPCODE_PING = 0x9
OPCODE_PONG = 0xA

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL_ERROR = 1002
CLOSE_UNSUPPORTED_DATA = 1003
CLOSE_ABNORMAL = 1006
CLOSE_INVALID_PAYLOAD = 1007
CLOSE_POLICY_VIOLATION = 1008
CLOSE_MESSAGE_TOO_BIG = 1009
CLOSE_INTERNAL_ERROR = 1011
CLOSE_TRY_AGAIN_LATER = 1013
CLOSE_UNAUTHORIZED = 4001
CLOSE_FORBIDDEN = 4003


class WebSocketError(Exception):
    """WebSocket サーバー処理の基底例外。"""


class WebSocketProtocolError(WebSocketError):
    """RFC 6455 プロトコル違反（サーバーが Close フレームを送出して切断する対象）。"""

    def __init__(self, message, *, code=CLOSE_PROTOCOL_ERROR, reason=""):
        super().__init__(message)
        self.code = int(code)
        self.reason = str(reason or "")


class WebSocketMessageTooBigError(WebSocketProtocolError):
    """受信フレームまたは再構成メッセージがサイズ上限を超過した。"""

    def __init__(self, message="message too big", *, reason="message too big"):
        super().__init__(message, code=CLOSE_MESSAGE_TOO_BIG, reason=reason)


class WebSocketClosed(WebSocketError):
    """ピアによる Close 受信またはトランスポート切断。"""

    def __init__(self, code=CLOSE_NORMAL, reason=""):
        self.code = int(code) if isinstance(code, int) else CLOSE_ABNORMAL
        self.reason = str(reason or "")
        detail = f"code={self.code}" + (f": {self.reason}" if self.reason else "")
        super().__init__(f"WebSocket closed ({detail})")


def _get_header_values(headers, name):
    """HTTPMessage / dict の双方から指定ヘッダ値を全件取得する。"""
    if headers is None:
        return []
    if hasattr(headers, "get_all"):
        vals = headers.get_all(name) or []
        return [str(v) for v in vals if v is not None]
    target = name.lower()
    if isinstance(headers, dict):
        return [str(v) for k, v in headers.items() if str(k).lower() == target and v is not None]
    val = headers.get(name)
    return [str(val)] if val is not None else []


def _header_contains_token(headers, name, token):
    wanted = token.lower()
    for val in _get_header_values(headers, name):
        for part in val.split(","):
            if part.strip().lower() == wanted:
                return True
    return False


def compute_accept_key(sec_ws_key):
    """RFC 6455 Sec-WebSocket-Accept 値を計算する。"""
    cleaned = str(sec_ws_key or "").strip()
    digest = hashlib.sha1((cleaned + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def validate_handshake_headers(headers):
    """WebSocket Upgrade リクエストヘッダを検証し (ok, sec_ws_key_or_error) を返す。"""
    if not _header_contains_token(headers, "Upgrade", "websocket"):
        return False, "Missing or invalid Upgrade header"
    if not _header_contains_token(headers, "Connection", "upgrade"):
        return False, "Missing or invalid Connection header"
    versions = [v.strip() for v in _get_header_values(headers, "Sec-WebSocket-Version") if v.strip()]
    if len(versions) != 1 or versions[0] != "13":
        return False, "Unsupported Sec-WebSocket-Version (13 required)"
    keys = [v.strip() for v in _get_header_values(headers, "Sec-WebSocket-Key") if v.strip()]
    if len(keys) != 1:
        return False, "Missing or duplicate Sec-WebSocket-Key header"
    key = keys[0]
    if not key or len(key) > 128 or any(ch.isspace() or ord(ch) < 0x21 or ord(ch) > 0x7E for ch in key):
        return False, "Invalid Sec-WebSocket-Key header"
    return True, key


def build_handshake_response(sec_ws_key):
    """HTTP/1.1 101 Switching Protocols レスポンスバイト列を構築する。"""
    accept = compute_accept_key(sec_ws_key)
    return (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    ).encode("ascii")


def extract_buffered_bytes(sock, rfile, *, max_bytes=DEFAULT_MAX_MESSAGE_BYTES):
    """SimpleHTTPRequestHandler.rfile に先読み済みで残っているバイト列を非ブロッキングで取り出す。"""
    if sock is None or rfile is None:
        return b""
    read1 = getattr(rfile, "read1", None)
    if not callable(read1):
        return b""
    chunks = bytearray()
    prev_timeout = None
    timeout_changed = False
    try:
        prev_timeout = sock.gettimeout()
        sock.settimeout(0.0)
        timeout_changed = True
        while len(chunks) < max_bytes:
            want = min(16384, max_bytes - len(chunks))
            try:
                data = read1(want)
            except (BlockingIOError, TimeoutError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                break
            except OSError:
                break
            if not data:
                break
            chunks.extend(data)
    except OSError:
        pass
    finally:
        if timeout_changed:
            try:
                sock.settimeout(prev_timeout)
            except OSError:
                pass
    return bytes(chunks)


def encode_server_frame(opcode, payload=b"", *, fin=True):
    """サーバー → クライアント向けの非マスク RFC 6455 フレームを生成する。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    elif not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TypeError("payload must be bytes-like or str")
    data = bytes(payload)
    first = (0x80 if fin else 0x00) | (int(opcode) & 0x0F)
    length = len(data)
    header = bytearray([first])
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", length))
    return bytes(header) + data


def _unmask_bytes(raw_bytes, mask_key):
    if not raw_bytes:
        return b""
    m0, m1, m2, m3 = mask_key[0], mask_key[1], mask_key[2], mask_key[3]
    out = bytearray(raw_bytes)
    n = len(out)
    # 4 バイト単位スライス XOR で Python ループのオーバーヘッドを抑える
    m = (m0, m1, m2, m3)
    for i in range(n):
        out[i] ^= m[i & 3]
    return bytes(out)


def _is_valid_close_code(code):
    """RFC 6455 §7.4 に基づき受信 Close コードの妥当性を簡易判定する。"""
    if code in (1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013):
        return True
    if 3000 <= code <= 4999:
        return True
    return False


class WebSocketConnection:
    """1 本のサーバー側 WebSocket 接続を管理する送受信ラッパー。"""

    def __init__(
        self,
        sock,
        *,
        initial_buffer=b"",
        max_frame_bytes=DEFAULT_MAX_FRAME_BYTES,
        max_message_bytes=DEFAULT_MAX_MESSAGE_BYTES,
    ):
        self.sock = sock
        self.max_frame_bytes = max(128, int(max_frame_bytes))
        self.max_message_bytes = max(self.max_frame_bytes, int(max_message_bytes))
        self._buf = bytearray(initial_buffer or b"")
        self._frag_opcode = None
        self._frag_buf = bytearray()
        self._send_lock = threading.Lock()
        self._close_sent = False
        self.closed = False
        now = time.monotonic()
        self.last_rx_at = now
        self.last_pong_at = now
        self.pong_count = 0
        self.ping_count = 0

    def has_buffered_data(self):
        """内部受信バッファまたは TLS 復号済みバッファに未処理バイトがあるか。"""
        if self._buf:
            return True
        if isinstance(self.sock, ssl.SSLSocket):
            try:
                return self.sock.pending() > 0
            except OSError:
                return False
        return False

    # -- 送信 API --------------------------------------------------------------
    def send_frame(self, opcode, payload=b"", *, fin=True):
        frame = encode_server_frame(opcode, payload, fin=fin)
        with self._send_lock:
            if self.closed and opcode != OPCODE_CLOSE:
                raise WebSocketClosed(CLOSE_ABNORMAL, "socket closed")
            try:
                self.sock.sendall(frame)
            except OSError as exc:
                self.closed = True
                raise WebSocketClosed(CLOSE_ABNORMAL, f"send failed: {exc}") from exc

    def send_text(self, text):
        if not isinstance(text, str):
            raise TypeError("text must be str")
        self.send_frame(OPCODE_TEXT, text.encode("utf-8"), fin=True)

    def send_json(self, obj):
        self.send_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))

    def send_ping(self, payload=b""):
        data = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        if len(data) > MAX_CONTROL_PAYLOAD_BYTES:
            data = data[:MAX_CONTROL_PAYLOAD_BYTES]
        self.ping_count += 1
        self.send_frame(OPCODE_PING, data, fin=True)

    def send_pong(self, payload=b""):
        data = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        if len(data) > MAX_CONTROL_PAYLOAD_BYTES:
            data = data[:MAX_CONTROL_PAYLOAD_BYTES]
        self.send_frame(OPCODE_PONG, data, fin=True)

    def send_close(self, code=CLOSE_NORMAL, reason=""):
        """Close フレームを冪等に最大 1 回送信する（例外を外へ漏らさない）。"""
        reason_bytes = str(reason or "").encode("utf-8")
        # コントロールフレーム上限 125 バイト (2 バイトコード + 最大 123 バイト UTF-8 理由)
        if len(reason_bytes) > MAX_CONTROL_PAYLOAD_BYTES - 2:
            reason_bytes = reason_bytes[: MAX_CONTROL_PAYLOAD_BYTES - 2].decode("utf-8", "ignore").encode("utf-8")
        payload = struct.pack(">H", int(code)) + reason_bytes
        frame = encode_server_frame(OPCODE_CLOSE, payload, fin=True)
        with self._send_lock:
            if self._close_sent:
                return False
            self._close_sent = True
            self.closed = True
            try:
                self.sock.sendall(frame)
                return True
            except OSError:
                return False

    # -- 受信・フレーム解析 ----------------------------------------------------
    def _fail_protocol(self, code, message, reason=""):
        self.send_close(code, reason or message)
        if code == CLOSE_MESSAGE_TOO_BIG:
            raise WebSocketMessageTooBigError(message, reason=reason or "message too big")
        raise WebSocketProtocolError(message, code=code, reason=reason or message)

    def _try_pop_frame(self):
        """バッファから 1 フレームを取り出す。不足時は None、違反時は Close 送出＋例外。"""
        buf = self._buf
        buf_len = len(buf)
        if buf_len < 2:
            return None

        first = buf[0]
        second = buf[1]
        fin = bool(first & 0x80)
        rsv = first & 0x70
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F

        # RSV ビット非 0 は未ネゴシエーション拡張として拒否
        if rsv != 0:
            self._fail_protocol(CLOSE_PROTOCOL_ERROR, "non-zero RSV bits", reason="protocol error")

        # クライアント → サーバーは MASK ビット必須 (RFC 6455 §5.1)
        if not masked:
            self._fail_protocol(CLOSE_PROTOCOL_ERROR, "client frame must be masked", reason="unmasked frame")

        is_control = opcode >= 0x8
        if is_control:
            if opcode not in (OPCODE_CLOSE, OPCODE_PING, OPCODE_PONG):
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, f"unknown control opcode 0x{opcode:x}", reason="protocol error")
            if not fin:
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, "fragmented control frame", reason="protocol error")
            if length > MAX_CONTROL_PAYLOAD_BYTES:
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, "control frame payload > 125", reason="protocol error")
        else:
            if opcode not in (OPCODE_CONT, OPCODE_TEXT, OPCODE_BINARY):
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, f"unknown data opcode 0x{opcode:x}", reason="protocol error")

        offset = 2
        if length == 126:
            if buf_len < offset + 2:
                return None
            length = struct.unpack_from(">H", buf, offset)[0]
            offset += 2
        elif length == 127:
            if buf_len < offset + 8:
                return None
            length = struct.unpack_from(">Q", buf, offset)[0]
            offset += 8
            if length & (1 << 63):
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, "invalid 64-bit length", reason="protocol error")

        # ペイロード受信前にサイズ上限を検査してメモリ DoS を防ぐ
        if not is_control:
            if length > self.max_frame_bytes:
                self._fail_protocol(CLOSE_MESSAGE_TOO_BIG, f"frame exceeds {self.max_frame_bytes} bytes")
            projected_total = (len(self._frag_buf) + length) if self._frag_opcode is not None else length
            if projected_total > self.max_message_bytes:
                self._fail_protocol(CLOSE_MESSAGE_TOO_BIG, f"message exceeds {self.max_message_bytes} bytes")

        # マスク鍵 4 バイト + ペイロードの到着確認
        total_needed = offset + 4 + length
        if buf_len < total_needed:
            return None

        mask_key = bytes(buf[offset : offset + 4])
        payload_start = offset + 4
        raw_payload = bytes(buf[payload_start:total_needed])
        del buf[:total_needed]

        payload = _unmask_bytes(raw_payload, mask_key)
        self.last_rx_at = time.monotonic()
        return fin, opcode, payload

    def _drain_buffered_message(self):
        """バッファ内のフレームを処理し、完全なデータメッセージがあれば (opcode, data) を返す。"""
        while True:
            frame = self._try_pop_frame()
            if frame is None:
                return None
            fin, opcode, payload = frame

            if opcode == OPCODE_PING:
                self.send_pong(payload)
                continue

            if opcode == OPCODE_PONG:
                self.last_pong_at = time.monotonic()
                self.pong_count += 1
                continue

            if opcode == OPCODE_CLOSE:
                if len(payload) == 1:
                    self._fail_protocol(CLOSE_PROTOCOL_ERROR, "invalid close payload length 1")
                close_code = CLOSE_NORMAL
                reason = ""
                if len(payload) >= 2:
                    close_code = struct.unpack_from(">H", payload, 0)[0]
                    if not _is_valid_close_code(close_code):
                        self._fail_protocol(CLOSE_PROTOCOL_ERROR, f"invalid close code {close_code}")
                    try:
                        reason = payload[2:].decode("utf-8")
                    except UnicodeDecodeError:
                        self._fail_protocol(CLOSE_INVALID_PAYLOAD, "invalid utf-8 in close reason")
                self.send_close(close_code if _is_valid_close_code(close_code) else CLOSE_NORMAL, "")
                raise WebSocketClosed(close_code, reason)

            if opcode == OPCODE_CONT:
                if self._frag_opcode is None:
                    self._fail_protocol(CLOSE_PROTOCOL_ERROR, "unexpected continuation frame")
                if len(self._frag_buf) + len(payload) > self.max_message_bytes:
                    self._fail_protocol(CLOSE_MESSAGE_TOO_BIG, f"message exceeds {self.max_message_bytes} bytes")
                self._frag_buf.extend(payload)
                if fin:
                    msg_opcode = self._frag_opcode
                    raw_msg = bytes(self._frag_buf)
                    self._frag_opcode = None
                    self._frag_buf.clear()
                    if msg_opcode == OPCODE_TEXT:
                        try:
                            return OPCODE_TEXT, raw_msg.decode("utf-8")
                        except UnicodeDecodeError:
                            self._fail_protocol(CLOSE_INVALID_PAYLOAD, "invalid utf-8 text payload")
                    return OPCODE_BINARY, raw_msg
                continue

            # OPCODE_TEXT or OPCODE_BINARY
            if self._frag_opcode is not None:
                self._fail_protocol(CLOSE_PROTOCOL_ERROR, "interleaved data frame during fragmentation")
            if not fin:
                self._frag_opcode = opcode
                self._frag_buf.clear()
                self._frag_buf.extend(payload)
                continue
            if opcode == OPCODE_TEXT:
                try:
                    return OPCODE_TEXT, payload.decode("utf-8")
                except UnicodeDecodeError:
                    self._fail_protocol(CLOSE_INVALID_PAYLOAD, "invalid utf-8 text payload")
            return OPCODE_BINARY, payload

    def _read_some(self, timeout):
        """ソケットから最大 1 チャンク読み取る。タイムアウト時は False、読み取り成功は True、EOF は例外。"""
        # TLS 復号バッファに読み残しがある場合は select を待たず即時 recv する (R1)
        tls_pending = False
        if isinstance(self.sock, ssl.SSLSocket):
            try:
                tls_pending = self.sock.pending() > 0
            except OSError:
                tls_pending = False

        if not tls_pending:
            wait_sec = None if timeout is None else max(0.0, float(timeout))
            try:
                readable, _, _ = select.select([self.sock], [], [], wait_sec)
            except (OSError, ValueError) as exc:
                self.closed = True
                raise WebSocketClosed(CLOSE_ABNORMAL, f"select error: {exc}") from exc
            if not readable:
                return False

        # select で可読確認済みでも TLS レコード不完全時にブロックしないよう短期タイムアウト保護
        try:
            chunk = self.sock.recv(16384)
        except (BlockingIOError, socket.timeout, TimeoutError, ssl.SSLWantReadError):
            return False
        except OSError as exc:
            self.closed = True
            raise WebSocketClosed(CLOSE_ABNORMAL, f"recv error: {exc}") from exc
        if not chunk:
            self.closed = True
            raise WebSocketClosed(CLOSE_ABNORMAL, "connection closed")
        self._buf.extend(chunk)
        return True

    def recv_message(self, timeout=None):
        """最大 timeout 秒待ち、1 件の完全なデータメッセージ (opcode, data) を返す。タイムアウト時は None。

        Ping / Pong / Close 等のコントロールフレームは内部処理される。
        timeout=0 を指定すると非ブロッキングでバッファ内および現在可読なフレームを処理する。
        """
        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        while True:
            msg = self._drain_buffered_message()
            if msg is not None:
                return msg
            if deadline is None:
                remaining = None
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0 and timeout != 0:
                    return None
                remaining = max(0.0, remaining)
            got_data = self._read_some(remaining)
            if not got_data:
                return None
            # timeout=0 でも 1 回読んだ後はまずバッファをすべて消化してから終了判定する
            if timeout == 0:
                msg = self._drain_buffered_message()
                if msg is not None:
                    return msg
                if not self.has_buffered_data():
                    return None

    def recv_json(self, timeout=None):
        """最大 timeout 秒待ち、1 件の JSON テキストメッセージをデコードして返す。タイムアウト時は None。"""
        msg = self.recv_message(timeout=timeout)
        if msg is None:
            return None
        opcode, data = msg
        if opcode != OPCODE_TEXT:
            raise WebSocketProtocolError("expected text frame", code=CLOSE_UNSUPPORTED_DATA, reason="text required")
        try:
            return json.loads(data)
        except (ValueError, TypeError) as exc:
            raise WebSocketProtocolError("invalid JSON payload", code=CLOSE_INVALID_PAYLOAD, reason="invalid json") from exc
