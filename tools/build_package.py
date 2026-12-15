#!/usr/bin/env python3
"""配布パッケージのビルド (Issue #146 / #147 / #158)。

使い方:
    python3 tools/build_package.py <package> <version> [--out DIR] [--embed-python]
    python3 tools/build_package.py --list

設計:
- 同梱ファイルは **git 管理対象 (tracked) のみ**。git ls-files で列挙するため、
  個人設定 (shared/env-config.local.js、twitch_config.json) や第三者素材
  (KeyboardVisualizer/keyboard.png) のような git 管理外ファイルは構造的に入らない。
- ウィジェットが ../shared/ を相対参照する構造を保つため、パッケージ内にも
  shared/ を同階層に置き、必要なファイルだけを同梱する。
- ZIP 化の前にリポジトリ由来ファイルのステージング全体へ個人情報スキャン
  (privacy_scan) を例外なしで適用し、ヒットしたら中止する。
- `--embed-python` 指定時はリポジトリ側の privacy_scan 通過後にのみ、
  マニフェストで固定された Embeddable Python ZIP の SHA256 検証と
  ZipSlip / シンボリックリンク防御付き展開を行って `python/` 配下へ同梱する
  （PSF ライセンス文書等による誤検知を避けるため privacy_scan と分離）。
- ZIP のメタデータは正規化する (全エントリの日時を 2026-01-01 00:00 に固定、
  create_system=3 固定、POSIX パス順ソート) ため、同じ内容からは OS を問わず
  同じ ZIP ができる。
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from privacy_scan import load_literals, read_text_for_scan, scan_text  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
FIXED_DATE = (2026, 1, 1, 0, 0, 0)
DEFAULT_EMBED_PYTHON_MANIFEST = Path(__file__).resolve().parent / "embed_python_manifest.json"
EMBED_PYTHON_DOWNLOAD_TIMEOUT_SEC = 60
EMBED_PYTHON_MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
EMBED_PYTHON_MAX_EXTRACTED_BYTES = 256 * 1024 * 1024
EMBED_PYTHON_MAX_EXTRACTED_FILES = 5000
EMBED_PYTHON_REQUIRED_FILES = ("python.exe", "pythonw.exe")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_SAFE_PLATFORM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SAFE_TARGET_DIR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SAFE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[A-Za-z0-9._-]+)?$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# パッケージ定義: 同梱ディレクトリ / shared の同梱ファイル / 追加パス / リリースノート用メタ情報
PACKAGES = {
    "clock": {
        "dirs": ["Clock"],
        "shared": ["widget-style.js"],
        "extra": [],
        "title": "Clock（日付・デジタル時計ウィジェット）",
        "summary": "OBS の配信画面隅に配置する、日付・曜日・現在時刻（hh:mm）のデジタル時計オーバーレイです。",
        "runtime": "Python サーバー不要（OBS のブラウザソースでローカルファイル `Clock/Date.html` を指定）",
        "readme": "Clock/README.md",
    },
    "endroll": {
        "dirs": ["EndRoll"],
        "shared": [],
        "extra": [],
        "title": "EndRoll（わんコメ連携エンドロール）",
        "summary": "わんコメ (OneComme) が収集したチャット・通知から配信参加者を自動集計し、映画風のエンドロールを流すウィジェットです。",
        "runtime": "Python サーバー不要（わんコメのテンプレートフォルダ配下、例: templates/custom/EndRoll/ へ配置して使用）",
        "readme": "EndRoll/README.md",
    },
    "stampalert-twitch": {
        "dirs": ["StampAlert_Twitch"],
        "shared": ["env-config.js", "env-config.example.local.js", "widget-style.js"],
        "extra": ["docs/COMMON_SETUP.md"],
        "title": "StampAlert_Twitch（Twitch スタンプカットインアラート）",
        "summary": "Twitch IRC チャットに直接接続し、スタンプ付きコメントを画面左端付近にカットイン表示するオーバーレイウィジェットです。",
        "runtime": "Python サーバー不要（OBS のブラウザソースで `StampAlert_Twitch/stamp-alert.html` を指定）",
        "readme": "StampAlert_Twitch/README.md",
    },
    "twitch-audio-panner": {
        "dirs": ["twitch-audio-panner"],
        "shared": [],
        "extra": [],
        "exclude": ["twitch-audio-panner/generate_icons.py"],
        "title": "twitch-audio-panner（Chrome タブ別ミキサー＆パンニング拡張）",
        "summary": "Chrome タブ別の L/R パンニング・3バンド EQ・LUFS メーター・オートパン＆オートレベラー（聖徳太子モード）を提供する Chrome 拡張機能です。",
        "runtime": "Chrome 拡張（ZIP を展開し、`chrome://extensions` の「パッケージ化されていない拡張機能を読み込む」から `twitch-audio-panner/` を選択）",
        "readme": "twitch-audio-panner/README.md",
    },
    # WebCanvas セット: iPad 等の別端末から pad.html を開くために統合サーバーを同梱する
    # (HTTPS ポート 8443 および /obs-ws トンネルを提供)。
    "webcanvas": {
        "dirs": ["WebCanvas"],
        "shared": ["api-token.js", "env-config.js", "env-config.example.local.js",
                   "obs-client.js", "page-ready.js"],
        "extra": ["docs/COMMON_SETUP.md", "server.py",
                  "server/__init__.py", "server/config.py", "server/event_log.py",
                  "server/extensions.py", "server/feed_log.py", "server/handler.py",
                  "server/twitch_api.py", "server/voicevox.py",
                  "server/youtube_chat.py"],
        "title": "WebCanvas（画面注記ペン / Telestrator）",
        "summary": "タブレットやブラウザから OBS 映像ソースへペン・矢印・図形を描き込み、OBS 透過オーバーレイへリアルタイム反映する注記ツールです。",
        "runtime": "Python 3（iPad 等から描く場合は同梱の `python3 server.py` 起動が必要、同一 PC 内のみならローカルファイル動作も可）＋ OBS Studio 28+（obs-websocket 有効）",
        "readme": "WebCanvas/README.md",
    },
    "keyboard": {
        "dirs": ["KeyboardVisualizer"],
        "shared": ["api-token.js", "env-config.js", "env-config.example.local.js",
                   "obs-client.js", "page-ready.js"],
        "extra": ["docs/COMMON_SETUP.md"],
        "title": "KeyboardVisualizer（MIDI 鍵盤ビジュアライザー）",
        "summary": "Web MIDI API で受け取った演奏入力を OBS 透過オーバーレイ上の鍵盤・コード表示にリアルタイム反映し、演奏中の BGM 自動ダッキングも行うビジュアライザーです。",
        "runtime": "Python サーバー不要・OBS Studio 28+（obs-websocket 有効）および Web MIDI 対応ブラウザ（Chrome 等）が必要",
        "readme": "KeyboardVisualizer/README.md",
    },
    "ticker": {
        "dirs": ["Ticker"],
        "shared": ["api-token.js", "env-config.js", "env-config.example.local.js",
                   "obs-client.js", "page-ready.js", "widget-style.js"],
        "extra": ["docs/COMMON_SETUP.md"],
        "title": "Ticker（配信情報スクロールティッカー）",
        "summary": "OBS 配信画面の上部・下部にお知らせテキストをシームレスにスクロール表示するティッカーウィジェットです。",
        "runtime": "Python サーバー不要（OBS ブラウザソースで `Ticker/info.html` を指定、他画面連携時は obs-websocket 使用）",
        "readme": "Ticker/README.md",
    },
    # PngTuber セット: 統合サーバーと OBS 音声計測モジュールを同梱する。
    # handler.py がトップレベルで import する基本モジュール群に加え、
    # obs_ws / pngtuber_audio と設定テンプレートを含める。
    "pngtuber": {
        "dirs": ["PngTuber"],
        "shared": ["api-token.js", "env-config.js", "env-config.example.local.js",
                   "page-ready.js"],
        "extra": ["docs/COMMON_SETUP.md", "server.py",
                  "server/__init__.py", "server/config.py", "server/event_log.py",
                  "server/extensions.py", "server/feed_log.py", "server/handler.py",
                  "server/obs_ws.py", "server/pngtuber_audio.py",
                  "server/twitch_api.py", "server/voicevox.py",
                  "server/youtube_chat.py", "pngtuber_config.example.json"],
        "title": "PngTuber（OBS 音声連動 PNGTuber オーバーレイ）",
        "summary": "OBS のマイク音量に連動した口パク・瞬きおよび複数アバター設定 UI に対応した PNGTuber オーバーレイウィジェットです。",
        "runtime": "Python 3（同梱の `python3 server.py` 起動）＋ OBS Studio 28+（obs-websocket 有効）が必要",
        "readme": "PngTuber/README.md",
    },
    # CommentViewer セット: サーバーを同梱ランタイムとして含む。
    # 同梱サーバーは CommentViewer が使うモジュールだけに限定する (Issue #150 PR-3):
    # Controller 系 (launcher / browser_refresh / display_recapture /
    # controller_status) と、その専用依存 obs_ws は含めない。handler は
    # それらの不在を検出して関連 API を無効化する。
    # 起動用の .command や obs_mothership.lua は配布に含めない (決定事項)。
    "commentviewer": {
        "dirs": ["CommentViewer", "jimakuChan-auto-lang"],
        "shared": "ALL",
        "exclude": ["CommentViewer/test/"],
        "extra": ["docs/COMMON_SETUP.md", "docs/youtube_live_setup.md",
                  "PRIVACY.md", "server.py",
                  "server/__init__.py", "server/away_reactors.py",
                  "server/away_state.py", "server/comment_viewer_users.py",
                  "server/config.py", "server/event_log.py",
                  "server/extensions.py", "server/feed_log.py", "server/handler.py",
                  "server/obs_ws.py", "server/subtitle_lang.py",
                  "server/translator.py", "server/tts_state.py",
                  "server/twitcasting_chat.py", "server/twitch_api.py",
                  "server/voice_command.py", "server/voicevox.py",
                  "server/youtube_chat.py", "server/youtube_live_api.py",
                  "twitch_config.example.json",
                  "voice_command_config.example.json"],
        "title": "CommentViewer（Twitch ＆ YouTube Live ＆ ツイキャス統合コメント＆アラートビュワー）",
        "summary": "Twitch・YouTube Live・ツイキャス（TwitCasting）のチャット・アラートを統合表示し、自動翻訳・VOICEVOX 読み上げ・音声認識字幕ちゃん連動（`jimakuChan-auto-lang` 同梱）を行うウィジェットセットです。",
        "runtime": "Python 3（同梱の `python3 server.py` 起動）が必要",
        "readme": "CommentViewer/README.md",
    },
    "voicecommand": {
        "dirs": ["VoiceCommand", "jimakuChan-auto-lang"],
        "shared": ["api-token.js", "env-config.js", "env-config.example.local.js"],
        "extra": ["docs/COMMON_SETUP.md", "server.py",
                  "server/__init__.py", "server/away_reactors.py",
                  "server/away_state.py", "server/config.py", "server/event_log.py",
                  "server/extensions.py", "server/feed_log.py", "server/handler.py",
                  "server/obs_ws.py", "server/subtitle_lang.py",
                  "server/subtitle_mute_link.py",
                  "server/twitch_api.py",
                  "server/voice_command.py", "server/voicevox.py",
                  "server/youtube_chat.py", "voice_command_config.example.json"],
        "title": "VoiceCommand（音声認識字幕ちゃん連動 OBS 音声コマンド）",
        "summary": "音声認識字幕ちゃんの確定発話で OBS の音量調整・ミュート・フィルタ切替・ホットキー実行・離席中モード切替を行う設定 UI とバックエンドです。",
        "runtime": "Python 3（同梱の `python3 server.py` 起動）＋ OBS Studio 28+（obs-websocket 有効）＋ Chrome 拡張 `jimakuChan-auto-lang` が必要",
        "readme": "VoiceCommand/README.md",
    },
    # ChatCanvas セット: 統合サーバーと ChatCanvas 共有画像ストア (server/chatcanvas.py) を同梱する。
    # handler.py がトップレベルで必須 import する基本モジュール群に限定し、
    # 不在の任意モジュール関連 API は handler.py 側の ImportError 検出で自動無効化する。
    # OBS 接続はブラウザ側 obs-websocket-js (+ HTTPS 時の /obs-ws 生ソケットトンネル) で行うため
    # server/obs_ws.py は不要 (webcanvas 前例と同型)。
    "chatcanvas": {
        "dirs": ["ChatCanvas"],
        "shared": [
            "api-token.js",
            "env-config.js",
            "env-config.example.local.js",
            "obs-client.js",
            "page-ready.js",
        ],
        "exclude": ["ChatCanvas/test/"],
        "extra": [
            "docs/COMMON_SETUP.md",
            "server.py",
            "server/__init__.py",
            "server/chatcanvas.py",
            "server/config.py",
            "server/event_log.py",
            "server/extensions.py",
            "server/feed_log.py",
            "server/handler.py",
            "server/twitch_api.py",
            "server/voicevox.py",
            "server/youtube_chat.py",
        ],
        "title": "ChatCanvas（雑談配信向け・確認付き画面共有）",
        "summary": "OBS ソースの静止画を編集ページで確認し、見せたい部分だけを残す反転マスクやモザイク／ブラー／単色塗りつぶしを不可逆に焼き込んでから配信オーバーレイへ表示する確認付き画面共有ウィジェットです。",
        "runtime": "Python 3（同梱の `python3 server.py` 起動）＋ OBS Studio 28+（obs-websocket 有効）が必要（iPad 等は任意、同一 PC ブラウザのみで完結）",
        "readme": "ChatCanvas/README.md",
    },
    # 統合配布パッケージ (Issue #158):
    # 統合管理画面 (Admin)・OBS 自動起動 Lua ランチャー (obs_widgets_launcher.lua)・
    # 統合サーバー (server.py + server/*.py)・全ウィジェット・Chrome 拡張をひとまとめにする。
    # Windows 向けビルドでは --embed-python により python/ 配下へ Embeddable Python を同梱する。
    "obs-widgets": {
        "dirs": [
            "Admin",
            "ChatCanvas",
            "Clock",
            "CommentViewer",
            "EndRoll",
            "KeyboardVisualizer",
            "PngTuber",
            "StampAlert_Twitch",
            "Ticker",
            "VoiceCommand",
            "WebCanvas",
            "jimakuChan-auto-lang",
            "twitch-audio-panner",
        ],
        "shared": "ALL",
        "exclude": [
            "ChatCanvas/test/",
            "CommentViewer/test/",
            "twitch-audio-panner/generate_icons.py",
        ],
        "extra": [
            "README.md",
            "PRIVACY.md",
            "SECURITY.md",
            "docs/COMMON_SETUP.md",
            "docs/youtube_live_setup.md",
            "obs_widgets_launcher.lua",
            "server.py",
            "server/__init__.py",
            "server/away_reactors.py",
            "server/away_state.py",
            "server/chatcanvas.py",
            "server/comment_viewer_users.py",
            "server/config.py",
            "server/event_log.py",
            "server/extensions.py",
            "server/feed_log.py",
            "server/handler.py",
            "server/obs_ws.py",
            "server/pngtuber_audio.py",
            "server/subtitle_lang.py",
            "server/subtitle_mute_link.py",
            "server/translator.py",
            "server/tts_state.py",
            "server/twitcasting_chat.py",
            "server/twitch_api.py",
            "server/voice_command.py",
            "server/voicevox.py",
            "server/youtube_chat.py",
            "server/youtube_live_api.py",
            "pngtuber_config.example.json",
            "twitch_config.example.json",
            "voice_command_config.example.json",
        ],
        "title": "OBS_Widgets（統合パッケージ）",
        "summary": "統合管理画面（Admin）・OBS 自動起動 Lua ランチャー（`obs_widgets_launcher.lua`）・ローカル統合サーバー・全ウィジェットおよび Chrome 拡張機能をひとまとめにした配布パッケージです。",
        "runtime": "Windows (64-bit) は Python 同梱版（`-win64.zip`）で追加インストール不要。macOS / Linux は通常版（`.zip`）＋ Python 3 が必要です（OBS Studio 28+ 推奨）。",
        "readme": "README.md",
    },
}


def collect_package_commits(pkg, prev_tag, target="HEAD"):
    """prev_tag..target 間でパッケージ同梱対象ファイルに触れた非マージコミット一覧を返す。"""
    paths = [rel for rel, _ in collect(pkg) if rel != "LICENSE"]
    if not paths:
        return []
    out = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H\t%s", f"{prev_tag}..{target}", "--", *paths],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    commits = []
    for line in out.stdout.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\t")
        commits.append((sha, subject))
    return commits


def render_release_notes(pkg, version, repo=None, prev_tag=None, target="HEAD"):
    """GitHub Release 用の本文 (Markdown) を生成する。"""
    spec = PACKAGES[pkg]
    tag = f"{pkg}-v{version}"
    zip_name = f"{tag}.zip"
    readme = spec["readme"]
    if repo:
        readme_ref = f"[{readme}](https://github.com/{repo}/blob/{tag}/{readme})"
    else:
        readme_ref = f"`{readme}`"
    if pkg == "obs-widgets":
        win_zip_name = f"{tag}-win64.zip"
        install_step = (
            f"1. 下部のアセットから、Windows (64-bit) をお使いの方は `{win_zip_name}`（Python 同梱）、"
            f"macOS / Linux をお使いの方は `{zip_name}` をダウンロードして展開してください。"
        )
    else:
        install_step = f"1. 下部のアセットから `{zip_name}` をダウンロードして展開してください。"

    lines = [
        f"## {spec['title']} (`v{version}`)",
        "",
        spec["summary"],
        "",
        "### 動作前提",
        f"- {spec['runtime']}",
        "",
        "### 導入方法",
        install_step,
        f"2. 詳細なセットアップ手順は同梱の {readme_ref} を参照してください。",
        "3. ダウンロードファイルの整合性確認には `SHA256SUMS.txt` を利用できます。",
        "",
    ]
    if prev_tag:
        commits = collect_package_commits(pkg, prev_tag, target=target)
        lines.append(f"### 主な変更点（{prev_tag} → {tag}）")
        if commits:
            for sha, subject in commits:
                short_sha = sha[:7]
                if repo:
                    lines.append(f"- {subject} ([{short_sha}](https://github.com/{repo}/commit/{sha}))")
                else:
                    lines.append(f"- {subject} ({short_sha})")
        else:
            lines.append("- このパッケージに含まれるファイルへの直接の変更はありません（共通設定・リリース基盤等の更新による再ビルド）。")
        if repo:
            lines.append("")
            lines.append(f"**Full Changelog**: https://github.com/{repo}/compare/{prev_tag}...{tag}")
        lines.append("")
    return "\n".join(lines)


def tracked_files(paths):
    """指定パスの git 管理対象ファイルを repo 相対で返す。

    -z を使うため、非 ASCII や特殊文字を含むパスでも壊れない。
    paths が空のとき git ls-files は全ファイルを返してしまうので、ここで止める。
    """
    if not paths:
        return []
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", *paths],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    return [p for p in out.stdout.split("\0") if p]


def collect(pkg):
    """パッケージに同梱する (repo相対パス, ZIP内パス) の一覧を返す。"""
    spec = PACKAGES[pkg]
    items = []
    # dirs / extra とも fail-closed: 指定パス (ディレクトリ・個別ファイル) の
    # 管理対象が1件も無ければ、定義の誤記や git add 忘れとしてエラーにする
    # (黙って不完全なパッケージを作らない)。
    for rel in spec["dirs"] + spec["extra"]:
        got = tracked_files([rel])
        if not got:
            raise ValueError(f"package path not tracked or missing: {rel}")
        items.extend((f, f) for f in got)
    if spec["shared"] == "ALL":
        shared = tracked_files(["shared"])
    else:
        # 個別指定も必ず git 管理対象チェックを通す。定義の誤記で
        # ファイルが欠けた場合は、黙って不完全なパッケージを作らずエラーにする。
        wanted = [f"shared/{name}" for name in spec["shared"]]
        shared = tracked_files(wanted)
        missing = [w for w in wanted if w not in shared]
        if missing:
            raise ValueError(f"shared files not tracked or missing: {missing}")
    for rel in shared:
        items.append((rel, rel))
    if not tracked_files(["LICENSE"]):
        raise ValueError("LICENSE is not tracked")
    items.append(("LICENSE", "LICENSE"))
    # 除外指定の適用 (定義の誤記を検知するため、一致しない除外パスはエラーにする)
    raw_excludes = list(spec.get("exclude", ()))
    if raw_excludes:
        exact_excludes = {e for e in raw_excludes if not e.endswith("/")}
        prefix_excludes = [e for e in raw_excludes if e.endswith("/")]
        present = {arc for _, arc in items}
        unmatched = sorted(exact_excludes - present)
        for pfx in prefix_excludes:
            if not any(arc.startswith(pfx) for arc in present):
                unmatched.append(pfx)
        if unmatched:
            raise ValueError(f"exclude paths not found in package: {unmatched}")
        items = [
            (rel, arc)
            for rel, arc in items
            if arc not in exact_excludes
            and not any(arc.startswith(pfx) for pfx in prefix_excludes)
        ]
    # 重複除去 (順序保持)
    seen = set()
    unique = []
    for rel, arc in items:
        if arc not in seen:
            seen.add(arc)
            unique.append((rel, arc))
    return unique


def _validate_https_url(raw_url, *, context="embed-python url"):
    """HTTPS URL でありホスト部を持ち空白を含まないことを検証する。"""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError(f"{context} must be a non-empty https:// URL: {raw_url!r}")
    url = raw_url.strip()
    if any(ch.isspace() for ch in url):
        raise ValueError(f"{context} must not contain whitespace: {raw_url!r}")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise ValueError(f"{context} must use https:// with a valid host: {raw_url!r}")
    return url


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """非 HTTPS スキームへのリダイレクトを追従前に遮断する。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(resolved, context="embed-python redirect target")
        return super().redirect_request(req, fp, code, msg, headers, resolved)


