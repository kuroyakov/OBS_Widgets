#!/usr/bin/env python3
"""tools/sign_release.py の単体テスト (Issue #232)。

実行:
    python3 -m unittest -v tools/test_sign_release.py
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
for _p in (str(TOOLS_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import sign_release  # noqa: E402
from server import ed25519  # noqa: E402
from server import updater  # noqa: E402
from server.test_ed25519 import RFC8032_SECTION_7_1_VECTORS  # noqa: E402

# RFC 8032 §7.1 公開テストベクタのシード（本番鍵ではなく RFC 8032 仕様書記載の既知テスト定数）
RFC8032_SEEDS = (
    bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"),
    bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb"),
    bytes.fromhex("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7"),
    bytes.fromhex("f5e5767cf153319517630f226876b86c8160cc583bc013744c6bf255f5cc0ee5"),
    bytes.fromhex("833fe62409237b9d62ec77587520911e9a759cec1d19755b7da901b96dca3d42"),
)


class TestSignReleaseCrypto(unittest.TestCase):
    def test_rfc8032_section_7_1_derive_and_sign_exact_match(self):
        self.assertEqual(len(RFC8032_SEEDS), len(RFC8032_SECTION_7_1_VECTORS))
        for seed, (name, expected_pk, msg, expected_sig) in zip(RFC8032_SEEDS, RFC8032_SECTION_7_1_VECTORS):
            with self.subTest(vector=name):
                actual_pk = sign_release.derive_public_key(seed)
                self.assertEqual(actual_pk, expected_pk)
                actual_sig = sign_release.sign_ed25519(msg, seed)
                self.assertEqual(actual_sig, expected_sig)
                self.assertTrue(ed25519.verify_ed25519(msg, actual_sig, actual_pk))


class TestSignReleaseCLI(unittest.TestCase):
    def setUp(self):
        self.seed1 = RFC8032_SEEDS[0]
        self.seed1_b64 = base64.b64encode(self.seed1).decode("ascii")
        self.pk1_b64 = base64.b64encode(sign_release.derive_public_key(self.seed1)).decode("ascii")

        self.seed2 = RFC8032_SEEDS[1]
        self.seed2_b64 = base64.b64encode(self.seed2).decode("ascii")
        self.pk2_b64 = base64.b64encode(sign_release.derive_public_key(self.seed2)).decode("ascii")

    def test_keygen_json_and_text_and_invalid_key_id(self):
        out_json = io.StringIO()
        err_buf = io.StringIO()
        with (
            mock.patch.object(sign_release.secrets, "token_bytes", return_value=self.seed1),
            redirect_stdout(out_json),
            redirect_stderr(err_buf),
        ):
            rc = sign_release.main(["keygen", "--key-id", "2026-primary", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(out_json.getvalue())
        self.assertEqual(parsed["key_id"], "2026-primary")
        self.assertEqual(parsed["public_key"], self.pk1_b64)
        self.assertEqual(parsed["private_key"], self.seed1_b64)

        # --private-key-out 指定時は標準出力へ秘密鍵を出さずファイルに保存する
        with tempfile.TemporaryDirectory() as tmp:
            priv_path = Path(tmp) / "test_seed.key"
            out_txt = io.StringIO()
            with (
                mock.patch.object(sign_release.secrets, "token_bytes", return_value=self.seed1),
                redirect_stdout(out_txt),
            ):
                rc_file = sign_release.main(
                    ["keygen", "--key-id", "2026-primary", "--private-key-out", str(priv_path)]
                )
            self.assertEqual(rc_file, 0)
            self.assertNotIn(self.seed1_b64, out_txt.getvalue())
            self.assertIn(self.pk1_b64, out_txt.getvalue())
            self.assertEqual(priv_path.read_text(encoding="utf-8").strip(), self.seed1_b64)

            # 既存ファイルへの --force なし上書きは拒否
            err_dup = io.StringIO()
            with redirect_stderr(err_dup):
                rc_dup = sign_release.main(
                    ["keygen", "--key-id", "2026-primary", "--private-key-out", str(priv_path)]
                )
            self.assertEqual(rc_dup, 2)

        # 不正な key_id は拒否
        for bad_id in ("../evil", "bad:id", "has space", "-leading-dash"):
            err_bad = io.StringIO()
            with redirect_stderr(err_bad):
                rc_bad = sign_release.main(["keygen", f"--key-id={bad_id}"])
            self.assertEqual(rc_bad, 2, bad_id)

    def test_sign_verify_roundtrip_pinned_keys_and_no_secret_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sums = root / "SHA256SUMS.txt"
            sig = root / "SHA256SUMS.txt.sig"
            digest = hashlib.sha256(b"dummy-zip-payload").hexdigest()
            sums.write_text(f"{digest}  obs-widgets-v1.4.0.zip\n", encoding="utf-8")

            env = {
                "RELEASE_ED25519_PRIVATE_KEY": self.seed1_b64,
                "RELEASE_ED25519_KEY_ID": "2026-primary",
            }
            out_s = io.StringIO()
            err_s = io.StringIO()
            with redirect_stdout(out_s), redirect_stderr(err_s):
                rc_sign = sign_release.main(
                    ["sign", "--input", str(sums), "--output", str(sig)],
                    environ=env,
                )
            self.assertEqual(rc_sign, 0)
            self.assertTrue(sig.is_file())
            # 秘密鍵は stdout / stderr / 署名ファイルへ一切露出しない
            self.assertNotIn(self.seed1_b64, out_s.getvalue())
            self.assertNotIn(self.seed1_b64, err_s.getvalue())
            self.assertNotIn(self.seed1_b64, sig.read_text(encoding="utf-8"))
            self.assertTrue(sig.read_text(encoding="utf-8").startswith("ed25519:2026-primary:"))

            # 本番定数 PINNED_RELEASE_PUBLIC_KEYS が空なら fail-closed で検証失敗すること
            err_empty = io.StringIO()
            with (
                mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {}, clear=True),
                redirect_stderr(err_empty),
            ):
                rc_empty = sign_release.main(["verify", "--input", str(sums), "--signature", str(sig)])
            self.assertEqual(rc_empty, 1)
            self.assertIn("PINNED_RELEASE_PUBLIC_KEYS", err_empty.getvalue())

            # PINNED_RELEASE_PUBLIC_KEYS に公開鍵を登録すると --public-key 省略で自己検証が通る
            out_v = io.StringIO()
            with (
                mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": self.pk1_b64}, clear=True),
                redirect_stdout(out_v),
            ):
                rc_verify = sign_release.main(["verify", "--input", str(sums), "--signature", str(sig)])
            self.assertEqual(rc_verify, 0)
            self.assertIn("key_ids=2026-primary", out_v.getvalue())

            # --public-key 明示指定でも検証が通る
            out_v2 = io.StringIO()
            with redirect_stdout(out_v2):
                rc_verify2 = sign_release.main(
                    [
                        "verify",
                        "--input",
                        str(sums),
                        "--signature",
                        str(sig),
                        "--public-key",
                        f"2026-primary={self.pk1_b64}",
                    ]
                )
            self.assertEqual(rc_verify2, 0)

            # 改ざん検知: 1 バイトでも改変すると fail-closed
            sums.write_text(f"{digest}  obs-widgets-v1.4.1.zip\n", encoding="utf-8")
            err_tamper = io.StringIO()
            with (
                mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": self.pk1_b64}, clear=True),
                redirect_stderr(err_tamper),
            ):
                rc_tamper = sign_release.main(["verify", "--input", str(sums), "--signature", str(sig)])
            self.assertEqual(rc_tamper, 1)
            self.assertIn("signature_invalid", err_tamper.getvalue())

    def test_dual_sign_append_and_rotation_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sums = root / "SHA256SUMS.txt"
            sig = root / "SHA256SUMS.txt.sig"
            sums.write_text(("a" * 64) + "  obs-widgets-v1.5.0.zip\n", encoding="utf-8")

            env1 = {"RELEASE_ED25519_PRIVATE_KEY": self.seed1_b64, "RELEASE_ED25519_KEY_ID": "2026-primary"}
            env2 = {"RELEASE_ED25519_PRIVATE_KEY": self.seed2_b64, "RELEASE_ED25519_KEY_ID": "2027-next"}
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    sign_release.main(["sign", "--input", str(sums), "--output", str(sig)], environ=env1),
                    0,
                )
                self.assertEqual(
                    sign_release.main(["sign", "--input", str(sums), "--output", str(sig), "--append"], environ=env2),
                    0,
                )

            lines = [ln for ln in sig.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)

            # 同一 key_id の二重 --append は拒否
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    sign_release.main(["sign", "--input", str(sums), "--output", str(sig), "--append"], environ=env2),
                    1,
                )

            # 旧鍵のみ・新鍵のみ・両鍵のいずれでも検証通過
            for pinned in (
                {"2026-primary": self.pk1_b64},
                {"2027-next": self.pk2_b64},
                {"2026-primary": self.pk1_b64, "2027-next": self.pk2_b64},
            ):
                with (
                    mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, pinned, clear=True),
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(
                        sign_release.main(["verify", "--input", str(sums), "--signature", str(sig)]),
                        0,
                    )

    def test_sign_fail_closed_on_missing_or_invalid_env_without_leaking_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sums = root / "SHA256SUMS.txt"
            sig = root / "SHA256SUMS.txt.sig"
            sums.write_text(("b" * 64) + "  obs-widgets-v1.4.0.zip\n", encoding="utf-8")

            # 未設定 -> fail-closed、出力ファイル未生成
            err1 = io.StringIO()
            with redirect_stderr(err1):
                rc1 = sign_release.main(["sign", "--input", str(sums), "--output", str(sig)], environ={})
            self.assertEqual(rc1, 1)
            self.assertFalse(sig.exists())

            # 壊れた秘密鍵値 -> エラー出力に生の秘密鍵文字列を出さない
            fake_bad_secret = "SUPER_SECRET_INVALID_SEED_VALUE_DO_NOT_LEAK"
            err2 = io.StringIO()
            with redirect_stderr(err2):
                rc2 = sign_release.main(
                    ["sign", "--input", str(sums), "--output", str(sig)],
                    environ={
                        "RELEASE_ED25519_PRIVATE_KEY": fake_bad_secret,
                        "RELEASE_ED25519_KEY_ID": "2026-primary",
                    },
                )
            self.assertEqual(rc2, 1)
            self.assertNotIn(fake_bad_secret, err2.getvalue())
            self.assertFalse(sig.exists())

            # 空ファイルへの署名は拒否
            empty_sums = root / "empty.txt"
            empty_sums.write_bytes(b"")
            with redirect_stderr(io.StringIO()):
                rc3 = sign_release.main(
                    ["sign", "--input", str(empty_sums), "--output", str(sig)],
                    environ={
                        "RELEASE_ED25519_PRIVATE_KEY": self.seed1_b64,
                        "RELEASE_ED25519_KEY_ID": "2026-primary",
                    },
                )
            self.assertEqual(rc3, 1)
            self.assertFalse(sig.exists())

    def test_verify_rejects_malformed_signature_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sums = root / "SHA256SUMS.txt"
            sums.write_text(("c" * 64) + "  obs-widgets-v1.4.0.zip\n", encoding="utf-8")

            bad_sigs = [
                b"",
                b"\xff\xfe\xfd",
                b"rsa:2026-primary:AAAA\n",
                b"ed25519:2026-primary:not-base64!!!\n",
                b"ed25519:2026-primary:" + base64.b64encode(b"short") + b"\n",
            ]
            for idx, payload in enumerate(bad_sigs):
                sig = root / f"bad_{idx}.sig"
                sig.write_bytes(payload)
                with (
                    mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": self.pk1_b64}, clear=True),
                    redirect_stderr(io.StringIO()),
                ):
                    rc = sign_release.main(["verify", "--input", str(sums), "--signature", str(sig)])
                self.assertEqual(rc, 1, f"bad sig case {idx} must fail")


if __name__ == "__main__":
    unittest.main()
