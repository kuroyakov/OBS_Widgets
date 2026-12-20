#!/usr/bin/env python3
"""
Issue #205 Phase 2b-Public: サーバー側モジュールの OBS Hub 共有化テスト

カバー範囲:
- server/obs_hub.py 公開ヘルパー露出:
  - send_obs_hub_request / subscribe_obs_hub / unsubscribe_obs_hub / is_obs_hub_running
  - HubObsClientAdapter (close は共有 Hub を閉じない、EXCLUDED_HUB_REQUESTS 拒否、207/600 分類)
- GET /api/obs/status の Hub スナップショット共有化:
  - force=False かつ Hub 稼働中 (connected / auth_failed / reconnecting+not_running /
    timeout / protocol_error) では TCP プローブを行わず即応答
  - 実ファイル破損時の config_corrupt は _visible_config_status() が即時応答 (cached=False)
  - force=True / ポート不一致 / connecting 中 / 修復直後の stale config_corrupt は
    従来単発プローブへフォールバック
  - POST /api/obs/test は Hub 稼働中も独立接続を維持
  - ST-1 結合テスト: 未起動 (not_running) → 起動+認証不一致 (auth_failed) → 修正 (connected)
  - ST-2 結合テスト: connected → config_corrupt → 修復 → connected 復帰
- server/subtitle_mute_link.py Hub 共有化:
  - 偽 OBS WS サーバー＋実 ObsHub 結合で初回 reconcile・InputMuteStateChanged 連動・
    切断→再接続後 reconcile・stop() 時の購読解除を確認（デッドロックなし）
  - 一時エラー (code=207 / hub_disconnected / timeout / config_corrupt) で hidden_items を保持し、
    恒久エラー (code=600) で破棄すること (T2/T6)
  - 古い epoch の InputMuteStateChanged を無視すること (T1/T5)
- server/voice_command.py Hub 共有化:
  - Hub 稼働中は _default_obs_client_factory / ObsWebSocketClient を使わず send_obs_hub_request 経由
  - get_obs_resources で mid-scan hub_disconnected は中断して connected=False、単体 obs_permanent はスキップ
- server/away_reactors.py Hub 共有化:
  - Hub 稼働中は TickerAwayReactor / MicMuteAwayReactor が send_obs_hub_request 経由
  - OFF 時: obs_transient (207) / hub_disconnected / timeout / config_corrupt で記録保持、
    obs_permanent (600) で記録削除 (T2/T6)
  - ON 時: hub_disconnected で記録せず離席状態維持
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import away_reactors  # noqa: E402
from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402
from server import obs_hub  # noqa: E402
from server import subtitle_mute_link  # noqa: E402
from server import voice_command  # noqa: E402
from server.obs_hub import (  # noqa: E402
    HUB_STATE_CONNECTED,
    HUB_STATE_RECONNECTING,
    HubObsClientAdapter,
    ObsHub,
    ObsHubCommandError,
    is_obs_hub_running,
    make_hub_error,
    send_obs_hub_request,
    subscribe_obs_hub,
    unsubscribe_obs_hub,
)
from server.obs_ws import ObsWebSocketClient, ObsWsError  # noqa: E402
from server.test_obs_hub import (  # noqa: E402
    FakeObsWsServer,
    _find_free_port,
    _http_request,
    _wait_until,
)


class _TempConfigBase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmpdir = self._tmpdir.name
        self.config_path = os.path.join(self.tmpdir, "twitch_config.json")
        self.vc_config_path = os.path.join(self.tmpdir, "voice_command_config.json")
        self.sub_state_path = os.path.join(self.tmpdir, "subtitle_mute_link_state.json")
        self.away_state_path = os.path.join(self.tmpdir, "away_mic_mute_state.json")
        self._orig_cfg = (
            server_config.CONFIG_FILE,
            server_config.ENV_LOCAL_JS_FILE,
            server_config.DATA_DIR,
        )
        server_config.CONFIG_FILE = self.config_path
        server_config.ENV_LOCAL_JS_FILE = os.path.join(self.tmpdir, "env-config.local.js")
        server_config.DATA_DIR = self.tmpdir
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["data"] = None
        server_handler._invalidate_obs_status_cache()

        # Reset module singleton safely for tests that swap _HUB_INSTANCE
        self._orig_hub_instance = obs_hub._HUB_INSTANCE

    def tearDown(self):
        obs_hub._HUB_INSTANCE = self._orig_hub_instance
        (
            server_config.CONFIG_FILE,
            server_config.ENV_LOCAL_JS_FILE,
            server_config.DATA_DIR,
        ) = self._orig_cfg
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["data"] = None
        server_handler._invalidate_obs_status_cache()
        self._tmpdir.cleanup()

    def _write_twitch_config(self, data):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["data"] = None

    def _make_hub(self, **kwargs):
        defaults = dict(
            config_loader=lambda: server_config.load_twitch_config(),
            config_status_getter=lambda: server_config.get_twitch_config_status(),
            password_fallback_loader=lambda: "",
            backoff_base=0.05,
            backoff_max=0.2,
            backoff_jitter=0.0,
            auth_backoff_base=0.05,
            auth_backoff_max=0.2,
            corrupt_recheck_sec=0.05,
            poll_interval=0.05,
            connect_timeout=2.0,
            request_timeout=2.0,
        )
        defaults.update(kwargs)
        return ObsHub(**defaults)


class TestObsHubPublicHelpers(_TempConfigBase):
    def test_module_level_helpers_and_adapter_against_fake_obs(self):
        fake = FakeObsWsServer(password="pw123")
        port = fake.start()
        try:
            self._write_twitch_config({"obs_ws_port": port, "obs_password": "pw123"})

            def _handler(req_type, req_data, _conn, _srv):
                if req_type == "GetInputMute":
                    return True, 100, {"inputMuted": True}
                if req_type == "SetInputMute":
                    return True, 100, {}
                if req_type == "GetInputList":
                    return True, 100, {"inputs": [{"inputName": "Mic", "inputKind": "coreaudio_input_capture"}]}
                if req_type == "TransientOp":
                    return False, 207, {}
                if req_type == "MissingOp":
                    return False, 600, {}
                return None

            fake.request_handler = _handler
            hub = self._make_hub()
            obs_hub._HUB_INSTANCE = hub
            self.assertFalse(is_obs_hub_running())
            hub.start()
            try:
                self.assertTrue(is_obs_hub_running())
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED, timeout=3.0)
                )

                received = []
                sub_id = subscribe_obs_hub(
                    lambda name, payload: received.append((name, payload)),
                    event_types=("obs_event",),
                )
                try:
                    fake.emit_event("InputMuteStateChanged", {"inputName": "Mic", "inputMuted": True})
                    self.assertTrue(_wait_until(lambda: len(received) == 1, timeout=2.0))
                    self.assertEqual(received[0][0], "obs_event")
                    self.assertEqual(received[0][1]["event_type"], "InputMuteStateChanged")
                finally:
                    self.assertTrue(unsubscribe_obs_hub(sub_id))

                self.assertFalse(unsubscribe_obs_hub(sub_id))
                fake.emit_event("InputMuteStateChanged", {"inputName": "Mic", "inputMuted": False})
                self.assertEqual(len(received), 1)

                # send_obs_hub_request & EXCLUDED_HUB_REQUESTS
                resp = send_obs_hub_request("GetInputMute", {"inputName": "Mic"})
                self.assertEqual(resp, {"inputMuted": True})

                with self.assertRaises(ObsHubCommandError) as ctx_excl:
                    send_obs_hub_request("GetSourceScreenshot", {"sourceName": "X"})
                self.assertEqual(ctx_excl.exception.category, "forbidden_command")

                # 207 vs 600 classification
                with self.assertRaises(ObsHubCommandError) as ctx_207:
                    send_obs_hub_request("TransientOp")
                self.assertEqual(ctx_207.exception.category, "obs_transient")
                self.assertEqual(ctx_207.exception.obs_code, 207)

                with self.assertRaises(ObsHubCommandError) as ctx_600:
                    send_obs_hub_request("MissingOp")
                self.assertEqual(ctx_600.exception.category, "obs_permanent")
                self.assertEqual(ctx_600.exception.obs_code, 600)

                # Adapter close() must not stop or disconnect the shared Hub
                with HubObsClientAdapter(request_fn=send_obs_hub_request) as adapter:
                    self.assertTrue(adapter.get_input_mute("Mic"))
                    self.assertEqual(len(adapter.get_input_list()), 1)
                self.assertTrue(is_obs_hub_running())
                self.assertEqual(hub.get_snapshot()["state"], HUB_STATE_CONNECTED)
            finally:
                hub.stop()
                self.assertFalse(is_obs_hub_running())
        finally:
            fake.stop()


class TestObsStatusHubSharing(_TempConfigBase):
    def setUp(self):
        super().setUp()
        self.port = _find_free_port()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), server_handler.UnifiedWidgetHandler)
        self.server_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.server_thread.start()
        self._write_twitch_config({"obs_ws_port": 4455, "obs_password": "pw"})

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.server_thread.join(timeout=3.0)
        super().tearDown()

    def test_status_uses_hub_snapshot_for_finalized_states_without_tcp_probe(self):
        cases = (
            ({"state": "connected", "obs": {"port": 4455}, "last_error": None, "updated_at": 100.0}, True, "ok"),
            ({"state": "auth_failed", "obs": {"port": 4455}, "last_error": make_hub_error("auth_failed"), "updated_at": 101.0}, False, "auth_failed"),
            ({"state": "reconnecting", "obs": {"port": 4455}, "last_error": make_hub_error("not_running"), "updated_at": 102.0}, False, "not_running"),
            ({"state": "reconnecting", "obs": {"port": 4455}, "last_error": make_hub_error("timeout"), "updated_at": 103.0}, False, "timeout"),
            ({"state": "reconnecting", "obs": {"port": 4455}, "last_error": make_hub_error("protocol_error"), "updated_at": 104.0}, False, "protocol_error"),
        )
        mock_cls = mock.MagicMock()
        for snap, exp_ok, exp_reason in cases:
            with (
                mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True),
                mock.patch.object(server_handler, "_is_obs_hub_running", return_value=True),
                mock.patch.object(server_handler, "_get_obs_hub_snapshot", return_value=snap),
                mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True),
                mock.patch.object(server_handler, "_ObsWebSocketClient", mock_cls),
            ):
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(data["ok"], exp_ok, f"snap={snap}")
                self.assertEqual(data["reason"], exp_reason, f"snap={snap}")
                self.assertTrue(data["cached"])
        mock_cls.assert_not_called()

    def test_status_force_or_unsettled_or_port_mismatch_falls_back_to_probe(self):
        mock_client = mock.MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = False
        fallback_scenarios = (
            ("/api/obs/status?force=1", {"state": "connected", "obs": {"port": 4455}, "last_error": None}),
            ("/api/obs/status", {"state": "connecting", "obs": {"port": 4455}, "last_error": None}),
            ("/api/obs/status", {"state": "connected", "obs": {"port": 4466}, "last_error": None}),
            ("/api/obs/status", {"state": "reconnecting", "obs": {"port": 4455}, "last_error": None}),
            # 修復直後 (実ファイルは正常だが Hub 側スナップショットが stale config_corrupt)
            ("/api/obs/status", {"state": "config_corrupt", "obs": {"port": 4455}, "last_error": make_hub_error("config_corrupt")}),
        )
        for path, snap in fallback_scenarios:
            server_handler._invalidate_obs_status_cache()
            with (
                mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True),
                mock.patch.object(server_handler, "_is_obs_hub_running", return_value=True),
                mock.patch.object(server_handler, "_get_obs_hub_snapshot", return_value=snap),
                mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True),
                mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=mock_client) as mock_cls,
            ):
                st, _, raw = _http_request(self.port, "GET", path)
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertFalse(data["cached"])
                self.assertEqual(mock_cls.call_count, 1, f"expected probe for {path} snap={snap}")

    def test_post_obs_test_stays_independent_when_hub_is_running(self):
        mock_client = mock.MagicMock()
        mock_client.__enter__.return_value = mock_client
        mock_client.__exit__.return_value = False
        mock_client.get_scene_list.return_value = []
        mock_client.get_input_list.return_value = []
        snap = {"state": "reconnecting", "obs": {"port": 4455}, "last_error": make_hub_error("not_running")}
        with (
            mock.patch.object(server_handler, "_OBS_HUB_ENABLED", True),
            mock.patch.object(server_handler, "_is_obs_hub_running", return_value=True),
            mock.patch.object(server_handler, "_get_obs_hub_snapshot", return_value=snap),
            mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True),
            mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=mock_client) as mock_cls,
        ):
            st, _, raw = _http_request(self.port, "POST", "/api/obs/test", body={"obs_ws_port": 4466})
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_count, 1)

    def test_st1_status_with_real_hub_not_running_auth_failed_then_connected(self):
        obs_port = _find_free_port()
        self._write_twitch_config({"obs_ws_port": obs_port, "obs_password": "wrong"})
        hub = self._make_hub()
        obs_hub._HUB_INSTANCE = hub
        hub.start()
        fake = None
        mock_cls = mock.MagicMock()
        try:
            with (
                mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True),
                mock.patch.object(server_handler, "_ObsWebSocketClient", mock_cls),
            ):
                # 1. OBS 未起動 -> Hub reconnecting/not_running -> /api/obs/status はプローブ無しで即応答
                self.assertTrue(
                    _wait_until(
                        lambda: hub.get_snapshot()["state"] == HUB_STATE_RECONNECTING
                        and (hub.get_snapshot().get("last_error") or {}).get("category") == "not_running",
                        timeout=3.0,
                    )
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertFalse(data["ok"])
                self.assertEqual(data["reason"], "not_running")
                self.assertTrue(data["cached"])

                # 2. OBS 起動 (パスワード不一致) -> auth_failed -> /api/obs/status はプローブ無しで即応答
                fake = FakeObsWsServer(port=obs_port, password="correct")
                fake.start()
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == "auth_failed", timeout=3.0)
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertFalse(data["ok"])
                self.assertEqual(data["reason"], "auth_failed")
                self.assertTrue(data["cached"])

                # 3. パスワード修正 -> connected -> /api/obs/status はプローブ無しで ok 復帰
                self._write_twitch_config({"obs_ws_port": obs_port, "obs_password": "correct"})
                hub.notify_config_changed()
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED, timeout=3.0)
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["reason"], "ok")
                self.assertTrue(data["cached"])
            mock_cls.assert_not_called()
        finally:
            hub.stop()
            if fake is not None:
                fake.stop()

    def test_st2_status_with_real_hub_config_corrupt_then_repair_recovers(self):
        fake = FakeObsWsServer(password="pw")
        obs_port = fake.start()
        hub = self._make_hub()
        obs_hub._HUB_INSTANCE = hub
        mock_cls = mock.MagicMock()
        try:
            self._write_twitch_config({"obs_ws_port": obs_port, "obs_password": "pw"})
            hub.start()
            with (
                mock.patch.object(server_handler, "_OBS_WS_CLIENT_ENABLED", True),
                mock.patch.object(server_handler, "_ObsWebSocketClient", mock_cls),
            ):
                # 1. 正常接続
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED, timeout=3.0)
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["reason"], "ok")
                self.assertTrue(data["cached"])

                # 2. twitch_config.json 破損 -> Hub config_corrupt & /api/obs/status は即時 config_corrupt (cached=False)
                with open(self.config_path, "w", encoding="utf-8") as f:
                    f.write("{corrupt json")
                server_config._CONFIG_CACHE["key"] = None
                server_config._CONFIG_CACHE["data"] = None
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == "config_corrupt", timeout=3.0)
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertFalse(data["ok"])
                self.assertEqual(data["reason"], "config_corrupt")
                self.assertFalse(data["cached"])

                # 3. 修復 -> Hub connected 復帰 & /api/obs/status ok 復帰
                self._write_twitch_config({"obs_ws_port": obs_port, "obs_password": "pw"})
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED, timeout=3.0)
                )
                st, _, raw = _http_request(self.port, "GET", "/api/obs/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["ok"])
                self.assertEqual(data["reason"], "ok")
                self.assertTrue(data["cached"])
            mock_cls.assert_not_called()
        finally:
            hub.stop()
            fake.stop()


class TestSubtitleMuteLinkHubIntegration(_TempConfigBase):
    def test_error_classification_for_hub_command_error(self):
        err_207 = ObsHubCommandError(make_hub_error("obs_transient", obs_code=207))
        err_600 = ObsHubCommandError(make_hub_error("obs_permanent", obs_code=600))
        err_disc = ObsHubCommandError(make_hub_error("hub_disconnected"))
        err_to = ObsHubCommandError(make_hub_error("timeout"))
        err_corrupt = ObsHubCommandError(make_hub_error("config_corrupt"))

        self.assertEqual(subtitle_mute_link.extract_obs_error_code(err_207), 207)
        self.assertEqual(subtitle_mute_link.extract_obs_error_code(err_600), 600)
        self.assertFalse(subtitle_mute_link.is_permanent_obs_error(err_207))
        self.assertFalse(subtitle_mute_link.is_transport_error(err_207))
        self.assertTrue(subtitle_mute_link.is_permanent_obs_error(err_600))
        self.assertFalse(subtitle_mute_link.is_transport_error(err_600))
        self.assertFalse(subtitle_mute_link.is_permanent_obs_error(err_disc))
        self.assertTrue(subtitle_mute_link.is_transport_error(err_disc))
        self.assertFalse(subtitle_mute_link.is_permanent_obs_error(err_to))
        self.assertTrue(subtitle_mute_link.is_transport_error(err_to))
        self.assertFalse(subtitle_mute_link.is_permanent_obs_error(err_corrupt))
        self.assertFalse(subtitle_mute_link.is_transport_error(err_corrupt))

    def test_hub_errors_preserve_records_on_transient_and_discard_on_permanent(self):
        initial = [{"scene_name": "Main", "scene_item_id": 10, "source_name": "Sub"}]
        for err in (
            ObsHubCommandError(make_hub_error("obs_transient", obs_code=207)),
            ObsHubCommandError(make_hub_error("config_corrupt")),
        ):
            subtitle_mute_link.save_hidden_state(initial, self.sub_state_path)

            def _req(req_type, request_data=None, timeout=None, _err=err):
                if req_type == "GetSceneItemList":
                    return {"sceneItems": [{"sceneItemId": 10, "sourceName": "Sub", "sceneItemEnabled": False}]}
                if req_type == "SetSceneItemEnabled":
                    raise _err
                return {}

            adapter = HubObsClientAdapter(request_fn=_req)
            had_transient = subtitle_mute_link._restore_hidden_items(adapter, self.sub_state_path)
            self.assertTrue(had_transient)
            self.assertEqual(subtitle_mute_link.load_hidden_state(self.sub_state_path), initial)

        for err in (
            ObsHubCommandError(make_hub_error("hub_disconnected")),
            ObsHubCommandError(make_hub_error("timeout")),
        ):
            subtitle_mute_link.save_hidden_state(initial, self.sub_state_path)

            def _req_t(req_type, request_data=None, timeout=None, _err=err):
                if req_type == "GetSceneItemList":
                    return {"sceneItems": [{"sceneItemId": 10, "sourceName": "Sub", "sceneItemEnabled": False}]}
                if req_type == "SetSceneItemEnabled":
                    raise _err
                return {}

            adapter = HubObsClientAdapter(request_fn=_req_t)
            with self.assertRaises(ObsHubCommandError):
                subtitle_mute_link._restore_hidden_items(adapter, self.sub_state_path)
            self.assertEqual(subtitle_mute_link.load_hidden_state(self.sub_state_path), initial)

        # Permanent error (600) discards record
        subtitle_mute_link.save_hidden_state(initial, self.sub_state_path)

        def _req_perm(req_type, request_data=None, timeout=None):
            if req_type == "GetSceneItemList":
                return {"sceneItems": [{"sceneItemId": 10, "sourceName": "Sub", "sceneItemEnabled": False}]}
            if req_type == "SetSceneItemEnabled":
                raise ObsHubCommandError(make_hub_error("obs_permanent", obs_code=600))
            return {}

        adapter_perm = HubObsClientAdapter(request_fn=_req_perm)
        had_transient = subtitle_mute_link._restore_hidden_items(adapter_perm, self.sub_state_path)
        self.assertFalse(had_transient)
        self.assertEqual(subtitle_mute_link.load_hidden_state(self.sub_state_path), [])

    def test_service_end_to_end_with_real_hub_and_fake_obs_reconnect(self):
        fake = FakeObsWsServer(password="pw", scenes=["Main"])
        port = fake.start()
        try:
            self._write_twitch_config({"obs_ws_port": port, "obs_password": "pw"})
            state_lock = threading.Lock()
            obs_state = {
                "muted": False,
                "sub_enabled": True,
                "transient_once": False,
                "set_calls": [],
            }

            def _handler(req_type, req_data, _conn, _srv):
                with state_lock:
                    if req_type == "GetInputMute":
                        return True, 100, {"inputMuted": obs_state["muted"]}
                    if req_type == "GetCanvasList":
                        return False, 204, {}
                    if req_type == "GetSceneList":
                        return True, 100, {"scenes": [{"sceneName": "Main"}]}
                    if req_type == "GetSceneItemList":
                        return True, 100, {
                            "sceneItems": [
                                {
                                    "sceneItemId": 1,
                                    "sourceName": "Sub",
                                    "sceneItemEnabled": obs_state["sub_enabled"],
                                }
                            ]
                        }
                    if req_type == "SetSceneItemEnabled":
                        if obs_state["transient_once"]:
                            obs_state["transient_once"] = False
                            return False, 207, {}
                        enabled = bool(req_data.get("sceneItemEnabled"))
                        obs_state["sub_enabled"] = enabled
                        obs_state["set_calls"].append(enabled)
                        return True, 100, {}
                return None

            fake.request_handler = _handler
            hub = self._make_hub()
            obs_hub._HUB_INSTANCE = hub
            hub.start()
            svc = subtitle_mute_link.SubtitleMuteLinkService(
                config_loader=lambda: {
                    "subtitle_mute_link": {
                        "enabled": True,
                        "input_name": "Mic",
                        "source_names": ["Sub"],
                    }
                },
                state_path=self.sub_state_path,
                reconnect_interval=0.05,
                poll_slice=0.05,
                retry_reconcile_interval=0.08,
            )
            try:
                self.assertTrue(
                    _wait_until(lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED, timeout=3.0)
                )
                with mock.patch.object(subtitle_mute_link, "ObsWebSocketClient", side_effect=AssertionError("must not open direct WS")):
                    self.assertTrue(svc.start())

                    # 1. Mute event via Hub hides subtitle and records state
                    with state_lock:
                        obs_state["muted"] = True
                    fake.emit_event("InputMuteStateChanged", {"inputName": "Mic", "inputMuted": True})
                    self.assertTrue(_wait_until(lambda: not obs_state["sub_enabled"], timeout=3.0))
                    self.assertEqual(len(subtitle_mute_link.load_hidden_state(self.sub_state_path)), 1)

                    # 2. Stale epoch event is ignored (must not restore)
                    cur_epoch = hub.get_snapshot()["epoch"]
                    hub._dispatch_event(
                        "obs_event",
                        {
                            "epoch": cur_epoch - 1,
                            "seq": 999,
                            "event_type": "InputMuteStateChanged",
                            "event_data": {"inputName": "Mic", "inputMuted": False},
                        },
                    )
                    self.assertFalse(obs_state["sub_enabled"])

                    # 3. Disconnect + unmute while offline + reconnect triggers reconcile
                    #    and first SetSceneItemEnabled returns 207 -> record kept -> auto retry restores!
                    with state_lock:
                        obs_state["muted"] = False
                        obs_state["transient_once"] = True
                    fake.close_all_clients()
                    self.assertTrue(
                        _wait_until(lambda: hub.get_snapshot()["epoch"] > cur_epoch, timeout=3.0)
                    )
                    self.assertTrue(
                        _wait_until(
                            lambda: hub.get_snapshot()["state"] == HUB_STATE_CONNECTED
                            and obs_state["sub_enabled"] is True
                            and subtitle_mute_link.load_hidden_state(self.sub_state_path) == [],
                            timeout=5.0,
                        )
                    )
                    # Only 1 Hub client should ever be active for subtitle_mute_link
                    svc.stop()
                    self.assertFalse(svc.is_running())
                    with hub._sub_lock:
                        self.assertEqual(len(hub._internal_subscribers), 0)
            finally:
                svc.stop()
                hub.stop()
        finally:
            fake.stop()


class TestVoiceCommandAndAwayReactorsHubSharing(_TempConfigBase):
    def test_voice_command_uses_hub_when_running(self):
        calls = []

        def _fake_send(req_type, request_data=None, timeout=None):
            calls.append((req_type, request_data))
            if req_type == "GetInputList":
                return {"inputs": [{"inputName": "Mic", "inputKind": "wasapi_input_capture"}]}
            if req_type == "GetSceneList":
                return {"scenes": [{"sceneName": "Main"}]}
            if req_type == "GetSourceFilterList":
                if (request_data or {}).get("sourceName") == "Main":
                    raise ObsHubCommandError(make_hub_error("obs_permanent", obs_code=600))
                return {"filters": [{"filterName": "NS", "filterKind": "noise_suppress", "filterEnabled": True}]}
            if req_type == "GetHotkeyList":
                return {"hotkeys": ["OBSBasic.StartStreaming"]}
            if req_type == "GetInputVolume":
                return {"inputVolumeDb": -10.0}
            return {}

        with (
            mock.patch.object(voice_command, "is_obs_hub_running", return_value=True),
            mock.patch.object(voice_command, "send_obs_hub_request", side_effect=_fake_send),
            mock.patch.object(voice_command, "_default_obs_client_factory", side_effect=AssertionError("must not call direct factory")),
            mock.patch.object(voice_command, "ObsWebSocketClient", side_effect=AssertionError("must not instantiate direct WS")),
        ):
            res = voice_command.get_obs_resources()
            self.assertTrue(res["connected"])
            self.assertEqual(len(res["inputs"]), 1)
            self.assertIn("Mic", res["filters_by_source"])
            self.assertNotIn("Main", res["filters_by_source"])
            self.assertEqual(res["hotkeys"], ["OBSBasic.StartStreaming"])

            with open(self.vc_config_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "enabled": True,
                        "wake_words": ["ねー"],
                        "cooldown_sec": 0.0,
                        "volume_step_db": 2.0,
                        "volume_min_db": -60.0,
                        "volume_max_db": 0.0,
                        "audio_targets": [{"aliases": ["マイク"], "input_name": "Mic"}],
                        "custom_commands": [],
                    },
                    f,
                    ensure_ascii=False,
                )
            calls.clear()
            out = voice_command.process_utterance("ねー マイク上げて", is_test=True, config_path=self.vc_config_path)
            self.assertTrue(out["ok"])
            self.assertEqual([c[0] for c in calls], ["GetInputVolume", "SetInputVolume", "BroadcastCustomEvent"])

        # Mid-scan hub_disconnected stops scanning and returns connected=False
        def _disc_send(req_type, request_data=None, timeout=None):
            calls.append(req_type)
            if req_type == "GetInputList":
                return {"inputs": [{"inputName": "Mic1"}, {"inputName": "Mic2"}]}
            if req_type == "GetSceneList":
                return {"scenes": []}
            if req_type == "GetSourceFilterList":
                raise ObsHubCommandError(make_hub_error("hub_disconnected"))
            return {}

        calls.clear()
        with (
            mock.patch.object(voice_command, "is_obs_hub_running", return_value=True),
            mock.patch.object(voice_command, "send_obs_hub_request", side_effect=_disc_send),
        ):
            res_disc = voice_command.get_obs_resources()
            self.assertFalse(res_disc["connected"])
            # Must abort after first GetSourceFilterList disconnect
            self.assertEqual(calls.count("GetSourceFilterList"), 1)

    def test_away_reactors_use_hub_and_preserve_state_on_transient_errors(self):
        calls = []

        def _fake_send(req_type, request_data=None, timeout=None):
            calls.append((req_type, request_data))
            if req_type == "GetInputMute":
                return {"inputMuted": False}
            return {}

        vc_cfg = {
            "away_message": "離席中",
            "normal_message": "通常",
            "away_mic_mute": {"enabled": True, "input_name": "Mic"},
        }
        saved_tw = {"current_ticker": "通常"}

        ticker = away_reactors.TickerAwayReactor(
            load_vc_config=lambda: vc_cfg,
            load_tw_config=lambda: dict(saved_tw),
            save_tw_config=lambda patch: saved_tw.update(patch),
            get_current_seq=lambda: 1,
        )
        mic = away_reactors.MicMuteAwayReactor(
            load_vc_config=lambda: vc_cfg,
            state_path=self.away_state_path,
            get_current_seq=lambda: 1,
        )

        with (
            mock.patch.object(away_reactors, "is_obs_hub_running", return_value=True),
            mock.patch.object(away_reactors, "send_obs_hub_request", side_effect=_fake_send),
            mock.patch.object(away_reactors, "_default_obs_client_factory", side_effect=AssertionError("must not call direct factory")),
        ):
            ticker.on_away_state({"active": True, "reason": "voice_command", "seq": 1})
            self.assertEqual(saved_tw["current_ticker"], "離席中")
            self.assertEqual(calls[-1][0], "BroadcastCustomEvent")

            mic.on_away_state({"active": True, "reason": "voice_command", "seq": 1})
            self.assertIsNotNone(away_reactors.load_mic_mute_state(self.away_state_path))
            self.assertEqual([c[0] for c in calls[-2:]], ["GetInputMute", "SetInputMute"])

        # Transient errors on OFF keep mic_mute_state record
        for cat, code in (
            ("obs_transient", 207),
            ("hub_disconnected", None),
            ("timeout", None),
            ("config_corrupt", None),
        ):
            err = ObsHubCommandError(make_hub_error(cat, obs_code=code))
            with (
                mock.patch.object(away_reactors, "is_obs_hub_running", return_value=True),
                mock.patch.object(away_reactors, "send_obs_hub_request", side_effect=err),
            ):
                mic.on_away_state({"active": False, "reason": "voice_command", "seq": 1})
                self.assertIsNotNone(
                    away_reactors.load_mic_mute_state(self.away_state_path),
                    f"record must remain for {cat}",
                )

        # Permanent error (600) on OFF clears mic_mute_state record
        perm_err = ObsHubCommandError(make_hub_error("obs_permanent", obs_code=600))
        with (
            mock.patch.object(away_reactors, "is_obs_hub_running", return_value=True),
            mock.patch.object(away_reactors, "send_obs_hub_request", side_effect=perm_err),
        ):
            mic.on_away_state({"active": False, "reason": "voice_command", "seq": 1})
            self.assertIsNone(away_reactors.load_mic_mute_state(self.away_state_path))

        # ON with hub_disconnected does not create mic_mute_state record
        disc_err = ObsHubCommandError(make_hub_error("hub_disconnected"))
        with (
            mock.patch.object(away_reactors, "is_obs_hub_running", return_value=True),
            mock.patch.object(away_reactors, "send_obs_hub_request", side_effect=disc_err),
        ):
            mic.on_away_state({"active": True, "reason": "voice_command", "seq": 1})
            self.assertIsNone(away_reactors.load_mic_mute_state(self.away_state_path))


if __name__ == "__main__":
    unittest.main()