def load_embed_python_manifest(manifest_path=None):
    """Embeddable Python マニフェスト JSON を読み込み、全必須項目を fail-closed で検証する。"""
    path = Path(manifest_path) if manifest_path is not None else DEFAULT_EMBED_PYTHON_MANIFEST
    if not path.is_file():
        raise ValueError(f"embed-python manifest not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid embed-python manifest {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"embed-python manifest root must be a JSON object: {path}")

    required = ("version", "arch", "platform", "filename", "url", "sha256", "target_dir")
    parsed = {}
    for key in required:
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"embed-python manifest missing or invalid '{key}': {path}")
        parsed[key] = val.strip()

    if not _SAFE_VERSION_RE.fullmatch(parsed["version"]):
        raise ValueError(f"embed-python manifest has invalid version: {parsed['version']!r}")
    if not _SAFE_PLATFORM_RE.fullmatch(parsed["platform"]):
        raise ValueError(f"embed-python manifest has invalid platform: {parsed['platform']!r}")
    if not _SAFE_TARGET_DIR_RE.fullmatch(parsed["target_dir"]) or parsed["target_dir"] in (".", ".."):
        raise ValueError(f"embed-python manifest has invalid target_dir: {parsed['target_dir']!r}")
    if "/" in parsed["filename"] or "\\" in parsed["filename"] or parsed["filename"] in (".", ".."):
        raise ValueError(f"embed-python manifest has invalid filename: {parsed['filename']!r}")
    parsed["url"] = _validate_https_url(parsed["url"], context="embed-python manifest url")
    if not _SHA256_HEX_RE.fullmatch(parsed["sha256"]):
        raise ValueError(f"embed-python manifest has invalid sha256: {parsed['sha256']!r}")
    parsed["sha256"] = parsed["sha256"].lower()

    for opt_key in ("name", "display_name", "license", "purl", "cpe"):
        if opt_key in data and data[opt_key] is not None:
            opt_val = data[opt_key]
            if not isinstance(opt_val, str) or not opt_val.strip():
                raise ValueError(f"embed-python manifest has invalid '{opt_key}': {path}")
            parsed[opt_key] = opt_val.strip()

    return parsed


