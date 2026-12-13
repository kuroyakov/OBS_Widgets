#!/usr/bin/env python3
"""tools/ci_coverage_check.py の単体テスト (Issue #157)。"""

from __future__ import annotations

import io
import json
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()
