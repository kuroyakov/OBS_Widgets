#!/usr/bin/env python3
"""obs_widgets_launcher.lua の契約・構造・ERR-1〜14・実 HTTP/curl 統合テスト (Issue #157)。

実行:
  python3 -m unittest discover -s tools -p 'test_*.py'
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
from pathlib import Path
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
LAUNCHER_PATH = REPO_ROOT / "obs_widgets_launcher.lua"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _strip_lua_comments_and_strings(source: str) -> str:
    """Lua のコメント (-- ... / --[[...]]) と文字列リテラルを空白へ置換して構文解析しやすくする。"""
    out = []
    i = 0
    n = len(source)

    def _match_long_bracket(pos: int) -> int:
        """pos が `[===[` 開始なら `=` の個数を返す。そうでなければ -1。"""
        if pos >= n or source[pos] != "[":
            return -1
        j = pos + 1
        while j < n and source[j] == "=":
            j += 1
        if j < n and source[j] == "[":
            return j - (pos + 1)
        return -1

    while i < n:
        ch = source[i]
        # 行コメント / 長コメント
        if ch == "-" and i + 1 < n and source[i + 1] == "-":
            eq_len = _match_long_bracket(i + 2)
            if eq_len >= 0:
                close_seq = "]" + ("=" * eq_len) + "]"
                end_pos = source.find(close_seq, i + 4 + eq_len)
                if end_pos == -1:
                    raise AssertionError("Unterminated Lua long comment")
                segment = source[i : end_pos + len(close_seq)]
                out.append("\n" * segment.count("\n"))
                i = end_pos + len(close_seq)
                continue
            nl = source.find("\n", i)
            if nl == -1:
                break
            out.append("\n")
            i = nl + 1
            continue

        # 長文字列リテラル [[ ... ]] / [=[ ... ]=]
        if ch == "[":
            eq_len = _match_long_bracket(i)
            if eq_len >= 0:
                close_seq = "]" + ("=" * eq_len) + "]"
                end_pos = source.find(close_seq, i + 2 + eq_len)
                if end_pos == -1:
                    raise AssertionError("Unterminated Lua long string")
                segment = source[i : end_pos + len(close_seq)]
                out.append(" " + ("\n" * segment.count("\n")))
                i = end_pos + len(close_seq)
                continue

        # 通常文字列リテラル '...' / "..."
        if ch in ("'", '"'):
            quote = ch
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    i += 1
                    closed = True
                    break
                if c == "\n":
                    raise AssertionError("Unterminated Lua short string before newline")
                i += 1
            if not closed:
                raise AssertionError("Unterminated Lua short string at EOF")
            out.append('""')
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def _extract_lua_function_body(source: str, func_name: str) -> str:
    """トップレベルまたは local 関数定義の開始行から対応する end までを抽出する。"""
    pattern = re.compile(
        rf"^(?:local\s+)?function\s+{re.escape(func_name)}\s*\([^)]*\)",
        re.MULTILINE,
    )
    m = pattern.search(source)
    if not m:
        raise AssertionError(f"Lua function not found: {func_name}")
    rest = source[m.start() :]
    stripped_rest = _strip_lua_comments_and_strings(rest)
    lines = rest.splitlines(keepends=True)
    stripped_lines = stripped_rest.splitlines(keepends=True)
    collected = []
    depth = 0
    for line, stripped in zip(lines, stripped_lines):
        collected.append(line)
        tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", stripped)
        for tok in tokens:
            if tok in ("function", "if", "for", "while", "repeat"):
                depth += 1
            elif tok in ("end", "until"):
                depth -= 1
        if depth == 0 and len(collected) > 1:
            break
    return "".join(collected)


class TestObsWidgetsLauncherSyntaxAndStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not LAUNCHER_PATH.is_file():
            raise AssertionError(f"Launcher file not found: {LAUNCHER_PATH}")
        cls.raw_bytes = LAUNCHER_PATH.read_bytes()
        cls.source = cls.raw_bytes.decode("utf-8")
        cls.stripped = _strip_lua_comments_and_strings(cls.source)

    def test_utf8_no_bom(self):
        self.assertFalse(
            self.raw_bytes.startswith(b"\xef\xbb\xbf"),
            "obs_widgets_launcher.lua must not have UTF-8 BOM",
        )

    def test_lua_brackets_and_parens_balanced(self):
        stack = []
        pairs = {")": "(", "}": "{", "]": "["}
        for idx, ch in enumerate(self.stripped):
            if ch in "({[":
                stack.append((ch, idx))
            elif ch in ")}]":
                self.assertTrue(stack, f"Unmatched closing {ch!r} at offset {idx}")
                opener, _ = stack.pop()
                self.assertEqual(opener, pairs[ch], f"Mismatched {opener!r} and {ch!r} at offset {idx}")
        self.assertEqual(stack, [], f"Unclosed delimiters: {stack}")

    def test_lua_block_keywords_balanced(self):
        tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", self.stripped)
        block_depth = 0
        repeat_depth = 0
        for tok in tokens:
            if tok in ("function", "if", "for", "while"):
                block_depth += 1
            elif tok == "repeat":
                repeat_depth += 1
            elif tok == "until":
                repeat_depth -= 1
                self.assertGreaterEqual(repeat_depth, 0, "Unexpected 'until' without 'repeat'")
            elif tok == "end":
                block_depth -= 1
                self.assertGreaterEqual(block_depth, 0, "Unexpected 'end'")
        self.assertEqual(block_depth, 0, f"Unbalanced Lua block keywords (remaining depth={block_depth})")
        self.assertEqual(repeat_depth, 0, f"Unbalanced repeat/until (remaining depth={repeat_depth})")

    def test_obs_entry_points_defined(self):
        required_entries = [
            "script_description",
            "script_defaults",
            "script_properties",
            "script_update",
            "script_load",
            "script_unload",
        ]
        for fn in required_entries:
            self.assertRegex(
                self.source,
                rf"(?m)^function\s+{re.escape(fn)}\s*\(",
                f"Missing OBS entry point: {fn}",
            )


class TestObsWidgetsLauncherPlatformContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = LAUNCHER_PATH.read_text(encoding="utf-8")

    def test_windows_bundled_pythonw_path_contract(self):
        # 未決1確定: <BASE_DIR>\python\pythonw.exe
        self.assertIn('"python"', self.source)
        self.assertIn('"pythonw.exe"', self.source)
        self.assertIn("launch_server_windows", self.source)

    def test_windows_ffi_createprocessw_and_env_inheritance(self):
        required_win_symbols = [
            'pcall(require, "ffi")',
            "CreateProcessW",
            "MultiByteToWideChar",
            "WideCharToMultiByte",
            "GetEnvironmentStringsW",
            "FreeEnvironmentStringsW",
            "GetCurrentProcessId",
            "CloseHandle",
            "CREATE_NO_WINDOW",
            "0x08000000",
            "CREATE_UNICODE_ENVIRONMENT",
            "0x00000400",
            "OBS_WIDGETS_PORT",
            "OBS_WIDGETS_OWNER_PID",
            "ShellExecuteW",
        ]
        for sym in required_win_symbols:
            self.assertIn(sym, self.source, f"Missing Windows FFI symbol/contract: {sym}")

        # bInheritHandles = 0 (FALSE) でハンドル非継承であること
        body = _extract_lua_function_body(self.source, "launch_server_windows")
        self.assertIn("CreateProcessW(", body)
        self.assertRegex(body, r"CreateProcessW\s*\([^)]*nil,\s*nil,\s*0,")

    def test_windows_winhttp_contract(self):
        required_winhttp = [
            'pcall(ffi.load, "winhttp")',
            "WinHttpOpen",
            "WINHTTP_ACCESS_TYPE_NO_PROXY",
            "WinHttpSetTimeouts",
            "WinHttpConnect",
            "WinHttpOpenRequest",
            "WinHttpAddRequestHeaders",
            "WinHttpSendRequest",
            "WinHttpReceiveResponse",
            "WinHttpQueryHeaders",
            "WinHttpQueryDataAvailable",
            "WinHttpReadData",
            "WinHttpCloseHandle",
        ]
        for sym in required_winhttp:
            self.assertIn(sym, self.source, f"Missing WinHTTP symbol: {sym}")

    def test_macos_python3_discovery_and_log_rotation(self):
        # 未決2確定: data/logs/server.log 追記（5MB 退避付き）
        required_macos = [
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/usr/bin/python3",
            "command -v python3",
            "xcode-select -p",
            "5 * 1024 * 1024",
            '"data"',
            '"logs"',
            '"server.log"',
            '".1"',
            "shell_quote",
            "nohup",
            "curl",
            "--noproxy",
            "--connect-timeout",
            "--max-time",
            '"open "',
        ]
        for sym in required_macos:
            self.assertIn(sym, self.source, f"Missing macOS symbol/contract: {sym}")

    def test_macos_python3_discovery_order_and_clt_stub_guard(self):
        # /usr/bin/python3 は既知ユーザー導入候補に含めず、command -v の後方フォールバックとする
        cand_match = re.search(
            r"local\s+MACOS_PYTHON_CANDIDATES\s*=\s*\{([^}]*)\}",
            self.source,
            re.DOTALL,
        )
        self.assertIsNotNone(cand_match, "MACOS_PYTHON_CANDIDATES table not found")
        self.assertNotIn(
            "/usr/bin/python3",
            cand_match.group(1),
            "/usr/bin/python3 must not be in MACOS_PYTHON_CANDIDATES ahead of command -v",
        )
        self.assertIn('local MACOS_SYSTEM_PYTHON3 = "/usr/bin/python3"', self.source)

        find_body = _extract_lua_function_body(self.source, "find_macos_python3")
        pos_candidates = find_body.find("MACOS_PYTHON_CANDIDATES")
        pos_cmd_v = find_body.find("command -v python3")
        pos_sys_fallback = find_body.rfind("MACOS_SYSTEM_PYTHON3")
        self.assertGreater(pos_candidates, -1)
        self.assertGreater(pos_cmd_v, pos_candidates)
        self.assertGreater(pos_sys_fallback, pos_cmd_v)
        self.assertIn("out ~= MACOS_SYSTEM_PYTHON3", find_body)

        clt_body = _extract_lua_function_body(self.source, "has_macos_clt")
        self.assertIn("xcode-select -p", clt_body)

        usable_body = _extract_lua_function_body(self.source, "is_usable_macos_python3")
        self.assertIn("MACOS_SYSTEM_PYTHON3", usable_body)
        self.assertIn("has_macos_clt()", usable_body)

        exec_body = _extract_lua_function_body(self.source, "is_executable_macos")
        self.assertIn("test -f ", exec_body)
        self.assertIn("test -x ", exec_body)

    def test_data_dir_and_log_path_three_route_alignment_contract(self):
        # Issue #231 Phase 1: Lua 側の data_dir / server.log 解決が config.py / server.py と一致する構造検証
        self.assertIn('local ENV_DATA_DIR = "OBS_WIDGETS_DATA_DIR"', self.source)
        self.assertIn('local APP_DATA_DIR_NAME = "OBS_Widgets"', self.source)
        self.assertIn('local PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"', self.source)

        resolve_body = _extract_lua_function_body(self.source, "resolve_data_dir")
        pos_env = resolve_body.find("get_env_var(ENV_DATA_DIR)")
        pos_git = resolve_body.find("has_git_marker(base_dir)")
        pos_pkg = resolve_body.find("has_package_marker(base_dir)")
        self.assertGreater(pos_env, -1)
        self.assertGreater(pos_git, pos_env, "OBS_WIDGETS_DATA_DIR must take precedence over .git")
        self.assertGreater(pos_pkg, pos_git, ".git must take precedence over package marker")
        self.assertIn('"APPDATA"', resolve_body)
        self.assertIn('"Library"', resolve_body)
        self.assertIn('"Application Support"', resolve_body)
        self.assertIn('"XDG_DATA_HOME"', resolve_body)

        prep_body = _extract_lua_function_body(self.source, "prepare_macos_log_path")
        self.assertIn("resolve_data_dir(base_dir)", prep_body)
        self.assertNotIn('join_path(base_dir, "data")', prep_body)

        wait_body = _extract_lua_function_body(self.source, "start_server_and_wait")
        self.assertIn("resolve_server_log_path(get_base_dir())", wait_body)

    def test_curl_request_does_not_pass_headers_on_cmdline(self):
        curl_body = _extract_lua_function_body(self.source, "curl_request")
        self.assertNotIn('"-H"', curl_body, "curl_request must not pass headers via -H on argv")
        self.assertIn('"-K"', curl_body)
        self.assertIn("write_curl_header_config", curl_body)
        self.assertIn("cleanup_cfg()", curl_body)
        # LuaJIT (Lua 5.1) の io.popen:close() は非 0 終了でも true を返すため、終了コードマーカーと 100-599 検証が必須
        self.assertIn("__OBS_CURL_EXIT__:", curl_body)
        self.assertIn("exit_code ~= 0", curl_body)
        self.assertIn("status_code < 100 or status_code > 599", curl_body)

        cfg_body = _extract_lua_function_body(self.source, "write_curl_header_config")
        self.assertIn("umask 077", cfg_body)
        self.assertIn("mktemp", cfg_body)
        self.assertIn('header = "', cfg_body)
        self.assertIn(r'[\r\n]', cfg_body)
        self.assertIn("os.remove", cfg_body)
        self.assertIn("file_exists(cfg_path)", cfg_body)

    def test_windows_ffi_cdef_defense_and_symbol_verification(self):
        self.assertIn("OW_STARTUPINFOW", self.source)
        self.assertIn("OW_PROCESS_INFORMATION", self.source)
        self.assertIn("WIN_FFI_STRUCT_DEFS", self.source)
        self.assertIn("WIN_FFI_FUNC_DEFS", self.source)

        init_body = _extract_lua_function_body(self.source, "init_windows_ffi")
        self.assertIn("pcall(ffi.typeof, item.name)", init_body)
        self.assertIn("for _, decl in ipairs(WIN_FFI_FUNC_DEFS)", init_body)
        self.assertIn("pcall(ffi.cdef, decl)", init_body)
        self.assertIn("verify_windows_ffi_symbols", init_body)
        pos_verify = init_body.find("verify_windows_ffi_symbols")
        pos_ready = init_body.find("state.win_ffi_ready = true")
        self.assertGreater(pos_ready, pos_verify)

        pid_body = _extract_lua_function_body(self.source, "get_owner_pid_macos")
        self.assertIn("ffi.C.getpid", pid_body)
        self.assertIn("if not has_getpid then", pid_body)

    def test_linux_and_unsupported_platform_explicit_rejection_guard(self):
        # Issue #224 裁定1(案A): Linux / 未対応 OS を macOS へ暗黙フォールバックせず明示エラーで停止する
        detect_body = _extract_lua_function_body(self.source, "detect_platform")
        self.assertIn('jit.os == "Windows"', detect_body)
        self.assertIn('jit.os == "OSX"', detect_body)
        self.assertIn('jit.os == "Linux"', detect_body)
        self.assertIn('return "linux"', detect_body)
        self.assertIn('return "unsupported"', detect_body)
        # 非 LuaJIT 非 Windows フォールバックが macOS へ暗黙フォールバックしないこと
        self.assertNotRegex(detect_body, r'return\s+"macos"\s*\nend\s*$')

        supported_body = _extract_lua_function_body(self.source, "is_supported_platform")
        self.assertIn('p == "windows"', supported_body)
        self.assertIn('p == "macos"', supported_body)

        err_body = _extract_lua_function_body(self.source, "log_unsupported_platform_error")
        self.assertIn("python3 server.py", err_body)
        self.assertIn("log_error", err_body)

        # script_load は未対応 OS 時にイベント登録・サーバー起動を行わず即時 return すること
        load_body = _extract_lua_function_body(self.source, "script_load")
        pos_guard = load_body.find("if not is_supported_platform() then")
        pos_cb = load_body.find("obs_frontend_add_event_callback")
        pos_start = load_body.find("ensure_server_started_on_load")
        self.assertGreater(pos_guard, -1)
        self.assertLess(pos_guard, pos_cb)
        self.assertLess(pos_guard, pos_start)
        self.assertIn("log_unsupported_platform_error()", load_body)

        # 各 UI コールバックは state.busy 獲得前に未対応 OS を拒否すること (ST-1 保護)
        for fn in ("on_open_admin_clicked", "on_restart_clicked", "on_apply_port_clicked"):
            body = _extract_lua_function_body(self.source, fn)
            pos_plat = body.find("if not is_supported_platform() then")
            pos_busy = body.find("if state.busy then")
            self.assertGreater(pos_plat, -1, f"{fn} must guard unsupported platforms")
            self.assertLess(pos_plat, pos_busy, f"{fn} must reject unsupported platforms before busy check")

        # 防御的ガード: launch_server_process / open_admin_url / on_frontend_event / script_description
        launch_body = _extract_lua_function_body(self.source, "launch_server_process")
        self.assertIn("if not is_supported_platform() then", launch_body)
        open_body = _extract_lua_function_body(self.source, "open_admin_url")
        self.assertIn("if not is_supported_platform() then", open_body)
        event_body = _extract_lua_function_body(self.source, "on_frontend_event")
        self.assertIn("not is_supported_platform()", event_body)
        desc_body = _extract_lua_function_body(self.source, "script_description")
        self.assertIn("Linux", desc_body)
        self.assertIn("python3 server.py", desc_body)


class TestObsWidgetsLauncherLifecycleAndGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = LAUNCHER_PATH.read_text(encoding="utf-8")

    def test_script_load_checks_existing_server_before_starting(self):
        load_body = _extract_lua_function_body(self.source, "script_load")
        self.assertIn("obs_frontend_add_event_callback", load_body)
        self.assertIn("ensure_server_started_on_load", load_body)

        ensure_body = _extract_lua_function_body(self.source, "ensure_server_started_on_load")
        self.assertIn("check_server_health", ensure_body)
        self.assertIn('status == "running"', ensure_body)

    def test_script_unload_does_not_stop_server_and_cleans_resources(self):
        unload_body = _extract_lua_function_body(self.source, "script_unload")
        self.assertNotIn("shutdown_server", unload_body)
        self.assertIn("state.unloaded = true", unload_body)
        self.assertIn("bump_generation()", unload_body)
        self.assertIn("clear_all_timers()", unload_body)
        self.assertIn("obs_frontend_remove_event_callback", unload_body)

    def test_obs_exit_event_sends_authenticated_shutdown(self):
        exit_body = _extract_lua_function_body(self.source, "on_frontend_event")
        self.assertIn("OBS_FRONTEND_EVENT_EXIT", exit_body)
        self.assertIn("shutdown_server", exit_body)

        shutdown_body = _extract_lua_function_body(self.source, "shutdown_server")
        self.assertIn("fetch_api_token", shutdown_body)
        self.assertIn("/api/server/shutdown", shutdown_body)
        self.assertIn("X-Widget-Token", shutdown_body)

        token_body = _extract_lua_function_body(self.source, "fetch_api_token")
        self.assertIn("/api/auth/token", token_body)
        self.assertIn("sanitize_token", token_body)

    def test_ui_port_input_and_three_buttons(self):
        props_body = _extract_lua_function_body(self.source, "script_properties")
        self.assertIn("obs_properties_add_int", props_body)
        self.assertIn('"port"', props_body)
        self.assertIn("btn_open_admin", props_body)
        self.assertIn("btn_restart", props_body)
        self.assertIn("btn_apply_port", props_body)
        self.assertIn("/Admin/", self.source)

    def test_busy_and_generation_guards_present(self):
        for fn in ("on_open_admin_clicked", "on_restart_clicked", "on_apply_port_clicked"):
            body = _extract_lua_function_body(self.source, fn)
            self.assertIn("state.busy", body, f"{fn} must guard against concurrent operations")

        for fn in ("start_server_and_wait", "stop_then_start"):
            body = _extract_lua_function_body(self.source, fn)
            self.assertIn("gen ~= state.generation", body, f"{fn} must check generation guard")
            self.assertIn("state.unloaded", body, f"{fn} must check unloaded guard")

    def test_err_1_through_14_all_handled(self):
        for idx in range(1, 15):
            code = f"[ERR-{idx}]"
            self.assertIn(code, self.source, f"Missing error handling tag: {code}")

    def test_api_token_not_logged(self):
        # log_info / log_warn / log_error に token 変数を直接渡していないこと
        self.assertNotRegex(
            self.source,
            r"log_(?:info|warn|error)\s*\([^)]*\btoken\b",
            "API token must not be passed to OBS script_log",
        )

    def test_port_change_guidance_present_in_description_and_apply_flow(self):
        desc_body = _extract_lua_function_body(self.source, "script_description")
        self.assertIn("ブラウザソース URL", desc_body)
        self.assertIn("OAuth", desc_body)

        guidance_body = _extract_lua_function_body(self.source, "log_port_change_guidance")
        self.assertIn("ブラウザソース URL", guidance_body)
        self.assertIn("/Admin/", guidance_body)
        self.assertIn("DEFAULT_PORT", guidance_body)

        apply_body = _extract_lua_function_body(self.source, "on_apply_port_clicked")
        self.assertGreaterEqual(apply_body.count("log_port_change_guidance"), 2)

    def test_contract_details_health_port_match_and_conflict_guards(self):
        cfg_body = _extract_lua_function_body(self.source, "is_obs_widgets_config_response")
        self.assertIn("expected_port", cfg_body)
        self.assertIn('sub(1, 1) ~= "{"', cfg_body)
        self.assertIn('sub(-1) ~= "}"', cfg_body)
        self.assertIn("tonumber(port_str) ~= expected_port", cfg_body)
        self.assertIn("obs_ws_port", cfg_body)
        self.assertIn("enabled_widgets", cfg_body)

        health_body = _extract_lua_function_body(self.source, "check_server_health")
        self.assertIn("is_obs_widgets_config_response(body, port)", health_body)

        apply_body = _extract_lua_function_body(self.source, "on_apply_port_clicked")
        same_port_idx = apply_body.find("if new_port == state.active_port then")
        next_block_idx = apply_body.find("-- 変更先ポートの事前確認", same_port_idx)
        same_port_block = apply_body[same_port_idx:next_block_idx]
        self.assertIn('status == "conflict"', same_port_block)
        self.assertIn("[ERR-8]", same_port_block)

        admin_body = _extract_lua_function_body(self.source, "on_open_admin_clicked")
        self.assertLess(admin_body.find("if state.busy then"), admin_body.find("state.last_open_admin_ts = now"))
        self.assertIn('status == "conflict"', admin_body)
        self.assertIn("[ERR-8]", admin_body)

        wh_body = _extract_lua_function_body(self.source, "winhttp_request")
        self.assertIn("WinHttpAddRequestHeaders 失敗", wh_body)
        self.assertIn(r'[\r\n]', wh_body)

        load_body = _extract_lua_function_body(self.source, "script_load")
        self.assertIn("bump_generation()", load_body)
        self.assertIn("clear_all_timers()", load_body)

    def test_err_numbering_consistency_and_no_nested_err_tags(self):
        # ヘッダーコメントに ERR-1〜ERR-14 の定義が揃っていること
        header = "\n".join(self.source.splitlines()[:45])
        for idx in range(1, 15):
            self.assertRegex(header, rf"ERR-{idx}\s*:")

        # 使用されている全 [ERR-N] タグが 1〜14 の範囲内であること
        found_nums = {int(m) for m in re.findall(r"\[ERR-(\d+)\]", self.source)}
        self.assertEqual(found_nums, set(range(1, 15)))

        # ラッパー関数で [ERR-10] の二重ネストを防ぐ strip_err_prefix を使っていること
        token_body = _extract_lua_function_body(self.source, "fetch_api_token")
        self.assertIn("strip_err_prefix(err)", token_body)
        shutdown_body = _extract_lua_function_body(self.source, "shutdown_server")
        self.assertIn("strip_err_prefix(err)", shutdown_body)

    def test_update_display_ui_no_direct_apply_and_busy_separation(self):
        # Issue #237: Lua画面への更新表示・直接適用禁止・state.busy分離 (ST-3)
        self.assertNotIn("/api/updater/apply", self.source, "Lua launcher must never call /api/updater/apply")
        self.assertNotIn("/api/updater/rollback", self.source, "Lua launcher must never call /api/updater/rollback")

        props_body = _extract_lua_function_body(self.source, "script_properties")
        self.assertIn('"update_status"', props_body)
        self.assertIn("OBS_TEXT_INFO", props_body)
        self.assertIn('"btn_check_update"', props_body)
        self.assertIn("on_check_update_clicked", props_body)
        self.assertIn("refresh_update_status_on_properties_open", props_body)
        self.assertNotIn("state.props", props_body, "Must not cache obs_properties_t* globally")

        apply_prop_body = _extract_lua_function_body(self.source, "apply_update_status_property")
        self.assertIn("obs_property_set_description", apply_prop_body)
        self.assertIn("obs_property_text_set_info_type", apply_prop_body)
        self.assertIn("OBS_TEXT_INFO_WARNING", apply_prop_body)
        self.assertIn("OBS_TEXT_INFO_NORMAL", apply_prop_body)

        # ST-3: 既存のサーバー操作ボタンは state.update_checking でブロックされないこと
        for fn in ("on_open_admin_clicked", "on_restart_clicked", "on_apply_port_clicked"):
            body = _extract_lua_function_body(self.source, fn)
            self.assertNotIn("update_checking", body, f"{fn} must not be blocked by state.update_checking")

        # 更新チェックタイマー・応答反映は state.busy を書き換えないこと
        for fn in ("request_async_update_check", "start_update_poll_timer", "apply_updater_status_response"):
            body = _extract_lua_function_body(self.source, fn)
            self.assertNotIn("state.busy =", body, f"{fn} must not mutate state.busy")

        # 6時間定期チェックと世代ガード・アンロード時クリーンアップ
        self.assertIn("UPDATE_CHECK_INTERVAL_SEC = 6 * 3600", self.source)
        poll_body = _extract_lua_function_body(self.source, "start_update_poll_timer")
        self.assertIn("ugen ~= state.update_gen", poll_body)
        self.assertIn("state.unloaded", poll_body)

        unload_body = _extract_lua_function_body(self.source, "script_unload")
        self.assertIn("bump_update_generation()", unload_body)
        self.assertIn("state.update_checking = false", unload_body)

    def test_update_display_dev_source_guard_semver_and_pii_exclusion(self):
        # 開発環境・配布外環境の表示文言と外部通信抑止
        fmt_body = _extract_lua_function_body(self.source, "format_update_status_text")
        self.assertIn("開発環境 / 自己更新無効", fmt_body)
        self.assertIn("配布パッケージ以外 / 自己更新無効", fmt_body)
        self.assertIn("管理画面から更新できます", fmt_body)
        self.assertIn("最新です", fmt_body)
        self.assertIn("更新を確認中...", fmt_body)
        self.assertIn("更新確認に失敗しました", fmt_body)

        # dev / source では ?check=async を送信しない
        req_body = _extract_lua_function_body(self.source, "request_async_update_check")
        self.assertIn("is_self_update_disabled_locally()", req_body)
        self.assertLess(req_body.find("is_self_update_disabled_locally()"), req_body.find("fetch_updater_status"))

        btn_body = _extract_lua_function_body(self.source, "on_check_update_clicked")
        self.assertIn("is_self_update_disabled_locally()", btn_body)
        self.assertIn("CHECK_UPDATE_DEBOUNCE_SEC", btn_body)
        self.assertIn("return true", btn_body)

        # 厳格 ASCII semver 検証と PII フィールド非抽出
        semver_body = _extract_lua_function_body(self.source, "sanitize_semver")
        self.assertIn("^%d+%.%d+%.%d+$", semver_body)

        for forbidden_pii in ("backup_dir", "recovery_instructions", "channel_name", "streamer_name"):
            self.assertNotIn(forbidden_pii, self.source, f"Launcher must not reference PII field: {forbidden_pii}")

        # サーバー未起動時の補助読み取りは .git 存在時にマーカーを使わない
        marker_body = _extract_lua_function_body(self.source, "read_package_marker_version")
        self.assertIn("has_git_marker(base_dir)", marker_body)
        self.assertIn("has_package_marker(base_dir)", marker_body)
        self.assertIn("sanitize_semver", marker_body)

        # T2: 一時失敗時に既存の「更新あり」状態を消失させない
        apply_body = _extract_lua_function_body(self.source, "apply_updater_status_response")
        self.assertIn("if info.update_available and info.latest_version then", apply_body)
        fail_body = _extract_lua_function_body(self.source, "handle_update_check_failure")
        self.assertIn("if info.update_available and info.latest_version then", fail_body)

    def test_update_display_unfetched_resets_checking_and_uses_poll_mode(self):
        """medium2 / low2 回帰: unfetched 応答時に checking 固着せず、ポーリングは ?check=poll を使うこと。"""
        apply_body = _extract_lua_function_body(self.source, "apply_updater_status_response")
        self.assertIn('if info.status == "checking" then', apply_body)
        self.assertIn('info.status = "unknown"', apply_body)
        self.assertIn("handle_update_check_failure()", apply_body)

        fetch_body = _extract_lua_function_body(self.source, "fetch_updater_status")
        self.assertIn('elseif check_mode == "poll" then', fetch_body)
        self.assertIn("/api/updater/status?check=poll", fetch_body)

        poll_body = _extract_lua_function_body(self.source, "start_update_poll_timer")
        self.assertIn('fetch_updater_status(port, "poll", false)', poll_body)

        btn_body = _extract_lua_function_body(self.source, "on_check_update_clicked")
        self.assertIn('fetch_updater_status(state.active_port, "poll", false)', btn_body)

        props_refresh_body = _extract_lua_function_body(self.source, "refresh_update_status_on_properties_open")
        self.assertIn('state.update_checking and "poll" or false', props_refresh_body)

    def test_update_check_never_sticks_in_checking_across_all_paths(self):
        """PR #238 Gate 3 回帰: 上限到達・失敗・世代/ポート不一致・タイマー不発火・開き直しで「更新を確認中...」が固着しないこと。"""
        # 1. 壁時計タイムアウト定数とヘルパーが存在すること
        self.assertIn("UPDATE_CHECK_TIMEOUT_SEC = 25", self.source)
        timeout_body = _extract_lua_function_body(self.source, "is_update_check_timed_out")
        self.assertIn("UPDATE_CHECK_TIMEOUT_SEC", timeout_body)
        self.assertIn("state.update_poll_timer == nil", timeout_body)

        enforce_body = _extract_lua_function_body(self.source, "enforce_update_check_timeout")
        self.assertIn("stop_update_poll_timer()", enforce_body)
        self.assertIn("handle_update_check_failure()", enforce_body)

        # 2. start_update_poll_timer: タイマー登録失敗・pcall 例外・ポート/世代不一致・壁時計上限で必ず解消されること
        poll_body = _extract_lua_function_body(self.source, "start_update_poll_timer")
        self.assertIn("clear_update_checking_state()", poll_body)
        self.assertIn("pcall(function()", poll_body)
        self.assertIn("is_update_check_timed_out()", poll_body)
        self.assertIn("if not add_managed_timer(poll_cb, UPDATE_POLL_INTERVAL_MS) then", poll_body)
        self.assertIn("handle_update_check_failure()", poll_body)

        # 3. refresh_update_status_on_properties_open:
        #    タイムアウト強制・HTTP 失敗時の checking 解消・エラー後 unfetched での自動再チェック抑止
        props_refresh_body = _extract_lua_function_body(self.source, "refresh_update_status_on_properties_open")
        self.assertIn("enforce_update_check_timeout()", props_refresh_body)
        self.assertIn("if not ok then", props_refresh_body)
        self.assertIn("handle_update_check_failure()", props_refresh_body)
        self.assertIn('prev_status == "unknown"', props_refresh_body)
        self.assertIn("state.update_info.last_check_ts == 0", props_refresh_body)

        # 4. on_check_update_clicked:
        #    タイムアウト強制・バックグラウンド完了済み結果の即時反映 (update_ui_dirty)
        btn_body = _extract_lua_function_body(self.source, "on_check_update_clicked")
        self.assertIn("enforce_update_check_timeout()", btn_body)
        self.assertIn("elseif state.update_ui_dirty then", btn_body)
        self.assertIn("is_update_check_timed_out()", btn_body)

        # 5. start_periodic_update_timer: update_checking 固着時も periodic tick でタイムアウト回収できること
        periodic_body = _extract_lua_function_body(self.source, "start_periodic_update_timer")
        pos_enforce = periodic_body.find("enforce_update_check_timeout()")
        pos_skip = periodic_body.find("if state.busy or state.update_checking then")
        self.assertGreater(pos_enforce, -1)
        self.assertLess(pos_enforce, pos_skip)

        # 6. format_update_status_text / apply_update_status_property: 描画前タイムアウト強制と dirty クリア
        fmt_body = _extract_lua_function_body(self.source, "format_update_status_text")
        self.assertIn("enforce_update_check_timeout()", fmt_body)
        apply_prop_body = _extract_lua_function_body(self.source, "apply_update_status_property")
        self.assertIn("state.update_ui_dirty = false", apply_prop_body)

        # 7. 手動確認完了時に「最新です」もログ出力して無言終了を防ぐこと
        apply_body = _extract_lua_function_body(self.source, "apply_updater_status_response")
        self.assertIn("if manual_pending then", apply_body)
        self.assertIn("更新確認が完了しました", apply_body)
        self.assertIn("state.update_ui_dirty = true", apply_body)