def sha256_file(path):
    """ファイルの SHA256 ダイジェスト（小文字 16 進数）をストリーム計算して返す。"""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def verify_file_sha256(path, expected_sha256):
    """ファイルの SHA256 を検証し、不一致なら ValueError を送出する。"""
    expected = str(expected_sha256).strip().lower()
    if not _SHA256_HEX_RE.fullmatch(expected):
        raise ValueError(f"invalid expected sha256: {expected_sha256!r}")
    actual = sha256_file(path)
    if not hmac.compare_digest(actual, expected):
        raise ValueError(
            f"SHA256 mismatch for {Path(path).name}: expected {expected}, got {actual}"
        )
    return actual


def fetch_and_verify_embed_python(
    manifest,
    work_dir,
    *,
    local_zip=None,
    timeout=EMBED_PYTHON_DOWNLOAD_TIMEOUT_SEC,
    max_download_bytes=EMBED_PYTHON_MAX_DOWNLOAD_BYTES,
):
    """Embeddable Python ZIP を取得（またはローカル指定）し、SHA256 を必ず検証してパスを返す。"""
    if local_zip is not None:
        zip_path = Path(local_zip)
        if not zip_path.is_file():
            raise ValueError(f"embed-python zip not found: {zip_path}")
        verify_file_sha256(zip_path, manifest["sha256"])
        return zip_path

    url = _validate_https_url(manifest["url"], context="embed-python url")

    dest = Path(work_dir) / manifest["filename"]
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OBS_Widgets-build-package/1.0"},
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler())
    h = hashlib.sha256()
    total = 0
    try:
        with opener.open(req, timeout=timeout) as resp:
            final_url = resp.geturl()
            _validate_https_url(final_url, context="embed-python final url")
            with dest.open("wb") as out:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_download_bytes:
                        raise ValueError(
                            f"embed-python download exceeded max size ({max_download_bytes} bytes)"
                        )
                    h.update(chunk)
                    out.write(chunk)
    except Exception:
        dest.unlink(missing_ok=True)
        raise

    actual = h.hexdigest()
    expected = manifest["sha256"].lower()
    if not hmac.compare_digest(actual, expected):
        dest.unlink(missing_ok=True)
        raise ValueError(
            f"SHA256 mismatch for downloaded {manifest['filename']}: expected {expected}, got {actual}"
        )
    return dest


