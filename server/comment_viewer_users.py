"""CommentViewer ユーザー台帳（CRM 第1弾）永続化モジュール。

プラットフォーム + 安定 ID（Twitch: 小文字ログイン名, YouTube: authorChannelId, TwitCasting: from_user.id）をキーに、
呼び方 (call_name)・メモ (memo)・初回/最終コメント日時・コメント回数を JSON ファイルへ保存する。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
import tempfile
import threading
import time

from .config import BASE_DIR, DATA_DIR, migrate_legacy_file

USERS_FILE = os.path.join(DATA_DIR, "comment_viewer_users.json")
_DEFAULT_USERS_FILE = USERS_FILE
_LEGACY_USERS_FILE = os.path.join(BASE_DIR, "comment_viewer_users.json")
VALID_PLATFORMS = ("twitch", "youtube", "twitcasting")
_MAX_SEEN_MESSAGE_IDS = 500
_MAX_CALL_NAME_LEN = 200
_MAX_DISPLAY_NAME_LEN = 200
_MAX_MEMO_LEN = 1000

_lock = threading.Lock()
_seen_message_ids_queue: deque[str] = deque()
_seen_message_ids_set: set[str] = set()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_platform(platform: object) -> str:
    if not isinstance(platform, str):
        raise ValueError("platform must be a string")
    val = platform.strip().lower()
    if val not in VALID_PLATFORMS:
        raise ValueError(f"unsupported platform: {val!r}")
    return val


def normalize_user_id(platform: str, user_id: object) -> str:
    if not isinstance(user_id, str):
        raise ValueError("user_id must be a string")
    val = user_id.strip()
    if platform == "twitch":
        val = val.lower()
    if not val:
        raise ValueError("user_id must not be empty")
    if len(val) > 128:
        raise ValueError("user_id is too long")
    return val


def make_user_key(platform: str, user_id: str) -> str:
    return f"{platform}:{user_id}"


def _backup_corrupt_file(users_file: str) -> None:
    corrupt_path = f"{users_file}.corrupt.{int(time.time())}"
    try:
        os.replace(users_file, corrupt_path)
        print(f"[comment_viewer_users] 破損した台帳ファイルを退避しました: {corrupt_path}")
    except OSError as e:
        print(f"[comment_viewer_users] 破損した台帳ファイルの退避に失敗しました ({e})")


def _load_unlocked(users_file: str) -> dict[str, dict]:
    if not os.path.exists(users_file):
        return {}
    try:
        with open(users_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[comment_viewer_users] 台帳ファイルの読み込みに失敗しました ({e})")
        _backup_corrupt_file(users_file)
        return {}
    if not isinstance(data, dict):
        print("[comment_viewer_users] 台帳ファイルのルートが dict ではありません")
        _backup_corrupt_file(users_file)
        return {}
    result: dict[str, dict] = {}
    for k, v in data.items():
        if isinstance(k, str) and isinstance(v, dict):
            result[k] = v
    return result


def _save_unlocked(users_file: str, data: dict[str, dict]) -> None:
    parent = os.path.dirname(os.path.abspath(users_file))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=".comment_viewer_users.", suffix=".tmp", dir=parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, users_file)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _mark_message_seen_unlocked(message_id: str) -> bool:
    if not message_id:
        return False
    if message_id in _seen_message_ids_set:
        return True
    _seen_message_ids_set.add(message_id)
    _seen_message_ids_queue.append(message_id)
    while len(_seen_message_ids_queue) > _MAX_SEEN_MESSAGE_IDS:
        oldest = _seen_message_ids_queue.popleft()
        _seen_message_ids_set.discard(oldest)
    return False


def clear_seen_message_ids_for_test() -> None:
    with _lock:
        _seen_message_ids_queue.clear()
        _seen_message_ids_set.clear()


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return max(0, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _resolve_users_file(users_file: str | None) -> str:
    path = USERS_FILE if users_file is None else users_file
    if path == _DEFAULT_USERS_FILE:
        migrate_legacy_file(_LEGACY_USERS_FILE, path)
    return path


def list_users(users_file: str | None = None) -> list[dict]:
    path = _resolve_users_file(users_file)
    with _lock:
        data = _load_unlocked(path)
        users = [dict(v) for v in data.values()]
    users.sort(key=lambda u: str(u.get("last_seen_at") or ""), reverse=True)
    return users


def record_visit(
    platform: object,
    user_id: object,
    display_name: object = "",
    message_id: object = "",
    users_file: str | None = None,
) -> tuple[dict, bool]:
    """コメント到達時に台帳の自動項目を更新する。戻り値は (record, deduplicated)。"""
    path = _resolve_users_file(users_file)
    plat = normalize_platform(platform)
    uid = normalize_user_id(plat, user_id)
    disp = display_name.strip()[:_MAX_DISPLAY_NAME_LEN] if isinstance(display_name, str) else ""
    msg_id = message_id.strip() if isinstance(message_id, str) else ""
    key = make_user_key(plat, uid)

    with _lock:
        data = _load_unlocked(path)
        if msg_id and _mark_message_seen_unlocked(msg_id):
            existing = data.get(key)
            if existing is not None:
                return dict(existing), True

        now = _utc_now_iso()
        entry = data.get(key)
        if entry is None:
            entry = {
                "platform": plat,
                "user_id": uid,
                "display_name": disp or uid,
                "call_name": "",
                "memo": "",
                "first_seen_at": now,
                "last_seen_at": now,
                "comment_count": 1,
            }
        else:
            if disp and disp != entry.get("display_name"):
                entry["display_name"] = disp
            entry["last_seen_at"] = now
            entry["comment_count"] = _safe_int(entry.get("comment_count"), 0) + 1
            if not entry.get("first_seen_at"):
                entry["first_seen_at"] = now
        data[key] = entry
        _save_unlocked(path, data)
        return dict(entry), False


def upsert_user(
    platform: object,
    user_id: object,
    call_name: object = None,
    memo: object = None,
    display_name: object = None,
    users_file: str | None = None,
) -> dict:
    """台帳の手動項目（呼び方・メモ）を作成する/更新する。"""
    path = _resolve_users_file(users_file)
    plat = normalize_platform(platform)
    uid = normalize_user_id(plat, user_id)
    key = make_user_key(plat, uid)

    if call_name is not None:
        if not isinstance(call_name, str):
            raise ValueError("call_name must be a string")
        if len(call_name.strip()) > _MAX_CALL_NAME_LEN:
            raise ValueError(f"call_name must be <= {_MAX_CALL_NAME_LEN} chars")
    if memo is not None:
        if not isinstance(memo, str):
            raise ValueError("memo must be a string")
        if len(memo.strip()) > _MAX_MEMO_LEN:
            raise ValueError(f"memo must be <= {_MAX_MEMO_LEN} chars")
    if display_name is not None:
        if not isinstance(display_name, str):
            raise ValueError("display_name must be a string")
        if len(display_name.strip()) > _MAX_DISPLAY_NAME_LEN:
            raise ValueError(f"display_name must be <= {_MAX_DISPLAY_NAME_LEN} chars")

    with _lock:
        data = _load_unlocked(path)
        entry = data.get(key)
        now = _utc_now_iso()
        if entry is None:
            entry = {
                "platform": plat,
                "user_id": uid,
                "display_name": (display_name or "").strip() or uid,
                "call_name": "",
                "memo": "",
                "first_seen_at": now,
                "last_seen_at": now,
                "comment_count": 0,
            }
        if call_name is not None:
            entry["call_name"] = call_name.strip()
        if memo is not None:
            entry["memo"] = memo.strip()
        if display_name is not None and display_name.strip():
            entry["display_name"] = display_name.strip()
        data[key] = entry
        _save_unlocked(path, data)
        return dict(entry)


def delete_user(
    platform: object,
    user_id: object,
    users_file: str | None = None,
) -> bool:
    path = _resolve_users_file(users_file)
    plat = normalize_platform(platform)
    uid = normalize_user_id(plat, user_id)
    key = make_user_key(plat, uid)
    with _lock:
        data = _load_unlocked(path)
        if key not in data:
            return False
        del data[key]
        _save_unlocked(path, data)
        return True
