"""
サーバー側 OBS WebSocket Hub 基盤 (server/obs_hub.py, Issue #192 Phase 1)

機能:
- OBS WebSocket v5 への単一アップストリーム常時接続とライフサイクル管理
- 単一リーダースレッドによる op=5 (Event) / op=7 (RequestResponse) の安全な振り分け
- 接続世代 epoch / イベント連番 seq による競合・古い応答上書き防止 (T1 / ST-3)
- 正規化スナップショット (接続状態・現在シーン・シーン一覧・配信状態) の一元保持 (T2)
- 内部購読者コールバックおよび SSE ストリーム向け有界キュー付きファンアウト配信
- ホワイトリスト方式のコマンド送信 API (send_obs_hub_command / ALLOWED_HUB_COMMANDS, Phase 2a)
- 初期同期 partial 時の欠損項目軽量リトライ (同一 epoch・最大 2 回、T1/T2 維持)
- 統一エラー分類 (T6) と秘密情報を含まない診断ログ・リングバッファ
- 高頻度 InputVolumeMeters および大容量 GetSourceScreenshot の Hub 汎用バス除外

重要:
- モジュールの import 時にはスレッド起動・ソケット接続を行わない (T7)。
- Phase 2a では authFetch (X-Widget-Token) + ReadableStream により localhost / LAN / iPad Safari で利用可能。
"""

from collections import deque
import copy
import json
import math
import random
import re
import socket
import sys
import threading
import time

from server.config import (
    CONFIG_STATUS_CORRUPT,
    OBS_WS_UPSTREAM_HOST,
    OBS_WS_UPSTREAM_PORT,
    get_twitch_config_status,
    load_twitch_config,
    read_env_local_obs_password,
    validate_obs_ws_port,
)
from server.obs_ws import (
    EVENT_SUBSCRIPTION_ALL_LOW_VOLUME,
    EVENT_SUBSCRIPTION_INPUT_VOLUME_METERS,
    REQUEST_BATCH_EXECUTION_SERIAL_REALTIME,
    VALID_REQUEST_BATCH_EXECUTION_TYPES,
    ObsWebSocketClient,
    ObsWsError,
)

# Hub が購読する低頻度イベントマスク (InputVolumeMeters 等の高頻度イベントを明示除外)
HUB_DEFAULT_EVENT_SUBSCRIPTIONS = (
    EVENT_SUBSCRIPTION_ALL_LOW_VOLUME & ~EVENT_SUBSCRIPTION_INPUT_VOLUME_METERS
)

# Hub 汎用バスへ載せないイベント・リクエスト (設計正本 #190 第 4 節)
EXCLUDED_HUB_EVENTS = frozenset({"InputVolumeMeters"})
EXCLUDED_HUB_REQUESTS = frozenset({"GetSourceScreenshot"})

# Phase 2a / 2c HTTP コマンド API 許可ホワイトリスト（完全一致・最小権限）
ALLOWED_HUB_COMMANDS = frozenset({
    # Phase 2a (9 commands)
    "GetStreamStatus",
    "GetCurrentProgramScene",
    "GetSceneList",
    "GetOutputList",
    "GetStats",
    "SetCurrentProgramScene",
    "StopOutput",
    "StopStream",
    "BroadcastCustomEvent",
    # Phase 2c Private Controller 所要 (14 commands)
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
})

# HTTP バッチ API (POST /api/obs/hub/batch) 制限・許容 executionType
MAX_HUB_BATCH_REQUESTS = 32
ALLOWED_BATCH_EXECUTION_TYPES = VALID_REQUEST_BATCH_EXECUTION_TYPES

# HTTP コマンドタイムアウト設定 (ms)
DEFAULT_COMMAND_TIMEOUT_MS = 4000
MIN_COMMAND_TIMEOUT_MS = 500
MAX_COMMAND_TIMEOUT_MS = 15000

# 初回 partial 同期時の軽量リトライ遅延 (秒, 最大 2 回)
DEFAULT_PARTIAL_RETRY_DELAYS_SEC = (1.0, 2.0)

# SSE 標準配信対象イベント (events クエリ未指定時)
DEFAULT_SSE_EVENTS = frozenset({
    "snapshot",
    "connection_state",
    "scene_changed",
    "scene_list_changed",
    "stream_state_changed",
    "custom_event",
    "resync_required",
})
ALWAYS_SSE_EVENTS = frozenset({"snapshot", "connection_state", "resync_required"})

# 接続状態列挙値 (設計正本 #190 第 2.2 節)
HUB_STATE_STOPPED = "stopped"
HUB_STATE_CONNECTING = "connecting"
HUB_STATE_CONNECTED = "connected"
HUB_STATE_RECONNECTING = "reconnecting"
HUB_STATE_AUTH_FAILED = "auth_failed"
HUB_STATE_CONFIG_CORRUPT = "config_corrupt"

# 同時 SSE クライアント上限・キュー・心拍設定
OBS_HUB_MAX_STREAMS = 24
OBS_HUB_SSE_QUEUE_MAX = 64
OBS_HUB_HEARTBEAT_SEC = 15.0
OBS_HUB_DIAG_MAX_ENTRIES = 50

# 再接続バックオフ既定値
DEFAULT_CONNECT_TIMEOUT_SEC = 4.0
DEFAULT_REQUEST_TIMEOUT_SEC = 4.0
DEFAULT_POLL_INTERVAL_SEC = 0.25
DEFAULT_BACKOFF_BASE_SEC = 1.0
DEFAULT_BACKOFF_MAX_SEC = 10.0
DEFAULT_AUTH_BACKOFF_BASE_SEC = 15.0
DEFAULT_AUTH_BACKOFF_MAX_SEC = 30.0
DEFAULT_CORRUPT_RECHECK_SEC = 2.0

# OBS WebSocket v5 の恒久的拒否コード (server/subtitle_mute_link.py と共通定義, T6)
PERMANENT_OBS_ERROR_CODES = frozenset({
    203,  # MissingRequestType
    204,  # UnknownRequestType
    206,  # UnsupportedRequestBatchExecutionType
    300,  # MissingRequestField
    301,  # MissingRequestData
    400,  # InvalidRequestField
    401,  # InvalidRequestFieldType
    402,  # RequestFieldOutOfRange
    403,  # RequestFieldEmpty
    404,  # TooManyRequestFields
    600,  # ResourceNotFound
    602,  # InvalidResourceType
    604,  # InvalidResourceState
    605,  # InvalidInputKind
    606,  # ResourceNotConfigurable
    607,  # InvalidFilterKind
})

_CLOSE_CODE_RE = re.compile(r"\bcode=(\d+)\b")

_SAFE_ERROR_MESSAGES = {
    "config_corrupt": "設定ファイル (twitch_config.json) が破損しているため OBS 接続を停止しています。",
    "auth_failed": "OBS WebSocket のパスワードが一致しません。設定を確認してください。",
    "not_running": "OBS に接続できませんでした。OBS の起動と WebSocket サーバー有効化を確認してください。",
    "timeout": "OBS との通信がタイムアウトしました。",
    "protocol_error": "OBS WebSocket プロトコルエラーです。OBS Studio 28 以降 (WebSocket v5) を確認してください。",
    "hub_disconnected": "OBS Hub が OBS に未接続のためリクエストを実行できません。",
    "obs_transient": "OBS が一時的にリクエストを処理できませんでした。再試行してください。",
    "obs_permanent": "OBS がリクエストを拒否しました（対象未存在または引数不正）。",
    "forbidden_command": "このリクエストは OBS Hub 汎用バスでは許可されていません。",
    "invalid_request": "リクエスト形式が不正です。",
}


class ObsHubCommandError(Exception):
    """Hub コマンド実行時の統一分類エラー（秘密情報を含まない）。"""

    def __init__(self, error_info, *, epoch=None):
        self.error_info = dict(error_info)
        self.category = self.error_info.get("category", "obs_transient")
        self.retryable = bool(self.error_info.get("retryable", True))
        self.obs_code = self.error_info.get("obs_code")
        self.close_code = self.error_info.get("close_code")
        self.epoch = epoch
        super().__init__(self.error_info.get("message", self.category))


def make_hub_error(category, *, retryable=None, obs_code=None, close_code=None, message=None):
    """統一エラー辞書を生成する（常に安全な固定文言のみを使用し秘密情報を排除する）。"""
    default_retryable = category in ("not_running", "timeout", "hub_disconnected", "obs_transient")
    return {
        "category": category,
        "retryable": default_retryable if retryable is None else bool(retryable),
        "obs_code": obs_code if isinstance(obs_code, int) and not isinstance(obs_code, bool) else None,
        "close_code": close_code if isinstance(close_code, int) and not isinstance(close_code, bool) else None,
        "message": message if isinstance(message, str) and message else _SAFE_ERROR_MESSAGES.get(
            category, "OBS 接続エラーが発生しました。"
        ),
    }


def _extract_numeric_code(exc):
    """例外から close_code / obs_code を安全に抽出する。"""
    close_code = getattr(exc, "close_code", None)
    code = getattr(exc, "code", None)
    if close_code is None and isinstance(code, int) and 4000 <= code <= 4999:
        close_code = code
    if code is None and close_code is None:
        m = _CLOSE_CODE_RE.search(str(exc or ""))
        if m:
            try:
                parsed = int(m.group(1))
                if 4000 <= parsed <= 4999:
                    close_code = parsed
                else:
                    code = parsed
            except ValueError:
                pass
    return code, close_code