def validate_zip_member_name(raw_name, *, is_dir=False):
    """ZIP エントリ名を検証し、ZipSlip・絶対パス・バックスラッシュ・ドライブ文字を拒否する。"""
    if not isinstance(raw_name, str) or not raw_name:
        raise ValueError("ZIP member has empty name")
    if "\x00" in raw_name:
        raise ValueError(f"ZIP member contains NUL byte: {raw_name!r}")
    if "\\" in raw_name:
        raise ValueError(f"ZIP member contains backslash (ZipSlip defense): {raw_name!r}")
    if raw_name.startswith("/"):
        raise ValueError(f"ZIP member has absolute path: {raw_name!r}")
    if _WIN_DRIVE_RE.match(raw_name):
        raise ValueError(f"ZIP member has Windows drive prefix: {raw_name!r}")

    trimmed = raw_name.rstrip("/") if is_dir else raw_name
    if not trimmed:
        if is_dir:
            return ""
        raise ValueError(f"ZIP member has invalid path: {raw_name!r}")
    parts = trimmed.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"ZIP member has unsafe path component: {raw_name!r}")
    return "/".join(parts)


def safe_extract_zip(
    zip_path,
    dest_dir,
    *,
    max_files=EMBED_PYTHON_MAX_EXTRACTED_FILES,
    max_bytes=EMBED_PYTHON_MAX_EXTRACTED_BYTES,
    required_files=(),
):
    """ZipSlip・シンボリックリンク・特殊ファイル・Zip Bomb を防御しながら ZIP を展開する。"""
    dest_root = Path(dest_dir).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    extracted_files = 0
    extracted_bytes = 0
    seen_lower = set()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError(f"ZIP member is a symlink (forbidden): {info.filename!r}")
            if stat.S_IFMT(mode) != 0 and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValueError(f"ZIP member has unsupported file type: {info.filename!r}")

            is_dir = info.is_dir() or stat.S_ISDIR(mode)
            rel_posix = validate_zip_member_name(info.filename, is_dir=is_dir)
            if not rel_posix:
                continue

            target = (dest_root / rel_posix).resolve()
            if not target.is_relative_to(dest_root) or target == dest_root:
                raise ValueError(f"ZIP member escapes destination directory: {info.filename!r}")

            # 展開先までの既存中間ディレクトリにシンボリックリンクが無いことも確認
            cur = dest_root
            for part in rel_posix.split("/")[:-1]:
                cur = cur / part
                if cur.exists() and cur.is_symlink():
                    raise ValueError(f"symlink encountered in destination path: {cur}")

            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue

            lower_key = rel_posix.lower()
            if lower_key in seen_lower:
                raise ValueError(f"duplicate/case-colliding ZIP member: {info.filename!r}")
            seen_lower.add(lower_key)

            extracted_files += 1
            if extracted_files > max_files:
                raise ValueError(f"ZIP exceeds maximum file count ({max_files})")

            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.is_symlink():
                raise ValueError(f"target file is a symlink: {target}")

            with zf.open(info, "r") as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    extracted_bytes += len(chunk)
                    if extracted_bytes > max_bytes:
                        raise ValueError(
                            f"ZIP exceeds maximum extracted size ({max_bytes} bytes)"
                        )
                    dst.write(chunk)

    for req_rel in required_files:
        req_path = (dest_root / req_rel).resolve()
        if not req_path.is_relative_to(dest_root) or not req_path.is_file():
            raise ValueError(f"required file missing after extraction: {req_rel}")

    return extracted_files


