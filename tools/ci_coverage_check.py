#!/usr/bin/env python3
"""CI テスト網羅率検証ゲート (Issue #157)。

リポジトリ内で git 管理されているテストファイル（Python / JS）を列挙し、
指定された GitHub Actions ワークフローが（allowlist の正当な例外を除き）
100% すべてを実行対象に含めていることを検証する。

Usage:
  python3 tools/ci_coverage_check.py
  python3 tools/ci_coverage_check.py --workflow .github/workflows/checks.yml \\
      --allowlist tools/ci_coverage_allowlist.txt
  python3 tools/ci_coverage_check.py --json
"""

from __future__ import annotations

import argparse
import fnmatch
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
from typing import Dict, Iterable, List, Sequence, Set, Tuple

DEFAULT_WORKFLOW = ".github/workflows/checks.yml"
GIT_TIMEOUT_SECONDS = 10

_JS_TEST_SUFFIXES = (
    ".test.js",
    ".spec.js",
    "_test.js",
    ".test.mjs",
    ".spec.mjs",
    ".test.cjs",
    ".spec.cjs",
)
_JS_EXTENSIONS = (".js", ".mjs", ".cjs")
_RUN_KEY_RE = re.compile(r"^(\s*)(?:-\s+)?run\s*:\s*(.*)$")


def is_python_test_file(rel_path: str) -> bool:
    name = PurePosixPath(rel_path).name
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith("_test.py")


def is_js_test_file(rel_path: str) -> bool:
    name = PurePosixPath(rel_path).name
    if name.endswith(_JS_TEST_SUFFIXES):
        return True
    return name.startswith("test_") and name.endswith(_JS_EXTENSIONS)


def is_test_file(rel_path: str) -> bool:
    return is_python_test_file(rel_path) or is_js_test_file(rel_path)


def discover_test_files(repo_root: Path) -> List[str]:
    """git 管理下のテストファイル一覧（POSIX 相対パス・ソート済み）を返す。"""
    result = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        capture_output=True,
        timeout=GIT_TIMEOUT_SECONDS,
        check=True,
    )
    raw_entries = result.stdout.split(b"\x00")
    tests: List[str] = []
    for raw in raw_entries:
        if not raw:
            continue
        rel = raw.decode("utf-8", errors="surrogateescape")
        if is_test_file(rel):
            tests.append(rel)
    tests.sort()
    return tests


def load_allowlist(allowlist_path: Path) -> Tuple[Dict[str, str], List[str]]:
    """allowlist を読み込み (entries, errors) を返す。"""
    entries: Dict[str, str] = {}
    errors: List[str] = []
    text = allowlist_path.read_text(encoding="utf-8")
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "#" not in raw_line:
            errors.append(f"{allowlist_path}:{lineno}: reason comment ('# ...') is required")
            continue
        path_part, reason_part = raw_line.split("#", 1)
        rel = path_part.strip()
        reason = reason_part.strip()
        if not rel:
            errors.append(f"{allowlist_path}:{lineno}: empty path")
            continue
        if not reason:
            errors.append(f"{allowlist_path}:{lineno}: empty reason comment for '{rel}'")
            continue
        if rel.startswith("/") or "\\" in rel or ".." in PurePosixPath(rel).parts:
            errors.append(f"{allowlist_path}:{lineno}: invalid relative path '{rel}'")
            continue
        if any(ch in rel for ch in ("*", "?", "[")):
            errors.append(f"{allowlist_path}:{lineno}: wildcards are not allowed in allowlist ('{rel}')")
            continue
        norm = str(PurePosixPath(rel))
        if norm in entries:
            errors.append(f"{allowlist_path}:{lineno}: duplicate allowlist entry '{norm}'")
            continue
        entries[norm] = reason
    return entries, errors