def classify_obs_error(exc=None, *, obs_code=None, close_code=None, is_request=False):
    """OBS 接続・リクエストの例外やコードを集約スキーマへ分類する (設計正本 #190 第 2.3 節 / T6)。

    戻り値には生の例外文字列を含めないため、パスワードや認証情報等の秘密情報が構造的に漏洩しない。
    """
    if isinstance(exc, ObsHubCommandError):
        return dict(exc.error_info)

    parsed_code = obs_code
    parsed_close = close_code
    if exc is not None:
        exc_code, exc_close = _extract_numeric_code(exc)
        if parsed_code is None and exc_code is not None and not (4000 <= exc_code <= 4999):
            parsed_code = exc_code
        if parsed_close is None and exc_close is not None:
            parsed_close = exc_close

    # 1. OBS RequestResponse コードによる分類 (一時 vs 恒久)
    if parsed_code is not None and isinstance(parsed_code, int) and not (4000 <= parsed_code <= 4999):
        if parsed_code in PERMANENT_OBS_ERROR_CODES:
            return make_hub_error("obs_permanent", retryable=False, obs_code=parsed_code)
        return make_hub_error("obs_transient", retryable=True, obs_code=parsed_code)

    msg = str(exc or "") if exc is not None else ""
    msg_lower = msg.lower()
    cause = getattr(exc, "__cause__", None) if exc is not None else None

    # 2. 認証失敗 (close code 4009)
    if (
        parsed_close == 4009
        or "code=4009" in msg_lower
        or "authentication" in msg_lower
        or "認証" in msg
    ):
        return make_hub_error("auth_failed", retryable=False, close_code=parsed_close or 4009)

    # 3. タイムアウト
    if (
        isinstance(exc, (socket.timeout, TimeoutError))
        or isinstance(cause, (socket.timeout, TimeoutError))
        or "タイムアウト" in msg
        or "timed out" in msg_lower
    ):
        return make_hub_error("timeout", retryable=True)

    # 4. プロトコル異常 (4007 / 4008 / ハンドシェイク / Hello / Identify)
    if (
        parsed_close in (4007, 4008)
        or "code=4007" in msg_lower
        or "code=4008" in msg_lower
        or "ハンドシェイク" in msg
        or "hello" in msg_lower
        or "identify" in msg_lower
    ):
        return make_hub_error("protocol_error", retryable=False, close_code=parsed_close)

    # 5. OBS 未起動 / 接続拒否 / ソケット切断
    if (
        isinstance(exc, ConnectionRefusedError)
        or isinstance(cause, ConnectionRefusedError)
        or "connection refused" in msg_lower
        or "接続できません" in msg
    ):
        return make_hub_error("not_running", retryable=True)

    if is_request:
        if "未接続" in msg or "切断" in msg or "閉じられました" in msg or isinstance(exc, OSError) or isinstance(cause, OSError):
            return make_hub_error("hub_disconnected", retryable=True, close_code=parsed_close)
        return make_hub_error("obs_transient", retryable=True, close_code=parsed_close)

    if isinstance(exc, OSError) or isinstance(cause, OSError):
        return make_hub_error("not_running", retryable=True)

    if "閉じられました" in msg or "切断" in msg or "未接続" in msg:
        return make_hub_error("not_running", retryable=True, close_code=parsed_close)

    return make_hub_error("not_running", retryable=True, close_code=parsed_close)


def _extract_scene_names(raw_scenes):
    """OBS の scenes 配列から有効なシーン名リストを抽出する。"""
    names = []
    if isinstance(raw_scenes, list):
        for item in raw_scenes:
            if isinstance(item, dict):
                name = item.get("sceneName")
                if isinstance(name, str) and name:
                    names.append(name)
    return names


def _parse_stream_status_response(data):
    """GetStreamStatus の応答辞書を正規化 stream オブジェクトへ変換する。"""
    if not isinstance(data, dict):
        return None
    active = bool(data.get("outputActive", False))
    reconnecting = bool(data.get("outputReconnecting", False))
    raw_duration = data.get("outputDuration", 0)
    try:
        duration_ms = max(0, int(raw_duration)) if active else 0
    except (TypeError, ValueError):
        duration_ms = 0
    if reconnecting:
        state = "OBS_WEBSOCKET_OUTPUT_RECONNECTING"
    elif active:
        state = "OBS_WEBSOCKET_OUTPUT_STARTED"
    else:
        state = "OBS_WEBSOCKET_OUTPUT_STOPPED"
    return {
        "active": active,
        "state": state,
        "duration_ms": duration_ms,
    }


def _parse_event_filter(raw_events):
    """SSE クエリ ?events=... を (sse_event_names, obs_event_types) へ正規化する。"""
    if not raw_events:
        return None, None
    tokens = []
    if isinstance(raw_events, str):
        parts = raw_events.split(",")
    else:
        parts = []
        for item in raw_events:
            parts.extend(str(item).split(","))
    for part in parts:
        cleaned = part.strip()
        if cleaned:
            tokens.append(cleaned)
    if not tokens:
        return None, None

    sse_names = set(ALWAYS_SSE_EVENTS)
    obs_types = set()
    for tok in tokens:
        if tok in DEFAULT_SSE_EVENTS or tok == "obs_event":
            sse_names.add(tok)
        elif tok not in EXCLUDED_HUB_EVENTS:
            sse_names.add("obs_event")
            obs_types.add(tok)
    return frozenset(sse_names), frozenset(obs_types) if obs_types else None


class HubStreamSubscription:
    """WS / SSE クライアント 1 接続分のトランスポート非依存・有界キュー付き購読ハンドル。"""

    def __init__(
        self,
        hub,
        sub_id,
        *,
        max_queue_size=OBS_HUB_SSE_QUEUE_MAX,
        event_filter=None,
        on_notify=None,
    ):
        self._hub = hub
        self.sub_id = sub_id
        self._max_queue_size = max(4, int(max_queue_size))
        self._sse_filter, self._obs_type_filter = _parse_event_filter(event_filter)
        self._cond = threading.Condition()
        self._queue = deque()
        self._needs_resync = False
        self._closed = False
        self._on_notify = on_notify if callable(on_notify) else None

    def set_on_notify(self, callback):
        with self._cond:
            self._on_notify = callback if callable(callback) else None

    def _fire_notify(self, cb):
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def has_pending(self):
        with self._cond:
            return bool(self._closed or self._needs_resync or self._queue or self._hub.is_stopped())

    def matches(self, event_name, payload):
        if event_name in ALWAYS_SSE_EVENTS:
            return True
        if self._sse_filter is None:
            return event_name in DEFAULT_SSE_EVENTS
        if event_name not in self._sse_filter:
            return False
        if event_name == "obs_event" and self._obs_type_filter is not None:
            ev_type = payload.get("event_type") if isinstance(payload, dict) else None
            return ev_type in self._obs_type_filter
        return True

    def enqueue(self, event_name, payload):
        if not self.matches(event_name, payload):
            return
        cb = None
        with self._cond:
            if self._closed:
                return
            cb = self._on_notify
            if len(self._queue) >= self._max_queue_size:
                # 遅いクライアントは古い非重要差分を間引き、再同期を要求する
                self._queue.clear()
                self._needs_resync = True
                self._cond.notify_all()
            else:
                self._queue.append((event_name, payload))
                self._cond.notify_all()
        self._fire_notify(cb)

    def close(self):
        cb = None
        with self._cond:
            self._closed = True
            self._queue.clear()
            cb = self._on_notify
            self._cond.notify_all()
        self._fire_notify(cb)

    def pop_event(self, timeout=OBS_HUB_HEARTBEAT_SEC):
        """次の (event_name, payload) を返す。タイムアウト時は None、終了時は False を返す。"""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        needs_resync = False
        with self._cond:
            while not self._closed and not self._needs_resync and not self._queue:
                if self._hub.is_stopped():
                    return False
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._cond.wait(timeout=remaining)
                else:
                    self._cond.wait(timeout=1.0)
            if self._closed or self._hub.is_stopped():
                return False
            if self._needs_resync:
                self._needs_resync = False
                needs_resync = True
            else:
                return self._queue.popleft()

        # ロック順序統一: _cond を解放してから get_snapshot() (_state_lock) を取得する
        if needs_resync:
            snap = self._hub.get_snapshot()
            cb = None
            with self._cond:
                if self._closed or self._hub.is_stopped():
                    return False
                self._queue.appendleft(("snapshot", snap))
                cb = self._on_notify
            self._fire_notify(cb)
            return (
                "resync_required",
                {
                    "epoch": snap["epoch"],
                    "seq": snap["seq"],
                    "reason": "queue_overflow",
                    "ts": time.time(),
                },
            )


# 後方互換エイリアス (Issue #197)
HubSseSubscription = HubStreamSubscription


