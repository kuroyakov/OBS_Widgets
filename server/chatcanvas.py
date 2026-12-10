"""
ChatCanvas 共有画像ストアおよび SSE 配信モジュール (server/chatcanvas.py)

設計上の不変条件:
- 共有画像はサーバーのメモリ上にのみ保持し、ディスクへ一切保存しない。
- 起動直後・再起動直後は常に active=False（未共有・空白）から開始する。
- 生キャプチャを受け付ける経路は持たず、編集ページ側でボカシ焼き込み済みの
  単一静止画（PNG / JPEG）のみを受理する。
- import 時にバックグラウンドスレッドを起動しない。
"""

import struct
import threading
import time

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_SSE_STREAMS = 8
ALLOWED_CONTENT_TYPES = frozenset({"image/png", "image/jpeg"})

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"

# JPEG SOF マーカー (SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15)
_JPEG_SOF_MARKERS = frozenset({
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
})


class ImageTooLargeError(ValueError):
    """アップロード画像が上限サイズを超過した場合の例外。"""


def _extract_png_dimensions(data):
    """PNG バイナリの IHDR チャンクから (width, height) を抽出する。"""
    if len(data) < 24 or not data.startswith(_PNG_MAGIC):
        return (0, 0)
    if data[12:16] != b"IHDR":
        return (0, 0)
    width, height = struct.unpack(">II", data[16:24])
    return (int(width), int(height))


def _extract_jpeg_dimensions(data):
    """JPEG バイナリの SOF セグメントから (width, height) を抽出する。"""
    n = len(data)
    if n < 4 or not data.startswith(_JPEG_MAGIC):
        return (0, 0)
    idx = 2
    while idx < n:
        # マーカー先頭の 0xFF を探す
        if data[idx] != 0xFF:
            return (0, 0)
        while idx < n and data[idx] == 0xFF:
            idx += 1
        if idx >= n:
            return (0, 0)
        marker = data[idx]
        idx += 1
        # スタンドアロンマーカー (TEM, RST0-RST7, SOI, EOI)
        if marker in (0x01, 0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
            if marker == 0xD9:
                return (0, 0)
            continue
        # SOS に到達したら以降は圧縮データ本体
        if marker == 0xDA:
            return (0, 0)
        if idx + 2 > n:
            return (0, 0)
        seg_len = struct.unpack(">H", data[idx:idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            return (0, 0)
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7 or idx + 7 > n:
                return (0, 0)
            height, width = struct.unpack(">HH", data[idx + 3:idx + 7])
            return (int(width), int(height))
        idx += seg_len
    return (0, 0)


def validate_image_payload(image_bytes, content_type):
    """画像バイナリと Content-Type を検証し、(media_type, width, height) を返す。"""
    if not isinstance(image_bytes, (bytes, bytearray)):
        raise ValueError("Image body must be bytes")
    raw = bytes(image_bytes)
    if not raw:
        raise ValueError("Empty image body")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ImageTooLargeError(f"Image size exceeds limit ({MAX_IMAGE_BYTES} bytes)")

    media_type = str(content_type or "").strip().lower().split(";", 1)[0].strip()
    if media_type not in ALLOWED_CONTENT_TYPES:
        raise ValueError("Unsupported Content-Type: must be image/png or image/jpeg")

    if media_type == "image/png":
        if not raw.startswith(_PNG_MAGIC):
            raise ValueError("Invalid PNG image signature")
        width, height = _extract_png_dimensions(raw)
        return (media_type, width, height)

    if not raw.startswith(_JPEG_MAGIC):
        raise ValueError("Invalid JPEG image signature")
    width, height = _extract_jpeg_dimensions(raw)
    return (media_type, width, height)


class ChatCanvasStore:
    """単一 threading.Condition で共有状態と SSE 待機を管理するインメモリストア。"""

    def __init__(self, max_streams=MAX_SSE_STREAMS):
        self._cond = threading.Condition()
        self._max_streams = int(max_streams)
        self._active = False
        self._seq = 0
        self._image_bytes = None
        self._content_type = ""
        self._width = 0
        self._height = 0
        self._updated_at = 0.0
        self._active_streams = 0
        self._stopped = False

    def _state_dict_locked(self):
        return {
            "active": self._active,
            "seq": self._seq,
            "width": self._width,
            "height": self._height,
            "updated_at": self._updated_at,
        }

    def get_state(self):
        with self._cond:
            return self._state_dict_locked()

    def get_image(self):
        with self._cond:
            if not self._active or not self._image_bytes or not self._content_type:
                return (None, None)
            return (self._image_bytes, self._content_type)

    def share_image(self, image_bytes, content_type):
        media_type, width, height = validate_image_payload(image_bytes, content_type)
        raw = bytes(image_bytes)
        with self._cond:
            self._active = True
            self._seq += 1
            self._image_bytes = raw
            self._content_type = media_type
            self._width = width
            self._height = height
            self._updated_at = time.time()
            self._cond.notify_all()
            return self._state_dict_locked()

    def unshare_image(self):
        with self._cond:
            self._active = False
            self._seq += 1
            self._image_bytes = None
            self._content_type = ""
            self._width = 0
            self._height = 0
            self._updated_at = time.time()
            self._cond.notify_all()
            return self._state_dict_locked()

    def register_stream(self):
        with self._cond:
            if self._stopped or self._active_streams >= self._max_streams:
                return False
            self._active_streams += 1
            return True

    def unregister_stream(self):
        with self._cond:
            if self._active_streams > 0:
                self._active_streams -= 1

    def active_stream_count(self):
        with self._cond:
            return self._active_streams

    def wait_stream_update(self, last_seq=None, timeout=2.0):
        timeout_sec = max(0.0, float(timeout))
        with self._cond:
            if self._stopped:
                return (False, self._seq, None)
            if last_seq is None or self._seq != last_seq:
                return (True, self._seq, self._state_dict_locked())
            deadline = time.monotonic() + timeout_sec
            while not self._stopped and self._seq == last_seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            if self._stopped:
                return (False, self._seq, None)
            if self._seq != last_seq:
                return (True, self._seq, self._state_dict_locked())
            return (False, self._seq, None)

    def is_stopped(self):
        with self._cond:
            return self._stopped

    def stop(self):
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    def reset(self):
        with self._cond:
            self._active = False
            self._seq = 0
            self._image_bytes = None
            self._content_type = ""
            self._width = 0
            self._height = 0
            self._updated_at = 0.0
            self._active_streams = 0
            self._stopped = False
            self._cond.notify_all()


_STORE = ChatCanvasStore()


def get_state():
    return _STORE.get_state()


def get_image():
    return _STORE.get_image()


def share_image(image_bytes, content_type):
    return _STORE.share_image(image_bytes, content_type)


def unshare_image():
    return _STORE.unshare_image()


def register_stream():
    return _STORE.register_stream()


def unregister_stream():
    _STORE.unregister_stream()


def wait_stream_update(last_seq=None, timeout=2.0):
    return _STORE.wait_stream_update(last_seq=last_seq, timeout=timeout)


def is_stopped():
    return _STORE.is_stopped()


def stop():
    _STORE.stop()


def reset():
    _STORE.reset()
