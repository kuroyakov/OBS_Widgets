"""
統合管理画面・初回セットアップウィザード・見た目設定・OBS接続テスト API のテスト (Issue #154)
- ルーティング (Public `/` -> /Admin/, Private `/` -> /Controller/, /admin/, 既存 settings.html 200)
- ウィザード状態遷移 (wizard_completed, enabled_widgets) と T2 保全・T3 検証・T4 破損耐性
- widget_styles (clock / ticker / stamp_alert / comment_viewer) の保存・部分更新・境界検証・カスタム CSS サニタイズ
- お知らせバー (current_ticker / ticker_speed / ticker_presets) の保存・検証
- POST /api/obs/test の権限 (localhost/トークン許可、LAN未認証403)、成功、失敗理由分類、秘密非露出
- JS 構文検証 (node --check, タイムアウト付き) と UI 静的チェック
"""

import http.client
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from server import config as server_config
from server import handler as server_handler
from server.obs_ws import ObsWebSocketClient, ObsWsError

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    hdrs = dict(headers or {})
    raw_body = None
    if body is not None:
        raw_body = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(raw_body))
    try:
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = dict(resp.getheaders())
        resp.close()
        return resp.status, resp_headers, data
    finally:
        conn.close()


class _AdminServerTestBase(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_config_file = server_config.CONFIG_FILE
        self._orig_env_local = server_config.ENV_LOCAL_JS_FILE
        self._orig_cache = dict(server_config._CONFIG_CACHE)

        self.config_path = os.path.join(self._tmpdir.name, "twitch_config.json")
        server_config.CONFIG_FILE = self.config_path
        server_config.ENV_LOCAL_JS_FILE = os.path.join(self._tmpdir.name, "missing-env.local.js")
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)
        server_config.CONFIG_FILE = self._orig_config_file
        server_config.ENV_LOCAL_JS_FILE = self._orig_env_local
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        self._tmpdir.cleanup()


class TestAdminRouting(_AdminServerTestBase):
    def test_public_root_redirects_to_admin_and_serves_200(self):
        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", False):
            status, headers, _ = _http_request(self.port, "GET", "/")
            self.assertEqual(status, 302)
            self.assertEqual(headers.get("Location"), "/Admin/")

            status2, _, body2 = _http_request(self.port, "GET", "/Admin/")
            self.assertEqual(status2, 200)
            self.assertIn("配信ウィジェット 管理画面", body2.decode("utf-8"))

    def test_private_root_keeps_controller_redirect_and_admin_alias_works(self):
        with mock.patch.object(server_handler, "_CONTROLLER_ENABLED", True):
            status, headers, _ = _http_request(self.port, "GET", "/")
            self.assertEqual(status, 302)
            self.assertEqual(headers.get("Location"), "/Controller/")

            st_redir, hdr_redir, _ = _http_request(self.port, "GET", "/admin")
            self.assertEqual(st_redir, 302)
            self.assertEqual(hdr_redir.get("Location"), "/admin/")

            st_admin, _, body_admin = _http_request(self.port, "GET", "/admin/")
            self.assertEqual(st_admin, 200)
            self.assertIn("配信ウィジェット 管理画面", body_admin.decode("utf-8"))

            st_css, _, _ = _http_request(self.port, "GET", "/admin/css/admin.css")
            self.assertEqual(st_css, 200)

            st_head_redir, hdr_head_redir, _ = _http_request(self.port, "HEAD", "/admin")
            self.assertEqual(st_head_redir, 302)
            self.assertEqual(hdr_head_redir.get("Location"), "/admin/")

            st_head, _, _ = _http_request(self.port, "HEAD", "/admin/")
            self.assertEqual(st_head, 200)

    def test_existing_settings_pages_remain_200_with_admin_link(self):
        for path in (
            "/CommentViewer/settings.html",
            "/PngTuber/settings.html",
            "/VoiceCommand/settings.html",
        ):
            status, _, body = _http_request(self.port, "GET", path)
            self.assertEqual(status, 200, f"{path} should return 200")
            self.assertIn('href="/admin/"', body.decode("utf-8"), f"{path} should link to /admin/")


class TestWizardAndStyleConfig(_AdminServerTestBase):
    def test_wizard_state_transition_and_t2_preservation(self):
        # 既存設定をあらかじめ保存しておく
        server_config.save_twitch_config({
            "obs_password": "secret-obs-pw",
            "client_id": "cid-123",
            "streamer_name": "InitialName",
        })

        # 初期状態確認
        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertFalse(cfg["wizard_completed"])
        self.assertTrue(cfg["obs_password_configured"])
        self.assertEqual(set(cfg["enabled_widgets"].keys()), set(server_config.KNOWN_WIDGET_IDS))

        # ウィザード完了保存
        st2, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "enabled_widgets": {"clock": True, "ticker": True, "stamp_alert": False},
            "wizard_completed": True,
            "streamer_name": "UpdatedName",
        })
        self.assertEqual(st2, 200)

        # 後から個別機能を有効化（他機能のトグルや既存秘密設定を失わない: T2）
        st3, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "enabled_widgets": {"stamp_alert": True},
        })
        self.assertEqual(st3, 200)

        saved = server_config.load_twitch_config()
        self.assertTrue(saved["wizard_completed"])
        self.assertTrue(saved["enabled_widgets"]["clock"])
        self.assertTrue(saved["enabled_widgets"]["ticker"])
        self.assertTrue(saved["enabled_widgets"]["stamp_alert"])
        self.assertEqual(saved["obs_password"], "secret-obs-pw")
        self.assertEqual(saved["client_id"], "cid-123")
        self.assertEqual(saved["streamer_name"], "UpdatedName")

    def test_widget_styles_partial_save_and_reflection_in_api_config(self):
        # clock のみ更新
        st1, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "widget_styles": {
                "clock": {
                    "preset": "neon",
                    "text_color": "#ABC",
                    "bg_opacity": 0.5,
                    "time_font_size": 52,
                    "position": "top-right",
                    "custom_css": ".clock-card { letter-spacing: 0.08em; }",
                },
            },
        })
        self.assertEqual(st1, 200)

        # ticker のみ更新（clock の設定が消えないこと: T2）
        st2, _, _ = _http_request(self.port, "POST", "/api/twitch/save-config", body={
            "widget_styles": {
                "ticker": {
                    "preset": "warm",
                    "position": "top",
                    "badge_text": "LIVE",
                    "bar_height": 64,
                },
            },
            "current_ticker": "本日のお知らせテキスト",
            "ticker_speed": 110,
            "ticker_presets": [
                {"label": "開始", "msg": "開始準備中"},
                {"label": "通常", "msg": "ようこそ"},
            ],
        })
        self.assertEqual(st2, 200)

        st3, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st3, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["widget_styles"]["clock"]["preset"], "neon")
        self.assertEqual(cfg["widget_styles"]["clock"]["text_color"], "#aabbcc")
        self.assertEqual(cfg["widget_styles"]["clock"]["position"], "top-right")
        self.assertEqual(cfg["widget_styles"]["ticker"]["position"], "top")
        self.assertEqual(cfg["widget_styles"]["ticker"]["badge_text"], "LIVE")
        self.assertEqual(cfg["current_ticker"], "本日のお知らせテキスト")
        self.assertEqual(cfg["ticker_speed"], 110)
        self.assertEqual(len(cfg["ticker_presets"]), 2)

    def test_t3_validation_rejects_invalid_inputs_without_side_effects(self):
        server_config.save_twitch_config({"streamer_name": "Before"})
        with open(self.config_path, "r", encoding="utf-8") as f:
            before_raw = f.read()

        invalid_payloads = [
            {"wizard_completed": "false"},
            {"wizard_completed": 1},
            {"enabled_widgets": "clock"},
            {"enabled_widgets": {"unknown_widget": True}},
            {"enabled_widgets": {"clock": "true"}},
            {"widget_styles": {"unknown": {}}},
            {"widget_styles": {"clock": {"unknown_key": 1}}},
            {"widget_styles": {"clock": {"text_color": "red"}}},
            {"widget_styles": {"clock": {"text_color": "#12345"}}},
            {"widget_styles": {"clock": {"bg_opacity": 1.5}}},
            {"widget_styles": {"clock": {"bg_opacity": True}}},
            {"widget_styles": {"clock": {"time_font_size": 999}}},
            {"widget_styles": {"clock": {"position": "middle"}}},
            {"widget_styles": {"clock": {"custom_css": "@import url('http://evil.example/a.css');"}}},
            {"widget_styles": {"clock": {"custom_css": "body { background: url(http://evil.example/x); }"}}},
            {"widget_styles": {"clock": {"custom_css": "body { width: expression(alert(1)); }"}}},
            {"widget_styles": {"clock": {"custom_css": "</style><script>alert(1)</script>"}}},
            {"widget_styles": {"clock": {"custom_css": "a" * 4001}}},
            {"widget_styles": {"stamp_alert": {"duration_sec": 0.5}}},
            {"widget_styles": {"comment_viewer": {"preset": "invalid"}}},
            {"ticker_speed": 5},
            {"ticker_speed": 999},
            {"ticker_speed": True},
            {"current_ticker": "x" * 501},
            {"ticker_presets": [{"label": "a", "msg": "b"}] * 21},
        ]

        for payload in invalid_payloads:
            st, _, raw = _http_request(self.port, "POST", "/api/twitch/save-config", body=payload)
            self.assertEqual(st, 400, f"Expected 400 for {payload!r}, got {st}: {raw}")

        with open(self.config_path, "r", encoding="utf-8") as f:
            after_raw = f.read()
        self.assertEqual(before_raw, after_raw, "Rejected payloads must not modify config file")

    def test_t4_malformed_on_disk_fields_normalize_safely(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "wizard_completed": "yes",
                "enabled_widgets": {"clock": "nope", "ticker": True},
                "widget_styles": {
                    "clock": {"text_color": "not-a-color", "time_font_size": 9999, "preset": "neon"},
                },
            }, f)
        server_config._CONFIG_CACHE["key"] = None
        cfg = server_config.load_twitch_config()
        self.assertFalse(cfg["wizard_completed"])
        self.assertTrue(cfg["enabled_widgets"]["ticker"])
        self.assertEqual(cfg["widget_styles"]["clock"]["preset"], "neon")
        self.assertEqual(cfg["widget_styles"]["clock"]["text_color"], "#ffffff")
        self.assertEqual(cfg["widget_styles"]["clock"]["time_font_size"], 46)