class ObsHub:
    """OBS WebSocket v5 への単一接続・スナップショット・SSE 配信を統合管理する Hub。"""

    def __init__(
        self,
        *,
        config_loader=load_twitch_config,
        config_status_getter=get_twitch_config_status,
        password_fallback_loader=read_env_local_obs_password,
        client_factory=ObsWebSocketClient,
        event_subscriptions=HUB_DEFAULT_EVENT_SUBSCRIPTIONS,
        connect_timeout=DEFAULT_CONNECT_TIMEOUT_SEC,
        request_timeout=DEFAULT_REQUEST_TIMEOUT_SEC,
        poll_interval=DEFAULT_POLL_INTERVAL_SEC,
        backoff_base=DEFAULT_BACKOFF_BASE_SEC,
        backoff_max=DEFAULT_BACKOFF_MAX_SEC,
        auth_backoff_base=DEFAULT_AUTH_BACKOFF_BASE_SEC,
        auth_backoff_max=DEFAULT_AUTH_BACKOFF_MAX_SEC,
        corrupt_recheck_sec=DEFAULT_CORRUPT_RECHECK_SEC,
        backoff_jitter=0.25,
        partial_retry_delays=DEFAULT_PARTIAL_RETRY_DELAYS_SEC,
        max_streams=OBS_HUB_MAX_STREAMS,
        sse_queue_max=OBS_HUB_SSE_QUEUE_MAX,
        diag_max_entries=OBS_HUB_DIAG_MAX_ENTRIES,
        log_stream=None,
    ):
        self._config_loader = config_loader
        self._config_status_getter = config_status_getter
        self._password_fallback_loader = password_fallback_loader
        self._client_factory = client_factory
        # InputVolumeMeters は構造的に購読マスクから除外する
        self._event_subscriptions = int(event_subscriptions) & ~EVENT_SUBSCRIPTION_INPUT_VOLUME_METERS
        self._connect_timeout = float(connect_timeout)
        self._request_timeout = float(request_timeout)
        self._poll_interval = max(0.01, float(poll_interval))
        self._backoff_base = max(0.005, float(backoff_base))
        self._backoff_max = max(self._backoff_base, float(backoff_max))
        self._auth_backoff_base = max(0.005, float(auth_backoff_base))
        self._auth_backoff_max = max(self._auth_backoff_base, float(auth_backoff_max))
        self._corrupt_recheck_sec = max(0.01, float(corrupt_recheck_sec))
        self._backoff_jitter = max(0.0, float(backoff_jitter))
        self._partial_retry_delays = tuple(
            max(0.005, float(d)) for d in (partial_retry_delays or ())
        )
        self._max_streams = max(1, int(max_streams))
        self._sse_queue_max = max(4, int(sse_queue_max))
        self._log_stream = log_stream

        self._lifecycle_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._sub_lock = threading.Lock()

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._worker_thread = None

        # セッション制御
        self._reconnect_gen = 0
        self._active_client = None
        self._active_session_epoch = 0
        self._request_seq = 0
        self._pending_requests = {}  # request_id -> {"event": Event, "response": dict|None, "error": dict|None}

        # Hub 状態・スナップショット
        self._state = HUB_STATE_STOPPED
        self._epoch = 0
        self._seq = 0
        self._sync_status = "none"
        self._obs_host = OBS_WS_UPSTREAM_HOST
        self._obs_port = OBS_WS_UPSTREAM_PORT
        self._obs_version = ""
        self._obs_ws_version = ""
        self._current_program_scene = ""
        self._scenes = []
        self._stream = {
            "active": False,
            "state": "OBS_WEBSOCKET_OUTPUT_STOPPED",
            "duration_ms": 0,
        }
        self._last_error = None
        self._updated_at = time.time()
        self._has_attempted = False
        self._reconnect_attempts = 0

        # 初期同期中の op=5 競合保護 (T1): 同一 epoch でイベント受信済みなら古い応答で上書きしない
        self._scene_event_epoch = -1
        self._scene_list_event_epoch = -1
        self._stream_event_epoch = -1
        self._partial_missing = set()
        self._partial_missing_epoch = -1

        # 診断ログリングバッファ (秘密情報を含めない構造化エントリのみ)
        self._diagnostics = deque(maxlen=max(10, int(diag_max_entries)))

        # 購読者管理 (内部コールバック & SSE / WS ストリーム)
        self._next_sub_id = 0
        self._internal_subscribers = {}  # sub_id -> (callback, event_types_set_or_None)
        self._sse_subscribers = {}       # sub_id -> HubStreamSubscription
        self._sse_rejected_count = 0
        self._ws_subscribers = {}        # sub_id -> HubStreamSubscription
        self._ws_rejected_count = 0

    # -- 公開ライフサイクル API ------------------------------------------------
    def start(self):
        with self._lifecycle_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return False
            self._stop_event.clear()
            self._wake_event.clear()
            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="obs-hub-worker",
                daemon=True,
            )
            self._worker_thread.start()
            return True

    def stop(self, timeout=5.0):
        with self._lifecycle_lock:
            self._stop_event.set()
            self._wake_event.set()
            worker = self._worker_thread
        self._abort_active_session(reason="hub_stopped")
        self._close_all_streams()
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)
        with self._lifecycle_lock:
            if self._worker_thread is worker:
                self._worker_thread = None
        with self._state_lock:
            self._state = HUB_STATE_STOPPED
            self._updated_at = time.time()
        self._record_diag("hub_stopped", state=HUB_STATE_STOPPED)

    def is_running(self):
        with self._lifecycle_lock:
            return (
                self._worker_thread is not None
                and self._worker_thread.is_alive()
                and not self._stop_event.is_set()
            )

    def is_stopped(self):
        return self._stop_event.is_set()

    def request_reconnect(self, *, reason="manual"):
        """現在のバックオフ待機または現行セッションを中断し、新 epoch で即時再接続を促す。"""
        with self._state_lock:
            self._reconnect_gen += 1
            gen = self._reconnect_gen
            self._epoch += 1
            epoch = self._epoch
            self._updated_at = time.time()
        self._record_diag("reconnect_requested", state=self._state, epoch=epoch, reason=str(reason))
        self._abort_active_session(reason="reconnect_requested")
        self._wake_event.set()
        return {"ok": True, "epoch": epoch, "reconnect_gen": gen, "running": self.is_running()}

    def notify_config_changed(self):
        """obs_ws_port / obs_password 保存時などに呼ばれ、バックオフ解除＋即時再接続を起床する。"""
        return self.request_reconnect(reason="config_changed")

    # -- スナップショット・診断ログ --------------------------------------------
    def get_snapshot(self):
        with self._state_lock:
            snap = self._build_snapshot_locked()
            with self._sub_lock:
                snap["sse"] = self._build_sse_metrics_locked()
                snap["ws"] = self._build_ws_metrics_locked()
            return snap

    def _build_sse_metrics_locked(self):
        return {
            "active": len(self._sse_subscribers),
            "limit": self._max_streams,
            "rejected": self._sse_rejected_count,
        }

    def _build_ws_metrics_locked(self):
        return {
            "active": len(self._ws_subscribers),
            "limit": self._max_streams,
            "rejected": self._ws_rejected_count,
        }

    def get_diagnostics(self):
        with self._state_lock:
            return list(self._diagnostics)

    def _build_snapshot_locked(self):
        return {
            "ok": True,
            "hub_ready": self._state == HUB_STATE_CONNECTED,
            "state": self._state,
            "epoch": self._epoch,
            "seq": self._seq,
            "sync_status": self._sync_status,
            "obs": {
                "host": self._obs_host,
                "port": self._obs_port,
                "obs_version": self._obs_version,
                "obs_ws_version": self._obs_ws_version,
                "connected": self._state == HUB_STATE_CONNECTED,
                "reconnect_attempts": self._reconnect_attempts,
            },
            "current_program_scene": self._current_program_scene,
            "scenes": list(self._scenes),
            "stream": dict(self._stream),
            "last_error": copy.deepcopy(self._last_error),
            "updated_at": self._updated_at,
        }

    def _record_diag(
        self,
        event,
        *,
        state=None,
        epoch=None,
        category=None,
        close_code=None,
        obs_code=None,
        backoff_sec=None,
        request_type=None,
        reason=None,
    ):
        """秘密情報を構造的に含まない診断ログエントリを記録し、stderr へ要約出力する。"""
        with self._state_lock:
            entry = {
                "ts": time.time(),
                "event": str(event),
                "state": str(state if state is not None else self._state),
                "epoch": int(epoch if epoch is not None else self._epoch),
            }
            if category is not None:
                entry["category"] = str(category)
            if isinstance(close_code, int) and not isinstance(close_code, bool):
                entry["close_code"] = close_code
            if isinstance(obs_code, int) and not isinstance(obs_code, bool):
                entry["obs_code"] = obs_code
            if backoff_sec is not None:
                entry["backoff_sec"] = round(float(backoff_sec), 3)
            if request_type is not None:
                entry["request_type"] = str(request_type)
            if reason is not None:
                entry["reason"] = str(reason)
            self._diagnostics.append(entry)

        out = self._log_stream if self._log_stream is not None else sys.stderr
        if out is not None:
            parts = [f"[obs-hub] event={entry['event']}", f"state={entry['state']}", f"epoch={entry['epoch']}"]
            for key in ("category", "close_code", "obs_code", "backoff_sec", "request_type", "reason"):
                if key in entry:
                    parts.append(f"{key}={entry[key]}")
            try:
                print(" ".join(parts), file=out, flush=True)
            except Exception:
                pass

    # -- 購読者管理 (内部 & SSE) -----------------------------------------------
    def subscribe(self, callback, event_types=None):
        """内部 Python モジュール向けコールバック購読を登録して sub_id を返す。"""
        if not callable(callback):
            raise TypeError("callback must be callable")
        ev_set = frozenset(event_types) if event_types is not None else None
        with self._sub_lock:
            self._next_sub_id += 1
            sub_id = self._next_sub_id
            self._internal_subscribers[sub_id] = (callback, ev_set)
            return sub_id

    def unsubscribe(self, sub_id):
        with self._sub_lock:
            return self._internal_subscribers.pop(sub_id, None) is not None

    def open_sse_stream(self, *, event_filter=None, on_notify=None):
        """SSE 購読を登録して HubStreamSubscription を返す。上限超過時は None。

        初期スナップショットは登録と原子的に先頭へ積むため、取得直後のイベントを取りこぼさない。
        """
        with self._state_lock:
            with self._sub_lock:
                if (len(self._sse_subscribers) + len(self._ws_subscribers)) >= self._max_streams:
                    self._sse_rejected_count += 1
                    return None
                self._next_sub_id += 1
                sub_id = self._next_sub_id
                sub = HubStreamSubscription(
                    self,
                    sub_id,
                    max_queue_size=self._sse_queue_max,
                    event_filter=event_filter,
                    on_notify=on_notify,
                )
                snap = self._build_snapshot_locked()
                self._sse_subscribers[sub_id] = sub
                snap["sse"] = self._build_sse_metrics_locked()
                snap["ws"] = self._build_ws_metrics_locked()
                sub.enqueue("snapshot", snap)
                return sub

    def close_sse_stream(self, sub):
        if sub is None:
            return
        with self._sub_lock:
            self._sse_subscribers.pop(sub.sub_id, None)
        sub.close()

    def active_sse_stream_count(self):
        with self._sub_lock:
            return len(self._sse_subscribers)

    def open_ws_stream(self, *, event_filter=None, on_notify=None):
        """WebSocket 購読を登録して HubStreamSubscription を返す。上限超過時は None。

        初期スナップショットは登録と原子的に先頭へ積むため、取得直後のイベントを取りこぼさない。
        """
        with self._state_lock:
            with self._sub_lock:
                if (len(self._sse_subscribers) + len(self._ws_subscribers)) >= self._max_streams:
                    self._ws_rejected_count += 1
                    return None
                self._next_sub_id += 1
                sub_id = self._next_sub_id
                sub = HubStreamSubscription(
                    self,
                    sub_id,
                    max_queue_size=self._sse_queue_max,
                    event_filter=event_filter,
                    on_notify=on_notify,
                )
                snap = self._build_snapshot_locked()
                self._ws_subscribers[sub_id] = sub
                snap["sse"] = self._build_sse_metrics_locked()
                snap["ws"] = self._build_ws_metrics_locked()
                sub.enqueue("snapshot", snap)
                return sub

    def close_ws_stream(self, sub):
        if sub is None:
            return
        with self._sub_lock:
            self._ws_subscribers.pop(sub.sub_id, None)
        sub.close()

    def active_ws_stream_count(self):
        with self._sub_lock:
            return len(self._ws_subscribers)

    def _close_all_streams(self):
        with self._sub_lock:
            subs = list(self._sse_subscribers.values()) + list(self._ws_subscribers.values())
            self._sse_subscribers.clear()
            self._ws_subscribers.clear()
        for sub in subs:
            sub.close()

    def _close_all_sse_streams(self):
        self._close_all_streams()

    def _dispatch_event(self, event_name, payload):
        """登録済みの SSE / WS および内部購読者へファンアウト配信する（ロック外で安全実行）。"""
        with self._sub_lock:
            stream_subs = list(self._sse_subscribers.values()) + list(self._ws_subscribers.values())
            internal_subs = list(self._internal_subscribers.values())
        for sub in stream_subs:
            try:
                sub.enqueue(event_name, payload)
            except Exception:
                pass
        for cb, ev_filter in internal_subs:
            if ev_filter is not None and event_name not in ev_filter:
                continue
            try:
                cb(event_name, payload)
            except Exception:
                pass

    def _publish_connection_state_locked(self, *, state, error_info=None, include_snapshot=False):
        """_state_lock 保持下で状態遷移を確定し、ロック解放後に配信するイベントリストを返す。"""
        self._state = state
        self._last_error = copy.deepcopy(error_info) if error_info is not None else None
        self._seq += 1
        now = time.time()
        self._updated_at = now
        events = [
            (
                "connection_state",
                {
                    "state": self._state,
                    "epoch": self._epoch,
                    "seq": self._seq,
                    "error": copy.deepcopy(self._last_error),
                    "ts": now,
                },
            )
        ]
        if include_snapshot:
            events.append(("snapshot", self._build_snapshot_locked()))
        return events

    # -- コマンド実行 (op=6 送信 / リーダースレッドによる op=7 応答待ち) -------
    def _current_epoch(self):
        with self._state_lock:
            return self._epoch

    def send_command(self, request_type, request_data=None, *, timeout=None):
        """HTTP コマンド API 向け: ホワイトリスト検証＋厳密型検証の上で op=6 を実行し (epoch, data) を返す。"""
        epoch_now = self._current_epoch()
        if not isinstance(request_type, str) or not request_type.strip():
            raise ObsHubCommandError(
                make_hub_error("invalid_request", retryable=False),
                epoch=epoch_now,
            )
        req_type = request_type.strip()
        if req_type not in ALLOWED_HUB_COMMANDS:
            self._record_diag(
                "command_rejected",
                epoch=epoch_now,
                category="forbidden_command",
                request_type=req_type,
            )
            raise ObsHubCommandError(
                make_hub_error("forbidden_command", retryable=False),
                epoch=epoch_now,
            )
        if request_data is not None and not isinstance(request_data, dict):
            raise ObsHubCommandError(
                make_hub_error("invalid_request", retryable=False),
                epoch=epoch_now,
            )
        if timeout is None:
            timeout_sec = DEFAULT_COMMAND_TIMEOUT_MS / 1000.0
        elif isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout):
            raise ObsHubCommandError(
                make_hub_error("invalid_request", retryable=False),
                epoch=epoch_now,
            )
        else:
            timeout_sec = max(
                MIN_COMMAND_TIMEOUT_MS / 1000.0,
                min(MAX_COMMAND_TIMEOUT_MS / 1000.0, float(timeout)),
            )

        if self._is_config_corrupt():
            raise ObsHubCommandError(
                make_hub_error("config_corrupt", retryable=False),
                epoch=self._current_epoch(),
            )
        with self._state_lock:
            if self._state == HUB_STATE_CONFIG_CORRUPT:
                raise ObsHubCommandError(
                    make_hub_error("config_corrupt", retryable=False),
                    epoch=self._epoch,
                )
            if self._state != HUB_STATE_CONNECTED:
                raise ObsHubCommandError(
                    make_hub_error("hub_disconnected", retryable=True),
                    epoch=self._epoch,
                )
        with self._pending_lock:
            client = self._active_client
            session_epoch = self._active_session_epoch
        if client is None:
            raise ObsHubCommandError(
                make_hub_error("hub_disconnected", retryable=True),
                epoch=self._current_epoch(),
            )

        try:
            data = self._send_request_on_session(
                client,
                session_epoch,
                req_type,
                request_data=request_data if request_data is not None else {},
                timeout=timeout_sec,
            )
            return session_epoch, data
        except ObsHubCommandError as exc:
            if exc.epoch is None:
                exc.epoch = session_epoch
            raise

    def send_request(self, request_type, request_data=None, *, timeout=None):
        """現在接続中の OBS セッションへ op=6 リクエストを送信し responseData を返す。"""
        if not isinstance(request_type, str) or not request_type.strip():
            raise ObsHubCommandError(
                make_hub_error("obs_permanent", retryable=False),
                epoch=self._current_epoch(),
            )
        req_type = request_type.strip()
        if req_type in EXCLUDED_HUB_REQUESTS:
            self._record_diag(
                "command_rejected",
                category="forbidden_command",
                request_type=req_type,
            )
            raise ObsHubCommandError(
                make_hub_error("forbidden_command", retryable=False),
                epoch=self._current_epoch(),
            )

        if self._is_config_corrupt():
            raise ObsHubCommandError(
                make_hub_error("config_corrupt", retryable=False),
                epoch=self._current_epoch(),
            )
        with self._state_lock:
            if self._state == HUB_STATE_CONFIG_CORRUPT:
                raise ObsHubCommandError(
                    make_hub_error("config_corrupt", retryable=False),
                    epoch=self._epoch,
                )
            if self._state != HUB_STATE_CONNECTED:
                raise ObsHubCommandError(
                    make_hub_error("hub_disconnected", retryable=True),
                    epoch=self._epoch,
                )
        with self._pending_lock:
            client = self._active_client
            session_epoch = self._active_session_epoch
        if client is None:
            raise ObsHubCommandError(
                make_hub_error("hub_disconnected", retryable=True),
                epoch=self._current_epoch(),
            )

        try:
            return self._send_request_on_session(
                client,
                session_epoch,
                req_type,
                request_data=request_data,
                timeout=self._request_timeout if timeout is None else float(timeout),
            )
        except ObsHubCommandError as exc:
            if exc.epoch is None:
                exc.epoch = session_epoch
            raise

    def _send_request_on_session(self, client, session_epoch, request_type, *, request_data=None, timeout=4.0):
        """指定セッション (client, session_epoch) で op=6 を送り単一リーダースレッドからの op=7 を待つ。"""
        if request_type in EXCLUDED_HUB_REQUESTS:
            raise ObsHubCommandError(make_hub_error("forbidden_command", retryable=False))

        waiter = {"event": threading.Event(), "response": None, "error": None, "epoch": session_epoch}
        with self._pending_lock:
            if self._active_client is not client or self._active_session_epoch != session_epoch:
                raise ObsHubCommandError(make_hub_error("hub_disconnected", retryable=True))
            self._request_seq += 1
            request_id = f"hub-{session_epoch}-{self._request_seq}"
            self._pending_requests[request_id] = waiter

        try:
            try:
                client.send_request_async(request_type, request_data or {}, request_id=request_id)
            except Exception as exc:
                err_info = classify_obs_error(exc, is_request=True)
                self._record_diag(
                    "command_send_failed",
                    epoch=session_epoch,
                    category=err_info["category"],
                    close_code=err_info.get("close_code"),
                    request_type=request_type,
                )
                raise ObsHubCommandError(err_info) from exc

            if not waiter["event"].wait(timeout=max(0.05, float(timeout))):
                err_info = make_hub_error("timeout", retryable=True)
                self._record_diag(
                    "command_timeout",
                    epoch=session_epoch,
                    category="timeout",
                    request_type=request_type,
                )
                raise ObsHubCommandError(err_info)

            if waiter["error"] is not None:
                raise ObsHubCommandError(waiter["error"])

            resp = waiter["response"] or {}
            status = resp.get("requestStatus") or {}
            if not status.get("result"):
                obs_code = status.get("code")
                err_info = classify_obs_error(obs_code=obs_code, is_request=True)
                self._record_diag(
                    "command_failed",
                    epoch=session_epoch,
                    category=err_info["category"],
                    obs_code=err_info.get("obs_code"),
                    request_type=request_type,
                )
                raise ObsHubCommandError(err_info)
            return resp.get("responseData") or {}
        finally:
            with self._pending_lock:
                self._pending_requests.pop(request_id, None)

    def _validate_and_normalize_batch_requests(self, requests, halt_on_failure, execution_type):
        """バッチリクエスト全要素を事前検証し、OBS 送信前に副作用ゼロで拒否する (T3 / T7)。"""
        if not isinstance(requests, list) or len(requests) == 0:
            raise ObsHubCommandError(
                make_hub_error(
                    "invalid_request",
                    retryable=False,
                    message="requests は 1 件以上の配列で指定してください。",
                ),
                epoch=self._current_epoch(),
            )
        if len(requests) > MAX_HUB_BATCH_REQUESTS:
            raise ObsHubCommandError(
                make_hub_error(
                    "invalid_request",
                    retryable=False,
                    message=f"requests は最大 {MAX_HUB_BATCH_REQUESTS} 件までです。",
                ),
                epoch=self._current_epoch(),
            )
        if not isinstance(halt_on_failure, bool):
            raise ObsHubCommandError(
                make_hub_error(
                    "invalid_request",
                    retryable=False,
                    message="halt_on_failure は真偽値で指定してください。",
                ),
                epoch=self._current_epoch(),
            )
        if isinstance(execution_type, bool) or not isinstance(execution_type, int):
            raise ObsHubCommandError(
                make_hub_error(
                    "invalid_request",
                    retryable=False,
                    message="execution_type は整数で指定してください。",
                ),
                epoch=self._current_epoch(),
            )
        if execution_type not in ALLOWED_BATCH_EXECUTION_TYPES:
            raise ObsHubCommandError(
                make_hub_error(
                    "invalid_request",
                    retryable=False,
                    message="サポートされていない execution_type です。",
                ),
                epoch=self._current_epoch(),
            )

        normalized = []
        forbidden_type = None
        invalid_msg = None
        for idx, item in enumerate(requests):
            if not isinstance(item, dict):
                if invalid_msg is None:
                    invalid_msg = f"requests[{idx}] は JSON オブジェクトである必要があります。"
                continue
            raw_type = item.get("request_type")
            if not isinstance(raw_type, str) or not raw_type.strip():
                if invalid_msg is None:
                    invalid_msg = f"requests[{idx}].request_type は空でない文字列で指定してください。"
                continue
            req_type = raw_type.strip()
            if req_type in EXCLUDED_HUB_REQUESTS or req_type not in ALLOWED_HUB_COMMANDS:
                forbidden_type = req_type
                continue
            if "request_data" in item:
                req_data = item["request_data"]
                if not isinstance(req_data, dict):
                    if invalid_msg is None:
                        invalid_msg = f"requests[{idx}].request_data は JSON オブジェクトで指定してください。"
                    continue
            else:
                req_data = {}
            entry = {
                "requestType": req_type,
                "requestData": req_data,
            }
            if "request_id" in item and item["request_id"] is not None:
                raw_id = item["request_id"]
                if not isinstance(raw_id, str) or not raw_id.strip():
                    if invalid_msg is None:
                        invalid_msg = f"requests[{idx}].request_id は空でない文字列で指定してください。"
                    continue
                entry["requestId"] = raw_id.strip()
            else:
                entry["requestId"] = f"batch-{idx}"
            normalized.append(entry)

        # ホワイトリスト外要素が1件でもあれば全体を forbidden_command で拒否（副作用ゼロ）
        if forbidden_type is not None:
            self._record_diag(
                "command_rejected",
                category="forbidden_command",
                request_type=forbidden_type,
            )
            raise ObsHubCommandError(
                make_hub_error("forbidden_command", retryable=False),
                epoch=self._current_epoch(),
            )
        if invalid_msg is not None:
            raise ObsHubCommandError(
                make_hub_error("invalid_request", retryable=False, message=invalid_msg),
                epoch=self._current_epoch(),
            )
        return normalized

    def send_batch(
        self,
        requests,
        *,
        halt_on_failure=False,
        execution_type=REQUEST_BATCH_EXECUTION_SERIAL_REALTIME,
        timeout=None,
    ):
        """HTTP バッチ API 用: 全要素ホワイトリスト検証後に op=8 RequestBatch を送信し (epoch, results) を返す。"""
        normalized = self._validate_and_normalize_batch_requests(
            requests, halt_on_failure, execution_type
        )
        if self._is_config_corrupt():
            raise ObsHubCommandError(
                make_hub_error("config_corrupt", retryable=False),
                epoch=self._current_epoch(),
            )
        with self._state_lock:
            if self._state == HUB_STATE_CONFIG_CORRUPT:
                raise ObsHubCommandError(
                    make_hub_error("config_corrupt", retryable=False),
                    epoch=self._epoch,
                )
            if self._state != HUB_STATE_CONNECTED:
                raise ObsHubCommandError(
                    make_hub_error("hub_disconnected", retryable=True),
                    epoch=self._epoch,
                )
        with self._pending_lock:
            client = self._active_client
            session_epoch = self._active_session_epoch
        if client is None:
            raise ObsHubCommandError(
                make_hub_error("hub_disconnected", retryable=True),
                epoch=self._current_epoch(),
            )

        effective_timeout = self._request_timeout if timeout is None else float(timeout)
        waiter = {"event": threading.Event(), "response": None, "error": None, "epoch": session_epoch}
        with self._pending_lock:
            if self._active_client is not client or self._active_session_epoch != session_epoch:
                raise ObsHubCommandError(
                    make_hub_error("hub_disconnected", retryable=True),
                    epoch=session_epoch,
                )
            self._request_seq += 1
            request_id = f"hub-batch-{session_epoch}-{self._request_seq}"
            self._pending_requests[request_id] = waiter

        try:
            try:
                client.send_request_batch_async(
                    normalized,
                    halt_on_failure=halt_on_failure,
                    execution_type=execution_type,
                    request_id=request_id,
                )
            except Exception as exc:
                err_info = classify_obs_error(exc, is_request=True)
                self._record_diag(
                    "batch_send_failed",
                    epoch=session_epoch,
                    category=err_info["category"],
                    close_code=err_info.get("close_code"),
                )
                raise ObsHubCommandError(err_info, epoch=session_epoch) from exc

            if not waiter["event"].wait(timeout=max(0.05, float(effective_timeout))):
                err_info = make_hub_error("timeout", retryable=True)
                self._record_diag(
                    "batch_timeout",
                    epoch=session_epoch,
                    category="timeout",
                )
                raise ObsHubCommandError(err_info, epoch=session_epoch)

            if waiter["error"] is not None:
                raise ObsHubCommandError(waiter["error"], epoch=session_epoch)

            resp = waiter["response"] or {}
            raw_results = resp.get("results")
            if not isinstance(raw_results, list):
                raw_results = []
            results = []
            for idx, item in enumerate(raw_results):
                if not isinstance(item, dict):
                    item = {}
                fallback_req = normalized[idx] if idx < len(normalized) else {}
                req_type = item.get("requestType") or fallback_req.get("requestType", "")
                res_id = item.get("requestId") or fallback_req.get("requestId")
                status = item.get("requestStatus") or {}
                if status.get("result"):
                    results.append({
                        "ok": True,
                        "request_type": str(req_type),
                        "request_id": res_id,
                        "data": item.get("responseData") if isinstance(item.get("responseData"), dict) else {},
                        "error": None,
                    })
                else:
                    obs_code = status.get("code")
                    err_info = classify_obs_error(obs_code=obs_code, is_request=True)
                    self._record_diag(
                        "command_failed",
                        epoch=session_epoch,
                        category=err_info["category"],
                        obs_code=err_info.get("obs_code"),
                        request_type=str(req_type),
                    )
                    results.append({
                        "ok": False,
                        "request_type": str(req_type),
                        "request_id": res_id,
                        "data": None,
                        "error": err_info,
                    })
            return session_epoch, results
        finally:
            with self._pending_lock:
                self._pending_requests.pop(request_id, None)

    def _fail_all_pending_requests(self, error_info):
        """切断・再接続時にすべての保留中リクエスト待機者を即時起床させる (T5 / ST-3)。"""
        to_notify = []
        with self._pending_lock:
            waiters = list(self._pending_requests.values())
            self._pending_requests.clear()
            for waiter in waiters:
                if waiter["error"] is None and waiter["response"] is None:
                    waiter["error"] = dict(error_info)
                    to_notify.append(waiter)
        for waiter in to_notify:
            waiter["event"].set()

    def _abort_active_session(self, *, reason="abort"):
        """現在の OBS セッションソケットを閉じてリーダースレッドを即時終了させる。"""
        with self._pending_lock:
            client = self._active_client
            self._active_client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        self._fail_all_pending_requests(make_hub_error("hub_disconnected", retryable=True))

    # -- 設定解決 --------------------------------------------------------------
    def _is_config_corrupt(self):
        try:
            st = self._config_status_getter()
            return isinstance(st, dict) and st.get("status") == CONFIG_STATUS_CORRUPT
        except Exception:
            return False

    def _resolve_connection_settings(self):
        cfg = self._config_loader()
        if not isinstance(cfg, dict):
            cfg = {}
        raw_host = cfg.get("obs_ws_host")
        host = raw_host.strip() if isinstance(raw_host, str) and raw_host.strip() else OBS_WS_UPSTREAM_HOST
        raw_port = cfg.get("obs_ws_port", OBS_WS_UPSTREAM_PORT)
        try:
            port = validate_obs_ws_port(raw_port)
        except Exception:
            port = OBS_WS_UPSTREAM_PORT
        password = cfg.get("obs_password", "") or ""
        if not password and callable(self._password_fallback_loader):
            try:
                password = self._password_fallback_loader() or ""
            except Exception:
                password = ""
        return host, port, password

    # -- 初期同期 (T1 / T2) ----------------------------------------------------
    def _fetch_core_sync_item(self, client, session_epoch, key):
        """初期同期/partial リトライ共通: 欠損項目 1 件を再取得し (ok, updated, disconnected) を返す。"""
        if key == "current_program_scene":
            try:
                res = self._send_request_on_session(
                    client, session_epoch, "GetCurrentProgramScene", timeout=self._request_timeout
                )
                scene_name = res.get("currentProgramSceneName")
                updated = False
                if isinstance(scene_name, str) and scene_name:
                    with self._state_lock:
                        # 同一 epoch 中に CurrentProgramSceneChanged が先に届いていれば上書きしない (T1)
                        if self._epoch == session_epoch and self._scene_event_epoch != session_epoch:
                            if self._current_program_scene != scene_name:
                                updated = True
                            self._current_program_scene = scene_name
                return True, updated, False
            except ObsHubCommandError as exc:
                return False, False, exc.category == "hub_disconnected"
        if key == "scenes":
            try:
                res = self._send_request_on_session(
                    client, session_epoch, "GetSceneList", timeout=self._request_timeout
                )
                scenes = _extract_scene_names(res.get("scenes"))
                cur_scene = res.get("currentProgramSceneName")
                updated = False
                with self._state_lock:
                    if self._epoch == session_epoch:
                        # 空配列・未設定時は既存を不必要に潰さず、有効配列のみ反映 (T2)
                        if self._scene_list_event_epoch != session_epoch and isinstance(res.get("scenes"), list):
                            if scenes or not self._scenes:
                                if self._scenes != scenes:
                                    updated = True
                                self._scenes = scenes
                        if (
                            self._scene_event_epoch != session_epoch
                            and isinstance(cur_scene, str)
                            and cur_scene
                            and not self._current_program_scene
                        ):
                            self._current_program_scene = cur_scene
                            updated = True
                return True, updated, False
            except ObsHubCommandError as exc:
                return False, False, exc.category == "hub_disconnected"
        if key == "stream":
            try:
                res = self._send_request_on_session(
                    client, session_epoch, "GetStreamStatus", timeout=self._request_timeout
                )
                parsed_stream = _parse_stream_status_response(res)
                updated = False
                if parsed_stream is not None:
                    with self._state_lock:
                        if self._epoch == session_epoch and self._stream_event_epoch != session_epoch:
                            if self._stream != parsed_stream:
                                updated = True
                            self._stream = parsed_stream
                return True, updated, False
            except ObsHubCommandError as exc:
                return False, False, exc.category == "hub_disconnected"
        return True, False, False

    def _perform_initial_sync(self, client, session_epoch):
        """Identified 直後に現在シーン・シーン一覧・配信状態・バージョンを取得してスナップショットへ反映する。"""
        sync_ok_count = 0
        sync_total_core = 3
        missing = set()

        # Hello の obsWebSocketVersion を先に反映
        hello_ws_ver = ""
        hello_data = getattr(client, "hello_data", None)
        if isinstance(hello_data, dict) and isinstance(hello_data.get("obsWebSocketVersion"), str):
            hello_ws_ver = hello_data["obsWebSocketVersion"]
        if hello_ws_ver:
            with self._state_lock:
                if self._epoch == session_epoch:
                    self._obs_ws_version = hello_ws_ver

        for key in ("current_program_scene", "scenes", "stream"):
            ok, _updated, disconnected = self._fetch_core_sync_item(client, session_epoch, key)
            if disconnected:
                return False, "disconnected"
            if ok:
                sync_ok_count += 1
            else:
                missing.add(key)
            if self._stop_event.is_set():
                return False, "stopped"

        # 4. GetVersion (任意・ベストエフォート)
        try:
            res = self._send_request_on_session(
                client, session_epoch, "GetVersion", timeout=min(self._request_timeout, 2.0)
            )
            obs_ver = res.get("obsVersion")
            ws_ver = res.get("obsWebSocketVersion")
            with self._state_lock:
                if self._epoch == session_epoch:
                    if isinstance(obs_ver, str) and obs_ver:
                        self._obs_version = obs_ver
                    if isinstance(ws_ver, str) and ws_ver:
                        self._obs_ws_version = ws_ver
        except ObsHubCommandError as exc:
            if exc.category == "hub_disconnected":
                return False, "disconnected"

        with self._state_lock:
            if self._epoch == session_epoch:
                self._partial_missing = missing
                self._partial_missing_epoch = session_epoch
        status = "synced" if sync_ok_count == sync_total_core else "partial"
        return True, status

    def _retry_partial_sync(self, client, session_epoch):
        """partial 同期で欠損したコア項目のみ軽量再取得する (同一 epoch・T1/T2 維持)。

        戻り値: (session_alive, recovered_all, updated_any)
        """
        with self._state_lock:
            if self._epoch != session_epoch or self._partial_missing_epoch != session_epoch:
                return True, False, False
            missing = set(self._partial_missing)
            # 待機中にライブ op=5 イベントで補完済みの項目は再取得不要
            if self._scene_event_epoch == session_epoch:
                missing.discard("current_program_scene")
            if self._scene_list_event_epoch == session_epoch:
                missing.discard("scenes")
            if self._stream_event_epoch == session_epoch:
                missing.discard("stream")
        if not missing:
            with self._state_lock:
                if self._epoch == session_epoch:
                    self._partial_missing = set()
                    self._sync_status = "synced"
                    self._seq += 1
                    self._updated_at = time.time()
            return True, True, True

        remaining = set()
        updated_any = False
        for key in ("current_program_scene", "scenes", "stream"):
            if key not in missing:
                continue
            if self._stop_event.is_set():
                return False, False, False
            ok, updated, disconnected = self._fetch_core_sync_item(client, session_epoch, key)
            if disconnected:
                return False, False, False
            if updated:
                updated_any = True
            if not ok:
                remaining.add(key)

        recovered_all = False
        with self._state_lock:
            if self._epoch != session_epoch:
                return False, False, False
            self._partial_missing = remaining
            if not remaining:
                self._sync_status = "synced"
                recovered_all = True
            if recovered_all or updated_any:
                self._seq += 1
                self._updated_at = time.time()
        return True, recovered_all, updated_any

    # -- 単一リーダースレッド (op=5 / op=7 振り分け) ---------------------------
    def _reader_loop(self, client, session_epoch, reader_done_event, reader_result):
        """1 本の OBS WS ソケットから排他的に読み取り、op=5 と op=7 を安全に振り分ける。"""
        disconnect_exc = None
        try:
            while not self._stop_event.is_set():
                with self._pending_lock:
                    if self._active_client is not client or self._active_session_epoch != session_epoch:
                        break
                msg = client.poll_message(timeout=self._poll_interval)
                if msg is None:
                    continue
                if not isinstance(msg, dict):
                    continue
                op = msg.get("op")
                if op in (7, 9):
                    # RequestResponse (op=7) / RequestBatchResponse (op=9) -> 待機中の requestId へ配送
                    data = msg.get("d") or {}
                    req_id = data.get("requestId")
                    if req_id:
                        with self._pending_lock:
                            waiter = self._pending_requests.pop(req_id, None)
                            if waiter is not None and waiter["error"] is None and waiter["response"] is None:
                                waiter["response"] = data
                            else:
                                waiter = None
                        if waiter is not None:
                            waiter["event"].set()
                elif op == 5:
                    # Event -> 除外対象を落とし、状態更新＋配信
                    data = msg.get("d") or {}
                    event_type = data.get("eventType")
                    event_data = data.get("eventData")
                    if not isinstance(event_type, str) or not event_type:
                        continue
                    if event_type in EXCLUDED_HUB_EVENTS:
                        continue
                    self._handle_obs_event(
                        session_epoch,
                        event_type,
                        event_data if isinstance(event_data, dict) else {},
                    )
        except Exception as exc:
            disconnect_exc = exc
        finally:
            reader_result["exception"] = disconnect_exc
            with self._pending_lock:
                if self._active_client is client:
                    self._active_client = None
            try:
                client.close()
            except Exception:
                pass
            self._fail_all_pending_requests(make_hub_error("hub_disconnected", retryable=True))
            reader_done_event.set()

    def _handle_obs_event(self, session_epoch, event_type, event_data):
        """op=5 イベントを正規化スナップショットへ反映し、SSE/内部購読者へ配信する。"""
        to_dispatch = []
        now = time.time()
        with self._state_lock:
            if session_epoch != self._epoch:
                return
            self._seq += 1
            seq = self._seq
            self._updated_at = now

            if event_type == "CurrentProgramSceneChanged":
                scene_name = event_data.get("sceneName")
                if isinstance(scene_name, str) and scene_name:
                    prev_scene = self._current_program_scene
                    self._current_program_scene = scene_name
                    self._scene_event_epoch = session_epoch
                    to_dispatch.append((
                        "scene_changed",
                        {
                            "epoch": session_epoch,
                            "seq": seq,
                            "scene_name": scene_name,
                            "prev_scene_name": prev_scene,
                            "ts": now,
                        },
                    ))
            elif event_type == "SceneListChanged":
                scenes = _extract_scene_names(event_data.get("scenes"))
                self._scenes = scenes
                self._scene_list_event_epoch = session_epoch
                to_dispatch.append((
                    "scene_list_changed",
                    {
                        "epoch": session_epoch,
                        "seq": seq,
                        "scenes": list(scenes),
                        "ts": now,
                    },
                ))
            elif event_type == "StreamStateChanged":
                active = bool(event_data.get("outputActive", False))
                raw_state = event_data.get("outputState")
                if isinstance(raw_state, str) and raw_state:
                    out_state = raw_state
                else:
                    out_state = "OBS_WEBSOCKET_OUTPUT_STARTED" if active else "OBS_WEBSOCKET_OUTPUT_STOPPED"
                self._stream = {
                    "active": active,
                    "state": out_state,
                    "duration_ms": self._stream.get("duration_ms", 0) if active else 0,
                }
                self._stream_event_epoch = session_epoch
                to_dispatch.append((
                    "stream_state_changed",
                    {
                        "epoch": session_epoch,
                        "seq": seq,
                        "active": active,
                        "state": out_state,
                        "ts": now,
                    },
                ))
            elif event_type == "CustomEvent":
                to_dispatch.append((
                    "custom_event",
                    {
                        "epoch": session_epoch,
                        "seq": seq,
                        "event_data": copy.deepcopy(event_data),
                        "ts": now,
                    },
                ))
            else:
                to_dispatch.append((
                    "obs_event",
                    {
                        "epoch": session_epoch,
                        "seq": seq,
                        "event_type": event_type,
                        "event_data": copy.deepcopy(event_data),
                        "ts": now,
                    },
                ))

        for ev_name, payload in to_dispatch:
            self._dispatch_event(ev_name, payload)

    # -- バックオフ計算 --------------------------------------------------------
    def _compute_backoff(self, failure_count, *, category):
        exp = max(0, min(int(failure_count) - 1, 8))
        if category in ("auth_failed", "protocol_error"):
            delay = min(self._auth_backoff_max, self._auth_backoff_base * (2 ** exp))
        else:
            delay = min(self._backoff_max, self._backoff_base * (2 ** exp))
        if self._backoff_jitter > 0:
            delay += random.uniform(0.0, min(self._backoff_jitter, delay * 0.25))
        return delay

    def _wait_interruptible(self, timeout_sec):
        """_stop_event または _wake_event で即時起床できる待機。"""
        if self._stop_event.is_set():
            return
        if self._wake_event.wait(timeout=max(0.005, float(timeout_sec))):
            self._wake_event.clear()

    # -- メインワーカーループ (T4 例外保護 / T5 再接続 / ST-1 / ST-2) ----------
    def _worker_loop(self):
        failure_count = 0
        while not self._stop_event.is_set():
            try:
                self._wake_event.clear()

                # ST-2: 設定ファイル破損時は OBS 接続試行を完全に停止する
                if self._is_config_corrupt():
                    failure_count = 0
                    corrupt_err = make_hub_error("config_corrupt", retryable=False)
                    events = []
                    with self._state_lock:
                        if self._state != HUB_STATE_CONFIG_CORRUPT:
                            self._epoch += 1
                            events = self._publish_connection_state_locked(
                                state=HUB_STATE_CONFIG_CORRUPT,
                                error_info=corrupt_err,
                                include_snapshot=True,
                            )
                            epoch_now = self._epoch
                        else:
                            epoch_now = None
                    if events:
                        self._record_diag(
                            "config_corrupt_detected",
                            state=HUB_STATE_CONFIG_CORRUPT,
                            epoch=epoch_now,
                            category="config_corrupt",
                        )
                        for ev_name, payload in events:
                            self._dispatch_event(ev_name, payload)
                    self._wait_interruptible(self._corrupt_recheck_sec)
                    continue

                host, port, password = self._resolve_connection_settings()

                # ST-3 / T5: 接続 I/O 開始前に epoch を採番し、前セッションの残り物を掃除する
                self._fail_all_pending_requests(make_hub_error("hub_disconnected", retryable=True))
                with self._state_lock:
                    my_reconnect_gen = self._reconnect_gen
                    self._epoch += 1
                    session_epoch = self._epoch
                    self._obs_host = host
                    self._obs_port = port
                    recovering_from_corrupt = self._state == HUB_STATE_CONFIG_CORRUPT
                    next_state = HUB_STATE_RECONNECTING if self._has_attempted else HUB_STATE_CONNECTING
                    self._has_attempted = True
                    events = self._publish_connection_state_locked(
                        state=next_state,
                        error_info=(
                            None
                            if (next_state == HUB_STATE_CONNECTING or recovering_from_corrupt)
                            else self._last_error
                        ),
                    )
                for ev_name, payload in events:
                    self._dispatch_event(ev_name, payload)
                self._record_diag("connecting", state=next_state, epoch=session_epoch)

                client = self._client_factory(
                    host=host,
                    port=port,
                    password=password,
                    timeout=self._connect_timeout,
                    event_subscriptions=self._event_subscriptions,
                )

                try:
                    client.connect()
                except Exception as exc:
                    try:
                        client.close()
                    except Exception:
                        pass
                    if self._stop_event.is_set():
                        break
                    # 接続中に config 変更や手動再接続が来ていれば即リトライ
                    with self._state_lock:
                        if self._reconnect_gen != my_reconnect_gen:
                            failure_count = 0
                            continue
                    failure_count += 1
                    err_info = classify_obs_error(exc, is_request=False)
                    category = err_info["category"]
                    delay = self._compute_backoff(failure_count, category=category)
                    target_state = (
                        HUB_STATE_AUTH_FAILED if category == "auth_failed" else HUB_STATE_RECONNECTING
                    )
                    with self._state_lock:
                        self._reconnect_attempts = failure_count
                        if self._epoch == session_epoch:
                            events = self._publish_connection_state_locked(
                                state=target_state,
                                error_info=err_info,
                                include_snapshot=True,
                            )
                        else:
                            events = []
                    self._record_diag(
                        "connect_failed",
                        state=target_state,
                        epoch=session_epoch,
                        category=category,
                        close_code=err_info.get("close_code"),
                        backoff_sec=delay,
                    )
                    for ev_name, payload in events:
                        self._dispatch_event(ev_name, payload)
                    self._wait_interruptible(delay)
                    continue

                # T5: 接続確立直後に停止要求・世代・再接続要求を確認
                with self._state_lock:
                    stale = (
                        self._stop_event.is_set()
                        or self._reconnect_gen != my_reconnect_gen
                        or self._epoch != session_epoch
                    )
                if stale:
                    try:
                        client.close()
                    except Exception:
                        pass
                    continue

                # 単一リーダースレッドを起動し、op=5/op=7 を振り分け開始
                reader_done = threading.Event()
                reader_result = {"exception": None}
                with self._pending_lock:
                    self._active_client = client
                    self._active_session_epoch = session_epoch
                reader_thread = threading.Thread(
                    target=self._reader_loop,
                    args=(client, session_epoch, reader_done, reader_result),
                    name=f"obs-hub-reader-{session_epoch}",
                    daemon=True,
                )
                reader_thread.start()

                # 初期スナップショット同期
                sync_ok, sync_status = self._perform_initial_sync(client, session_epoch)
                if not sync_ok or reader_done.is_set() or self._stop_event.is_set():
                    self._abort_active_session(reason="initial_sync_aborted")
                    reader_thread.join(timeout=2.0)
                    if self._stop_event.is_set():
                        break
                    with self._state_lock:
                        if self._reconnect_gen != my_reconnect_gen:
                            failure_count = 0
                            continue
                    failure_count += 1
                    disc_exc = reader_result.get("exception")
                    err_info = classify_obs_error(disc_exc, is_request=False)
                    delay = self._compute_backoff(failure_count, category=err_info["category"])
                    target_state = (
                        HUB_STATE_AUTH_FAILED if err_info["category"] == "auth_failed" else HUB_STATE_RECONNECTING
                    )
                    with self._state_lock:
                        self._reconnect_attempts = failure_count
                        events = self._publish_connection_state_locked(
                            state=target_state,
                            error_info=err_info,
                            include_snapshot=True,
                        )
                    self._record_diag(
                        "initial_sync_failed",
                        state=target_state,
                        epoch=session_epoch,
                        category=err_info["category"],
                        close_code=err_info.get("close_code"),
                        backoff_sec=delay,
                    )
                    for ev_name, payload in events:
                        self._dispatch_event(ev_name, payload)
                    self._wait_interruptible(delay)
                    continue

                # 接続・初期同期完了: ST-1 / ST-2 に従いエラー状態を完全クリアして connected へ遷移
                stale_after_sync = False
                events = []
                with self._state_lock:
                    if self._reconnect_gen != my_reconnect_gen or self._epoch != session_epoch:
                        stale_after_sync = True
                    else:
                        self._reconnect_attempts = 0
                        self._sync_status = sync_status
                        events = self._publish_connection_state_locked(
                            state=HUB_STATE_CONNECTED,
                            error_info=None,
                            include_snapshot=True,
                        )
                if stale_after_sync:
                    self._abort_active_session(reason="stale_after_sync")
                    reader_thread.join(timeout=2.0)
                    failure_count = 0
                    continue
                failure_count = 0
                self._record_diag(
                    "connected",
                    state=HUB_STATE_CONNECTED,
                    epoch=session_epoch,
                    reason=sync_status,
                )
                for ev_name, payload in events:
                    self._dispatch_event(ev_name, payload)

                # セッション維持待機: 切断・停止・設定変更/手動再接続・partial 軽量リトライのいずれかを待つ
                partial_retry_idx = 0
                next_partial_retry_at = (
                    time.monotonic() + self._partial_retry_delays[0]
                    if sync_status == "partial" and self._partial_retry_delays
                    else None
                )
                while not self._stop_event.is_set() and not reader_done.is_set():
                    with self._state_lock:
                        if self._reconnect_gen != my_reconnect_gen:
                            break
                    wait_timeout = self._poll_interval
                    if next_partial_retry_at is not None:
                        rem = next_partial_retry_at - time.monotonic()
                        if rem <= 0:
                            if self._is_config_corrupt():
                                break
                            alive, recovered_all, updated_any = self._retry_partial_sync(client, session_epoch)
                            if not alive or self._stop_event.is_set() or reader_done.is_set():
                                break
                            with self._state_lock:
                                if self._reconnect_gen != my_reconnect_gen or self._epoch != session_epoch:
                                    break
                                snap_payload = self._build_snapshot_locked() if (recovered_all or updated_any) else None
                            if snap_payload is not None:
                                self._record_diag(
                                    "partial_sync_recovered" if recovered_all else "partial_sync_retry",
                                    state=HUB_STATE_CONNECTED,
                                    epoch=session_epoch,
                                    reason="synced" if recovered_all else "partial",
                                )
                                self._dispatch_event("snapshot", snap_payload)
                            if recovered_all:
                                next_partial_retry_at = None
                            else:
                                partial_retry_idx += 1
                                if partial_retry_idx < len(self._partial_retry_delays):
                                    next_partial_retry_at = (
                                        time.monotonic() + self._partial_retry_delays[partial_retry_idx]
                                    )
                                else:
                                    next_partial_retry_at = None
                            continue
                        wait_timeout = min(self._poll_interval, max(0.005, rem))
                    if self._wake_event.wait(timeout=wait_timeout):
                        self._wake_event.clear()
                        with self._state_lock:
                            if self._reconnect_gen != my_reconnect_gen:
                                break
                    if self._is_config_corrupt():
                        break

                # セッション終了クリーンアップ
                self._abort_active_session(reason="session_end")
                reader_thread.join(timeout=2.0)

                if self._stop_event.is_set():
                    break

                # 手動再接続 / 設定変更による明示的切替はバックオフなしで即再接続
                with self._state_lock:
                    explicit_reconnect = self._reconnect_gen != my_reconnect_gen
                if explicit_reconnect:
                    failure_count = 0
                    continue

                if self._is_config_corrupt():
                    failure_count = 0
                    continue

                # 予期せぬ切断 (OBS 終了・再起動等) -> epoch 進行＋バックオフ再接続
                failure_count += 1
                disc_exc = reader_result.get("exception")
                err_info = classify_obs_error(disc_exc, is_request=False)
                category = err_info["category"]
                delay = self._compute_backoff(failure_count, category=category)
                target_state = (
                    HUB_STATE_AUTH_FAILED if category == "auth_failed" else HUB_STATE_RECONNECTING
                )
                with self._state_lock:
                    self._reconnect_attempts = failure_count
                    self._epoch += 1
                    disc_epoch = self._epoch
                    events = self._publish_connection_state_locked(
                        state=target_state,
                        error_info=err_info,
                        include_snapshot=True,
                    )
                self._record_diag(
                    "disconnected",
                    state=target_state,
                    epoch=disc_epoch,
                    category=category,
                    close_code=err_info.get("close_code"),
                    backoff_sec=delay,
                )
                for ev_name, payload in events:
                    self._dispatch_event(ev_name, payload)
                self._wait_interruptible(delay)
            except Exception as exc:
                # T4: ワーカーループの予期せぬ例外でもスレッドを死なせずログ＋待機で継続する
                failure_count += 1
                delay = self._compute_backoff(failure_count, category="not_running")
                self._record_diag(
                    "worker_error",
                    category="worker_exception",
                    backoff_sec=delay,
                    reason=type(exc).__name__,
                )
                self._wait_interruptible(delay)


