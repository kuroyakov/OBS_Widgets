#!/usr/bin/env python3
"""
Issue #192 Phase 1: サーバー側 OBS WebSocket Hub 基盤と HTTP/SSE API 結合テスト

カバー範囲:
- 偽 OBS WebSocket v5 サーバーを用いた結合テスト
  - Hello/Identify 認証成功・認証失敗 (close code 4009)・パスワード変更後の即時再接続復帰
  - ST-1: 初期接続失敗 (not_running / auth_failed) → OBS 起動・設定修正での正常復帰 (last_error クリア)
  - ST-2: twitch_config.json 破損 (config_corrupt) → 接続停止 → 修復 → 再接続復帰
  - ST-3: 接続・再接続時の I/O 前 epoch 採番・世代進行・切断時の保留リクエスト即時解除
  - 単一リーダースレッドによる op=5 (Event) と op=7 (RequestResponse) の並行振り分け
  - T2: 初期同期の一部失敗 (207 NotReady) で既存スナップショットを潰さず partial 保持
  - T6: 統一エラー分類 (207 一時 vs 600 恒久 / 4009 / 4007 / timeout / not_running)
  - InputVolumeMeters 購読除外・受信破棄、GetSourceScreenshot の Hub 汎用バス拒否
  - 秘密情報 (obs_password) がスナップショット・エラー・診断ログ・stderr へ出力されないこと
  - import 時にバックグラウンドスレッドが起動しないこと (T7)
- server/handler.py HTTP/SSE API テスト
  - GET /api/obs/hub/state, GET /api/obs/hub/stream, POST /api/obs/hub/reconnect の認可境界
    (localhost / 有効トークン許可、LAN 未認証 / 不正トークン / Origin: null / 越境 Origin / 多値 Origin 403・副作用なし)
  - SSE 初期 snapshot 配信、シーン切替・CustomEvent (UPDATE_TICKER)・配信状態・シーン一覧配信、
    ?events=... フィルタ、遅いクライアントの resync_required + snapshot、同時接続上限 503
  - POST /api/twitch/save-config での obs_ws_port / obs_password 保存時 Hub 再接続通知 (400/409 時は非発火)
  - obs_hub_enabled の GET /api/config 既定値 True（Issue #204）・明示 True/False 保持・非 bool 拒否／破損時 False 正規化 (T3)
  - POST /api/obs/hub/command ホワイトリスト 9 コマンド許可・未許可 403・不正入力 400・非 JSON 415・未認証/Origin 403（副作用なし）・config_corrupt 503・timeout 504・OBS 207/600 分類
  - 初回 partial 同期の欠損項目軽量リトライ（同一 epoch・T1/T2 維持）
"""

import base64
import hashlib
import http.client
import importlib.util
import io
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import obs_hub  # noqa: E402
from server import ws_server  # noqa: E402
from server.obs_ws import (  # noqa: E402
    EVENT_SUBSCRIPTION_INPUT_VOLUME_METERS,
    ObsWebSocketClient,
    ObsWsError,
    _obs_auth_response,
)

_SERVER_PY_PATH = os.path.join(REPO_ROOT, "server.py")
_SERVER_PY_SPEC = importlib.util.spec_from_file_location("obs_widgets_server_hub_test", _SERVER_PY_PATH)
_SERVER_ENTRY = importlib.util.module_from_spec(_SERVER_PY_SPEC)
assert _SERVER_PY_SPEC is not None and _SERVER_PY_SPEC.loader is not None
_SERVER_PY_SPEC.loader.exec_module(_SERVER_ENTRY)


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    return predicate()


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
    try:
        conn.putrequest(method, path)
        hdrs = headers or []
        if isinstance(hdrs, dict):
            items = list(hdrs.items())
        else:
            items = list(hdrs)
        has_ct = any(k.lower() == "content-type" for k, _ in items)
        has_cl = any(k.lower() == "content-length" for k, _ in items)
        for k, v in items:
            conn.putheader(k, v)
        if raw_body is not None:
            if not has_ct:
                conn.putheader("Content-Type", "application/json")
            if not has_cl:
                conn.putheader("Content-Length", str(len(raw_body)))
        elif method == "POST" and not has_cl:
            conn.putheader("Content-Length", "0")
        conn.endheaders(raw_body or b"")
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        resp.close()
        return resp.status, resp_headers, data
    finally:
        conn.close()