class TestObsConnectionTestApi(_AdminServerTestBase):
    def test_lan_unauthenticated_and_bad_origin_return_403_without_calling_obs(self):
        with mock.patch.object(server_handler, "_ObsWebSocketClient", autospec=True) as mock_cls:
            # LAN 未認証 -> 403
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, _ = _http_request(self.port, "POST", "/api/obs/test", body={})
                self.assertEqual(st, 403)

            # Origin: null -> 403
            st_null, _, _ = _http_request(
                self.port, "POST", "/api/obs/test", body={}, headers={"Origin": "null"}
            )
            self.assertEqual(st_null, 403)

            # 越境 Origin (トークンなし) -> 403
            st_xorig, _, _ = _http_request(
                self.port, "POST", "/api/obs/test", body={}, headers={"Origin": "https://evil.example"}
            )
            self.assertEqual(st_xorig, 403)

            mock_cls.assert_not_called()

    def test_lan_with_valid_token_and_localhost_succeed(self):
        token = server_config.get_or_create_api_token()
        server_config.save_twitch_config({"obs_password": "saved-secret-password", "obs_ws_port": 4455})

        fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        fake_client.get_scene_list.return_value = [{"sceneName": "Starting"}, {"sceneName": "Live Main"}]
        fake_client.get_input_list.return_value = [{"inputName": "Mic/Aux", "inputKind": "wasapi_input_capture"}]

        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
                st, _, raw = _http_request(
                    self.port,
                    "POST",
                    "/api/obs/test",
                    body={},
                    headers={"X-Widget-Token": token},
                )
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(data["port"], 4455)
            self.assertEqual(data["scenes"], ["Starting", "Live Main"])
            self.assertEqual(data["sources"], [{"name": "Mic/Aux", "kind": "wasapi_input_capture"}])
            # 秘密情報がレスポンスに含まれないこと
            self.assertNotIn("saved-secret-password", raw.decode("utf-8"))
            # 保存済みパスワードがフォールバックで渡されていること
            _, kwargs = mock_cls.call_args
            self.assertEqual(kwargs["host"], server_config.OBS_WS_UPSTREAM_HOST)
            self.assertEqual(kwargs["port"], 4455)
            self.assertEqual(kwargs["password"], "saved-secret-password")

    def test_obs_test_failure_reasons_classified(self):
        cases = [
            (ObsWsError("OBS WebSocket へ接続できません: [Errno 111] Connection refused"), "not_running"),
            (ObsWsError("WebSocket が閉じられました (code=4009: Authentication failed.)"), "auth_failed"),
            (ObsWsError("WebSocket 受信がタイムアウトしました"), "timeout"),
            (ObsWsError("WebSocket ハンドシェイク失敗: HTTP/1.1 400 Bad Request"), "protocol_error"),
        ]
        for exc, expected_reason in cases:
            fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
            fake_client.__enter__.side_effect = exc
            with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client):
                st, _, raw = _http_request(
                    self.port, "POST", "/api/obs/test", body={"obs_ws_port": 4455, "obs_password": "wrong"}
                )
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertFalse(data["ok"])
            self.assertEqual(data["reason"], expected_reason)
            self.assertNotIn("wrong", raw.decode("utf-8"))

    def test_obs_test_rejects_invalid_port_without_connecting(self):
        with mock.patch.object(server_handler, "_ObsWebSocketClient", autospec=True) as mock_cls:
            for bad_port in (0, 70000, "4455", True):
                st, _, _ = _http_request(self.port, "POST", "/api/obs/test", body={"obs_ws_port": bad_port})
                self.assertEqual(st, 400)
            mock_cls.assert_not_called()

    def test_obs_test_use_empty_password_overrides_saved_password(self):
        server_config.save_twitch_config({"obs_password": "saved-secret-password", "obs_ws_port": 4455})

        fake_client = mock.create_autospec(ObsWebSocketClient, instance=True)
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        fake_client.get_scene_list.return_value = [{"sceneName": "Live Main"}]
        fake_client.get_input_list.return_value = []

        # 1. use_empty_password=True (obs_password 未指定) -> 空パスワードで接続
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"use_empty_password": True}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "")

        # 2. use_empty_password=True + obs_password="" -> 空パスワードで接続
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"obs_password": "", "use_empty_password": True}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "")

        # 3. use_empty_password なし + obs_password="" -> 保存済みパスワードへフォールバック
        with mock.patch.object(server_handler, "_ObsWebSocketClient", return_value=fake_client) as mock_cls:
            st, _, raw = _http_request(
                self.port, "POST", "/api/obs/test", body={"obs_password": ""}
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw.decode("utf-8"))["ok"])
            self.assertEqual(mock_cls.call_args.kwargs["password"], "saved-secret-password")
            self.assertNotIn("saved-secret-password", raw.decode("utf-8"))


class TestAdminUiAndJsSyntax(unittest.TestCase):
    def test_admin_ui_uses_confirmed_feature_names_and_password_inputs(self):
        with open(os.path.join(REPO_ROOT, "Admin", "index.html"), "r", encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(REPO_ROOT, "Admin", "js", "admin.js"), "r", encoding="utf-8") as f:
            js = f.read()

        confirmed_names = (
            "コメント＆リスナー管理",
            "PNGアバター",
            "音声コマンド",
            "安心画面共有＋注記",
            "時計",
            "お知らせバー",
            "スタンプ演出",
            "MIDI鍵盤表示",
            "エンドロール",
        )
        for name in confirmed_names:
            self.assertIn(name, js, f"Confirmed feature name missing in admin.js: {name}")

        # OBS パスワード欄は type="password" であること
        self.assertIn('id="wiz-obs-password" type="password"', html)
        self.assertIn('id="common-obs-password" type="password"', html)
        # EndRoll の HTTP URL コピー導線が除去されていること (Issue #159)
        self.assertNotIn("obsUrl: '/EndRoll/index.html'", js)
        # ダッシュボードは「設定済み」表記とし、トグルスイッチ・有効/無効表現を持たないこと (Issue #181 案B)
        self.assertIn('id="configured-count-badge"', html)
        self.assertIn("設定済み: 0 / 9", html)
        self.assertNotIn("有効: 0 / 9", html)
        self.assertNotIn("オン／オフ切替", html)
        self.assertNotIn("toggle-switch", js)
        self.assertNotIn("有効: ${", js)
        # ウィザード Step 1 に OBS 登録 URL 選択である旨の注記があること
        self.assertIn('id="wizard-step1-note"', html)
        self.assertIn("OBS 登録", html)
        self.assertIn("停止しません", html)

    def test_admin_endroll_card_and_wizard_show_local_file_guide_without_http_copy(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary is not available in PATH")
        admin_js_path = os.path.join(REPO_ROOT, "Admin", "js", "admin.js")
        script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.title = '';
    this.href = '';
    this.type = '';
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.dataset = {};
    this.style = {};
    this.children = [];
    this._listeners = {};
    this._classes = new Set();
    this.classList = {
      add: (...cs) => cs.forEach((c) => this._classes.add(c)),
      remove: (...cs) => cs.forEach((c) => this._classes.delete(c)),
      toggle: (c, f) => {
        if (f === undefined) {
          if (this._classes.has(c)) { this._classes.delete(c); return false; }
          this._classes.add(c); return true;
        }
        if (f) { this._classes.add(c); return true; }
        this._classes.delete(c); return false;
      },
      contains: (c) => this._classes.has(c),
    };
  }
  set innerHTML(v) {
    if (v === '') this.children = [];
    this._innerHTML = v;
  }
  get innerHTML() { return this._innerHTML || ''; }
  appendChild(child) { this.children.push(child); return child; }
  setAttribute(k, v) { this._attrs = this._attrs || {}; this._attrs[k] = String(v); }
  getAttribute(k) { return (this._attrs && this._attrs[k]) || null; }
  removeAttribute(k) { if (this._attrs) delete this._attrs[k]; }
  addEventListener(ev, fn) {
    if (!this._listeners[ev]) this._listeners[ev] = [];
    this._listeners[ev].push(fn);
  }
  click() {
    (this._listeners.click || []).forEach((fn) => fn({ target: this, preventDefault() {} }));
  }
  querySelectorAll() { return []; }
  querySelector() { return null; }
}

