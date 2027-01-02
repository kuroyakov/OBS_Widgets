-- OBS_Widgets Public 向け OBS Lua ランチャー (Issue #157)
--
-- 機能概要:
--   - OBS 起動時 (script_load) にローカルサーバー (server.py) の既存稼働を確認し、
--     未起動ならバックグラウンドで自動起動する。
--   - Windows: LuaJIT FFI + CreateProcessW (CREATE_NO_WINDOW / UTF-16 パス /
--     環境変数継承 + OBS_WIDGETS_PORT, OBS_WIDGETS_OWNER_PID 注入) により
--     同梱 Python (<BASE_DIR>\python\pythonw.exe) を窓なしで起動する。
--     HTTP 通信は WinHTTP、管理画面起動は ShellExecuteW を使用する。
--   - macOS: python3 を自動探索し、シェルエスケープ付きでバックグラウンド起動する。
--     ログは data/logs/server.log へ追記（起動時 5MB 以上なら .1 へ退避）。
--     HTTP 通信は curl、管理画面起動は open を使用する。
--   - 対象 OS: Windows / macOS のみ（Linux は非対応。誤登録時は明示エラーで停止し
--     `python3 server.py` の手動起動を案内する）。
--   - script_unload ではサーバーを停止せず、タイマーとコールバックのみ確実に解除する。
--   - OBS 終了イベント (OBS_FRONTEND_EVENT_EXIT) で認証付きシャットダウン
--     (GET /api/auth/token -> POST /api/server/shutdown with X-Widget-Token) を送信する。
--     送信が間に合わない場合も server.py 側の OBS_WIDGETS_OWNER_PID watchdog が回収する。
--   - UI: ポート入力欄 + 3 ボタン（管理画面を開く / サーバーを再起動 / ポート変更を適用）。
--     連打ガードと世代 (generation) ガードにより非同期タイマー競合を防止する。
--
-- 異常系エラーコード定義 (ERR-1〜ERR-14):
--   ERR-1 : server.py 不在
--   ERR-2 : Windows 同梱 Python (<BASE_DIR>\python\pythonw.exe) 不在
--   ERR-3 : macOS python3 未検出（CLT スタブ除外後）
--   ERR-4 : Windows LuaJIT FFI / DLL / 必須シンボル初期化失敗
--   ERR-5 : Windows プロセス起動失敗 (環境ブロック / UTF-16 変換 / CreateProcessW)
--   ERR-6 : macOS ログ準備・退避警告 / バックグラウンド起動失敗
--   ERR-7 : ポート番号不正 (1024〜65535 外・非整数)
--   ERR-8 : ポート競合（OBS_Widgets 以外のプロセスが使用中）
--   ERR-9 : サーバー起動待ちタイムアウト
--   ERR-10: ローカル HTTP 通信失敗 (WinHTTP / curl)
--   ERR-11: API トークン取得失敗 (/api/auth/token)
--   ERR-12: 認証付きシャットダウン失敗 / 停止待ちタイムアウト (/api/server/shutdown)
--   ERR-13: ブラウザ起動失敗 (ShellExecuteW / open, Best Effort)
--   ERR-14: 連打・並行操作ガードによるスキップ / 世代不整合

local obs = obslua

local DEFAULT_PORT = 8080
local MIN_PORT = 1024
local MAX_PORT = 65535
local LOG_ROTATE_MAX_BYTES = 5 * 1024 * 1024 -- 5MB
local ENV_DATA_DIR = "OBS_WIDGETS_DATA_DIR"
local APP_DATA_DIR_NAME = "OBS_Widgets"
local PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"

local STARTUP_POLL_INTERVAL_MS = 500
local STARTUP_POLL_MAX_ATTEMPTS = 30 -- 最大 15 秒
local SHUTDOWN_POLL_INTERVAL_MS = 300
local SHUTDOWN_POLL_MAX_ATTEMPTS = 15 -- 最大 4.5 秒
local OPEN_ADMIN_DEBOUNCE_SEC = 1
local CHECK_UPDATE_DEBOUNCE_SEC = 2
local UPDATE_CHECK_INTERVAL_SEC = 6 * 3600 -- 6 時間ごと
local UPDATE_PERIODIC_TICK_MS = 60 * 1000 -- 1 分ごとに経過時間を判定
local UPDATE_POLL_INTERVAL_MS = 1000
local UPDATE_POLL_MAX_ATTEMPTS = 25 -- 最大 25 秒（サーバー側 20 秒タイムアウトを包含）
local UPDATE_CHECK_TIMEOUT_SEC = 25 -- タイマー不発火・遅延時も 25 秒で上限解消
local PACKAGE_MARKER_MAX_BYTES = 16 * 1024

local WINHTTP_MAX_RESPONSE_BYTES = 256 * 1024

local state = {
    platform = nil,
    base_dir = nil,
    active_port = DEFAULT_PORT,
    configured_port = DEFAULT_PORT,
    busy = false,
    busy_reason = "",
    generation = 0,
    update_gen = 0,
    update_checking = false,
    update_check_started_at = 0,
    update_manual_pending = false,
    update_ui_dirty = false,
    unloaded = false,
    frontend_cb_registered = false,
    shutting_down_on_exit = false,
    last_open_admin_ts = 0,
    last_check_update_ts = 0,
    active_timers = {},
    update_poll_timer = nil,
    update_periodic_timer = nil,
    update_info = {
        current_version = nil,
        install_mode = nil,
        self_update_supported = nil,
        latest_version = nil,
        update_available = false,
        status = "unknown",
        last_check_ts = 0,
        notified_version = nil,
    },
    server_pid = nil,
    win_ffi_ready = false,
    win_ffi_init_attempted = false,
    win_ffi = nil,
    win_kernel32 = nil,
    win_shell32 = nil,
    win_winhttp = nil,
}

-------------------------------------------------------------------------------
-- ログ・ユーティリティ
-------------------------------------------------------------------------------

local function log_info(msg)
    if obs and obs.script_log then
        obs.script_log(obs.LOG_INFO, "[OBS_Widgets] " .. tostring(msg))
    end
end

local function log_warn(msg)
    if obs and obs.script_log then
        obs.script_log(obs.LOG_WARNING, "[OBS_Widgets] " .. tostring(msg))
    end
end

local function log_error(msg)
    if obs and obs.script_log then
        obs.script_log(obs.LOG_ERROR, "[OBS_Widgets] " .. tostring(msg))
    end
end

local function detect_platform()
    if jit and jit.os then
        if jit.os == "Windows" then
            return "windows"
        elseif jit.os == "OSX" then
            return "macos"
        elseif jit.os == "Linux" then
            return "linux"
        else
            return "unsupported"
        end
    end
    if package and package.config and package.config:sub(1, 1) == "\\" then
        return "windows"
    end
    return "unsupported"
end

local function get_platform()
    if not state.platform then
        state.platform = detect_platform()
    end
    return state.platform
end

local function is_windows()
    return get_platform() == "windows"
end

local function is_supported_platform()
    local p = get_platform()
    return p == "windows" or p == "macos"
end

local function log_unsupported_platform_error()
    local p = get_platform()
    if p == "linux" then
        log_error("Linux 環境は Lua ランチャー (obs_widgets_launcher.lua) 非対応です（Windows / macOS のみ対象）。展開フォルダで `python3 server.py` を手動起動してください。")
    else
        local raw_os = (jit and jit.os) and tostring(jit.os) or "unknown"
        log_error(string.format(
            "この OS (%s) は Lua ランチャー (obs_widgets_launcher.lua) 非対応です（Windows / macOS のみ対象）。展開フォルダで `python3 server.py` を手動起動してください。",
            raw_os
        ))
    end
end

local function trim(s)
    if type(s) ~= "string" then
        return ""
    end
    return (s:gsub("^%s+", ""):gsub("%s+$", ""))
end

local function validate_port(raw)
    local n = tonumber(raw)
    if not n or math.floor(n) ~= n then
        return nil, "ポート番号は整数で指定してください"
    end
    if n < MIN_PORT or n > MAX_PORT then
        return nil, string.format("ポート番号は %d〜%d の範囲で指定してください (指定値: %d)", MIN_PORT, MAX_PORT, n)
    end
    return n, nil
end

local function get_base_dir()
    if state.base_dir then
        return state.base_dir
    end
    local sp = ""
    if type(script_path) == "function" then
        sp = script_path() or ""
    end
    if sp == "" then
        return ""
    end
    -- 末尾のスラッシュ/バックスラッシュを除去しつつディレクトリを抽出
    local dir = sp:match("^(.*)[/\\][^/\\]*$") or sp
    dir = dir:gsub("[/\\]+$", "")
    if is_windows() then
        dir = dir:gsub("/", "\\")
    end
    state.base_dir = dir
    return dir
end

local function join_path(a, b)
    if not a or a == "" then
        return b or ""
    end
    if not b or b == "" then
        return a
    end
    local sep = is_windows() and "\\" or "/"
    local left = a:gsub("[/\\]+$", "")
    local right = b:gsub("^[/\\]+", "")
    return left .. sep .. right
end

local function file_exists(path)
    if not path or path == "" then
        return false
    end
    local f = io.open(path, "rb")
    if f then
        f:close()
        return true
    end
    return false
end

local function execute_ok(r1, r2, r3)
    -- Lua 5.1 / LuaJIT: 終了コード数値 (0 が成功)
    if type(r1) == "number" then
        return r1 == 0, r1
    end
    -- Lua 5.2+: true/nil, "exit"/"signal", code
    if type(r1) == "boolean" then
        return r1, r3 or (r1 and 0 or 1)
    end
    return false, r3 or 1
end

local function shell_quote(s)
    local str = tostring(s or "")
    return "'" .. str:gsub("'", "'\\''") .. "'"
end

local function quote_win_arg(arg)
    local s = tostring(arg or "")
    if s == "" then
        return '""'
    end
    if not s:find('[%s"]') then
        return s
    end
    local out = { '"' }
    local bs_count = 0
    for i = 1, #s do
        local ch = s:sub(i, i)
        if ch == "\\" then
            bs_count = bs_count + 1
        elseif ch == '"' then
            out[#out + 1] = string.rep("\\", bs_count * 2 + 1)
            out[#out + 1] = '"'
            bs_count = 0
        else
            if bs_count > 0 then
                out[#out + 1] = string.rep("\\", bs_count)
                bs_count = 0
            end
            out[#out + 1] = ch
        end
    end
    if bs_count > 0 then
        out[#out + 1] = string.rep("\\", bs_count * 2)
    end
    out[#out + 1] = '"'
    return table.concat(out)
end

local function sanitize_token(raw)
    if type(raw) ~= "string" then
        return nil
    end
    local tok = trim(raw)
    if tok == "" then
        return nil
    end
    -- 制御文字・改行・空白を含む不正トークンを拒否
    if tok:find("[%c%s]") then
        return nil
    end
    return tok
end

local function bump_generation()
    state.generation = state.generation + 1
    return state.generation
end

local function bump_update_generation()
    state.update_gen = state.update_gen + 1
    return state.update_gen
end

local function clear_all_timers()
    if obs and obs.timer_remove then
        for cb, _ in pairs(state.active_timers) do
            pcall(obs.timer_remove, cb)
            state.active_timers[cb] = nil
        end
    else
        state.active_timers = {}
    end
    state.update_poll_timer = nil
    state.update_periodic_timer = nil
end

local function add_managed_timer(cb, interval_ms)
    if not (obs and obs.timer_add) then
        return false
    end
    state.active_timers[cb] = true
    obs.timer_add(cb, interval_ms)
    return true
end

local function remove_managed_timer(cb)
    if obs and obs.timer_remove then
        pcall(obs.timer_remove, cb)
    end
    state.active_timers[cb] = nil
end

local function release_busy(gen)
    if gen == nil or gen == state.generation then
        state.busy = false
        state.busy_reason = ""
    end
end

local function strip_err_prefix(msg)
    local s = tostring(msg or "")
    return (s:gsub("^%[ERR%-%d+%]%s*", ""))
end

local function log_port_change_guidance(new_port)
    log_info(string.format(
        "ポート変更案内: 管理画面は http://localhost:%d/Admin/ です。OBS に登録済みのブラウザソース URL（ウィジェット URL）は自動更新されないため、ポート番号を %d に更新してください。",
        new_port, new_port
    ))
    if new_port ~= DEFAULT_PORT then
        log_info(string.format(
            "ポート変更案内: 既定ポート (%d) 以外を使用する場合、Twitch / TwitCasting の OAuth リダイレクト URI 設定の更新が必要です（YouTube OAuth 認可はポート %d 固定のため非対応です）。",
            DEFAULT_PORT, DEFAULT_PORT
        ))
    end
end

-------------------------------------------------------------------------------
-- Windows FFI 初期化・プロセス起動・WinHTTP・ブラウザ起動 (ERR-2, ERR-4, ERR-5, ERR-10, ERR-13)
-------------------------------------------------------------------------------

local WIN_CP_UTF8 = 65001
local WIN_CREATE_NO_WINDOW = 0x08000000
local WIN_CREATE_UNICODE_ENVIRONMENT = 0x00000400
local WIN_STARTF_USESHOWWINDOW = 0x00000001
local WIN_SW_HIDE = 0
local WIN_SW_SHOWNORMAL = 1
local WIN_FILE_ATTR_INVALID = 0xFFFFFFFF
local WIN_FILE_ATTR_DIRECTORY = 0x00000010
local WIN_FILE_ATTR_REPARSE_POINT = 0x00000400

local WINHTTP_ACCESS_TYPE_NO_PROXY = 1
local WINHTTP_QUERY_STATUS_CODE = 19
local WINHTTP_QUERY_FLAG_NUMBER = 0x20000000
local WINHTTP_ADDREQ_FLAG_ADD = 0x20000000
local WINHTTP_ADDREQ_FLAG_REPLACE = 0x80000000

local WIN_FFI_STRUCT_DEFS = {
    {
        name = "OW_STARTUPINFOW",
        cdef = [[
            typedef struct _OW_STARTUPINFOW {
                uint32_t cb;
                uint16_t* lpReserved;
                uint16_t* lpDesktop;
                uint16_t* lpTitle;
                uint32_t dwX;
                uint32_t dwY;
                uint32_t dwXSize;
                uint32_t dwYSize;
                uint32_t dwXCountChars;
                uint32_t dwYCountChars;
                uint32_t dwFillAttribute;
                uint32_t dwFlags;
                uint16_t wShowWindow;
                uint16_t cbReserved2;
                uint8_t* lpReserved2;
                void*    hStdInput;
                void*    hStdOutput;
                void*    hStdError;
            } OW_STARTUPINFOW;
        ]],
    },
    {
        name = "OW_PROCESS_INFORMATION",
        cdef = [[
            typedef struct _OW_PROCESS_INFORMATION {
                void*    hProcess;
                void*    hThread;
                uint32_t dwProcessId;
                uint32_t dwThreadId;
            } OW_PROCESS_INFORMATION;
        ]],
    },
}

local WIN_FFI_FUNC_DEFS = {
    "int MultiByteToWideChar(uint32_t CodePage, uint32_t dwFlags, const char* lpMultiByteStr, int cbMultiByte, uint16_t* lpWideCharStr, int cchWideChar);",
    "int WideCharToMultiByte(uint32_t CodePage, uint32_t dwFlags, const uint16_t* lpWideCharStr, int cchWideChar, char* lpMultiByteStr, int cbMultiByte, const char* lpDefaultChar, int32_t* lpUsedDefaultChar);",
    "uint32_t GetLastError(void);",
    "uint32_t GetCurrentProcessId(void);",
    "uint32_t GetFileAttributesW(const uint16_t* lpFileName);",
    "uint16_t* GetEnvironmentStringsW(void);",
    "int32_t FreeEnvironmentStringsW(uint16_t* penv);",
    "int32_t CreateProcessW(const uint16_t* lpApplicationName, uint16_t* lpCommandLine, void* lpProcessAttributes, void* lpThreadAttributes, int32_t bInheritHandles, uint32_t dwCreationFlags, void* lpEnvironment, const uint16_t* lpCurrentDirectory, OW_STARTUPINFOW* lpStartupInfo, OW_PROCESS_INFORMATION* lpProcessInformation);",
    "int32_t CloseHandle(void* hObject);",
    "void* ShellExecuteW(void* hwnd, const uint16_t* lpOperation, const uint16_t* lpFile, const uint16_t* lpParameters, const uint16_t* lpDirectory, int nShowCmd);",
    "void* WinHttpOpen(const uint16_t* pszAgentW, uint32_t dwAccessType, const uint16_t* pszProxyW, const uint16_t* pszProxyBypassW, uint32_t dwFlags);",
    "int32_t WinHttpSetTimeouts(void* hInternet, int nResolveTimeout, int nConnectTimeout, int nSendTimeout, int nReceiveTimeout);",
    "void* WinHttpConnect(void* hSession, const uint16_t* pswzServerName, uint16_t nServerPort, uint32_t dwReserved);",
    "void* WinHttpOpenRequest(void* hConnect, const uint16_t* pwszVerb, const uint16_t* pwszObjectName, const uint16_t* pwszVersion, const uint16_t* pwszReferrer, const uint16_t** ppwszAcceptTypes, uint32_t dwFlags);",
    "int32_t WinHttpAddRequestHeaders(void* hRequest, const uint16_t* lpszHeaders, uint32_t dwHeadersLength, uint32_t dwModifiers);",
    "int32_t WinHttpSendRequest(void* hRequest, const uint16_t* lpszHeaders, uint32_t dwHeadersLength, void* lpOptional, uint32_t dwOptionalLength, uint32_t dwTotalLength, uintptr_t dwContext);",
    "int32_t WinHttpReceiveResponse(void* hRequest, void* lpReserved);",
    "int32_t WinHttpQueryHeaders(void* hRequest, uint32_t dwInfoLevel, const uint16_t* pwszName, void* lpBuffer, uint32_t* lpdwBufferLength, uint32_t* lpdwIndex);",
    "int32_t WinHttpQueryDataAvailable(void* hRequest, uint32_t* lpdwNumberOfBytesAvailable);",
    "int32_t WinHttpReadData(void* hRequest, void* lpBuffer, uint32_t dwNumberOfBytesToRead, uint32_t* lpdwNumberOfBytesRead);",
    "int32_t WinHttpCloseHandle(void* hInternet);",
}

local function verify_windows_ffi_symbols(ffi, k32, s32, wh)
    local required_types = { "OW_STARTUPINFOW", "OW_PROCESS_INFORMATION" }
    for _, type_name in ipairs(required_types) do
        local ok_t = pcall(ffi.typeof, type_name)
        if not ok_t then
            return false, "missing FFI type: " .. type_name
        end
    end

    local checks = {
        { lib = k32, name = "MultiByteToWideChar" },
        { lib = k32, name = "WideCharToMultiByte" },
        { lib = k32, name = "GetLastError" },
        { lib = k32, name = "GetCurrentProcessId" },
        { lib = k32, name = "GetFileAttributesW" },
        { lib = k32, name = "GetEnvironmentStringsW" },
        { lib = k32, name = "FreeEnvironmentStringsW" },
        { lib = k32, name = "CreateProcessW" },
        { lib = k32, name = "CloseHandle" },
        { lib = s32, name = "ShellExecuteW" },
        { lib = wh, name = "WinHttpOpen" },
        { lib = wh, name = "WinHttpSetTimeouts" },
        { lib = wh, name = "WinHttpConnect" },
        { lib = wh, name = "WinHttpOpenRequest" },
        { lib = wh, name = "WinHttpAddRequestHeaders" },
        { lib = wh, name = "WinHttpSendRequest" },
        { lib = wh, name = "WinHttpReceiveResponse" },
        { lib = wh, name = "WinHttpQueryHeaders" },
        { lib = wh, name = "WinHttpQueryDataAvailable" },
        { lib = wh, name = "WinHttpReadData" },
        { lib = wh, name = "WinHttpCloseHandle" },
    }
    for _, item in ipairs(checks) do
        local ok_sym = pcall(function()
            return item.lib[item.name]
        end)
        if not ok_sym then
            return false, "missing FFI symbol: " .. item.name
        end
    end
    return true, nil
end

local function init_windows_ffi()
    if state.win_ffi_init_attempted then
        return state.win_ffi_ready
    end
    state.win_ffi_init_attempted = true

    local ok_ffi, ffi = pcall(require, "ffi")
    if not ok_ffi or not ffi then
        log_error("[ERR-4] LuaJIT FFI モジュールの読み込みに失敗しました: " .. tostring(ffi))
        return false
    end

    -- 構造体は専用名 (OW_*) を用い、未定義時のみ個別に cdef して他スクリプトとの衝突を防ぐ
    for _, item in ipairs(WIN_FFI_STRUCT_DEFS) do
        local has_type = pcall(ffi.typeof, item.name)
        if not has_type then
            local ok_s, s_err = pcall(ffi.cdef, item.cdef)
            if not ok_s then
                log_warn("[ERR-4] FFI 構造体定義警告 (" .. item.name .. "): " .. tostring(s_err))
            end
        end
    end

    -- 関数宣言は 1 件ずつ pcall(ffi.cdef, ...) し、既存宣言との再定義衝突で後続が欠落するのを防ぐ
    for _, decl in ipairs(WIN_FFI_FUNC_DEFS) do
        local ok_f, f_err = pcall(ffi.cdef, decl)
        if not ok_f then
            log_warn("[ERR-4] FFI 関数定義警告: " .. tostring(f_err))
        end
    end

    local ok_k32, k32 = pcall(ffi.load, "kernel32")
    local ok_s32, s32 = pcall(ffi.load, "shell32")
    local ok_wh, wh = pcall(ffi.load, "winhttp")
    if not ok_k32 or not ok_s32 or not ok_wh then
        log_error(string.format(
            "[ERR-4] Windows DLL の読み込みに失敗しました (kernel32=%s, shell32=%s, winhttp=%s)",
            tostring(ok_k32), tostring(ok_s32), tostring(ok_wh)
        ))
        return false
    end

    local sym_ok, sym_err = verify_windows_ffi_symbols(ffi, k32, s32, wh)
    if not sym_ok then
        log_error("[ERR-4] Windows FFI 必須シンボルの検証に失敗しました: " .. tostring(sym_err))
        return false
    end

    state.win_ffi = ffi
    state.win_kernel32 = k32
    state.win_shell32 = s32
    state.win_winhttp = wh
    state.win_ffi_ready = true
    return true
end

local function utf8_to_utf16(str)
    if not init_windows_ffi() then
        return nil, 0, "FFI unavailable"
    end
    local ffi = state.win_ffi
    local k32 = state.win_kernel32
    local s = tostring(str or "")
    if #s == 0 then
        local empty = ffi.new("uint16_t[1]")
        empty[0] = 0
        return empty, 0, nil
    end
    local needed = k32.MultiByteToWideChar(WIN_CP_UTF8, 0, s, #s, nil, 0)
    if needed <= 0 then
        return nil, 0, "MultiByteToWideChar size query failed (err=" .. tostring(k32.GetLastError()) .. ")"
    end
    local buf = ffi.new("uint16_t[?]", needed + 1)
    local written = k32.MultiByteToWideChar(WIN_CP_UTF8, 0, s, #s, buf, needed)
    if written <= 0 then
        return nil, 0, "MultiByteToWideChar convert failed (err=" .. tostring(k32.GetLastError()) .. ")"
    end
    buf[written] = 0
    return buf, written, nil
end

local function utf16_ptr_to_utf8(wptr, wlen)
    local ffi = state.win_ffi
    local k32 = state.win_kernel32
    if wlen <= 0 then
        return ""
    end
    local needed = k32.WideCharToMultiByte(WIN_CP_UTF8, 0, wptr, wlen, nil, 0, nil, nil)
    if needed <= 0 then
        return ""
    end
    local buf = ffi.new("char[?]", needed)
    local written = k32.WideCharToMultiByte(WIN_CP_UTF8, 0, wptr, wlen, buf, needed, nil, nil)
    if written <= 0 then
        return ""
    end
    return ffi.string(buf, written)
end

local function win_file_exists(path)
    if not path or path == "" then
        return false
    end
    if init_windows_ffi() then
        local wpath = utf8_to_utf16(path)
        if wpath then
            local attrs = tonumber(state.win_kernel32.GetFileAttributesW(wpath))
            if attrs and attrs ~= WIN_FILE_ATTR_INVALID then
                return (attrs % (WIN_FILE_ATTR_DIRECTORY * 2)) < WIN_FILE_ATTR_DIRECTORY
            end
            return false
        end
    end
    return file_exists(path)
end

local function win_regular_non_symlink_file_exists(path)
    if not path or path == "" then
        return false
    end
    if init_windows_ffi() then
        local wpath = utf8_to_utf16(path)
        if wpath then
            local attrs = tonumber(state.win_kernel32.GetFileAttributesW(wpath))
            if attrs and attrs ~= WIN_FILE_ATTR_INVALID then
                local is_dir = (math.floor(attrs / WIN_FILE_ATTR_DIRECTORY) % 2) == 1
                local is_reparse = (math.floor(attrs / WIN_FILE_ATTR_REPARSE_POINT) % 2) == 1
                return (not is_dir) and (not is_reparse)
            end
            return false
        end
    end
    return file_exists(path)
end

local function win_path_lexists(path)
    if not path or path == "" then
        return false
    end
    if init_windows_ffi() then
        local wpath = utf8_to_utf16(path)
        if wpath then
            local attrs = tonumber(state.win_kernel32.GetFileAttributesW(wpath))
            return attrs ~= nil and attrs ~= WIN_FILE_ATTR_INVALID
        end
    end
    return file_exists(path)
end

local function win_get_env_var(name)
    if not name or name == "" then
        return nil
    end
    if init_windows_ffi() then
        local k32 = state.win_kernel32
        local raw_env = k32.GetEnvironmentStringsW()
        if raw_env ~= nil then
            local target_upper = name:upper()
            local found_val = nil
            pcall(function()
                local idx = 0
                while raw_env[idx] ~= 0 do
                    local start_idx = idx
                    while raw_env[idx] ~= 0 do
                        idx = idx + 1
                    end
                    local entry_len = idx - start_idx
                    if entry_len > 0 then
                        local entry = utf16_ptr_to_utf8(raw_env + start_idx, entry_len)
                        local eq_pos = entry:find("=", 2, true)
                        if eq_pos then
                            local key = entry:sub(1, eq_pos - 1)
                            if key:upper() == target_upper then
                                found_val = entry:sub(eq_pos + 1)
                                return
                            end
                        end
                    end
                    idx = idx + 1
                end
            end)
            k32.FreeEnvironmentStringsW(raw_env)
            return found_val
        end
    end
    return os.getenv(name)
end

local function get_env_var(name)
    if is_windows() then
        return win_get_env_var(name)
    end
    return os.getenv(name)
end

local function is_abs_path(p)
    if type(p) ~= "string" or p == "" then
        return false
    end
    if is_windows() then
        return p:match("^[A-Za-z]:[/\\]") ~= nil or p:sub(1, 1) == "\\" or p:sub(1, 1) == "/"
    end
    return p:sub(1, 1) == "/"
end

local function expand_tilde_path(p)
    if type(p) ~= "string" or p == "" then
        return ""
    end
    if p == "~" or p:sub(1, 2) == "~/" or (is_windows() and p:sub(1, 2) == "~\\") then
        local home_key = is_windows() and "USERPROFILE" or "HOME"
        local home = trim(get_env_var(home_key) or "")
        if home ~= "" and is_abs_path(home) then
            if p == "~" then
                return home
            end
            return join_path(home, p:sub(3))
        end
    end
    return p
end

local function has_git_marker(base_dir)
    if not base_dir or base_dir == "" then
        return false
    end
    local git_path = join_path(base_dir, ".git")
    if is_windows() then
        return win_path_lexists(git_path)
    end
    local q = shell_quote(git_path)
    return execute_ok(os.execute("test -e " .. q .. " || test -L " .. q))
end

local function has_package_marker(base_dir)
    if not base_dir or base_dir == "" then
        return false
    end
    local marker_path = join_path(base_dir, PACKAGE_MARKER_FILENAME)
    if is_windows() then
        return win_regular_non_symlink_file_exists(marker_path)
    end
    local q = shell_quote(marker_path)
    return execute_ok(os.execute("test -f " .. q .. " && test ! -L " .. q))
end

local function resolve_data_dir(base_dir)
    -- server/config.py の resolve_data_dir および server.py の _resolve_server_log_dir と同一の 4 段階規則 (Issue #231)
    local raw_override = trim(get_env_var(ENV_DATA_DIR) or "")
    if raw_override ~= "" then
        local expanded = expand_tilde_path(raw_override)
        if is_abs_path(expanded) then
            return expanded
        end
        return join_path(base_dir, expanded)
    end

    if has_git_marker(base_dir) then
        return join_path(base_dir, "data")
    end

    if has_package_marker(base_dir) then
        if is_windows() then
            local appdata = trim(get_env_var("APPDATA") or "")
            if appdata ~= "" and is_abs_path(appdata) then
                return join_path(join_path(appdata, APP_DATA_DIR_NAME), "data")
            end
            local profile = trim(get_env_var("USERPROFILE") or "")
            if profile ~= "" and is_abs_path(profile) then
                return join_path(
                    join_path(join_path(join_path(profile, "AppData"), "Roaming"), APP_DATA_DIR_NAME),
                    "data"
                )
            end
        elseif get_platform() == "macos" then
            local home = trim(get_env_var("HOME") or "")
            if home ~= "" and is_abs_path(home) then
                return join_path(
                    join_path(join_path(join_path(home, "Library"), "Application Support"), APP_DATA_DIR_NAME),
                    "data"
                )
            end
        else
            local xdg = trim(get_env_var("XDG_DATA_HOME") or "")
            if xdg ~= "" and is_abs_path(xdg) then
                return join_path(join_path(xdg, APP_DATA_DIR_NAME), "data")
            end
            local home = trim(get_env_var("HOME") or "")
            if home ~= "" and is_abs_path(home) then
                return join_path(
                    join_path(join_path(join_path(home, ".local"), "share"), APP_DATA_DIR_NAME),
                    "data"
                )
            end
        end
    end

    return join_path(base_dir, "data")
end

local function resolve_server_log_path(base_dir)
    if not base_dir or base_dir == "" then
        return "data/logs/server.log"
    end
    return join_path(join_path(resolve_data_dir(base_dir), "logs"), "server.log")
end

local function build_win_env_block(overrides)
    if not init_windows_ffi() then
        return nil, "FFI unavailable"
    end
    local ffi = state.win_ffi
    local k32 = state.win_kernel32

    local entries_by_upper = {}
    local raw_env = k32.GetEnvironmentStringsW()
    if raw_env == nil then
        return nil, "GetEnvironmentStringsW failed (err=" .. tostring(k32.GetLastError()) .. ")"
    end

    local ok_parse, parse_err = pcall(function()
        local idx = 0
        while raw_env[idx] ~= 0 do
            local start_idx = idx
            while raw_env[idx] ~= 0 do
                idx = idx + 1
            end
            local entry_len = idx - start_idx
            if entry_len > 0 then
                local entry = utf16_ptr_to_utf8(raw_env + start_idx, entry_len)
                -- 先頭 '=' のドライブ擬似変数 (=C:=...) はそのまま保持し、通常変数は大文字キーで重複統合
                local eq_pos = entry:find("=", 2, true)
                if eq_pos then
                    local key = entry:sub(1, eq_pos - 1)
                    local val = entry:sub(eq_pos + 1)
                    entries_by_upper[key:upper()] = { key = key, val = val }
                elseif entry:sub(1, 1) == "=" then
                    entries_by_upper[entry:upper()] = { raw = entry }
                end
            end
            idx = idx + 1
        end
    end)

    k32.FreeEnvironmentStringsW(raw_env)

    if not ok_parse then
        return nil, "environment parse failed: " .. tostring(parse_err)
    end

    for k, v in pairs(overrides or {}) do
        entries_by_upper[k:upper()] = { key = k, val = tostring(v) }
    end

    local sorted_keys = {}
    for uk, _ in pairs(entries_by_upper) do
        sorted_keys[#sorted_keys + 1] = uk
    end
    table.sort(sorted_keys)

    local chunks = {}
    local total_u16 = 1 -- 終端の追加 NUL 分
    for _, uk in ipairs(sorted_keys) do
        local item = entries_by_upper[uk]
        local line = item.raw or (item.key .. "=" .. item.val)
        local wbuf, wlen, werr = utf8_to_utf16(line)
        if not wbuf then
            return nil, "environment UTF-16 encode failed: " .. tostring(werr)
        end
        chunks[#chunks + 1] = { buf = wbuf, len = wlen }
        total_u16 = total_u16 + wlen + 1
    end

    local env_block = ffi.new("uint16_t[?]", total_u16)
    local pos = 0
    for _, chunk in ipairs(chunks) do
        for i = 0, chunk.len - 1 do
            env_block[pos] = chunk.buf[i]
            pos = pos + 1
        end
        env_block[pos] = 0
        pos = pos + 1
    end
    env_block[pos] = 0

    return env_block, nil
end

local function launch_server_windows(base_dir, server_py, port)
    if not init_windows_ffi() then
        return false, nil, "[ERR-4] Windows FFI の初期化に失敗したためサーバーを起動できません"
    end

    -- 未決1確定: 同梱 Python パスは <BASE_DIR>\python\pythonw.exe
    local pythonw_path = join_path(join_path(base_dir, "python"), "pythonw.exe")
    if not win_file_exists(pythonw_path) then
        return false, nil, "[ERR-2] 同梱 Python が見つかりません: " .. pythonw_path .. "（配布パッケージを再展開してください）"
    end

    local ffi = state.win_ffi
    local k32 = state.win_kernel32
    local owner_pid = tonumber(k32.GetCurrentProcessId())

    local env_block, env_err = build_win_env_block({
        OBS_WIDGETS_PORT = tostring(port),
        OBS_WIDGETS_OWNER_PID = tostring(owner_pid),
    })
    if not env_block then
        return false, nil, "[ERR-5] 環境変数ブロックの構築に失敗しました: " .. tostring(env_err)
    end

    local cmdline_str = quote_win_arg(pythonw_path) .. " " .. quote_win_arg(server_py)
    local app_w, _, app_err = utf8_to_utf16(pythonw_path)
    local cmd_w, _, cmd_err = utf8_to_utf16(cmdline_str)
    local cwd_w, _, cwd_err = utf8_to_utf16(base_dir)
    if not app_w or not cmd_w or not cwd_w then
        return false, nil, "[ERR-5] UTF-16 パス変換に失敗しました: " .. tostring(app_err or cmd_err or cwd_err)
    end

    local si = ffi.new("OW_STARTUPINFOW[1]")
    si[0].cb = ffi.sizeof("OW_STARTUPINFOW")
    si[0].dwFlags = WIN_STARTF_USESHOWWINDOW
    si[0].wShowWindow = WIN_SW_HIDE

    local pi = ffi.new("OW_PROCESS_INFORMATION[1]")
    local flags = WIN_CREATE_NO_WINDOW + WIN_CREATE_UNICODE_ENVIRONMENT

    -- bInheritHandles = 0 (FALSE): OBS のソケットハンドル (port 4455 等) を継承しない
    local ok = k32.CreateProcessW(
        app_w,
        cmd_w,
        nil,
        nil,
        0,
        flags,
        env_block,
        cwd_w,
        si,
        pi
    )
    if ok == 0 then
        local win_err = tonumber(k32.GetLastError())
        return false, nil, string.format("[ERR-5] CreateProcessW に失敗しました (GetLastError=%d)", win_err or -1)
    end

    local child_pid = tonumber(pi[0].dwProcessId)
    if pi[0].hThread ~= nil then
        k32.CloseHandle(pi[0].hThread)
    end
    if pi[0].hProcess ~= nil then
        k32.CloseHandle(pi[0].hProcess)
    end

    return true, child_pid, nil
end

local function winhttp_request(method, port, path, headers, body)
    if not init_windows_ffi() then
        return false, nil, nil, "[ERR-4] WinHTTP 利用不可（FFI 未初期化）"
    end

    local ffi = state.win_ffi
    local k32 = state.win_kernel32
    local wh = state.win_winhttp

    local ua_w = utf8_to_utf16("OBS_Widgets_Launcher/1.0")
    local host_w = utf8_to_utf16("127.0.0.1")
    local method_w = utf8_to_utf16(method)
    local path_w = utf8_to_utf16(path)
    if not ua_w or not host_w or not method_w or not path_w then
        return false, nil, nil, "[ERR-10] WinHTTP リクエストパラメータの UTF-16 変換に失敗しました"
    end

    local hSession = nil
    local hConnect = nil
    local hRequest = nil

    local function cleanup()
        if hRequest ~= nil then
            wh.WinHttpCloseHandle(hRequest)
            hRequest = nil
        end
        if hConnect ~= nil then
            wh.WinHttpCloseHandle(hConnect)
            hConnect = nil
        end
        if hSession ~= nil then
            wh.WinHttpCloseHandle(hSession)
            hSession = nil
        end
    end

    hSession = wh.WinHttpOpen(ua_w, WINHTTP_ACCESS_TYPE_NO_PROXY, nil, nil, 0)
    if hSession == nil then
        local err = tonumber(k32.GetLastError())
        return false, nil, nil, string.format("[ERR-10] WinHttpOpen 失敗 (err=%d)", err or -1)
    end

    wh.WinHttpSetTimeouts(hSession, 1000, 1500, 1500, 2000)

    hConnect = wh.WinHttpConnect(hSession, host_w, port, 0)
    if hConnect == nil then
        local err = tonumber(k32.GetLastError())
        cleanup()
        return false, nil, nil, string.format("[ERR-10] WinHttpConnect 失敗 (err=%d)", err or -1)
    end

    hRequest = wh.WinHttpOpenRequest(hConnect, method_w, path_w, nil, nil, nil, 0)
    if hRequest == nil then
        local err = tonumber(k32.GetLastError())
        cleanup()
        return false, nil, nil, string.format("[ERR-10] WinHttpOpenRequest 失敗 (err=%d)", err or -1)
    end

    if headers then
        for k, v in pairs(headers) do
            local ks = tostring(k)
            local vs = tostring(v)
            if ks:find("[\r\n]") or vs:find("[\r\n]") then
                cleanup()
                return false, nil, nil, "[ERR-10] WinHTTP リクエストヘッダーに不正な改行が含まれています"
            end
            local header_line = ks .. ": " .. vs .. "\r\n"
            local hw, hlen = utf8_to_utf16(header_line)
            if not hw or hlen <= 0 then
                cleanup()
                return false, nil, nil, "[ERR-10] WinHTTP リクエストヘッダーの UTF-16 変換に失敗しました"
            end
            local added = wh.WinHttpAddRequestHeaders(
                hRequest,
                hw,
                hlen,
                WINHTTP_ADDREQ_FLAG_ADD + WINHTTP_ADDREQ_FLAG_REPLACE
            )
            if added == 0 then
                local err = tonumber(k32.GetLastError())
                cleanup()
                return false, nil, nil, string.format("[ERR-10] WinHttpAddRequestHeaders 失敗 (err=%d)", err or -1)
            end
        end
    end

    local body_str = body or ""
    local body_len = #body_str
    local body_ptr = nil
    if body_len > 0 then
        body_ptr = ffi.cast("void*", ffi.cast("const char*", body_str))
    end

    local sent = wh.WinHttpSendRequest(hRequest, nil, 0, body_ptr, body_len, body_len, 0)
    if sent == 0 then
        local err = tonumber(k32.GetLastError())
        cleanup()
        return false, nil, nil, string.format("[ERR-10] WinHttpSendRequest 失敗 (err=%d)", err or -1)
    end

    local recvd = wh.WinHttpReceiveResponse(hRequest, nil)
    if recvd == 0 then
        local err = tonumber(k32.GetLastError())
        cleanup()
        return false, nil, nil, string.format("[ERR-10] WinHttpReceiveResponse 失敗 (err=%d)", err or -1)
    end

    local status_code = ffi.new("uint32_t[1]")
    local status_size = ffi.new("uint32_t[1]", ffi.sizeof("uint32_t"))
    local q_ok = wh.WinHttpQueryHeaders(
        hRequest,
        WINHTTP_QUERY_STATUS_CODE + WINHTTP_QUERY_FLAG_NUMBER,
        nil,
        status_code,
        status_size,
        nil
    )
    if q_ok == 0 then
        local err = tonumber(k32.GetLastError())
        cleanup()
        return false, nil, nil, string.format("[ERR-10] WinHttpQueryHeaders 失敗 (err=%d)", err or -1)
    end

    local chunks = {}
    local total_bytes = 0
    while true do
        local avail = ffi.new("uint32_t[1]")
        if wh.WinHttpQueryDataAvailable(hRequest, avail) == 0 then
            break
        end
        local n = tonumber(avail[0]) or 0
        if n <= 0 then
            break
        end
        if total_bytes + n > WINHTTP_MAX_RESPONSE_BYTES then
            n = WINHTTP_MAX_RESPONSE_BYTES - total_bytes
            if n <= 0 then
                break
            end
        end
        local buf = ffi.new("char[?]", n)
        local read_n = ffi.new("uint32_t[1]")
        if wh.WinHttpReadData(hRequest, buf, n, read_n) == 0 then
            break
        end
        local got = tonumber(read_n[0]) or 0
        if got <= 0 then
            break
        end
        chunks[#chunks + 1] = ffi.string(buf, got)
        total_bytes = total_bytes + got
        if total_bytes >= WINHTTP_MAX_RESPONSE_BYTES then
            break
        end
    end

    local code = tonumber(status_code[0])
    cleanup()
    if not code or code < 100 or code > 599 then
        return false, nil, nil, "[ERR-10] WinHTTP 応答から有効な HTTP ステータスコードを取得できませんでした"
    end
    return true, code, table.concat(chunks), nil
end

local function open_browser_windows(url)
    if not init_windows_ffi() then
        return false, "[ERR-4] FFI 未初期化のためブラウザを起動できません"
    end
    local ffi = state.win_ffi
    local op_w = utf8_to_utf16("open")
    local url_w = utf8_to_utf16(url)
    if not op_w or not url_w then
        return false, "[ERR-13] URL の UTF-16 変換に失敗しました"
    end
    local res = state.win_shell32.ShellExecuteW(nil, op_w, url_w, nil, nil, WIN_SW_SHOWNORMAL)
    local code = tonumber(ffi.cast("intptr_t", res))
    if not code or code <= 32 then
        return false, string.format("[ERR-13] ShellExecuteW に失敗しました (code=%s)", tostring(code))
    end
    return true, nil
end

-------------------------------------------------------------------------------
-- macOS 実装 (ERR-3, ERR-6, ERR-10, ERR-13)
-------------------------------------------------------------------------------

local MACOS_PYTHON_CANDIDATES = {
    "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3",
    "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
}
local MACOS_SYSTEM_PYTHON3 = "/usr/bin/python3"

local function is_executable_macos(path)
    if not path or path == "" then
        return false
    end
    local q = shell_quote(path)
    local ok = execute_ok(os.execute("test -f " .. q .. " && test -x " .. q))
    return ok
end

local function has_macos_clt()
    -- /usr/bin/python3 は Xcode Command Line Tools (CLT) 未導入時もスタブバイナリとして存在するため、
    -- xcode-select -p で CLT 実体の有無を確認してスタブ誤検知と GUI ポップアップを防ぐ
    local ok = execute_ok(os.execute("xcode-select -p >/dev/null 2>&1"))
    return ok
end

local function is_usable_macos_python3(path)
    if not is_executable_macos(path) then
        return false
    end
    if path == MACOS_SYSTEM_PYTHON3 then
        return has_macos_clt()
    end
    return true
end

local function find_macos_python3()
    -- 1. 既知のユーザー導入パス (Homebrew / python.org)
    for _, candidate in ipairs(MACOS_PYTHON_CANDIDATES) do
        if is_usable_macos_python3(candidate) then
            return candidate
        end
    end
    -- 2. PATH 上の python3（/usr/bin/python3 は後方フォールバックへ回す）
    local p = io.popen("command -v python3 2>/dev/null", "r")
    if p then
        local out = trim(p:read("*a") or "")
        p:close()
        if out ~= "" and out ~= MACOS_SYSTEM_PYTHON3 and is_usable_macos_python3(out) then
            return out
        end
    end
    -- 3. 後方フォールバック: /usr/bin/python3（CLT 実体確認付き）
    if is_usable_macos_python3(MACOS_SYSTEM_PYTHON3) then
        return MACOS_SYSTEM_PYTHON3
    end
    return nil
end

local function get_owner_pid_macos()
    local ok_ffi, ffi = pcall(require, "ffi")
    if ok_ffi and ffi then
        local has_getpid = pcall(function()
            return ffi.C.getpid
        end)
        if not has_getpid then
            pcall(ffi.cdef, "int getpid(void);")
        end
        local ok_pid, pid = pcall(function()
            return tonumber(ffi.C.getpid())
        end)
        if ok_pid and pid and pid > 0 then
            return math.floor(pid)
        end
    end
    local p = io.popen("echo $PPID", "r")
    if p then
        local raw = trim(p:read("*a") or "")
        p:close()
        local pid = tonumber(raw)
        if pid and pid > 0 then
            return math.floor(pid)
        end
    end
    return nil
end

local function prepare_macos_log_path(base_dir)
    -- Issue #157 / #231: resolve_data_dir(base_dir)/logs/server.log 追記（5MB 以上なら server.log.1 へ退避）
    -- ディレクトリ作成や退避に失敗しても起動自体は止めず /dev/null へフォールバック (Best Effort)
    local data_dir = resolve_data_dir(base_dir)
    local logs_dir = join_path(data_dir, "logs")
    local log_path = join_path(logs_dir, "server.log")

    local mkdir_ok = execute_ok(os.execute("mkdir -p " .. shell_quote(logs_dir)))
    if not mkdir_ok then
        log_warn("[ERR-6] ログディレクトリの作成に失敗したため /dev/null へフォールバックします: " .. logs_dir)
        return "/dev/null"
    end

    local f = io.open(log_path, "rb")
    if f then
        local size = f:seek("end") or 0
        f:close()
        if size >= LOG_ROTATE_MAX_BYTES then
            local backup_path = log_path .. ".1"
            pcall(os.remove, backup_path)
            local renamed, ren_err = os.rename(log_path, backup_path)
            if not renamed then
                log_warn("[ERR-6] ログファイルの 5MB 退避に失敗したため追記を継続します: " .. tostring(ren_err))
            end
        end
    end

    return log_path
end

local function launch_server_macos(base_dir, server_py, port)
    local python3 = find_macos_python3()
    if not python3 then
        return false, nil, "[ERR-3] python3 が見つかりません（/usr/bin/python3 の CLT スタブのみの場合は除く）。Homebrew、python.org、または xcode-select --install で Python 3 を導入してください"
    end

    local log_path = prepare_macos_log_path(base_dir)
    local owner_pid = get_owner_pid_macos()

    local env_prefix = "OBS_WIDGETS_PORT=" .. tostring(port)
    if owner_pid then
        env_prefix = env_prefix .. " OBS_WIDGETS_OWNER_PID=" .. tostring(owner_pid)
    end

    local cmd = string.format(
        "cd %s && %s nohup %s %s >> %s 2>&1 </dev/null &",
        shell_quote(base_dir),
        env_prefix,
        shell_quote(python3),
        shell_quote(server_py),
        shell_quote(log_path)
    )
    local ok, code = execute_ok(os.execute(cmd))
    if not ok then
        return false, nil, string.format("[ERR-6] サーバーのバックグラウンド起動に失敗しました (exit=%s)", tostring(code))
    end
    return true, nil, nil
end

local function escape_curl_config_value(s)
    return (tostring(s or ""):gsub("\\", "\\\\"):gsub('"', '\\"'))
end

local function write_curl_header_config(headers)
    local lines = {}
    for k, v in pairs(headers) do
        local ks = tostring(k)
        local vs = tostring(v)
        if ks:find("[\r\n]") or vs:find("[\r\n]") then
            return nil, "[ERR-10] curl リクエストヘッダーに不正な改行が含まれています"
        end
        lines[#lines + 1] = 'header = "' .. escape_curl_config_value(ks .. ": " .. vs) .. '"\n'
    end
    if #lines == 0 then
        return nil, nil
    end

    -- umask 077 + mktemp で 0600 の一時設定ファイルを作成し、X-Widget-Token 等をコマンドライン引数 (ps) へ露出させない
    local p = io.popen('d="${TMPDIR:-/tmp}"; umask 077 && mktemp "${d%/}/obs_widgets_curl.XXXXXX" 2>/dev/null', "r")
    if not p then
        return nil, "[ERR-10] curl ヘッダー一時ファイルの作成に失敗しました"
    end
    local cfg_path = trim(p:read("*a") or "")
    local ok = execute_ok(p:close())
    if not ok or cfg_path == "" or not file_exists(cfg_path) then
        return nil, "[ERR-10] curl ヘッダー一時ファイルの確保に失敗しました"
    end

    local f, open_err = io.open(cfg_path, "wb")
    if not f then
        pcall(os.remove, cfg_path)
        return nil, "[ERR-10] curl ヘッダー一時ファイルを開けませんでした: " .. tostring(open_err)
    end
    local write_ok, write_err = f:write(table.concat(lines))
    f:close()
    if not write_ok then
        pcall(os.remove, cfg_path)
        return nil, "[ERR-10] curl ヘッダー一時ファイルの書き込みに失敗しました: " .. tostring(write_err)
    end
    return cfg_path, nil
end

local function curl_request(method, port, path, headers, body)
    local cfg_path = nil
    if headers then
        local cfg_err
        cfg_path, cfg_err = write_curl_header_config(headers)
        if cfg_err then
            return false, nil, nil, cfg_err
        end
    end

    local function cleanup_cfg()
        if cfg_path then
            pcall(os.remove, cfg_path)
            cfg_path = nil
        end
    end

    local parts = {
        "curl",
        "-sS",
        "--noproxy",
        "'*'",
        "--connect-timeout",
        "1",
        "--max-time",
        "2",
        "-w",
        shell_quote("\\n%{http_code}"),
        "-X",
        shell_quote(method),
    }

    if cfg_path then
        parts[#parts + 1] = "-K"
        parts[#parts + 1] = shell_quote(cfg_path)
    end

    if body and #body > 0 then
        parts[#parts + 1] = "--data-raw"
        parts[#parts + 1] = shell_quote(body)
    end

    local url = string.format("http://127.0.0.1:%d%s", port, path)
    parts[#parts + 1] = shell_quote(url)
    parts[#parts + 1] = "2>/dev/null"

    -- LuaJIT (Lua 5.1) の io.popen:close() は子プロセスが非 0 終了しても true を返すため、
    -- シェル側で curl の終了コードを末尾マーカーとして明示出力し確実に検出する。
    local cmd = table.concat(parts, " ") .. "; printf '\\n__OBS_CURL_EXIT__:%d' $?"
    local p = io.popen(cmd, "r")
    if not p then
        cleanup_cfg()
        return false, nil, nil, "[ERR-10] curl プロセスの起動に失敗しました"
    end
    local raw = p:read("*a") or ""
    local ok = execute_ok(p:close())
    cleanup_cfg()

    local payload, exit_str = raw:match("^(.*)\n__OBS_CURL_EXIT__:(%d+)$")
    if not exit_str then
        exit_str = raw:match("^__OBS_CURL_EXIT__:(%d+)$")
        payload = ""
    end
    local exit_code = tonumber(exit_str)
    if not ok or exit_code == nil or exit_code ~= 0 then
        return false, nil, nil, string.format("[ERR-10] curl 通信に失敗しました (exit=%s)", tostring(exit_code or "unknown"))
    end

    local resp_body, code_str = payload:match("^(.*)\n(%d%d%d)$")
    if not code_str then
        code_str = payload:match("^(%d%d%d)$")
        resp_body = ""
    end
    local status_code = tonumber(code_str)
    if not status_code or status_code < 100 or status_code > 599 then
        return false, nil, nil, "[ERR-10] curl 応答から有効な HTTP ステータスコードを取得できませんでした"
    end

    return true, status_code, resp_body or "", nil
end

local function open_browser_macos(url)
    local ok, code = execute_ok(os.execute("open " .. shell_quote(url) .. " >/dev/null 2>&1"))
    if not ok then
        return false, string.format("[ERR-13] open コマンドでのブラウザ起動に失敗しました (exit=%s)", tostring(code))
    end
    return true, nil
end

-------------------------------------------------------------------------------
-- 共通 HTTP / サーバー制御
-------------------------------------------------------------------------------

local function http_request(method, port, path, headers, body)
    if is_windows() then
        return winhttp_request(method, port, path, headers, body)
    end
    return curl_request(method, port, path, headers, body)
end

local function is_obs_widgets_config_response(body, expected_port)
    if type(body) ~= "string" or body == "" then
        return false
    end
    local trimmed = trim(body)
    if trimmed:sub(1, 1) ~= "{" or trimmed:sub(-1) ~= "}" then
        return false
    end
    -- server/handler.py の GET /api/config は {"status": "ok", ..., "server_port": <int>, ...} を返す。
    -- 旧版/派生サーバーで server_port が未実装な場合も OBS_Widgets 固有キー (obs_ws_port + enabled_widgets) で識別する。
    local has_status_ok = trimmed:find('"status"%s*:%s*"ok"') ~= nil
    if not has_status_ok then
        return false
    end
    local port_str = trimmed:match('"server_port"%s*:%s*(%d+)')
    if port_str then
        if expected_port ~= nil and tonumber(port_str) ~= expected_port then
            return false
        end
        return true
    end
    local has_obs_ws_port = trimmed:find('"obs_ws_port"%s*:%s*%d+') ~= nil
    local has_enabled_widgets = trimmed:find('"enabled_widgets"%s*:%s*{') ~= nil
    return has_obs_ws_port and has_enabled_widgets
end

local function sanitize_semver(raw)
    if type(raw) ~= "string" then
        return nil
    end
    if raw:match("^%d+%.%d+%.%d+$") then
        return raw
    end
    return nil
end

local function sanitize_install_mode(raw)
    if raw == "dev" or raw == "package" or raw == "source" then
        return raw
    end
    return nil
end

local function extract_json_string(body, key)
    if type(body) ~= "string" or type(key) ~= "string" then
        return nil
    end
    return body:match('"' .. key .. '"%s*:%s*"([^"]*)"')
end

local function extract_json_bool(body, key)
    if type(body) ~= "string" or type(key) ~= "string" then
        return nil
    end
    local val = body:match('"' .. key .. '"%s*:%s*(true)') or body:match('"' .. key .. '"%s*:%s*(false)')
    if val == "true" then
        return true
    elseif val == "false" then
        return false
    end
    return nil
end

local function read_package_marker_version(base_dir)
    if not base_dir or base_dir == "" then
        return nil
    end
    -- .git 存在時は server/version.py と整合させマーカー値を使わない
    if has_git_marker(base_dir) or not has_package_marker(base_dir) then
        return nil
    end
    local marker_path = join_path(base_dir, PACKAGE_MARKER_FILENAME)
    local ok, content = pcall(function()
        local f = io.open(marker_path, "rb")
        if not f then
            return nil
        end
        local data = f:read(PACKAGE_MARKER_MAX_BYTES)
        f:close()
        return data
    end)
    if not ok or type(content) ~= "string" or content == "" then
        return nil
    end
    return sanitize_semver(extract_json_string(content, "version"))
end

local function detect_local_install_info(base_dir)
    if has_git_marker(base_dir) then
        return {
            install_mode = "dev",
            self_update_supported = false,
            current_version = nil,
        }
    end
    if has_package_marker(base_dir) then
        return {
            install_mode = "package",
            self_update_supported = true,
            current_version = read_package_marker_version(base_dir),
        }
    end
    return {
        install_mode = "source",
        self_update_supported = false,
        current_version = nil,
    }
end

local function stop_update_poll_timer()
    if state.update_poll_timer then
        remove_managed_timer(state.update_poll_timer)
        state.update_poll_timer = nil
    end
end

local function clear_update_checking_state()
    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    local info = state.update_info
    if info.status == "checking" then
        if info.update_available and info.latest_version then
            info.status = "update_available"
        else
            info.status = "unknown"
        end
        state.update_ui_dirty = true
    end
end

local function reset_update_info()
    stop_update_poll_timer()
    bump_update_generation()
    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    state.update_ui_dirty = false
    local local_info = detect_local_install_info(get_base_dir())
    state.update_info = {
        current_version = local_info.current_version,
        install_mode = local_info.install_mode,
        self_update_supported = local_info.self_update_supported,
        latest_version = nil,
        update_available = false,
        status = "unknown",
        last_check_ts = 0,
        notified_version = nil,
    }
end

local function apply_config_update_info(body)
    if type(body) ~= "string" or body == "" then
        return
    end
    local info = state.update_info
    local ver = sanitize_semver(extract_json_string(body, "app_version"))
    if ver then
        info.current_version = ver
    end
    local mode = sanitize_install_mode(extract_json_string(body, "install_mode"))
    if mode then
        info.install_mode = mode
    end
    local supported = extract_json_bool(body, "self_update_supported")
    if supported ~= nil then
        info.self_update_supported = supported
    end
end

local function handle_update_check_failure()
    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    state.update_ui_dirty = true
    local info = state.update_info
    info.last_check_ts = os.time()
    -- T2: 既に「更新あり」を保持している状態での一時失敗は既存表示を上書き消失させない
    if info.update_available and info.latest_version then
        info.status = "update_available"
        log_warn("更新確認で一時エラーが発生しましたが、既存の更新通知を維持します。")
    else
        info.status = "error"
        log_warn("更新確認に失敗しました。時間をおいて再確認してください。")
    end
end

local function is_update_check_timed_out()
    if not (state.update_checking or state.update_info.status == "checking") then
        return false
    end
    local started_at = state.update_check_started_at or 0
    if started_at <= 0 then
        return state.update_poll_timer == nil
    end
    return (os.time() - started_at) >= UPDATE_CHECK_TIMEOUT_SEC
end

local function enforce_update_check_timeout()
    if is_update_check_timed_out() then
        stop_update_poll_timer()
        handle_update_check_failure()
        return true
    end
    return false
end

local function apply_updater_status_response(body)
    if type(body) ~= "string" or body == "" then
        handle_update_check_failure()
        return "error"
    end
    local trimmed = trim(body)
    if trimmed:sub(1, 1) ~= "{" or trimmed:sub(-1) ~= "}" then
        handle_update_check_failure()
        return "error"
    end
    if trimmed:find('"status"%s*:%s*"ok"') == nil then
        handle_update_check_failure()
        return "error"
    end

    local info = state.update_info
    local ver = sanitize_semver(extract_json_string(trimmed, "current_version"))
    if ver then
        info.current_version = ver
    end
    local mode = sanitize_install_mode(extract_json_string(trimmed, "install_mode"))
    if mode then
        info.install_mode = mode
    end
    local supported = extract_json_bool(trimmed, "self_update_supported")
    if supported ~= nil then
        info.self_update_supported = supported
    end

    if info.self_update_supported == false or info.install_mode == "dev" or info.install_mode == "source" then
        state.update_checking = false
        state.update_check_started_at = 0
        state.update_manual_pending = false
        state.update_ui_dirty = true
        info.update_available = false
        info.latest_version = nil
        info.status = "disabled"
        return "disabled"
    end

    local in_progress = extract_json_bool(trimmed, "check_in_progress") == true
    local has_release = trimmed:find('"release"%s*:%s*{') ~= nil
    local has_check_error = trimmed:find('"check_error"%s*:%s*{') ~= nil

    if in_progress then
        state.update_checking = true
        if (state.update_check_started_at or 0) <= 0 then
            state.update_check_started_at = os.time()
        end
        if not (info.update_available and info.latest_version) then
            info.status = "checking"
        end
        return "in_progress"
    end

    if has_check_error then
        state.update_checking = false
        state.update_check_started_at = 0
        state.update_manual_pending = false
        state.update_ui_dirty = true
        info.last_check_ts = os.time()
        -- T2: 既に「更新あり」を保持している状態での一時失敗は既存表示を上書き消失させない
        if info.update_available and info.latest_version then
            info.status = "update_available"
            log_warn("更新確認で一時エラーが発生しましたが、既存の更新通知を維持します。")
        else
            info.status = "error"
            log_warn("更新確認に失敗しました。時間をおいて再確認してください。")
        end
        return "error"
    end

    if has_release then
        local manual_pending = state.update_manual_pending
        state.update_checking = false
        state.update_check_started_at = 0
        state.update_manual_pending = false
        state.update_ui_dirty = true
        info.last_check_ts = os.time()
        local latest_ver = sanitize_semver(extract_json_string(trimmed, "latest_version"))
        local update_avail = extract_json_bool(trimmed, "update_available") == true
        if update_avail and latest_ver then
            info.latest_version = latest_ver
            info.update_available = true
            info.status = "update_available"
            if manual_pending or info.notified_version ~= latest_ver then
                info.notified_version = latest_ver
                log_info(string.format(
                    "新しいバージョン v%s が利用可能です（現在: %s）。管理画面から更新できます。",
                    latest_ver,
                    info.current_version and ("v" .. info.current_version) or "確認待ち"
                ))
            end
        else
            info.latest_version = latest_ver
            info.update_available = false
            info.status = "up_to_date"
            if manual_pending then
                log_info(string.format(
                    "更新確認が完了しました: 現在バージョン %s は最新です。",
                    info.current_version and ("v" .. info.current_version) or "確認待ち"
                ))
            end
        end
        return "done"
    end

    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    if info.status == "checking" then
        info.status = "unknown"
        state.update_ui_dirty = true
    end
    return "unfetched"
end

local function is_self_update_disabled_locally()
    local info = state.update_info
    if info.install_mode == "dev" or info.install_mode == "source" or info.self_update_supported == false then
        return true
    end
    if info.install_mode == nil then
        local local_info = detect_local_install_info(get_base_dir())
        info.install_mode = local_info.install_mode
        info.self_update_supported = local_info.self_update_supported
        if not info.current_version and local_info.current_version then
            info.current_version = local_info.current_version
        end
        return not local_info.self_update_supported
    end
    return false
end

local function fetch_updater_status(port, check_mode, force_refresh)
    local path = "/api/updater/status"
    if check_mode == "async" or check_mode == true then
        path = "/api/updater/status?check=async"
        if force_refresh then
            path = path .. "&refresh=1"
        end
    elseif check_mode == "poll" then
        path = "/api/updater/status?check=poll"
    end
    local ok, code, body, err = http_request("GET", port, path, { Connection = "close" }, nil)
    if not ok then
        return false, "http_error", err
    end
    if code ~= 200 then
        return false, "http_status", string.format("HTTP %s", tostring(code))
    end
    local outcome = apply_updater_status_response(body)
    return true, outcome, nil
end

local function start_update_poll_timer(port, ugen)
    if state.unloaded or port ~= state.active_port then
        stop_update_poll_timer()
        clear_update_checking_state()
        return false
    end
    if ugen ~= state.update_gen then
        return false
    end
    stop_update_poll_timer()
    local attempts = 0
    local poll_cb
    poll_cb = function()
        if state.unloaded or port ~= state.active_port then
            remove_managed_timer(poll_cb)
            if state.update_poll_timer == poll_cb then
                state.update_poll_timer = nil
            end
            clear_update_checking_state()
            return
        end
        if ugen ~= state.update_gen then
            remove_managed_timer(poll_cb)
            if state.update_poll_timer == poll_cb then
                state.update_poll_timer = nil
                clear_update_checking_state()
            end
            return
        end

        attempts = attempts + 1
        local call_ok, ok, outcome = pcall(function()
            return fetch_updater_status(port, "poll", false)
        end)
        if not call_ok or not ok then
            remove_managed_timer(poll_cb)
            if state.update_poll_timer == poll_cb then
                state.update_poll_timer = nil
            end
            handle_update_check_failure()
            return
        end

        if outcome ~= "in_progress" then
            remove_managed_timer(poll_cb)
            if state.update_poll_timer == poll_cb then
                state.update_poll_timer = nil
            end
            return
        end

        if attempts >= UPDATE_POLL_MAX_ATTEMPTS or is_update_check_timed_out() then
            remove_managed_timer(poll_cb)
            if state.update_poll_timer == poll_cb then
                state.update_poll_timer = nil
            end
            handle_update_check_failure()
        end
    end

    state.update_poll_timer = poll_cb
    if not add_managed_timer(poll_cb, UPDATE_POLL_INTERVAL_MS) then
        state.update_poll_timer = nil
        handle_update_check_failure()
        return false
    end
    return true
end

local function request_async_update_check(force_refresh, is_manual)
    if state.unloaded or not is_supported_platform() or state.busy then
        return false
    end
    if is_self_update_disabled_locally() then
        return false
    end

    local port = state.active_port
    local ugen = bump_update_generation()
    state.update_checking = true
    state.update_check_started_at = os.time()
    state.update_manual_pending = is_manual == true
    if not (state.update_info.update_available and state.update_info.latest_version) then
        state.update_info.status = "checking"
    end

    local ok, outcome = fetch_updater_status(port, "async", force_refresh == true)
    if not ok then
        handle_update_check_failure()
        return false
    end
    if outcome == "in_progress" then
        return start_update_poll_timer(port, ugen)
    end
    return true
end

local function on_server_ready_for_update_check()
    if state.unloaded or not is_supported_platform() then
        return
    end
    if is_self_update_disabled_locally() then
        return
    end
    request_async_update_check(false, false)
end

local function start_periodic_update_timer()
    if state.update_periodic_timer then
        remove_managed_timer(state.update_periodic_timer)
        state.update_periodic_timer = nil
    end
    if state.unloaded or not is_supported_platform() then
        return
    end
    local tick_cb
    tick_cb = function()
        if state.unloaded or not is_supported_platform() then
            remove_managed_timer(tick_cb)
            if state.update_periodic_timer == tick_cb then
                state.update_periodic_timer = nil
            end
            return
        end
        enforce_update_check_timeout()
        if state.busy or state.update_checking then
            return
        end
        if is_self_update_disabled_locally() then
            return
        end
        local now = os.time()
        if state.update_info.last_check_ts == 0 or (now - state.update_info.last_check_ts) >= UPDATE_CHECK_INTERVAL_SEC then
            request_async_update_check(false, false)
        end
    end
    state.update_periodic_timer = tick_cb
    add_managed_timer(tick_cb, UPDATE_PERIODIC_TICK_MS)
end

local function format_update_status_text()
    if not is_supported_platform() then
        return "現在バージョン: 非対応 OS（Windows / macOS のみ対応）"
    end
    enforce_update_check_timeout()
    local info = state.update_info
    local mode = info.install_mode
    local ver = info.current_version
    if mode == nil then
        local local_info = detect_local_install_info(get_base_dir())
        mode = local_info.install_mode
        if not ver then
            ver = local_info.current_version
        end
    end
    local ver_str = ver and ("v" .. ver) or "確認待ち"

    if mode == "dev" then
        return string.format("現在バージョン: %s（開発環境 / 自己更新無効）", ver_str)
    end
    if mode == "source" or info.self_update_supported == false then
        return string.format("現在バージョン: %s（配布パッケージ以外 / 自己更新無効）", ver_str)
    end
    if info.update_available and info.latest_version then
        return string.format(
            "現在バージョン: %s → 新しいバージョン v%s があります（管理画面から更新できます）",
            ver_str,
            info.latest_version
        )
    end
    if state.update_checking or info.status == "checking" then
        return string.format("現在バージョン: %s（更新を確認中...）", ver_str)
    end
    if info.status == "up_to_date" then
        return string.format("現在バージョン: %s（最新です）", ver_str)
    end
    if info.status == "error" then
        return string.format("現在バージョン: %s（更新確認に失敗しました。時間をおいて再確認してください）", ver_str)
    end
    return string.format("現在バージョン: %s（更新未確認）", ver_str)
end

local function apply_update_status_property(prop)
    if not (prop and obs) then
        return
    end
    if obs.obs_property_set_description then
        obs.obs_property_set_description(prop, format_update_status_text())
    end
    if obs.obs_property_text_set_info_type then
        local info_type = obs.OBS_TEXT_INFO_NORMAL
        if state.update_info.update_available and state.update_info.latest_version and obs.OBS_TEXT_INFO_WARNING then
            info_type = obs.OBS_TEXT_INFO_WARNING
        end
        if info_type ~= nil then
            pcall(obs.obs_property_text_set_info_type, prop, info_type)
        end
    end
    state.update_ui_dirty = false
end

local function refresh_update_status_on_properties_open()
    if state.unloaded or not is_supported_platform() or state.busy then
        return
    end
    enforce_update_check_timeout()
    local was_checking = state.update_checking or (state.update_info.status == "checking")
    local prev_status = state.update_info.status
    local mode = state.update_checking and "poll" or false
    local ok, outcome = fetch_updater_status(state.active_port, mode, false)
    if not ok then
        if was_checking or state.update_checking or state.update_info.status == "checking" then
            stop_update_poll_timer()
            handle_update_check_failure()
        end
        return
    end
    if outcome ~= "in_progress" then
        stop_update_poll_timer()
    end
    if outcome == "unfetched" and not was_checking and prev_status == "unknown" and state.update_info.last_check_ts == 0 and not is_self_update_disabled_locally() and not state.update_checking then
        request_async_update_check(false, false)
    elseif outcome == "in_progress" then
        if is_update_check_timed_out() then
            stop_update_poll_timer()
            handle_update_check_failure()
        elseif not state.update_poll_timer then
            start_update_poll_timer(state.active_port, state.update_gen)
        end
    end
end

local function check_server_health(port)
    local ok, code, body, err = http_request("GET", port, "/api/config", { Connection = "close" }, nil)
    if not ok then
        return "down", err
    end
    if code == 200 and is_obs_widgets_config_response(body, port) then
        apply_config_update_info(body)
        return "running", nil
    end
    return "conflict", string.format("HTTP %s（OBS_Widgets 以外の応答）", tostring(code))
end

local function fetch_api_token(port)
    local ok, code, body, err = http_request("GET", port, "/api/auth/token", { Connection = "close" }, nil)
    if not ok then
        return nil, "[ERR-11] API トークン取得通信に失敗しました: " .. strip_err_prefix(err)
    end
    if code ~= 200 then
        return nil, string.format("[ERR-11] API トークン取得が拒否されました (HTTP %s)", tostring(code))
    end
    local raw_token = body and body:match('"api_token"%s*:%s*"([^"]*)"')
    local token = sanitize_token(raw_token)
    if not token then
        return nil, "[ERR-11] API トークンが空または不正です（data/twitch_config.json の状態を確認してください）"
    end
    return token, nil
end

local function shutdown_server(port)
    local token, tok_err = fetch_api_token(port)
    if not token then
        return false, tok_err
    end

    local ok, code, _, err = http_request(
        "POST",
        port,
        "/api/server/shutdown",
        {
            ["X-Widget-Token"] = token,
            ["Content-Type"] = "application/json",
            Connection = "close",
        },
        "{}"
    )
    if not ok then
        return false, "[ERR-12] シャットダウン通信に失敗しました: " .. strip_err_prefix(err)
    end
    if code ~= 200 then
        return false, string.format("[ERR-12] 認証付きシャットダウンが失敗しました (HTTP %s)", tostring(code))
    end
    return true, nil
end

local function launch_server_process(port)
    if not is_supported_platform() then
        return false, "この OS は Lua ランチャー非対応です（Windows / macOS のみ対象）。展開フォルダで `python3 server.py` を手動起動してください。"
    end
    local base_dir = get_base_dir()
    local server_py = join_path(base_dir, "server.py")
    local exists = is_windows() and win_file_exists(server_py) or file_exists(server_py)
    if not exists then
        return false, "[ERR-1] server.py が見つかりません: " .. server_py
    end

    local ok, child_pid, err
    if is_windows() then
        ok, child_pid, err = launch_server_windows(base_dir, server_py, port)
    else
        ok, child_pid, err = launch_server_macos(base_dir, server_py, port)
    end
    if not ok then
        return false, err
    end
    state.server_pid = child_pid
    return true, nil
end

local function open_admin_url(port)
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return false
    end
    local url = string.format("http://localhost:%d/Admin/", port)
    local ok, err
    if is_windows() then
        ok, err = open_browser_windows(url)
    else
        ok, err = open_browser_macos(url)
    end
    if not ok then
        log_warn(tostring(err) .. " — ブラウザで直接開いてください: " .. url)
        return false
    end
    log_info("管理画面を開きました: " .. url)
    return true
end

-------------------------------------------------------------------------------
-- 非同期ステートマシン（起動待ち・停止待ち・世代ガード ERR-8, ERR-9, ERR-12, ERR-14）
-------------------------------------------------------------------------------

local function start_server_and_wait(port, gen, on_complete)
    if state.unloaded or gen ~= state.generation then
        return
    end

    local ok, launch_err = launch_server_process(port)
    if not ok then
        log_error(launch_err)
        release_busy(gen)
        if on_complete then
            on_complete(false)
        end
        return
    end

    log_info(string.format("サーバーを起動しています (port=%d)...", port))

    local attempts = 0
    local poll_cb
    poll_cb = function()
        if state.unloaded or gen ~= state.generation then
            remove_managed_timer(poll_cb)
            return
        end

        attempts = attempts + 1
        local status, detail = check_server_health(port)
        if status == "running" then
            remove_managed_timer(poll_cb)
            state.active_port = port
            release_busy(gen)
            log_info(string.format("サーバーが起動しました (http://localhost:%d/Admin/)", port))
            on_server_ready_for_update_check()
            if on_complete then
                on_complete(true)
            end
            return
        elseif status == "conflict" then
            remove_managed_timer(poll_cb)
            release_busy(gen)
            log_error(string.format(
                "[ERR-8] ポート %d は別アプリに使用されています (%s)。スクリプト設定で別ポートに変更し「ポート変更を適用」を押してください。",
                port, tostring(detail)
            ))
            if on_complete then
                on_complete(false)
            end
            return
        end

        if attempts >= STARTUP_POLL_MAX_ATTEMPTS then
            remove_managed_timer(poll_cb)
            release_busy(gen)
            local expected_log = resolve_server_log_path(get_base_dir())
            log_error(string.format(
                "[ERR-9] サーバー起動がタイムアウトしました (port=%d)。ポート競合またはエラーの可能性があります。%s を確認してください。",
                port,
                expected_log
            ))
            if on_complete then
                on_complete(false)
            end
        end
    end

    add_managed_timer(poll_cb, STARTUP_POLL_INTERVAL_MS)
end

local function stop_then_start(old_port, new_port, gen, on_complete)
    if state.unloaded or gen ~= state.generation then
        return
    end

    local cur_status = check_server_health(old_port)
    if cur_status == "down" then
        start_server_and_wait(new_port, gen, on_complete)
        return
    elseif cur_status == "conflict" then
        log_warn(string.format(
            "[ERR-8] 旧ポート %d は OBS_Widgets 以外のプロセスが使用中のため停止をスキップします。",
            old_port
        ))
        if old_port == new_port then
            release_busy(gen)
            if on_complete then
                on_complete(false)
            end
            return
        end
        start_server_and_wait(new_port, gen, on_complete)
        return
    end

    local ok, err = shutdown_server(old_port)
    if not ok then
        log_error(err)
        release_busy(gen)
        if on_complete then
            on_complete(false)
        end
        return
    end

    log_info(string.format("既存サーバー (port=%d) の停止を待機しています...", old_port))

    local attempts = 0
    local wait_cb
    wait_cb = function()
        if state.unloaded or gen ~= state.generation then
            remove_managed_timer(wait_cb)
            return
        end

        attempts = attempts + 1
        local status = check_server_health(old_port)
        if status == "down" then
            remove_managed_timer(wait_cb)
            start_server_and_wait(new_port, gen, on_complete)
            return
        end

        if attempts >= SHUTDOWN_POLL_MAX_ATTEMPTS then
            remove_managed_timer(wait_cb)
            release_busy(gen)
            log_error(string.format(
                "[ERR-12] 既存サーバー (port=%d) の停止確認がタイムアウトしたため、二重起動を防ぐため中断しました。",
                old_port
            ))
            if on_complete then
                on_complete(false)
            end
        end
    end

    add_managed_timer(wait_cb, SHUTDOWN_POLL_INTERVAL_MS)
end

local function ensure_server_started_on_load()
    local port = state.active_port
    local status, detail = check_server_health(port)
    if status == "running" then
        log_info(string.format("既存の OBS_Widgets サーバーを検出しました (port=%d)。起動をスキップして再利用します。", port))
        on_server_ready_for_update_check()
        return
    elseif status == "conflict" then
        log_error(string.format(
            "[ERR-8] ポート %d は別アプリに使用されています (%s)。スクリプト設定で別ポートに変更し「ポート変更を適用」を押してください。",
            port, tostring(detail)
        ))
        return
    end

    state.busy = true
    state.busy_reason = "initial_start"
    local gen = bump_generation()
    start_server_and_wait(port, gen, nil)
end

-------------------------------------------------------------------------------
-- UI ボタンコールバック
-------------------------------------------------------------------------------

local function on_open_admin_clicked(_props, _prop)
    if state.unloaded then
        return false
    end
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return false
    end
    if state.busy then
        log_info("[ERR-14] サーバー操作が進行中のため、完了後に管理画面を開いてください。")
        return false
    end
    local now = os.time()
    if now - state.last_open_admin_ts < OPEN_ADMIN_DEBOUNCE_SEC then
        log_info("[ERR-14] 管理画面を開く操作の連打をスキップしました。")
        return false
    end
    state.last_open_admin_ts = now

    local port = state.active_port
    local status, detail = check_server_health(port)
    if status == "conflict" then
        log_error(string.format(
            "[ERR-8] ポート %d は別アプリに使用されています (%s)。スクリプト設定で別ポートに変更し「ポート変更を適用」を押してください。",
            port, tostring(detail)
        ))
        return false
    elseif status ~= "running" then
        log_warn(string.format(
            "[ERR-10] サーバー (port=%d) が応答していません。「サーバーを再起動」で起動してから管理画面を開いてください。",
            port
        ))
        return false
    end

    open_admin_url(port)
    return false
end

local function on_check_update_clicked(props, _prop)
    if state.unloaded then
        return false
    end
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return false
    end
    if state.busy then
        log_info("[ERR-14] サーバー操作が進行中のため、完了後に更新を確認してください。")
        return false
    end
    local now = os.time()
    if now - state.last_check_update_ts < CHECK_UPDATE_DEBOUNCE_SEC then
        log_info("[ERR-14] 更新確認操作の連打をスキップしました。")
        return false
    end
    state.last_check_update_ts = now

    if is_self_update_disabled_locally() then
        log_info("開発環境または配布パッケージ以外の環境のため、自己更新チェックは無効です。")
        if props and obs and obs.obs_properties_get then
            apply_update_status_property(obs.obs_properties_get(props, "update_status"))
        end
        return true
    end

    enforce_update_check_timeout()

    if state.update_checking then
        local ok, outcome = fetch_updater_status(state.active_port, "poll", false)
        if not ok then
            stop_update_poll_timer()
            handle_update_check_failure()
        elseif outcome ~= "in_progress" then
            stop_update_poll_timer()
        elseif is_update_check_timed_out() then
            stop_update_poll_timer()
            handle_update_check_failure()
        elseif not state.update_poll_timer then
            start_update_poll_timer(state.active_port, state.update_gen)
        end
    elseif state.update_ui_dirty then
        -- バックグラウンド完了済みの最新状態を即座に画面へ反映する（不要な再チェックで「更新を確認中...」へ戻さない）
    else
        request_async_update_check(true, true)
    end

    if props and obs and obs.obs_properties_get then
        apply_update_status_property(obs.obs_properties_get(props, "update_status"))
    end
    return true
end

local function on_restart_clicked(_props, _prop)
    if state.unloaded then
        return false
    end
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return false
    end
    if state.busy then
        log_info("[ERR-14] 別のサーバー操作が進行中のため再起動をスキップしました (" .. state.busy_reason .. ")。")
        return false
    end

    state.busy = true
    state.busy_reason = "restart"
    local gen = bump_generation()
    clear_all_timers()
    reset_update_info()
    start_periodic_update_timer()
    log_info(string.format("サーバーを再起動します (port=%d)...", state.active_port))
    stop_then_start(state.active_port, state.active_port, gen, nil)
    return false
end

local function on_apply_port_clicked(_props, _prop)
    if state.unloaded then
        return false
    end
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return false
    end
    if state.busy then
        log_info("[ERR-14] 別のサーバー操作が進行中のためポート変更をスキップしました (" .. state.busy_reason .. ")。")
        return false
    end

    local new_port, port_err = validate_port(state.configured_port)
    if not new_port then
        log_error("[ERR-7] " .. tostring(port_err))
        return false
    end

    if new_port == state.active_port then
        local status, detail = check_server_health(new_port)
        if status == "running" then
            log_info(string.format("ポート %d はすでに適用済みで稼働中です。", new_port))
            return false
        elseif status == "conflict" then
            log_error(string.format(
                "[ERR-8] ポート %d は別アプリに使用されています (%s)。スクリプト設定で別ポートに変更し「ポート変更を適用」を押してください。",
                new_port, tostring(detail)
            ))
            return false
        end
        state.busy = true
        state.busy_reason = "start_same_port"
        local gen = bump_generation()
        clear_all_timers()
        reset_update_info()
        start_periodic_update_timer()
        start_server_and_wait(new_port, gen, nil)
        return false
    end

    -- 変更先ポートの事前確認 (ERR-8)
    local target_status, target_detail = check_server_health(new_port)
    if target_status == "conflict" then
        log_error(string.format(
            "[ERR-8] 変更先ポート %d は別アプリに使用されています (%s)。現行ポート %d を維持します。",
            new_port, tostring(target_detail), state.active_port
        ))
        return false
    elseif target_status == "running" then
        log_info(string.format("変更先ポート %d で稼働中の既存 OBS_Widgets サーバーへ切り替えます。", new_port))
        state.active_port = new_port
        reset_update_info()
        check_server_health(new_port)
        on_server_ready_for_update_check()
        log_port_change_guidance(new_port)
        return false
    end

    state.busy = true
    state.busy_reason = "apply_port"
    local gen = bump_generation()
    clear_all_timers()
    reset_update_info()
    start_periodic_update_timer()
    log_info(string.format("ポートを %d -> %d へ変更してサーバーを再起動します...", state.active_port, new_port))
    stop_then_start(state.active_port, new_port, gen, function(started)
        if started then
            log_port_change_guidance(new_port)
        end
    end)
    return false
end

-------------------------------------------------------------------------------
-- OBS フロントエンドイベント（OBS 終了時シャットダウン）
-------------------------------------------------------------------------------

local function on_frontend_event(event)
    if state.unloaded or not is_supported_platform() then
        return
    end
    if event ~= obs.OBS_FRONTEND_EVENT_EXIT then
        return
    end
    if state.shutting_down_on_exit then
        return
    end
    state.shutting_down_on_exit = true
    bump_generation()
    bump_update_generation()
    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    clear_all_timers()

    local port = state.active_port
    local status = check_server_health(port)
    if status ~= "running" then
        return
    end

    local ok, err = shutdown_server(port)
    if ok then
        log_info(string.format("OBS 終了に伴いサーバー (port=%d) へ認証付きシャットダウンを送信しました。", port))
    else
        log_warn(tostring(err) .. "（OBS 終了後、サーバー側 watchdog により自動停止します）")
    end
end

-------------------------------------------------------------------------------
-- OBS スクリプト エントリポイント
-------------------------------------------------------------------------------

function script_description()
    return [[OBS_Widgets ローカルサーバーランチャー

OBS 起動時に OBS_Widgets サーバーを自動で起動し、OBS 終了時に安全に停止します。
スクリプトの再読み込み・無効化 (script_unload) ではサーバーを停止しません。

・ポート変更後は「ポート変更を適用」ボタンを押してください。
・ポートを変更した場合、既存の OBS ブラウザソース URL は自動更新されないため、各ソースのポート番号も新しい値へ変更してください。
・既定ポート (8080) 以外では Twitch / TwitCasting の OAuth リダイレクト URI の再設定が必要です（YouTube OAuth 認可は 8080 固定）。
・公式配布パッケージ環境（Windows / macOS）では現在バージョンと更新の有無を表示します。更新の適用は「管理画面を開く」から行ってください（開発環境・配布パッケージ以外では自己更新無効）。
・Windows: 同梱 Python (<BASE_DIR>\python\pythonw.exe) を窓なしで起動します。
・macOS: python3 を自動探索し（/usr/bin/python3 は CLT 確認付きで後方フォールバック）、ログを data/logs/server.log へ出力します。
・Linux: Lua ランチャー非対応です（展開フォルダで python3 server.py を手動起動してください）。]]
end

function script_defaults(settings)
    obs.obs_data_set_default_int(settings, "port", DEFAULT_PORT)
end

function script_properties()
    refresh_update_status_on_properties_open()
    local props = obs.obs_properties_create()
    local update_prop = obs.obs_properties_add_text(
        props,
        "update_status",
        format_update_status_text(),
        obs.OBS_TEXT_INFO
    )
    apply_update_status_property(update_prop)
    obs.obs_properties_add_int(
        props,
        "port",
        string.format("サーバーポート (%d-%d)", MIN_PORT, MAX_PORT),
        MIN_PORT,
        MAX_PORT,
        1
    )
    obs.obs_properties_add_button(props, "btn_open_admin", "管理画面を開く", on_open_admin_clicked)
    local check_btn = obs.obs_properties_add_button(props, "btn_check_update", "更新を確認", on_check_update_clicked)
    if check_btn and obs.obs_property_set_enabled then
        local enabled = is_supported_platform() and (not is_self_update_disabled_locally())
        pcall(obs.obs_property_set_enabled, check_btn, enabled)
    end
    obs.obs_properties_add_button(props, "btn_restart", "サーバーを再起動", on_restart_clicked)
    obs.obs_properties_add_button(props, "btn_apply_port", "ポート変更を適用", on_apply_port_clicked)
    return props
end

function script_update(settings)
    if not (settings and obs and obs.obs_data_get_int) then
        return
    end
    local raw_port = obs.obs_data_get_int(settings, "port")
    local valid_port, err = validate_port(raw_port)
    if valid_port then
        state.configured_port = valid_port
    else
        log_warn("[ERR-7] " .. tostring(err))
    end
end

function script_load(settings)
    state.unloaded = false
    state.shutting_down_on_exit = false
    state.busy = false
    state.busy_reason = ""
    bump_generation()
    clear_all_timers()
    state.platform = detect_platform()
    state.base_dir = nil
    if not is_supported_platform() then
        log_unsupported_platform_error()
        return
    end
    get_base_dir()
    reset_update_info()

    local raw_port = (settings and obs and obs.obs_data_get_int) and obs.obs_data_get_int(settings, "port") or DEFAULT_PORT
    local valid_port, err = validate_port(raw_port)
    if valid_port then
        state.active_port = valid_port
        state.configured_port = valid_port
    else
        log_warn(string.format("[ERR-7] 保存されたポート設定が不正のため既定値 %d を使用します: %s", DEFAULT_PORT, tostring(err)))
        state.active_port = DEFAULT_PORT
        state.configured_port = DEFAULT_PORT
    end

    if not state.frontend_cb_registered and obs.obs_frontend_add_event_callback then
        obs.obs_frontend_add_event_callback(on_frontend_event)
        state.frontend_cb_registered = true
    end

    ensure_server_started_on_load()
    start_periodic_update_timer()
end

function script_unload()
    -- 要件: script_unload ではサーバーを停止しない。タイマーとコールバックのみ確実に解除する。
    state.unloaded = true
    bump_generation()
    bump_update_generation()
    clear_all_timers()
    state.busy = false
    state.busy_reason = ""
    state.update_checking = false
    state.update_check_started_at = 0
    state.update_manual_pending = false
    state.update_ui_dirty = false

    if state.frontend_cb_registered and obs.obs_frontend_remove_event_callback then
        pcall(obs.obs_frontend_remove_event_callback, on_frontend_event)
        state.frontend_cb_registered = false
    end
end