# -- モジュールシングルトン API ------------------------------------------------
_HUB_LOCK = threading.Lock()
_HUB_INSTANCE = None


def get_obs_hub():
    """モジュール共有の ObsHub インスタンスを返す（生成のみでスレッド起動はしない）。"""
    global _HUB_INSTANCE
    with _HUB_LOCK:
        if _HUB_INSTANCE is None:
            _HUB_INSTANCE = ObsHub()
        return _HUB_INSTANCE


def start_obs_hub():
    return get_obs_hub().start()


def stop_obs_hub():
    with _HUB_LOCK:
        hub = _HUB_INSTANCE
    if hub is not None:
        hub.stop()


def get_obs_hub_snapshot():
    return get_obs_hub().get_snapshot()


def send_obs_hub_command(request_type, request_data=None, *, timeout=None):
    return get_obs_hub().send_command(request_type, request_data=request_data, timeout=timeout)


def send_obs_hub_batch(
    requests,
    *,
    halt_on_failure=False,
    execution_type=REQUEST_BATCH_EXECUTION_SERIAL_REALTIME,
    timeout=None,
):
    return get_obs_hub().send_batch(
        requests,
        halt_on_failure=halt_on_failure,
        execution_type=execution_type,
        timeout=timeout,
    )


def send_obs_hub_request(request_type, request_data=None, *, timeout=None):
    """内部サーバーモジュール向け: Hub の単一接続経由で op=6 リクエストを送信し responseData を返す。"""
    return get_obs_hub().send_request(request_type, request_data=request_data, timeout=timeout)