def extract_run_blocks(workflow_text: str) -> List[str]:
    """GitHub Actions YAML からステップの run: ブロック文字列を抽出する。"""
    lines = workflow_text.splitlines()
    blocks: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        match = _RUN_KEY_RE.match(line)
        if not match:
            i += 1
            continue
        key_indent = len(match.group(1))
        rest = match.group(2).strip()
        # ブロックの本体インデント基準: `- run:` の場合は `run:` 位置基準でも
        # ステップ直下のキーと同じ深さ以下で終了する。
        if re.match(r"^[|>][+-]?\d*(?:\s+#.*)?$", rest):
            block_lines: List[str] = []
            i += 1
            content_indent: int | None = None
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    block_lines.append("")
                    i += 1
                    continue
                cur_indent = len(cur) - len(cur.lstrip(" "))
                if content_indent is None:
                    if cur_indent <= key_indent:
                        break
                    content_indent = cur_indent
                elif cur_indent < content_indent:
                    break
                block_lines.append(cur[content_indent:])
                i += 1
            blocks.append("\n".join(block_lines))
        else:
            # 単一行 run:
            val = rest
            if (len(val) >= 2) and (val[0] == val[-1]) and val[0] in ("'", '"'):
                val = val[1:-1]
            blocks.append(val)
            i += 1
    return blocks


def _join_continued_lines(script: str) -> List[str]:
    """バックスラッシュ継続行を結合して行リストを返す。"""
    logical: List[str] = []
    buf = ""
    for raw in script.splitlines():
        if buf:
            buf += raw.lstrip()
        else:
            buf = raw
        if buf.endswith("\\") and not buf.endswith("\\\\"):
            buf = buf[:-1]
            continue
        logical.append(buf)
        buf = ""
    if buf:
        logical.append(buf)
    return logical