class TestObsWidgetsLauncherServerContractIntegration(unittest.TestCase):
    """Lua ランチャーが依存する HTTP エンドポイント契約と curl 通信形式の実測検証。"""

    def test_lua_curl_protocol_against_mock_server(self):
        curl_bin = shutil.which("curl")
        if not curl_bin:
            self.skipTest("curl is not available in this environment")

        expected_token = "test-launcher-token-12345"
        shutdown_called = threading.Event()
        received_headers = {}

        class _MockHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/api/config":
                    body = json.dumps({"status": "ok", "server_port": self.server.server_port}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/api/auth/token":
                    body = json.dumps({"api_token": expected_token}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path == "/api/server/shutdown":
                    length = int(self.headers.get("Content-Length") or "0")
                    if length > 0:
                        self.rfile.read(length)
                    tok = self.headers.get("X-Widget-Token", "")
                    received_headers["X-Widget-Token"] = tok
                    if tok != expected_token:
                        body = json.dumps({"error": "unauthorized"}).encode("utf-8")
                        self.send_response(401)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    shutdown_called.set()
                    body = json.dumps({"status": "shutting_down"}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        srv = HTTPServer(("127.0.0.1", 0), _MockHandler)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. GET /api/config (Lua の curl_request と同一引数形式)
            r_cfg = subprocess.run(
                [
                    curl_bin,
                    "-sS",
                    "--noproxy",
                    "*",
                    "--connect-timeout",
                    "1",
                    "--max-time",
                    "2",
                    "-w",
                    "\n%{http_code}",
                    "-X",
                    "GET",
                    "-H",
                    "Connection: close",
                    f"http://127.0.0.1:{port}/api/config",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(r_cfg.returncode, 0, r_cfg.stderr)
            body_cfg, code_cfg = r_cfg.stdout.rsplit("\n", 1)
            self.assertEqual(code_cfg, "200")
            # Lua 側の is_obs_widgets_config_response パターンと一致すること
            self.assertRegex(body_cfg, r'"status"\s*:\s*"ok"')
            self.assertRegex(body_cfg, r'"server_port"\s*:\s*\d+')

            # 2. GET /api/auth/token
            r_tok = subprocess.run(
                [
                    curl_bin,
                    "-sS",
                    "--noproxy",
                    "*",
                    "--connect-timeout",
                    "1",
                    "--max-time",
                    "2",
                    "-w",
                    "\n%{http_code}",
                    "-X",
                    "GET",
                    "-H",
                    "Connection: close",
                    f"http://127.0.0.1:{port}/api/auth/token",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            self.assertEqual(r_tok.returncode, 0, r_tok.stderr)
            body_tok, code_tok = r_tok.stdout.rsplit("\n", 1)
            self.assertEqual(code_tok, "200")
            m_tok = re.search(r'"api_token"\s*:\s*"([^"]*)"', body_tok)
            self.assertIsNotNone(m_tok)
            extracted_token = m_tok.group(1)
            self.assertEqual(extracted_token, expected_token)

            # 3. POST /api/server/shutdown (認証トークンを 0600 一時設定ファイル -K 経由で送信)
            fd, cfg_path = tempfile.mkstemp(prefix="obs_widgets_curl_test_")
            try:
                os.chmod(cfg_path, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(f'header = "X-Widget-Token: {extracted_token}"\n')
                    f.write('header = "Content-Type: application/json"\n')
                    f.write('header = "Connection: close"\n')
                self.assertEqual(stat.S_IMODE(os.stat(cfg_path).st_mode), 0o600)

                r_sd = subprocess.run(
                    [
                        curl_bin,
                        "-sS",
                        "--noproxy",
                        "*",
                        "--connect-timeout",
                        "1",
                        "--max-time",
                        "2",
                        "-w",
                        "\n%{http_code}",
                        "-X",
                        "POST",
                        "-K",
                        cfg_path,
                        "--data-raw",
                        "{}",
                        f"http://127.0.0.1:{port}/api/server/shutdown",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            finally:
                if os.path.exists(cfg_path):
                    os.remove(cfg_path)
            self.assertEqual(r_sd.returncode, 0, r_sd.stderr)
            body_sd, code_sd = r_sd.stdout.rsplit("\n", 1)
            self.assertEqual(code_sd, "200")
            self.assertIn("shutting_down", body_sd)
            self.assertTrue(shutdown_called.is_set())
            self.assertEqual(received_headers.get("X-Widget-Token"), expected_token)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3)

    @staticmethod
    def _parse_lua_curl_output(raw: str, popen_close_ok: bool = True):
        """obs_widgets_launcher.lua の curl_request 出力パースと終了コード判定を忠実に再現する。"""
        m_exit = re.match(r"^(.*)\n__OBS_CURL_EXIT__:(\d+)$", raw, re.DOTALL)
        if m_exit:
            payload, exit_str = m_exit.group(1), m_exit.group(2)
        else:
            m_exit_only = re.match(r"^__OBS_CURL_EXIT__:(\d+)$", raw)
            if m_exit_only:
                payload, exit_str = "", m_exit_only.group(1)
            else:
                payload, exit_str = "", None
        exit_code = int(exit_str) if exit_str is not None else None
        if not popen_close_ok or exit_code is None or exit_code != 0:
            return False, None, None, f"[ERR-10] curl 通信に失敗しました (exit={exit_code})"

        m_http = re.match(r"^(.*)\n(\d{3})$", payload, re.DOTALL)
        if m_http:
            resp_body, code_str = m_http.group(1), m_http.group(2)
        else:
            m_http_only = re.match(r"^(\d{3})$", payload)
            if m_http_only:
                resp_body, code_str = "", m_http_only.group(1)
            else:
                resp_body, code_str = "", None
        status_code = int(code_str) if code_str is not None else None
        if status_code is None or status_code < 100 or status_code > 599:
            return False, None, None, "[ERR-10] curl 応答から有効な HTTP ステータスコードを取得できませんでした"
        return True, status_code, resp_body, None

    @staticmethod
    def _is_obs_widgets_config_response(body: str, expected_port: int | None):
        """obs_widgets_launcher.lua の is_obs_widgets_config_response を忠実に再現する。"""
        if not isinstance(body, str) or not body:
            return False
        trimmed = body.strip()
        if not (trimmed.startswith("{") and trimmed.endswith("}")):
            return False
        if not re.search(r'"status"\s*:\s*"ok"', trimmed):
            return False
        m_port = re.search(r'"server_port"\s*:\s*(\d+)', trimmed)
        if m_port:
            if expected_port is not None and int(m_port.group(1)) != expected_port:
                return False
            return True
        has_obs_ws_port = re.search(r'"obs_ws_port"\s*:\s*\d+', trimmed) is not None
        has_enabled_widgets = re.search(r'"enabled_widgets"\s*:\s*\{', trimmed) is not None
        return has_obs_ws_port and has_enabled_widgets

    def _run_lua_style_check_server_health(self, curl_bin: str, port: int):
        """obs_widgets_launcher.lua の curl_request + check_server_health を実 HTTP で実行する。"""
        fd, cfg_path = tempfile.mkstemp(prefix="obs_widgets_health_test_")
        try:
            os.chmod(cfg_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write('header = "Connection: close"\n')
            cmd = (
                f"{curl_bin} -sS --noproxy '*' --connect-timeout 1 --max-time 2 "
                f"-w '\\n%{{http_code}}' -X 'GET' -K '{cfg_path}' "
                f"'http://127.0.0.1:{port}/api/config' 2>/dev/null; "
                "printf '\\n__OBS_CURL_EXIT__:%d' $?"
            )
            proc = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=5)
        finally:
            if os.path.exists(cfg_path):
                os.remove(cfg_path)

        # LuaJIT (Lua 5.1) の io.popen:close() は常に true を返す挙動を再現
        ok, code, body, err = self._parse_lua_curl_output(proc.stdout, popen_close_ok=True)
        if not ok:
            return "down", err, proc.stdout
        if code == 200 and self._is_obs_widgets_config_response(body, port):
            return "running", None, proc.stdout
        return "conflict", f"HTTP {code}（OBS_Widgets 以外の応答）", proc.stdout

    def test_check_server_health_three_branches_with_real_http(self):
        """空きポート=down / 既存 OBS_Widgets=running / 別アプリ=conflict の 3 分岐を実 HTTP + curl で検証する。"""
        curl_bin = shutil.which("curl")
        if not curl_bin:
            self.skipTest("curl is not available in this environment")

        # 1. 空きポート -> down（LuaJIT で p:close() == true でも HTTP 000 を conflict 扱いしないこと）
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            unused_port = s.getsockname()[1]
        status_down, detail_down, raw_down = self._run_lua_style_check_server_health(curl_bin, unused_port)
        self.assertEqual(status_down, "down", f"Expected down for unused port, got {status_down}: {raw_down!r}")
        self.assertIn("[ERR-10]", detail_down or "")
        self.assertIn("__OBS_CURL_EXIT__:", raw_down)
        self.assertNotIn("__OBS_CURL_EXIT__:0", raw_down)

        # 2a. 既存サーバー（server/handler.py の実 UnifiedWidgetHandler） -> running
        from server.handler import UnifiedWidgetHandler

        real_srv = ThreadingHTTPServer(("127.0.0.1", 0), UnifiedWidgetHandler)
        real_port = real_srv.server_port
        real_thread = threading.Thread(target=real_srv.serve_forever, daemon=True)
        real_thread.start()
        try:
            status_real, detail_real, raw_real = self._run_lua_style_check_server_health(curl_bin, real_port)
            self.assertEqual(
                status_real,
                "running",
                f"Expected running for real UnifiedWidgetHandler /api/config, got {status_real} ({detail_real}): {raw_real[:200]!r}",
            )
            self.assertIsNone(detail_real)
            self.assertIn('"server_port":', raw_real)
        finally:
            real_srv.shutdown()
            real_srv.server_close()
            real_thread.join(timeout=3)

        # 2b. 旧版/派生 OBS_Widgets サーバー（server_port なしの /api/config 実応答サンプル） -> running
        legacy_sample = {
            "status": "ok",
            "config_status": {"status": "ok", "error_code": None, "line": None, "column": None},
            "configured": False,
            "channel_name": "",
            "obs_ws_port": 4455,
            "enabled_widgets": {"comment_viewer": True, "ticker": True},
            "controller_enabled": False,
            "viewer_settings": {"theme": "dark"},
            "lan_ips": [],
            "local_hostname": "",
        }

        class _LegacyHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                body = json.dumps(legacy_sample).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        legacy_srv = HTTPServer(("127.0.0.1", 0), _LegacyHandler)
        legacy_port = legacy_srv.server_port
        legacy_thread = threading.Thread(target=legacy_srv.serve_forever, daemon=True)
        legacy_thread.start()
        try:
            status_legacy, detail_legacy, _ = self._run_lua_style_check_server_health(curl_bin, legacy_port)
            self.assertEqual(status_legacy, "running", f"Expected running for legacy /api/config: {detail_legacy}")
        finally:
            legacy_srv.shutdown()
            legacy_srv.server_close()
            legacy_thread.join(timeout=3)

        # 3. 別アプリ（HTML 200 / 汎用 JSON 200 / 404 / server_port 不一致） -> conflict
        conflict_cases = [
            ("html_200", 200, "text/html", "<html><body>Other App</body></html>"),
            ("generic_json_200", 200, "application/json", json.dumps({"status": "ok"})),
            ("not_found_404", 404, "text/plain", "Not Found"),
            (
                "wrong_port_200",
                200,
                "application/json",
                json.dumps({"status": "ok", "server_port": 9999, "obs_ws_port": 4455}),
            ),
        ]
        for label, resp_code, content_type, resp_text in conflict_cases:
            with self.subTest(case=label):
                payload_bytes = resp_text.encode("utf-8")

                class _OtherAppHandler(BaseHTTPRequestHandler):
                    def log_message(self, format, *args):
                        return

                    def do_GET(self):
                        self.send_response(resp_code)
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Length", str(len(payload_bytes)))
                        self.end_headers()
                        self.wfile.write(payload_bytes)

                other_srv = HTTPServer(("127.0.0.1", 0), _OtherAppHandler)
                other_port = other_srv.server_port
                other_thread = threading.Thread(target=other_srv.serve_forever, daemon=True)
                other_thread.start()
                try:
                    status_other, detail_other, _ = self._run_lua_style_check_server_health(curl_bin, other_port)
                    self.assertEqual(
                        status_other,
                        "conflict",
                        f"Expected conflict for {label}, got {status_other} ({detail_other})",
                    )
                    self.assertIn(f"HTTP {resp_code}", detail_other or "")
                finally:
                    other_srv.shutdown()
                    other_srv.server_close()
                    other_thread.join(timeout=3)

    def test_parse_curl_output_rejects_http_000_even_if_exit_zero(self):
        """万一 curl が exit 0 で HTTP 000 を返しても通信失敗 (down 側) として扱うこと。"""
        ok, code, body, err = self._parse_lua_curl_output("\n000\n__OBS_CURL_EXIT__:0", popen_close_ok=True)
        self.assertFalse(ok)
        self.assertIsNone(code)
        self.assertIsNone(body)
        self.assertIn("[ERR-10]", err or "")

    @staticmethod
    def _lua_apply_updater_status(info: dict, body: str) -> str:
        """obs_widgets_launcher.lua の apply_updater_status_response を忠実に再現する。"""
        def _fail() -> str:
            info["update_checking"] = False
            if not (info.get("update_available") and info.get("latest_version")):
                info["status"] = "error"
            return "error"

        trimmed = body.strip()
        if not (trimmed.startswith("{") and trimmed.endswith("}")):
            return _fail()
        if not re.search(r'"status"\s*:\s*"ok"', trimmed):
            return _fail()

        def _extract_str(key: str):
            m = re.search(rf'"{re.escape(key)}"\s*:\s*"([^"]*)"', trimmed)
            return m.group(1) if m else None

        def _extract_bool(key: str):
            m = re.search(rf'"{re.escape(key)}"\s*:\s*(true|false)', trimmed)
            if not m:
                return None
            return m.group(1) == "true"

        def _semver(raw):
            return raw if isinstance(raw, str) and re.fullmatch(r"\d+\.\d+\.\d+", raw) else None

        ver = _semver(_extract_str("current_version"))
        if ver:
            info["current_version"] = ver
        mode = _extract_str("install_mode")
        if mode in ("dev", "package", "source"):
            info["install_mode"] = mode
        supported = _extract_bool("self_update_supported")
        if supported is not None:
            info["self_update_supported"] = supported

        if info.get("self_update_supported") is False or info.get("install_mode") in ("dev", "source"):
            info["update_checking"] = False
            info["update_available"] = False
            info["latest_version"] = None
            info["status"] = "disabled"
            return "disabled"

        in_progress = _extract_bool("check_in_progress") is True
        has_release = re.search(r'"release"\s*:\s*\{', trimmed) is not None
        has_check_error = re.search(r'"check_error"\s*:\s*\{', trimmed) is not None

        if in_progress:
            info["update_checking"] = True
            if not (info.get("update_available") and info.get("latest_version")):
                info["status"] = "checking"
            return "in_progress"

        if has_check_error:
            return _fail()

        if has_release:
            info["update_checking"] = False
            latest_ver = _semver(_extract_str("latest_version"))
            update_avail = _extract_bool("update_available") is True
            if update_avail and latest_ver:
                info["latest_version"] = latest_ver
                info["update_available"] = True
                info["status"] = "update_available"
            else:
                info["latest_version"] = latest_ver
                info["update_available"] = False
                info["status"] = "up_to_date"
            return "done"

        info["update_checking"] = False
        if info.get("status") == "checking":
            info["status"] = "unknown"
        return "unfetched"

    def _run_lua_style_curl_get(self, curl_bin: str, port: int, path: str):
        cmd = (
            f"{curl_bin} -sS --noproxy '*' --connect-timeout 1 --max-time 2 "
            f"-w '\\n%{{http_code}}' -X 'GET' "
            f"'http://127.0.0.1:{port}{path}' 2>/dev/null; "
            "printf '\\n__OBS_CURL_EXIT__:%d' $?"
        )
        proc = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=5)
        return self._parse_lua_curl_output(proc.stdout, popen_close_ok=True)

    def test_update_status_curl_integration_real_handler_and_state_transitions(self):
        """実 UnifiedWidgetHandler (dev) とモックサーバー (package 最新/更新あり/一時エラー) を curl で検証する。"""
        curl_bin = shutil.which("curl")
        if not curl_bin:
            self.skipTest("curl is not available in this environment")

        # 1. 実 UnifiedWidgetHandler (開発環境 .git あり) -> dev / self_update_supported=false
        from server.handler import UnifiedWidgetHandler

        real_srv = ThreadingHTTPServer(("127.0.0.1", 0), UnifiedWidgetHandler)
        real_port = real_srv.server_port
        real_thread = threading.Thread(target=real_srv.serve_forever, daemon=True)
        real_thread.start()
        try:
            ok, code, body, err = self._run_lua_style_curl_get(curl_bin, real_port, "/api/updater/status")
            self.assertTrue(ok, err)
            self.assertEqual(code, 200)
            dev_info = {"update_available": False, "status": "unknown"}
            outcome = self._lua_apply_updater_status(dev_info, body)
            self.assertEqual(outcome, "disabled")
            self.assertEqual(dev_info["install_mode"], "dev")
            self.assertFalse(dev_info["self_update_supported"])
            self.assertRegex(dev_info["current_version"], r"^\d+\.\d+\.\d+$")
        finally:
            real_srv.shutdown()
            real_srv.server_close()
            real_thread.join(timeout=3)

        # 2. モックサーバー (package: 確認中 -> 更新あり -> 一時エラーでも更新あり維持 -> 最新へ遷移)
        responses = {
            "/api/updater/status?check=async": {
                "status": "ok",
                "current_version": "1.3.1",
                "install_mode": "package",
                "self_update_supported": True,
                "check_in_progress": True,
                "release": None,
                "check_error": None,
            },
            "/api/updater/status?step=update": {
                "status": "ok",
                "current_version": "1.3.1",
                "install_mode": "package",
                "self_update_supported": True,
                "check_in_progress": False,
                "release": {
                    "found": True,
                    "current_version": "1.3.1",
                    "latest_version": "1.4.0",
                    "update_available": True,
                },
                "check_error": None,
                "last_state": {"backup_dir": "/var/tmp/obs_widgets_backups_sample"},
            },
            "/api/updater/status?step=error": {
                "status": "ok",
                "current_version": "1.3.1",
                "install_mode": "package",
                "self_update_supported": True,
                "check_in_progress": False,
                "release": None,
                "check_error": {"error": "network timeout", "code": "network_error", "transient": True},
            },
            "/api/updater/status?step=unfetched": {
                "status": "ok",
                "current_version": "1.3.1",
                "install_mode": "package",
                "self_update_supported": True,
                "check_in_progress": False,
                "release": None,
                "check_error": None,
            },
            "/api/updater/status?step=latest": {
                "status": "ok",
                "current_version": "1.4.0",
                "install_mode": "package",
                "self_update_supported": True,
                "check_in_progress": False,
                "release": {
                    "found": True,
                    "current_version": "1.4.0",
                    "latest_version": "1.4.0",
                    "update_available": False,
                },
                "check_error": None,
            },
        }

        class _MockUpdaterHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                payload = responses.get(self.path)
                if payload is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        mock_srv = HTTPServer(("127.0.0.1", 0), _MockUpdaterHandler)
        mock_port = mock_srv.server_port
        mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        mock_thread.start()
        try:
            pkg_info = {"update_available": False, "status": "unknown"}

            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?check=async")
            self.assertTrue(ok)
            self.assertEqual(code, 200)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "in_progress")
            self.assertTrue(pkg_info["update_checking"])
            self.assertEqual(pkg_info["status"], "checking")

            # medium2: checking 中に unfetched 応答を受けても checking 固着せず unknown へ復帰する
            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?step=unfetched")
            self.assertTrue(ok)
            self.assertEqual(code, 200)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "unfetched")
            self.assertFalse(pkg_info["update_checking"])
            self.assertEqual(pkg_info["status"], "unknown")

            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?step=update")
            self.assertTrue(ok)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "done")
            self.assertTrue(pkg_info["update_available"])
            self.assertEqual(pkg_info["latest_version"], "1.4.0")
            self.assertEqual(pkg_info["status"], "update_available")

            # 既に update_available の状態で unfetched が返っても既存表示を保持する
            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?step=unfetched")
            self.assertTrue(ok)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "unfetched")
            self.assertFalse(pkg_info["update_checking"])
            self.assertEqual(pkg_info["status"], "update_available")

            # T2: 一時エラーでも既存の「更新あり」状態を保持
            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?step=error")
            self.assertTrue(ok)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "error")
            self.assertFalse(pkg_info["update_checking"])
            self.assertTrue(pkg_info["update_available"])
            self.assertEqual(pkg_info["latest_version"], "1.4.0")
            self.assertEqual(pkg_info["status"], "update_available")

            # 最新バージョン到達後は up_to_date へ更新
            ok, code, body, _ = self._run_lua_style_curl_get(curl_bin, mock_port, "/api/updater/status?step=latest")
            self.assertTrue(ok)
            self.assertEqual(self._lua_apply_updater_status(pkg_info, body), "done")
            self.assertFalse(pkg_info["update_available"])
            self.assertEqual(pkg_info["status"], "up_to_date")
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()
            mock_thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
