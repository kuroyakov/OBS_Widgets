#!/usr/bin/env python3
"""
Issue #148: twitch_config.json 読込状態の構造化・API 公開・管理画面通知のテスト。

検証項目:
- server/config.py:
  - ok / missing / corrupt (スマートクォート混入・非UTF-8・ルート配列) の状態遷移
  - ファイル修正・削除によるキャッシュ自動回復
  - 既存 .corrupt 退避と空設定フォールバックの無回帰
  - 秘密文字列・フルパス・例外生文字列が返り値・標準出力・標準エラーに含まれないこと
- server/handler.py:
  - /api/config, /api/status, /api/twitcasting/poll, /api/comment-viewer/status の config_status
  - LAN 未認証 / Origin: null 時は最小限 ({status}) に絞られること
  - LAN トークン認証時は詳細が返ること
  - /api/twitcasting/auth の破損時案内と秘密・パス非漏洩
- CommentViewer/settings.html / js/settings.js:
  - 読込エラーバナー表示・修復時の自動非表示
  - ツイキャス認可ボタンの常時表示＋disabled＋理由表示
  - Twitch 側は既存表示条件を維持し文言補強に留めること
  - DOM テキストに秘密文字列・フルパスが含まれないこと
"""

import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import config as server_config  # noqa: E402
from server import handler as server_handler  # noqa: E402


SECRET_MARKER = "SUPER_SECRET_CRED_VALUE_987654321"
SECRET_TOKEN = "SECRET_TC_ACCESS_TOKEN_ABCDEF"


def _http_request(port, method, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    resp = None
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, raw
    finally:
        if resp is not None:
            resp.close()
        conn.close()


class TestConfigStatusUnit(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self.patch_cfg = mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path)
        self.patch_cfg.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

    def tearDown(self):
        self.patch_cfg.stop()
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        self.tmpdir.cleanup()

    def _assert_no_leak(self, status_dict, stdout_text, stderr_text):
        dumped = json.dumps(status_dict, ensure_ascii=False)
        for text in (dumped, stdout_text, stderr_text):
            self.assertNotIn(SECRET_MARKER, text)
            self.assertNotIn(SECRET_TOKEN, text)
            self.assertNotIn(self.cfg_path, text)
            self.assertNotIn(self.tmpdir.name, text)
        self.assertEqual(set(status_dict.keys()), {"status", "error_code", "line", "column"})
        if status_dict["line"] is not None:
            self.assertIs(type(status_dict["line"]), int)
            self.assertGreater(status_dict["line"], 0)
        if status_dict["column"] is not None:
            self.assertIs(type(status_dict["column"]), int)
            self.assertGreater(status_dict["column"], 0)

    def test_state_transitions_and_auto_recovery(self):
        # 1. 未存在 -> missing
        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            cfg = server_config.load_twitch_config()
            st = server_config.get_twitch_config_status()
        self.assertEqual(cfg["client_id"], "")
        self.assertEqual(st, {"status": "missing", "error_code": None, "line": None, "column": None})
        self._assert_no_leak(st, buf_out.getvalue(), buf_err.getvalue())

        # 2. スマートクォート混入 -> corrupt (invalid_json, int line/column, .corrupt 退避)
        smart_quote_json = (
            '{\n'
            f'  "client_id": "{SECRET_MARKER}",\n'
            f'  “twitcasting_client_secret”: “{SECRET_TOKEN}”\n'
            '}\n'
        )
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(smart_quote_json)

        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            cfg = server_config.load_twitch_config()
            st = server_config.get_twitch_config_status()
        self.assertEqual(cfg["client_id"], "")
        self.assertEqual(cfg["twitcasting_client_secret"], "")
        self.assertEqual(st["status"], "corrupt")
        self.assertEqual(st["error_code"], "invalid_json")
        self.assertEqual(st["line"], 3)
        self.assertIs(type(st["column"]), int)
        self.assertTrue(os.path.isfile(self.cfg_path + ".corrupt"))
        self._assert_no_leak(st, buf_out.getvalue(), buf_err.getvalue())

        # 破損中に get_or_create_api_token() を呼んでも破損ファイルを上書きしない
        self.assertEqual(server_config.get_or_create_api_token(), "")
        self.assertEqual(server_config.get_twitch_config_status()["status"], "corrupt")
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), smart_quote_json)

        # 3. 非 UTF-8 -> corrupt (invalid_encoding)
        with open(self.cfg_path, "wb") as f:
            f.write(b'{"client_id": "' + SECRET_MARKER.encode("ascii") + b'", "bad": "\xff\xfe"}')

        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            cfg = server_config.load_twitch_config()
            st = server_config.get_twitch_config_status()
        self.assertEqual(cfg["client_id"], "")
        self.assertEqual(st, {"status": "corrupt", "error_code": "invalid_encoding", "line": None, "column": None})
        self._assert_no_leak(st, buf_out.getvalue(), buf_err.getvalue())

        # 4. ルート配列 -> corrupt (root_not_object)
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump([SECRET_MARKER, SECRET_TOKEN], f)

        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            cfg = server_config.load_twitch_config()
            st = server_config.get_twitch_config_status()
        self.assertEqual(cfg["client_id"], "")
        self.assertEqual(st, {"status": "corrupt", "error_code": "root_not_object", "line": None, "column": None})
        self._assert_no_leak(st, buf_out.getvalue(), buf_err.getvalue())

        # 5. ファイル修正で自動回復 -> ok (キャッシュ手動リセットなし)
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "client_id": "valid-client-id",
                    "twitcasting_client_id": "tc-id",
                    "twitcasting_client_secret": SECRET_TOKEN,
                },
                f,
            )

        st = server_config.get_twitch_config_status()
        cfg = server_config.load_twitch_config()
        self.assertEqual(st, {"status": "ok", "error_code": None, "line": None, "column": None})
        self.assertEqual(cfg["client_id"], "valid-client-id")
        self.assertEqual(cfg["twitcasting_client_secret"], SECRET_TOKEN)

        # 防御コピー確認: 呼び出し側での破壊的変更が内部状態に影響しない
        st["status"] = "corrupt"
        st["error_code"] = "mutated"
        self.assertEqual(
            server_config.get_twitch_config_status(),
            {"status": "ok", "error_code": None, "line": None, "column": None},
        )

        # 6. 削除 -> missing へ戻る
        os.remove(self.cfg_path)
        self.assertEqual(
            server_config.get_twitch_config_status(),
            {"status": "missing", "error_code": None, "line": None, "column": None},
        )


