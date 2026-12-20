"""
マイクミュートと字幕ソース非表示の連動モジュール (server/subtitle_mute_link.py, Issue #39)

機能:
- voice_command_config.json の `subtitle_mute_link` セクションを読み込み、
  対象マイクの OBS ミュート状態に連動して指定した字幕ソースの表示/非表示を切り替える。
- 専用の OBS WebSocket (v5) 接続で `InputMuteStateChanged` を購読し、
  起動時・再接続時は `GetInputMute` で現在状態へ reconcile する。
- ミュート時は全シーン直下のアイテムのうち「現在表示中」の対象ソースだけを
  `subtitle_mute_link_state.json` へアトミック記録してから非表示にする。
- ミュート解除時は記録したアイテムのみをソース名照合のうえで再表示し、
  手動で非表示にしているソースや対象外ソースには触れない。
- 一時的なエラー（OBS の NotReady や切断等）では記録を保持して後の reconcile で再試行し、
  恒久的な拒否（対象不存在等）やソース名不一致時は記録を破棄する。
"""

import json
import os
import re
import sys
import threading
import time

from server.config import (
    BASE_DIR,
    DATA_DIR,
    OBS_WS_UPSTREAM_HOST,
    OBS_WS_UPSTREAM_PORT,
    load_twitch_config,
    migrate_legacy_file,
    read_env_local_obs_password,
)
from server.obs_hub import (
    HUB_STATE_CONNECTED,
    HubObsClientAdapter,
    ObsHubCommandError,
    classify_obs_error,
    get_obs_hub_snapshot,
    send_obs_hub_request,
    subscribe_obs_hub,
    unsubscribe_obs_hub,
)
from server.obs_ws import (
    EVENT_SUBSCRIPTION_INPUTS,
    ObsWebSocketClient,
    ObsWsError,
)
from server.voice_command import load_voice_command_config

STATE_FILE = os.path.join(DATA_DIR, "subtitle_mute_link_state.json")
_DEFAULT_STATE_FILE = STATE_FILE
_LEGACY_STATE_FILE = os.path.join(BASE_DIR, "subtitle_mute_link_state.json")


def _resolve_state_path(state_path=None):
    target = state_path or STATE_FILE
    if target == _DEFAULT_STATE_FILE:
        migrate_legacy_file(_LEGACY_STATE_FILE, target)
    return target

DEFAULT_RECONNECT_INTERVAL_SEC = 2.0
DEFAULT_POLL_SLICE_SEC = 0.5
DEFAULT_RETRY_RECONCILE_SEC = 2.0
MAX_RECONCILE_VERIFY_PASSES = 5

