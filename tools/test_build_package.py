#!/usr/bin/env python3
"""build_package.py のパッケージ別リリースノート抽出ロジックの単体テスト (Issue #25)。

実行:
    python3 -m unittest tools/test_build_package.py
"""

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_package  # noqa: E402


def _git(repo, *args):
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test-user",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test-user",
    })
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )


class TestPackageScopedReleaseNotes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        _git(self.repo, "init")

        # 初期状態 (obs-widgets-v0.1.0, endroll-v0.1.0)
        for rel in (
            "LICENSE",
            "README.md",
            "EndRoll/index.html",
            "EndRoll/README.md",
            "Admin/index.html",
            "ChatCanvas/overlay.html",
            "ChatCanvas/test/overlay.test.js",
            ".github/workflows/checks.yml",
        ):
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"init {rel}\n", encoding="utf-8")

        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "chore: initial commit")
        _git(self.repo, "tag", "obs-widgets-v0.1.0")
        _git(self.repo, "tag", "endroll-v0.1.0")

        # 無関係な変更 (checks.yml, LICENSE, exclude 対象)
        (self.repo / ".github/workflows/checks.yml").write_text("ci v2\n", encoding="utf-8")
        _git(self.repo, "add", ".github/workflows/checks.yml")
        _git(self.repo, "commit", "-m", "ci: run server unit tests")

        (self.repo / "LICENSE").write_text("license v2\n", encoding="utf-8")
        _git(self.repo, "add", "LICENSE")
        _git(self.repo, "commit", "-m", "docs: update LICENSE year")

        (self.repo / "ChatCanvas/test/overlay.test.js").write_text("test v2\n", encoding="utf-8")
        _git(self.repo, "add", "ChatCanvas/test/overlay.test.js")
        _git(self.repo, "commit", "-m", "test(chatcanvas): update excluded unit test")

        # obs-widgets 対象ファイルの変更 (Admin/index.html)
        (self.repo / "Admin/index.html").write_text("admin v2\n", encoding="utf-8")
        _git(self.repo, "add", "Admin/index.html")
        _git(self.repo, "commit", "-m", "fix(admin): update EndRoll guide")
        _git(self.repo, "tag", "obs-widgets-v0.1.1")
        _git(self.repo, "tag", "endroll-v0.1.1")

        self.mini_obs_spec = dict(
            build_package.PACKAGES["obs-widgets"],
            dirs=["Admin", "EndRoll", "ChatCanvas"],
            shared=[],
            extra=["README.md"],
            exclude=["ChatCanvas/test/"],
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_obs_widgets_release_notes_excludes_unrelated_and_excluded_commits(self):
        patched_packages = dict(build_package.PACKAGES, **{"obs-widgets": self.mini_obs_spec})
        with (
            mock.patch.object(build_package, "REPO", self.repo),
            mock.patch.dict(build_package.PACKAGES, patched_packages, clear=True),
        ):
            notes = build_package.render_release_notes(
                "obs-widgets",
                "0.1.1",
                repo="kuroyakov/OBS_Widgets",
                prev_tag="obs-widgets-v0.1.0",
                target="obs-widgets-v0.1.1",
            )
        self.assertIn("### 主な変更点（obs-widgets-v0.1.0 → obs-widgets-v0.1.1）", notes)
        self.assertIn("fix(admin): update EndRoll guide", notes)
        self.assertIn("obs-widgets-v0.1.1-win64.zip", notes)
        self.assertIn("obs-widgets-v0.1.1.zip", notes)
        self.assertIn("SHA256SUMS.txt", notes)
        self.assertIn("SHA256SUMS.txt.sig", notes)
        self.assertIn("obs_widgets_launcher.lua", notes)
        self.assertIn("既存 Releases", notes)
        self.assertIn(
            "**Full Changelog**: https://github.com/kuroyakov/OBS_Widgets/compare/obs-widgets-v0.1.0...obs-widgets-v0.1.1",
            notes,
        )
        self.assertNotIn("ci: run server unit tests", notes)
        self.assertNotIn("docs: update LICENSE year", notes)
        self.assertNotIn("update excluded unit test", notes)

    def test_endroll_zero_matching_commits_uses_fallback(self):
        with mock.patch.object(build_package, "REPO", self.repo):
            notes = build_package.render_release_notes(
                "endroll",
                "0.1.1",
                repo="kuroyakov/OBS_Widgets",
                prev_tag="endroll-v0.1.0",
                target="endroll-v0.1.1",
            )
        self.assertIn("### 主な変更点（endroll-v0.1.0 → endroll-v0.1.1）", notes)
        self.assertIn("このパッケージに含まれるファイルへの直接の変更はありません", notes)
        self.assertNotIn("fix(admin): update EndRoll guide", notes)
        self.assertNotIn("update excluded unit test", notes)

    def test_without_prev_tag_omits_changelog_section(self):
        with mock.patch.object(build_package, "REPO", self.repo):
            notes_obs = build_package.render_release_notes(
                "obs-widgets",
                "0.1.0",
                repo="kuroyakov/OBS_Widgets",
                prev_tag=None,
            )
            notes_er = build_package.render_release_notes(
                "endroll",
                "0.1.0",
                repo="kuroyakov/OBS_Widgets",
                prev_tag=None,
            )
        for notes in (notes_obs, notes_er):
            self.assertNotIn("### 主な変更点", notes)
            self.assertNotIn("Full Changelog", notes)
            self.assertIn("SHA256SUMS.txt", notes)


class TestDirectoryPrefixExclude(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        _git(self.repo, "init")
        for rel in (
            "LICENSE",
            "SampleWidget/index.html",
            "SampleWidget/test/unit.test.js",
            "SampleWidget/test/nested/helper.js",
        ):
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"init {rel}\n", encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "chore: initial commit")

    def tearDown(self):
        self.tmp.cleanup()

    def test_trailing_slash_prefix_excludes_matching_files(self):
        fake_packages = {
            "sample": {
                "dirs": ["SampleWidget"],
                "shared": [],
                "extra": [],
                "exclude": ["SampleWidget/test/"],
            }
        }
        with (
            mock.patch.object(build_package, "REPO", self.repo),
            mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
        ):
            items = build_package.collect("sample")
        arcs = {arc for _, arc in items}
        self.assertIn("SampleWidget/index.html", arcs)
        self.assertNotIn("SampleWidget/test/unit.test.js", arcs)
        self.assertNotIn("SampleWidget/test/nested/helper.js", arcs)

    def test_unmatched_trailing_slash_prefix_raises_value_error(self):
        fake_packages = {
            "sample": {
                "dirs": ["SampleWidget"],
                "shared": [],
                "extra": [],
                "exclude": ["SampleWidget/nonexistent/"],
            }
        }
        with (
            mock.patch.object(build_package, "REPO", self.repo),
            mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
        ):
            with self.assertRaises(ValueError):
                build_package.collect("sample")


def _make_fake_embed_zip(path: Path, entries: dict[str, bytes], *, date_time=(2026, 12, 8, 13, 54, 26)) -> str:
    """テスト用の疑似 Embeddable Python ZIP を生成し、その SHA256 を返す。"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=date_time)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            zf.writestr(info, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestObsWidgetsAndEmbedPython(unittest.TestCase):
    def test_default_manifest_matches_issue_158_pin(self):
        # 本番経路 (manifest_path=None) で既定マニフェスト定数を検証 (REVIEW_PITFALLS T7)
        manifest = build_package.load_embed_python_manifest()
        self.assertEqual(manifest["version"], "3.14.11")
        self.assertEqual(manifest["arch"], "amd64")
        self.assertEqual(manifest["platform"], "win64")
        self.assertEqual(manifest["filename"], "python-3.14.11-embed-amd64.zip")
        self.assertEqual(
            manifest["sha256"],
            "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964",
        )
        self.assertEqual(manifest["target_dir"], "python")
        self.assertTrue(manifest["url"].startswith("https://www.python.org/ftp/python/3.14.11/"))

    def test_obs_widgets_release_notes_lists_both_win64_and_standard_zips(self):
        notes = build_package.render_release_notes("obs-widgets", "1.2.3", repo="kuroyakov/OBS_Widgets")
        self.assertIn("obs-widgets-v1.2.3-win64.zip", notes)
        self.assertIn("obs-widgets-v1.2.3.zip", notes)
        self.assertIn("SHA256SUMS.txt", notes)
        self.assertIn("SHA256SUMS.txt.sig", notes)
        self.assertIn("obs_widgets_launcher.lua", notes)
        self.assertIn("Linux", notes)
        self.assertIn("python3 server.py", notes)
        self.assertIn("既存 Releases", notes)

    def test_list_and_deprecated_package_rejection_without_side_effects(self):
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc_list = build_package.main(["--list"])
        self.assertEqual(rc_list, 0)
        listed = [line.strip() for line in out_buf.getvalue().splitlines() if line.strip()]
        self.assertEqual(listed, ["obs-widgets", "endroll"])

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist"
            for bad_pkg in ("clock", "commentviewer", "pngtuber", "ticker", "twitch-audio-panner"):
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = build_package.main([bad_pkg, "1.0.0", "--out", str(out_dir)])
                self.assertEqual(rc, 2, f"deprecated package {bad_pkg} must exit 2")
                self.assertIn("unknown package", err_buf.getvalue())
            self.assertFalse(out_dir.exists(), "rejected builds must not create output dir or ZIP files")

            for bad_ver in ("1.0", "v1.0.0", "1.0.0-rc1", "../1.0.0", "１.０.０"):
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = build_package.main(["obs-widgets", bad_ver, "--out", str(out_dir)])
                self.assertEqual(rc, 2, f"invalid version {bad_ver} must exit 2")
            self.assertFalse(out_dir.exists(), "invalid version must not create output files")

    def test_manifest_validation_rejects_invalid_fields(self):
        base = {
            "version": "3.14.11",
            "arch": "amd64",
            "platform": "win64",
            "filename": "python-3.14.11-embed-amd64.zip",
            "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
            "sha256": "a" * 64,
            "target_dir": "python",
        }
        bad_cases = [
            {"url": "http://www.python.org/ftp/python/3.14.11/python.zip"},
            {"sha256": "not-a-sha256"},
            {"target_dir": "../escape"},
            {"target_dir": "sub/dir"},
            {"filename": "../python.zip"},
            {"platform": "WIN/64"},
            {"version": "latest"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for idx, patch in enumerate(bad_cases):
                with self.subTest(patch=patch):
                    cfg = dict(base, **patch)
                    mp = Path(tmp) / f"manifest_{idx}.json"
                    mp.write_text(json.dumps(cfg), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        build_package.load_embed_python_manifest(mp)

    def test_safe_extract_zip_blocks_zipslip_symlink_collisions_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. ../ ZipSlip (外側にファイルが作成されていないこともアサート)
            z_slip = root / "slip.zip"
            with zipfile.ZipFile(z_slip, "w") as zf:
                zf.writestr("../escaped.txt", b"boom")
            dest = root / "out_slip"
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_slip, dest)
            self.assertFalse((root / "escaped.txt").exists())

            # 2. バックスラッシュ ZipSlip
            z_bs = root / "bs.zip"
            with zipfile.ZipFile(z_bs, "w") as zf:
                zf.writestr("..\\escaped_bs.txt", b"boom")
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_bs, root / "out_bs")
            self.assertFalse((root / "escaped_bs.txt").exists())

            # 3. 絶対パス / Windows ドライブ文字
            for bad_name in ("/etc/passwd", "C:evil.exe", "D:/evil.exe"):
                z_abs = root / f"abs_{abs(hash(bad_name))}.zip"
                with zipfile.ZipFile(z_abs, "w") as zf:
                    zf.writestr(bad_name, b"x")
                with self.assertRaises(ValueError):
                    build_package.safe_extract_zip(z_abs, root / f"out_{abs(hash(bad_name))}")

            # 4. シンボリックリンクおよび特殊ファイル (FIFO)
            z_sym = root / "sym.zip"
            with zipfile.ZipFile(z_sym, "w") as zf:
                info = zipfile.ZipInfo("link.txt")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "/etc/passwd")
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_sym, root / "out_sym")

            z_fifo = root / "fifo.zip"
            with zipfile.ZipFile(z_fifo, "w") as zf:
                info = zipfile.ZipInfo("pipe.fifo")
                info.external_attr = (stat.S_IFIFO | 0o600) << 16
                zf.writestr(info, b"")
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_fifo, root / "out_fifo")

            # 4b. S_IFMT 未設定の permission のみエントリ (ZipFile.writestr 既定 0o600) は通常ファイルとして展開可能
            z_perm_only = root / "perm_only.zip"
            with zipfile.ZipFile(z_perm_only, "w") as zf:
                zf.writestr("plain.txt", b"hello")
            out_perm = root / "out_perm_only"
            self.assertEqual(build_package.safe_extract_zip(z_perm_only, out_perm), 1)
            self.assertEqual((out_perm / "plain.txt").read_bytes(), b"hello")

            # 5. 大文字小文字衝突 (Windows NTFS 対策)
            z_case = root / "case.zip"
            with zipfile.ZipFile(z_case, "w") as zf:
                zf.writestr("Python.exe", b"A")
                zf.writestr("python.exe", b"B")
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_case, root / "out_case")

            # 6. サイズ上限 (Zip Bomb 防御)
            z_bomb = root / "bomb.zip"
            _make_fake_embed_zip(z_bomb, {"python.exe": b"0" * 2048, "pythonw.exe": b"1"})
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_bomb, root / "out_bomb", max_bytes=1024)

            # 7. ファイル数上限
            z_many = root / "many.zip"
            _make_fake_embed_zip(z_many, {"a.txt": b"1", "b.txt": b"2", "c.txt": b"3"})
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(z_many, root / "out_many", max_files=2)

            # 8. 必須ファイル欠落 (pythonw.exe なし)
            z_missing = root / "missing.zip"
            _make_fake_embed_zip(z_missing, {"python.exe": b"exe"})
            with self.assertRaises(ValueError):
                build_package.safe_extract_zip(
                    z_missing,
                    root / "out_missing",
                    required_files=build_package.EMBED_PYTHON_REQUIRED_FILES,
                )

    def _make_mini_repo(self, repo: Path, *, extra_files: dict[str, str] | None = None):
        _git(repo, "init")
        files = {
            "LICENSE": "MIT License\n",
            "server.py": "print('server')\n",
            "Admin/index.html": "<html><body>Admin</body></html>\n",
            "shared/api-token.js": "// token\n",
        }
        if extra_files:
            files.update(extra_files)
        for rel, body in files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "chore: init mini repo")

    def test_embed_python_sha256_privacy_separation_and_determinism(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            self._make_mini_repo(repo)

            # Embeddable Python ZIP に PSF LICENSE.txt (メールアドレス含有) を含めても
            # privacy_scan 分離によりリポジトリ側がクリーンならビルド成功すること
            fake_psf_email = "psf-license" + "@" + "python.org"
            embed_entries = {
                "python.exe": b"MZ_FAKE_PYTHON",
                "pythonw.exe": b"MZ_FAKE_PYTHONW",
                "python314._pth": b"python314.zip\r\n.\r\n",
                "LICENSE.txt": f"Python Software Foundation\nContact: {fake_psf_email}\n".encode("utf-8"),
            }
            embed_zip_1 = root / "embed1.zip"
            embed_zip_2 = root / "embed2.zip"
            sha1 = _make_fake_embed_zip(embed_zip_1, embed_entries, date_time=(2026, 12, 8, 13, 54, 26))
            sha2 = _make_fake_embed_zip(embed_zip_2, embed_entries, date_time=(2026, 12, 9, 10, 0, 0))
            self.assertNotEqual(sha1, sha2)

            manifest1 = root / "manifest1.json"
            manifest2 = root / "manifest2.json"
            for mp, digest in ((manifest1, sha1), (manifest2, sha2)):
                mp.write_text(
                    json.dumps(
                        {
                            "version": "3.14.11",
                            "arch": "amd64",
                            "platform": "win64",
                            "filename": "python-3.14.11-embed-amd64.zip",
                            "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
                            "sha256": digest,
                            "target_dir": "python",
                        }
                    ),
                    encoding="utf-8",
                )

            fake_packages = {
                "obs-widgets": {
                    "dirs": ["Admin"],
                    "shared": "ALL",
                    "extra": ["server.py"],
                    "title": "OBS_Widgets",
                    "summary": "Unified",
                    "runtime": "Windows bundled",
                    "readme": "LICENSE",
                }
            }

            out1 = root / "out1"
            out2 = root / "out2"
            with (
                mock.patch.object(build_package, "REPO", repo),
                mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
            ):
                buf1 = io.StringIO()
                with redirect_stdout(buf1):
                    rc1 = build_package.main(
                        [
                            "obs-widgets",
                            "1.0.0",
                            "--out",
                            str(out1),
                            "--embed-python",
                            "--embed-python-manifest",
                            str(manifest1),
                            "--embed-python-zip",
                            str(embed_zip_1),
                        ]
                    )
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = build_package.main(
                        [
                            "obs-widgets",
                            "1.0.0",
                            "--out",
                            str(out2),
                            "--embed-python",
                            "--embed-python-manifest",
                            str(manifest2),
                            "--embed-python-zip",
                            str(embed_zip_2),
                        ]
                    )

            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            zip1 = out1 / "obs-widgets-v1.0.0-win64.zip"
            zip2 = out2 / "obs-widgets-v1.0.0-win64.zip"
            self.assertTrue(zip1.is_file())
            self.assertTrue(zip2.is_file())
            # 入力 Embeddable ZIP の mtime が異なっても出力 ZIP は完全一致 (決定論 ZIP)
            self.assertEqual(zip1.read_bytes(), zip2.read_bytes())

            with zipfile.ZipFile(zip1, "r") as zf:
                infos = zf.infolist()
                names = [i.filename for i in infos]
                self.assertEqual(names, sorted(names))
                self.assertIn("obs-widgets/python/pythonw.exe", names)
                self.assertIn("obs-widgets/python/LICENSE.txt", names)
                self.assertIn("obs-widgets/server.py", names)
                self.assertIn("obs-widgets/.obs-widgets-package.json", names)
                marker_data = json.loads(
                    zf.read("obs-widgets/.obs-widgets-package.json").decode("utf-8")
                )
                self.assertEqual(
                    marker_data,
                    {"package": "obs-widgets", "version": "1.0.0"},
                )
                for info in infos:
                    self.assertTrue(
                        info.filename.startswith("obs-widgets/"),
                        f"expected fixed root 'obs-widgets/', got {info.filename!r}",
                    )
                    self.assertEqual(info.date_time, build_package.FIXED_DATE)
                    self.assertEqual(info.create_system, 3)

            # 通常版 obs-widgets ZIP と standalone endroll ZIP のルート名・マーカー非混入を検証
            out_std = root / "out_std"
            repo_er = root / "repo_er"
            repo_er.mkdir()
            self._make_mini_repo(
                repo_er,
                extra_files={"EndRoll/index.html": "<html>EndRoll</html>\n"},
            )
            fake_both = dict(
                fake_packages,
                endroll={"dirs": ["EndRoll"], "shared": [], "extra": []},
            )
            with (
                mock.patch.object(build_package, "REPO", repo_er),
                mock.patch.dict(build_package.PACKAGES, fake_both, clear=True),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    build_package.main(["obs-widgets", "2.3.4", "--out", str(out_std)]),
                    0,
                )
                self.assertEqual(
                    build_package.main(["endroll", "0.1.2", "--out", str(out_std)]),
                    0,
                )
            std_zip = out_std / "obs-widgets-v2.3.4.zip"
            er_zip = out_std / "endroll-v0.1.2.zip"
            self.assertTrue(std_zip.is_file())
            self.assertTrue(er_zip.is_file())
            with zipfile.ZipFile(std_zip, "r") as zf_std:
                std_names = zf_std.namelist()
                self.assertTrue(all(n.startswith("obs-widgets/") for n in std_names))
                self.assertIn("obs-widgets/.obs-widgets-package.json", std_names)
                self.assertEqual(
                    json.loads(zf_std.read("obs-widgets/.obs-widgets-package.json").decode("utf-8")),
                    {"package": "obs-widgets", "version": "2.3.4"},
                )
            with zipfile.ZipFile(er_zip, "r") as zf_er:
                er_names = zf_er.namelist()
                self.assertTrue(all(n.startswith("endroll-v0.1.2/") for n in er_names))
                self.assertFalse(
                    any(n.endswith(".obs-widgets-package.json") for n in er_names),
                    "standalone endroll must not include obs-widgets package marker",
                )

            # SHA256 不一致時は失敗し、出力 ZIP を作成しないこと
            out_bad = root / "out_bad_sha"
            err_buf = io.StringIO()
            with (
                mock.patch.object(build_package, "REPO", repo),
                mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
                redirect_stderr(err_buf),
            ):
                rc_bad = build_package.main(
                    [
                        "obs-widgets",
                        "1.0.0",
                        "--out",
                        str(out_bad),
                        "--embed-python",
                        "--embed-python-manifest",
                        str(manifest1),
                        "--embed-python-zip",
                        str(embed_zip_2),
                    ]
                )
            self.assertEqual(rc_bad, 1)
            self.assertIn("SHA256 mismatch", err_buf.getvalue())
            self.assertFalse((out_bad / "obs-widgets-v1.0.0-win64.zip").exists())

            # --embed-python-zip 単体指定は exit 2 で拒否
            err_buf2 = io.StringIO()
            with (
                mock.patch.object(build_package, "REPO", repo),
                mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
                redirect_stderr(err_buf2),
            ):
                rc_flag = build_package.main(
                    [
                        "obs-widgets",
                        "1.0.0",
                        "--out",
                        str(root / "out_flag"),
                        "--embed-python-zip",
                        str(embed_zip_1),
                    ]
                )
            self.assertEqual(rc_flag, 2)
            self.assertFalse((root / "out_flag" / "obs-widgets-v1.0.0.zip").exists())

    def test_embed_python_rejects_repo_privacy_hit_and_target_dir_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            embed_zip = root / "embed.zip"
            sha = _make_fake_embed_zip(embed_zip, {"python.exe": b"P", "pythonw.exe": b"W"})
            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": "3.14.11",
                        "arch": "amd64",
                        "platform": "win64",
                        "filename": "python-3.14.11-embed-amd64.zip",
                        "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
                        "sha256": sha,
                        "target_dir": "python",
                    }
                ),
                encoding="utf-8",
            )

            # 1. リポジトリファイルに個人情報が含まれる場合は --embed-python でも失敗し ZIP 非生成
            repo_priv = root / "repo_priv"
            repo_priv.mkdir()
            fake_leak = "leak" + "@" + "example.com"
            self._make_mini_repo(repo_priv, extra_files={"Admin/leak.txt": f"{fake_leak}\n"})
            fake_packages = {
                "obs-widgets": {
                    "dirs": ["Admin"],
                    "shared": "ALL",
                    "extra": ["server.py"],
                }
            }
            out_priv = root / "out_priv"
            err_priv = io.StringIO()
            with (
                mock.patch.object(build_package, "REPO", repo_priv),
                mock.patch.dict(build_package.PACKAGES, fake_packages, clear=True),
                redirect_stderr(err_priv),
            ):
                rc_priv = build_package.main(
                    [
                        "obs-widgets",
                        "1.0.0",
                        "--out",
                        str(out_priv),
                        "--embed-python",
                        "--embed-python-manifest",
                        str(manifest),
                        "--embed-python-zip",
                        str(embed_zip),
                    ]
                )
            self.assertEqual(rc_priv, 1)
            self.assertIn("privacy scan FAILED", err_priv.getvalue())
            self.assertFalse((out_priv / "obs-widgets-v1.0.0-win64.zip").exists())

            # 2. リポジトリ内に python/ 配下のファイルがある場合は衝突として拒否
            repo_col = root / "repo_col"
            repo_col.mkdir()
            self._make_mini_repo(repo_col, extra_files={"python/sneak.txt": "sneak\n"})
            fake_packages_col = {
                "obs-widgets": {
                    "dirs": ["Admin", "python"],
                    "shared": "ALL",
                    "extra": ["server.py"],
                }
            }
            out_col = root / "out_col"
            err_col = io.StringIO()
            with (
                mock.patch.object(build_package, "REPO", repo_col),
                mock.patch.dict(build_package.PACKAGES, fake_packages_col, clear=True),
                redirect_stderr(err_col),
            ):
                rc_col = build_package.main(
                    [
                        "obs-widgets",
                        "1.0.0",
                        "--out",
                        str(out_col),
                        "--embed-python",
                        "--embed-python-manifest",
                        str(manifest),
                        "--embed-python-zip",
                        str(embed_zip),
                    ]
                )
            self.assertEqual(rc_col, 2)
            self.assertIn("collide", err_col.getvalue())
            self.assertFalse((out_col / "obs-widgets-v1.0.0-win64.zip").exists())

            # 3. server.py を含まないパッケージへ --embed-python は拒否
            fake_packages_nosrv = {
                "clock": {
                    "dirs": ["Admin"],
                    "shared": [],
                    "extra": [],
                }
            }
            out_nosrv = root / "out_nosrv"
            err_nosrv = io.StringIO()
            with (
                mock.patch.object(build_package, "REPO", repo_col),
                mock.patch.dict(build_package.PACKAGES, fake_packages_nosrv, clear=True),
                redirect_stderr(err_nosrv),
            ):
                rc_nosrv = build_package.main(
                    [
                        "clock",
                        "1.0.0",
                        "--out",
                        str(out_nosrv),
                        "--embed-python",
                        "--embed-python-manifest",
                        str(manifest),
                        "--embed-python-zip",
                        str(embed_zip),
                    ]
                )
            self.assertEqual(rc_nosrv, 2)
            self.assertFalse((out_nosrv / "clock-v1.0.0-win64.zip").exists())

    def test_fetch_and_verify_embed_python_https_download_and_redirect_guards(self):
        payload = b"PK_FAKE_EMBED_PYTHON_ARCHIVE_BYTES"
        good_sha = hashlib.sha256(payload).hexdigest()
        manifest = {
            "version": "3.14.11",
            "arch": "amd64",
            "platform": "win64",
            "filename": "python-3.14.11-embed-amd64.zip",
            "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
            "sha256": good_sha,
            "target_dir": "python",
        }

        class FakeResponse:
            def __init__(self, data: bytes, final_url: str):
                self._buf = io.BytesIO(data)
                self._final_url = final_url

            def read(self, n=-1):
                return self._buf.read(n)

            def geturl(self):
                return self._final_url

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)

            # 1. 正常ダウンロード + SHA256 一致
            fake_opener = mock.Mock()
            fake_opener.open.return_value = FakeResponse(payload, manifest["url"])
            with mock.patch.object(build_package.urllib.request, "build_opener", return_value=fake_opener):
                dl_path = build_package.fetch_and_verify_embed_python(manifest, work)
            self.assertTrue(dl_path.is_file())
            self.assertEqual(dl_path.read_bytes(), payload)

            # 2. SHA256 不一致時は例外を出しダウンロードファイルを削除すること
            work_bad_sha = work / "bad_sha"
            work_bad_sha.mkdir()
            fake_opener.open.return_value = FakeResponse(b"tampered", manifest["url"])
            with mock.patch.object(build_package.urllib.request, "build_opener", return_value=fake_opener):
                with self.assertRaises(ValueError):
                    build_package.fetch_and_verify_embed_python(manifest, work_bad_sha)
            self.assertFalse((work_bad_sha / manifest["filename"]).exists())

            # 3. サイズ上限超過時は例外を出し途中ファイルを削除すること
            work_big = work / "too_big"
            work_big.mkdir()
            fake_opener.open.return_value = FakeResponse(b"x" * 256, manifest["url"])
            with mock.patch.object(build_package.urllib.request, "build_opener", return_value=fake_opener):
                with self.assertRaises(ValueError):
                    build_package.fetch_and_verify_embed_python(
                        manifest, work_big, max_download_bytes=64
                    )
            self.assertFalse((work_big / manifest["filename"]).exists())

            # 4. 非 HTTPS リダイレクトを事前遮断すること
            handler = build_package._HttpsOnlyRedirectHandler()
            req = urllib.request.Request(manifest["url"])
            for bad_target in (
                "http://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
                "file:///etc/passwd",
            ):
                with self.assertRaises(ValueError):
                    handler.redirect_request(req, None, 302, "Found", {}, bad_target)

            # HTTPS リダイレクト先は許可されること
            redirected = handler.redirect_request(
                req,
                None,
                302,
                "Found",
                {},
                "https://cdn.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
            )
            self.assertEqual(
                redirected.full_url,
                "https://cdn.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
            )

    def test_cross_os_crlf_prevention_in_gitattributes_and_workflows(self):
        repo_root = build_package.REPO
        gitattributes = repo_root / ".gitattributes"
        self.assertTrue(gitattributes.is_file(), ".gitattributes must exist to prevent Windows CRLF drift")
        attr_text = gitattributes.read_text(encoding="utf-8")
        self.assertIn("eol=lf", attr_text)

        for wf_rel in (".github/workflows/release.yml", ".github/workflows/checks.yml"):
            wf_text = (repo_root / wf_rel).read_text(encoding="utf-8")
            win_idx = wf_text.find("runs-on: windows-latest")
            self.assertNotEqual(win_idx, -1, f"{wf_rel} missing windows-latest job")
            win_section = wf_text[win_idx:]
            autocrlf_idx = win_section.find("core.autocrlf false")
            checkout_idx = win_section.find("actions/checkout@")
            self.assertNotEqual(autocrlf_idx, -1, f"{wf_rel} windows job must disable core.autocrlf")
            self.assertLess(
                autocrlf_idx,
                checkout_idx,
                f"{wf_rel} must disable core.autocrlf before actions/checkout",
            )

    def test_obs_widgets_includes_phase2_updater_modules_and_excludes_tests(self):
        items = dict(build_package.collect("obs-widgets"))
        self.assertIn("server/ed25519.py", items)
        self.assertIn("server/updater.py", items)
        self.assertIn("server/updater_apply.py", items)
        self.assertIn("Admin/js/updater-core.js", items)
        self.assertNotIn("Admin/test/updater.test.js", items)
        self.assertNotIn("server/test_ed25519.py", items)
        self.assertNotIn("server/test_updater.py", items)
        self.assertNotIn("server/test_updater_apply.py", items)
        self.assertNotIn("tools/sign_release.py", items)

    def test_obs_widgets_zip_contains_ed25519_verifier_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "dist"
            with redirect_stdout(io.StringIO()):
                rc = build_package.main(["obs-widgets", "1.4.0", "--out", str(out_dir)])
            self.assertEqual(rc, 0)
            zp = out_dir / "obs-widgets-v1.4.0.zip"
            self.assertTrue(zp.is_file())
            with zipfile.ZipFile(zp, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("obs-widgets/server/ed25519.py", names)
            self.assertNotIn("obs-widgets/server/test_ed25519.py", names)
            self.assertNotIn("obs-widgets/tools/sign_release.py", names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