class FakeObsWsServer:
    """テスト用の最小 obs-websocket v5 偽サーバー（認証・イベント配信・遅延/エラー応答対応）。"""

    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(
        self,
        *,
        host="127.0.0.1",
        port=0,
        password="",
        current_scene="Starting",
        scenes=None,
        stream_active=False,
        obs_version="30.2.0",
        ws_version="5.5.0",
    ):
        self.host = host
        self.port = int(port)
        self.password = password or ""
        self.salt = "test-salt-1234"
        self.challenge = "test-challenge-5678"
        self.current_scene = current_scene
        self.scenes = list(scenes) if scenes is not None else ["Starting", "Live Main", "Ending"]
        self.stream_active = bool(stream_active)
        self.obs_version = obs_version
        self.ws_version = ws_version

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._sock = None
        self._thread = None
        self._conns = []
        self._authed_conns = []
        self.identified_event = threading.Event()
        self.identify_payloads = []
        self.received_requests = []
        self.received_batches = []
        self.request_handler = None  # optional callable(req_type, req_data, conn, server) -> (ok, code, resp_data)
        self.connect_count = 0

    def start(self):
        self._stop.clear()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self.port = self._sock.getsockname()[1]
        self._sock.listen(16)
        self._sock.settimeout(0.1)
        self._thread = threading.Thread(target=self._accept_loop, name="fake-obs-ws", daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._lock:
            conns = list(self._conns)
            self._conns.clear()
            self._authed_conns.clear()
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def close_all_clients(self, close_code=None, reason=""):
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                if close_code is not None:
                    payload = struct.pack(">H", close_code) + reason.encode("utf-8")
                    self._send_frame(c, 0x8, payload)
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def emit_event(self, event_type, event_data, *, event_intent=1):
        msg = {
            "op": 5,
            "d": {
                "eventType": event_type,
                "eventIntent": event_intent,
                "eventData": event_data,
            },
        }
        with self._lock:
            targets = list(self._authed_conns)
        for c in targets:
            try:
                self._send_json(c, msg)
            except OSError:
                pass

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self.connect_count += 1
                self._conns.append(conn)
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            t.start()

    def _handle_conn(self, conn):
        try:
            conn.settimeout(0.5)
            req = b""
            while b"\r\n\r\n" not in req:
                if self._stop.is_set():
                    return
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    return
                req += chunk
            headers_text = req.split(b"\r\n\r\n", 1)[0].decode("utf-8", errors="replace")
            ws_key = ""
            for line in headers_text.splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    ws_key = line.split(":", 1)[1].strip()
                    break
            if not ws_key:
                return
            accept = base64.b64encode(
                hashlib.sha1((ws_key + self.GUID).encode("ascii")).digest()
            ).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
            conn.sendall(resp)

            hello_d = {
                "obsWebSocketVersion": self.ws_version,
                "rpcVersion": 1,
            }
            if self.password:
                hello_d["authentication"] = {
                    "challenge": self.challenge,
                    "salt": self.salt,
                }
            self._send_json(conn, {"op": 0, "d": hello_d})

            authed = False
            while not self._stop.is_set():
                frame = self._recv_frame(conn)
                if frame is None:
                    break
                if frame == "timeout":
                    continue
                opcode, payload = frame
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    self._send_frame(conn, 0xA, payload)
                    continue
                if opcode != 0x1:
                    continue
                msg = json.loads(payload.decode("utf-8"))
                op = msg.get("op")
                d = msg.get("d") or {}
                if op == 1:
                    with self._lock:
                        self.identify_payloads.append(dict(d))
                    if self.password:
                        expected = _obs_auth_response(self.password, self.salt, self.challenge)
                        if d.get("authentication") != expected:
                            close_payload = struct.pack(">H", 4009) + b"Authentication failed."
                            self._send_frame(conn, 0x8, close_payload)
                            return
                    authed = True
                    with self._lock:
                        self._authed_conns.append(conn)
                    self._send_json(conn, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
                    self.identified_event.set()
                elif op == 8 and authed:
                    req_id = d.get("requestId", "")
                    halt_on_failure = bool(d.get("haltOnFailure", False))
                    execution_type = d.get("executionType", 0)
                    reqs = d.get("requests") or []
                    with self._lock:
                        self.received_batches.append({
                            "requestId": req_id,
                            "haltOnFailure": halt_on_failure,
                            "executionType": execution_type,
                            "requests": [dict(r) for r in reqs if isinstance(r, dict)],
                        })
                    results = []
                    for r in reqs:
                        if not isinstance(r, dict):
                            continue
                        sub_type = r.get("requestType", "")
                        sub_id = r.get("requestId", "")
                        sub_data = r.get("requestData") or {}
                        with self._lock:
                            self.received_requests.append((sub_type, dict(sub_data)))
                        ok, code, resp_data = True, 100, self._default_response(sub_type)
                        if callable(self.request_handler):
                            handled = self.request_handler(sub_type, sub_data, conn, self)
                            if handled is not None:
                                ok, code, resp_data = handled
                        results.append({
                            "requestType": sub_type,
                            "requestId": sub_id,
                            "requestStatus": {"result": bool(ok), "code": int(code)},
                            "responseData": resp_data or {},
                        })
                        if halt_on_failure and not ok:
                            break
                    self._send_json(conn, {
                        "op": 9,
                        "d": {
                            "requestId": req_id,
                            "results": results,
                        },
                    })
                elif op == 6 and authed:
                    req_type = d.get("requestType", "")
                    req_id = d.get("requestId", "")
                    req_data = d.get("requestData") or {}
                    with self._lock:
                        self.received_requests.append((req_type, dict(req_data)))
                    if callable(self.request_handler):
                        handled = self.request_handler(req_type, req_data, conn, self)
                        if handled is not None:
                            ok, code, resp_data = handled
                            self._send_json(conn, {
                                "op": 7,
                                "d": {
                                    "requestType": req_type,
                                    "requestId": req_id,
                                    "requestStatus": {"result": bool(ok), "code": int(code)},
                                    "responseData": resp_data or {},
                                },
                            })
                            continue
                    self._send_json(conn, {
                        "op": 7,
                        "d": {
                            "requestType": req_type,
                            "requestId": req_id,
                            "requestStatus": {"result": True, "code": 100},
                            "responseData": self._default_response(req_type),
                        },
                    })
        except Exception:
            pass
        finally:
            with self._lock:
                if conn in self._authed_conns:
                    self._authed_conns.remove(conn)
                if conn in self._conns:
                    self._conns.remove(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _default_response(self, req_type):
        if req_type == "GetVersion":
            return {
                "obsVersion": self.obs_version,
                "obsWebSocketVersion": self.ws_version,
                "rpcVersion": 1,
            }
        if req_type == "GetCurrentProgramScene":
            return {"currentProgramSceneName": self.current_scene}
        if req_type == "GetSceneList":
            return {
                "currentProgramSceneName": self.current_scene,
                "scenes": [{"sceneName": s} for s in self.scenes],
            }
        if req_type == "GetStreamStatus":
            return {
                "outputActive": self.stream_active,
                "outputReconnecting": False,
                "outputDuration": 12345 if self.stream_active else 0,
            }
        return {}

    @staticmethod
    def _send_frame(conn, opcode, payload):
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(127)
            header.extend(struct.pack(">Q", length))
        conn.sendall(bytes(header) + payload)

    def _send_json(self, conn, obj):
        self._send_frame(conn, 0x1, json.dumps(obj).encode("utf-8"))

    def _recv_exact(self, conn, n):
        buf = bytearray()
        while len(buf) < n:
            if self._stop.is_set():
                return None
            try:
                chunk = conn.recv(n - len(buf))
            except socket.timeout:
                if not buf:
                    return "timeout"
                continue
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _recv_frame(self, conn):
        head = self._recv_exact(conn, 2)
        if head in (None, "timeout"):
            return head
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            ext = self._recv_exact(conn, 2)
            if not isinstance(ext, bytes):
                return None
            length = struct.unpack(">H", ext)[0]
        elif length == 127:
            ext = self._recv_exact(conn, 8)
            if not isinstance(ext, bytes):
                return None
            length = struct.unpack(">Q", ext)[0]
        mask = None
        if masked:
            mask = self._recv_exact(conn, 4)
            if not isinstance(mask, bytes):
                return None
        payload = self._recv_exact(conn, length) if length else b""
        if not isinstance(payload, bytes):
            return None
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload


def _read_sse_events(conn, resp, *, count, timeout=5.0):
    """HTTP レスポンスストリームから指定件数の SSE イベント (event, data_dict) を読み取る。"""
    sock = conn.sock
    if sock is None and getattr(resp, "fp", None) is not None:
        raw = getattr(resp.fp, "raw", None)
        sock = getattr(raw, "_sock", None)
    if sock is not None:
        sock.settimeout(timeout)
    events = []
    cur_event = None
    cur_data = []
    buf = b""
    deadline = time.monotonic() + timeout
    while len(events) < count and time.monotonic() < deadline:
        chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(1)
        if not chunk:
            break
        buf += chunk
        while b"\n\n" in buf:
            raw_block, buf = buf.split(b"\n\n", 1)
            text_block = raw_block.decode("utf-8", errors="replace")
            cur_event = None
            cur_data = []
            for line in text_block.splitlines():
                if not line or line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    cur_event = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    cur_data.append(line.split(":", 1)[1].strip())
            if cur_event is not None and cur_data:
                events.append((cur_event, json.loads("\n".join(cur_data))))
                if len(events) >= count:
                    break
    return events


class TestObsHubUnitAndErrorClassification(unittest.TestCase):
    def test_import_does_not_start_background_thread(self):
        # T7: import だけで obs-hub-worker スレッドが起動しないこと
        hub_threads = [t for t in threading.enumerate() if t.name == "obs-hub-worker"]
        self.assertEqual(hub_threads, [])

    def test_error_classification_and_secret_exclusion(self):
        secret = "super-secret-pw-9999"
        # 207 NotReady -> obs_transient (retryable=True)
        e207 = obs_hub.classify_obs_error(obs_code=207, is_request=True)
        self.assertEqual(e207["category"], "obs_transient")
        self.assertTrue(e207["retryable"])
        self.assertEqual(e207["obs_code"], 207)

        # 600 ResourceNotFound -> obs_permanent (retryable=False)
        e600 = obs_hub.classify_obs_error(obs_code=600, is_request=True)
        self.assertEqual(e600["category"], "obs_permanent")
        self.assertFalse(e600["retryable"])
        self.assertEqual(e600["obs_code"], 600)

        # 4009 auth failed -> auth_failed (retryable=False) + secret not leaked
        e_auth = obs_hub.classify_obs_error(
            ObsWsError(f"closed code=4009 authentication failed {secret}", code=4009, close_code=4009)
        )
        self.assertEqual(e_auth["category"], "auth_failed")
        self.assertFalse(e_auth["retryable"])
        self.assertEqual(e_auth["close_code"], 4009)
        self.assertNotIn(secret, json.dumps(e_auth, ensure_ascii=False))

        # 4007/4008 protocol error
        e_proto = obs_hub.classify_obs_error(ObsWsError("closed (code=4008)", code=4008, close_code=4008))
        self.assertEqual(e_proto["category"], "protocol_error")
        self.assertFalse(e_proto["retryable"])

        # timeout
        e_to = obs_hub.classify_obs_error(TimeoutError(f"timed out {secret}"))
        self.assertEqual(e_to["category"], "timeout")
        self.assertTrue(e_to["retryable"])
        self.assertNotIn(secret, json.dumps(e_to, ensure_ascii=False))

        # not_running
        e_refused = obs_hub.classify_obs_error(ConnectionRefusedError("Connection refused"))
        self.assertEqual(e_refused["category"], "not_running")
        self.assertTrue(e_refused["retryable"])


class TestObsHubFakeServerIntegration(unittest.TestCase):
    def setUp(self):
        self.fake_obs = None
        self.hub = None
        self.log_buf = io.StringIO()

    def tearDown(self):
        if self.hub is not None:
            self.hub.stop()
        if self.fake_obs is not None:
            self.fake_obs.stop()

    def _make_hub(self, cfg_box, status_box=None, **kwargs):
        if status_box is None:
            status_box = {"status": "ok"}
        return obs_hub.ObsHub(
            config_loader=lambda: dict(cfg_box),
            config_status_getter=lambda: dict(status_box),
            password_fallback_loader=lambda: "",
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            backoff_base=0.04,
            backoff_max=0.12,
            auth_backoff_base=5.0,
            auth_backoff_max=10.0,
            corrupt_recheck_sec=0.05,
            backoff_jitter=0.0,
            log_stream=self.log_buf,
            **kwargs,
        )

    def test_st1_initial_not_running_then_obs_starts_recovers_cleanly(self):
        free_port = _find_free_port()
        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": free_port, "obs_password": ""}
        self.hub = self._make_hub(cfg)
        self.hub.start()

        # ST-1: OBS 未起動 -> reconnecting + not_running
        ok_fail = _wait_until(
            lambda: self.hub.get_snapshot()["state"] == "reconnecting"
            and (self.hub.get_snapshot().get("last_error") or {}).get("category") == "not_running"
        )
        self.assertTrue(ok_fail, f"expected not_running state, got {self.hub.get_snapshot()}")
        fail_epoch = self.hub.get_snapshot()["epoch"]

        # OBS 起動 -> 自動復帰し last_error=None / hub_ready=True / snapshot 同期
        self.fake_obs = FakeObsWsServer(
            port=free_port,
            current_scene="Live Main",
            scenes=["Starting", "Live Main", "Ending"],
            stream_active=True,
        )
        self.fake_obs.start()

        ok_conn = _wait_until(lambda: self.hub.get_snapshot()["state"] == "connected")
        self.assertTrue(ok_conn, f"expected connected state, got {self.hub.get_snapshot()}")
        snap = self.hub.get_snapshot()
        self.assertTrue(snap["hub_ready"])
        self.assertIsNone(snap["last_error"])
        self.assertEqual(snap["sync_status"], "synced")
        self.assertEqual(snap["current_program_scene"], "Live Main")
        self.assertEqual(snap["scenes"], ["Starting", "Live Main", "Ending"])
        self.assertTrue(snap["stream"]["active"])
        self.assertEqual(snap["stream"]["state"], "OBS_WEBSOCKET_OUTPUT_STARTED")
        self.assertEqual(snap["obs"]["obs_version"], "30.2.0")
        self.assertEqual(snap["obs"]["obs_ws_version"], "5.5.0")
        self.assertGreater(snap["epoch"], fail_epoch)

    def test_auth_failed_then_password_update_wakes_immediately_and_hides_secret(self):
        secret_pw = "CorrectObsSecretPW_12345"
        wrong_pw = "WrongObsSecretPW_99999"
        self.fake_obs = FakeObsWsServer(password=secret_pw, current_scene="Starting")
        port = self.fake_obs.start()

        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": wrong_pw}
        self.hub = self._make_hub(cfg)
        self.hub.start()

        ok_auth_fail = _wait_until(
            lambda: self.hub.get_snapshot()["state"] == "auth_failed"
            and (self.hub.get_snapshot().get("last_error") or {}).get("category") == "auth_failed"
        )
        self.assertTrue(ok_auth_fail, f"expected auth_failed, got {self.hub.get_snapshot()}")
        auth_fail_epoch = self.hub.get_snapshot()["epoch"]

        # 長期認証バックオフ (5.0s) 中でも設定変更通知で即座に再接続・復帰する
        cfg["obs_password"] = secret_pw
        t0 = time.monotonic()
        self.hub.notify_config_changed()
        ok_connected = _wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=2.0)
        elapsed = time.monotonic() - t0
        self.assertTrue(ok_connected, f"expected connected after password fix, got {self.hub.get_snapshot()}")
        self.assertLess(elapsed, 2.0, "config change should wake auth backoff immediately")

        snap = self.hub.get_snapshot()
        self.assertIsNone(snap["last_error"])
        self.assertGreater(snap["epoch"], auth_fail_epoch)

        # 秘密情報がスナップショット・診断ログ・stderr 出力へ一切漏れないこと
        dumped = json.dumps(snap, ensure_ascii=False) + json.dumps(self.hub.get_diagnostics(), ensure_ascii=False) + self.log_buf.getvalue()
        self.assertNotIn(secret_pw, dumped)
        self.assertNotIn(wrong_pw, dumped)

    def test_st2_config_corrupt_stops_attempts_then_repair_recovers(self):
        self.fake_obs = FakeObsWsServer(current_scene="Live Chat")
        port = self.fake_obs.start()

        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""}
        status = {"status": "corrupt"}
        self.hub = self._make_hub(cfg, status_box=status)
        self.hub.start()

        ok_corrupt = _wait_until(lambda: self.hub.get_snapshot()["state"] == "config_corrupt")
        self.assertTrue(ok_corrupt)
        time.sleep(0.15)
        # corrupt 中は OBS へ一度も接続試行しないこと
        self.assertEqual(self.fake_obs.connect_count, 0)
        corrupt_snap = self.hub.get_snapshot()
        self.assertEqual((corrupt_snap.get("last_error") or {}).get("category"), "config_corrupt")

        # 修復 → 復帰 (ST-2)
        status["status"] = "ok"
        self.hub.notify_config_changed()
        ok_recovered = _wait_until(lambda: self.hub.get_snapshot()["state"] == "connected")
        self.assertTrue(ok_recovered, f"expected connected after repair, got {self.hub.get_snapshot()}")
        snap = self.hub.get_snapshot()
        self.assertTrue(snap["hub_ready"])
        self.assertIsNone(snap["last_error"])
        self.assertEqual(snap["current_program_scene"], "Live Chat")
        self.assertGreater(snap["epoch"], corrupt_snap["epoch"])

    def test_single_reader_demux_op5_events_and_op7_responses_plus_exclusions(self):
        self.fake_obs = FakeObsWsServer(current_scene="Starting")

        # GetInputList の処理中に op=5 イベントを割り込ませ、op=5/op=7 競合なし・取りこぼしなしを検証
        def custom_handler(req_type, req_data, conn, srv):
            if req_type == "CustomSlowRequest":
                srv.emit_event("CurrentProgramSceneChanged", {"sceneName": "Live Main"})
                srv.emit_event("CustomEvent", {"type": "UPDATE_TICKER", "text": "Hubからの通知", "speed": 95})
                # InputVolumeMeters は購読マスク外だが、仮に届いても Hub 汎用バスへ流さない
                srv.emit_event("InputVolumeMeters", {"inputs": [{"inputName": "Mic", "inputLevelsMul": [[0.5]]}]})
                time.sleep(0.05)
                return True, 100, {"echo": req_data.get("ping")}
            if req_type == "TransientNotReady":
                return False, 207, {}
            if req_type == "PermanentMissing":
                return False, 600, {}
            return None

        self.fake_obs.request_handler = custom_handler
        port = self.fake_obs.start()
        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""}
        self.hub = self._make_hub(cfg)

        received_events = []
        self.hub.subscribe(lambda name, payload: received_events.append((name, payload)))
        self.hub.start()

        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        # Identify の eventSubscriptions に InputVolumeMeters (1<<16) が含まれないこと
        self.assertGreaterEqual(len(self.fake_obs.identify_payloads), 1)
        subs_mask = self.fake_obs.identify_payloads[0].get("eventSubscriptions", 0)
        self.assertEqual(subs_mask & EVENT_SUBSCRIPTION_INPUT_VOLUME_METERS, 0)

        # GetSourceScreenshot は Hub 汎用バスで拒否され、OBS へ一切送信されないこと
        with self.assertRaises(obs_hub.ObsHubCommandError) as ctx_ss:
            self.hub.send_request("GetSourceScreenshot", {"sourceName": "Game"})
        self.assertEqual(ctx_ss.exception.category, "forbidden_command")
        self.assertFalse(ctx_ss.exception.retryable)
        self.assertFalse(any(rt == "GetSourceScreenshot" for rt, _ in self.fake_obs.received_requests))

        # op=5 割り込み中も op=7 応答と op=5 イベント双方が正常完了すること
        resp = self.hub.send_request("CustomSlowRequest", {"ping": "ok"})
        self.assertEqual(resp, {"echo": "ok"})

        self.assertTrue(_wait_until(lambda: any(n == "custom_event" for n, _ in received_events)))
        self.assertEqual(self.hub.get_snapshot()["current_program_scene"], "Live Main")
        # InputVolumeMeters は一切配信されていないこと
        for ev_name, ev_payload in received_events:
            self.assertNotEqual(ev_name, "InputVolumeMeters")
            if ev_name == "obs_event":
                self.assertNotEqual(ev_payload.get("event_type"), "InputVolumeMeters")

        # T6: 207 (一時) vs 600 (恒久) の分離
        with self.assertRaises(obs_hub.ObsHubCommandError) as ctx_207:
            self.hub.send_request("TransientNotReady")
        self.assertEqual(ctx_207.exception.category, "obs_transient")
        self.assertTrue(ctx_207.exception.retryable)
        self.assertEqual(ctx_207.exception.obs_code, 207)

        with self.assertRaises(obs_hub.ObsHubCommandError) as ctx_600:
            self.hub.send_request("PermanentMissing")
        self.assertEqual(ctx_600.exception.category, "obs_permanent")
        self.assertFalse(ctx_600.exception.retryable)
        self.assertEqual(ctx_600.exception.obs_code, 600)

    def test_partial_initial_sync_preserves_existing_snapshot_and_obs_restart_advances_epoch(self):
        self.fake_obs = FakeObsWsServer(
            current_scene="Live Main",
            scenes=["Starting", "Live Main"],
            stream_active=True,
        )
        port = self.fake_obs.start()
        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""}
        self.hub = self._make_hub(cfg)
        self.hub.start()

        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))
        epoch1 = self.hub.get_snapshot()["epoch"]
        self.assertEqual(self.hub.get_snapshot()["scenes"], ["Starting", "Live Main"])

        # OBS 停止 → 再起動時に GetSceneList が一時 207 を返しても既存シーン一覧を空で潰さない (T2)
        self.fake_obs.stop()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "reconnecting"))

        self.fake_obs = FakeObsWsServer(port=port, current_scene="Ending", stream_active=False)
        self.fake_obs.request_handler = lambda rt, rd, c, s: (False, 207, {}) if rt == "GetSceneList" else None
        self.fake_obs.start()

        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))
        snap2 = self.hub.get_snapshot()
        self.assertGreater(snap2["epoch"], epoch1)
        self.assertEqual(snap2["sync_status"], "partial")
        self.assertEqual(snap2["current_program_scene"], "Ending")
        # T2: 失敗した GetSceneList で既存の scenes が空に潰されていないこと
        self.assertEqual(snap2["scenes"], ["Starting", "Live Main"])

    def test_inflight_request_fails_immediately_on_disconnect_without_hanging(self):
        self.fake_obs = FakeObsWsServer(current_scene="Starting")
        started_req = threading.Event()
        block_req = threading.Event()

        def blocking_handler(req_type, req_data, conn, srv):
            if req_type == "HangForever":
                started_req.set()
                block_req.wait(timeout=5.0)
                return True, 100, {}
            return None

        self.fake_obs.request_handler = blocking_handler
        port = self.fake_obs.start()
        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""}
        self.hub = self._make_hub(cfg)
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        result_box = {}

        def caller():
            t0 = time.monotonic()
            try:
                self.hub.send_request("HangForever", timeout=10.0)
            except obs_hub.ObsHubCommandError as exc:
                result_box["error"] = exc
                result_box["elapsed"] = time.monotonic() - t0

        t = threading.Thread(target=caller, daemon=True)
        t.start()
        self.assertTrue(started_req.wait(timeout=3.0))

        # OBS 切断で 10 秒タイムアウトを待たず即座に hub_disconnected で解放されること (T5 / ST-3)
        self.fake_obs.close_all_clients()
        t.join(timeout=3.0)
        block_req.set()
        self.assertIn("error", result_box)
        self.assertEqual(result_box["error"].category, "hub_disconnected")
        self.assertTrue(result_box["error"].retryable)
        self.assertLess(result_box["elapsed"], 2.5)

    def test_stale_after_sync_with_concurrent_op5_does_not_deadlock(self):
        # Audit Round 1 【必須】#1 回帰テスト:
        # 初期同期完了直前の再接続割り込み＋op=5 受信競合で _state_lock デッドロックせず、
        # failure_count リセットで新セッションへ即座に切り替わること
        self.fake_obs = FakeObsWsServer(password="", current_scene="SceneBefore")
        port = self.fake_obs.start()
        cfg = {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""}
        self.hub = obs_hub.ObsHub(
            config_loader=lambda: dict(cfg),
            config_status_getter=lambda: {"status": "ok"},
            password_fallback_loader=lambda: "",
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            backoff_base=5.0,
            backoff_max=10.0,
            backoff_jitter=0.0,
            log_stream=self.log_buf,
        )

        orig_perform_sync = self.hub._perform_initial_sync
        orig_handle_event = self.hub._handle_obs_event
        orig_abort = self.hub._abort_active_session
        event_entered = threading.Event()
        sync_triggered = {"done": False}
        abort_reasons = []
        race_start = {}

        def wrapped_abort(*, reason="abort"):
            abort_reasons.append(reason)
            return orig_abort(reason=reason)

        def wrapped_handle_event(session_epoch, event_type, event_data):
            if not event_entered.is_set() and event_type == "CurrentProgramSceneChanged":
                event_entered.set()
                # _worker_loop が stale_after_sync 分岐へ入るタイミングと重ねる
                time.sleep(0.05)
            return orig_handle_event(session_epoch, event_type, event_data)

        def wrapped_perform_sync(client, session_epoch):
            ok, status = orig_perform_sync(client, session_epoch)
            if ok and not sync_triggered["done"]:
                sync_triggered["done"] = True
                # 初期同期完了直後に op=5 イベント到着 + 再接続要求を同時発生させる
                self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "RaceScene"})
                if event_entered.wait(timeout=2.0):
                    race_start["t0"] = time.monotonic()
                    self.hub.request_reconnect(reason="stale_after_sync_race")
            return ok, status

        self.hub._perform_initial_sync = wrapped_perform_sync
        self.hub._handle_obs_event = wrapped_handle_event
        self.hub._abort_active_session = wrapped_abort

        self.hub.start()
        self.assertTrue(
            _wait_until(
                lambda: self.fake_obs.connect_count >= 2
                and self.hub.get_snapshot()["state"] == "connected",
                timeout=3.0,
            ),
            "hub did not switch cleanly to the new session without deadlock",
        )
        self.assertIn("t0", race_start, "op=5 race event was not observed during initial sync")
        self.assertIn("stale_after_sync", abort_reasons)
        elapsed = time.monotonic() - race_start["t0"]
        # デッドロックしていれば reader_thread.join(timeout=2.0) で 2 秒以上停止する
        self.assertLess(elapsed, 1.5, f"stale_after_sync took {elapsed:.2f}s (possible deadlock)")

    def test_send_request_timeout_clears_pending_and_keeps_connection(self):
        # Audit Round 1 【小】#4: send_request タイムアウトで category="timeout", retryable=True を返し、
        # _pending_requests が空へ戻り、接続は維持されること
        self.fake_obs = FakeObsWsServer(password="", current_scene="Starting")
        port = self.fake_obs.start()
        release_slow = threading.Event()

        def slow_handler(req_type, req_data, conn, srv):
            if req_type == "SlowCustomRequest":
                release_slow.wait(timeout=2.0)
                return True, 100, {"late": True}
            return None

        self.fake_obs.request_handler = slow_handler
        self.hub = self._make_hub({"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""})
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        try:
            with self.assertRaises(obs_hub.ObsHubCommandError) as ctx:
                self.hub.send_request("SlowCustomRequest", timeout=0.15)
            self.assertEqual(ctx.exception.category, "timeout")
            self.assertTrue(ctx.exception.retryable)
            with self.hub._pending_lock:
                self.assertEqual(len(self.hub._pending_requests), 0)
            # 接続は維持され、後続リクエストは正常に応答する
            self.assertEqual(self.hub.get_snapshot()["state"], "connected")
            ver = self.hub.send_request("GetVersion", timeout=2.0)
            self.assertEqual(ver.get("obsVersion"), "30.2.0")
        finally:
            release_slow.set()

    def test_config_corrupt_recovery_clears_transient_last_error_before_connected(self):
        # Audit Round 1 【軽微メモ】#3: 接続実績あり -> config_corrupt -> 修復直後の reconnecting で
        # 旧 config_corrupt が last_error へ残留しないこと
        self.fake_obs = FakeObsWsServer(password="", current_scene="Starting")
        port = self.fake_obs.start()
        corrupt_flag = {"corrupt": False}
        block_reconnect = threading.Event()
        reconnect_entered = threading.Event()
        connect_calls = {"count": 0}

        def gated_client_factory(*args, **kwargs):
            client = ObsWebSocketClient(*args, **kwargs)
            orig_connect = client.connect

            def wrapped_connect():
                connect_calls["count"] += 1
                if connect_calls["count"] >= 2:
                    reconnect_entered.set()
                    block_reconnect.wait(timeout=3.0)
                return orig_connect()

            client.connect = wrapped_connect
            return client

        self.hub = obs_hub.ObsHub(
            config_loader=lambda: {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""},
            config_status_getter=lambda: {
                "status": server_config.CONFIG_STATUS_CORRUPT if corrupt_flag["corrupt"] else "ok",
                "error": "broken" if corrupt_flag["corrupt"] else None,
            },
            password_fallback_loader=lambda: "",
            client_factory=gated_client_factory,
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            backoff_base=0.04,
            backoff_max=0.12,
            corrupt_recheck_sec=0.05,
            backoff_jitter=0.0,
            log_stream=self.log_buf,
        )
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        # 破損へ遷移
        corrupt_flag["corrupt"] = True
        self.hub._wake_event.set()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "config_corrupt"))
        self.assertEqual(self.hub.get_snapshot()["last_error"]["category"], "config_corrupt")

        # 修復直後: 次回 connect() 完了前の reconnecting 時点で last_error がクリアされていること
        corrupt_flag["corrupt"] = False
        self.hub._wake_event.set()
        self.assertTrue(reconnect_entered.wait(timeout=3.0))
        mid_snap = self.hub.get_snapshot()
        self.assertEqual(mid_snap["state"], "reconnecting")
        self.assertIsNone(mid_snap["last_error"])

        block_reconnect.set()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))
        self.assertIsNone(self.hub.get_snapshot()["last_error"])

    def test_poll_message_does_not_overwrite_socket_timeout(self):
        # Audit Round 1 【軽微メモ】#2: poll_message() がソケットの timeout を書き換えないこと
        self.fake_obs = FakeObsWsServer(password="")
        port = self.fake_obs.start()
        client = ObsWebSocketClient(host="127.0.0.1", port=port, password="", timeout=4.5)
        try:
            client.connect()
            self.assertAlmostEqual(client._sock.gettimeout(), 4.5, places=3)
            msg = client.poll_message(timeout=0.08)
            self.assertIsNone(msg)
            self.assertAlmostEqual(client._sock.gettimeout(), 4.5, places=3)
        finally:
            client.close()

    def test_sse_resync_releases_cond_before_get_snapshot(self):
        # Audit Round 1 【軽微メモ】#1: pop_event() の resync 時に _cond を解放してから get_snapshot() を呼ぶこと
        self.fake_obs = FakeObsWsServer(password="")
        port = self.fake_obs.start()
        self.hub = self._make_hub(
            {"obs_ws_host": "127.0.0.1", "obs_ws_port": port, "obs_password": ""},
            sse_queue_max=4,
        )
        sub = self.hub.open_sse_stream()
        self.assertIsNotNone(sub)
        try:
            # 溢れを発生させて _needs_resync = True にする
            for i in range(10):
                sub.enqueue("scene_changed", {"epoch": 1, "seq": i + 1, "scene_name": f"S{i}"})
            cond_owned_during_snapshot = []
            orig_get_snapshot = self.hub.get_snapshot

            def spy_get_snapshot():
                cond_owned_during_snapshot.append(sub._cond._is_owned())
                return orig_get_snapshot()

            self.hub.get_snapshot = spy_get_snapshot
            ev_name, payload = sub.pop_event(timeout=1.0)
            self.assertEqual(ev_name, "resync_required")
            self.assertEqual(payload["reason"], "queue_overflow")
            self.assertEqual(cond_owned_during_snapshot, [False])
            next_name, _ = sub.pop_event(timeout=1.0)
            self.assertEqual(next_name, "snapshot")
        finally:
            self.hub.close_sse_stream(sub)


