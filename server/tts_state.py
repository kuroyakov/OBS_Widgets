"""
TTS 読み上げ状態管理モジュール (server/tts_state.py, Issue #81)

責務:
- クライアント ID (client_id) 単位で TTS 読み上げ状態
  (speaking, queue_len, seq, updated_at) をスレッドセーフ（単一 RLock）に
  インメモリ管理する。
- 入力検証 (T3): client_id (非空・トリム・1〜64文字・[A-Za-z0-9_-])、
  speaking (厳密 bool)、queue_len / seq (非負 int、bool 拒否)。
- 順序保証 (T1): 同一 client_id で seq > 0 かつ seq <= existing.seq の古い到着は無視する。
- TTL 失効 (T4/T5): DEFAULT_TTS_STATE_TTL_SEC (25.0秒) を超過した speaking: true
  エントリは自動失効させる（クライアント上限 MAX_TRACKED_CLIENTS = 64）。
- 集約レスポンス:
  {"speaking": bool, "active_clients": int, "total_queue_len": int,
   "seq": int, "updated_at": float, "ttl_sec": float}
- import 時にスレッドを起動しない (T7)。
"""

import math
import re
import threading
import time

DEFAULT_TTS_STATE_TTL_SEC = 25.0
MAX_TRACKED_CLIENTS = 64

_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_client_id(client_id):
    if not isinstance(client_id, str):
        raise ValueError("client_id must be a string")
    norm = client_id.strip()
    if not _CLIENT_ID_RE.fullmatch(norm):
        raise ValueError("client_id must be 1-64 characters matching [A-Za-z0-9_-]")
    return norm


def _validate_speaking(speaking):
    if not isinstance(speaking, bool):
        raise ValueError("speaking must be a boolean")
    return speaking


def _validate_non_negative_int(value, field_name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")
    return value


class TtsStateStore:
    """クライアント単位の TTS 読み上げ状態を管理し集約結果を返すインメモリストア。"""

    def __init__(
        self,
        *,
        ttl_sec=DEFAULT_TTS_STATE_TTL_SEC,
        max_clients=MAX_TRACKED_CLIENTS,
        time_fn=None,
    ):
        if (
            isinstance(ttl_sec, bool)
            or not isinstance(ttl_sec, (int, float))
            or not math.isfinite(ttl_sec)
            or ttl_sec <= 0
        ):
            raise ValueError("ttl_sec must be a positive finite number")
        if isinstance(max_clients, bool) or not isinstance(max_clients, int) or max_clients < 1:
            raise ValueError("max_clients must be a positive integer")
        self._lock = threading.RLock()
        self._ttl_sec = float(ttl_sec)
        self._max_clients = int(max_clients)
        self._time_fn = time_fn or time.time
        self._clients = {}
        self._seq = 0
        self._updated_at = 0.0

    def _expire_stale_locked(self, now):
        expired_any = False
        for entry in self._clients.values():
            if entry["speaking"] and (now - entry["updated_at"]) >= self._ttl_sec:
                entry["speaking"] = False
                entry["queue_len"] = 0
                expired_any = True
        if expired_any:
            self._seq += 1
            self._updated_at = now

    def _evict_if_needed_locked(self, now):
        if len(self._clients) < self._max_clients:
            return
        # まず TTL を過ぎたアイドルエントリを掃除する
        stale_idle_ids = [
            cid
            for cid, entry in self._clients.items()
            if not entry["speaking"] and (now - entry["updated_at"]) >= self._ttl_sec
        ]
        for cid in stale_idle_ids:
            self._clients.pop(cid, None)
            if len(self._clients) < self._max_clients:
                return
        # まだ上限に達している場合は、アイドル優先で最も古いエントリを追い出す
        while len(self._clients) >= self._max_clients:
            victim = min(
                self._clients.items(),
                key=lambda item: (1 if item[1]["speaking"] else 0, item[1]["updated_at"]),
            )[0]
            self._clients.pop(victim, None)

    def _build_status_locked(self):
        active_clients = 0
        total_queue_len = 0
        for entry in self._clients.values():
            if entry["speaking"]:
                active_clients += 1
                total_queue_len += entry["queue_len"]
        return {
            "speaking": active_clients > 0,
            "active_clients": active_clients,
            "total_queue_len": total_queue_len,
            "seq": self._seq,
            "updated_at": self._updated_at,
            "ttl_sec": self._ttl_sec,
        }

    def update(self, client_id, speaking, *, queue_len=0, seq=0):
        norm_client_id = _validate_client_id(client_id)
        norm_speaking = _validate_speaking(speaking)
        norm_queue_len = _validate_non_negative_int(queue_len, "queue_len")
        norm_seq = _validate_non_negative_int(seq, "seq")

        with self._lock:
            now = float(self._time_fn())
            self._expire_stale_locked(now)

            existing = self._clients.get(norm_client_id)
            if existing is not None and norm_seq > 0 and norm_seq <= existing["seq"]:
                return self._build_status_locked()

            if existing is None:
                self._evict_if_needed_locked(now)

            preserved_seq = max(existing["seq"], norm_seq) if existing is not None else norm_seq

            self._clients[norm_client_id] = {
                "speaking": norm_speaking,
                "queue_len": norm_queue_len if norm_speaking else 0,
                "seq": preserved_seq,
                "updated_at": now,
            }
            self._seq += 1
            self._updated_at = now
            return self._build_status_locked()

    def get_status(self):
        with self._lock:
            now = float(self._time_fn())
            self._expire_stale_locked(now)
            return self._build_status_locked()

    def tracked_client_count(self):
        with self._lock:
            return len(self._clients)

    def reset(self):
        with self._lock:
            self._clients.clear()
            self._seq = 0
            self._updated_at = 0.0


_DEFAULT_STORE = TtsStateStore()


def update_tts_state(client_id, speaking, *, queue_len=0, seq=0):
    return _DEFAULT_STORE.update(
        client_id,
        speaking,
        queue_len=queue_len,
        seq=seq,
    )


def get_tts_status():
    return _DEFAULT_STORE.get_status()


def reset_tts_state():
    _DEFAULT_STORE.reset()