def subscribe_obs_hub(callback, event_types=None):
    """内部サーバーモジュール向け: Hub イベント購読を登録し sub_id を返す。"""
    return get_obs_hub().subscribe(callback, event_types=event_types)


def unsubscribe_obs_hub(sub_id):
    """内部サーバーモジュール向け: subscribe_obs_hub で登録した購読を解除する。"""
    return get_obs_hub().unsubscribe(sub_id)


def request_obs_hub_reconnect(reason="manual"):
    return get_obs_hub().request_reconnect(reason=reason)


def notify_obs_hub_config_changed():
    return get_obs_hub().notify_config_changed()


def open_obs_hub_stream(*, event_filter=None, on_notify=None):
    return get_obs_hub().open_sse_stream(event_filter=event_filter, on_notify=on_notify)


def close_obs_hub_stream(sub):
    get_obs_hub().close_sse_stream(sub)


def open_obs_hub_ws_stream(*, event_filter=None, on_notify=None):
    return get_obs_hub().open_ws_stream(event_filter=event_filter, on_notify=on_notify)


def close_obs_hub_ws_stream(sub):
    get_obs_hub().close_ws_stream(sub)


def is_obs_hub_running():
    with _HUB_LOCK:
        hub = _HUB_INSTANCE
    if hub is None:
        return False
    return hub.is_running()