class TestObsHubHttpAndSseEndpoints(unittest.TestCase):
    """server/handler.py の Hub HTTP/SSE API・認可境界・設定保存通知の結合テスト。"""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_env_local = server_config.ENV_LOCAL_JS_FILE
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self._orig_env_names_cache = dict(server_config._ENV_LOCAL_NAMES_CACHE)

        self.cfg_path = os.path.join(self._tmpdir.name, "twitch_config.json")
        self.env_local_path = os.path.join(self._tmpdir.name, "missing-env.local.js")
        server_config.CONFIG_FILE = self.cfg_path
        server_config.ENV_LOCAL_JS_FILE = self.env_local_path
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None
        server_config._ENV_LOCAL_NAMES_CACHE["key"] = None
        server_config._ENV_LOCAL_NAMES_CACHE["value"] = None

        self.fake_obs = FakeObsWsServer(
            password="obs-pw-secret-value",
            current_scene="Starting",
            scenes=["Starting", "Live Main", "Ending"],
        )
        self.obs_port = self.fake_obs.start()

        self.api_token = "test-hub-api-token-xyz"
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "api_token": self.api_token,
                    "obs_ws_port": self.obs_port,
                    "obs_password": "obs-pw-secret-value",
                },
                f,
            )

        self.log_buf = io.StringIO()
        self.hub = obs_hub.ObsHub(
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            backoff_base=0.04,
            backoff_max=0.12,
            auth_backoff_base=5.0,
            auth_backoff_max=10.0,
            corrupt_recheck_sec=0.05,
            backoff_jitter=0.0,
            max_streams=2,
            sse_queue_max=4,
            log_stream=self.log_buf,
        )

        self.patchers = [
            mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True),
            mock.patch.object(server_handler, "_OBS_HUB_HEARTBEAT_SEC", 0.5),
            mock.patch.object(server_handler, "_get_obs_hub_snapshot", self.hub.get_snapshot),
            mock.patch.object(server_handler, "_send_obs_hub_command", self.hub.send_command),
            mock.patch.object(server_handler, "_request_obs_hub_reconnect", self.hub.request_reconnect),
            mock.patch.object(server_handler, "_notify_obs_hub_config_changed", self.hub.notify_config_changed),
            mock.patch.object(server_handler, "_open_obs_hub_stream", self.hub.open_sse_stream),
            mock.patch.object(server_handler, "_close_obs_hub_stream", self.hub.close_sse_stream),
        ]
        for p in self.patchers:
            p.start()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.hub.stop()
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3.0)
        for p in reversed(self.patchers):
            p.stop()
        self.fake_obs.stop()
        server_config.CONFIG_FILE = self._orig_config_file
        server_config.ENV_LOCAL_JS_FILE = self._orig_env_local
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        server_config._ENV_LOCAL_NAMES_CACHE.clear()
        server_config._ENV_LOCAL_NAMES_CACHE.update(self._orig_env_names_cache)
        self._tmpdir.cleanup()

    def test_auth_and_origin_boundaries_with_no_side_effects(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))
        before_epoch = self.hub.get_snapshot()["epoch"]

        # 1. LAN 未認証 & 不正トークン -> 3 エンドポイントすべて 403・副作用なし
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            for method, path, body in (
                ("GET", "/api/obs/hub/state", None),
                ("GET", "/api/obs/hub/stream", None),
                ("POST", "/api/obs/hub/reconnect", {}),
            ):
                st, _, _ = _http_request(self.port, method, path, body=body)
                self.assertEqual(st, 403, f"expected 403 for LAN unauth {method} {path}")
                st_bad, _, _ = _http_request(
                    self.port, method, path, body=body, headers={"X-Widget-Token": "wrong-token"}
                )
                self.assertEqual(st_bad, 403, f"expected 403 for bad token {method} {path}")

        # 2. Origin: null (トークン付きでも拒否) / 越境 Origin / 多値 Origin 混入 -> 403・副作用なし
        bad_header_sets = (
            [("Origin", "null")],
            [("Origin", "null"), ("X-Widget-Token", self.api_token)],
            [("Origin", "https://evil.example")],
            [("Origin", f"http://127.0.0.1:{self.port}"), ("Origin", "https://evil.example")],
            [("Origin", f"http://127.0.0.1:{self.port}, https://evil.example")],
        )
        for hdrs in bad_header_sets:
            for method, path, body in (
                ("GET", "/api/obs/hub/state", None),
                ("GET", "/api/obs/hub/stream", None),
                ("POST", "/api/obs/hub/reconnect", {}),
            ):
                st, _, _ = _http_request(self.port, method, path, body=body, headers=hdrs)
                self.assertEqual(st, 403, f"expected 403 for {hdrs} on {method} {path}")

        # 2b. POST /api/obs/hub/reconnect は Content-Type: application/json なしを 415 拒否 (CSRF 防止)
        st_ct, _, _ = _http_request(self.port, "POST", "/api/obs/hub/reconnect")
        self.assertEqual(st_ct, 415)

        # 拒否系で epoch が進行せず、SSE ストリームも開かれていないこと (T7)
        self.assertEqual(self.hub.get_snapshot()["epoch"], before_epoch)
        self.assertEqual(self.hub.active_sse_stream_count(), 0)

        # 3. LAN + 有効 X-Widget-Token -> 許可
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st_ok, _, raw_ok = _http_request(
                self.port,
                "GET",
                "/api/obs/hub/state",
                headers={"X-Widget-Token": self.api_token},
            )
            self.assertEqual(st_ok, 200)
            body_text = raw_ok.decode("utf-8")
            self.assertNotIn("obs-pw-secret-value", body_text)
            self.assertEqual(json.loads(body_text)["state"], "connected")

    def test_sse_stream_snapshot_events_limit_and_resync(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        conn1 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        resp1 = None
        resp2 = None
        try:
            conn1.request("GET", "/api/obs/hub/stream?events=scene_changed,custom_event")
            resp1 = conn1.getresponse()
            self.assertEqual(resp1.status, 200)
            self.assertIn("text/event-stream", resp1.getheader("Content-Type", ""))

            # 接続直後の初回 snapshot
            ev1 = _read_sse_events(conn1, resp1, count=1, timeout=3.0)
            self.assertEqual(len(ev1), 1)
            self.assertEqual(ev1[0][0], "snapshot")
            self.assertEqual(ev1[0][1]["state"], "connected")
            self.assertEqual(ev1[0][1]["current_program_scene"], "Starting")

            # シーン切替と CustomEvent がリアルタイム配信され、フィルタ外の stream_state_changed は届かないこと
            self.fake_obs.emit_event("StreamStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
            self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "Live Main"})
            self.fake_obs.emit_event("CustomEvent", {"type": "UPDATE_TICKER", "text": "お知らせ更新"})

            ev_next = _read_sse_events(conn1, resp1, count=2, timeout=3.0)
            self.assertEqual([e[0] for e in ev_next], ["scene_changed", "custom_event"])
            self.assertEqual(ev_next[0][1]["scene_name"], "Live Main")
            self.assertEqual(ev_next[1][1]["event_data"]["text"], "お知らせ更新")

            # 2 本目の SSE 接続（max_streams=2 に到達）
            conn2.request("GET", "/api/obs/hub/stream")
            resp2 = conn2.getresponse()
            self.assertEqual(resp2.status, 200)
            ev2 = _read_sse_events(conn2, resp2, count=1, timeout=3.0)
            self.assertEqual(ev2[0][0], "snapshot")

            # 3 本目は上限超過で 503 + Retry-After + Connection: close
            st3, hdrs3, _ = _http_request(self.port, "GET", "/api/obs/hub/stream")
            self.assertEqual(st3, 503)
            self.assertEqual(hdrs3.get("retry-after"), "2")
            self.assertEqual(hdrs3.get("connection", "").lower(), "close")
        finally:
            if resp1 is not None:
                resp1.close()
            if resp2 is not None:
                resp2.close()
            conn1.close()
            conn2.close()

        self.assertTrue(_wait_until(lambda: self.hub.active_sse_stream_count() == 0, timeout=3.0))

        # 遅いクライアント（pop_event を呼ばずキュー上限 sse_queue_max=4 を超過）-> resync_required + 最新 snapshot
        slow_sub = self.hub.open_sse_stream()
        self.assertIsNotNone(slow_sub)
        try:
            init_ev = slow_sub.pop_event(timeout=1.0)
            self.assertEqual(init_ev[0], "snapshot")
            for idx in range(8):
                self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": f"Scene-{idx}"})
            self.assertTrue(
                _wait_until(lambda: self.hub.get_snapshot()["current_program_scene"] == "Scene-7", timeout=3.0)
            )
            ev_resync = slow_sub.pop_event(timeout=1.0)
            ev_snap = slow_sub.pop_event(timeout=1.0)
            self.assertEqual(ev_resync[0], "resync_required")
            self.assertEqual(ev_snap[0], "snapshot")
            self.assertEqual(ev_snap[1]["current_program_scene"], "Scene-7")
        finally:
            self.hub.close_sse_stream(slow_sub)
        self.assertEqual(self.hub.active_sse_stream_count(), 0)

    def test_save_config_notifies_hub_reconnect_and_ignores_legacy_obs_hub_enabled(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected"))

        # Phase 3: GET /api/config は obs_hub_enabled を返さない
        st_cfg, _, raw_cfg = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_cfg, 200)
        self.assertNotIn("obs_hub_enabled", json.loads(raw_cfg.decode("utf-8")))

        # ST-2: 既存 twitch_config.json に旧 obs_hub_enabled キーが残存していても corrupt にならず無害に無視される
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            base_cfg = json.load(f)
        for disk_val in (False, "false", "true", 1, True):
            with open(self.cfg_path, "w", encoding="utf-8") as f:
                json.dump(dict(base_cfg, obs_hub_enabled=disk_val), f)
            server_config._CONFIG_CACHE["key"] = None
            server_config._CONFIG_CACHE["value"] = None
            server_config._CONFIG_CACHE["status"] = None
            st_c, _, raw_c = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_c, 200, f"disk_val={disk_val!r}")
            c_json = json.loads(raw_c.decode("utf-8"))
            self.assertNotIn("obs_hub_enabled", c_json)
            self.assertEqual(c_json.get("config_status", {}).get("status"), "ok")
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(base_cfg, f)
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        # POST /api/twitch/save-config での obs_hub_enabled 指定は許可外キーとして 400 で拒否され副作用なし
        epoch_before = self.hub.get_snapshot()["epoch"]
        for bad_val in (True, False, "true", "false", 1, 0):
            st_bad, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"obs_hub_enabled": bad_val},
            )
            self.assertEqual(st_bad, 400)
        self.assertEqual(self.hub.get_snapshot()["epoch"], epoch_before)

        # obs_password 保存で Hub 再接続通知が発火し、新パスワードの OBS へ自動再接続する
        new_pw = "NewObsSecretPW_67890"
        self.fake_obs.password = new_pw
        with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
            st_save, _, _ = _http_request(
                self.port,
                "POST",
                "/api/twitch/save-config",
                body={"obs_password": new_pw},
            )
        self.assertEqual(st_save, 200)
        self.assertTrue(
            _wait_until(
                lambda: self.hub.get_snapshot()["state"] == "connected"
                and self.hub.get_snapshot()["epoch"] > epoch_before,
                timeout=3.0,
            )
        )

        # POST /api/obs/hub/reconnect で手動再接続が epoch を進めて再接続する
        epoch_mid = self.hub.get_snapshot()["epoch"]
        st_rec, _, raw_rec = _http_request(self.port, "POST", "/api/obs/hub/reconnect", body={})
        self.assertEqual(st_rec, 200)
        rec_data = json.loads(raw_rec.decode("utf-8"))
        self.assertTrue(rec_data["ok"])
        self.assertGreater(rec_data["epoch"], epoch_mid)
        self.assertTrue(
            _wait_until(
                lambda: self.hub.get_snapshot()["state"] == "connected"
                and self.hub.get_snapshot()["epoch"] > epoch_mid,
                timeout=3.0,
            )
        )

    def test_production_config_corrupt_on_disk_blocks_save_and_repairs_to_new_port(self):
        # T7 本番経路 (デフォルト config_loader / config_status_getter) + ST-2 実ファイル破損→修復→復帰
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{broken json")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "config_corrupt", timeout=3.0))
        corrupt_epoch = self.hub.get_snapshot()["epoch"]

        # corrupt 状態での保存は 409 で拒否され、Hub へ再接続通知しないこと
        st_409, _, _ = _http_request(
            self.port,
            "POST",
            "/api/twitch/save-config",
            body={"obs_ws_port": self.obs_port},
        )
        self.assertEqual(st_409, 409)
        self.assertEqual(self.hub.get_snapshot()["epoch"], corrupt_epoch)

        # 破損ファイルを修復すると Hub が通常動作へ復帰すること
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "api_token": self.api_token,
                    "obs_ws_port": self.obs_port,
                    "obs_password": "obs-pw-secret-value",
                },
                f,
            )
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))
        self.assertIsNone(self.hub.get_snapshot()["last_error"])

        # 別ポートの偽 OBS を立て、POST /api/twitch/save-config で obs_ws_port を保存すると新ポートへ再接続する
        fake_obs2 = FakeObsWsServer(password="obs-pw-secret-value", current_scene="Port2Scene")
        port2 = fake_obs2.start()
        try:
            epoch_before_port = self.hub.get_snapshot()["epoch"]
            with mock.patch.object(server_handler, "validate_twitch_token", return_value={"valid": False}):
                st_port, _, _ = _http_request(
                    self.port,
                    "POST",
                    "/api/twitch/save-config",
                    body={"obs_ws_port": port2},
                )
            self.assertEqual(st_port, 200)
            self.assertTrue(
                _wait_until(
                    lambda: self.hub.get_snapshot()["state"] == "connected"
                    and self.hub.get_snapshot()["obs"]["port"] == port2
                    and self.hub.get_snapshot()["current_program_scene"] == "Port2Scene"
                    and self.hub.get_snapshot()["epoch"] > epoch_before_port,
                    timeout=3.0,
                )
            )
        finally:
            fake_obs2.stop()

    def test_sse_stream_emits_real_heartbeat_comment(self):
        # Audit Round 1 【小】#4: アイドル SSE ストリームから ": heartbeat\n\n" が実送出されること
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))

        with mock.patch.object(server_handler, "_OBS_HUB_HEARTBEAT_SEC", 0.15):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
            try:
                conn.request("GET", "/api/obs/hub/stream")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                sock = conn.sock
                if sock is not None:
                    sock.settimeout(2.0)
                buf = b""
                deadline = time.monotonic() + 2.0
                while b": heartbeat\n\n" not in buf and time.monotonic() < deadline:
                    chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(1)
                    if not chunk:
                        break
                    buf += chunk
                self.assertIn(b"event: snapshot\n", buf)
                self.assertIn(b": heartbeat\n\n", buf)
            finally:
                conn.close()

    def test_hub_command_whitelist_validation_auth_and_error_classification(self):
        # Phase 2a: POST /api/obs/hub/command 結合テスト (T3 / T6 / T7 / ST-2)
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))

        # ホワイトリスト 23 コマンド完全一致検証 (Phase 2a 9 + Phase 2c 14)
        expected_whitelist = {
            # Phase 2a
            "GetStreamStatus",
            "GetCurrentProgramScene",
            "GetSceneList",
            "GetOutputList",
            "GetStats",
            "SetCurrentProgramScene",
            "StopOutput",
            "StopStream",
            "BroadcastCustomEvent",
            # Phase 2c Private Controller 所要
            "GetInputList",
            "GetCanvasList",
            "GetSceneItemList",
            "GetGroupSceneItemList",
            "GetSceneItemEnabled",
            "GetSceneItemTransform",
            "GetMediaInputStatus",
            "GetSourceFilter",
            "SetInputVolume",
            "SetInputMute",
            "SetSourceFilterEnabled",
            "TriggerMediaInputAction",
            "SetSceneItemEnabled",
            "SetSceneItemTransform",
        }
        self.assertEqual(set(obs_hub.ALLOWED_HUB_COMMANDS), expected_whitelist)

        def cmd_handler(req_type, req_data, _conn, _srv):
            if req_type == "GetStats":
                return True, 100, {"outputTotalFrames": 120, "outputSkippedFrames": 3}
            if req_type == "GetOutputList":
                return True, 100, {"outputs": [{"outputName": "adv_stream", "outputActive": True}]}
            if req_type == "SetCurrentProgramScene":
                if req_data.get("sceneName") == "TRANSIENT":
                    return False, 207, {}
                if req_data.get("sceneName") == "MISSING":
                    return False, 600, {}
                return True, 100, {"switched": req_data.get("sceneName")}
            if req_type == "StopOutput":
                return True, 100, {"stopped": req_data.get("outputName")}
            if req_type == "StopStream":
                return True, 100, {"streamStopped": True}
            if req_type == "BroadcastCustomEvent":
                return True, 100, {"broadcasted": True}
            if req_type == "GetSceneList":
                # タイムアウト検証用: request_data.slow=True の場合は応答しない
                if req_data.get("slow"):
                    time.sleep(0.8)
                    return True, 100, {"scenes": []}
            return None

        self.fake_obs.request_handler = cmd_handler
        self.fake_obs.received_requests.clear()

        # 1. ホワイトリスト 9 コマンドすべてが 200 OK で実行できること
        for req_type, req_data in (
            ("GetStreamStatus", {}),
            ("GetCurrentProgramScene", {}),
            ("GetSceneList", {}),
            ("GetOutputList", {}),
            ("GetStats", {}),
            ("SetCurrentProgramScene", {"sceneName": "Live Main"}),
            ("StopOutput", {"outputName": "vertical_stream"}),
            ("StopStream", {}),
            ("BroadcastCustomEvent", {"eventData": {"type": "KEYBOARD_DISPLAY_STATE"}}),
        ):
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/command",
                body={"request_type": req_type, "request_data": req_data},
            )
            self.assertEqual(st, 200, f"expected 200 for {req_type}, got {st}: {raw}")
            payload = json.loads(raw.decode("utf-8"))
            self.assertTrue(payload["ok"])
            self.assertIsInstance(payload["epoch"], int)
            self.assertIsInstance(payload["data"], dict)

        # 前後空白トリムは許可、request_data 省略可、timeout_ms クランプ境界も成功
        st_trim, _, raw_trim = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "  GetStats  ", "timeout_ms": 100},
        )
        self.assertEqual(st_trim, 200)
        self.assertTrue(json.loads(raw_trim.decode("utf-8"))["ok"])

        # 2. 拒否系（副作用なしアサート = OBS へ一切送信されないこと）
        self.fake_obs.received_requests.clear()

        # 非 JSON Content-Type -> 415
        st_415, _, _ = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body=b'{"request_type":"GetStats"}',
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st_415, 415)

        # JSON 構文不正・非 dict ボディ -> 400
        for bad_body in (b"{not json", b'["GetStats"]', b'"GetStats"', b"123"):
            st_bad, _, raw_bad = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/command",
                body=bad_body,
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_bad, 400)
            err = json.loads(raw_bad.decode("utf-8"))["error"]
            self.assertEqual(err["category"], "invalid_request")
            self.assertFalse(err["retryable"])

        # request_type / request_data / timeout_ms の不正型 -> 400
        for bad_payload in (
            {},
            {"request_type": ""},
            {"request_type": "   "},
            {"request_type": 123},
            {"request_type": "GetStats", "request_data": None},
            {"request_type": "GetStats", "request_data": ["a"]},
            {"request_type": "GetStats", "request_data": "bad"},
            {"request_type": "GetStats", "timeout_ms": True},
            {"request_type": "GetStats", "timeout_ms": False},
            {"request_type": "GetStats", "timeout_ms": None},
            {"request_type": "GetStats", "timeout_ms": "1000"},
        ):
            st_bad, _, raw_bad = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/command",
                body=bad_payload,
            )
            self.assertEqual(st_bad, 400, f"payload={bad_payload!r}")
            self.assertEqual(json.loads(raw_bad.decode("utf-8"))["error"]["category"], "invalid_request")

        # NaN / Inf は raw JSON / Python 直接呼び出し双方で拒否されること
        with self.assertRaises(obs_hub.ObsHubCommandError) as ctx_nan:
            self.hub.send_command("GetStats", {}, timeout=float("nan"))
        self.assertEqual(ctx_nan.exception.category, "invalid_request")
        with self.assertRaises(obs_hub.ObsHubCommandError) as ctx_inf:
            self.hub.send_command("GetStats", {}, timeout=float("inf"))
        self.assertEqual(ctx_inf.exception.category, "invalid_request")
        st_nan, _, _ = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body=b'{"request_type":"GetStats","timeout_ms":NaN}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_nan, 400)

        # ホワイトリスト外 -> 403 forbidden_command
        for forbidden in ("GetSourceScreenshot", "SetInputSettings", "GetVersion", "getstats"):
            st_403, hdrs_403, raw_403 = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/command",
                body={"request_type": forbidden},
            )
            self.assertEqual(st_403, 403, f"expected 403 for {forbidden}")
            self.assertEqual(hdrs_403.get("connection", "").lower(), "close")
            err = json.loads(raw_403.decode("utf-8"))["error"]
            self.assertEqual(err["category"], "forbidden_command")
            self.assertFalse(err["retryable"])

        # 未認証 LAN・不正トークン・Origin: null (トークン付きでも拒否)・越境 Origin・多値 Origin -> 403 (Connection: close)
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            for hdrs in (
                [],
                [("X-Widget-Token", "wrong-token")],
                [("Origin", "null"), ("X-Widget-Token", self.api_token)],
                [("Origin", "https://evil.example")],
                [("Origin", f"http://127.0.0.1:{self.port}"), ("Origin", "https://evil.example")],
                [("Origin", f"http://127.0.0.1:{self.port}, https://evil.example")],
            ):
                st_rej, hdrs_rej, _ = _http_request(
                    self.port,
                    "POST",
                    "/api/obs/hub/command",
                    body={"request_type": "GetStats"},
                    headers=hdrs,
                )
                self.assertEqual(st_rej, 403, f"expected 403 for headers={hdrs!r}")
                self.assertEqual(hdrs_rej.get("connection", "").lower(), "close")

        # 拒否された全リクエストが OBS へ一切送信されていないこと (T7)
        self.assertEqual(self.fake_obs.received_requests, [])

        # LAN でも有効な X-Widget-Token + 同一オリジンなら 200 OK
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st_lan, _, raw_lan = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/command",
                body={"request_type": "GetStats"},
                headers=[
                    ("X-Widget-Token", self.api_token),
                    ("Origin", f"http://127.0.0.1:{self.port}"),
                ],
            )
            self.assertEqual(st_lan, 200)
            self.assertTrue(json.loads(raw_lan.decode("utf-8"))["ok"])

        # 3. OBS 応答エラー分類 (207 一時 vs 600 恒久 -> HTTP 200, ok=False)
        st_207, _, raw_207 = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "SetCurrentProgramScene", "request_data": {"sceneName": "TRANSIENT"}},
        )
        self.assertEqual(st_207, 200)
        d207 = json.loads(raw_207.decode("utf-8"))
        self.assertFalse(d207["ok"])
        self.assertEqual(d207["error"]["category"], "obs_transient")
        self.assertTrue(d207["error"]["retryable"])
        self.assertEqual(d207["error"]["obs_code"], 207)

        st_600, _, raw_600 = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "SetCurrentProgramScene", "request_data": {"sceneName": "MISSING"}},
        )
        self.assertEqual(st_600, 200)
        d600 = json.loads(raw_600.decode("utf-8"))
        self.assertFalse(d600["ok"])
        self.assertEqual(d600["error"]["category"], "obs_permanent")
        self.assertFalse(d600["error"]["retryable"])
        self.assertEqual(d600["error"]["obs_code"], 600)

        # 4. タイムアウト -> HTTP 504 (retryable: True)
        st_504, _, raw_504 = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "GetSceneList", "request_data": {"slow": True}, "timeout_ms": 500},
        )
        self.assertEqual(st_504, 504)
        d504 = json.loads(raw_504.decode("utf-8"))
        self.assertFalse(d504["ok"])
        self.assertEqual(d504["error"]["category"], "timeout")
        self.assertTrue(d504["error"]["retryable"])

        # 5. ST-2: config_corrupt 中は 503 config_corrupt、修復後は 200 へ復帰
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "config_corrupt", timeout=3.0))
        st_corrupt, _, raw_corrupt = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "GetStats"},
        )
        self.assertEqual(st_corrupt, 503)
        dc = json.loads(raw_corrupt.decode("utf-8"))
        self.assertEqual(dc["error"]["category"], "config_corrupt")
        self.assertFalse(dc["error"]["retryable"])

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "api_token": self.api_token,
                    "obs_ws_port": self.obs_port,
                    "obs_password": "obs-pw-secret-value",
                },
                f,
            )
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))
        st_rec, _, raw_rec = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "GetStats"},
        )
        self.assertEqual(st_rec, 200)
        self.assertTrue(json.loads(raw_rec.decode("utf-8"))["ok"])

        # 秘密情報が診断ログや応答へ一切漏れていないこと
        self.assertNotIn("obs-pw-secret-value", self.log_buf.getvalue())
        self.assertNotIn("obs-pw-secret-value", raw_207.decode("utf-8"))

        # 6. Hub 停止 / 未接続時は 503 hub_disconnected
        self.hub.stop()
        st_503, _, raw_503 = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/command",
            body={"request_type": "GetStats"},
        )
        self.assertEqual(st_503, 503)
        self.assertEqual(json.loads(raw_503.decode("utf-8"))["error"]["category"], "hub_disconnected")

    def test_partial_initial_sync_lightweight_retry_recovers_to_synced(self):
        # Phase 2a: 初回 GetSceneList 一時失敗 (207) -> partial -> 軽量リトライで synced + snapshot 再配信
        self.assertEqual(obs_hub.DEFAULT_PARTIAL_RETRY_DELAYS_SEC, (1.0, 2.0))
        scene_list_calls = {"n": 0}

        def flaky_scene_list(req_type, _req_data, _conn, _srv):
            if req_type == "GetSceneList":
                scene_list_calls["n"] += 1
                if scene_list_calls["n"] == 1:
                    return False, 207, {}
            return None

        self.fake_obs.request_handler = flaky_scene_list
        fast_hub = obs_hub.ObsHub(
            config_loader=lambda: {
                "obs_ws_port": self.obs_port,
                "obs_password": "obs-pw-secret-value",
            },
            config_status_getter=lambda: {"status": "ok"},
            password_fallback_loader=lambda: "",
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            partial_retry_delays=(0.05, 0.1),
            backoff_jitter=0.0,
            log_stream=io.StringIO(),
        )
        received_snapshots = []
        fast_hub.subscribe(
            lambda ev, payload: received_snapshots.append(dict(payload)) if ev == "snapshot" else None,
            event_types={"snapshot"},
        )
        try:
            fast_hub.start()
            self.assertTrue(
                _wait_until(
                    lambda: fast_hub.get_snapshot()["state"] == "connected"
                    and fast_hub.get_snapshot()["sync_status"] == "synced",
                    timeout=3.0,
                )
            )
            snap = fast_hub.get_snapshot()
            self.assertEqual(snap["scenes"], ["Starting", "Live Main", "Ending"])
            self.assertEqual(scene_list_calls["n"], 2)
            # 初回 partial と回復後 synced の両 snapshot が配信されていること
            statuses = [s.get("sync_status") for s in received_snapshots if s.get("state") == "connected"]
            self.assertIn("partial", statuses)
            self.assertIn("synced", statuses)
            self.assertTrue(
                any(d.get("event") == "partial_sync_recovered" for d in fast_hub.get_diagnostics())
            )
        finally:
            fast_hub.stop()

    def test_partial_retry_skips_when_live_scene_list_event_arrived(self):
        # T1/T2: partial リトライ待機中に SceneListChanged が届いた場合、古い再取得で潰さず synced へ収束
        scene_list_calls = {"n": 0}
        first_failed = threading.Event()

        def flaky_once(req_type, _req_data, _conn, _srv):
            if req_type == "GetSceneList":
                scene_list_calls["n"] += 1
                if scene_list_calls["n"] == 1:
                    first_failed.set()
                    return False, 207, {}
            return None

        self.fake_obs.request_handler = flaky_once
        fast_hub = obs_hub.ObsHub(
            config_loader=lambda: {
                "obs_ws_port": self.obs_port,
                "obs_password": "obs-pw-secret-value",
            },
            config_status_getter=lambda: {"status": "ok"},
            password_fallback_loader=lambda: "",
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            partial_retry_delays=(0.25, 0.5),
            backoff_jitter=0.0,
            log_stream=io.StringIO(),
        )
        try:
            fast_hub.start()
            self.assertTrue(first_failed.wait(timeout=2.0))
            self.assertTrue(_wait_until(lambda: fast_hub.get_snapshot()["state"] == "connected", timeout=2.0))
            self.fake_obs.emit_event(
                "SceneListChanged",
                {"scenes": [{"sceneName": "LiveEventScene"}]},
            )
            self.assertTrue(
                _wait_until(lambda: fast_hub.get_snapshot()["scenes"] == ["LiveEventScene"], timeout=2.0)
            )
            self.assertTrue(
                _wait_until(lambda: fast_hub.get_snapshot()["sync_status"] == "synced", timeout=2.0)
            )
            self.assertEqual(fast_hub.get_snapshot()["scenes"], ["LiveEventScene"])
            self.assertEqual(scene_list_calls["n"], 1)
        finally:
            fast_hub.stop()

    def test_sse_metrics_in_snapshot_and_rejected_count(self):
        # Issue #196: Hub SSE 接続数/上限/拒否数を state API (get_snapshot) で観測可能にする
        hub = obs_hub.ObsHub(
            config_loader=lambda: {
                "obs_ws_port": self.obs_port,
                "obs_password": "obs-pw-secret-value",
            },
            config_status_getter=lambda: {"status": "ok"},
            password_fallback_loader=lambda: "",
            max_streams=2,
            log_stream=io.StringIO(),
        )
        try:
            snap0 = hub.get_snapshot()
            self.assertEqual(snap0["sse"], {"active": 0, "limit": 2, "rejected": 0})

            sub1 = hub.open_sse_stream()
            sub2 = hub.open_sse_stream()
            self.assertIsNotNone(sub1)
            self.assertIsNotNone(sub2)
            # 初回 snapshot に自身を含めた SSE メトリクスが入る
            ev1 = sub1.pop_event(timeout=0.5)
            ev2 = sub2.pop_event(timeout=0.5)
            self.assertEqual(ev1[1]["sse"], {"active": 1, "limit": 2, "rejected": 0})
            self.assertEqual(ev2[1]["sse"], {"active": 2, "limit": 2, "rejected": 0})

            # 上限超過時は拒否され rejected が加算される
            self.assertIsNone(hub.open_sse_stream())
            snap_full = hub.get_snapshot()
            self.assertEqual(snap_full["sse"], {"active": 2, "limit": 2, "rejected": 1})

            hub.close_sse_stream(sub1)
            snap_after = hub.get_snapshot()
            self.assertEqual(snap_after["sse"], {"active": 1, "limit": 2, "rejected": 1})
            hub.close_sse_stream(sub2)
        finally:
            hub.stop()


