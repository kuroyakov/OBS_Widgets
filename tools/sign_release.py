#!/usr/bin/env python3
"""リリース資産 (`SHA256SUMS.txt`) 向け Ed25519 鍵生成・署名・検証 CLI (Issue #232)。

Python 標準ライブラリのみで動作し、外部暗号パッケージや OpenSSL CLI バージョン差に依存しない。
検証経路 (`verify`) はクライアント本体と同一の `server/ed25519.py` および `server/updater.py` の
パーサ・検証関数を共有し、CI と配布クライアント間の解釈ズレを防ぐ。

使い方:
    # 1. ローカルで鍵ペア生成（秘密鍵はコミットせず GitHub Secrets + オフライン保管）
    python3 tools/sign_release.py keygen --key-id 2026-primary

    # 2. 署名生成（秘密鍵は環境変数のみから読み込み、引数・標準出力・ログへ一切露出しない）
    python3 tools/sign_release.py sign --input dist/SHA256SUMS.txt --output dist/SHA256SUMS.txt.sig

    # 3. 署名検証（既定で server/updater.py の PINNED_RELEASE_PUBLIC_KEYS に対して検証）
    python3 tools/sign_release.py verify --input dist/SHA256SUMS.txt --signature dist/SHA256SUMS.txt.sig
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Mapping, Sequence

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import ed25519  # noqa: E402
from server import updater  # noqa: E402

SEED_BYTES = 32
DEFAULT_PRIVATE_KEY_ENV = "RELEASE_ED25519_PRIVATE_KEY"
DEFAULT_KEY_ID_ENV = "RELEASE_ED25519_KEY_ID"


def _expand_seed(seed: bytes) -> tuple[int, bytes]:
    """RFC 8032 §5.1.5 に従い 32 バイトシードから秘密スカラーとハッシュ接頭辞を導出する。"""
    if not isinstance(seed, (bytes, bytearray, memoryview)):
        raise ValueError("seed must be bytes")
    seed_bytes = bytes(seed)
    if len(seed_bytes) != SEED_BYTES:
        raise ValueError(f"seed must be {SEED_BYTES} bytes")
    digest = hashlib.sha512(seed_bytes).digest()
    clamped = bytearray(digest[:32])
    clamped[0] &= 248
    clamped[31] &= 127
    clamped[31] |= 64
    scalar_a = int.from_bytes(clamped, "little")
    return scalar_a, digest[32:]


def _point_compress(point: ed25519._Point) -> bytes:
    """拡張ねじれエドワーズ座標を RFC 8032 §5.1.2 形式の 32 バイトへエンコードする。"""
    x, y, z, _ = point
    z_inv = pow(z, ed25519._P - 2, ed25519._P)
    x_aff = (x * z_inv) % ed25519._P
    y_aff = (y * z_inv) % ed25519._P
    encoded_int = y_aff | ((x_aff & 1) << 255)
    return encoded_int.to_bytes(32, "little")


def derive_public_key(seed: bytes) -> bytes:
    """32 バイトの Ed25519 秘密鍵シードから 32 バイトの raw 公開鍵を導出する (RFC 8032 §5.1.5)。"""
    scalar_a, _ = _expand_seed(seed)
    return _point_compress(ed25519._scalar_mul(scalar_a, ed25519._B_POINT))


def sign_ed25519(message: bytes, seed: bytes) -> bytes:
    """RFC 8032 §5.1.6 準拠の決定的 Ed25519 署名（64 バイト raw）を生成する。"""
    if not isinstance(message, (bytes, bytearray, memoryview)):
        raise ValueError("message must be bytes")
    msg_bytes = bytes(message)
    scalar_a, prefix = _expand_seed(seed)
    pk_bytes = _point_compress(ed25519._scalar_mul(scalar_a, ed25519._B_POINT))

    r_digest = hashlib.sha512(prefix + msg_bytes).digest()
    r = int.from_bytes(r_digest, "little") % ed25519._L
    r_bytes = _point_compress(ed25519._scalar_mul(r, ed25519._B_POINT))

    k_digest = hashlib.sha512(r_bytes + pk_bytes + msg_bytes).digest()
    k = int.from_bytes(k_digest, "little") % ed25519._L
    s = (r + k * scalar_a) % ed25519._L

    sig_bytes = r_bytes + s.to_bytes(32, "little")
    if not ed25519.verify_ed25519(msg_bytes, sig_bytes, pk_bytes):
        raise RuntimeError("internal Ed25519 self-verification failed")
    return sig_bytes


def format_signature_line(key_id: str, signature_bytes: bytes) -> str:
    """`SHA256SUMS.txt.sig` の 1 署名行を整形する。"""
    valid_key_id = updater.validate_key_id(key_id)
    if len(signature_bytes) != ed25519.SIGNATURE_BYTES:
        raise ValueError(f"signature must be {ed25519.SIGNATURE_BYTES} bytes")
    b64_sig = base64.b64encode(signature_bytes).decode("ascii")
    return f"{updater.SIGNATURE_SCHEME_PREFIX}:{valid_key_id}:{b64_sig}"


def generate_keypair(key_id: str) -> dict[str, str]:
    """新しい Ed25519 鍵ペア（raw 32B Base64）を生成する。"""
    valid_key_id = updater.validate_key_id(key_id)
    seed = secrets.token_bytes(SEED_BYTES)
    pk = derive_public_key(seed)
    return {
        "key_id": valid_key_id,
        "private_key": base64.b64encode(seed).decode("ascii"),
        "public_key": base64.b64encode(pk).decode("ascii"),
    }


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _parse_public_key_specs(specs: Sequence[str]) -> dict[str, str]:
    keys: dict[str, str] = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"--public-key must be formatted as '<key_id>=<base64>': {spec!r}")
        raw_id, raw_b64 = spec.split("=", 1)
        key_id = updater.validate_key_id(raw_id.strip())
        if key_id in keys:
            raise ValueError(f"duplicate --public-key key_id: {key_id}")
        b64_val = raw_b64.strip()
        updater.decode_strict_base64(
            b64_val,
            expected_len=ed25519.PUBLIC_KEY_BYTES,
            label=f"public_key[{key_id}]",
        )
        keys[key_id] = b64_val
    return keys


def _cmd_keygen(args: argparse.Namespace) -> int:
    try:
        pair = generate_keypair(args.key_id)
    except ValueError as exc:
        print(f"keygen failed: {exc}", file=sys.stderr)
        return 2

    if args.private_key_out is not None:
        out_path = Path(args.private_key_out)
        if out_path.exists() and not args.force:
            print(
                f"keygen failed: target private key file already exists: {out_path} (pass --force to overwrite)",
                file=sys.stderr,
            )
            return 2
        try:
            _atomic_write_text(out_path, pair["private_key"] + "\n", mode=0o600)
        except OSError as exc:
            print(f"keygen failed: unable to write private key file: {type(exc).__name__}", file=sys.stderr)
            return 1

    if args.as_json:
        payload: dict[str, str] = {
            "key_id": pair["key_id"],
            "public_key": pair["public_key"],
        }
        if args.private_key_out is None:
            payload["private_key"] = pair["private_key"]
        else:
            payload["private_key_file"] = str(args.private_key_out)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"key_id: {pair['key_id']}")
    print("PINNED_RELEASE_PUBLIC_KEYS entry (commit public key only to server/updater.py):")
    print(f'    "{pair["key_id"]}": "{pair["public_key"]}",')
    if args.private_key_out is None:
        print("")
        print("GitHub Environment `release` Secrets (DO NOT COMMIT private key):")
        print(f"RELEASE_ED25519_KEY_ID={pair['key_id']}")
        print(f"RELEASE_ED25519_PRIVATE_KEY={pair['private_key']}")
    else:
        print(f"Private key saved with mode 0600 to: {args.private_key_out} (DO NOT COMMIT)")
    return 0


def _cmd_sign(args: argparse.Namespace, *, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    raw_seed_b64 = str(env.get(args.private_key_env) or "").strip()
    if not raw_seed_b64:
        print(
            f"sign failed: environment variable {args.private_key_env} is not set (fail-closed)",
            file=sys.stderr,
        )
        return 1

    raw_key_id = args.key_id if args.key_id is not None else str(env.get(args.key_id_env) or "").strip()
    if not raw_key_id:
        print(
            f"sign failed: key_id is not set (provide --key-id or {args.key_id_env})",
            file=sys.stderr,
        )
        return 1

    try:
        key_id = updater.validate_key_id(raw_key_id)
    except ValueError as exc:
        print(f"sign failed: {exc}", file=sys.stderr)
        return 1

    try:
        # 秘密鍵の値はエラーメッセージへ一切出さない
        seed = updater.decode_strict_base64(
            raw_seed_b64,
            expected_len=SEED_BYTES,
            label=args.private_key_env,
        )
    except ValueError:
        print(
            f"sign failed: {args.private_key_env} must be a canonical standard Base64-encoded 32-byte Ed25519 seed",
            file=sys.stderr,
        )
        return 1

    input_path = Path(args.input)
    if not input_path.is_file():
        print(f"sign failed: input file not found: {input_path}", file=sys.stderr)
        return 2
    try:
        input_bytes = input_path.read_bytes()
    except OSError as exc:
        print(f"sign failed: unable to read input file: {type(exc).__name__}", file=sys.stderr)
        return 1
    if not input_bytes:
        print(f"sign failed: input file is empty: {input_path}", file=sys.stderr)
        return 1

    output_path = Path(args.output)
    existing_lines: list[str] = []
    if args.append and output_path.is_file():
        try:
            existing_bytes = output_path.read_bytes()
            existing_parsed = updater.parse_signature_file(existing_bytes)
        except (OSError, updater.UpdaterError) as exc:
            print(f"sign failed: invalid existing signature file for --append: {exc}", file=sys.stderr)
            return 1
        if key_id in existing_parsed:
            print(f"sign failed: duplicate key_id '{key_id}' already present in {output_path}", file=sys.stderr)
            return 1
        if len(existing_parsed) >= updater.MAX_SIGNATURE_LINES:
            print(
                f"sign failed: signature file already at max lines ({updater.MAX_SIGNATURE_LINES})",
                file=sys.stderr,
            )
            return 1
        for ex_id, ex_sig in existing_parsed.items():
            existing_lines.append(format_signature_line(ex_id, ex_sig))

    try:
        sig_bytes = sign_ed25519(input_bytes, seed)
        new_line = format_signature_line(key_id, sig_bytes)
    except Exception as exc:
        print(f"sign failed: {type(exc).__name__}", file=sys.stderr)
        return 1

    all_lines = [*existing_lines, new_line]
    out_text = "\n".join(all_lines) + "\n"
    if len(out_text.encode("utf-8")) > updater.MAX_SIGNATURE_BYTES:
        print(f"sign failed: output exceeds MAX_SIGNATURE_BYTES ({updater.MAX_SIGNATURE_BYTES})", file=sys.stderr)
        return 1

    try:
        _atomic_write_text(output_path, out_text, mode=0o644)
    except OSError as exc:
        print(f"sign failed: unable to write signature file: {type(exc).__name__}", file=sys.stderr)
        return 1

    print(f"signed: {output_path} (key_id={key_id}, lines={len(all_lines)})")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    input_path = Path(args.input)
    sig_path = Path(args.signature)
    if not input_path.is_file():
        print(f"verify failed: input file not found: {input_path}", file=sys.stderr)
        return 2
    if not sig_path.is_file():
        print(f"verify failed: signature file not found: {sig_path}", file=sys.stderr)
        return 1

    if args.public_key:
        try:
            keys: Mapping[str, str] = _parse_public_key_specs(args.public_key)
        except ValueError as exc:
            print(f"verify failed: {exc}", file=sys.stderr)
            return 2
    else:
        keys = updater.PINNED_RELEASE_PUBLIC_KEYS
        if not keys:
            print(
                "verify failed: PINNED_RELEASE_PUBLIC_KEYS in server/updater.py is empty; "
                "register the production public key before publishing (see docs/RELEASE_KEY_RUNBOOK.md).",
                file=sys.stderr,
            )
            return 1

    try:
        input_bytes = input_path.read_bytes()
        sig_bytes = sig_path.read_bytes()
    except OSError as exc:
        print(f"verify failed: unable to read files: {type(exc).__name__}", file=sys.stderr)
        return 1

    try:
        result = updater.verify_checksums_signature_if_configured(
            input_bytes,
            sig_bytes,
            public_keys=keys,
        )
    except updater.UpdaterError as exc:
        print(f"verify failed ({exc.code}): {exc}", file=sys.stderr)
        return 1

    if not result.get("verified"):
        print("verify failed: signature was not verified (fail-closed)", file=sys.stderr)
        return 1

    verified_ids = ",".join(result.get("verified_key_ids") or [])
    print(f"verified: {input_path} (key_ids={verified_ids})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OBS_Widgets release Ed25519 signing/verification tool")
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("keygen", help="Generate a new Ed25519 key pair (raw 32B Base64)")
    p_gen.add_argument("--key-id", required=True, help="Key identifier (e.g. 2026-primary)")
    p_gen.add_argument(
        "--private-key-out",
        type=Path,
        default=None,
        help="Optional path to save private key seed (mode 0600) instead of printing to stdout",
    )
    p_gen.add_argument("--force", action="store_true", help="Overwrite --private-key-out if it exists")
    p_gen.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_sign = sub.add_parser("sign", help="Sign SHA256SUMS.txt using env-provided Ed25519 private key")
    p_sign.add_argument("--input", required=True, type=Path, help="Input file to sign (e.g. dist/SHA256SUMS.txt)")
    p_sign.add_argument("--output", required=True, type=Path, help="Output signature path (e.g. dist/SHA256SUMS.txt.sig)")
    p_sign.add_argument(
        "--private-key-env",
        default=DEFAULT_PRIVATE_KEY_ENV,
        help=f"Environment variable holding Base64 32B private key seed (default: {DEFAULT_PRIVATE_KEY_ENV})",
    )
    p_sign.add_argument(
        "--key-id-env",
        default=DEFAULT_KEY_ID_ENV,
        help=f"Environment variable holding key_id (default: {DEFAULT_KEY_ID_ENV})",
    )
    p_sign.add_argument("--key-id", default=None, help="Explicit key_id (overrides --key-id-env)")
    p_sign.add_argument(
        "--append",
        action="store_true",
        help="Append a second signature line to an existing .sig file (for key rotation dual-signing)",
    )

    p_verify = sub.add_parser("verify", help="Verify SHA256SUMS.txt.sig against pinned public keys")
    p_verify.add_argument("--input", required=True, type=Path, help="Input file (e.g. dist/SHA256SUMS.txt)")
    p_verify.add_argument("--signature", required=True, type=Path, help="Signature file (e.g. dist/SHA256SUMS.txt.sig)")
    p_verify.add_argument(
        "--public-key",
        action="append",
        default=[],
        help="Optional explicit public key '<key_id>=<base64>' (repeatable; defaults to server/updater.py PINNED_RELEASE_PUBLIC_KEYS)",
    )

    return parser


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "keygen":
        return _cmd_keygen(args)
    if args.command == "sign":
        return _cmd_sign(args, environ=environ)
    if args.command == "verify":
        return _cmd_verify(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