def _split_shell_statements(line: str) -> List[str]:
    """1 行のシェル文をコメント除去しつつ `;` / `&&` / `||` で分割する。"""
    stmts: List[str] = []
    cur: List[str] = []
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                cur.append(line[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or line[i - 1].isspace()):
            break
        if ch == ";":
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
            i += 1
            continue
        if ch in ("&", "|") and i + 1 < n and line[i + 1] == ch:
            s = "".join(cur).strip()
            if s:
                stmts.append(s)
            cur = []
            i += 2
            continue
        cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _safe_shlex_split(text: str) -> List[str]:
    try:
        return shlex.split(text, comments=True, posix=True)
    except ValueError:
        return text.split()


def _normalize_rel_path(path_str: str) -> str:
    cleaned = path_str.strip()
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return str(PurePosixPath(cleaned))


def _is_under_unittest_discover(
    test_path: str,
    start_dir: str,
    pattern: str,
    repo_root: Path,
) -> bool:
    p = PurePosixPath(test_path)
    if not fnmatch.fnmatchcase(p.name, pattern):
        return False
    norm_start = _normalize_rel_path(start_dir)
    if norm_start in ("", "."):
        rel_parts = p.parts
        base_dir = repo_root
    else:
        start_parts = PurePosixPath(norm_start).parts
        if p.parts[: len(start_parts)] != start_parts:
            return False
        rel_parts = p.parts[len(start_parts) :]
        base_dir = repo_root / Path(*start_parts)
    if len(rel_parts) == 0:
        return False
    # unittest discover は start_dir 直下、または __init__.py を持つサブパッケージ内のみ探索する。
    cur = base_dir
    for subdir in rel_parts[:-1]:
        cur = cur / subdir
        if not (cur / "__init__.py").is_file():
            return False
    return True


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """シェル glob を正規表現へ変換する（`*` は `/` を跨がない、`/**/` は 0 段以上）。"""
    norm = _normalize_rel_path(pattern)
    i = 0
    n = len(norm)
    out = ["^"]
    while i < n:
        if norm[i : i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif norm[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif norm[i] == "*":
            out.append("[^/]*")
            i += 1
        elif norm[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(norm[i]))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def _parse_git_pathspec(token: str) -> Tuple[bool, bool, str]:
    """git pathspec を (is_exclude, is_glob, pattern) へ分解する。"""
    if token.startswith(":("):
        close_idx = token.find(")")
        if close_idx != -1:
            magic_part = token[2:close_idx]
            pattern = token[close_idx + 1 :]
            magics = {m.strip() for m in magic_part.split(",") if m.strip()}
            return ("exclude" in magics, "glob" in magics, pattern)
    if token.startswith(":!") or token.startswith(":^"):
        return (True, False, token[2:])
    if token.startswith(":/"):
        return (False, False, token[2:])
    return (False, False, token)


def _match_git_ls_files_pattern(
    test_path: str,
    pattern: str,
    *,
    is_glob: bool = False,
) -> bool:
    """git ls-files の pathspec に一致するか判定する。

    - is_glob=True (`:(glob)`): `*`/`?` は `/` を跨がず、`**/` で 0 段以上のディレクトリに一致する。
    - is_glob=False (既定の git pathspec): リポジトリルートからのフル相対パスに対して
      ディレクトリプレフィックスまたは wildmatch (`*`/`?` は `/` も含む) で判定する。
      ベースネーム一致にはしない（例: `test_*.js` は `subdir/test_a.js` に一致しない）。
    """
    if pattern.startswith(":("):
        _, parsed_glob, parsed_pat = _parse_git_pathspec(pattern)
        is_glob = is_glob or parsed_glob
        pattern = parsed_pat
    norm = _normalize_rel_path(pattern)
    if not norm or norm == ".":
        return True
    has_wild = any(ch in norm for ch in ("*", "?", "["))
    if not has_wild:
        return test_path == norm or test_path.startswith(norm.rstrip("/") + "/")
    if is_glob:
        return bool(_glob_to_regex(norm).match(test_path))
    return fnmatch.fnmatchcase(test_path, norm)


_GIT_LS_FILES_HEAD_RE = re.compile(r"git\s+ls-files(?=$|[\s);&|])")


def _scan_git_ls_files_arg_strings(line: str) -> List[str]:
    """1 論理行からクォート・エスケープ・コメントを追跡しつつ `git ls-files` の引数部を抽出する。"""
    results: List[str] = []
    n = len(line)
    i = 0
    quote: str | None = None
    while i < n:
        ch = line[i]
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "#" and (i == 0 or line[i - 1].isspace()):
            break
        if ch == "g" and (i == 0 or line[i - 1] in (" ", "\t", "(", ";", "&", "|")):
            m = _GIT_LS_FILES_HEAD_RE.match(line, i)
            if m is not None:
                i = m.end()
                arg_start = i
                arg_quote: str | None = None
                paren_depth = 0
                while i < n:
                    c = line[i]
                    if arg_quote is not None:
                        if arg_quote == '"' and c == "\\" and i + 1 < n:
                            i += 2
                            continue
                        if c == arg_quote:
                            arg_quote = None
                        i += 1
                        continue
                    if c == "\\" and i + 1 < n:
                        i += 2
                        continue
                    if c in ("'", '"'):
                        arg_quote = c
                        i += 1
                        continue
                    if c == "#" and (i == arg_start or line[i - 1].isspace()):
                        break
                    if c == "(":
                        paren_depth += 1
                        i += 1
                        continue
                    if c == ")":
                        if paren_depth == 0:
                            break
                        paren_depth -= 1
                        i += 1
                        continue
                    if c in (";", "&", "|"):
                        break
                    i += 1
                results.append(line[arg_start:i])
                continue
        i += 1
    return results


def _extract_git_ls_files_patterns(
    block: str,
) -> Tuple[List[Tuple[str, bool]], List[Tuple[str, bool]]]:
    """run: ブロック内の git ls-files に渡された (include, exclude) の (pattern, is_glob) 群を抽出する。"""
    includes: List[Tuple[str, bool]] = []
    excludes: List[Tuple[str, bool]] = []
    for logical in _join_continued_lines(block):
        if logical.lstrip().startswith("#"):
            continue
        for arg_str in _scan_git_ls_files_arg_strings(logical):
            tokens = _safe_shlex_split(arg_str)
            after_dd = False
            for tok in tokens:
                if not after_dd and tok == "--":
                    after_dd = True
                    continue
                if not after_dd and tok.startswith("-"):
                    continue
                if not tok:
                    continue
                is_exclude, is_glob, pat = _parse_git_pathspec(tok)
                if not pat:
                    continue
                if is_exclude:
                    excludes.append((pat, is_glob))
                else:
                    includes.append((pat, is_glob))
    return includes, excludes


def compute_covered_tests(
    run_blocks: Sequence[str],
    discovered_tests: Sequence[str],
    repo_root: Path,
) -> Set[str]:
    """run: ブロック群から CI で実行されるテストファイル集合を算出する。"""
    discovered_set = set(discovered_tests)
    js_tests = [t for t in discovered_tests if is_js_test_file(t)]
    py_tests = [t for t in discovered_tests if is_python_test_file(t)]
    covered: Set[str] = set()

    for block in run_blocks:
        has_dynamic_node_test = False
        for logical_line in _join_continued_lines(block):
            for stmt in _split_shell_statements(logical_line):
                tokens = _safe_shlex_split(stmt)
                if not tokens:
                    continue
                # 先頭の env 代入 (FOO=bar ...) や bash 制御語 (if/then/do/else) を読み飛ばす。
                idx = 0
                while idx < len(tokens) and (
                    tokens[idx] in ("if", "then", "do", "else", "elif", "!")
                    or ("=" in tokens[idx] and not tokens[idx].startswith("-"))
                ):
                    idx += 1
                tokens = tokens[idx:]
                if not tokens:
                    continue

                cmd = PurePosixPath(tokens[0]).name

                # 1) Python unittest / 直接実行
                if cmd in ("python", "python3"):
                    py_idx = 1
                    while py_idx < len(tokens) and tokens[py_idx] == "-u":
                        py_idx += 1
                    if len(tokens) >= py_idx + 3 and tokens[py_idx] == "-m" and tokens[py_idx + 1] == "unittest":
                        sub = tokens[py_idx + 2 :]
                        if sub and sub[0] == "discover":
                            start_dir = "."
                            pattern = "test*.py"
                            j = 1
                            while j < len(sub):
                                opt = sub[j]
                                if opt in ("-s", "--start-directory") and j + 1 < len(sub):
                                    start_dir = sub[j + 1]
                                    j += 2
                                elif opt.startswith("--start-directory="):
                                    start_dir = opt.split("=", 1)[1]
                                    j += 1
                                elif opt in ("-p", "--pattern") and j + 1 < len(sub):
                                    pattern = sub[j + 1]
                                    j += 2
                                elif opt.startswith("--pattern="):
                                    pattern = opt.split("=", 1)[1]
                                    j += 1
                                else:
                                    j += 1
                            for t in py_tests:
                                if _is_under_unittest_discover(t, start_dir, pattern, repo_root):
                                    covered.add(t)
                        else:
                            for arg in sub:
                                if arg.startswith("-"):
                                    continue
                                candidate = _normalize_rel_path(arg)
                                if candidate in discovered_set:
                                    covered.add(candidate)
                                else:
                                    mod_path = arg.replace(".", "/") + ".py"
                                    if mod_path in discovered_set:
                                        covered.add(mod_path)
                    elif len(tokens) >= 2 and not tokens[1].startswith("-"):
                        candidate = _normalize_rel_path(tokens[1])
                        if candidate in discovered_set:
                            covered.add(candidate)

                # 2) Node test runner (`node --test ...`)
                elif cmd == "node" and "--test" in tokens[1:]:
                    j = 1
                    positional: List[str] = []
                    while j < len(tokens):
                        tok = tokens[j]
                        if tok == "--test":
                            j += 1
                            continue
                        if tok.startswith("-"):
                            # 値を取る代表的オプションの次トークンをスキップ
                            if tok in ("-r", "--require", "--import", "--test-reporter", "--test-name-pattern") and j + 1 < len(tokens):
                                j += 2
                            else:
                                j += 1
                            continue
                        positional.append(tok)
                        j += 1
                    for arg in positional:
                        if "$" in arg:
                            has_dynamic_node_test = True
                            continue
                        norm = _normalize_rel_path(arg)
                        if any(ch in norm for ch in ("*", "?", "[")):
                            regex = _glob_to_regex(norm)
                            for t in js_tests:
                                if regex.match(t):
                                    covered.add(t)
                        elif norm in discovered_set:
                            covered.add(norm)

        # 3) 同一 run: ブロック内で `git ls-files` と動的 `node --test` が組み合わされている場合
        if has_dynamic_node_test:
            includes, excludes = _extract_git_ls_files_patterns(block)
            for t in js_tests:
                if any(
                    _match_git_ls_files_pattern(t, pat, is_glob=is_glob)
                    for pat, is_glob in includes
                ) and not any(
                    _match_git_ls_files_pattern(t, pat, is_glob=is_glob)
                    for pat, is_glob in excludes
                ):
                    covered.add(t)

    return covered


def evaluate_workflows(
    repo_root: Path,
    workflow_paths: Sequence[str],
    allowlist_path: Path | None = None,
    discovered_tests: Sequence[str] | None = None,
) -> Dict[str, object]:
    """全ワークフローのテスト網羅率を評価し、結果辞書を返す。"""
    tests = list(discovered_tests) if discovered_tests is not None else discover_test_files(repo_root)
    test_set = set(tests)

    allowlist: Dict[str, str] = {}
    allowlist_errors: List[str] = []
    if allowlist_path is not None:
        allowlist, allowlist_errors = load_allowlist(allowlist_path)

    stale_allowlist = sorted(p for p in allowlist if p not in test_set)
    required_set = test_set - set(allowlist.keys())

    workflow_results = []
    all_ok = (not allowlist_errors) and (not stale_allowlist)

    for wf_rel in workflow_paths:
        wf_file = Path(wf_rel)
        if not wf_file.is_absolute():
            wf_file = repo_root / wf_file
        wf_text = wf_file.read_text(encoding="utf-8")
        run_blocks = extract_run_blocks(wf_text)
        covered = compute_covered_tests(run_blocks, tests, repo_root)
        covered_required = covered & required_set
        uncovered = sorted(required_set - covered)

        total = len(tests)
        required_count = len(required_set)
        covered_req_count = len(covered_required)
        coverage_pct = 100.0 if required_count == 0 else round(covered_req_count / required_count * 100.0, 2)
        raw_coverage_pct = 100.0 if total == 0 else round(len(covered & test_set) / total * 100.0, 2)

        wf_ok = len(uncovered) == 0
        if not wf_ok:
            all_ok = False
        workflow_results.append(
            {
                "workflow": wf_rel,
                "ok": wf_ok,
                "total": total,
                "required": required_count,
                "allowlisted_count": len(test_set & set(allowlist.keys())),
                "covered_count": covered_req_count,
                "uncovered_count": len(uncovered),
                "coverage_pct": coverage_pct,
                "raw_coverage_pct": raw_coverage_pct,
                "uncovered": uncovered,
            }
        )

    return {
        "ok": all_ok,
        "total_tests": len(tests),
        "allowlisted": allowlist,
        "allowlist_errors": allowlist_errors,
        "stale_allowlist": stale_allowlist,
        "workflows": workflow_results,
    }


def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify 100% CI test coverage.")
    parser.add_argument(
        "--workflow",
        action="append",
        dest="workflows",
        help=f"Workflow YAML path relative to repo root (repeatable; default: {DEFAULT_WORKFLOW})",
    )
    parser.add_argument(
        "--allowlist",
        default=None,
        help="Optional allowlist file path relative to repo root",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repository root directory (default: parent of tools/)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON summary",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    repo_root = (
        Path(args.repo_root).resolve()
        if args.repo_root
        else Path(__file__).resolve().parent.parent
    )
    workflows = args.workflows or [DEFAULT_WORKFLOW]

    allowlist_path: Path | None = None
    if args.allowlist:
        p = Path(args.allowlist)
        allowlist_path = p if p.is_absolute() else (repo_root / p)
        if not allowlist_path.is_file():
            print(f"ERROR: allowlist not found: {allowlist_path}", file=sys.stderr)
            return 2

    for wf in workflows:
        p = Path(wf)
        wf_abs = p if p.is_absolute() else (repo_root / p)
        if not wf_abs.is_file():
            print(f"ERROR: workflow not found: {wf_abs}", file=sys.stderr)
            return 2

    try:
        report = evaluate_workflows(repo_root, workflows, allowlist_path=allowlist_path)
    except (subprocess.SubprocessError, OSError) as exc:
        print(f"ERROR: failed to evaluate CI coverage: {exc}", file=sys.stderr)
        return 2

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for err in report["allowlist_errors"]:
            print(f"[FAIL] allowlist error: {err}", file=sys.stderr)
        for stale in report["stale_allowlist"]:
            print(f"[FAIL] stale allowlist entry (not a tracked test file): {stale}", file=sys.stderr)
        for wf in report["workflows"]:
            status = "OK" if wf["ok"] else "FAIL"
            print(
                f"[{status}] {wf['workflow']}: "
                f"{wf['covered_count']}/{wf['required']} covered "
                f"({wf['coverage_pct']}%, allowlisted: {wf['allowlisted_count']})"
            )
            if wf["uncovered"]:
                print("  Uncovered test files:")
                for u in wf["uncovered"]:
                    print(f"    - {u}")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