function collectText(el) {
  let out = el.textContent || '';
  for (const ch of el.children || []) out += '\n' + collectText(ch);
  return out;
}

function findButtons(el) {
  let out = [];
  if (el.tagName === 'BUTTON') out.push(el);
  for (const ch of el.children || []) out = out.concat(findButtons(ch));
  return out;
}

const byId = {};
const document = {
  getElementById(id) {
    if (!byId[id]) byId[id] = new FakeEl('div', id);
    return byId[id];
  },
  createElement(tag) { return new FakeEl(tag); },
  querySelectorAll() { return []; },
  querySelector() { return null; },
  body: new FakeEl('body'),
};

const cfgResponse = {
  wizard_completed: false,
  enabled_widgets: { clock: true, end_roll: true },
  obs_ws_port: 4455,
  obs_password_configured: false,
  widget_styles: {},
  ticker_presets: [],
};

const fetchFn = async (url) => {
  if (String(url).startsWith('/api/config')) {
    return { ok: true, status: 200, json: async () => cfgResponse, text: async () => JSON.stringify(cfgResponse) };
  }
  return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' };
};

const sandbox = {
  window: {
    location: { origin: 'http://localhost:8080', hostname: 'localhost', protocol: 'http:', port: '8080', hash: '' },
    addEventListener() {},
    open() {},
  },
  document,
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: fetchFn,
  setTimeout,
  clearTimeout,
  BroadcastChannel: class { constructor() {} postMessage() {} close() {} },
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.runInNewContext(code, sandbox, { filename: jsPath });
  await new Promise((r) => setTimeout(r, 20));

  // 1. Dashboard cards: end_roll must show local file guide, NOT http://localhost:8080/EndRoll/index.html
  const grid = byId['widget-cards-grid'];
  assert.ok(grid && grid.children.length > 0, `dashboard cards should be rendered (status=${byId['server-status-badge'] && byId['server-status-badge'].textContent})`);
  const endRollCard = grid.children.find((c) => collectText(c).includes('エンドロール'));
  assert.ok(endRollCard, 'end_roll card should exist');
  const endRollCardText = collectText(endRollCard);
  assert.ok(endRollCardText.includes('templates/custom/EndRoll/'), 'end_roll card should mention OneComme 2-level path');
  assert.ok(endRollCardText.includes('ローカルファイル'), 'end_roll card should mention local file');
  assert.ok(!endRollCardText.includes('http://localhost:8080/EndRoll/index.html'), 'end_roll card must not show HTTP URL');
  assert.strictEqual(findButtons(endRollCard).filter((b) => b.textContent.includes('コピー')).length, 0, 'end_roll card must not have copy button');

  const clockCard = grid.children.find((c) => collectText(c).includes('時計'));
  assert.ok(clockCard, 'clock card should exist');
  assert.ok(collectText(clockCard).includes('http://localhost:8080/Clock/Date.html'), 'clock card should keep HTTP URL');

  // 2. Wizard step 4 OBS guide: end_roll must appear with local file guide and no HTTP URL copy
  byId['btn-open-wizard'].click();
  byId['btn-wiz-next-1'].click(); // 1 -> 2
  byId['btn-wiz-next-2'].click(); // 2 -> 3
  byId['btn-wiz-next-3'].click(); // 3 -> 4 (async save + setWizardStep(4) -> renderWizardObsGuide)
  await new Promise((r) => setTimeout(r, 20));

  const guideList = byId['wizard-obs-guide-list'];
  assert.ok(guideList && guideList.children.length >= 2, `wizard guide should include clock and end_roll (len=${guideList ? guideList.children.length : -1}, toast=${byId['toast-banner'] && byId['toast-banner'].textContent})`);
  const endRollGuide = guideList.children.find((c) => collectText(c).includes('エンドロール'));
  assert.ok(endRollGuide, 'wizard guide should include end_roll');
  const endRollGuideText = collectText(endRollGuide);
  assert.ok(endRollGuideText.includes('templates/custom/EndRoll/'), 'wizard end_roll guide should mention OneComme path');
  assert.ok(endRollGuideText.includes('ローカルファイル'), 'wizard end_roll guide should mention local file');
  assert.ok(!endRollGuideText.includes('http://localhost:8080/EndRoll/index.html'), 'wizard end_roll guide must not show HTTP URL');
  assert.strictEqual(findButtons(endRollGuide).filter((b) => b.textContent.includes('コピー')).length, 0, 'wizard end_roll guide must not have copy button');

  const clockGuide = guideList.children.find((c) => collectText(c).includes('時計'));
  assert.ok(clockGuide, 'wizard guide should include clock');
  assert.ok(collectText(clockGuide).includes('http://localhost:8080/Clock/Date.html'), 'wizard clock guide should keep HTTP URL');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script, admin_js_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Admin EndRoll UI test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_js_files_syntax_with_node_check(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary is not available in PATH")
        js_files = (
            os.path.join(REPO_ROOT, "Admin", "js", "admin.js"),
            os.path.join(REPO_ROOT, "shared", "widget-style.js"),
            os.path.join(REPO_ROOT, "Clock", "js", "clock.js"),
            os.path.join(REPO_ROOT, "Ticker", "js", "info.js"),
            os.path.join(REPO_ROOT, "StampAlert_Twitch", "js", "app.js"),
            os.path.join(REPO_ROOT, "CommentViewer", "js", "state-settings.js"),
        )
        for path in js_files:
            proc = subprocess.run(
                [node_bin, "--check", path],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, f"node --check failed for {path}: {proc.stderr}")


class TestWidgetStyleJsBehavior(unittest.TestCase):
    """shared/widget-style.js の Node ユニットテスト (T1/T3/T7)。"""

    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available in PATH")
        cls.widget_style_path = os.path.join(REPO_ROOT, "shared", "widget-style.js")

    def _run_node_script(self, test_body):
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

function createHarness(opts = {}) {
  const rootProps = {};
  const bodyClasses = new Set();
  const elementsById = {};
  const queryMap = opts.queryMap || {};
  const headChildren = [];
  const channels = [];

  const document = {
    documentElement: {
      style: {
        setProperty(k, v) { rootProps[k] = v; },
        getPropertyValue(k) { return rootProps[k] || ''; },
      },
    },
    body: {
      style: {},
      classList: {
        toggle(cls, force) {
          if (force === undefined) {
            if (bodyClasses.has(cls)) { bodyClasses.delete(cls); return false; }
            bodyClasses.add(cls); return true;
          }
          if (force) { bodyClasses.add(cls); return true; }
          bodyClasses.delete(cls); return false;
        },
        contains(cls) { return bodyClasses.has(cls); },
      },
    },
    head: {
      appendChild(el) {
        el.parentNode = this;
        headChildren.push(el);
        if (el.id) elementsById[el.id] = el;
      },
      removeChild(el) {
        const idx = headChildren.indexOf(el);
        if (idx >= 0) headChildren.splice(idx, 1);
        if (el.id && elementsById[el.id] === el) delete elementsById[el.id];
        el.parentNode = null;
      },
    },
    getElementById(id) {
      return elementsById[id] || (opts.elementsById && opts.elementsById[id]) || null;
    },
    querySelector(sel) {
      return queryMap[sel] || null;
    },
    createElement(tag) {
      return { tagName: tag.toUpperCase(), id: '', textContent: '', style: {}, parentNode: null };
    },
  };

  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this.onmessage = null;
      this.closed = false;
      channels.push(this);
    }
    postMessage(data) {
      for (const ch of channels) {
        if (ch !== this && !ch.closed && ch.name === this.name && typeof ch.onmessage === 'function') {
          ch.onmessage({ data });
        }
      }
    }
    close() {
      this.closed = true;
    }
  }

  const sandbox = {
    window: {
      location: { protocol: opts.protocol || 'http:' },
      OBSWidgetsEnv: opts.env || undefined,
    },
    document,
    BroadcastChannel: FakeBroadcastChannel,
    fetch: opts.fetch || (() => Promise.reject(new Error('network down'))),
    setInterval: () => 1,
    clearInterval: () => {},
    console,
  };
  sandbox.globalThis = sandbox;

  vm.runInNewContext(code, sandbox, { filename: jsPath });
  return {
    api: sandbox.window.OBSWidgetStyle,
    rootProps,
    bodyStyle: document.body.style,
    bodyClasses,
    elementsById,
    headChildren,
    channels,
  };
}