# OBS WebSocket v5 の恒久的な拒否コード（再試行しても解決しない対象不存在・不正リクエスト等）。
# ここに含まれないコード（例: 207 NotReady、205 GenericError、700系）および
# コード無し（切断・タイムアウト等の通信異常）は一時エラー扱いとし、復帰記録を保持する。
_PERMANENT_OBS_ERROR_CODES = frozenset({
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

_OBS_CODE_RE = re.compile(r"\bcode=(\d+)\b")


def parse_bool_flag(value):
    """enabled を安全に解釈する。真偽値が基本、文字列は 'true'/'false' のみ受理し他は無効扱い。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm == "true":
            return True
        if norm == "false":
            return False
    return False


def extract_link_config(voice_cmd_cfg):
    """voice_command_config 辞書から subtitle_mute_link の正規化済み設定を取り出す。"""
    if not isinstance(voice_cmd_cfg, dict):
        return {"enabled": False, "input_name": "", "source_names": []}
    raw = voice_cmd_cfg.get("subtitle_mute_link")
    if not isinstance(raw, dict):
        return {"enabled": False, "input_name": "", "source_names": []}

    enabled = parse_bool_flag(raw.get("enabled", False))
    raw_input = raw.get("input_name")
    input_name = raw_input.strip() if isinstance(raw_input, str) else ""

    source_names = []
    seen = set()
    raw_sources = raw.get("source_names")
    if isinstance(raw_sources, list):
        for item in raw_sources:
            if isinstance(item, str):
                name = item.strip()
                if name and name not in seen:
                    seen.add(name)
                    source_names.append(name)

    return {
        "enabled": enabled,
        "input_name": input_name,
        "source_names": source_names,
    }


def is_link_config_active(link_cfg):
    """連動監視を起動すべき有効な設定かどうかを返す。"""
    return bool(
        isinstance(link_cfg, dict)
        and link_cfg.get("enabled") is True
        and link_cfg.get("input_name")
        and link_cfg.get("source_names")
    )


def extract_obs_error_code(exc):
    """例外から OBS WebSocket の RequestStatus code を取り出す。取得できなければ None。"""
    if isinstance(exc, ObsHubCommandError):
        return exc.obs_code
    code = getattr(exc, "code", None)
    if isinstance(code, int) and not isinstance(code, bool):
        return code
    match = _OBS_CODE_RE.search(str(exc))
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return None
    return None


def is_permanent_obs_error(exc):
    """対象不存在など再試行しても解決しない恒久的な拒否かどうかを判定する。"""
    if isinstance(exc, ObsHubCommandError):
        return exc.category == "obs_permanent"
    if not isinstance(exc, ObsWsError):
        return False
    return classify_obs_error(exc, is_request=True)["category"] == "obs_permanent"


def is_transport_error(exc):
    """ソケット切断・タイムアウトなど WebSocket 接続自体の異常かどうかを判定する。"""
    if isinstance(exc, ObsHubCommandError):
        return exc.category in ("hub_disconnected", "timeout", "not_running")
    if isinstance(exc, OSError):
        return True
    if isinstance(exc, ObsWsError):
        return extract_obs_error_code(exc) is None
    return False


def load_hidden_state(state_path=None):
    """状態ファイルから連動で非表示にしたアイテム一覧を読み込む。

    各要素のキーは (canvas_uuid, scene_name, scene_item_id) で一意化される。
    canvas_uuid のない旧記録は None（メインキャンバス扱い）として読み込まれる。
    """
    target = _resolve_state_path(state_path)
    if not os.path.exists(target):
        return []
    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        print(
            f"[subtitle_mute_link] 状態ファイルの読み込みに失敗しました ({exc})",
            file=sys.stderr,
        )
        return []
    if not isinstance(data, dict):
        return []
    raw_items = data.get("hidden_items")
    if not isinstance(raw_items, list):
        return []

    items = []
    seen = set()
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        scene = entry.get("scene_name")
        item_id = entry.get("scene_item_id")
        source = entry.get("source_name")
        raw_canvas = entry.get("canvas_uuid")
        canvas_uuid = str(raw_canvas).strip() if isinstance(raw_canvas, str) and raw_canvas.strip() else None
        if (
            not isinstance(scene, str)
            or not scene
            or not isinstance(item_id, int)
            or isinstance(item_id, bool)
            or not isinstance(source, str)
            or not source
        ):
            continue
        key = (canvas_uuid, scene, item_id)
        if key in seen:
            continue
        seen.add(key)
        item_data = {
            "scene_name": scene,
            "scene_item_id": item_id,
            "source_name": source,
        }
        if canvas_uuid:
            item_data["canvas_uuid"] = canvas_uuid
        items.append(item_data)
    return items


def save_hidden_state(hidden_items, state_path=None):
    """状態ファイルをアトミック書き込みで保存する。"""
    target = _resolve_state_path(state_path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "version": 1,
        "hidden_items": list(hidden_items),
    }
    tmp_path = f"{target}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _default_obs_client_factory():
    """twitch_config.json / shared/env-config.local.js から接続先を解決し専用クライアントを返す。"""
    t_cfg = load_twitch_config()
    host = str(t_cfg.get("obs_ws_host") or "").strip() or OBS_WS_UPSTREAM_HOST
    port_raw = t_cfg.get("obs_ws_port")
    if isinstance(port_raw, int) and not isinstance(port_raw, bool) and 1 <= port_raw <= 65535:
        port = port_raw
    else:
        port = OBS_WS_UPSTREAM_PORT
    obs_pw = str(t_cfg.get("obs_password") or "") or read_env_local_obs_password()
    return ObsWebSocketClient(
        host=host,
        port=port,
        password=obs_pw,
        timeout=4.0,
        event_subscriptions=EVENT_SUBSCRIPTION_INPUTS,
    )


def _enumerate_canvases_safe(client):
    """GetCanvasList を試み、(canvases_list, had_transient) を返す。

    GetCanvasList が非対応（古い obs-websocket 等）の場合は恒久的能力不足として
    メインキャンバスのみ ([None]) に安全にフォールバックし、リトライループにしない。
    """
    try:
        if hasattr(client, "get_canvas_list"):
            raw = client.get_canvas_list()
        else:
            resp = client.request("GetCanvasList")
            raw = resp.get("canvases", []) if isinstance(resp, dict) else []

        canvases = []
        if isinstance(raw, list):
            for c in raw:
                if isinstance(c, dict) and c.get("canvasUuid"):
                    canvases.append(str(c["canvasUuid"]).strip())
                elif isinstance(c, str) and c.strip():
                    canvases.append(c.strip())
        if canvases:
            return canvases, False
        # 空リストの場合はメインキャンバス（None）扱い
        return [None], False
    except (ObsWsError, ObsHubCommandError) as exc:
        if is_transport_error(exc):
            raise
        code = extract_obs_error_code(exc)
        # 204: UnknownRequestType, 600: ResourceNotFound, 400系等は未対応の恒久エラー
        if is_permanent_obs_error(exc) or code in (203, 204, 600):
            print(
                f"[subtitle_mute_link] GetCanvasList 未対応 (メインキャンバスのみで動作します): {exc}",
                file=sys.stderr,
            )
            return [None], False
        print(
            f"[subtitle_mute_link] GetCanvasList で一時エラーが発生しました: {exc}",
            file=sys.stderr,
        )
        return None, True
    except Exception as exc:
        print(
            f"[subtitle_mute_link] GetCanvasList 呼び出し失敗 (メインキャンバスのみでフォールバック): {exc}",
            file=sys.stderr,
        )
        return [None], False


def _hide_visible_targets(client, source_names, state_path, stop_event=None):
    """全キャンバス・全シーン直下の表示中対象ソースを状態ファイルへ記録してから非表示にする。

    戻り値: had_transient_error (bool)
    """
    recorded = load_hidden_state(state_path)
    target_set = set(source_names)
    if not target_set:
        return False

    canvases, canvas_transient = _enumerate_canvases_safe(client)
    if canvas_transient or canvases is None:
        return True

    to_hide = []
    seen_to_hide = set()
    had_transient = False

    for canvas_uuid in canvases:
        if stop_event is not None and stop_event.is_set():
            return had_transient

        try:
            scenes = client.get_scene_list(canvas_uuid=canvas_uuid) if canvas_uuid else client.get_scene_list()
        except TypeError:
            # client.get_scene_list が引数を受けない場合の安全策
            try:
                scenes_req = {"canvasUuid": canvas_uuid} if canvas_uuid else {}
                resp = client.request("GetSceneList", scenes_req)
                scenes = resp.get("scenes", []) if isinstance(resp, dict) else []
            except (ObsWsError, ObsHubCommandError) as exc:
                if is_transport_error(exc):
                    raise
                if is_permanent_obs_error(exc):
                    print(
                        f"[subtitle_mute_link] シーン一覧の取得に失敗しました (canvas={canvas_uuid}): {exc}",
                        file=sys.stderr,
                    )
                    continue
                print(
                    f"[subtitle_mute_link] シーン一覧の取得で一時エラーが発生しました (canvas={canvas_uuid}): {exc}",
                    file=sys.stderr,
                )
                had_transient = True
                continue
        except (ObsWsError, ObsHubCommandError) as exc:
            if is_transport_error(exc):
                raise
            if is_permanent_obs_error(exc):
                print(
                    f"[subtitle_mute_link] シーン一覧の取得に失敗しました (canvas={canvas_uuid}): {exc}",
                    file=sys.stderr,
                )
                continue
            print(
                f"[subtitle_mute_link] シーン一覧の取得で一時エラーが発生しました (canvas={canvas_uuid}): {exc}",
                file=sys.stderr,
            )
            had_transient = True
            continue

        for scene in scenes or []:
            if stop_event is not None and stop_event.is_set():
                return had_transient
            if not isinstance(scene, dict):
                continue
            scene_name = scene.get("sceneName")
            if not isinstance(scene_name, str) or not scene_name:
                continue

            try:
                item_req = {"sceneName": scene_name}
                if canvas_uuid:
                    item_req["canvasUuid"] = canvas_uuid
                resp = client.request("GetSceneItemList", item_req)
                scene_items = resp.get("sceneItems", []) if isinstance(resp, dict) else []
            except (ObsWsError, ObsHubCommandError) as exc:
                if is_transport_error(exc):
                    raise
                if is_permanent_obs_error(exc):
                    continue
                print(
                    f"[subtitle_mute_link] シーンアイテム取得で一時エラー ({scene_name}, canvas={canvas_uuid}): {exc}",
                    file=sys.stderr,
                )
                had_transient = True
                continue

            for item in scene_items:
                if not isinstance(item, dict):
                    continue
                src = item.get("sourceName")
                item_id = item.get("sceneItemId")
                enabled = item.get("sceneItemEnabled")
                if (
                    src in target_set
                    and enabled is True
                    and isinstance(item_id, int)
                    and not isinstance(item_id, bool)
                ):
                    key = (canvas_uuid, scene_name, item_id)
                    if key not in seen_to_hide:
                        seen_to_hide.add(key)
                        entry = {
                            "scene_name": scene_name,
                            "scene_item_id": item_id,
                            "source_name": src,
                        }
                        if canvas_uuid:
                            entry["canvas_uuid"] = canvas_uuid
                        to_hide.append(entry)

    if not to_hide:
        return had_transient

    # 非表示操作の前に必ず状態ファイルへ記録する（既存記録は維持してマージ）
    def _entry_key(e):
        return (e.get("canvas_uuid"), e["scene_name"], e["scene_item_id"])

    merged_by_key = {}
    ordered_keys = []
    for entry in recorded:
        k = _entry_key(entry)
        if k not in merged_by_key:
            ordered_keys.append(k)
        merged_by_key[k] = entry
    for entry in to_hide:
        k = _entry_key(entry)
        if k not in merged_by_key:
            ordered_keys.append(k)
        merged_by_key[k] = entry

    merged = [merged_by_key[k] for k in ordered_keys]
    save_hidden_state(merged, state_path)

    permanently_removed = set()
    for entry in to_hide:
        if stop_event is not None and stop_event.is_set():
            break
        req_payload = {
            "sceneName": entry["scene_name"],
            "sceneItemId": entry["scene_item_id"],
            "sceneItemEnabled": False,
        }
        if entry.get("canvas_uuid"):
            req_payload["canvasUuid"] = entry["canvas_uuid"]
        try:
            client.request("SetSceneItemEnabled", req_payload)
        except (ObsWsError, ObsHubCommandError) as exc:
            if is_transport_error(exc):
                raise
            if is_permanent_obs_error(exc):
                print(
                    f"[subtitle_mute_link] 非表示対象が存在しないため記録から除外します "
                    f"({entry['scene_name']}#{entry['scene_item_id']} canvas={entry.get('canvas_uuid')}): {exc}",
                    file=sys.stderr,
                )
                permanently_removed.add(_entry_key(entry))
            else:
                print(
                    f"[subtitle_mute_link] 非表示化で一時エラーが発生しました "
                    f"({entry['scene_name']}#{entry['scene_item_id']} canvas={entry.get('canvas_uuid')}): {exc}",
                    file=sys.stderr,
                )
                had_transient = True

    if permanently_removed:
        updated = [
            entry
            for entry in merged
            if _entry_key(entry) not in permanently_removed
        ]
        save_hidden_state(updated, state_path)

    return had_transient


def _restore_hidden_items(client, state_path, stop_event=None):
    """記録済みのアイテムのみをソース名確認のうえで再表示し、成功分を状態ファイルから消す。

    キャンバスごとの確認・復帰に対応し、canvas_uuid のない旧記録はメインキャンバス（canvasUuid なし）で復帰する。
    一時的なエラー時は記録を保持して後の reconcile で再試行できるようにする。
    戻り値: had_transient_error (bool)
    """
    recorded = load_hidden_state(state_path)
    if not recorded:
        return False

    scene_items_cache = {}
    remaining = []
    changed = False
    had_transient = False

    for idx, entry in enumerate(recorded):
        if stop_event is not None and stop_event.is_set():
            remaining.extend(recorded[idx:])
            break

        scene_name = entry["scene_name"]
        item_id = entry["scene_item_id"]
        expected_source = entry["source_name"]
        canvas_uuid = entry.get("canvas_uuid")
        cache_key = (canvas_uuid, scene_name)

        if cache_key not in scene_items_cache:
            try:
                item_req = {"sceneName": scene_name}
                if canvas_uuid:
                    item_req["canvasUuid"] = canvas_uuid
                resp = client.request("GetSceneItemList", item_req)
                items = resp.get("sceneItems", []) if isinstance(resp, dict) else []
                scene_items_cache[cache_key] = ("ok", items)
            except (ObsWsError, ObsHubCommandError) as exc:
                if is_transport_error(exc):
                    remaining.extend(recorded[idx:])
                    if changed:
                        save_hidden_state(remaining, state_path)
                    raise
                if is_permanent_obs_error(exc):
                    print(
                        f"[subtitle_mute_link] 復帰先シーンが存在しないため記録を破棄します "
                        f"({scene_name} canvas={canvas_uuid}): {exc}",
                        file=sys.stderr,
                    )
                    scene_items_cache[cache_key] = ("permanent", None)
                else:
                    print(
                        f"[subtitle_mute_link] 復帰前確認で一時エラーが発生したため記録を保持します "
                        f"({scene_name} canvas={canvas_uuid}): {exc}",
                        file=sys.stderr,
                    )
                    scene_items_cache[cache_key] = ("transient", None)

        status, cached_items = scene_items_cache[cache_key]
        if status == "permanent":
            changed = True
            continue
        if status == "transient":
            remaining.append(entry)
            had_transient = True
            continue

        matched_item = None
        for item in cached_items:
            if isinstance(item, dict) and item.get("sceneItemId") == item_id:
                matched_item = item
                break

        if matched_item is None or matched_item.get("sourceName") != expected_source:
            # 対象アイテム不存在またはソース名不一致: 記録を捨てて触らない
            changed = True
            continue

        try:
            restore_req = {
                "sceneName": scene_name,
                "sceneItemId": item_id,
                "sceneItemEnabled": True,
            }
            if canvas_uuid:
                restore_req["canvasUuid"] = canvas_uuid
            client.request("SetSceneItemEnabled", restore_req)
            changed = True
        except (ObsWsError, ObsHubCommandError) as exc:
            if is_transport_error(exc):
                remaining.extend(recorded[idx:])
                if changed:
                    save_hidden_state(remaining, state_path)
                raise
            if is_permanent_obs_error(exc):
                print(
                    f"[subtitle_mute_link] 復帰対象が存在しないため記録を破棄します "
                    f"({scene_name}#{item_id} canvas={canvas_uuid}): {exc}",
                    file=sys.stderr,
                )
                changed = True
            else:
                print(
                    f"[subtitle_mute_link] 復帰時に一時エラーが発生したため記録を保持します "
                    f"({scene_name}#{item_id} canvas={canvas_uuid}): {exc}",
                    file=sys.stderr,
                )
                remaining.append(entry)
                had_transient = True

    if changed:
        save_hidden_state(remaining, state_path)

    return had_transient


def apply_mute_state(
    client,
    input_name,
    source_names,
    state_path,
    muted,
    *,
    stop_event=None,
    max_passes=MAX_RECONCILE_VERIFY_PASSES,
):
    """指定ミュート状態を適用し、適用後に GetInputMute を再確認して反転を取りこぼさない。

    戻り値: had_transient_error (bool)
    """
    current_muted = bool(muted)
    had_transient = False

    for _ in range(max(1, int(max_passes))):
        if stop_event is not None and stop_event.is_set():
            return had_transient

        if current_muted:
            transient = _hide_visible_targets(
                client, source_names, state_path, stop_event=stop_event
            )
        else:
            transient = _restore_hidden_items(
                client, state_path, stop_event=stop_event
            )
        had_transient = had_transient or transient

        if stop_event is not None and stop_event.is_set():
            return had_transient

        try:
            after_muted = bool(client.get_input_mute(input_name))
        except (ObsWsError, ObsHubCommandError) as exc:
            if is_transport_error(exc):
                raise
            if is_permanent_obs_error(exc):
                return had_transient
            print(
                f"[subtitle_mute_link] 適用後のミュート再確認で一時エラー ({input_name}): {exc}",
                file=sys.stderr,
            )
            return True

        if after_muted == current_muted:
            return had_transient
        current_muted = after_muted

    return had_transient


def reconcile(
    client,
    input_name,
    source_names,
    state_path,
    *,
    stop_event=None,
    max_passes=MAX_RECONCILE_VERIFY_PASSES,
):
    """現在の GetInputMute 状態に合わせて同期（reconcile）する。

    戻り値: had_transient_error (bool)
    """
    try:
        current_muted = bool(client.get_input_mute(input_name))
    except (ObsWsError, ObsHubCommandError) as exc:
        if is_transport_error(exc):
            raise
        if is_permanent_obs_error(exc):
            print(
                f"[subtitle_mute_link] 対象マイク '{input_name}' のミュート状態を取得できませんでした: {exc}",
                file=sys.stderr,
            )
            return False
        print(
            f"[subtitle_mute_link] ミュート状態取得で一時エラーが発生しました ({input_name}): {exc}",
            file=sys.stderr,
        )
        return True

    return apply_mute_state(
        client,
        input_name,
        source_names,
        state_path,
        current_muted,
        stop_event=stop_event,
        max_passes=max_passes,
    )


class SubtitleMuteLinkService:
    """OBS ミュート監視スレッドのライフサイクルと再構成を管理するサービス。"""

    def __init__(
        self,
        *,
        config_loader=None,
        client_factory=None,
        state_path=None,
        reconnect_interval=DEFAULT_RECONNECT_INTERVAL_SEC,
        poll_slice=DEFAULT_POLL_SLICE_SEC,
        retry_reconcile_interval=DEFAULT_RETRY_RECONCILE_SEC,
        hub_subscribe=None,
        hub_unsubscribe=None,
        hub_get_snapshot=None,
        hub_send_request=None,
    ):
        self._config_loader = config_loader or load_voice_command_config
        self._client_factory = client_factory
        self._state_path = state_path or STATE_FILE
        self._reconnect_interval = float(reconnect_interval)
        self._poll_slice = float(poll_slice)
        self._retry_reconcile_interval = float(retry_reconcile_interval)
        self._hub_subscribe = hub_subscribe
        self._hub_unsubscribe = hub_unsubscribe
        self._hub_get_snapshot = hub_get_snapshot
        self._hub_send_request = hub_send_request

        self._ctrl_lock = threading.Lock()
        self._client_lock = threading.Lock()
        self._thread = None
        self._stop_event = None
        self._wake_event = None
        self._active_client = None
        self._active_signature = None

    def _load_active_config(self):
        try:
            raw_cfg = self._config_loader()
        except Exception as exc:
            print(
                f"[subtitle_mute_link] 設定の読み込みに失敗しました (no-op で継続します): {exc}",
                file=sys.stderr,
            )
            return None
        link_cfg = extract_link_config(raw_cfg)
        if not is_link_config_active(link_cfg):
            return None
        return link_cfg

    @staticmethod
    def _signature(link_cfg):
        if not link_cfg:
            return None
        return (link_cfg["input_name"], tuple(link_cfg["source_names"]))

    def _stop_worker_locked(self, join_timeout=3.0):
        thread = self._thread
        stop_event = self._stop_event
        wake_event = self._wake_event
        self._thread = None
        self._stop_event = None
        self._wake_event = None
        self._active_signature = None

        if stop_event is not None:
            stop_event.set()
        if wake_event is not None:
            wake_event.set()

        with self._client_lock:
            client = self._active_client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=join_timeout)

    def start(self):
        """現在の設定に応じて監視を開始する（無効・未設定時は完全な no-op）。"""
        return self.reconfigure()

    def reconfigure(self):
        """設定を再読み込みし、必要に応じて監視スレッドを停止・起動・再構成する。"""
        with self._ctrl_lock:
            link_cfg = self._load_active_config()
            new_sig = self._signature(link_cfg)

            if new_sig == self._active_signature:
                if new_sig is None:
                    return False
                if self._thread is not None and self._thread.is_alive():
                    return True

            self._stop_worker_locked()

            if link_cfg is None:
                return False

            stop_event = threading.Event()
            wake_event = threading.Event()
            target = self._run_direct_loop if self._client_factory is not None else self._run_hub_loop
            thread = threading.Thread(
                target=target,
                args=(link_cfg, stop_event, wake_event),
                name="subtitle-mute-link",
                daemon=True,
            )
            self._stop_event = stop_event
            self._wake_event = wake_event
            self._thread = thread
            self._active_signature = new_sig
            thread.start()
            return True

    def stop(self):
        """監視スレッドを安全に停止する。"""
        with self._ctrl_lock:
            self._stop_worker_locked()

    def is_running(self):
        with self._ctrl_lock:
            return self._thread is not None and self._thread.is_alive()

    def _run_hub_loop(self, link_cfg, stop_event, wake_event):
        """OBS Hub のイベント購読・send_obs_hub_request を共有して監視するループ (Phase 2b-Public)。"""
        input_name = link_cfg["input_name"]
        source_names = tuple(link_cfg["source_names"])
        subscribe_fn = self._hub_subscribe or subscribe_obs_hub
        unsubscribe_fn = self._hub_unsubscribe or unsubscribe_obs_hub
        get_snapshot_fn = self._hub_get_snapshot or get_obs_hub_snapshot
        send_request_fn = self._hub_send_request or send_obs_hub_request
        adapter = HubObsClientAdapter(request_fn=send_request_fn)

        while not stop_event.is_set():
            sub_id = None
            event_lock = threading.Lock()
            state_box = {
                "hub_connected": False,
                "current_epoch": -1,
                "pending_reconcile": False,
                "pending_mute": None,
            }

            def _on_hub_event(event_name, payload):
                if stop_event.is_set() or not isinstance(payload, dict):
                    return
                ev_epoch_raw = payload.get("epoch")
                ev_epoch = (
                    ev_epoch_raw
                    if isinstance(ev_epoch_raw, int) and not isinstance(ev_epoch_raw, bool)
                    else -1
                )
                wake = False
                with event_lock:
                    if event_name == "connection_state":
                        if state_box["current_epoch"] >= 0 and ev_epoch >= 0 and ev_epoch < state_box["current_epoch"]:
                            return
                        if payload.get("state") == HUB_STATE_CONNECTED:
                            state_box["hub_connected"] = True
                            if ev_epoch >= 0:
                                state_box["current_epoch"] = ev_epoch
                            state_box["pending_reconcile"] = True
                            state_box["pending_mute"] = None
                        else:
                            state_box["hub_connected"] = False
                            if ev_epoch >= 0:
                                state_box["current_epoch"] = ev_epoch
                            state_box["pending_reconcile"] = False
                            state_box["pending_mute"] = None
                        wake = True
                    elif event_name == "obs_event":
                        if payload.get("event_type") != "InputMuteStateChanged":
                            return
                        ev = payload.get("event_data")
                        if not isinstance(ev, dict) or ev.get("inputName") != input_name or "inputMuted" not in ev:
                            return
                        if state_box["current_epoch"] >= 0 and ev_epoch >= 0 and ev_epoch < state_box["current_epoch"]:
                            return
                        state_box["pending_mute"] = (ev_epoch, bool(ev.get("inputMuted")))
                        wake = True
                if wake:
                    wake_event.set()

            try:
                # 登録を先に完了してからスナップショットを参照し、初回接続イベントの取りこぼしを防ぐ
                sub_id = subscribe_fn(_on_hub_event, event_types=("connection_state", "obs_event"))
                snap = get_snapshot_fn()
                if isinstance(snap, dict) and snap.get("state") == HUB_STATE_CONNECTED:
                    snap_epoch_raw = snap.get("epoch")
                    snap_epoch = (
                        snap_epoch_raw
                        if isinstance(snap_epoch_raw, int) and not isinstance(snap_epoch_raw, bool)
                        else -1
                    )
                    with event_lock:
                        if state_box["current_epoch"] < 0 or snap_epoch >= state_box["current_epoch"]:
                            state_box["hub_connected"] = True
                            if snap_epoch >= 0:
                                state_box["current_epoch"] = snap_epoch
                            state_box["pending_reconcile"] = True
                            wake_event.set()

                next_retry_at = None
                while not stop_event.is_set():
                    with event_lock:
                        is_conn = state_box["hub_connected"]
                    if next_retry_at is not None and is_conn:
                        wait_timeout = min(self._poll_slice, max(0.005, next_retry_at - time.monotonic()))
                    else:
                        wait_timeout = self._poll_slice
                    if wake_event.wait(timeout=wait_timeout):
                        wake_event.clear()
                    if stop_event.is_set():
                        break

                    with event_lock:
                        do_reconcile = state_box["pending_reconcile"]
                        mute_ev = state_box["pending_mute"]
                        is_conn = state_box["hub_connected"]
                        cur_epoch = state_box["current_epoch"]
                        state_box["pending_reconcile"] = False
                        state_box["pending_mute"] = None

                    if not is_conn:
                        next_retry_at = None
                        continue

                    try:
                        if do_reconcile:
                            needs_retry = reconcile(
                                adapter,
                                input_name,
                                source_names,
                                self._state_path,
                                stop_event=stop_event,
                            )
                            next_retry_at = (
                                time.monotonic() + self._retry_reconcile_interval
                                if needs_retry
                                else None
                            )
                        elif mute_ev is not None:
                            ev_epoch, muted = mute_ev
                            if cur_epoch < 0 or ev_epoch < 0 or ev_epoch >= cur_epoch:
                                needs_retry = apply_mute_state(
                                    adapter,
                                    input_name,
                                    source_names,
                                    self._state_path,
                                    muted,
                                    stop_event=stop_event,
                                )
                                next_retry_at = (
                                    time.monotonic() + self._retry_reconcile_interval
                                    if needs_retry
                                    else None
                                )
                        elif next_retry_at is not None and time.monotonic() >= next_retry_at:
                            needs_retry = reconcile(
                                adapter,
                                input_name,
                                source_names,
                                self._state_path,
                                stop_event=stop_event,
                            )
                            next_retry_at = (
                                time.monotonic() + self._retry_reconcile_interval
                                if needs_retry
                                else None
                            )
                    except ObsHubCommandError as exc:
                        if not stop_event.is_set():
                            print(
                                f"[subtitle_mute_link] Hub 経由の同期で一時エラー (category={exc.category}): {exc}",
                                file=sys.stderr,
                            )
                        if exc.category == "timeout":
                            next_retry_at = time.monotonic() + self._retry_reconcile_interval
                        else:
                            # hub_disconnected / config_corrupt 等は次の connection_state=connected で reconcile する
                            next_retry_at = None
                    except Exception as exc:
                        if not stop_event.is_set():
                            print(
                                f"[subtitle_mute_link] OBS 監視エラー (再試行します): {exc}",
                                file=sys.stderr,
                            )
                        next_retry_at = time.monotonic() + self._retry_reconcile_interval
            except Exception as exc:
                if not stop_event.is_set():
                    print(
                        f"[subtitle_mute_link] Hub 購読エラー (再登録します): {exc}",
                        file=sys.stderr,
                    )
            finally:
                if sub_id is not None:
                    try:
                        unsubscribe_fn(sub_id)
                    except Exception:
                        pass

            if not stop_event.is_set():
                stop_event.wait(timeout=self._reconnect_interval)

    def _run_direct_loop(self, link_cfg, stop_event, wake_event=None):
        """明示的に client_factory が注入された場合の直接接続ループ（テスト互換用）。"""
        input_name = link_cfg["input_name"]
        source_names = tuple(link_cfg["source_names"])

        while not stop_event.is_set():
            client = None
            try:
                client = self._client_factory()
                with self._client_lock:
                    if stop_event.is_set():
                        break
                    self._active_client = client

                client.connect()
                # 接続直後の停止チェック（connect 待機中に stop/reconfigure された場合は即終了）
                if stop_event.is_set():
                    break

                needs_retry = reconcile(
                    client,
                    input_name,
                    source_names,
                    self._state_path,
                    stop_event=stop_event,
                )
                next_retry_at = (
                    time.monotonic() + self._retry_reconcile_interval
                    if needs_retry
                    else None
                )

                while not stop_event.is_set():
                    msg = client.poll_message(timeout=self._poll_slice)
                    if stop_event.is_set():
                        break

                    if isinstance(msg, dict) and msg.get("op") == 5:
                        data = msg.get("d") or {}
                        if data.get("eventType") == "InputMuteStateChanged":
                            ev = data.get("eventData") or {}
                            if ev.get("inputName") == input_name and "inputMuted" in ev:
                                transient = apply_mute_state(
                                    client,
                                    input_name,
                                    source_names,
                                    self._state_path,
                                    bool(ev.get("inputMuted")),
                                    stop_event=stop_event,
                                )
                                next_retry_at = (
                                    time.monotonic() + self._retry_reconcile_interval
                                    if transient
                                    else None
                                )

                    if next_retry_at is not None and time.monotonic() >= next_retry_at:
                        needs_retry = reconcile(
                            client,
                            input_name,
                            source_names,
                            self._state_path,
                            stop_event=stop_event,
                        )
                        next_retry_at = (
                            time.monotonic() + self._retry_reconcile_interval
                            if needs_retry
                            else None
                        )
            except Exception as exc:
                if not stop_event.is_set():
                    print(
                        f"[subtitle_mute_link] OBS 監視エラー (再接続します): {exc}",
                        file=sys.stderr,
                    )
            finally:
                with self._client_lock:
                    if self._active_client is client:
                        self._active_client = None
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass

            if not stop_event.is_set():
                stop_event.wait(timeout=self._reconnect_interval)


_SERVICE = SubtitleMuteLinkService()


def start_subtitle_mute_link():
    """サーバー起動時に呼ばれるエントリポイント。設定無効時は no-op。"""
    return _SERVICE.start()


def reconfigure_subtitle_mute_link():
    """設定保存後にサーバー再起動なしで監視を再構成する。"""
    return _SERVICE.reconfigure()


def stop_subtitle_mute_link():
    """サーバー終了時に監視スレッドを停止する。"""
    _SERVICE.stop()
