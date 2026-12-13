#!/usr/bin/env python3
"""tools/ci_coverage_check.py の単体テスト (Issue #157)。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_coverage_check as ccc  # noqa: E402


class TestCiCoverageCheck(unittest.TestCase):
    def test_is_test_file_patterns(self):
        self.assertTrue(ccc.is_test_file("server/test_foo.py"))
        self.assertTrue(ccc.is_test_file("extensions/CubaseBridge/test/cubase_bridge_test.py"))
        self.assertTrue(ccc.is_test_file("ChatCanvas/test/blur.test.js"))
        self.assertTrue(ccc.is_test_file("CommentViewer/test/streamer-mode.spec.js"))
        self.assertTrue(ccc.is_test_file("widgets/foo_test.js"))
        self.assertTrue(ccc.is_test_file("widgets/test_bar.mjs"))

        self.assertFalse(ccc.is_test_file("server/handler.py"))
        self.assertFalse(ccc.is_test_file("tools/e2e_smoke.py"))
        self.assertFalse(ccc.is_test_file("ChatCanvas/js/blur.js"))
        self.assertFalse(ccc.is_test_file("README.md"))

    def test_production_repo_checks_yml_is_100_percent(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ccc.main(
                [
                    "--repo-root",
                    str(REPO_ROOT),
                    "--workflow",
                    ".github/workflows/checks.yml",
                    "--allowlist",
                    "tools/ci_coverage_allowlist.txt",
                    "--json",
                ]
            )
        self.assertEqual(rc, 0, msg=f"stdout={out.getvalue()} stderr={err.getvalue()}")
        data = json.loads(out.getvalue())
        self.assertTrue(data["ok"])
        self.assertGreater(data["total_tests"], 0)
        self.assertEqual(data["stale_allowlist"], [])
        self.assertEqual(data["allowlist_errors"], [])
        self.assertEqual(len(data["workflows"]), 1)
        wf = data["workflows"][0]
        self.assertEqual(wf["uncovered"], [])
        self.assertEqual(wf["coverage_pct"], 100.0)

    def test_uncovered_js_and_py_tests_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server").mkdir()
            (root / "widgets").mkdir()
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            wf = wf_dir / "checks.yml"
            wf.write_text(
                "\n".join(
                    [
                        "jobs:",
                        "  checks:",
                        "    steps:",
                        "      - name: Py tests",
                        "        run: python3 -m unittest discover -s server -p 'test_*.py'",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            discovered = [
                "server/test_a.py",
                "widgets/a.test.js",
                "tools/test_missing.py",
            ]
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=discovered,
            )
            self.assertFalse(report["ok"])
            wf_res = report["workflows"][0]
            self.assertEqual(wf_res["uncovered"], ["tools/test_missing.py", "widgets/a.test.js"])
            self.assertEqual(wf_res["covered_count"], 1)
            self.assertEqual(wf_res["required"], 3)

    def test_commented_out_commands_do_not_count_as_covered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "\n".join(
                    [
                        "jobs:",
                        "  checks:",
                        "    steps:",
                        "      # - run: node --test ChatCanvas/test/blur.test.js",
                        "      - name: JS",
                        "        run: |",
                        "          # mapfile -d '' js_tests < <(git ls-files -z '*.test.js')",
                        "          # node --test \"${js_tests[@]}\"",
                        "          echo noop",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=["ChatCanvas/test/blur.test.js"],
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["workflows"][0]["uncovered"], ["ChatCanvas/test/blur.test.js"])

    def test_dynamic_js_tests_and_negative_pathspec(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "\n".join(
                    [
                        "jobs:",
                        "  checks:",
                        "    steps:",
                        "      - name: JS unit tests",
                        "        run: |",
                        "          mapfile -d '' js_tests < <(git ls-files -z '*.test.js' ':!ChatCanvas/test/skip.test.js')",
                        "          if [ \"${#js_tests[@]}\" -gt 0 ]; then",
                        "            node --test \"${js_tests[@]}\"",
                        "          fi",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            discovered = [
                "ChatCanvas/test/blur.test.js",
                "ChatCanvas/test/skip.test.js",
                "CommentViewer/test/other.spec.js",
            ]
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=discovered,
            )
            self.assertFalse(report["ok"])
            self.assertEqual(
                report["workflows"][0]["uncovered"],
                ["ChatCanvas/test/skip.test.js", "CommentViewer/test/other.spec.js"],
            )

    def test_unittest_discover_requires_init_py_for_subdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg" / "sub_pkg").mkdir(parents=True)
            (root / "pkg" / "sub_pkg" / "__init__.py").write_text("", encoding="utf-8")
            (root / "pkg" / "plain_dir").mkdir(parents=True)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "jobs:\n  c:\n    steps:\n      - run: python3 -m unittest discover -s pkg -p 'test_*.py'\n",
                encoding="utf-8",
            )
            discovered = [
                "pkg/test_top.py",
                "pkg/sub_pkg/test_in_pkg.py",
                "pkg/plain_dir/test_not_pkg.py",
            ]
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=discovered,
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["workflows"][0]["uncovered"], ["pkg/plain_dir/test_not_pkg.py"])

    def test_direct_python_and_node_glob_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "\n".join(
                    [
                        "jobs:",
                        "  c:",
                        "    steps:",
                        "      - run: python3 ext/test/bridge_test.py",
                        "      - run: node --test ext/ctrl/*.test.js",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            discovered = [
                "ext/test/bridge_test.py",
                "ext/ctrl/a.test.js",
                "ext/ctrl/nested/b.test.js",
            ]
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=discovered,
            )
            self.assertFalse(report["ok"])
            # `*` は `/` を跨がないため nested は未カバーとして検出される
            self.assertEqual(report["workflows"][0]["uncovered"], ["ext/ctrl/nested/b.test.js"])

    def test_allowlist_valid_and_invalid_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "jobs:\n  c:\n    steps:\n      - run: python3 server/test_ok.py\n",
                encoding="utf-8",
            )
            allow = root / "allowlist.txt"
            allow.write_text(
                "# comment\nwidgets/manual.test.js  # requires real OBS browser\n",
                encoding="utf-8",
            )
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                allowlist_path=allow,
                discovered_tests=["server/test_ok.py", "widgets/manual.test.js"],
            )
            self.assertTrue(report["ok"])
            self.assertEqual(report["workflows"][0]["coverage_pct"], 100.0)
            self.assertEqual(report["workflows"][0]["raw_coverage_pct"], 50.0)
            self.assertEqual(report["workflows"][0]["allowlisted_count"], 1)

            # Stale allowlist entry must fail
            report_stale = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                allowlist_path=allow,
                discovered_tests=["server/test_ok.py"],
            )
            self.assertFalse(report_stale["ok"])
            self.assertEqual(report_stale["stale_allowlist"], ["widgets/manual.test.js"])

            # Missing reason / wildcard / path traversal / duplicate must fail
            bad_allow = root / "bad_allow.txt"
            bad_allow.write_text(
                "\n".join(
                    [
                        "widgets/no_reason.test.js",
                        "widgets/*.test.js  # wildcard forbidden",
                        "../escape.test.js  # traversal forbidden",
                        "widgets/dup.test.js  # first",
                        "widgets/dup.test.js  # second",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            entries, errors = ccc.load_allowlist(bad_allow)
            self.assertEqual(entries, {"widgets/dup.test.js": "first"})
            self.assertEqual(len(errors), 4)

    def test_missing_workflow_or_allowlist_returns_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc1 = ccc.main(["--repo-root", tmp, "--workflow", "nope.yml"])
            self.assertEqual(rc1, 2)

            wf = Path(tmp) / "checks.yml"
            wf.write_text("jobs: {}\n", encoding="utf-8")
            out2 = io.StringIO()
            err2 = io.StringIO()
            with redirect_stdout(out2), redirect_stderr(err2):
                rc2 = ccc.main(["--repo-root", tmp, "--workflow", "checks.yml", "--allowlist", "missing.txt"])
            self.assertEqual(rc2, 2)

    def test_non_glob_vs_glob_pathspec_matching(self):
        # 既定の非 glob pathspec では `test_*.js` はサブディレクトリの test_sub.js に一致しない
        self.assertTrue(ccc._match_git_ls_files_pattern("test_root.js", "test_*.js", is_glob=False))
        self.assertFalse(ccc._match_git_ls_files_pattern("widgets/test_sub.js", "test_*.js", is_glob=False))
        # 非 glob では `*` が `/` を跨ぐため test_dir/helper.js にも一致する（偽陽性の原因）
        self.assertTrue(ccc._match_git_ls_files_pattern("test_dir/helper.js", "test_*.js", is_glob=False))

        # `:(glob)` では `**/test_*.js` がルート・サブディレクトリ両方に一致し、test_dir/helper.js には一致しない
        self.assertTrue(ccc._match_git_ls_files_pattern("test_root.js", "**/test_*.js", is_glob=True))
        self.assertTrue(ccc._match_git_ls_files_pattern("widgets/test_sub.js", "**/test_*.js", is_glob=True))
        self.assertTrue(ccc._match_git_ls_files_pattern("a/b/c/test_sub.js", "**/test_*.js", is_glob=True))
        self.assertFalse(ccc._match_git_ls_files_pattern("test_dir/helper.js", "**/test_*.js", is_glob=True))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "non_glob.yml").write_text(
                "\n".join(
                    [
                        "jobs:",
                        "  c:",
                        "    steps:",
                        "      - run: |",
                        "          mapfile -d '' js_tests < <(git ls-files -z 'test_*.js')",
                        "          node --test \"${js_tests[@]}\"",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/non_glob.yml"],
                discovered_tests=["test_root.js", "widgets/test_sub.js"],
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["workflows"][0]["uncovered"], ["widgets/test_sub.js"])

    def test_extract_git_ls_files_patterns_with_parens_in_quotes(self):
        block = "\n".join(
            [
                "# git ls-files -z ':(glob)**/commented.test.js'",
                'echo "git ls-files -z \'*.ignored.js\'"',
                "mapfile -d '' js_tests < <(git ls-files -z \\",
                "  ':(glob)**/*.test.js' \":(glob)**/test_*.mjs\" \\",
                "  ':(exclude)ChatCanvas/test/skip.test.js' ':(exclude,glob)**/ignored_*.js') # trailing ) comment",
                'node --test "${js_tests[@]}"',
            ]
        )
        includes, excludes = ccc._extract_git_ls_files_patterns(block)
        self.assertEqual(
            includes,
            [
                ("**/*.test.js", True),
                ("**/test_*.mjs", True),
            ],
        )
        self.assertEqual(
            excludes,
            [
                ("ChatCanvas/test/skip.test.js", False),
                ("**/ignored_*.js", True),
            ],
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wf_dir = root / ".github" / "workflows"
            wf_dir.mkdir(parents=True)
            (wf_dir / "checks.yml").write_text(
                "jobs:\n  c:\n    steps:\n      - run: |\n"
                + "\n".join(f"          {line}" for line in block.splitlines())
                + "\n",
                encoding="utf-8",
            )
            discovered = [
                "ChatCanvas/test/ok.test.js",
                "ChatCanvas/test/skip.test.js",
                "sub/test_mod.mjs",
                "sub/ignored_case.test.js",
            ]
            report = ccc.evaluate_workflows(
                root,
                [".github/workflows/checks.yml"],
                discovered_tests=discovered,
            )
            self.assertFalse(report["ok"])
            self.assertEqual(
                report["workflows"][0]["uncovered"],
                ["ChatCanvas/test/skip.test.js", "sub/ignored_case.test.js"],
            )

    def test_production_checks_yml_covers_all_is_js_test_file_variants(self):
        variants = [
            "a.test.js",
            "nested/dir/a.test.js",
            "a.spec.js",
            "nested/dir/a.spec.js",
            "a_test.js",
            "nested/dir/a_test.js",
            "test_a.js",
            "nested/dir/test_a.js",
            "a.test.mjs",
            "nested/dir/a.test.mjs",
            "a.spec.mjs",
            "nested/dir/a.spec.mjs",
            "test_a.mjs",
            "nested/dir/test_a.mjs",
            "a.test.cjs",
            "nested/dir/a.test.cjs",
            "a.spec.cjs",
            "nested/dir/a.spec.cjs",
            "test_a.cjs",
            "nested/dir/test_a.cjs",
        ]
        for v in variants:
            self.assertTrue(ccc.is_js_test_file(v), msg=v)

        report = ccc.evaluate_workflows(
            REPO_ROOT,
            [".github/workflows/checks.yml"],
            discovered_tests=variants,
        )
        self.assertTrue(report["ok"], msg=report)
        wf = report["workflows"][0]
        self.assertEqual(wf["uncovered"], [])
        self.assertEqual(wf["coverage_pct"], 100.0)

        # 非テストファイル（test_dir/helper.js 等）が本番ワークフローの動的 JS パターンに偽陽性一致しないこと
        non_test = "test_dir/helper.js"
        self.assertFalse(ccc.is_js_test_file(non_test))
        wf_text = (REPO_ROOT / ".github/workflows/checks.yml").read_text(encoding="utf-8")
        for block in ccc.extract_run_blocks(wf_text):
            if "node --test" not in block:
                continue
            includes, _ = ccc._extract_git_ls_files_patterns(block)
            self.assertGreater(len(includes), 0)
            self.assertFalse(
                any(ccc._match_git_ls_files_pattern(non_test, pat, is_glob=is_glob) for pat, is_glob in includes),
                msg=f"checks.yml matched non-test {non_test}",
            )

    def test_real_git_ls_files_matches_evaluator(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, timeout=10)
            files = [
                "test_root.js",
                "sub/test_nested.js",
                "test_dir/helper.js",
                "sub/test_mod.mjs",
                "sub/test_mod.cjs",
            ]
            for rel in files:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("", encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", *files], check=True, timeout=10)

            for raw_spec in ("test_*.js", ":(glob)**/test_*.js", ":(glob)**/test_*.mjs", ":(glob)**/test_*.cjs"):
                res = subprocess.run(
                    ["git", "-C", str(root), "ls-files", "-z", raw_spec],
                    capture_output=True,
                    check=True,
                    timeout=10,
                )
                git_matched = sorted(
                    entry.decode("utf-8") for entry in res.stdout.split(b"\x00") if entry
                )
                _, is_glob, pat = ccc._parse_git_pathspec(raw_spec)
                eval_matched = sorted(
                    f for f in files if ccc._match_git_ls_files_pattern(f, pat, is_glob=is_glob)
                )
                self.assertEqual(eval_matched, git_matched, msg=f"spec={raw_spec}")


if __name__ == "__main__":
    unittest.main()
