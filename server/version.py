"""アプリ本体バージョン単一正本および配布パッケージ判定ヘルパー (Issue #231 Phase 1)。

- リポジトリ上の単一正本バージョンは `DEFAULT_APP_VERSION` で定義する。
- `tools/build_package.py` が統合パッケージ `obs-widgets` をビルドする際、
  展開ルート直下に `.obs-widgets-package.json`（パッケージマーカー）を生成する。
- `.git`（ディレクトリまたは submodule ファイル）が存在する場合は常に開発／運用作業ツリー
  (`install_mode == "dev"`) とみなし、マーカーが誤混入していても開発環境保護を優先する。
- `.git` が不在かつ `.obs-widgets-package.json`（シンボリックリンクでない通常ファイル）が
  存在する場合のみ公式配布パッケージ (`install_mode == "package"`) と積極判定する。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

DEFAULT_APP_VERSION = "1.3.1"
PACKAGE_MARKER_FILENAME = ".obs-widgets-package.json"
EXPECTED_PACKAGE_NAME = "obs-widgets"

_DEFAULT_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SEMVER_ASCII_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def is_valid_semver(value: object) -> bool:
    """厳格な ASCII `X.Y.Z` 形式のバージョン文字列かどうかを検証する。"""
    if not isinstance(value, str):
        return False
    return _SEMVER_ASCII_RE.fullmatch(value) is not None


def has_git_marker(base_dir: str | os.PathLike[str] | None = None) -> bool:
    """`<base_dir>/.git`（ディレクトリまたは submodule の `.git` ファイル）が存在するか返す。"""
    root = _DEFAULT_BASE_DIR if base_dir is None else os.fspath(base_dir)
    return os.path.lexists(os.path.join(root, ".git"))


def has_package_marker(base_dir: str | os.PathLike[str] | None = None) -> bool:
    """`<base_dir>/.obs-widgets-package.json` が通常ファイル（非 symlink）として存在するか返す。"""
    root = _DEFAULT_BASE_DIR if base_dir is None else os.fspath(base_dir)
    marker_path = os.path.join(root, PACKAGE_MARKER_FILENAME)
    try:
        return (not os.path.islink(marker_path)) and os.path.isfile(marker_path)
    except OSError:
        return False


def read_package_marker(base_dir: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """パッケージマーカー JSON を読み取り専用・例外安全に読み込む（破損時は None）。"""
    root = _DEFAULT_BASE_DIR if base_dir is None else os.fspath(base_dir)
    marker_path = os.path.join(root, PACKAGE_MARKER_FILENAME)
    try:
        if os.path.islink(marker_path) or not os.path.isfile(marker_path):
            return None
        with open(marker_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def resolve_install_mode(base_dir: str | os.PathLike[str] | None = None) -> str:
    """実行形態 (`"dev"` / `"package"` / `"source"`) を返す。

    - `"dev"`    : `.git` が存在する開発環境・Private submodule 環境（自己更新無効）
    - `"package"`: `.git` 不在かつパッケージマーカーが存在する公式配布パッケージ
    - `"source"` : どちらも存在しないソース展開・一時ディレクトリ（自己更新無効）
    """
    root = _DEFAULT_BASE_DIR if base_dir is None else os.fspath(base_dir)
    if has_git_marker(root):
        return "dev"
    if has_package_marker(root):
        return "package"
    return "source"


def resolve_app_version(base_dir: str | os.PathLike[str] | None = None) -> str:
    """現行アプリバージョン (`X.Y.Z`) を解決して返す。

    配布パッケージ環境でマーカー内に有効な `version` が記録されている場合はそれを返し、
    開発環境またはマーカー欠損・破損時は `DEFAULT_APP_VERSION` へ安全にフォールバックする。
    """
    root = _DEFAULT_BASE_DIR if base_dir is None else os.fspath(base_dir)
    if not has_git_marker(root):
        info = read_package_marker(root)
        if info is not None and info.get("package") == EXPECTED_PACKAGE_NAME:
            ver = info.get("version")
            if is_valid_semver(ver):
                return str(ver)
    return DEFAULT_APP_VERSION


APP_VERSION = resolve_app_version()