(async () => {
  __TEST_BODY__
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
""".replace("__TEST_BODY__", test_body)
        proc = subprocess.run(
            [self.node_bin, "-e", harness, self.widget_style_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_apply_widget_style_for_all_four_widgets(self):
        self._run_node_script(r"""
  // 1. clock
  {
    const h = createHarness();
    h.api.applyWidgetStyle('clock', {
      text_color: '#112233',
      accent_color: '#ABC',
      bg_color: '#000000',
      bg_opacity: 0.5,
      date_font_size: 24,
      time_font_size: 50,
      border_radius: 16,
      position: 'top-right',
      custom_css: '.clock-card { opacity: 0.9; }',
    });
    assert.strictEqual(h.rootProps['--text-color'], '#112233');
    assert.strictEqual(h.rootProps['--accent-color'], '#abc');
    assert.strictEqual(h.rootProps['--bg-color'], 'rgba(0, 0, 0, 0.5)');
    assert.strictEqual(h.rootProps['--date-font-size'], '24px');
    assert.strictEqual(h.rootProps['--time-font-size'], '50px');
    assert.strictEqual(h.rootProps['--border-radius'], '16px');
    assert.strictEqual(h.bodyStyle.alignItems, 'flex-start');
    assert.strictEqual(h.bodyStyle.justifyContent, 'flex-end');
    assert.strictEqual(h.elementsById['obs-widget-custom-css'].textContent, '.clock-card { opacity: 0.9; }');
  }

  // 2. ticker
  {
    const wrap = { style: {} };
    const badge = { style: {}, textContent: '' };
    let appliedCount = 0;
    const h = createHarness({
      elementsById: { 'ticker-wrap': wrap },
      queryMap: { '.ticker-badge': badge },
    });
    h.api.applyWidgetStyle('ticker', {
      text_color: '#ffffff',
      accent_color: '#06b6d4',
      bg_color: '#020617',
      bg_opacity: 0.85,
      font_size: 40,
      bar_height: 60,
      position: 'top',
      badge_text: 'LIVE',
    }, () => { appliedCount += 1; });
    assert.strictEqual(h.rootProps['--bar-background'], 'rgba(2, 6, 23, 0.85)');
    assert.strictEqual(h.rootProps['--font-size'], '40px');
    assert.strictEqual(h.rootProps['--bar-height'], '60px');
    assert.strictEqual(wrap.style.top, '0');
    assert.strictEqual(wrap.style.bottom, 'auto');
    assert.strictEqual(badge.textContent, 'LIVE');
    assert.strictEqual(badge.style.display, '');
    assert.strictEqual(appliedCount, 1);

    h.api.applyWidgetStyle('ticker', { badge_text: '   ', position: 'bottom' });
    assert.strictEqual(badge.style.display, 'none');
    assert.strictEqual(wrap.style.bottom, '0');
  }

  // 3. stamp_alert
  {
    const h = createHarness();
    h.api.applyWidgetStyle('stamp_alert', {
      stamp_size: 180,
      stop_left: 80,
      duration_sec: 8.5,
      shadow_opacity: 0.6,
      position: 'right',
    });
    assert.strictEqual(h.rootProps['--stamp-size'], '180px');
    assert.strictEqual(h.rootProps['--stop-left'], '80px');
    assert.strictEqual(h.rootProps['--stamp-duration'], '8.5s');
    assert.strictEqual(h.rootProps['--stamp-shadow'], 'drop-shadow(0 6px 14px rgba(0, 0, 0, 0.6))');
    assert.strictEqual(h.bodyClasses.has('stamp-pos-right'), true);
  }

  // 4. comment_viewer
  {
    let received = null;
    const h = createHarness();
    h.api.applyWidgetStyle('comment_viewer', {
      font_size: 20,
      text_color: '#f8fafc',
      accent_color: '#f59e0b',
      bg_color: '#1e1b4b',
      bg_opacity: 0.9,
    }, (s) => { received = s; });
    assert.strictEqual(h.rootProps['--cv-font-size'], '20px');
    assert.strictEqual(h.rootProps['--cv-text-color'], '#f8fafc');
    assert.strictEqual(h.rootProps['--cv-accent-color'], '#f59e0b');
    assert.strictEqual(h.rootProps['--cv-bg-color'], 'rgba(30, 27, 75, 0.9)');
    assert.strictEqual(received.accent_color, '#f59e0b');
  }
""")

    def test_sanitize_custom_css_repeated_calls_do_not_bypass(self):
        self._run_node_script(r"""
  const h = createHarness();
  const dangerousSamples = [
    "@import url('https://evil.example/a.css');",
    'body { background: url(https://evil.example/x.png); }',
    'body { width: expression(alert(1)); }',
    'a { color: javascript:alert(1); }',
    'a { color: vbscript:msgbox(1); }',
    'body { behavior: url(xss.htc); }',
    'body { -moz-binding: url(xss.xml#xss); }',
    'body {} </style><script>alert(1)</script>',
    '<script>alert(1)</script>',
  ];
  for (const sample of dangerousSamples) {
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `1st call must reject: ${sample}`);
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `2nd call must reject: ${sample}`);
    assert.strictEqual(h.api.sanitizeCustomCss(sample), '', `3rd call must reject: ${sample}`);
  }
  const safe = '.clock-card { letter-spacing: 0.05em; }';
  assert.strictEqual(h.api.sanitizeCustomCss(safe), safe);
  assert.strictEqual(h.api.sanitizeCustomCss('a'.repeat(5000)).length, 4000);
