"""Pure Python RFC 8032 Ed25519 署名検証器（検証専用・外部依存ゼロ、Issue #232）。

設計不変条件:
- Python 標準ライブラリ（`hashlib.sha512` と任意精度整数演算）のみで動作し、
  Windows Embeddable Python を含む配布パッケージ環境で追加パッケージを必要としない。
- 本モジュールは **検証専用** とし、秘密鍵処理・署名生成コードを持ち込まない
  （鍵生成・署名はリポジトリ開発ツール `tools/sign_release.py` に分離する）。
- RFC 8032 §5.1.3 / §5.1.7 に厳格準拠する:
  - 公開鍵長 32 バイト・署名長 64 バイトを必須検証
  - スカラー `S` の範囲 `0 <= S < L` を強制（malleability 拒否）
  - 点デコード時に `y < p`、`x == 0` かつ符号ビット `1` の非正規表現を拒否、曲線外点を拒否
  - 小位数公開鍵（`[8]A == O`）を拒否
  - 厳格な非コファクタ群方程式 `[S]B == R + [k]A` を検証
"""

from __future__ import annotations

import hashlib

PUBLIC_KEY_BYTES = 32
SIGNATURE_BYTES = 64

# Curve25519 / Ed25519 定数 (RFC 8032 §5.1)
_P = (1 << 255) - 19
_L = (1 << 252) + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_2D = (2 * _D) % _P
_I = pow(2, (_P - 1) // 4, _P)  # sqrt(-1) mod p

# ベースポイント B (拡張ねじれエドワーズ座標 X, Y, Z, T)
_BY = (4 * pow(5, _P - 2, _P)) % _P
_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_B_POINT = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY = (0, 1, 1, 0)

_Point = tuple[int, int, int, int]


def _point_add(p1: _Point, p2: _Point) -> _Point:
    """RFC 8032 §5.1.4 の完全統一加算式（a = -1、拡張座標）。"""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (_2D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_double(p1: _Point) -> _Point:
    """RFC 8032 §5.1.4 の倍算式（a = -1、拡張座標）。"""
    x1, y1, z1, _ = p1
    a = (x1 * x1) % _P
    b = (y1 * y1) % _P
    c = (2 * z1 * z1) % _P
    h = (a + b) % _P
    e = (h - ((x1 + y1) * (x1 + y1))) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalar_mul(scalar: int, point: _Point) -> _Point:
    """スカラー倍算（定数時間ではない。検証と、ローカル/CI限定の署名ツールでのみ使用）。"""
    result = _IDENTITY
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_double(addend)
        k >>= 1
    return result


def _point_equal(p1: _Point, p2: _Point) -> bool:
    """射影座標での点一致判定（逆元計算不要）。"""
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return ((x1 * z2 - x2 * z1) % _P == 0) and ((y1 * z2 - y2 * z1) % _P == 0)


def _point_decompress(encoded: bytes) -> _Point | None:
    """RFC 8032 §5.1.3 準拠の厳格な点デコード。不正・非正規表現は None を返す。"""
    if len(encoded) != PUBLIC_KEY_BYTES:
        return None
    raw_int = int.from_bytes(encoded, "little")
    sign_bit = (raw_int >> 255) & 1
    y = raw_int & ((1 << 255) - 1)
    # 非正規エンコーディング拒否: y は必ず [0, p-1]
    if y >= _P:
        return None

    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P

    v3 = (v * v * v) % _P
    v7 = (v3 * v3 * v) % _P
    x = (u * v3 * pow((u * v7) % _P, (_P - 5) // 8, _P)) % _P

    vx2 = (v * x * x) % _P
    if (vx2 - u) % _P == 0:
        pass
    elif (vx2 + u) % _P == 0:
        x = (x * _I) % _P
    else:
        return None

    # RFC 8032 §5.1.3: x == 0 のときに符号ビット 1 は非正規表現として拒否
    if x == 0 and sign_bit == 1:
        return None
    if (x & 1) != sign_bit:
        x = _P - x

    # 曲線方程式 -x^2 + y^2 == 1 + d*x^2*y^2 (mod p) の最終確認
    x2 = (x * x) % _P
    if ((-x2 + y2) - (1 + _D * x2 * y2)) % _P != 0:
        return None

    return (x, y, 1, (x * y) % _P)


def _is_small_order_point(point: _Point) -> bool:
    """点 P が小位数部分群（位数 1, 2, 4, 8 のいずれか）に属するか判定する。"""
    p2 = _point_double(point)
    p4 = _point_double(p2)
    p8 = _point_double(p4)
    return _point_equal(p8, _IDENTITY)


def verify_ed25519(message: bytes, signature: bytes, public_key: bytes) -> bool:
    """RFC 8032 §5.1.7 準拠で Ed25519 署名を厳格検証する。

    Args:
        message: 署名対象メッセージの生バイト列。
        signature: 64 バイトの raw Ed25519 署名 (R || S)。
        public_key: 32 バイトの raw Ed25519 公開鍵 (A)。

    Returns:
        署名が厳格に有効な場合のみ True、それ以外は False（例外送出しない）。
    """
    if (
        not isinstance(message, (bytes, bytearray, memoryview))
        or not isinstance(signature, (bytes, bytearray, memoryview))
        or not isinstance(public_key, (bytes, bytearray, memoryview))
    ):
        return False

    msg_bytes = bytes(message)
    sig_bytes = bytes(signature)
    pk_bytes = bytes(public_key)

    if len(pk_bytes) != PUBLIC_KEY_BYTES or len(sig_bytes) != SIGNATURE_BYTES:
        return False

    a_point = _point_decompress(pk_bytes)
    if a_point is None or _is_small_order_point(a_point):
        return False

    r_bytes = sig_bytes[:32]
    s_bytes = sig_bytes[32:]
    r_point = _point_decompress(r_bytes)
    if r_point is None:
        return False

    s = int.from_bytes(s_bytes, "little")
    # RFC 8032 §5.1.7: S は必ず [0, L-1]（malleability 拒否）
    if s >= _L:
        return False

    k_digest = hashlib.sha512(r_bytes + pk_bytes + msg_bytes).digest()
    k = int.from_bytes(k_digest, "little") % _L

    lhs = _scalar_mul(s, _B_POINT)
    rhs = _point_add(r_point, _scalar_mul(k, a_point))
    return _point_equal(lhs, rhs)
