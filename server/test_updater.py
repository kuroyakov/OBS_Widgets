"""server/updater.py の単体テスト (Issue #231 Phase 2)。"""

from __future__ import annotations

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
        self.assertEqual(updater.PINNED_RELEASE_PUBLIC_KEY, "")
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

    def test_signature_verification_hook(self):
        data = b"abc  obs-widgets-v1.4.0.zip\n"
        # Key unset -> skipped
        res_skip = updater.verify_checksums_signature_if_configured(data, None, public_key="")
        self.assertTrue(res_skip["skipped"])
        self.assertFalse(res_skip["verified"])

        # Key set + missing sig -> fail-closed
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_miss:
            updater.verify_checksums_signature_if_configured(data, None, public_key="PUBKEY", verifier=lambda d, s, k: True)
        self.assertEqual(ctx_miss.exception.code, "signature_missing")

        # Key set + no verifier -> fail-closed
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_nv:
            updater.verify_checksums_signature_if_configured(data, b"SIG", public_key="PUBKEY", verifier=None)
        self.assertEqual(ctx_nv.exception.code, "signature_verifier_unavailable")

        # Key set + invalid sig -> fail-closed
        with self.assertRaises(updater.UpdaterVerificationError) as ctx_bad:
            updater.verify_checksums_signature_if_configured(data, b"SIG", public_key="PUBKEY", verifier=lambda d, s, k: False)
        self.assertEqual(ctx_bad.exception.code, "signature_invalid")

        # Key set + valid sig -> passes
        res_ok = updater.verify_checksums_signature_if_configured(
            data, b"SIG", public_key="PUBKEY", verifier=lambda d, s, k: d == data and s == b"SIG" and k == "PUBKEY"
        )
        self.assertTrue(res_ok["verified"])
        self.assertFalse(res_ok["skipped"])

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

            # check_remote=False still returns valid cached release without extra API calls
            st_cached = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                check_remote=False,
                opener=ok_opener,
            )
            self.assertFalse(st_cached["check_in_progress"])
            self.assertIsNone(st_cached["check_error"])
            self.assertIsNotNone(st_cached["release"])
            self.assertEqual(st_cached["release"]["latest_version"], "1.4.0")
            self.assertEqual(len(ok_opener.calls), 2)

    def test_async_release_check_single_flight_cache_and_no_error_caching(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            rel = _sample_release_json("1.4.0", asset_size=1234)

            updater._RELEASE_CHECK_CACHE.clear()
            updater._ASYNC_CHECK_IN_PROGRESS.clear()
            updater._ASYNC_CHECK_LAST_ERRORS.clear()

            # 1. Single-flight async check with blocking opener
            started = threading.Event()
            release_gate = threading.Event()
            calls: list[str] = []

            class _BlockingOpener:
                def open(self, req, timeout=None):
                    url = req.full_url if hasattr(req, "full_url") else str(req)
                    calls.append(url)
                    started.set()
                    release_gate.wait(timeout=5.0)
                    return _FakeResp(json.dumps([rel]).encode("utf-8"), url)

            blocking_opener = _BlockingOpener()
            st1 = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=blocking_opener,
            )
            self.assertTrue(st1["check_in_progress"])
            self.assertIsNone(st1["release"])
            self.assertTrue(started.wait(timeout=3.0))

            # Second concurrent async_check must NOT spawn a duplicate request
            st2 = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=blocking_opener,
            )
            self.assertTrue(st2["check_in_progress"])
            self.assertEqual(len(calls), 1)

            # Release background worker and poll until complete
            release_gate.set()
            deadline = time.monotonic() + 5.0
            final_st = None
            while time.monotonic() < deadline:
                final_st = updater.get_updater_status(base_dir=base, data_dir=data_dir)
                if not final_st["check_in_progress"]:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(final_st)
            self.assertFalse(final_st["check_in_progress"])
            self.assertIsNone(final_st["check_error"])
            self.assertEqual(final_st["release"]["latest_version"], "1.4.0")
            self.assertTrue(final_st["release"]["update_available"])
            self.assertEqual(len(calls), 1)

            # 2. Async check failure: normal GET must NOT consume error; poll_async=True consumes it once (ST-1 / T6 / low2)
            updater._RELEASE_CHECK_CACHE.clear()
            err_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: urllib.error.URLError("offline")})
            st_err_start = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=err_opener,
            )
            self.assertTrue(st_err_start["check_in_progress"])

            deadline = time.monotonic() + 5.0
            normal_get = None
            while time.monotonic() < deadline:
                normal_get = updater.get_updater_status(base_dir=base, data_dir=data_dir)
                if not normal_get["check_in_progress"]:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(normal_get)
            self.assertFalse(normal_get["check_in_progress"])
            self.assertIsNone(normal_get["check_error"])
            self.assertIsNone(normal_get["release"])

            # Explicit poll consumes the one-shot async error
            err_poll = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
            self.assertFalse(err_poll["check_in_progress"])
            self.assertIsNotNone(err_poll["check_error"])
            self.assertIsNone(err_poll["release"])

            # Subsequent poll must not see stale cached error
            err_poll2 = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
            self.assertIsNone(err_poll2["check_error"])

            # Retry with working opener recovers cleanly
            ok_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8")})
            updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=ok_opener,
            )
            deadline = time.monotonic() + 5.0
            rec_poll = None
            while time.monotonic() < deadline:
                rec_poll = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
                if not rec_poll["check_in_progress"]:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(rec_poll)
            self.assertIsNone(rec_poll["check_error"])
            self.assertEqual(rec_poll["release"]["latest_version"], "1.4.0")

    def test_async_check_completion_and_poll_no_toctou_result_drop(self):
        """medium1 回帰: 非同期完了とポーリング取得の TOCTOU で結果を取りこぼさないこと。"""
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            rel = _sample_release_json("1.4.0", asset_size=1234)
            ok_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8")})

            for _ in range(40):
                updater._RELEASE_CHECK_CACHE.clear()
                updater._ASYNC_CHECK_IN_PROGRESS.clear()
                updater._ASYNC_CHECK_LAST_ERRORS.clear()

                gate = threading.Event()
                orig_fetch = updater.fetch_latest_release_info

                def _gated_fetch(*args, **kwargs):
                    gate.wait(timeout=2.0)
                    return orig_fetch(*args, **kwargs)

                with mock.patch.object(updater, "fetch_latest_release_info", side_effect=_gated_fetch):
                    st0 = updater.get_updater_status(
                        base_dir=base,
                        data_dir=data_dir,
                        async_check=True,
                        opener=ok_opener,
                    )
                    self.assertTrue(st0["check_in_progress"])
                    gate.set()

                    # Race poll against worker completion
                    deadline = time.monotonic() + 5.0
                    polled = None
                    while time.monotonic() < deadline:
                        polled = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
                        if not polled["check_in_progress"]:
                            break
                    self.assertIsNotNone(polled)
                    self.assertFalse(polled["check_in_progress"])
                    self.assertIsNotNone(
                        polled["release"],
                        "TOCTOU regression: check_in_progress became False without returning cached release",
                    )
                    self.assertEqual(polled["release"]["latest_version"], "1.4.0")

    def test_async_check_thread_start_exception_does_not_stick_in_progress(self):
        """low1 回帰: thread.start() 例外時に _ASYNC_CHECK_IN_PROGRESS が固着しないこと。"""
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            rel = _sample_release_json("1.4.0", asset_size=1234)
            ok_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8")})

            updater._RELEASE_CHECK_CACHE.clear()
            updater._ASYNC_CHECK_IN_PROGRESS.clear()
            updater._ASYNC_CHECK_LAST_ERRORS.clear()

            with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
                with self.assertRaises(RuntimeError):
                    updater.get_updater_status(
                        base_dir=base,
                        data_dir=data_dir,
                        async_check=True,
                        opener=ok_opener,
                    )

            # Must not remain stuck in-progress
            st_after = updater.get_updater_status(base_dir=base, data_dir=data_dir)
            self.assertFalse(st_after["check_in_progress"])
            self.assertEqual(len(updater._ASYNC_CHECK_IN_PROGRESS), 0)

            # Subsequent async check succeeds cleanly
            st_retry = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=ok_opener,
            )
            self.assertTrue(st_retry["check_in_progress"])
            deadline = time.monotonic() + 5.0
            final_st = None
            while time.monotonic() < deadline:
                final_st = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
                if not final_st["check_in_progress"]:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(final_st)
            self.assertFalse(final_st["check_in_progress"])
            self.assertEqual(final_st["release"]["latest_version"], "1.4.0")

    def test_async_check_stale_in_progress_recovers_with_timeout_error(self):
        """PR #238 Gate 3 回帰: _ASYNC_CHECK_IN_PROGRESS が上限超過で滞留した場合に自動回収され、再確認できること。"""
        import sys
        import time

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            rel = _sample_release_json("1.4.0", asset_size=1234)
            ok_opener = _FakeOpener({updater.GITHUB_RELEASES_API_URL: json.dumps([rel]).encode("utf-8")})

            updater._RELEASE_CHECK_CACHE.clear()
            updater._ASYNC_CHECK_IN_PROGRESS.clear()
            updater._ASYNC_CHECK_LAST_ERRORS.clear()

            norm_base = os.path.normpath(os.path.abspath(base))
            cache_key = (norm_base, "1.3.1", sys.platform)
            updater._ASYNC_CHECK_IN_PROGRESS[cache_key] = time.monotonic() - (updater.ASYNC_CHECK_STALE_TIMEOUT_SEC + 5.0)

            st_poll = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
            self.assertFalse(st_poll["check_in_progress"])
            self.assertIsNotNone(st_poll["check_error"])
            self.assertEqual(st_poll["check_error"]["code"], "check_timeout")
            self.assertNotIn(cache_key, updater._ASYNC_CHECK_IN_PROGRESS)

            # 回収後に再度非同期チェックを開始できること
            st_retry = updater.get_updater_status(
                base_dir=base,
                data_dir=data_dir,
                async_check=True,
                opener=ok_opener,
            )
            self.assertTrue(st_retry["check_in_progress"])
            deadline = time.monotonic() + 5.0
            final_st = None
            while time.monotonic() < deadline:
                final_st = updater.get_updater_status(base_dir=base, data_dir=data_dir, poll_async=True)
                if not final_st["check_in_progress"]:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(final_st)
            self.assertFalse(final_st["check_in_progress"])
            self.assertEqual(final_st["release"]["latest_version"], "1.4.0")

    def test_http_api_normal_get_does_not_consume_async_error_but_poll_does(self):
        """low2 回帰: 通常 GET /api/updater/status は async エラーを消費せず、?check=poll のみが消費すること。"""
        from http.server import ThreadingHTTPServer
        import threading
        import time
        from server import handler as server_handler

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            updater._RELEASE_CHECK_CACHE.clear()
            updater._ASYNC_CHECK_IN_PROGRESS.clear()
            updater._ASYNC_CHECK_LAST_ERRORS.clear()

            with (
                mock.patch.object(server_handler, "BASE_DIR", base),
                mock.patch.object(server_handler, "DATA_DIR", data_dir),
                mock.patch.object(server_handler, "SELF_UPDATE_SUPPORTED", True),
                mock.patch.object(server_handler, "INSTALL_MODE", "package"),
                mock.patch.object(
                    updater,
                    "fetch_latest_release_info",
                    side_effect=updater.UpdaterNetworkError("offline", code="network_error"),
                ),
            ):
                srv = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
                port = srv.server_port
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status?check=async", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)

                    # Wait via normal GET until background check finishes; normal GET must NOT consume check_error
                    deadline = time.monotonic() + 5.0
                    normal_body = None
                    while time.monotonic() < deadline:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status", timeout=5) as resp:
                            normal_body = json.loads(resp.read().decode("utf-8"))
                        if not normal_body["check_in_progress"]:
                            break
                        time.sleep(0.02)
                    self.assertIsNotNone(normal_body)
                    self.assertFalse(normal_body["check_in_progress"])
                    self.assertIsNone(normal_body["check_error"])

                    # A second normal GET still does not consume the error
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status", timeout=5) as resp:
                        normal_body2 = json.loads(resp.read().decode("utf-8"))
                    self.assertIsNone(normal_body2["check_error"])

                    # Explicit ?check=poll receives and consumes the error once
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status?check=poll", timeout=5) as resp:
                        poll_body1 = json.loads(resp.read().decode("utf-8"))
                    self.assertFalse(poll_body1["check_in_progress"])
                    self.assertIsNotNone(poll_body1["check_error"])
                    self.assertEqual(poll_body1["check_error"]["code"], "network_error")

                    # Subsequent ?check=poll sees None
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status?check=poll", timeout=5) as resp:
                        poll_body2 = json.loads(resp.read().decode("utf-8"))
                    self.assertIsNone(poll_body2["check_error"])
                finally:
                    srv.shutdown()
                    srv.server_close()
                    t.join(timeout=3)

    def test_dev_and_source_suppress_async_and_remote_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            dev_dir = _make_package_dir(os.path.join(tmp, "dev"), "1.3.1", add_git_dir=True)
            src_dir = _make_package_dir(os.path.join(tmp, "src"), "1.3.1", add_marker=False)
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir, exist_ok=True)
            boom_opener = _FakeOpener({})

            for label, target in (("dev", dev_dir), ("source", src_dir)):
                for kwargs in (
                    {"check_remote": True},
                    {"async_check": True},
                    {"async_check": True, "force_refresh": True},
                ):
                    with self.subTest(mode=label, kwargs=kwargs):
                        st = updater.get_updater_status(
                            base_dir=target,
                            data_dir=data_dir,
                            opener=boom_opener,
                            **kwargs,
                        )
                        self.assertFalse(st["self_update_supported"])
                        self.assertFalse(st["check_in_progress"])
                        self.assertIsNone(st["release"])
                        self.assertIsNone(st["check_error"])
                        self.assertEqual(boom_opener.calls, [])

    def test_http_api_updater_status_async_contract(self):
        from http.server import ThreadingHTTPServer
        import threading
        import time
        from server import handler as server_handler

        with tempfile.TemporaryDirectory() as tmp:
            base = _make_package_dir(os.path.join(tmp, "obs-widgets"), "1.3.1")
            data_dir = os.path.join(tmp, "AppSupport", "OBS_Widgets", "data")
            os.makedirs(data_dir, exist_ok=True)
            updater._RELEASE_CHECK_CACHE.clear()
            updater._ASYNC_CHECK_IN_PROGRESS.clear()
            updater._ASYNC_CHECK_LAST_ERRORS.clear()

            fake_release = {
                "found": True,
                "current_version": "1.3.1",
                "latest_version": "1.5.0",
                "tag_name": "obs-widgets-v1.5.0",
                "update_available": True,
                "asset_name": "obs-widgets-v1.5.0.zip",
                "asset_size": 1000,
                "download_url": "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.5.0/obs-widgets-v1.5.0.zip",
                "checksums_url": "https://github.com/kuroyakov/OBS_Widgets/releases/download/obs-widgets-v1.5.0/SHA256SUMS.txt",
                "signature_url": None,
                "requires_bundled_python": False,
                "html_url": "https://github.com/kuroyakov/OBS_Widgets/releases/tag/obs-widgets-v1.5.0",
                "published_at": "2026-12-28T00:00:00Z",
                "release_notes": "Release 1.5.0",
                "checked_at": "2026-12-28T00:00:00Z",
            }

            with (
                mock.patch.object(server_handler, "BASE_DIR", base),
                mock.patch.object(server_handler, "DATA_DIR", data_dir),
                mock.patch.object(server_handler, "SELF_UPDATE_SUPPORTED", True),
                mock.patch.object(server_handler, "INSTALL_MODE", "package"),
                mock.patch.object(updater, "fetch_latest_release_info", return_value=fake_release) as m_fetch,
            ):
                srv = ThreadingHTTPServer(("127.0.0.1", 0), server_handler.UnifiedWidgetHandler)
                port = srv.server_port
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    # Trigger async check
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status?check=async", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body1 = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(body1["status"], "ok")
                    self.assertEqual(body1["current_version"], "1.3.1")
                    self.assertIn("check_in_progress", body1)

                    # Poll until done
                    deadline = time.monotonic() + 5.0
                    body2 = None
                    while time.monotonic() < deadline:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/updater/status", timeout=5) as resp:
                            body2 = json.loads(resp.read().decode("utf-8"))
                        if not body2["check_in_progress"] and body2["release"] is not None:
                            break
                        time.sleep(0.02)
                    self.assertIsNotNone(body2)
                    self.assertFalse(body2["check_in_progress"])
                    self.assertEqual(body2["release"]["latest_version"], "1.5.0")
                    self.assertTrue(body2["release"]["update_available"])
                    self.assertEqual(m_fetch.call_count, 1)
                finally:
                    srv.shutdown()
                    srv.server_close()
                    t.join(timeout=3)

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