""")

    def test_init_widget_style_sync_fallback_when_server_unreachable(self):
        self._run_node_script(r"""
  // Network rejection fallback
  {
    const h = createHarness({
      fetch: () => Promise.reject(new Error('ECONNREFUSED')),
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.deepStrictEqual(h.rootProps, {});
  }

  // HTTP 500 fallback
  {
    const h = createHarness({
      fetch: () => Promise.resolve({ ok: false, status: 500, json: async () => ({}) }),
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.deepStrictEqual(h.rootProps, {});
  }

  // file:// without API_BASE does not call fetch
  {
    let fetchCalls = 0;
    const h = createHarness({
      protocol: 'file:',
      fetch: () => { fetchCalls += 1; return Promise.resolve({ ok: true, json: async () => ({}) }); },
    });
    h.api.initWidgetStyleSync('clock', { pollMs: 0 });
    await new Promise((r) => setTimeout(r, 10));
    assert.strictEqual(fetchCalls, 0);
    assert.deepStrictEqual(h.rootProps, {});
  }
""")

    def test_init_widget_style_sync_epoch_prevents_stale_fetch_overwrite(self):
        self._run_node_script(r"""
  let resolveFetch;
  const fetchPromise = new Promise((resolve) => { resolveFetch = resolve; });
  const h = createHarness({
    fetch: () => fetchPromise,
  });

  h.api.initWidgetStyleSync('clock', { pollMs: 0 });

  // While initial /api/config fetch is still in-flight, BroadcastChannel delivers a newer style
  h.api.broadcastStyleUpdate('clock', { text_color: '#22ff00', time_font_size: 64 });
  assert.strictEqual(h.rootProps['--text-color'], '#22ff00');
  assert.strictEqual(h.rootProps['--time-font-size'], '64px');

  // Now the older fetch resolves with stale style values
  resolveFetch({
    ok: true,
    json: async () => ({
      widget_styles: {
        clock: { text_color: '#111111', time_font_size: 20 },
      },
    }),
  });
  await new Promise((r) => setTimeout(r, 10));

  // Epoch guard must keep the newer BroadcastChannel values
  assert.strictEqual(h.rootProps['--text-color'], '#22ff00');
  assert.strictEqual(h.rootProps['--time-font-size'], '64px');
""")


class TestWizardConfigStateDetection(_AdminServerTestBase):
    """Issue #181: 初期セットアップウィザードの現在構成反映・異常系耐性テスト (T2/T3/T4/T7/T9)。"""

    def test_fresh_environment_all_unconfigured_and_read_only(self):
        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        self.assertEqual(cfg["config_status"]["status"], "missing")
        self.assertEqual(set(cfg["configured_widgets"].keys()), set(server_config.KNOWN_WIDGET_IDS))
        self.assertEqual(set(cfg["wizard_initial_enabled"].keys()), set(server_config.KNOWN_WIDGET_IDS))
        for wid in server_config.KNOWN_WIDGET_IDS:
            self.assertFalse(cfg["configured_widgets"][wid], f"{wid} should be unconfigured")
            self.assertFalse(cfg["wizard_initial_enabled"][wid], f"{wid} should be unchecked")
        # 読み取り専用検査で未存在ファイルを作成しないこと (T4)
        self.assertEqual(os.listdir(self._tmpdir.name), [])

    def test_existing_environment_without_enabled_widgets_reflects_actual_config(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "client_id": "cid-real",
                "access_token": "tok-real",
                "current_ticker": "配信開始しました",
                "widget_styles": {
                    "clock": {"preset": "neon"},
                    "stamp_alert": {"position": "right"},
                },
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.05}, f)
        with open(os.path.join(self._tmpdir.name, "voice_command_config.json"), "w", encoding="utf-8") as f:
            json.dump({"enabled": True}, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        expected_true = {"comment_viewer", "png_avatar", "voice_command", "clock", "ticker", "stamp_alert"}
        expected_false = {"screen_share_annotate", "midi_keyboard", "end_roll"}
        for wid in expected_true:
            self.assertTrue(cfg["configured_widgets"][wid], f"{wid} should be configured")
            self.assertTrue(cfg["wizard_initial_enabled"][wid], f"{wid} should be initially checked")
        for wid in expected_false:
            self.assertFalse(cfg["configured_widgets"][wid], f"{wid} should be unconfigured (T9)")
            self.assertFalse(cfg["wizard_initial_enabled"][wid], f"{wid} should be unchecked (T9)")

        # enabled_widgets を含まない別設定保存（api_token / obs_password 等）で
        # DEFAULT_ENABLED_WIDGETS が明示設定として固定化されないこと
        server_config.save_twitch_config({"obs_password": "pw-keep"})
        with open(self.config_path, "r", encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertNotIn("enabled_widgets", on_disk)
        self.assertEqual(server_config.get_explicit_enabled_widgets(), {})

    def test_explicit_enabled_widgets_respected_independently_from_configured_badge(self):
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "enabled_widgets": {
                    "png_avatar": False,
                    "end_roll": True,
                    "screen_share_annotate": True,
                    "midi_keyboard": False,
                },
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.04}, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))

        # png_avatar: 設定済みバッジは True だが、明示オフを尊重してチェックは False
        self.assertTrue(cfg["configured_widgets"]["png_avatar"])
        self.assertFalse(cfg["wizard_initial_enabled"]["png_avatar"])
        # T9: サーバー側設定ファイルを持たない 3 機能は明示 enabled_widgets のみで判定
        self.assertTrue(cfg["configured_widgets"]["end_roll"])
        self.assertTrue(cfg["wizard_initial_enabled"]["end_roll"])
        self.assertTrue(cfg["configured_widgets"]["screen_share_annotate"])
        self.assertTrue(cfg["wizard_initial_enabled"]["screen_share_annotate"])
        self.assertFalse(cfg["configured_widgets"]["midi_keyboard"])
        self.assertFalse(cfg["wizard_initial_enabled"]["midi_keyboard"])

    def test_observability_boundaries_and_auxiliary_signals(self):
        # 1. Twitch 認証のみでは comment_viewer=True, stamp_alert=False (T9)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({"client_id": "cid", "access_token": "tok"}, f)
        server_config._CONFIG_CACHE["key"] = None
        detected = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected["comment_viewer"])
        self.assertFalse(detected["stamp_alert"])

        # 2. プレースホルダ (YOUR_..., @your_channel) や pngtuber_config.example.json は未設定扱い (T3/T4)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "client_id": "YOUR_CLIENT_ID",
                "access_token": "YOUR_ACCESS_TOKEN",
                "channel_name": "YOUR_CHANNEL_NAME",
                "youtube_handle": "@your_channel",
                "pngtuber_source_name": "   ",
            }, f)
        with open(os.path.join(self._tmpdir.name, "pngtuber_config.example.json"), "w", encoding="utf-8") as f:
            json.dump({"open_threshold": 0.03}, f)
        server_config._CONFIG_CACHE["key"] = None
        detected_placeholder = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        for wid in server_config.KNOWN_WIDGET_IDS:
            self.assertFalse(detected_placeholder[wid], f"placeholder must not mark {wid} configured")

        # 3. comment_viewer_users.json と pngtuber_images/ のカスタム画像で検出されること
        with open(os.path.join(self._tmpdir.name, "comment_viewer_users.json"), "w", encoding="utf-8") as f:
            json.dump({"twitch:alice": {"call_name": "Alice"}}, f)
        img_dir = os.path.join(self._tmpdir.name, "pngtuber_images")
        os.makedirs(img_dir, exist_ok=True)
        with open(os.path.join(img_dir, "avatar.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")
        detected_aux = server_config.detect_configured_widgets(
            server_config.load_twitch_config(),
            explicit_enabled_widgets=server_config.get_explicit_enabled_widgets(),
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected_aux["comment_viewer"])
        self.assertTrue(detected_aux["png_avatar"])

    def test_corrupt_auxiliary_and_partial_invalid_types_fail_safely_without_side_effects(self):
        # 破損・非 UTF-8・ルート非オブジェクトの補助設定ファイル
        pt_path = os.path.join(self._tmpdir.name, "pngtuber_config.json")
        vc_path = os.path.join(self._tmpdir.name, "voice_command_config.json")
        users_path = os.path.join(self._tmpdir.name, "comment_viewer_users.json")
        with open(pt_path, "w", encoding="utf-8") as f:
            f.write("{invalid json")
        with open(vc_path, "wb") as f:
            f.write(b"\xff\xfe\xfd")
        with open(users_path, "w", encoding="utf-8") as f:
            f.write("[]")

        # 型不正混入の enabled_widgets (T3)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({
                "enabled_widgets": {
                    "clock": "true",
                    "ticker": 1,
                    "png_avatar": None,
                    "end_roll": True,
                },
            }, f)

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertFalse(cfg["configured_widgets"]["png_avatar"])
        self.assertFalse(cfg["configured_widgets"]["voice_command"])
        self.assertFalse(cfg["configured_widgets"]["comment_viewer"])
        self.assertFalse(cfg["wizard_initial_enabled"]["clock"])
        self.assertFalse(cfg["wizard_initial_enabled"]["ticker"])
        self.assertFalse(cfg["wizard_initial_enabled"]["png_avatar"])
        self.assertTrue(cfg["wizard_initial_enabled"]["end_roll"])

        # 補助ファイルが退避・削除・上書きされていないこと (T4/T7)
        with open(pt_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{invalid json")
        with open(vc_path, "rb") as f:
            self.assertEqual(f.read(), b"\xff\xfe\xfd")
        with open(users_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "[]")

    def test_corrupt_twitch_config_returns_corrupt_status_and_blocks_save(self):
        corrupt_body = "{not-valid-json"
        with open(self.config_path, "w", encoding="utf-8") as f:
            f.write(corrupt_body)
        server_config._CONFIG_CACHE["key"] = None

        st, _, raw = _http_request(self.port, "GET", "/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw.decode("utf-8"))
        self.assertEqual(cfg["config_status"]["status"], "corrupt")

        st_save, _, _ = _http_request(
            self.port,
            "POST",
            "/api/twitch/save-config",
            body={"wizard_completed": True},
        )
        self.assertEqual(st_save, 409)
        with open(self.config_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt_body)

    def test_default_production_constants_path_smoke(self):
        # デフォルト引数・本番定数参照の経路を検証 (T7)
        with mock.patch.object(server_config, "CONFIG_FILE", server_config._DEFAULT_CONFIG_FILE):
            server_config._CONFIG_CACHE["key"] = None
            res = server_config.detect_configured_widgets()
            self.assertEqual(set(res.keys()), set(server_config.KNOWN_WIDGET_IDS))
            for wid, val in res.items():
                self.assertIsInstance(val, bool, f"{wid} must be bool")

    def test_env_local_path_isolation_and_non_utf8_fallback(self):
        # 1. ENV_LOCAL_JS_FILE が存在しても、分離された data_dir (resolved_base=None) では参照しない
        polluted_env = os.path.join(self._tmpdir.name, "polluted-env.local.js")
        with open(polluted_env, "w", encoding="utf-8") as f:
            f.write("window.OBS_WIDGET_ENV = { PNGTUBER_SOURCE_NAME: 'PollutedPng' };\n")
        with mock.patch.object(server_config, "ENV_LOCAL_JS_FILE", polluted_env):
            detected_isolated = server_config.detect_configured_widgets(
                {},
                explicit_enabled_widgets={},
                data_dir=self._tmpdir.name,
            )
            self.assertFalse(detected_isolated["png_avatar"])

        # 2. base_dir 配下の shared/env-config.local.js は正常に検出される
        base_dir = os.path.join(self._tmpdir.name, "base_ok")
        shared_dir = os.path.join(base_dir, "shared")
        os.makedirs(shared_dir, exist_ok=True)
        env_ok = os.path.join(shared_dir, "env-config.local.js")
        with open(env_ok, "w", encoding="utf-8") as f:
            f.write("window.OBS_WIDGET_ENV = { PNGTUBER_SOURCE_NAME: 'RealPngSource' };\n")
        detected_base = server_config.detect_configured_widgets(
            {},
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
            base_dir=base_dir,
        )
        self.assertTrue(detected_base["png_avatar"])

        # 3. 非 UTF-8 破損の shared/env-config.local.js でも例外を落とさず安全にフォールバック (T4)
        base_corrupt = os.path.join(self._tmpdir.name, "base_corrupt")
        shared_corrupt = os.path.join(base_corrupt, "shared")
        os.makedirs(shared_corrupt, exist_ok=True)
        env_corrupt = os.path.join(shared_corrupt, "env-config.local.js")
        with open(env_corrupt, "wb") as f:
            f.write(b"\xff\xfe\xfd\x80\x81")
        obs_names = server_config.read_env_local_obs_names(env_file=env_corrupt)
        self.assertEqual(obs_names.get("pngtuber_source_name"), "")
        detected_corrupt = server_config.detect_configured_widgets(
            {},
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
            base_dir=base_corrupt,
        )
        self.assertFalse(detected_corrupt["png_avatar"])

        # GET /api/config 経路でも非 UTF-8 env-config.local.js で 500 にならないこと
        corrupt_cfg_path = os.path.join(base_corrupt, "twitch_config.json")
        with mock.patch.object(server_config, "BASE_DIR", base_corrupt), \
             mock.patch.object(server_config, "DATA_DIR", base_corrupt), \
             mock.patch.object(server_config, "_DEFAULT_CONFIG_FILE", corrupt_cfg_path), \
             mock.patch.object(server_config, "CONFIG_FILE", corrupt_cfg_path):
            server_config._CONFIG_CACHE["key"] = None
            st, _, raw = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(st, 200)
            cfg = json.loads(raw.decode("utf-8"))
            self.assertFalse(cfg["configured_widgets"]["png_avatar"])

    def test_viewer_settings_and_widget_styles_invalid_types_not_marked_configured(self):
        # T3: 不正型混入で設定済みと誤判定しないこと
        bad_cfg = {
            "viewer_settings": {
                "tts_enabled": "true",
                "voicevox_url": 12345,
                "speaker_id": None,
                "tts_speed": "invalid",
                "tts_volume": True,
                "read_username": 1,
                "max_comments": float("nan"),
            },
            "widget_styles": {
                "clock": {
                    "preset": 999,
                    "bg_opacity": None,
                    "time_font_size": "large",
                },
                "stamp_alert": {
                    "duration_sec": True,
                    "position": None,
                },
            },
        }
        detected_bad = server_config.detect_configured_widgets(
            bad_cfg,
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
        )
        self.assertFalse(detected_bad["comment_viewer"])
        self.assertFalse(detected_bad["clock"])
        self.assertFalse(detected_bad["stamp_alert"])

        # 正常型の変更は引き続き設定済みとして検出されること
        good_cfg = {
            "viewer_settings": {"speaker_id": 13},
            "widget_styles": {
                "clock": {"preset": "neon"},
                "stamp_alert": {"position": "right"},
            },
        }
        detected_good = server_config.detect_configured_widgets(
            good_cfg,
            explicit_enabled_widgets={},
            data_dir=self._tmpdir.name,
        )
        self.assertTrue(detected_good["comment_viewer"])
        self.assertTrue(detected_good["clock"])
        self.assertTrue(detected_good["stamp_alert"])


class TestAdminWizardJsBehavior(unittest.TestCase):
    """Admin/js/admin.js のウィザード状態反映・世代ガード・非破壊保存の Node VM テスト (Issue #181)。"""

    @classmethod
    def setUpClass(cls):
        cls.node_bin = shutil.which("node")
        if not cls.node_bin:
            raise unittest.SkipTest("node binary is not available in PATH")
        cls.admin_js_path = os.path.join(REPO_ROOT, "Admin", "js", "admin.js")

    def _run_admin_script(self, test_body):
        harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[1];
const code = fs.readFileSync(jsPath, 'utf8');

class FakeEl {
  constructor(tag, id = '') {
    this.tagName = String(tag || 'div').toUpperCase();
    this.id = id;
    this.className = '';
    this.textContent = '';
    this.value = '';
    this.type = '';
    this.checked = false;
    this.hidden = false;
    this.disabled = false;
    this.style = {};
    this.dataset = {};
    this.children = [];
    this._listeners = {};
    const clsSet = new Set();
    this.classList = {
      add: (c) => clsSet.add(c),
      remove: (c) => clsSet.delete(c),
      toggle: (c, f) => {
        if (f === undefined) {
          if (clsSet.has(c)) { clsSet.delete(c); return false; }
          clsSet.add(c); return true;
        }
        if (f) clsSet.add(c); else clsSet.delete(c);
        return Boolean(f);
      },
      contains: (c) => clsSet.has(c),
    };
  }
  set innerHTML(v) { if (v === '') this.children = []; }
  get innerHTML() { return ''; }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener(evt, fn) { (this._listeners[evt] ||= []).push(fn); }
  click() { for (const fn of (this._listeners.click || [])) fn({ target: this }); }
  dispatchChange() { for (const fn of (this._listeners.change || [])) fn({ target: this }); }
  scrollIntoView() {}
}

function collectText(el) {
  return (el.textContent || '') + ' ' + (el.children || []).map(collectText).join(' ');
}

function findNodes(el, pred, out = []) {
  if (pred(el)) out.push(el);
  for (const c of (el.children || [])) findNodes(c, pred, out);
  return out;
}

function bootAdmin(fetchImpl) {
  const byId = {};
  const document = {
    getElementById(id) {
      if (!byId[id]) {
        const el = new FakeEl('div', id);
        if (id === 'wizard-section' || id === 'config-error-banner' || id === 'toast-banner') {
          el.hidden = true;
        }
        byId[id] = el;
      }
      return byId[id];
    },
    createElement(tag) { return new FakeEl(tag); },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    body: new FakeEl('body'),
  };

  const sandbox = {
    window: {
      location: { origin: 'http://localhost:8080', hostname: 'localhost', protocol: 'http:', port: '8080', hash: '' },
      addEventListener() {},
      open() {},
    },
    document,
    navigator: { clipboard: { writeText: async () => {} } },
    fetch: fetchImpl,
    setTimeout,
    clearTimeout,
    BroadcastChannel: class { constructor() {} postMessage() {} close() {} },
    console,
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(code, sandbox, { filename: jsPath });
  return { byId, sandbox };
}

(async () => {
  __TEST_BODY__
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
""".replace("__TEST_BODY__", test_body)
        proc = subprocess.run(
            [self.node_bin, "-e", harness, self.admin_js_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Admin wizard JS test failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )

    def test_wizard_displays_configured_badges_and_refetches_on_reopen(self):
        self._run_admin_script(r"""
  let configCalls = 0;
  let currentCfg = {
    wizard_completed: true,
    config_status: { status: 'ok' },
    enabled_widgets: { comment_viewer: true, clock: true, ticker: true, png_avatar: false },
    configured_widgets: { comment_viewer: true, png_avatar: true, voice_command: false, clock: false, ticker: true, stamp_alert: false, screen_share_annotate: false, midi_keyboard: false, end_roll: false },
    wizard_initial_enabled: { comment_viewer: true, png_avatar: false, voice_command: false, clock: false, ticker: true, stamp_alert: false, screen_share_annotate: false, midi_keyboard: false, end_roll: false },
    obs_ws_port: 4455,
    obs_password_configured: true,
    streamer_name: 'Alice',
    channel_name: 'alice_ch',
    youtube_handle: '@alice',
    widget_styles: {},
    ticker_presets: [],
  };
  const { byId } = bootAdmin(async (url, opts) => {
    if (String(url).startsWith('/api/config')) {
      configCalls += 1;
      assert.strictEqual(opts && opts.cache, 'no-store');
      return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(currentCfg)) };
    }
    return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
  });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(configCalls, 1);

  // 手動起動 (#btn-open-wizard) で /api/config が再取得される
  byId['btn-open-wizard'].click();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(configCalls, 2);

  const freeLabels = byId['wizard-widgets-free'].children;
  const extLabels = byId['wizard-widgets-ext'].children;
  const allLabels = [...freeLabels, ...extLabels];
  const byWid = {};
  for (const lbl of allLabels) {
    const chk = findNodes(lbl, (n) => n.tagName === 'INPUT')[0];
    const badges = findNodes(lbl, (n) => String(n.className || '').includes('badge-configured'));
    byWid[chk.dataset.widgetId] = { checked: chk.checked, hasBadge: badges.length > 0 };
  }
  assert.deepStrictEqual(byWid.comment_viewer, { checked: true, hasBadge: true });
  assert.deepStrictEqual(byWid.ticker, { checked: true, hasBadge: true });
  // 設定済みだが明示オフ -> チェックオフ + 設定済みバッジあり
  assert.deepStrictEqual(byWid.png_avatar, { checked: false, hasBadge: true });
  // 未設定 -> チェックオフ + バッジなし
  assert.deepStrictEqual(byWid.clock, { checked: false, hasBadge: false });
  assert.deepStrictEqual(byWid.voice_command, { checked: false, hasBadge: false });

  // サーバー側で voice_command が設定された後、#btn-rerun-wizard で再取得反映される
  currentCfg.configured_widgets.voice_command = true;
  currentCfg.wizard_initial_enabled.voice_command = true;
  byId['btn-rerun-wizard'].click();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(configCalls, 3);
  const vcLabel = [...byId['wizard-widgets-free'].children].find((l) => {
    const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
    return chk && chk.dataset.widgetId === 'voice_command';
  });
  assert.strictEqual(findNodes(vcLabel, (n) => n.tagName === 'INPUT')[0].checked, true);
  assert.strictEqual(findNodes(vcLabel, (n) => String(n.className || '').includes('badge-configured')).length, 1);
""")

    def test_open_wizard_epoch_discards_stale_and_post_close_responses(self):
        self._run_admin_script(r"""
  let callNum = 0;
  let resolveSlow = null;
  let resolveFast = null;
  const baseCfg = {
    wizard_completed: true,
    config_status: { status: 'ok' },
    enabled_widgets: { clock: false },
    configured_widgets: { clock: false },
    wizard_initial_enabled: { clock: false },
    obs_ws_port: 4455,
    obs_password_configured: false,
    streamer_name: 'Initial',
    channel_name: '',
    youtube_handle: '',
    widget_styles: {},
    ticker_presets: [],
  };
  const { byId } = bootAdmin((url) => {
    if (String(url).startsWith('/api/config')) {
      callNum += 1;
      if (callNum === 1) {
        return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(baseCfg)) });
      }
      if (callNum === 2) {
        return new Promise((r) => { resolveSlow = r; });
      }
      if (callNum === 3) {
        return new Promise((r) => { resolveFast = r; });
      }
      return new Promise((r) => { resolveSlow = r; });
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) });
  });
  await new Promise((r) => setTimeout(r, 20));

  // 1. 連打: 1 回目 (slow) の後に 2 回目 (fast) を発火 -> fast 確定後に slow が返っても上書きされない (T1)
  byId['btn-open-wizard'].click();
  byId['btn-open-wizard'].click();
  resolveFast({
    ok: true,
    status: 200,
    json: async () => ({ ...baseCfg, streamer_name: 'NewerName', wizard_initial_enabled: { clock: true }, configured_widgets: { clock: true } }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(byId['wiz-streamer-name'].value, 'NewerName');

  resolveSlow({
    ok: true,
    status: 200,
    json: async () => ({ ...baseCfg, streamer_name: 'StaleName', wizard_initial_enabled: { clock: false }, configured_widgets: { clock: false } }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(byId['wiz-streamer-name'].value, 'NewerName');

  // 2. closeWizard() 後に遅延応答が返っても上書きしない (T1)
  byId['btn-open-wizard'].click();
  byId['btn-close-wizard'].click();
  assert.strictEqual(byId['wizard-section'].hidden, true);
  resolveSlow({
    ok: true,
    status: 200,
    json: async () => ({ ...baseCfg, streamer_name: 'AfterCloseStale' }),
  });
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(byId['wiz-streamer-name'].value, 'NewerName');
""")

    def test_common_save_sync_and_wizard_non_destructive_completion(self):
        self._run_admin_script(r"""
  const saveCalls = [];
  let serverCfg = {
    wizard_completed: true,
    config_status: { status: 'ok' },
    enabled_widgets: { comment_viewer: true, ticker: true, clock: false },
    configured_widgets: { comment_viewer: true, ticker: true, clock: false },
    wizard_initial_enabled: { comment_viewer: true, ticker: true, clock: false },
    obs_ws_port: 4455,
    obs_password_configured: true,
    streamer_name: 'OldName',
    channel_name: 'old_ch',
    youtube_handle: '@old_yt',
    widget_styles: {},
    ticker_presets: [],
  };
  const { byId } = bootAdmin(async (url, opts) => {
    if (String(url).startsWith('/api/config')) {
      return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(serverCfg)) };
    }
    if (String(url).startsWith('/api/twitch/save-config')) {
      const body = JSON.parse(opts.body || '{}');
      saveCalls.push(body);
      Object.assign(serverCfg, body);
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
  });
  await new Promise((r) => setTimeout(r, 20));

  // 共通設定タブで値を更新して保存 -> ウィザード入力欄へ同期されること
  byId['common-obs-port'].value = '4466';
  byId['common-streamer-name'].value = 'UpdatedStreamer';
  byId['common-channel-name'].value = 'updated_ch';
  byId['common-youtube-handle'].value = '@updated_yt';
  byId['btn-common-save'].click();
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(byId['wiz-obs-port'].value, '4466');
  assert.strictEqual(byId['wiz-streamer-name'].value, 'UpdatedStreamer');
  assert.strictEqual(byId['wiz-channel-name'].value, 'updated_ch');
  assert.strictEqual(byId['wiz-youtube-handle'].value, '@updated_yt');
  saveCalls.length = 0;

  // ウィザードを再実行して変更せずに Step 1 -> 4 -> 完了
  byId['btn-open-wizard'].click();
  await new Promise((r) => setTimeout(r, 20));
  byId['btn-wiz-next-1'].click();
  byId['btn-wiz-next-2'].click();
  byId['btn-wiz-next-3'].click();
  await new Promise((r) => setTimeout(r, 15));
  // Step 3 は未変更なので save-config を呼ばない (T2)
  assert.strictEqual(saveCalls.length, 0);

  byId['btn-wiz-finish'].click();
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(saveCalls.length, 1);
  assert.strictEqual(saveCalls[0].wizard_completed, true);
  assert.strictEqual(saveCalls[0].enabled_widgets.comment_viewer, true);
  assert.strictEqual(saveCalls[0].enabled_widgets.ticker, true);
  assert.strictEqual(serverCfg.streamer_name, 'UpdatedStreamer');
  assert.strictEqual(serverCfg.channel_name, 'updated_ch');
  assert.strictEqual(serverCfg.youtube_handle, '@updated_yt');

  // Step 3 で streamer_name のみ変更した場合は dirty フィールドのみ送信される
  saveCalls.length = 0;
  byId['btn-open-wizard'].click();
  await new Promise((r) => setTimeout(r, 20));
  byId['wiz-streamer-name'].value = 'RenamedOnly';
  byId['btn-wiz-next-3'].click();
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(saveCalls.length, 1);
  assert.deepStrictEqual(saveCalls[0], { streamer_name: 'RenamedOnly' });
""")

    def test_wizard_guards_save_on_fetch_error_and_corrupt_config(self):
        self._run_admin_script(r"""
  // 1. openWizard() 時の /api/config 失敗で保存がガードされる (T2)
  {
    let cfgCalls = 0;
    const saveCalls = [];
    const { byId } = bootAdmin(async (url, opts) => {
      if (String(url).startsWith('/api/config')) {
        cfgCalls += 1;
        if (cfgCalls === 1) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              wizard_completed: true,
              config_status: { status: 'ok' },
              enabled_widgets: { comment_viewer: true },
              configured_widgets: { comment_viewer: true },
              wizard_initial_enabled: { comment_viewer: true },
              obs_ws_port: 4455,
              obs_password_configured: false,
              streamer_name: 'SafeName',
              channel_name: '',
              youtube_handle: '',
              widget_styles: {},
              ticker_presets: [],
            }),
          };
        }
        return { ok: false, status: 500, json: async () => ({}) };
      }
      if (String(url).startsWith('/api/twitch/save-config')) {
        saveCalls.push(opts && opts.body);
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    });
    await new Promise((r) => setTimeout(r, 20));

    byId['btn-open-wizard'].click();
    await new Promise((r) => setTimeout(r, 20));
    byId['btn-wiz-obs-save'].click();
    byId['wiz-streamer-name'].value = 'ShouldNotSave';
    byId['btn-wiz-next-3'].click();
    byId['btn-wiz-finish'].click();
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(saveCalls.length, 0, 'must not save when /api/config refresh failed');
    assert.ok(byId['toast-banner'].textContent.includes('停止'), 'should show guard warning toast');
  }

  // 2. config_status === 'corrupt' 時に警告バナー表示＋保存ガード (T2/T4)
  {
    const saveCalls = [];
    const { byId } = bootAdmin(async (url, opts) => {
      if (String(url).startsWith('/api/config')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            wizard_completed: false,
            config_status: { status: 'corrupt', error: 'invalid_json' },
            enabled_widgets: {},
            configured_widgets: {},
            wizard_initial_enabled: {},
            obs_ws_port: 4455,
            obs_password_configured: false,
            streamer_name: '',
            channel_name: '',
            youtube_handle: '',
            widget_styles: {},
            ticker_presets: [],
          }),
        };
      }
      if (String(url).startsWith('/api/twitch/save-config')) {
        saveCalls.push(opts && opts.body);
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    });
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(byId['config-error-banner'].hidden, false);
    byId['btn-wiz-finish'].click();
    await new Promise((r) => setTimeout(r, 20));
    assert.strictEqual(saveCalls.length, 0, 'must not save when config is corrupt');
  }