def is_obs_hub_stopped():
    with _HUB_LOCK:
        hub = _HUB_INSTANCE
    if hub is None:
        return True
    return hub.is_stopped()


class HubObsClientAdapter:
    """ObsWebSocketClient 互換インタフェースを Hub send_obs_hub_request へ委譲する軽量アダプタ。

    ソケットやスレッドを一切持たず、close() / __exit__() は共有 Hub を閉じない no-op とする。
    """

    def __init__(self, *, request_fn=None, timeout=None):
        self._request_fn = request_fn or send_obs_hub_request
        self._timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def close(self):
        return None

    def request(self, request_type, request_data=None):
        data = self._request_fn(request_type, request_data=request_data, timeout=self._timeout)
        return data if isinstance(data, dict) else {}

    def get_input_list(self, input_kind=None):
        req = {"inputKind": input_kind} if input_kind else {}
        return self.request("GetInputList", req).get("inputs", [])

    def get_canvas_list(self):
        return self.request("GetCanvasList").get("canvases", [])

    def get_scene_list(self, canvas_uuid=None):
        req = {"canvasUuid": canvas_uuid} if canvas_uuid else {}
        return self.request("GetSceneList", req).get("scenes", [])

    def get_input_volume(self, input_name):
        return self.request("GetInputVolume", {"inputName": input_name})

    def set_input_volume(self, input_name, volume_db=None, volume_mul=None):
        req = {"inputName": input_name}
        if volume_db is not None:
            req["inputVolumeDb"] = float(volume_db)
        elif volume_mul is not None:
            req["inputVolumeMul"] = float(volume_mul)
        else:
            raise ValueError("volume_db または volume_mul の指定が必要です")
        self.request("SetInputVolume", req)

    def get_input_mute(self, input_name):
        data = self.request("GetInputMute", {"inputName": input_name})
        return bool(data.get("inputMuted", False))

    def set_input_mute(self, input_name, muted):
        self.request("SetInputMute", {
            "inputName": input_name,
            "inputMuted": bool(muted),
        })

    def get_source_filter_list(self, source_name):
        return self.request("GetSourceFilterList", {"sourceName": source_name}).get("filters", [])

    def set_source_filter_enabled(self, source_name, filter_name, enabled):
        self.request("SetSourceFilterEnabled", {
            "sourceName": source_name,
            "filterName": filter_name,
            "filterEnabled": bool(enabled),
        })

    def get_hotkey_list(self):
        return self.request("GetHotkeyList").get("hotkeys", [])

    def trigger_hotkey_by_name(self, hotkey_name, context_name=None):
        req = {"hotkeyName": hotkey_name}
        if context_name:
            req["contextName"] = context_name
        self.request("TriggerHotkeyByName", req)

    def broadcast_custom_event(self, event_data):
        self.request("BroadcastCustomEvent", {"eventData": event_data})