class _RawWsTestClient:
    """テスト用の最小 RFC 6455 クライアント (HTTP/TLS 両対応・生フレーム送受信可能)。"""

    def __init__(self, sock, initial_buf=b""):
        self.sock = sock
        self._buf = bytearray(initial_buf)

    @classmethod
    def connect(
        cls,
        port,
        path="/api/obs/hub/ws",
        *,
        headers=None,
        use_tls=False,
        host_header=None,
        include_ws_headers=True,
        timeout=3.0,
    ):
        raw = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        if use_tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            sock = ctx.wrap_socket(raw, server_hostname="localhost")
        else:
            sock = raw
        sock.settimeout(timeout)

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header or f'localhost:{port}'}",
        ]
        if include_ws_headers:
            req_lines.extend([
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {ws_key}",
                "Sec-WebSocket-Version: 13",
            ])
        for k, v in (headers or []):
            req_lines.append(f"{k}: {v}")
        sock.sendall(("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
        sep = buf.find(b"\r\n\r\n")
        if sep == -1:
            sock.close()
            raise AssertionError(f"incomplete HTTP response: {bytes(buf)!r}")
        head_text = bytes(buf[:sep]).decode("latin-1")
        rest = bytes(buf[sep + 4 :])
        lines = head_text.split("\r\n")
        status_code = int(lines[0].split(" ", 2)[1])
        resp_headers = {}
        for line in lines[1:]:
            if ":" in line:
                hk, hv = line.split(":", 1)
                resp_headers[hk.strip().lower()] = hv.strip()
        if status_code == 101:
            expected_accept = ws_server.compute_accept_key(ws_key)
            if resp_headers.get("sec-websocket-accept") != expected_accept:
                sock.close()
                raise AssertionError(f"Sec-WebSocket-Accept mismatch: {resp_headers}")
            return status_code, resp_headers, cls(sock, rest)
        # 非 101 応答は本文を読み切って返す
        body = bytearray(rest)
        if "content-length" in resp_headers:
            want = int(resp_headers["content-length"])
            while len(body) < want:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                body.extend(chunk)
        else:
            try:
                sock.settimeout(0.2)
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    body.extend(chunk)
            except (socket.timeout, TimeoutError, OSError):
                pass
        sock.close()
        return status_code, resp_headers, bytes(body)

    def send_raw_frame(self, opcode, payload=b"", *, fin=True, masked=True, override_len=None):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        data = bytes(payload)
        first = (0x80 if fin else 0x00) | (opcode & 0x0F)
        length = len(data) if override_len is None else int(override_len)
        hdr = bytearray([first])
        mbit = 0x80 if masked else 0x00
        if length < 126:
            hdr.append(mbit | length)
        elif length < 65536:
            hdr.append(mbit | 126)
            hdr.extend(struct.pack(">H", length))
        else:
            hdr.append(mbit | 127)
            hdr.extend(struct.pack(">Q", length))
        if masked:
            mask = os.urandom(4)
            hdr.extend(mask)
            body = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        else:
            body = data
        self.sock.sendall(bytes(hdr) + body)

    def send_json(self, obj):
        self.send_raw_frame(ws_server.OPCODE_TEXT, json.dumps(obj).encode("utf-8"), masked=True)

    def send_close(self, code=1000, reason=""):
        self.send_raw_frame(ws_server.OPCODE_CLOSE, struct.pack(">H", code) + reason.encode("utf-8"), masked=True)

    def _recv_exact(self, n, timeout=2.0):
        self.sock.settimeout(timeout)
        while len(self._buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise EOFError("EOF reading ws frame")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv_frame(self, timeout=2.0):
        hdr = self._recv_exact(2, timeout=timeout)
        fin = bool(hdr[0] & 0x80)
        opcode = hdr[0] & 0x0F
        masked = bool(hdr[1] & 0x80)
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._recv_exact(2, timeout=timeout))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._recv_exact(8, timeout=timeout))[0]
        payload = self._recv_exact(length, timeout=timeout) if length else b""
        return fin, opcode, masked, payload

    def recv_json_event(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.05, deadline - time.monotonic())
            fin, op, masked, payload = self.recv_frame(timeout=rem)
            assert fin and not masked
            if op == ws_server.OPCODE_PING:
                self.send_raw_frame(ws_server.OPCODE_PONG, payload, masked=True)
                continue
            if op == ws_server.OPCODE_TEXT:
                return json.loads(payload.decode("utf-8"))
            if op == ws_server.OPCODE_CLOSE:
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1005
                raise ws_server.WebSocketClosed(code, payload[2:].decode("utf-8", "replace") if len(payload) > 2 else "")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class TestObsHubWebSocketAndObservability(unittest.TestCase):
    """Issue #197: /api/obs/hub/ws 配信・2段階認証・セキュリティ・観測可能性・並行負荷の結合テスト。"""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self.api_token = "test-hub-ws-token-xyz-987654"
        self.obs_password = "obs-ws-test-password-secret"
        self.fake_obs = FakeObsWsServer(password=self.obs_password, current_scene="Starting")
        self.obs_port = self.fake_obs.start()

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "api_token": self.api_token,
                    "obs_ws_port": self.obs_port,
                    "obs_password": self.obs_password,
                },
                f,
            )

        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self._patches = [
            mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path),
            mock.patch.object(server_config, "read_env_local_obs_password", return_value=""),
            mock.patch.object(server_handler, "read_env_local_obs_password", return_value=""),
        ]
        for p in self._patches:
            p.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        self.hub = obs_hub.ObsHub(
            config_loader=server_config.load_twitch_config,
            config_status_getter=server_config.get_twitch_config_status,
            password_fallback_loader=lambda: "",
            connect_timeout=1.5,
            request_timeout=2.0,
            poll_interval=0.05,
            backoff_base=0.05,
            backoff_max=0.2,
            backoff_jitter=0.0,
            max_streams=12,
            sse_queue_max=4,
            log_stream=io.StringIO(),
        )
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))

        self._hub_patches = [
            mock.patch.object(obs_hub, "_HUB_INSTANCE", self.hub),
            mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True),
            mock.patch.object(server_handler, "_get_obs_hub_snapshot", self.hub.get_snapshot),
            mock.patch.object(server_handler, "_send_obs_hub_command", self.hub.send_command),
            mock.patch.object(server_handler, "_request_obs_hub_reconnect", self.hub.request_reconnect),
            mock.patch.object(server_handler, "_notify_obs_hub_config_changed", self.hub.notify_config_changed),
            mock.patch.object(server_handler, "_open_obs_hub_stream", self.hub.open_sse_stream),
            mock.patch.object(server_handler, "_close_obs_hub_stream", self.hub.close_sse_stream),
            mock.patch.object(server_handler, "_open_obs_hub_ws_stream", self.hub.open_ws_stream),
            mock.patch.object(server_handler, "_close_obs_hub_ws_stream", self.hub.close_ws_stream),
            mock.patch.object(server_handler, "_is_obs_hub_stopped", self.hub.is_stopped),
        ]
        for p in self._hub_patches:
            p.start()

        self.httpd = _SERVER_ENTRY.ResilientThreadingHTTPServer(
            ("127.0.0.1", 0), server_handler.UnifiedWidgetHandler
        )
        self.port = self.httpd.server_address[1]
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.http_thread.start()

    def tearDown(self):
        self.hub.stop()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.http_thread.join(timeout=3.0)
        self.fake_obs.stop()
        for p in reversed(self._hub_patches):
            p.stop()
        for p in reversed(self._patches):
            p.stop()
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        self.tmpdir.cleanup()

    def test_local_ws_snapshot_events_filter_and_overflow_resync(self):
        # 1. ローカル同一オリジンで即時 101 + snapshot 受信・イベントフィルタ検証
        st, _hdrs, client = _RawWsTestClient.connect(
            self.port,
            "/api/obs/hub/ws?events=scene_changed,custom_event,InputVolumeMeters",
            headers=[("Origin", f"http://localhost:{self.port}")],
        )
        self.assertEqual(st, 101)
        try:
            first = client.recv_json_event(timeout=2.0)
            self.assertEqual(first["event"], "snapshot")
            self.assertEqual(first["data"]["state"], "connected")
            self.assertEqual(first["data"]["current_program_scene"], "Starting")
            self.assertEqual(first["data"]["ws"]["active"], 1)

            # フィルタ対象外 (stream_state_changed) と除外対象 (InputVolumeMeters) は届かず scene_changed のみ届く
            self.fake_obs.emit_event("StreamStateChanged", {"outputActive": True, "outputState": "OBS_WEBSOCKET_OUTPUT_STARTED"})
            self.fake_obs.emit_event("InputVolumeMeters", {"inputs": []})
            self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "Live Main"})
            ev_scene = client.recv_json_event(timeout=2.0)
            self.assertEqual(ev_scene["event"], "scene_changed")
            self.assertEqual(ev_scene["data"]["scene_name"], "Live Main")

            # CustomEvent (UPDATE_TICKER) 配信
            self.fake_obs.emit_event("CustomEvent", {"type": "UPDATE_TICKER", "text": "WS配信OK"})
            ev_custom = client.recv_json_event(timeout=2.0)
            self.assertEqual(ev_custom["event"], "custom_event")
            self.assertEqual(ev_custom["data"]["event_data"]["text"], "WS配信OK")

            # キューあふれ (sse_queue_max=4) -> resync_required + snapshot 再送
            # _cond (RLock) 保持下で上限超過分を一括投入し、WS ポンプの競合に左右されない決定論的検証とする
            active_sub = next(iter(self.hub._ws_subscribers.values()))
            with active_sub._cond:
                for i in range(active_sub._max_queue_size + 1):
                    active_sub.enqueue("scene_changed", {"epoch": 1, "seq": 100 + i, "scene_name": f"Scene-{i}"})
            ev_resync = client.recv_json_event(timeout=2.0)
            self.assertEqual(ev_resync["event"], "resync_required")
            snap_after = client.recv_json_event(timeout=2.0)
            self.assertEqual(snap_after["event"], "snapshot")

            # クライアントから正常 Close -> Close 応答を受け取り ws.active が 0 へ戻る
            client.send_close(1000, "done")
            got_close = False
            close_deadline = time.monotonic() + 2.0
            while time.monotonic() < close_deadline:
                _, op, _, _ = client.recv_frame(timeout=1.5)
                if op == ws_server.OPCODE_CLOSE:
                    got_close = True
                    break
            self.assertTrue(got_close)
        finally:
            client.close()

        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_ws_security_rejects_query_token_bad_origins_and_bad_handshake_without_side_effects(self):
        # 1. クエリにトークン -> 400 明示拒否・ログにトークン非露出・副作用なし
        log_buf = io.StringIO()
        with mock.patch.object(sys, "stderr", log_buf):
            st, _h, _b = _RawWsTestClient.connect(
                self.port,
                f"/api/obs/hub/ws?token={self.api_token}",
            )
        self.assertEqual(st, 400)
        self.assertNotIn(self.api_token, log_buf.getvalue())
        self.assertEqual(self.hub.active_ws_stream_count(), 0)

        st2, _h, _b = _RawWsTestClient.connect(
            self.port,
            f"/api/obs/hub/ws?api_token={self.api_token}",
        )
        self.assertEqual(st2, 400)

        # 2. Origin: null -> 403
        st_null, _h, _b = _RawWsTestClient.connect(
            self.port, "/api/obs/hub/ws", headers=[("Origin", "null")]
        )
        self.assertEqual(st_null, 403)

        # 3. 越境 Origin -> 403
        st_evil, _h, _b = _RawWsTestClient.connect(
            self.port, "/api/obs/hub/ws", headers=[("Origin", "https://evil.example")]
        )
        self.assertEqual(st_evil, 403)

        # 4. 多値 Origin ヘッダ (正当 + 不正混在) -> 403 全件検査
        st_multi, _h, _b = _RawWsTestClient.connect(
            self.port,
            "/api/obs/hub/ws",
            headers=[
                ("Origin", f"http://localhost:{self.port}"),
                ("Origin", "https://evil.example"),
            ],
        )
        self.assertEqual(st_multi, 403)

        # 5. 不正ハンドシェイク (Upgrade 欠落) -> 400
        st_bad_hs, _h, _b = _RawWsTestClient.connect(
            self.port, "/api/obs/hub/ws", include_ws_headers=False
        )
        self.assertEqual(st_bad_hs, 400)
        self.assertEqual(self.hub.active_ws_stream_count(), 0)

    def test_ws_lan_first_message_auth_success_reject_timeout_and_zero_side_effects(self):
        # 非ローカル (LAN) 接続を模擬: _client_is_local() = False
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            # 1. 不正トークン -> Close 4001・snapshot 未送信・購読登録なし
            st, _h, bad_cli = _RawWsTestClient.connect(
                self.port,
                "/api/obs/hub/ws",
                headers=[("Origin", f"http://localhost:{self.port}")],
            )
            self.assertEqual(st, 101)
            try:
                bad_cli.send_json({"type": "auth", "token": "wrong-token"})
                _, op, _, payload = bad_cli.recv_frame(timeout=2.0)
                self.assertEqual(op, ws_server.OPCODE_CLOSE)
                self.assertEqual(struct.unpack(">H", payload[:2])[0], 4001)
            finally:
                bad_cli.close()
            self.assertEqual(self.hub.active_ws_stream_count(), 0)

            # 2. 不正 JSON -> Close 4001・副作用なし
            st, _h, bad_json = _RawWsTestClient.connect(
                self.port,
                "/api/obs/hub/ws",
                headers=[("Origin", f"http://localhost:{self.port}")],
            )
            self.assertEqual(st, 101)
            try:
                bad_json.send_raw_frame(ws_server.OPCODE_TEXT, b"not-json{", masked=True)
                _, op, _, payload = bad_json.recv_frame(timeout=2.0)
                self.assertEqual(op, ws_server.OPCODE_CLOSE)
                self.assertEqual(struct.unpack(">H", payload[:2])[0], 4001)
            finally:
                bad_json.close()
            self.assertEqual(self.hub.active_ws_stream_count(), 0)

            # 3. 認証タイムアウト -> Close 4001・副作用なし
            with mock.patch.object(server_handler, "_OBS_HUB_WS_AUTH_TIMEOUT_SEC", 0.2):
                st, _h, to_cli = _RawWsTestClient.connect(
                    self.port,
                    "/api/obs/hub/ws",
                    headers=[("Origin", f"http://localhost:{self.port}")],
                )
                self.assertEqual(st, 101)
                try:
                    _, op, _, payload = to_cli.recv_frame(timeout=2.0)
                    self.assertEqual(op, ws_server.OPCODE_CLOSE)
                    self.assertEqual(struct.unpack(">H", payload[:2])[0], 4001)
                finally:
                    to_cli.close()
            self.assertEqual(self.hub.active_ws_stream_count(), 0)

            # 4. 正当トークン -> 認証成功・snapshot 受信・イベント配信
            st, _h, ok_cli = _RawWsTestClient.connect(
                self.port,
                "/api/obs/hub/ws",
                headers=[("Origin", f"http://localhost:{self.port}")],
            )
            self.assertEqual(st, 101)
            try:
                ok_cli.send_json({"type": "auth", "token": self.api_token})
                snap_ev = ok_cli.recv_json_event(timeout=2.0)
                self.assertEqual(snap_ev["event"], "snapshot")
                self.assertEqual(snap_ev["data"]["state"], "connected")
                self.assertEqual(self.hub.active_ws_stream_count(), 1)
                ok_cli.send_close(1000, "bye")
            finally:
                ok_cli.close()
            self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_ws_unmasked_1002_and_oversized_1009_and_ping_timeout_and_hub_stop(self):
        # 1. 未マスクフレーム -> Close 1002・カウンタ解放
        st, _h, cli1 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        self.assertEqual(st, 101)
        try:
            self.assertEqual(cli1.recv_json_event(timeout=2.0)["event"], "snapshot")
            cli1.send_raw_frame(ws_server.OPCODE_TEXT, b"unmasked", masked=False)
            _, op, _, payload = cli1.recv_frame(timeout=2.0)
            self.assertEqual(op, ws_server.OPCODE_CLOSE)
            self.assertEqual(struct.unpack(">H", payload[:2])[0], 1002)
        finally:
            cli1.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

        # 2. 64 KiB 超過フレーム -> Close 1009・カウンタ解放
        st, _h, cli2 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        self.assertEqual(st, 101)
        try:
            self.assertEqual(cli2.recv_json_event(timeout=2.0)["event"], "snapshot")
            cli2.send_raw_frame(ws_server.OPCODE_TEXT, b"", masked=True, override_len=64 * 1024 + 1)
            _, op, _, payload = cli2.recv_frame(timeout=2.0)
            self.assertEqual(op, ws_server.OPCODE_CLOSE)
            self.assertEqual(struct.unpack(">H", payload[:2])[0], 1009)
        finally:
            cli2.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

        # 3. サーバー Ping 心拍と Pong 未応答による片方向断 (half-open) 自動切断
        with mock.patch.object(server_handler, "_OBS_HUB_HEARTBEAT_SEC", 0.06), mock.patch.object(
            server_handler, "_OBS_HUB_WS_MAX_MISSED_PONGS", 2
        ):
            st, _h, cli3 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
            self.assertEqual(st, 101)
            try:
                self.assertEqual(cli3.recv_json_event(timeout=2.0)["event"], "snapshot")
                # Pong を返さずに待機 -> 2 回 Ping 後に Close 1001 が届く
                pings = 0
                close_code = None
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    _, op, _, payload = cli3.recv_frame(timeout=1.0)
                    if op == ws_server.OPCODE_PING:
                        pings += 1
                    elif op == ws_server.OPCODE_CLOSE:
                        close_code = struct.unpack(">H", payload[:2])[0]
                        break
                self.assertGreaterEqual(pings, 2)
                self.assertEqual(close_code, 1001)
            finally:
                cli3.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_ws_stream_limit_local_503_and_lan_1013_and_rejected_counter(self):
        # 上限を 2 に絞ってローカル HTTP 503 と LAN WS 1013 の双方を検証
        self.hub._max_streams = 2
        st1, _h, c1 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        st2, _h, c2 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        self.assertEqual(st1, 101)
        self.assertEqual(st2, 101)
        try:
            self.assertEqual(c1.recv_json_event()["event"], "snapshot")
            self.assertEqual(c2.recv_json_event()["event"], "snapshot")

            # ローカル 3 本目 -> HTTP 503 + Retry-After + ws.rejected 加算
            st3, hdrs3, _b3 = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
            self.assertEqual(st3, 503)
            self.assertEqual(hdrs3.get("retry-after"), "2")
            self.assertEqual(self.hub.get_snapshot()["ws"]["rejected"], 1)

            # LAN 3 本目 (first-message auth 後) -> WS Close 1013 + ws.rejected 加算
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st4, _h4, c4 = _RawWsTestClient.connect(
                    self.port,
                    "/api/obs/hub/ws",
                    headers=[("Origin", f"http://localhost:{self.port}")],
                )
                self.assertEqual(st4, 101)
                try:
                    c4.send_json({"type": "auth", "token": self.api_token})
                    _, op, _, payload = c4.recv_frame(timeout=2.0)
                    self.assertEqual(op, ws_server.OPCODE_CLOSE)
                    self.assertEqual(struct.unpack(">H", payload[:2])[0], 1013)
                finally:
                    c4.close()
            self.assertEqual(self.hub.get_snapshot()["ws"]["rejected"], 2)
        finally:
            c1.close()
            c2.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_ws_over_tls_wss_endpoint_and_first_message_auth(self):
        # TLS (:8443 相当) での wss:// ハンドシェイク・first-message auth・イベント受信を実通信で検証
        openssl = shutil.which("openssl")
        if not openssl:
            self.skipTest("openssl binary not available")
        cert_path = os.path.join(self.tmpdir.name, "cert.pem")
        key_path = os.path.join(self.tmpdir.name, "key.pem")
        subprocess.run(
            [
                openssl,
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
                "/CN=localhost",
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        tls_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_ctx.load_cert_chain(cert_path, key_path)
        tls_httpd = _SERVER_ENTRY.ResilientThreadingHTTPServer(
            ("127.0.0.1", 0), server_handler.UnifiedWidgetHandler
        )
        tls_httpd.socket = tls_ctx.wrap_socket(tls_httpd.socket, server_side=True, do_handshake_on_connect=False)
        tls_httpd.is_tls_server = True
        tls_port = tls_httpd.server_address[1]
        tls_thread = threading.Thread(target=tls_httpd.serve_forever, daemon=True)
        tls_thread.start()
        try:
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _h, wss_cli = _RawWsTestClient.connect(
                    tls_port,
                    "/api/obs/hub/ws",
                    headers=[("Origin", f"https://localhost:{tls_port}")],
                    use_tls=True,
                )
                self.assertEqual(st, 101)
                try:
                    wss_cli.send_json({"type": "auth", "token": self.api_token})
                    ev = wss_cli.recv_json_event(timeout=2.0)
                    self.assertEqual(ev["event"], "snapshot")
                    self.assertEqual(ev["data"]["state"], "connected")
                    self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "TLS-Scene"})
                    ev2 = wss_cli.recv_json_event(timeout=2.0)
                    self.assertEqual(ev2["event"], "scene_changed")
                    self.assertEqual(ev2["data"]["scene_name"], "TLS-Scene")
                    wss_cli.send_close(1000, "bye")
                finally:
                    wss_cli.close()
            self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))
        finally:
            tls_httpd.shutdown()
            tls_httpd.server_close()
            tls_thread.join(timeout=3.0)

    def test_observability_streams_integrated_in_hub_state_and_phase3_boundaries(self):
        # 1. GET /api/config は obs_hub_enabled を含まず、obs_password は維持する (keyboard / jimakuChan 境界)
        st_cfg, _h, body_cfg = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st_cfg, 200)
        cfg_json = json.loads(body_cfg.decode("utf-8"))
        self.assertNotIn("obs_hub_enabled", cfg_json)
        self.assertIn("obs_password", cfg_json)

        # 2. /api/config の遅延・エラーカウントが実際に加算されることを確認 (監査観点 5: 死蔵経路禁止)
        before_state = json.loads(_http_request(self.port, "GET", "/api/obs/hub/state")[2].decode("utf-8"))
        before_cfg = before_state["server"]["config_requests"]
        self.assertGreaterEqual(before_cfg["total"], 1)

        with mock.patch.object(server_handler, "_CONFIG_SLOW_THRESHOLD_MS", 0.0):
            st_slow, _h, _b = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_slow, 200)

        with mock.patch.object(server_handler, "load_twitch_config", side_effect=RuntimeError("boom")):
            st_err, _h, _b = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st_err, 500)

        # 3. WS 1 本接続中の状態で GET /api/obs/hub/state のメトリクスを検証 (obs_ws_tunnels 廃止)
        st_ws, _h, cli = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        self.assertEqual(st_ws, 101)
        try:
            self.assertEqual(cli.recv_json_event()["event"], "snapshot")
            st_state, _h, body_state = _http_request(self.port, "GET", "/api/obs/hub/state")
            self.assertEqual(st_state, 200)
            state = json.loads(body_state.decode("utf-8"))

            # 系統 1: Hub 配信接続数 (ws / sse)
            self.assertEqual(state["ws"]["active"], 1)
            self.assertEqual(state["ws"]["limit"], 12)
            self.assertEqual(state["sse"]["active"], 0)
            self.assertEqual(state["sse"]["limit"], 12)

            # 系統 2: OBS WS セッション (obs_ws_tunnels は Phase 3 で削除)
            self.assertIs(state["obs"]["connected"], True)
            self.assertIsInstance(state["obs"]["reconnect_attempts"], int)
            self.assertNotIn("obs_ws_tunnels", state)

            # 系統 3: サーバー HTTP スロット / スレッド数
            slots = state["server"]["http_slots"]
            self.assertGreaterEqual(slots["active"], 2)  # WS 1 本 + この /api/obs/hub/state 自身
            self.assertEqual(slots["limit"], _SERVER_ENTRY.ResilientThreadingHTTPServer.MAX_CONCURRENT_REQUESTS)
            self.assertEqual(slots["rejected"], 0)
            self.assertGreater(state["server"]["active_threads"], 0)

            # 系統 4: /api/config 失敗・遅延メトリクス
            cfg_m = state["server"]["config_requests"]
            self.assertGreaterEqual(cfg_m["total"], before_cfg["total"] + 2)
            self.assertGreaterEqual(cfg_m["slow"], before_cfg["slow"] + 1)
            self.assertGreaterEqual(cfg_m["errors"], before_cfg["errors"] + 1)
            self.assertIsNotNone(cfg_m["last_error_at"])
        finally:
            cli.close()

        # 4. /obs-ws は Phase 3 で撤去済みのため 404 を返す
        self.httpd.is_tls_server = True
        try:
            st_tun, _h, _b = _RawWsTestClient.connect(
                self.port,
                "/obs-ws",
                headers=[("Origin", f"https://localhost:{self.port}")],
            )
            self.assertEqual(st_tun, 404)
        finally:
            self.httpd.is_tls_server = False

        # 5. T7: 移行済み 6 HTML から CDN / obs-client.js が削除され、keyboard.html には残存していること
        removed_htmls = (
            "ChatCanvas/overlay.html",
            "ChatCanvas/pad.html",
            "CommentViewer/index.html",
            "KeyboardVisualizer/viewer.html",
            "Ticker/info.html",
            "WebCanvas/overlay.html",
        )
        for rel in removed_htmls:
            with open(os.path.join(REPO_ROOT, rel), "r", encoding="utf-8") as f:
                html_text = f.read()
            self.assertNotIn("obs-websocket-js", html_text, rel)
            self.assertNotIn("obs-client.js", html_text, rel)
        with open(os.path.join(REPO_ROOT, "KeyboardVisualizer", "keyboard.html"), "r", encoding="utf-8") as f:
            kb_html = f.read()
        self.assertIn("obs-websocket-js", kb_html)
        self.assertIn("obs-client.js", kb_html)

        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_concurrency_stress_6_ws_3_sse_and_config_burst(self):
        # Best Effort: WS 6 本 + SSE 3 本 + 同時 /api/config 連打でハング・スロット枯渇が起きないこと
        ws_clients = []
        sse_conns = []
        try:
            for _ in range(6):
                st, _h, cli = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
                self.assertEqual(st, 101)
                self.assertEqual(cli.recv_json_event(timeout=2.0)["event"], "snapshot")
                ws_clients.append(cli)

            for _ in range(3):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
                conn.request("GET", "/api/obs/hub/stream")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                # 初回 snapshot 行を読む
                line = resp.fp.readline()
                self.assertTrue(line.startswith(b"event:"))
                sse_conns.append((conn, resp))

            # 全接続維持中に /api/config を 20 本並行連打
            results = []
            errors = []

            def _hit_config():
                try:
                    st, _h, b = _http_request(self.port, "GET", "/api/config")
                    results.append((st, json.loads(b.decode("utf-8"))["status"]))
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_hit_config) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 20)
            self.assertTrue(all(st == 200 and s == "ok" for st, s in results))

            # 状態 API でも 6 WS + 3 SSE が正確に観測できる
            st_state, _h, b_state = _http_request(self.port, "GET", "/api/obs/hub/state")
            self.assertEqual(st_state, 200)
            state = json.loads(b_state.decode("utf-8"))
            self.assertEqual(state["ws"]["active"], 6)
            self.assertEqual(state["sse"]["active"], 3)
            self.assertEqual(state["server"]["http_slots"]["rejected"], 0)
        finally:
            for cli in ws_clients:
                try:
                    cli.send_close(1000, "done")
                except OSError:
                    pass
                cli.close()
            for conn, resp in sse_conns:
                try:
                    resp.close()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
            # SSE ハンドラの peer close 検知を即座に促すため軽量イベントを 2 回流す（TCP RST→BrokenPipe）
            self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "AfterStress1"})
            time.sleep(0.05)
            self.fake_obs.emit_event("CurrentProgramSceneChanged", {"sceneName": "AfterStress2"})

        # クローズ後は WS / SSE / HTTP スロットがすべて 0 に解放されること
        self.assertTrue(
            _wait_until(
                lambda: self.hub.active_ws_stream_count() == 0
                and self.hub.active_sse_stream_count() == 0
                and self.httpd.get_http_slot_metrics()["active"] == 0,
                timeout=3.0,
            )
        )

    def test_hub_stop_closes_active_ws_streams_symmetrically(self):
        # 監査観点 2: ObsHub.stop() 時に接続中の WS へ Close 1001 を返してカウンタ解放すること
        st, _h, cli = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
        self.assertEqual(st, 101)
        try:
            self.assertEqual(cli.recv_json_event(timeout=2.0)["event"], "snapshot")
            self.assertEqual(self.hub.active_ws_stream_count(), 1)
            self.hub.stop()
            _, op, _, payload = cli.recv_frame(timeout=2.0)
            self.assertEqual(op, ws_server.OPCODE_CLOSE)
            self.assertEqual(struct.unpack(">H", payload[:2])[0], 1001)
        finally:
            cli.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    def test_ws_incomplete_frame_waits_in_select_without_busy_loop(self):
        # Audit R1 回帰テスト: 不完全フレーム (先頭 2 バイトのみ) 滞留時に CPU ビジーループせず
        # select.select 待機へ落ち、残りバイト到着後に正常にフレーム処理・切断できること
        orig_recv = ws_server.WebSocketConnection.recv_message
        orig_select = server_handler.select.select
        counts = {"recv": 0, "select": 0}
        counting_active = threading.Event()

        def _spy_recv(conn_self, timeout=None):
            if counting_active.is_set():
                counts["recv"] += 1
            return orig_recv(conn_self, timeout=timeout)

        def _spy_select(rlist, wlist, xlist, timeout=None):
            if counting_active.is_set():
                counts["select"] += 1
            return orig_select(rlist, wlist, xlist, timeout)

        with (
            mock.patch.object(ws_server.WebSocketConnection, "recv_message", _spy_recv),
            mock.patch.object(server_handler.select, "select", _spy_select),
        ):
            st, _h, cli = _RawWsTestClient.connect(self.port, "/api/obs/hub/ws")
            self.assertEqual(st, 101)
            try:
                self.assertEqual(cli.recv_json_event(timeout=2.0)["event"], "snapshot")

                # マスク付き Ping フレーム (ペイロード b"split") を生成し、先頭 2 バイトのみ送信
                payload = b"split"
                mask = b"\x12\x34\x56\x78"
                masked_payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                full_ping = bytes([0x80 | ws_server.OPCODE_PING, 0x80 | len(payload)]) + mask + masked_payload

                counting_active.set()
                cli.sock.sendall(full_ping[:2])
                time.sleep(0.15)
                recv_during_wait = counts["recv"]
                select_during_wait = counts["select"]
                counting_active.clear()

                # ビジーループしていれば 150ms で数千〜数万回回るが、select 待機していれば数回以下に収まる
                self.assertGreaterEqual(select_during_wait, 1)
                self.assertLess(
                    recv_during_wait,
                    20,
                    f"expected bounded recv_message calls during incomplete frame wait, got {recv_during_wait}",
                )

                # 残りバイトを送信すると Ping に対する Pong が返り、その後正常切断できること
                cli.sock.sendall(full_ping[2:])
                _fin, op, _masked, pong_payload = cli.recv_frame(timeout=2.0)
                self.assertEqual(op, ws_server.OPCODE_PONG)
                self.assertEqual(pong_payload, payload)

                cli.send_close(1000, "done")
                _fin2, op2, _masked2, close_payload = cli.recv_frame(timeout=2.0)
                self.assertEqual(op2, ws_server.OPCODE_CLOSE)
                self.assertEqual(struct.unpack(">H", close_payload[:2])[0], 1000)
            finally:
                cli.close()
        self.assertTrue(_wait_until(lambda: self.hub.active_ws_stream_count() == 0, timeout=2.0))

    # -- Phase 2c-Public: RequestBatch / batch API / screenshot API / obs_event --
    def test_obs_ws_request_batch_op8_op9(self):
        from server.obs_ws import (
            ObsWebSocketClient,
            REQUEST_BATCH_EXECUTION_SERIAL_FRAME,
        )

        def handler(req_type, req_data, _conn, _srv):
            if req_type == "GetSceneItemEnabled":
                if req_data.get("sceneItemId") == 99:
                    return False, 600, {}
                return True, 100, {"sceneItemEnabled": True}
            if req_type == "SetSceneItemEnabled":
                return True, 100, {"updated": True}
            return None

        self.fake_obs.request_handler = handler
        with ObsWebSocketClient(
            host="127.0.0.1",
            port=self.fake_obs.port,
            password=self.fake_obs.password,
            timeout=3.0,
        ) as cli:
            res = cli.request_batch(
                [
                    {"requestType": "GetSceneItemEnabled", "requestData": {"sceneName": "Main", "sceneItemId": 1}},
                    {"requestType": "GetSceneItemEnabled", "requestData": {"sceneName": "Main", "sceneItemId": 99}},
                    {"requestType": "SetSceneItemEnabled", "requestData": {"sceneName": "Main", "sceneItemId": 1, "sceneItemEnabled": False}},
                ],
                halt_on_failure=True,
                execution_type=REQUEST_BATCH_EXECUTION_SERIAL_FRAME,
            )
            self.assertEqual(len(res), 2)
            self.assertTrue(res[0]["requestStatus"]["result"])
            self.assertFalse(res[1]["requestStatus"]["result"])
            self.assertEqual(res[1]["requestStatus"]["code"], 600)

            with self.assertRaises(ValueError):
                cli.request_batch([])
            with self.assertRaises(ValueError):
                cli.request_batch([{"requestType": "GetStats"}], execution_type=True)
            with self.assertRaises(ValueError):
                cli.request_batch([{"requestType": "GetStats"}], execution_type=99)

        self.assertEqual(len(self.fake_obs.received_batches), 1)
        self.assertEqual(self.fake_obs.received_batches[0]["executionType"], REQUEST_BATCH_EXECUTION_SERIAL_FRAME)
        self.assertTrue(self.fake_obs.received_batches[0]["haltOnFailure"])

    def test_hub_batch_api_whitelist_limits_auth_and_error_classification(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))

        def cmd_handler(req_type, req_data, _conn, _srv):
            if req_type == "GetSceneItemEnabled":
                if req_data.get("fail") == "transient":
                    return False, 207, {}
                if req_data.get("fail") == "permanent":
                    return False, 600, {}
                return True, 100, {"sceneItemEnabled": True}
            if req_type == "SetSceneItemEnabled":
                return True, 100, {"set": req_data.get("sceneItemEnabled")}
            if req_type == "SetInputVolume":
                return True, 100, {"db": req_data.get("inputVolumeDb")}
            if req_type == "SetInputMute":
                return True, 100, {"muted": req_data.get("inputMuted")}
            if req_type == "GetInputList":
                return True, 100, {"inputs": [{"inputName": "Mic"}]}
            return None

        self.fake_obs.request_handler = cmd_handler
        self.fake_obs.received_batches.clear()
        self.fake_obs.received_requests.clear()

        # 1. 正常系: 複数コマンドのバッチ実行 + 個別項目の一時/恒久エラー分類
        st, _, raw = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/batch",
            body={
                "requests": [
                    {"request_type": "GetInputList"},
                    {"request_type": "GetSceneItemEnabled", "request_data": {"fail": "transient"}},
                    {"request_type": "GetSceneItemEnabled", "request_data": {"fail": "permanent"}},
                    {"request_type": "SetSceneItemEnabled", "request_data": {"sceneItemEnabled": True}},
                ],
                "halt_on_failure": False,
                "execution_type": 0,
            },
        )
        self.assertEqual(st, 200, raw)
        payload = json.loads(raw.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["results"]), 4)
        self.assertTrue(payload["results"][0]["ok"])
        self.assertEqual(payload["results"][0]["data"], {"inputs": [{"inputName": "Mic"}]})
        self.assertFalse(payload["results"][1]["ok"])
        self.assertEqual(payload["results"][1]["error"]["category"], "obs_transient")
        self.assertTrue(payload["results"][1]["error"]["retryable"])
        self.assertFalse(payload["results"][2]["ok"])
        self.assertEqual(payload["results"][2]["error"]["category"], "obs_permanent")
        self.assertFalse(payload["results"][2]["error"]["retryable"])
        self.assertTrue(payload["results"][3]["ok"])
        self.assertEqual(len(self.fake_obs.received_batches), 1)

        # 2. halt_on_failure=True
        st, _, raw = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/batch",
            body={
                "requests": [
                    {"request_type": "GetSceneItemEnabled", "request_data": {"fail": "permanent"}},
                    {"request_type": "SetInputMute", "request_data": {"inputMuted": True}},
                ],
                "halt_on_failure": True,
            },
        )
        self.assertEqual(st, 200, raw)
        self.assertEqual(len(json.loads(raw.decode("utf-8"))["results"]), 1)

        # 3. ホワイトリスト外要素が 1 件でも含まれる場合は全体 403・副作用ゼロ (T7)
        batches_before = len(self.fake_obs.received_batches)
        reqs_before = len(self.fake_obs.received_requests)
        for bad_type in ("GetSourceScreenshot", "SetInputSettings", "OpenInputPropertiesDialog"):
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/batch",
                body={
                    "requests": [
                        {"request_type": "GetInputList"},
                        {"request_type": bad_type},
                    ],
                },
            )
            self.assertEqual(st, 403, f"expected 403 for {bad_type}, got {st}: {raw}")
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["category"], "forbidden_command")
        self.assertEqual(len(self.fake_obs.received_batches), batches_before)
        self.assertEqual(len(self.fake_obs.received_requests), reqs_before)

        # 4. 入力検証 (400 / 415) — すべて副作用ゼロ
        too_many = [{"request_type": "GetInputList"} for _ in range(obs_hub.MAX_HUB_BATCH_REQUESTS + 1)]
        for bad_body in (
            {"requests": []},
            {"requests": "not-a-list"},
            {"requests": too_many},
            {"requests": [{"request_type": "GetInputList"}], "halt_on_failure": "true"},
            {"requests": [{"request_type": "GetInputList"}], "execution_type": True},
            {"requests": [{"request_type": "GetInputList"}], "execution_type": 99},
            {"requests": [{"request_type": "GetInputList", "request_data": ["bad"]}]},
            {"requests": [{"request_type": "   "}]},
            {"requests": [{"request_type": "GetInputList"}], "timeout_ms": False},
        ):
            st, _, _ = _http_request(self.port, "POST", "/api/obs/hub/batch", body=bad_body)
            self.assertEqual(st, 400, f"expected 400 for {bad_body}")
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/batch",
            body=b"requests=x",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(st, 415)
        self.assertEqual(len(self.fake_obs.received_batches), batches_before)

        # 5. 認可 / 多値 Origin / null Origin 境界 (403, 副作用ゼロ)
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/batch",
                body={"requests": [{"request_type": "GetInputList"}]},
            )
            self.assertEqual(st, 403)
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/batch",
            body={"requests": [{"request_type": "GetInputList"}]},
            headers={"Origin": "null"},
        )
        self.assertEqual(st, 403)
        st, _, _ = _http_request(
            self.port,
            "POST",
            "/api/obs/hub/batch",
            body={"requests": [{"request_type": "GetInputList"}]},
            headers=[
                ("Origin", f"http://127.0.0.1:{self.port}"),
                ("Origin", "https://evil.example"),
            ],
        )
        self.assertEqual(st, 403)
        self.assertEqual(len(self.fake_obs.received_batches), batches_before)

        # 6. ST-2: config_corrupt 時は 503・副作用ゼロ
        with mock.patch.object(self.hub, "_config_status_getter", return_value={"status": "corrupt"}):
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/obs/hub/batch",
                body={"requests": [{"request_type": "GetInputList"}]},
            )
            self.assertEqual(st, 503)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["category"], "config_corrupt")
        self.assertEqual(len(self.fake_obs.received_batches), batches_before)

    def test_obs_screenshot_api_validation_clamp_auth_concurrency_and_isolation(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))
        hub_epoch_before = self.hub.get_snapshot()["epoch"]

        seen_payloads = []
        hold_event = threading.Event()
        entered_lock = threading.Lock()
        entered_count = [0]

        def ss_handler(req_type, req_data, _conn, _srv):
            if req_type == "GetSourceScreenshot":
                seen_payloads.append(dict(req_data))
                src = req_data.get("sourceName")
                if src == "SLOW":
                    with entered_lock:
                        entered_count[0] += 1
                    hold_event.wait(timeout=3.0)
                    return True, 100, {"imageData": "data:image/jpeg;base64,SLOW"}
                if src == "TRANSIENT":
                    return False, 207, {}
                if src == "MISSING":
                    return False, 600, {}
                return True, 100, {"imageData": "data:image/jpeg;base64,OK=="}
            return None

        self.fake_obs.request_handler = ss_handler
        cfg_data = {
            "obs_ws_port": self.obs_port,
            "obs_password": self.obs_password,
        }
        cfg_status = {"status": "ok"}
        orig_load = server_handler.load_twitch_config
        orig_status = server_handler.get_twitch_config_status
        server_handler.load_twitch_config = lambda: dict(cfg_data)
        server_handler.get_twitch_config_status = lambda: dict(cfg_status)
        try:
            # 1. 正常系 + 上限クランプ (Hub セッションを邪魔しない)
            st, _, raw = _http_request(
                self.port,
                "POST",
                "/api/obs/screenshot",
                body={
                    "source_name": " GameCapture ",
                    "image_format": " PNG ",
                    "image_width": 9999,
                    "image_height": 5000,
                    "image_compression_quality": 250,
                },
            )
            self.assertEqual(st, 200, raw)
            payload = json.loads(raw.decode("utf-8"))
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["image_format"], "png")
            self.assertEqual(payload["image_data"], "data:image/jpeg;base64,OK==")
            self.assertEqual(
                seen_payloads[-1],
                {
                    "sourceName": "GameCapture",
                    "imageFormat": "png",
                    "imageWidth": 1920,
                    "imageHeight": 1080,
                    "imageCompressionQuality": 100,
                },
            )
            self.assertEqual(self.hub.get_snapshot()["epoch"], hub_epoch_before)

            # 2. OBS 一時/恒久エラー分類 (T6)
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/screenshot", body={"source_name": "TRANSIENT"}
            )
            self.assertEqual(st, 200)
            self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["category"], "obs_transient")

            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/screenshot", body={"source_name": "MISSING"}
            )
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["category"], "obs_permanent")

            # 3. 入力境界 (400) / 認可・多値 Origin (403) / config_corrupt (503) — すべて OBS 未接続
            connects_before = self.fake_obs.connect_count
            for bad_body in (
                {},
                {"source_name": "   "},
                {"source_name": "Main", "image_format": "webp"},
                {"source_name": "Main", "image_width": True},
                {"source_name": "Main", "image_width": 0},
                {"source_name": "Main", "image_height": -10},
                {"source_name": "Main", "image_compression_quality": False},
                {"source_name": "Main", "timeout_ms": "fast"},
            ):
                st, _, _ = _http_request(self.port, "POST", "/api/obs/screenshot", body=bad_body)
                self.assertEqual(st, 400, f"expected 400 for {bad_body}")

            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, _ = _http_request(
                    self.port, "POST", "/api/obs/screenshot", body={"source_name": "Main"}
                )
                self.assertEqual(st, 403)
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/obs/screenshot",
                body={"source_name": "Main"},
                headers={"Origin": "null"},
            )
            self.assertEqual(st, 403)
            st, _, _ = _http_request(
                self.port,
                "POST",
                "/api/obs/screenshot",
                body={"source_name": "Main"},
                headers=[
                    ("Origin", f"http://127.0.0.1:{self.port}"),
                    ("Origin", "https://evil.example"),
                ],
            )
            self.assertEqual(st, 403)

            cfg_status["status"] = "corrupt"
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/screenshot", body={"source_name": "Main"}
            )
            self.assertEqual(st, 503)
            self.assertEqual(json.loads(raw.decode("utf-8"))["error"]["category"], "config_corrupt")
            cfg_status["status"] = "ok"
            self.assertEqual(self.fake_obs.connect_count, connects_before)

            # 4. 同時実行制限 (最大 2 並列 -> 3 件目は 429 Retry-After: 1)
            results_slow = []

            def _worker():
                results_slow.append(
                    _http_request(self.port, "POST", "/api/obs/screenshot", body={"source_name": "SLOW"})
                )

            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            t1.start()
            t2.start()
            self.assertTrue(_wait_until(lambda: entered_count[0] == 2, timeout=2.0))
            st3, hdr3, raw3 = _http_request(
                self.port, "POST", "/api/obs/screenshot", body={"source_name": "Main"}
            )
            self.assertEqual(st3, 429, raw3)
            self.assertEqual(hdr3.get("retry-after"), "1")
            hold_event.set()
            t1.join(timeout=3.0)
            t2.join(timeout=3.0)
            self.assertEqual([r[0] for r in results_slow], [200, 200])
        finally:
            hold_event.set()
            server_handler.load_twitch_config = orig_load
            server_handler.get_twitch_config_status = orig_status

    def test_ws_and_sse_events_query_subscribes_obs_event(self):
        self.hub.start()
        self.assertTrue(_wait_until(lambda: self.hub.get_snapshot()["state"] == "connected", timeout=3.0))

        # WebSocket: events=SceneItemEnableStateChanged
        st_ws, _h, ws_cli = _RawWsTestClient.connect(
            self.port, "/api/obs/hub/ws?events=SceneItemEnableStateChanged"
        )
        self.assertEqual(st_ws, 101)

        # SSE: events=SceneItemEnableStateChanged
        sse_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        sse_conn.request("GET", "/api/obs/hub/stream?events=SceneItemEnableStateChanged")
        sse_resp = sse_conn.getresponse()
        self.assertEqual(sse_resp.status, 200)
        try:
            self.assertEqual(ws_cli.recv_json_event(timeout=2.0)["event"], "snapshot")
            # 無関係な obs_event はフィルタされ、対象イベントのみ届くこと
            self.fake_obs.emit_event("InputMuteStateChanged", {"inputName": "Mic", "inputMuted": True})
            self.fake_obs.emit_event(
                "SceneItemEnableStateChanged",
                {"sceneName": "Main", "sceneItemId": 7, "sceneItemEnabled": False},
            )
            ws_ev = ws_cli.recv_json_event(timeout=2.0)
            self.assertEqual(ws_ev["event"], "obs_event")
            self.assertEqual(ws_ev["data"]["event_type"], "SceneItemEnableStateChanged")
            self.assertEqual(ws_ev["data"]["event_data"]["sceneItemId"], 7)

            sse_events = _read_sse_events(sse_conn, sse_resp, count=2, timeout=2.0)
            self.assertEqual(sse_events[0][0], "snapshot")
            self.assertEqual(sse_events[1][0], "obs_event")
            self.assertEqual(sse_events[1][1]["event_type"], "SceneItemEnableStateChanged")
            self.assertEqual(sse_events[1][1]["event_data"]["sceneItemId"], 7)
        finally:
            ws_cli.close()
            sse_conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