""")

    def test_open_wizard_inflight_guards_checkbox_and_saves(self):
        self._run_admin_script(r"""
  let cfgCalls = 0;
  let resolveRefetch = null;
  const saveCalls = [];
  const initialCfg = {
    wizard_completed: true,
    config_status: { status: 'ok' },
    enabled_widgets: { comment_viewer: true, clock: false },
    configured_widgets: { comment_viewer: true, clock: false },
    wizard_initial_enabled: { comment_viewer: true, clock: false },
    obs_ws_port: 4455,
    obs_password_configured: false,
    streamer_name: 'OldName',
    channel_name: '',
    youtube_handle: '',
    widget_styles: {},
    ticker_presets: [],
  };
  const { byId } = bootAdmin((url, opts) => {
    if (String(url).startsWith('/api/config')) {
      cfgCalls += 1;
      if (cfgCalls === 1) {
        return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(initialCfg)) });
      }
      return new Promise((r) => { resolveRefetch = r; });
    }
    if (String(url).startsWith('/api/twitch/save-config')) {
      saveCalls.push(JSON.parse((opts && opts.body) || '{}'));
    }
    return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) });
  });
  await new Promise((r) => setTimeout(r, 20));

  // 再取得インフライト中: チェックボックス無効化・保存系ボタン全ガード (T1/T2)
  byId['btn-open-wizard'].click();
  const clockLabel = [...byId['wizard-widgets-free'].children].find((l) => {
    const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
    return chk && chk.dataset.widgetId === 'clock';
  });
  const clockChk = findNodes(clockLabel, (n) => n.tagName === 'INPUT')[0];
  assert.strictEqual(clockChk.disabled, true);
  assert.strictEqual(byId['btn-wiz-obs-save'].disabled, true);
  assert.strictEqual(byId['btn-wiz-finish'].disabled, true);

  // インフライト中にチェック変更を試みても元に戻される
  clockChk.checked = true;
  clockChk.dispatchChange();
  assert.strictEqual(clockChk.checked, false);

  // インフライト中の保存操作はすべて拒否される
  byId['btn-wiz-obs-save'].click();
  byId['wiz-streamer-name'].value = 'InflightEdit';
  byId['btn-wiz-next-3'].click();
  byId['btn-wiz-finish'].click();
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(saveCalls.length, 0, 'must not save while wizard config refetch is in-flight');
  assert.ok(byId['toast-banner'].textContent.includes('読み込み中'));

  // 再取得完了後はガード解除され、最新構成が反映・保存可能になる
  resolveRefetch({
    ok: true,
    status: 200,
    json: async () => ({
      ...initialCfg,
      streamer_name: 'FreshName',
      configured_widgets: { comment_viewer: true, clock: true },
      wizard_initial_enabled: { comment_viewer: true, clock: true },
    }),
  });
  await new Promise((r) => setTimeout(r, 20));
  assert.strictEqual(byId['btn-wiz-obs-save'].disabled, false);
  assert.strictEqual(byId['btn-wiz-finish'].disabled, false);
  const refreshedClockLabel = [...byId['wizard-widgets-free'].children].find((l) => {
    const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
    return chk && chk.dataset.widgetId === 'clock';
  });
  const refreshedClockChk = findNodes(refreshedClockLabel, (n) => n.tagName === 'INPUT')[0];
  assert.strictEqual(refreshedClockChk.disabled, false);
  assert.strictEqual(refreshedClockChk.checked, true);

  byId['btn-wiz-finish'].click();
  await new Promise((r) => setTimeout(r, 15));
  assert.strictEqual(saveCalls.length, 1);
  assert.strictEqual(saveCalls[0].enabled_widgets.clock, true);
