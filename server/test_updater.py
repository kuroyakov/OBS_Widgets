"""server/updater.py の単体テスト (Issue #231 Phase 2 / Issue #232 Phase 3)。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import ssl
import stat
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from types import SimpleNamespace
from unittest import mock

from server import updater
from server import version as server_version
from tools import sign_release

# RFC 8032 §7.1 公開テストベクタのシード（本番鍵ではなく既知テスト定数）
_TEST_SEED_1 = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
_TEST_PK_1_B64 = base64.b64encode(sign_release.derive_public_key(_TEST_SEED_1)).decode("ascii")
_TEST_SEED_2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
_TEST_PK_2_B64 = base64.b64encode(sign_release.derive_public_key(_TEST_SEED_2)).decode("ascii")
_TEST_SEED_3 = bytes.fromhex("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7")
_TEST_PK_3_B64 = base64.b64encode(sign_release.derive_public_key(_TEST_SEED_3)).decode("ascii")


def _sign_line(key_id: str, data: bytes, seed: bytes) -> str:
    return sign_release.format_signature_line(key_id, sign_release.sign_ed25519(data, seed))


def _make_package_dir(root: str, version: str = "1.3.1", *, add_git_dir: bool = False, add_git_file: bool = False, add_marker: bool = True) -> str:
    os.makedirs(os.path.join(root, "server"), exist_ok=True)
    for rel in (
        "server.py",
        "obs_widgets_launcher.lua",
        "server/config.py",
        "server/handler.py",
        "server/version.py",
        "server/updater.py",
        "server/updater_apply.py",
    ):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(f"# {rel} v{version}\n")
    if add_marker:
        with open(os.path.join(root, server_version.PACKAGE_MARKER_FILENAME), "w", encoding="utf-8") as fh:
            json.dump({"package": "obs-widgets", "version": version}, fh)
    if add_git_dir:
        os.makedirs(os.path.join(root, ".git"), exist_ok=True)
    if add_git_file:
        with open(os.path.join(root, ".git"), "w", encoding="utf-8") as fh:
            fh.write("gitdir: ../.git/modules/upstream\n")
    return root


def _build_release_zip_bytes(
    version: str = "1.4.0",
    *,
    root_name: str = "obs-widgets",
    marker_version: str | None = None,
    include_python: bool = False,
    extra_entries: list[tuple[str, bytes, int | None]] | None = None,
) -> bytes:
    buf = io.BytesIO()
    m_ver = version if marker_version is None else marker_version
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        files = {
            f"{root_name}/server.py": f"# server v{version}\n".encode("utf-8"),
            f"{root_name}/obs_widgets_launcher.lua": f"-- launcher v{version}\n".encode("utf-8"),
            f"{root_name}/server/config.py": f"# config v{version}\n".encode("utf-8"),
            f"{root_name}/server/handler.py": f"# handler v{version}\n".encode("utf-8"),
            f"{root_name}/server/version.py": f"DEFAULT_APP_VERSION = '{version}'\n".encode("utf-8"),
            f"{root_name}/{server_version.PACKAGE_MARKER_FILENAME}": json.dumps(
                {"package": "obs-widgets", "version": m_ver}
            ).encode("utf-8"),
        }
        if include_python:
            files[f"{root_name}/python/pythonw.exe"] = b"PYW"
            files[f"{root_name}/python/python.exe"] = b"PY"
        for arc, data in files.items():
            zf.writestr(arc, data)
        for arc, data, ext_attr in extra_entries or []:
            info = zipfile.ZipInfo(arc)
            if ext_attr is not None:
                info.external_attr = ext_attr
            zf.writestr(info, data)
    return buf.getvalue()


class _FakeResp:
    def __init__(self, body: bytes, final_url: str) -> None:
        self._buf = io.BytesIO(body)
        self._final_url = final_url

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def geturl(self) -> str:
        return self._final_url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeOpener:
    def __init__(self, routes: dict[str, bytes | tuple[bytes, str] | Exception]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def open(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.calls.append(url)
        val = self.routes[url]
        if isinstance(val, Exception):
            raise val
        if isinstance(val, tuple):
            body, final_url = val
            return _FakeResp(body, final_url)
        return _FakeResp(val, url)


def _sample_release_json(version: str = "1.4.0", *, include_sig: bool = False, asset_size: int = 100, tag_prefix: str = "obs-widgets-v") -> dict:
    tag = f"{tag_prefix}{version}"
    assets = [
        {
            "name": f"obs-widgets-v{version}.zip",
            "size": asset_size,
            "browser_download_url": f"https://github.com/kuroyakov/OBS_Widgets/releases/download/{tag}/obs-widgets-v{version}.zip",
        },
        {
            "name": "SHA256SUMS.txt",
            "size": 128,
            "browser_download_url": f"https://github.com/kuroyakov/OBS_Widgets/releases/download/{tag}/SHA256SUMS.txt",
        },
    ]
    if include_sig:
        assets.append(
            {
                "name": "SHA256SUMS.txt.sig",
                "size": 64,
                "browser_download_url": f"https://github.com/kuroyakov/OBS_Widgets/releases/download/{tag}/SHA256SUMS.txt.sig",
            }
        )
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "html_url": f"https://github.com/kuroyakov/OBS_Widgets/releases/tag/{tag}",
        "published_at": "2026-12-26T00:00:00Z",
        "body": "Test release notes",
        "assets": assets,
    }


class TestUpdaterCore(unittest.TestCase):
    def test_semver_parse_compare_and_downgrade_rejection(self):
        self.assertEqual(updater.parse_semver("1.3.1"), (1, 3, 1))
        self.assertEqual(updater.compare_semver("1.4.0", "1.3.1"), 1)
        self.assertEqual(updater.compare_semver("1.3.1", "1.3.1"), 0)
        self.assertEqual(updater.compare_semver("1.2.9", "1.3.1"), -1)
        self.assertEqual(updater.compare_semver("1.10.0", "1.9.9"), 1)

        for bad in ("v1.3.1", "1.3", "1.3.1-beta", " 1.3.1 ", "１.３.１", "", None):
            with self.assertRaises(updater.UpdaterInputError):
                updater.parse_semver(bad)

        updater.ensure_upgrade_allowed("1.3.1", "1.4.0")
        for target in ("1.3.1", "1.3.0", "0.9.9"):
            with self.assertRaises(updater.UpdaterVersionConflictError):
                updater.ensure_upgrade_allowed("1.3.1", target)

    def test_arbitrary_url_keys_rejected(self):
        for key in ("url", "download_url", "asset_url", "checksums_url", "repo"):
            with self.assertRaises(updater.UpdaterInputError) as ctx:
                updater.validate_no_arbitrary_url_keys({key: "https://evil.example/x.zip"})
            self.assertEqual(ctx.exception.code, "arbitrary_url_forbidden")

    def test_install_mode_protection_git_dir_file_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _make_package_dir(os.path.join(tmp, "pkg"), "1.3.1")
            git_dir = _make_package_dir(os.path.join(tmp, "git_dir"), "1.3.1", add_git_dir=True)
            git_file = _make_package_dir(os.path.join(tmp, "git_file"), "1.3.1", add_git_file=True)
            source = _make_package_dir(os.path.join(tmp, "source"), "1.3.1", add_marker=False)

            self.assertTrue(updater.get_self_update_policy(pkg)["self_update_supported"])
            self.assertFalse(updater.get_self_update_policy(git_dir)["self_update_supported"])
            self.assertEqual(updater.get_self_update_policy(git_dir)["self_update_disabled_reason"], "dev_git_worktree")
            self.assertFalse(updater.get_self_update_policy(git_file)["self_update_supported"])
            self.assertFalse(updater.get_self_update_policy(source)["self_update_supported"])
            self.assertEqual(updater.get_self_update_policy(source)["self_update_disabled_reason"], "not_packaged_build")

            with self.assertRaises(updater.UpdaterDisabledError):
                updater.ensure_self_update_enabled(git_dir)
            with self.assertRaises(updater.UpdaterDisabledError):
                updater.ensure_self_update_enabled(git_file)
            with self.assertRaises(updater.UpdaterDisabledError):
                updater.ensure_self_update_enabled(source)

    def test_default_production_constants_route(self):
        # T7: デフォルト定数経路そのものを検証
        self.assertEqual(updater.GITHUB_REPO_OWNER, "kuroyakov")
        self.assertEqual(updater.GITHUB_REPO_NAME, "OBS_Widgets")
        self.assertTrue(updater.GITHUB_RELEASES_API_URL.startswith("https://api.github.com/repos/kuroyakov/OBS_Widgets/releases"))
        self.assertEqual(updater.MAX_BACKUP_GENERATIONS, 2)
        self.assertIsInstance(updater.PINNED_RELEASE_PUBLIC_KEYS, dict)
        self.assertEqual(updater.PINNED_RELEASE_PUBLIC_KEYS, {})
        dirs = updater.resolve_updater_dirs()
        self.assertTrue(dirs["updater_dir"])
        self.assertTrue(dirs["backups_dir"])

    def test_resolve_updater_dirs_outside_base_and_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "obs-widgets")
            data_ext = os.path.join(tmp, "AppData", "OBS_Widgets", "data")
            dirs_ext = updater.resolve_updater_dirs(base, data_ext)
            self.assertFalse(updater._is_within_dir(dirs_ext["updater_dir"], base))
            self.assertFalse(updater._is_within_dir(dirs_ext["updater_dir"], data_ext))
            self.assertFalse(updater._is_within_dir(dirs_ext["backups_dir"], base))
            self.assertFalse(updater._is_within_dir(dirs_ext["backups_dir"], data_ext))

            data_local = os.path.join(base, "data")
            env = {"APPDATA": os.path.join(tmp, "Roaming"), "HOME": os.path.join(tmp, "home_dir")}
            dirs_local = updater.resolve_updater_dirs(base, data_local, environ=env, platform="darwin")
            self.assertFalse(updater._is_within_dir(dirs_local["updater_dir"], base))
            self.assertFalse(updater._is_within_dir(dirs_local["backups_dir"], base))

    def test_url_allowlist_and_redirect_every_hop_validation(self):
        updater.validate_https_allowlist_url(
            updater.GITHUB_RELEASES_API_URL,
            allowed_hosts=updater.ALLOWED_API_HOSTS,
            require_releases_api_path=True,
        )
        updater.validate_https_allowlist_url(
            "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/obs-widgets-v1.4.0.zip",
            allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
        )
        updater.validate_https_allowlist_url(
            "https://objects.githubusercontent.com/github-production-release-asset/12345",
            allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
        )
        updater.validate_https_allowlist_url(
            "https://release-assets.githubusercontent.com/asset/12345",
            allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
        )

        bad_urls = [
            "http://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip",
            "https://evil.example/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip",
            "https://github.com/other/repo/releases/download/obs-widgets-v1.4.0/a.zip",
            "https://user:pass" + "@" + "github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip",
            "https://github.com:8443/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip",
            "https://github.com/kuroyakov/OBS_Widgets/releases/download/../evil/a.zip",
            "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip#frag",
            "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/a.zip\n",
        ]
        for bad in bad_urls:
            with self.assertRaises(updater.UpdaterSecurityError, msg=bad):
                updater.validate_https_allowlist_url(
                    bad,
                    allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
                    require_repo_download_path_on_github=True,
                )

        # Redirect handler tests
        handler = updater._StrictAllowlistRedirectHandler(
            allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
        )
        req = urllib.request.Request(
            "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/obs-widgets-v1.4.0.zip",
            headers={"Authorization": "Bearer secret", "Cookie": "a=b", "X-Widget-Token": "tok"},
        )
        redirected = handler.redirect_request(
            req,
            None,
            302,
            "Found",
            {},
            "https://objects.githubusercontent.com/github-production-release-asset/123",
        )
        self.assertIsNotNone(redirected)
        self.assertFalse(redirected.has_header("Authorization"))
        self.assertFalse(redirected.has_header("Cookie"))
        self.assertFalse(redirected.has_header("X-Widget-Token"))

        for bad_hop in (
            "http://objects.githubusercontent.com/asset/1",
            "https://evil.example/asset/1",
            "https://github.com/evil/repo/releases/download/v1/a.zip",
        ):
            with self.assertRaises(updater.UpdaterSecurityError, msg=bad_hop):
                handler.redirect_request(req, None, 302, "Found", {}, bad_hop)

        # Exceed max redirects
        handler_lim = updater._StrictAllowlistRedirectHandler(
            allowed_hosts=updater.ALLOWED_DOWNLOAD_HOSTS,
            require_repo_download_path_on_github=True,
            max_redirects=2,
        )
        handler_lim.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/a")
        handler_lim.redirect_request(req, None, 302, "Found", {}, "https://release-assets.githubusercontent.com/b")
        with self.assertRaises(updater.UpdaterSecurityError) as ctx:
            handler_lim.redirect_request(req, None, 302, "Found", {}, "https://objects.githubusercontent.com/c")
        self.assertEqual(ctx.exception.code, "too_many_redirects")

        # HTTP rejected by _RejectHttpHandler & build_https_opener TLS check
        with self.assertRaises(updater.UpdaterSecurityError):
            updater._RejectHttpHandler().http_open(urllib.request.Request("http://github.com/"))

        with self.assertRaises(updater.UpdaterNetworkError) as ctx_tls:
            updater.build_https_opener(
                allowed_hosts=updater.ALLOWED_API_HOSTS,
                ssl_context=ssl.create_default_context(),
                ssl_info={"ok": False, "error": "ca_count=0"},
            )
        self.assertEqual(ctx_tls.exception.code, "tls_unavailable")
        self.assertFalse(ctx_tls.exception.transient)

    def test_fetch_latest_release_ignores_endroll_and_prerelease(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _make_package_dir(tmp, "1.3.1")
            releases = [
                _sample_release_json("9.9.9", tag_prefix="endroll-v"),
                dict(_sample_release_json("2.0.0"), prerelease=True),
                dict(_sample_release_json("3.0.0"), draft=True),
                _sample_release_json("1.4.0"),
                _sample_release_json("1.3.2"),
            ]
            opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps(releases).encode("utf-8")})
            info = updater.fetch_latest_release_info(current_version="1.3.1", base_dir=pkg, opener=opener)
            self.assertTrue(info["found"])
            self.assertEqual(info["latest_version"], "1.4.0")
            self.assertTrue(info["update_available"])

    def test_sha256sums_parse_and_verification_failure_cleans_part_file(self):
        valid_hex = "a" * 64
        parsed = updater.parse_sha256sums(f"{valid_hex}  obs-widgets-v1.4.0.zip\n")
        self.assertEqual(parsed["obs-widgets-v1.4.0.zip"], valid_hex)

        for bad in (
            "",
            "not-a-hash  obs-widgets-v1.4.0.zip\n",
            f"{valid_hex}  ../evil.zip\n",
            f"{valid_hex}  dir/a.zip\n",
            f"{valid_hex}  a.zip\n{valid_hex}  a.zip\n",
        ):
            with self.assertRaises(updater.UpdaterVerificationError, msg=bad):
                updater.parse_sha256sums(bad)

        with tempfile.TemporaryDirectory() as tmp:
            zip_bytes = _build_release_zip_bytes("1.4.0")
            bad_hex = "0" * 64
            url = "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.4.0/obs-widgets-v1.4.0.zip"
            dest = os.path.join(tmp, "dl", "obs-widgets-v1.4.0.zip")
            opener = _FakeOpener({url: zip_bytes})
            with self.assertRaises(updater.UpdaterVerificationError) as ctx:
                updater.download_and_verify_zip(url, dest, bad_hex, opener=opener)
            self.assertEqual(ctx.exception.code, "sha256_mismatch")
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(dest + ".part"))

            # Truncated download also removes .part
            with self.assertRaises(updater.UpdaterNetworkError) as ctx_trunc:
                updater.download_and_verify_zip(
                    url,
                    dest,
                    hashlib.sha256(zip_bytes).hexdigest(),
                    expected_size=len(zip_bytes) + 100,
                    opener=opener,
                )
            self.assertEqual(ctx_trunc.exception.code, "download_truncated")
            self.assertTrue(ctx_trunc.exception.transient)
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_signature_verification_ed25519_parser_and_multi_key_rotation(self):
        data = ("a" * 64 + "  obs-widgets-v1.4.0.zip\n").encode("utf-8")

        # 1. Keys unset -> skipped (Phase 2 互換)
        res_skip = updater.verify_checksums_signature_if_configured(data, None, public_keys={})
        self.assertTrue(res_skip["skipped"])
        self.assertFalse(res_skip["verified"])

        # 2. Keys set + missing sig -> fail-closed (422, transient=False, 復旧案内付き)
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_miss:
            updater.verify_checksums_signature_if_configured(
                data, None, public_keys={"2026-primary": _TEST_PK_1_B64}
            )
        self.assertEqual(ctx_miss.exception.code, "signature_missing")
        self.assertEqual(ctx_miss.exception.status_code, 422)
        self.assertFalse(ctx_miss.exception.transient)
        self.assertIn("GitHub Releases", str(ctx_miss.exception))
        self.assertIn("data/", str(ctx_miss.exception))

        # 3. 本番デフォルト検証器 (verifier=None) で実 Ed25519 検証が成立すること
        sig1_line = _sign_line("2026-primary", data, _TEST_SEED_1)
        sig2_line = _sign_line("2027-next", data, _TEST_SEED_2)
        res_ok = updater.verify_checksums_signature_if_configured(
            data,
            (sig1_line + "\n").encode("utf-8"),
            public_keys={"2026-primary": _TEST_PK_1_B64},
        )
        self.assertTrue(res_ok["verified"])
        self.assertFalse(res_ok["skipped"])
        self.assertEqual(res_ok["verified_key_ids"], ["2026-primary"])

        # 4. 二重署名（移行期ローテーション）: 旧鍵のみ・新鍵のみ・両鍵いずれも合格
        dual_sig = f"\n{sig1_line}\n\n{sig2_line}\n".encode("utf-8")
        res_old_only = updater.verify_checksums_signature_if_configured(
            data, dual_sig, public_keys={"2026-primary": _TEST_PK_1_B64}
        )
        self.assertEqual(res_old_only["verified_key_ids"], ["2026-primary"])
        res_new_only = updater.verify_checksums_signature_if_configured(
            data, dual_sig, public_keys={"2027-next": _TEST_PK_2_B64}
        )
        self.assertEqual(res_new_only["verified_key_ids"], ["2027-next"])
        res_both = updater.verify_checksums_signature_if_configured(
            data,
            dual_sig,
            public_keys={"2026-primary": _TEST_PK_1_B64, "2027-next": _TEST_PK_2_B64},
        )
        self.assertEqual(res_both["verified_key_ids"], ["2026-primary", "2027-next"])

        # 5. 未知 key_id のみ / 改ざんデータ / 署名不一致 -> fail-closed
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_unknown:
            updater.verify_checksums_signature_if_configured(
                data, dual_sig, public_keys={"2028-other": _TEST_PK_3_B64}
            )
        self.assertEqual(ctx_unknown.exception.code, "signature_invalid")
        self.assertIn("data/", str(ctx_unknown.exception))

        with self.assertRaises(updater.UpdaterVerificationError) as ctx_tampered:
            updater.verify_checksums_signature_if_configured(
                data + b" ",
                (sig1_line + "\n").encode("utf-8"),
                public_keys={"2026-primary": _TEST_PK_1_B64},
            )
        self.assertEqual(ctx_tampered.exception.code, "signature_invalid")

        # 6. T3 入力境界: 書式不正・重複 key_id・行数超過・サイズ超過・非 UTF-8・制御文字・非正規 Base64 を拒否
        bad_sig_payloads = [
            b"\n   \n",
            b"\xff\xfe",
            (sig1_line + "\x00\n").encode("utf-8"),
            b"rsa:2026-primary:" + base64.b64encode(b"\x01" * 64) + b"\n",
            b"ed25519:../bad:" + base64.b64encode(b"\x01" * 64) + b"\n",
            b"ed25519:2026-primary:" + base64.b64encode(b"\x01" * 63) + b"\n",
            # 重複 key_id
            f"{sig1_line}\n{sig1_line}\n".encode("utf-8"),
            # 行数上限 (8) 超過
            ("\n".join(_sign_line(f"k{i}", data, _TEST_SEED_1) for i in range(9)) + "\n").encode("utf-8"),
            # サイズ上限 (MAX_SIGNATURE_BYTES) 超過
            b"a" * (updater.MAX_SIGNATURE_BYTES + 1),
        ]
        for idx, bad_sig in enumerate(bad_sig_payloads):
            with self.subTest(bad_sig_case=idx):
                with self.assertRaises(updater.UpdaterVerificationError) as ctx_bad:
                    updater.verify_checksums_signature_if_configured(
                        data,
                        bad_sig,
                        public_keys={"2026-primary": _TEST_PK_1_B64},
                    )
                self.assertEqual(ctx_bad.exception.code, "signature_invalid")

        # 7. T4: 検証器が例外を送出した場合もスキップせず fail-closed
        def _boom(m, s, k):
            raise RuntimeError("unexpected")

        with self.assertRaises(updater.UpdaterVerificationError) as ctx_exc:
            updater.verify_checksums_signature_if_configured(
                data,
                (sig1_line + "\n").encode("utf-8"),
                public_keys={"2026-primary": _TEST_PK_1_B64},
                verifier=_boom,
            )
        self.assertEqual(ctx_exc.exception.code, "signature_invalid")

        # 8. 不正なピン留め公開鍵設定は fail-closed
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_bad_pk:
            updater.verify_checksums_signature_if_configured(
                data,
                (sig1_line + "\n").encode("utf-8"),
                public_keys={"2026-primary": "not-valid-base64"},
            )
        self.assertEqual(ctx_bad_pk.exception.code, "public_key_invalid")

    def test_prepare_staging_verifies_signature_before_parse_and_zip_download_and_separates_t6(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(base, data_dir)
            prior_state = {"phase": "completed", "to_version": "1.3.1"}
            updater.write_updater_state(dirs["updater_dir"], prior_state)

            zip_bytes = _build_release_zip_bytes("1.4.0")
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()
            checksums_bytes = f"{zip_sha}  obs-widgets-v1.4.0.zip\n".encode("utf-8")
            valid_sig_bytes = (_sign_line("2026-primary", checksums_bytes, _TEST_SEED_1) + "\n").encode("utf-8")

            rel_with_sig = _sample_release_json("1.4.0", include_sig=True, asset_size=len(zip_bytes))
            zip_url = rel_with_sig["assets"][0]["browser_download_url"]
            sums_url = rel_with_sig["assets"][1]["browser_download_url"]
            sig_url = rel_with_sig["assets"][2]["browser_download_url"]

            # 1. 細工された非 UTF-8 SHA256SUMS.txt + 不正署名 -> parse_sha256sums より前に signature_invalid (422) で遮断、ZIP 未取得
            tampered_sums = b"\xff\xfenot-valid-checksums"
            opener_tampered = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel_with_sig]).encode("utf-8"),
                    sums_url: tampered_sums,
                    sig_url: valid_sig_bytes,
                    zip_url: zip_bytes,
                }
            )
            with mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": _TEST_PK_1_B64}, clear=True):
                with self.assertRaises(updater.UpdaterVerificationError) as ctx_order:
                    updater.prepare_and_launch_update(
                        port=8080,
                        base_dir=base,
                        data_dir=data_dir,
                        opener=opener_tampered,
                        disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                    )
            self.assertEqual(ctx_order.exception.code, "signature_invalid")
            self.assertEqual(ctx_order.exception.status_code, 422)
            self.assertFalse(ctx_order.exception.transient)
            self.assertIn("GitHub Releases", str(ctx_order.exception))
            self.assertNotIn(zip_url, opener_tampered.calls)
            # 副作用ゼロ: state.json 非上書き・update.lock 解放・進捗クリア
            self.assertEqual(updater.read_updater_state(dirs["updater_dir"])["phase"], "completed")
            self.assertFalse(updater.is_update_lock_active(dirs["updater_dir"]))
            self.assertNotIn(dirs["updater_dir"], updater._PREPARING_PROGRESS)

            # 2. T6: .sig 取得時の一時通信エラー -> UpdaterNetworkError(transient=True, 502) に分離
            opener_net = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel_with_sig]).encode("utf-8"),
                    sums_url: checksums_bytes,
                    sig_url: urllib.error.URLError("temporary network glitch"),
                    zip_url: zip_bytes,
                }
            )
            with mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": _TEST_PK_1_B64}, clear=True):
                with self.assertRaises(updater.UpdaterNetworkError) as ctx_net:
                    updater.prepare_and_launch_update(
                        port=8080,
                        base_dir=base,
                        data_dir=data_dir,
                        opener=opener_net,
                        disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                    )
            self.assertTrue(ctx_net.exception.transient)
            self.assertEqual(ctx_net.exception.status_code, 502)
            self.assertNotIn(zip_url, opener_net.calls)
            self.assertFalse(updater.is_update_lock_active(dirs["updater_dir"]))

            # 3. .sig アセット不在 -> signature_missing (422, transient=False)
            rel_no_sig = _sample_release_json("1.4.0", include_sig=False, asset_size=len(zip_bytes))
            opener_nosig = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel_no_sig]).encode("utf-8"),
                    sums_url: checksums_bytes,
                    zip_url: zip_bytes,
                }
            )
            with mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": _TEST_PK_1_B64}, clear=True):
                with self.assertRaises(updater.UpdaterVerificationError) as ctx_nosig:
                    updater.prepare_update_staging(
                        base_dir=base,
                        data_dir=data_dir,
                        opener=opener_nosig,
                        disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                    )
            self.assertEqual(ctx_nosig.exception.code, "signature_missing")
            self.assertNotIn(zip_url, opener_nosig.calls)

            # 4. .sig サイズ超過 -> signature_invalid (422, transient=False)
            opener_big_sig = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel_with_sig]).encode("utf-8"),
                    sums_url: checksums_bytes,
                    sig_url: b"x" * (updater.MAX_SIGNATURE_BYTES + 10),
                    zip_url: zip_bytes,
                }
            )
            with mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": _TEST_PK_1_B64}, clear=True):
                with self.assertRaises(updater.UpdaterVerificationError) as ctx_big:
                    updater.prepare_update_staging(
                        base_dir=base,
                        data_dir=data_dir,
                        opener=opener_big_sig,
                        disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                    )
            self.assertEqual(ctx_big.exception.code, "signature_invalid")
            self.assertNotIn(zip_url, opener_big_sig.calls)

            # 5. ST-1/ST-2 復帰確認: 直前の失敗後に正規署名リリースで本番デフォルト経路 (PINNED_RELEASE_PUBLIC_KEYS) が成功
            opener_ok = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel_with_sig]).encode("utf-8"),
                    sums_url: checksums_bytes,
                    sig_url: valid_sig_bytes,
                    zip_url: zip_bytes,
                }
            )
            with mock.patch.dict(updater.PINNED_RELEASE_PUBLIC_KEYS, {"2026-primary": _TEST_PK_1_B64}, clear=True):
                st_enabled = updater.get_updater_status(base_dir=base, data_dir=data_dir)
                self.assertTrue(st_enabled["signature_verification_enabled"])
                staged = updater.prepare_update_staging(
                    base_dir=base,
                    data_dir=data_dir,
                    opener=opener_ok,
                    disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                )
            self.assertTrue(staged["signature_result"]["verified"])
            self.assertEqual(staged["signature_result"]["verified_key_ids"], ["2026-primary"])
            self.assertEqual(staged["to_version"], "1.4.0")
            # 呼出順: Releases API -> SHA256SUMS.txt -> SHA256SUMS.txt.sig -> ZIP
            self.assertEqual(
                opener_ok.calls,
                [updater.GITHUB_RELEASES_API_URL, sums_url, sig_url, zip_url],
            )

    def test_prepare_update_staging_success_and_disk_shortage_zero_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            zip_bytes = _build_release_zip_bytes("1.4.0")
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()
            checksums_bytes = f"{zip_sha}  obs-widgets-v1.4.0.zip\n".encode("utf-8")
            rel = _sample_release_json("1.4.0", asset_size=len(zip_bytes))
            opener = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8"),
                    rel["assets"][0]["browser_download_url"]: (
                        zip_bytes,
                        "https://objects.githubusercontent.com/release/obs-widgets-v1.4.0.zip",
                    ),
                    rel["assets"][1]["browser_download_url"]: (
                        checksums_bytes,
                        "https://release-assets.githubusercontent.com/release/SHA256SUMS.txt",
                    ),
                }
            )

            # Insufficient disk space -> 507 and zero side effects on base_dir
            with self.assertRaises(updater.UpdaterDiskSpaceError):
                updater.prepare_update_staging(
                    base_dir=base,
                    data_dir=data_dir,
                    opener=opener,
                    disk_usage_fn=lambda p: SimpleNamespace(total=1000, used=999, free=1),
                )
            self.assertEqual(server_version.resolve_app_version(base), "1.3.1")

            # Sufficient disk space -> staging succeeds and downloads zip cleaned up
            staged = updater.prepare_update_staging(
                base_dir=base,
                data_dir=data_dir,
                opener=opener,
                disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
            )
            self.assertEqual(staged["to_version"], "1.4.0")
            self.assertTrue(os.path.isdir(staged["staging_app_dir"]))
            self.assertEqual(os.listdir(staged["dirs"]["downloads_dir"]), [])
            # Base dir untouched until helper runs
            self.assertEqual(server_version.resolve_app_version(base), "1.3.1")

    def test_safe_extract_rejects_zipslip_symlink_and_marker_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_cases = [
                ("zipslip", _build_release_zip_bytes("1.4.0", extra_entries=[("../escape.txt", b"x", None)]), updater.UpdaterSecurityError),
                ("backslash", _build_release_zip_bytes("1.4.0", extra_entries=[("obs-widgets\\evil.txt", b"x", None)]), updater.UpdaterSecurityError),
                ("symlink", _build_release_zip_bytes("1.4.0", extra_entries=[("obs-widgets/link", b"/etc/passwd", (stat.S_IFLNK | 0o777) << 16)]), updater.UpdaterSecurityError),
                ("marker_mismatch", _build_release_zip_bytes("1.4.0", marker_version="9.9.9"), updater.UpdaterVerificationError),
                ("missing_root", _build_release_zip_bytes("1.4.0", root_name="wrong-root"), updater.UpdaterVerificationError),
            ]
            for label, payload, exc_cls in bad_cases:
                zp = os.path.join(tmp, f"{label}.zip")
                dest = os.path.join(tmp, f"out_{label}")
                with open(zp, "wb") as fh:
                    fh.write(payload)
                with self.assertRaises(exc_cls, msg=label):
                    updater.safe_extract_release_zip(zp, dest, expected_version="1.4.0")

    def test_backup_pruning_two_generations_and_protected_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            backups_dir = os.path.join(tmp, "backups")
            for idx, ver in enumerate(("1.1.0", "1.2.0", "1.3.0")):
                bdir = os.path.join(backups_dir, f"v{ver}_20261226T00000{idx}Z")
                os.makedirs(os.path.join(bdir, "app"), exist_ok=True)
                with open(os.path.join(bdir, updater.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                    json.dump({"from_version": ver, "created_epoch": 1000.0 + idx}, fh)

            oldest_path = os.path.join(backups_dir, "v1.1.0_20261226T000000Z")
            # Protect oldest -> should NOT delete it
            removed_none = updater.prune_backups(backups_dir, max_generations=2, protected_dirs=[oldest_path])
            self.assertEqual(removed_none, [])
            self.assertTrue(os.path.isdir(oldest_path))

            # Unprotected -> prunes oldest, keeps newest 2
            removed = updater.prune_backups(backups_dir, max_generations=2)
            self.assertEqual(removed, ["v1.1.0_20261226T000000Z"])
            remaining = [b["from_version"] for b in updater.list_valid_backups(backups_dir)]
            self.assertEqual(remaining, ["1.3.0", "1.2.0"])

    def test_corrupt_state_json_quarantined_and_recovered_on_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            updater_dir = os.path.join(tmp, "updater")
            os.makedirs(updater_dir, exist_ok=True)
            state_path = os.path.join(updater_dir, updater.STATE_FILENAME)
            with open(state_path, "wb") as fh:
                fh.write(b"{broken-json\xff")

            state = updater.read_updater_state(updater_dir)
            self.assertIsNone(state)
            notice = updater.get_corrupt_state_notice(updater_dir)
            self.assertIsNotNone(notice)
            self.assertTrue(notice["quarantined_file"].startswith("state.json.corrupt."))
            self.assertTrue(os.path.isfile(os.path.join(updater_dir, notice["quarantined_file"])))

            # Writing a valid state clears corrupt notice (ST-2)
            updater.write_updater_state(updater_dir, {"phase": "completed", "to_version": "1.4.0"})
            self.assertIsNone(updater.get_corrupt_state_notice(updater_dir))
            self.assertEqual(updater.read_updater_state(updater_dir)["phase"], "completed")

    def test_startup_recovery_live_helper_ignored_and_dead_helper_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.4.0")
            # Simulate unknown user file and legacy data
            with open(os.path.join(base, "my_memo.txt"), "w", encoding="utf-8") as fh:
                fh.write("keep me")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(base, data_dir)

            # Create valid v1.3.1 backup
            bdir = os.path.join(dirs["backups_dir"], "v1.3.1_20261226T000000Z")
            _make_package_dir(os.path.join(bdir, "app"), "1.3.1")
            with open(os.path.join(bdir, updater.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "from_version": "1.3.1",
                        "to_version": "1.4.0",
                        "backed_up_entries": ["server.py", "obs_widgets_launcher.lua", "server", server_version.PACKAGE_MARKER_FILENAME],
                    },
                    fh,
                )

            # Case 1: Live helper PID (current process) -> must NOT touch install_dir
            updater.write_updater_state(
                dirs["updater_dir"],
                {
                    "phase": "applying",
                    "subphase": "health_check",
                    "from_version": "1.3.1",
                    "to_version": "1.4.0",
                    "backup_dir": bdir,
                    "helper_pid": os.getpid(),
                },
            )
            res_live = updater.recover_unfinished_transaction_on_startup(base_dir=base, data_dir=data_dir)
            self.assertEqual(res_live["action"], "helper_running")
            self.assertEqual(server_version.resolve_app_version(base), "1.4.0")

            # Case 2: Dead helper PID during replacing -> restores v1.3.1 and keeps user file
            updater.write_updater_state(
                dirs["updater_dir"],
                {
                    "phase": "applying",
                    "subphase": "replacing",
                    "from_version": "1.3.1",
                    "to_version": "1.4.0",
                    "backup_dir": bdir,
                    "helper_pid": 99999999,
                },
            )
            res_dead = updater.recover_unfinished_transaction_on_startup(base_dir=base, data_dir=data_dir)
            self.assertEqual(res_dead["action"], "restored_from_backup")
            self.assertEqual(server_version.resolve_app_version(base), "1.3.1")
            with open(os.path.join(base, "my_memo.txt"), "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "keep me")
            self.assertEqual(updater.read_updater_state(dirs["updater_dir"])["phase"], "recovered")

    def test_update_lock_rejects_live_and_reclaims_dead(self):
        with tempfile.TemporaryDirectory() as tmp:
            updater_dir = os.path.join(tmp, "updater")
            updater.acquire_update_lock(updater_dir, pid=os.getpid(), role="server")
            with self.assertRaises(updater.UpdaterBusyError):
                updater.acquire_update_lock(updater_dir, pid=os.getpid(), role="helper")
            updater.release_update_lock(updater_dir, expected_pid=os.getpid())

            # Dead PID stale lock is reclaimed
            updater.acquire_update_lock(updater_dir, pid=99999999, role="server")
            updater.acquire_update_lock(updater_dir, pid=os.getpid(), role="helper")
            self.assertTrue(updater.is_update_lock_active(updater_dir))
            updater.release_update_lock(updater_dir, expected_pid=os.getpid())
            self.assertFalse(updater.is_update_lock_active(updater_dir))

    def test_pre_apply_failure_preserves_existing_state_json_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(base, data_dir)

            prior_state = {
                "phase": "rollback_failed",
                "backup_dir": os.path.join(dirs["backups_dir"], "v1.2.0_keep"),
                "recovery_instructions": "manual restore instructions",
            }
            updater.write_updater_state(dirs["updater_dir"], prior_state)

            failing_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: urllib.error.URLError("offline")})
            with self.assertRaises(updater.UpdaterNetworkError):
                updater.prepare_and_launch_update(
                    port=8080,
                    base_dir=base,
                    data_dir=data_dir,
                    opener=failing_opener,
                )

            after = updater.read_updater_state(dirs["updater_dir"])
            self.assertEqual(after["phase"], "rollback_failed")
            self.assertEqual(after["backup_dir"], prior_state["backup_dir"])
            self.assertEqual(after["recovery_instructions"], prior_state["recovery_instructions"])
            self.assertFalse(updater.is_update_lock_active(dirs["updater_dir"]))
            self.assertNotIn(dirs["updater_dir"], updater._PREPARING_PROGRESS)

    def test_spawn_failure_restores_prior_state_and_removes_job(self):
        # 監査Round1 medium (T2): spawner失敗時にapplying残置・誤復旧を防ぐ
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.4.0")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            dirs = updater.resolve_updater_dirs(base, data_dir)
            updater.write_updater_state(dirs["updater_dir"], {"phase": "rolled_back", "backup_dir": "/keep"})
            backup_dir = os.path.join(dirs["backups_dir"], "v1.3.1_20261226T000000Z_abc")
            _make_package_dir(os.path.join(backup_dir, "app"), "1.3.1")
            with open(os.path.join(backup_dir, "backup_meta.json"), "w", encoding="utf-8") as fh:
                json.dump({"from_version": "1.3.1", "to_version": "1.4.0", "created_epoch": 1000.0}, fh)
            def boom(**kwargs):
                raise OSError("spawn blocked")
            with self.assertRaises(OSError):
                updater.prepare_and_launch_rollback(port=8080, base_dir=base, data_dir=data_dir, spawn_fn=boom)
            after = updater.read_updater_state(dirs["updater_dir"])
            self.assertEqual(after["phase"], "rolled_back")
            self.assertEqual(after["backup_dir"], "/keep")
            self.assertEqual([n for n in os.listdir(dirs["updater_dir"]) if n.startswith("job_")], [])
            self.assertFalse(updater.is_update_lock_active(dirs["updater_dir"]))

    def test_release_check_cache_ttl_bypass_and_no_error_caching(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            rel = _sample_release_json("1.4.0", asset_size=1234)
            ok_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8")})
            err_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: urllib.error.URLError("temp outage")})

            # Clear any cache entry
            updater._RELEASE_CHECK_CACHE.clear()

            # Error is NOT cached (T6 / ST-1)
            st_err = updater.get_updater_status(base_dir=base, data_dir=data_dir, check_remote=True, opener=err_opener)
            self.assertIsNotNone(st_err["check_error"])
            self.assertEqual(len(err_opener.calls), 1)

            # Next call retries and succeeds, populating cache
            st_ok1 = updater.get_updater_status(base_dir=base, data_dir=data_dir, check_remote=True, opener=ok_opener)
            self.assertIsNone(st_ok1["check_error"])
            self.assertEqual(st_ok1["release"]["latest_version"], "1.4.0")
            self.assertEqual(len(ok_opener.calls), 1)

            # Second call hits cache (no extra API request)
            st_ok2 = updater.get_updater_status(base_dir=base, data_dir=data_dir, check_remote=True, opener=ok_opener)
            self.assertEqual(st_ok2["release"]["latest_version"], "1.4.0")
            self.assertEqual(len(ok_opener.calls), 1)

            # force_refresh=True bypasses cache
            st_ok3 = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                check_remote=True,
                force_refresh=True,
                opener=ok_opener,
            )
            self.assertEqual(st_ok3["release"]["latest_version"], "1.4.0")
            self.assertEqual(len(ok_opener.calls), 2)

    def test_prepare_update_staging_progress_steps_are_monotonic(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            zip_bytes = _build_release_zip_bytes("1.4.0")
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()
            checksums_bytes = f"{zip_sha}  obs-widgets-v1.4.0.zip\n".encode("utf-8")
            rel = _sample_release_json("1.4.0", asset_size=len(zip_bytes))
            opener = _FakeOpener(
                {
                    updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8"),
                    rel["assets"][0]["browser_download_url"]: zip_bytes,
                    rel["assets"][1]["browser_download_url"]: checksums_bytes,
                }
            )
            emitted: list[str] = []
            updater.prepare_update_staging(
                base_dir=base,
                data_dir=data_dir,
                opener=opener,
                disk_usage_fn=lambda p: SimpleNamespace(total=10**12, used=0, free=10**12),
                progress_callback=lambda sub, msg: emitted.append(sub),
            )
            self.assertEqual(emitted, ["checking", "checking", "downloading", "verifying"])

    def test_server_py_startup_recovery_wiring_imports_data_dir_and_resyncs_mode(self):
        import importlib.util
        from server import config as server_config
        from server import handler as server_handler

        server_py_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "server.py")
        spec = importlib.util.spec_from_file_location("obs_widgets_server_entry_test", server_py_path)
        srv_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(srv_mod)

        # Round 1 blocking regression: DATA_DIR must be defined in server.py
        self.assertTrue(hasattr(srv_mod, "DATA_DIR"))
        self.assertEqual(srv_mod.DATA_DIR, server_config.DATA_DIR)

        orig_ver = (server_version.APP_VERSION, server_config.APP_VERSION, server_handler.APP_VERSION)
        orig_mode = (
            server_config.INSTALL_MODE,
            server_config.DATA_DIR_MODE,
            server_config.SELF_UPDATE_SUPPORTED,
            server_config.SELF_UPDATE_DISABLED_REASON,
            server_handler.INSTALL_MODE,
            server_handler.DATA_DIR_MODE,
            server_handler.SELF_UPDATE_SUPPORTED,
            server_handler.SELF_UPDATE_DISABLED_REASON,
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # Marker missing mid-crash in install_dir
                base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.4.0", add_marker=False)
                data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
                os.makedirs(data_dir, exist_ok=True)
                dirs = updater.resolve_updater_dirs(base, data_dir)

                bdir = os.path.join(dirs["backups_dir"], "v1.3.1_20261226T000000Z")
                _make_package_dir(os.path.join(bdir, "app"), "1.3.1", add_marker=True)
                with open(os.path.join(bdir, updater.BACKUP_META_FILENAME), "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "from_version": "1.3.1",
                            "to_version": "1.4.0",
                            "backed_up_entries": [
                                "server.py",
                                "obs_widgets_launcher.lua",
                                "server",
                                server_version.PACKAGE_MARKER_FILENAME,
                            ],
                        },
                        fh,
                    )
                updater.write_updater_state(
                    dirs["updater_dir"],
                    {
                        "phase": "applying",
                        "subphase": "replacing",
                        "from_version": "1.3.1",
                        "to_version": "1.4.0",
                        "backup_dir": bdir,
                        "helper_pid": 99999999,
                    },
                )
                rec = srv_mod._run_startup_updater_recovery(base_dir=base, data_dir=data_dir)
                self.assertEqual(rec["action"], "restored_from_backup")
                self.assertEqual(server_version.APP_VERSION, "1.3.1")
                self.assertEqual(server_config.APP_VERSION, "1.3.1")
                self.assertEqual(server_handler.APP_VERSION, "1.3.1")
                self.assertEqual(server_config.INSTALL_MODE, "package")
                self.assertTrue(server_config.SELF_UPDATE_SUPPORTED)
                self.assertEqual(server_handler.INSTALL_MODE, "package")
                self.assertTrue(server_handler.SELF_UPDATE_SUPPORTED)
        finally:
            server_version.APP_VERSION, server_config.APP_VERSION, server_handler.APP_VERSION = orig_ver
            (
                server_config.INSTALL_MODE,
                server_config.DATA_DIR_MODE,
                server_config.SELF_UPDATE_SUPPORTED,
                server_config.SELF_UPDATE_DISABLED_REASON,
                server_handler.INSTALL_MODE,
                server_handler.DATA_DIR_MODE,
                server_handler.SELF_UPDATE_SUPPORTED,
                server_handler.SELF_UPDATE_DISABLED_REASON,
            ) = orig_mode


if __name__ == "__main__":
    unittest.main()