def scan_stage_privacy(stage):
    """ステージングディレクトリ配下の全テキストを個人情報スキャン（例外なし）してヒット一覧を返す。"""
    literals = load_literals()
    hits = []
    for f in sorted(Path(stage).rglob("*"), key=lambda p: p.relative_to(stage).as_posix()):
        if not f.is_file():
            continue
        text = read_text_for_scan(f)
        if text is None:
            continue
        for lineno, label in scan_text(text, literals):
            hits.append(f"{f.relative_to(stage).as_posix()}:{lineno}: {label}")
    return hits


def write_deterministic_zip(stage, root_parent, zip_path):
    """決定論的メタデータで ZIP を生成し、(file_count, sha256_hex) を返す。"""
    stage_path = Path(stage)
    parent_path = Path(root_parent)
    files = sorted(
        (f for f in stage_path.rglob("*") if f.is_file()),
        key=lambda p: p.relative_to(parent_path).as_posix(),
    )
    tmp_zip = parent_path / f".{Path(zip_path).name}.tmp"
    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            arc = f.relative_to(parent_path).as_posix()
            info = zipfile.ZipInfo(arc, date_time=FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            mode = 0o755 if f.suffix == ".command" else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            zf.writestr(info, f.read_bytes())

    digest = sha256_file(tmp_zip)
    Path(zip_path).parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp_zip), str(zip_path))
    return len(files), digest


