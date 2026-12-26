#!/usr/bin/env python3
"""server/version.py の単体テスト (Issue #231 Phase 1)。"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from server import version as server_version  # noqa: E402


class TestVersionAndInstallMode(unittest.TestCase):
    def test_default_app_version_and_production_defaults(self):
        # 本番経路 (base_dir=None) で既定定数を参照する経路を検証 (REVIEW_PITFALLS T7)
        self.assertTrue(server_version.is_valid_semver(server_version.DEFAULT_APP_VERSION))
        self.assertTrue(server_version.is_valid_semver(server_version.APP_VERSION))
        self.assertEqual(server_version.resolve_install_mode(), "dev")
        self.assertEqual(
            server_version.resolve_app_version(),
            server_version.DEFAULT_APP_VERSION,
        )

        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, server_version.PACKAGE_MARKER_FILENAME)
            with open(marker, "w", encoding="utf-8") as fh:
                json.dump({"package": "obs-widgets", "version": "9.8.7"}, fh)
            with mock.patch.object(server_version, "_DEFAULT_BASE_DIR", tmp):
                self.assertEqual(server_version.resolve_install_mode(), "package")
                self.assertEqual(server_version.resolve_app_version(), "9.8.7")

    def test_is_valid_semver_boundaries(self):
        for good in ("0.0.0", "1.3.1", "10.20.300"):
            with self.subTest(good=good):
                self.assertTrue(server_version.is_valid_semver(good))

        for bad in (
            "",
            "1.3",
            "v1.3.1",
            "1.3.1-rc1",
            " 1.3.1",
            "1.3.1 ",
            "1.3.1\n",
            "１.３.１",
            "1.².3",
            None,
            131,
            True,
        ):
            with self.subTest(bad=bad):
                self.assertFalse(server_version.is_valid_semver(bad))

    def test_git_directory_and_submodule_file_take_precedence_over_package_marker(self):
        # 1. .git ディレクトリ + パッケージマーカー混在 -> dev 優先
        with tempfile.TemporaryDirectory() as tmp_dir_git:
            os.makedirs(os.path.join(tmp_dir_git, ".git"))
            with open(
                os.path.join(tmp_dir_git, server_version.PACKAGE_MARKER_FILENAME),
                "w",
                encoding="utf-8",
            ) as fh:
                json.dump({"package": "obs-widgets", "version": "2.0.0"}, fh)
            self.assertTrue(server_version.has_git_marker(tmp_dir_git))
            self.assertEqual(server_version.resolve_install_mode(tmp_dir_git), "dev")
            self.assertEqual(
                server_version.resolve_app_version(tmp_dir_git),
                server_version.DEFAULT_APP_VERSION,
            )

        # 2. submodule の .git ファイル -> dev 優先
        with tempfile.TemporaryDirectory() as tmp_file_git:
            with open(os.path.join(tmp_file_git, ".git"), "w", encoding="utf-8") as fh:
                fh.write("gitdir: ../.git/modules/upstream\n")
            self.assertTrue(server_version.has_git_marker(tmp_file_git))
            self.assertEqual(server_version.resolve_install_mode(tmp_file_git), "dev")

    def test_source_and_corrupt_or_symlink_package_marker_fallbacks(self):
        # 1. .git もマーカーも無いディレクトリ -> source
        with tempfile.TemporaryDirectory() as tmp_src:
            self.assertFalse(server_version.has_git_marker(tmp_src))
            self.assertFalse(server_version.has_package_marker(tmp_src))
            self.assertEqual(server_version.resolve_install_mode(tmp_src), "source")
            self.assertEqual(
                server_version.resolve_app_version(tmp_src),
                server_version.DEFAULT_APP_VERSION,
            )

        # 2. 破損 JSON / 非 UTF-8 / 不正 package 名 / 不正 version でもクラッシュせずフォールバック (T4 / ST-2)
        bad_payloads = [
            b"{broken json",
            b"\xff\xfe\xfd",
            b'["not-an-object"]',
            json.dumps({"package": "endroll", "version": "2.0.0"}).encode("utf-8"),
            json.dumps({"package": "obs-widgets", "version": "v2.0.0"}).encode("utf-8"),
        ]
        for idx, raw in enumerate(bad_payloads):
            with self.subTest(idx=idx), tempfile.TemporaryDirectory() as tmp_bad:
                marker = os.path.join(tmp_bad, server_version.PACKAGE_MARKER_FILENAME)
                with open(marker, "wb") as fh:
                    fh.write(raw)
                self.assertEqual(server_version.resolve_install_mode(tmp_bad), "package")
                self.assertEqual(
                    server_version.resolve_app_version(tmp_bad),
                    server_version.DEFAULT_APP_VERSION,
                )

        # 3. シンボリックリンクのマーカーは拒否して source 扱い
        with tempfile.TemporaryDirectory() as tmp_sym:
            real_file = os.path.join(tmp_sym, "real.json")
            with open(real_file, "w", encoding="utf-8") as fh:
                json.dump({"package": "obs-widgets", "version": "3.0.0"}, fh)
            link_path = os.path.join(tmp_sym, server_version.PACKAGE_MARKER_FILENAME)
            try:
                os.symlink(real_file, link_path)
            except (AttributeError, NotImplementedError, OSError):
                return
            self.assertFalse(server_version.has_package_marker(tmp_sym))
            self.assertIsNone(server_version.read_package_marker(tmp_sym))
            self.assertEqual(server_version.resolve_install_mode(tmp_sym), "source")
            self.assertEqual(
                server_version.resolve_app_version(tmp_sym),
                server_version.DEFAULT_APP_VERSION,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