class TestConfigStatusHttp(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmpdir.name, "twitch_config.json")
        self._orig_cache = dict(server_config._CONFIG_CACHE)
        self.patch_cfg = mock.patch.object(server_config, "CONFIG_FILE", self.cfg_path)
        self.patch_cfg.start()
        server_config._CONFIG_CACHE["key"] = None
        server_config._CONFIG_CACHE["value"] = None
        server_config._CONFIG_CACHE["status"] = None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.patch_cfg.stop()
        server_config._CONFIG_CACHE.clear()
        server_config._CONFIG_CACHE.update(self._orig_cache)
        self.tmpdir.cleanup()

    def test_apis_expose_config_status_and_recover_without_leaking_secrets(self):
        # スマートクォート破損ファイル
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(
                '{\n'
                f'  "twitcasting_client_id": "{SECRET_MARKER}",\n'
                f'  “twitcasting_client_secret”: “{SECRET_TOKEN}”\n'
                '}\n'
            )

        buf_out, buf_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
            for path in (
                "/api/config",
                "/api/status",
                "/api/twitcasting/poll?since=-1",
                "/api/comment-viewer/status",
            ):
                status, raw = _http_request(self.port, "GET", path)
                self.assertEqual(status, 200, path)
                text = raw.decode("utf-8")
                self.assertNotIn(SECRET_MARKER, text, path)
                self.assertNotIn(SECRET_TOKEN, text, path)
                self.assertNotIn(self.cfg_path, text, path)
                self.assertNotIn(self.tmpdir.name, text, path)
                data = json.loads(text)
                cs = data["config_status"]
                self.assertEqual(cs["status"], "corrupt", path)
                self.assertEqual(cs["error_code"], "invalid_json", path)
                self.assertEqual(cs["line"], 3, path)
                self.assertIs(type(cs["column"]), int, path)

            # /api/twitcasting/auth も破損案内を返し秘密・フルパスを漏洩しない
            auth_status, auth_raw = _http_request(self.port, "GET", "/api/twitcasting/auth")
            self.assertEqual(auth_status, 400)
            auth_html = auth_raw.decode("utf-8")
            self.assertIn("twitch_config.json", auth_html)
            self.assertNotIn(SECRET_MARKER, auth_html)
            self.assertNotIn(SECRET_TOKEN, auth_html)
            self.assertNotIn(self.cfg_path, auth_html)

        self.assertNotIn(SECRET_MARKER, buf_out.getvalue() + buf_err.getvalue())
        self.assertNotIn(self.cfg_path, buf_out.getvalue() + buf_err.getvalue())

        # ファイル修復 -> API が自動で ok に回復
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "twitcasting_client_id": "tc-client-id",
                    "twitcasting_client_secret": "tc-client-secret",
                },
                f,
            )

        for path in (
            "/api/config",
            "/api/status",
            "/api/twitcasting/poll?since=-1",
            "/api/comment-viewer/status",
        ):
            status, raw = _http_request(self.port, "GET", path)
            self.assertEqual(status, 200, path)
            data = json.loads(raw.decode("utf-8"))
            self.assertEqual(
                data["config_status"],
                {"status": "ok", "error_code": None, "line": None, "column": None},
                path,
            )
            if path == "/api/config":
                self.assertTrue(data["twitcasting_has_client_credentials"])
            if path.startswith("/api/twitcasting/poll"):
                self.assertTrue(data["has_client_credentials"])

    def test_lan_unauthenticated_gets_minimal_config_status_and_authenticated_gets_detail(self):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('{\n  “broken”: true\n}\n')

        # 1. LAN 未認証 (_client_is_local() == False かつトークンなし)
        with mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False):
            for path in (
                "/api/config",
                "/api/status",
                "/api/twitcasting/poll?since=-1",
                "/api/comment-viewer/status",
            ):
                status, raw = _http_request(self.port, "GET", path)
                self.assertEqual(status, 200, path)
                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(data["config_status"], {"status": "corrupt"}, path)

        # 2. Origin: null も _can_write() == False のため最小限
        status, raw = _http_request(self.port, "GET", "/api/config", headers={"Origin": "null"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["config_status"], {"status": "corrupt"})

        # 3. LAN 認証済み (_client_is_local() == False + 有効なトークン) -> 詳細あり
        with (
            mock.patch.object(server_handler.UnifiedWidgetHandler, "_client_is_local", return_value=False),
            mock.patch.object(server_handler.UnifiedWidgetHandler, "_has_valid_api_token", return_value=True),
        ):
            status, raw = _http_request(self.port, "GET", "/api/config")
            self.assertEqual(status, 200)
            cs = json.loads(raw.decode("utf-8"))["config_status"]
            self.assertEqual(cs["status"], "corrupt")
            self.assertEqual(cs["error_code"], "invalid_json")
            self.assertEqual(cs["line"], 2)
            self.assertIs(type(cs["column"]), int)


class TestSettingsUiConfigStatusBehavior(unittest.TestCase):
    def test_settings_html_contains_banner_and_always_visible_disabled_tc_button(self):
        html_path = os.path.join(REPO_ROOT, "CommentViewer", "settings.html")
        with open(html_path, "r", encoding="utf-8") as f:
            html_text = f.read()
        self.assertIn('id="config-error-banner"', html_text)
        self.assertIn('id="config-error-detail"', html_text)
        self.assertIn('id="lbl-tc-auth-reason"', html_text)
        self.assertIn('id="btn-tc-auth" class="btn btn-primary" disabled', html_text)
        self.assertNotIn('id="btn-tc-auth" class="btn btn-primary" style="display:none;"', html_text)

    def test_settings_js_banner_tc_button_and_twitch_wording(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not available")

        script = r"""
const fs = require('fs');
const vm = require('vm');
const path = require('path');

const code = fs.readFileSync(path.join(process.cwd(), 'CommentViewer/js/settings.js'), 'utf8');

function makeClassList() {
  const set = new Set();
  return {
    add(c) { set.add(c); },
    remove(c) { set.delete(c); },
    toggle(c, force) {
      if (force === undefined) {
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c); return true;
      }
      if (force) { set.add(c); return true; }
      set.delete(c); return false;
    },
    contains(c) { return set.has(c); },
  };
}

function makeEl(id, init = {}) {
  return {
    id,
    className: '',
    classList: makeClassList(),
    style: Object.assign({}, init.style || {}),
    dataset: {},
    disabled: Boolean(init.disabled),
    title: '',
    textContent: '',
    innerHTML: '',
    value: '',
    checked: false,
    addEventListener() {},
    appendChild() {},
    querySelectorAll() { return []; },
  };
}

const elements = {
  'dot-irc': makeEl('dot-irc'),
  'dot-eventsub': makeEl('dot-eventsub'),
  'dot-youtube': makeEl('dot-youtube'),
  'dot-twitcasting': makeEl('dot-twitcasting'),
  'dot-voicevox': makeEl('dot-voicevox'),
  'dot-translate': makeEl('dot-translate'),
  'scope-warning-box': makeEl('scope-warning-box'),
  'config-error-banner': makeEl('config-error-banner'),
  'config-error-detail': makeEl('config-error-detail'),
  'hud-log': makeEl('hud-log'),
  'twitch-channel-section': makeEl('twitch-channel-section'),
  'lbl-twitch-auth-status': makeEl('lbl-twitch-auth-status'),
  'btn-twitch-auth': makeEl('btn-twitch-auth', { style: { display: 'none' } }),
  'twitch-channel-controls': makeEl('twitch-channel-controls', { style: { display: 'none' } }),
  'twitch-channel-error-box': makeEl('twitch-channel-error-box'),
  'lbl-twitch-channel-error': makeEl('lbl-twitch-channel-error'),
  'lbl-twitch-current-title': makeEl('lbl-twitch-current-title'),
  'lbl-twitch-current-category': makeEl('lbl-twitch-current-category'),
  'twitcasting-section': makeEl('twitcasting-section'),
  'lbl-tc-status': makeEl('lbl-tc-status'),
  'btn-tc-auth': makeEl('btn-tc-auth', { disabled: true }),
  'lbl-tc-auth-reason': makeEl('lbl-tc-auth-reason', { style: { display: 'none' } }),
  'tc-token-warning': makeEl('tc-token-warning'),
  'lbl-tc-token-warning': makeEl('lbl-tc-token-warning'),
  'tc-setup-guide': makeEl('tc-setup-guide', { style: { display: 'none' } }),
  'inp-tc-user-id': makeEl('inp-tc-user-id'),
};

let mockMode = 'corrupt';
const SECRET = 'SUPER_SECRET_CRED_VALUE_987654321';
const FULL_PATH = path.join(process.cwd(), 'secret-dir', 'twitch_config.json');

function makeResponse(obj, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() { return obj; },
  };
}

function mockFetch(url) {
  if (url.includes('/api/config')) {
    if (mockMode === 'corrupt') {
      return Promise.resolve(makeResponse({
        status: 'ok',
        config_status: {
          status: 'corrupt',
          error_code: 'invalid_json',
          line: 3,
          column: 12,
          // 余計なフィールドがあっても DOM に絶対出ないことを検証
          raw_error: SECRET + ' ' + FULL_PATH,
        },
        viewer_settings: {},
      }));
    }
    if (mockMode === 'missing') {
      return Promise.resolve(makeResponse({
        status: 'ok',
        config_status: { status: 'missing', error_code: null, line: null, column: null },
        viewer_settings: {},
      }));
    }
    if (mockMode === 'ok_unset') {
      return Promise.resolve(makeResponse({
        status: 'ok',
        config_status: { status: 'ok', error_code: null, line: null, column: null },
        viewer_settings: {},
      }));
    }
    return Promise.resolve(makeResponse({
      status: 'ok',
      config_status: { status: 'ok', error_code: null, line: null, column: null },
      viewer_settings: {},
    }));
  }
  if (url.includes('/api/status')) {
    return Promise.resolve(makeResponse({
      status: 'ok',
      configured: false,
      config_status: mockMode === 'corrupt'
        ? { status: 'corrupt', error_code: 'invalid_json', line: 3, column: 12 }
        : { status: mockMode === 'missing' ? 'missing' : 'ok', error_code: null, line: null, column: null },
      token_info: { valid: false, scopes: [], missing_scopes: ['channel:manage:broadcast'] },
    }));
  }
  if (url.includes('/api/twitcasting/poll')) {
    return Promise.resolve(makeResponse({
      status: 'unconfigured',
      has_client_credentials: mockMode === 'ok_ready',
      twitcasting_user_id: '',
      config_status: mockMode === 'corrupt'
        ? { status: 'corrupt', error_code: 'invalid_json', line: 3, column: 12 }
        : { status: mockMode === 'missing' ? 'missing' : 'ok', error_code: null, line: null, column: null },
    }));
  }
  if (url.includes('/api/comment-viewer/status')) {
    return Promise.resolve(makeResponse({
      alive: false,
      config_status: mockMode === 'corrupt'
        ? { status: 'corrupt', error_code: 'invalid_json', line: 3, column: 12 }
        : { status: mockMode === 'missing' ? 'missing' : 'ok', error_code: null, line: null, column: null },
    }));
  }
  return Promise.resolve(makeResponse({}, 404));
}

const ctx = {
  console,
  setTimeout,
  clearTimeout,
  setInterval: () => 0,
  URL,
  Date,
  Promise,
  Number,
  Object,
  Array,
  Boolean,
  String,
  localStorage: { getItem: () => null, setItem: () => {} },
  document: {
    activeElement: null,
    getElementById: (id) => elements[id] || null,
    querySelectorAll: () => [],
    createElement: (tag) => makeEl(tag),
  },
  window: {
    location: { protocol: 'http:', host: 'localhost:8080' },
    open: () => {},
  },
  fetch: mockFetch,
  authFetch: mockFetch,
};

vm.runInNewContext(code, ctx);

function assert(cond, msg) {
  if (!cond) {
    console.error('ASSERT FAILED:', msg);
    process.exit(1);
  }
}

function assertNoLeak() {
  for (const el of Object.values(elements)) {
    assert(!el.textContent.includes(SECRET), `secret leaked in ${el.id}`);
    assert(!el.textContent.includes(FULL_PATH), `path leaked in ${el.id}`);
    assert(!el.title.includes(SECRET), `secret leaked in title of ${el.id}`);
    assert(!el.title.includes(FULL_PATH), `path leaked in title of ${el.id}`);
  }
}

(async () => {
  // 初期ロード (corrupt) 完了待ち
  await new Promise((r) => setTimeout(r, 20));

  assert(elements['config-error-banner'].classList.contains('visible'), 'banner visible on corrupt');
  assert(elements['config-error-detail'].textContent.includes('3行目 12列目'), 'banner includes line/col');
  assert(elements['btn-tc-auth'].style.display !== 'none', 'tc button always visible on corrupt');
  assert(elements['btn-tc-auth'].disabled === true, 'tc button disabled on corrupt');
  assert(elements['lbl-tc-auth-reason'].style.display === 'block', 'tc reason visible on corrupt');
  assert(elements['lbl-tc-auth-reason'].textContent.includes('twitch_config.json'), 'tc reason mentions config');
  assert(elements['btn-twitch-auth'].style.display === 'none', 'twitch button keeps display:none');
  assert(elements['lbl-twitch-auth-status'].textContent.includes('twitch_config.json'), 'twitch label mentions config');
  assertNoLeak();

  // missing 状態
  mockMode = 'missing';
  await ctx.pollViewerStatus();
  await new Promise((r) => setTimeout(r, 20));
  assert(!elements['config-error-banner'].classList.contains('visible'), 'banner hidden on missing');
  assert(elements['btn-tc-auth'].style.display !== 'none', 'tc button always visible on missing');
  assert(elements['btn-tc-auth'].disabled === true, 'tc button disabled on missing');
  assert(elements['lbl-tc-auth-reason'].textContent.includes('見つかりません'), 'tc reason mentions missing');

  // ok かつ未記入
  mockMode = 'ok_unset';
  await ctx.pollTwitCastingStatus();
  assert(!elements['config-error-banner'].classList.contains('visible'), 'banner hidden on ok_unset');
  assert(elements['btn-tc-auth'].disabled === true, 'tc button disabled when creds unset');
  assert(elements['lbl-tc-auth-reason'].textContent.includes('未記入'), 'tc reason mentions unset');

  // corrupt -> ok_ready への自動回復
  mockMode = 'corrupt';
  await ctx.pollViewerStatus();
  assert(elements['config-error-banner'].classList.contains('visible'), 'banner visible again on corrupt');
  mockMode = 'ok_ready';
  await ctx.pollViewerStatus();
  await new Promise((r) => setTimeout(r, 20));
  assert(!elements['config-error-banner'].classList.contains('visible'), 'banner auto-hidden on recovery');
  assert(elements['config-error-detail'].textContent === '', 'banner detail cleared on recovery');
  assert(elements['btn-tc-auth'].style.display !== 'none', 'tc button visible on recovery');
  assert(elements['btn-tc-auth'].disabled === false, 'tc button enabled on recovery');
  assert(elements['lbl-tc-auth-reason'].style.display === 'none', 'tc reason hidden on recovery');

  // invalid_encoding / root_not_object / LAN minimal の文言確認
  ctx.applyConfigStatus({ status: 'corrupt', error_code: 'invalid_encoding', line: null, column: null });
  assert(elements['config-error-detail'].textContent.includes('UTF-8'), 'invalid_encoding mentions UTF-8');
  ctx.applyConfigStatus({ status: 'corrupt', error_code: 'root_not_object', line: null, column: null });
  assert(elements['config-error-detail'].textContent.includes('オブジェクト'), 'root_not_object mentions object');
  ctx.applyConfigStatus({ status: 'ok', error_code: null, line: null, column: null }, { triggerRefresh: false });
  ctx.applyConfigStatus({ status: 'corrupt' }, { triggerRefresh: false });
  assert(elements['config-error-banner'].classList.contains('visible'), 'banner visible on LAN minimal corrupt');
  assert(elements['config-error-detail'].textContent.includes('読めていません'), 'LAN minimal generic message');
  assertNoLeak();

  console.log('OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