def main(argv=None):
    parser = argparse.ArgumentParser(description="配布パッケージのビルド")
    parser.add_argument("package", nargs="?", help="パッケージ名 (--list 参照)")
    parser.add_argument("version", nargs="?", help="バージョン X.Y.Z")
    parser.add_argument("--out", type=Path, default=Path("dist"), help="出力先")
    parser.add_argument("--list", action="store_true", help="パッケージ名の一覧")
    parser.add_argument("--release-notes", action="store_true",
                        help="GitHub Release 用のリリースノートを標準出力へ出力して終了")
    parser.add_argument("--repo", help="GitHub リポジトリ (owner/repo、README リンク生成用)")
    parser.add_argument("--prev-tag", default=None, help="差分抽出の起点タグ (省略時は変更点セクションを出さない)")
    parser.add_argument("--target", default="HEAD", help="差分抽出の終点 git ref (既定: HEAD)")
    parser.add_argument("--embed-python", action="store_true",
                        help="マニフェスト定義の Windows Embeddable Python を SHA256 検証・ZipSlip 防御付きで python/ へ同梱")
    parser.add_argument("--embed-python-manifest", type=Path, default=None,
                        help="Embeddable Python マニフェスト JSON のパス (既定: tools/embed_python_manifest.json)")
    parser.add_argument("--embed-python-zip", type=Path, default=None,
                        help="事前取得済み Embeddable Python ZIP のパス (SHA256 検証は常に実施)")
    args = parser.parse_args(argv)
    if args.list:
        for name in PACKAGES:
            print(name)
        return 0
    if not args.package or not args.version:
        parser.print_usage(sys.stderr)
        return 2
    pkg, version, out_dir = args.package, args.version, args.out
    if pkg not in PACKAGES:
        print(f"unknown package: {pkg} (see --list)", file=sys.stderr)
        return 2
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        print(f"version must be X.Y.Z: {version}", file=sys.stderr)
        return 2
    if args.embed_python_zip is not None and not args.embed_python:
        print("--embed-python-zip requires --embed-python", file=sys.stderr)
        return 2
    if args.release_notes:
        print(
            render_release_notes(
                pkg,
                version,
                repo=args.repo,
                prev_tag=args.prev_tag or None,
                target=args.target,
            ),
            end="",
        )
        return 0

    manifest = None
    if args.embed_python:
        try:
            manifest = load_embed_python_manifest(args.embed_python_manifest)
        except ValueError as e:
            print(f"build failed: {e}", file=sys.stderr)
            return 2
        root_name = f"{pkg}-v{version}-{manifest['platform']}"
    else:
        root_name = f"{pkg}-v{version}"

    try:
        items = collect(pkg)
    except ValueError as e:
        print(f"build failed: {e}", file=sys.stderr)
        return 2
    if not items:
        print("no files collected", file=sys.stderr)
        return 2

    if manifest is not None:
        arcs = {arc for _, arc in items}
        if "server.py" not in arcs:
            print(f"build failed: --embed-python requires a server package containing server.py: {pkg}", file=sys.stderr)
            return 2
        target_dir = manifest["target_dir"]
        target_prefix = f"{target_dir}/"
        collisions = sorted(
            arc for arc in arcs if arc == target_dir or arc.startswith(target_prefix)
        )
        if collisions:
            print(
                f"build failed: repository files collide with embed-python target_dir '{target_dir}': {collisions}",
                file=sys.stderr,
            )
            return 2

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / root_name
        for rel, arc in items:
            dest = stage / arc
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((REPO / rel).read_bytes())

        # リポジトリ由来ファイルへの個人情報スキャン (例外なし)。
        # Embeddable Python 展開前に分離して実施し、ヒットしたら ZIP 化しない。
        hits = scan_stage_privacy(stage)
        if hits:
            print("privacy scan FAILED; package not built:", file=sys.stderr)
            for h in hits:
                print(f"  {h}", file=sys.stderr)
            return 1

        if manifest is not None:
            dl_dir = Path(tmp) / "_embed_python_dl"
            dl_dir.mkdir(parents=True, exist_ok=True)
            try:
                embed_zip = fetch_and_verify_embed_python(
                    manifest,
                    dl_dir,
                    local_zip=args.embed_python_zip,
                )
                safe_extract_zip(
                    embed_zip,
                    stage / manifest["target_dir"],
                    required_files=EMBED_PYTHON_REQUIRED_FILES,
                )
            except (ValueError, OSError, urllib.error.URLError, zipfile.BadZipFile) as e:
                print(f"embed-python failed; package not built: {e}", file=sys.stderr)
                return 1

        zip_path = out_dir / f"{root_name}.zip"
        file_count, digest = write_deterministic_zip(stage, Path(tmp), zip_path)

    print(f"built: {zip_path} ({zip_path.stat().st_size} bytes, {file_count} files)")
    print(f"sha256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