""")

    def test_wizard_finish_syncs_t9_configured_widgets_and_step3_blocked_warning(self):
        self._run_admin_script(r"""
  // 1. btn-wiz-finish 成功時に T9 の 3 機能の configuredWidgets が即時同期される
  {
    let cfgCalls = 0;
    let resolvePending = null;
    const baseCfg = {
      wizard_completed: true,
      config_status: { status: 'ok' },
      enabled_widgets: {},
      configured_widgets: { screen_share_annotate: false, midi_keyboard: false, end_roll: false },
      wizard_initial_enabled: { screen_share_annotate: false, midi_keyboard: false, end_roll: false },
      obs_ws_port: 4455,
      obs_password_configured: false,
      streamer_name: '',
      channel_name: '',
      youtube_handle: '',
      widget_styles: {},
      ticker_presets: [],
    };
    const { byId } = bootAdmin((url) => {
      if (String(url).startsWith('/api/config')) {
        cfgCalls += 1;
        if (cfgCalls <= 2) {
          return Promise.resolve({ ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(baseCfg)) });
        }
        return new Promise((r) => { resolvePending = r; });
      }
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ status: 'ok' }) });
    });
    await new Promise((r) => setTimeout(r, 20));

    // ウィザードを開いて end_roll を有効化し、完了保存する
    byId['btn-open-wizard'].click();
    await new Promise((r) => setTimeout(r, 20));
    const allLabels1 = [...byId['wizard-widgets-free'].children, ...byId['wizard-widgets-ext'].children];
    const endRollLabel = allLabels1.find((l) => {
      const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
      return chk && chk.dataset.widgetId === 'end_roll';
    });
    const endRollChk = findNodes(endRollLabel, (n) => n.tagName === 'INPUT')[0];
    endRollChk.checked = true;
    endRollChk.dispatchChange();
    byId['btn-wiz-finish'].click();
    await new Promise((r) => setTimeout(r, 20));

    // 再オープン直後（/api/config 応答前）の初期描画で end_roll に「設定済み」バッジが表示される
    byId['btn-open-wizard'].click();
    const allLabels2 = [...byId['wizard-widgets-free'].children, ...byId['wizard-widgets-ext'].children];
    const reopenedEndRoll = allLabels2.find((l) => {
      const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
      return chk && chk.dataset.widgetId === 'end_roll';
    });
    const badges = findNodes(reopenedEndRoll, (n) => String(n.className || '').includes('badge-configured'));
    assert.strictEqual(badges.length, 1, 'end_roll badge should be synced immediately after finish');
    if (resolvePending) resolvePending({ ok: true, status: 200, json: async () => baseCfg });
  }

  // 2. config_status === 'corrupt' 時に Step 3 未変更で次へ押下してもブロック警告トーストが出る
  {
    const { byId } = bootAdmin(async (url) => {
      if (String(url).startsWith('/api/config')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            wizard_completed: false,
            config_status: { status: 'corrupt', error: 'invalid_json' },
            enabled_widgets: {},
            configured_widgets: {},
            wizard_initial_enabled: {},
            obs_ws_port: 4455,
            obs_password_configured: false,
            streamer_name: '',
            channel_name: '',
            youtube_handle: '',
            widget_styles: {},
            ticker_presets: [],
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    });
    await new Promise((r) => setTimeout(r, 20));
    byId['btn-open-wizard'].click();
    await new Promise((r) => setTimeout(r, 20));
    byId['toast-banner'].textContent = '';
    byId['btn-wiz-next-3'].click();
    await new Promise((r) => setTimeout(r, 15));
    assert.ok(byId['toast-banner'].textContent.includes('破損'), 'should warn on Step 3 next when blocked');
  }
""")

    def test_dashboard_shows_configured_badges_and_count_without_toggle_switches(self):
        self._run_admin_script(r"""
  // enabled_widgets と configured_widgets が異なる構成で、ダッシュボードが
  // configured_widgets のみを参照し、トグルスイッチや「有効/無効」表現を持たないことを検証 (Issue #181 案B)
  const serverCfg = {
    wizard_completed: true,
    config_status: { status: 'ok' },
    enabled_widgets: {
      clock: true,
      ticker: true,
      comment_viewer: false,
      png_avatar: false,
      voice_command: true,
      screen_share_annotate: false,
      midi_keyboard: false,
      stamp_alert: false,
      end_roll: false,
    },
    configured_widgets: {
      clock: false,
      ticker: true,
      comment_viewer: true,
      png_avatar: true,
      voice_command: false,
      screen_share_annotate: false,
      midi_keyboard: false,
      stamp_alert: false,
      end_roll: false,
    },
    wizard_initial_enabled: {
      clock: true,
      ticker: true,
      comment_viewer: false,
      png_avatar: false,
      voice_command: true,
      screen_share_annotate: false,
      midi_keyboard: false,
      stamp_alert: false,
      end_roll: false,
    },
    obs_ws_port: 4455,
    obs_password_configured: false,
    streamer_name: '',
    channel_name: '',
    youtube_handle: '',
    widget_styles: {},
    ticker_presets: [],
  };
  const { byId } = bootAdmin(async (url) => {
    if (String(url).startsWith('/api/config')) {
      return { ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(serverCfg)) };
    }
    return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
  });
  await new Promise((r) => setTimeout(r, 20));

  // 上部バッジは configured_widgets の件数 (3 / 9) を表示する
  assert.strictEqual(byId['configured-count-badge'].textContent, '設定済み: 3 / 9');

  const cards = byId['widget-cards-grid'].children;
  assert.strictEqual(cards.length, 9);

  const configuredIds = new Set(['ticker', 'comment_viewer', 'png_avatar']);
  for (const card of cards) {
    const wid = card.dataset.widgetId;
    // トグルスイッチ（input 要素）が存在しないこと
    const inputs = findNodes(card, (n) => n.tagName === 'INPUT');
    assert.strictEqual(inputs.length, 0, `${wid} card must not contain toggle input`);
    const txt = collectText(card);
    assert.ok(!txt.includes('無効'), `${wid} card must not show 無効`);
    assert.ok(!txt.includes('有効'), `${wid} card must not show 有効`);

    const cfgBadges = findNodes(card, (n) => String(n.className || '').includes('badge-configured'));
    if (configuredIds.has(wid)) {
      assert.strictEqual(cfgBadges.length, 1, `${wid} card should show 設定済み badge`);
      assert.strictEqual(cfgBadges[0].textContent, '設定済み');
      assert.ok(String(card.className).includes('is-configured'), `${wid} card should have is-configured class`);
    } else {
      assert.strictEqual(cfgBadges.length, 0, `${wid} card must not show 設定済み badge`);
      assert.ok(!String(card.className).includes('is-configured'), `${wid} card must not have is-configured class`);
    }
  }

  // OBS URL コピーと詳細設定リンクが残っていること
  const clockCard = cards.find((c) => c.dataset.widgetId === 'clock');
  assert.ok(collectText(clockCard).includes('http://localhost:8080/Clock/Date.html'));
  const pngCard = cards.find((c) => c.dataset.widgetId === 'png_avatar');
  assert.ok(collectText(pngCard).includes('詳細設定'));

  // ウィザード完了で T9 機能 (end_roll) を選択保存すると、ダッシュボードの件数とバッジも即時同期される
  byId['btn-open-wizard'].click();
  await new Promise((r) => setTimeout(r, 20));
  const allLabels = [...byId['wizard-widgets-free'].children, ...byId['wizard-widgets-ext'].children];
  const endRollLabel = allLabels.find((l) => {
    const chk = findNodes(l, (n) => n.tagName === 'INPUT')[0];
    return chk && chk.dataset.widgetId === 'end_roll';
  });
  const endRollChk = findNodes(endRollLabel, (n) => n.tagName === 'INPUT')[0];
  endRollChk.checked = true;
  endRollChk.dispatchChange();
  byId['btn-wiz-finish'].click();
  await new Promise((r) => setTimeout(r, 20));

  assert.strictEqual(byId['configured-count-badge'].textContent, '設定済み: 4 / 9');
  const updatedEndRollCard = byId['widget-cards-grid'].children.find((c) => c.dataset.widgetId === 'end_roll');
  const updatedBadges = findNodes(updatedEndRollCard, (n) => String(n.className || '').includes('badge-configured'));
  assert.strictEqual(updatedBadges.length, 1, 'end_roll dashboard card should show 設定済み badge after wizard finish');
""")


if __name__ == "__main__":
    unittest.main()
