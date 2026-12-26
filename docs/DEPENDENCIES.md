# 外部依存・通信先・標準ライブラリ台帳 (SBOM)

本リポジトリは原則としてフルスクラッチ（Python 標準ライブラリ + バニラ HTML/CSS/JS）で実装されており、`package.json` や `requirements.txt` を持ちません。  
この台帳は、**Python 本体・標準ライブラリの CVE**、**外部ライブラリの脆弱性**、**外部通信先でのセキュリティ事案・障害**が発生した際に、影響範囲とユーザーへの注意喚起対象を即座に特定するための逆引きドキュメントです。

機械可読な CycloneDX 形式の SBOM はリポジトリ直下の [sbom.cdx.json](../sbom.cdx.json) に出力しています。

## 運用と鮮度チェック

コード変更で新しい外部 CDN、Python パッケージ、外部通信先ドメイン、またはセキュリティ上重要な標準ライブラリが追加された場合、CI（[.github/workflows/checks.yml](../.github/workflows/checks.yml)）で検知します。  
また、[.github/workflows/sbom-scan.yml](../.github/workflows/sbom-scan.yml) により、`sbom.cdx.json` に対する Trivy の CVE スキャン（`HIGH` / `CRITICAL`）が週次および SBOM/ワークフロー変更時に自動実行されます。

```bash
# 整合性チェック（sbom.cdx.json と本ドキュメントの記載漏れを検証）
python3 tools/sbom_audit.py --check

# sbom.cdx.json を最新コードから再生成
python3 tools/sbom_audit.py --generate-sbom
```

---

## 1. 外部ライブラリ・SDK・Web フォント

### フロントエンド（ランタイム）

| コンポーネント | バージョン | 取得元 / 参照 | 整合性保護 | 利用ウィジェット | 脆弱性・事案時の対応 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **obs-websocket-js** | `5.0.8` | `https://cdn.jsdelivr.net/npm/obs-websocket-js@5.0.8/dist/obs-ws.global.js` | SRI (`sha384-lY77rD++w3IGkFCrXckuC7IRv29rr92Bx9Ofo6vqsf4y3mFyPzWbHmNkCo5I3hbe`) | `KeyboardVisualizer/keyboard.html` | CDN 改ざん時は SRI により実行が拒否される。ライブラリ脆弱性時はバージョン更新＋SRI 再計算。 |
| **tesseract.js** | `7.0.0` | `https://cdn.jsdelivr.net/npm/tesseract.js@7.0.0/dist/tesseract.min.js`（初回チェックボタン押下時に遅延ロード、`jpn+eng`、Apache-2.0） | SRI (`sha384-2BQ3U3OdKOb0Uczxqr41I9UvZkzr4V9Hv8uSzMMZAlmhsFClvdZX5wi5fDCzG+tM`)（本体のみ。Worker 内部の WASM・言語データは動的取得のため SRI 対象外） | `ChatCanvas/js/pii.js`, `ChatCanvas/js/pad.js` | 解析は編集ブラウザ内で完結し画像やテキストは外部送信しない。脆弱性・CDN 障害時はバージョン更新またはチェック機能未使用（目視確認）で回避可能。 |
| **OneSDK (OneComme)** | わんコメ本体準拠 | `../../preset/__origin/js/onesdk.js`（ローカル相対参照・未同梱） | ローカル配置 | `EndRoll/index.html` | わんコメ本体のアップデートに追従。 |
| **Google Fonts** | — | `fonts.googleapis.com` / `fonts.gstatic.com` | — | `Clock/Date.html`, `Ticker/info.html`, `EndRoll/index.html` | フォント配信障害時はシステムフォントへフォールバック。 |

### Python サーバー（ランタイム）

| パッケージ | バージョン | 必須 / 任意 | 利用箇所 | 備考・脆弱性時の対応 |
| :--- | :--- | :--- | :--- | :--- |
| **certifi** | 未固定 | **任意**（フォールバック） | `server/config.py` | システム CA ストアが使えない環境向けの動的フォールバック。環境側に導入されている場合のみ参照される。 |

### Windows 配布 ZIP 同梱ランタイム（Embeddable Python）

| コンポーネント | バージョン | アーキテクチャ / ファイル名 | 取得元 | SHA-256 / ライセンス | 定義ファイル | 脆弱性・事案時の対応 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Python Embeddable Package (Windows x64)** | `3.14.11` | `amd64` / `python-3.14.11-embed-amd64.zip` (`python/` 配下へ同梱) | `https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip` | `52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964` / `PSF-2.0` | `tools/embed_python_manifest.json`（`--embed-python` ビルド時のみ検証同梱） | Python 本体の CVE 公開時はマニフェストのバージョン・URL・SHA-256 を更新し、`sbom.cdx.json` 再生成と再リリースを行う。 |

> **Trivy SBOM スキャンの適用範囲メモ**: `sbom.cdx.json` には `purl` (`pkg:generic/python@3.14.11?arch=amd64&os=windows`)・`cpe` (`cpe:2.3:a:python:python:3.14.11:*:*:*:*:*:*:*`)・SHA-256 ハッシュを記録していますが、Trivy の CycloneDX SBOM スキャン（実測: Trivy v0.77.0）は `pkg:generic` および `cpe` 単体に対する CVE マッチを行わない仕様のため、CPython 本体の脆弱性監視は python.org のセキュリティリリース情報や CPE 対応スキャナでの定期確認を併用します。

---

## 2. 外部通信先エンドポイント（セキュリティ事案・障害時の注意喚起用）

外部サービスで侵害・情報漏洩・障害・仕様変更が報告された際、どのウィジェットに影響があり、ユーザーに何を案内すべきかをまとめています。

| ドメイン | 用途 | 送信データ・認証情報の有無 | 利用箇所 | 事案発生時の注意喚起・暫定回避策 |
| :--- | :--- | :--- | :--- | :--- |
| `id.twitch.tv` | Twitch OAuth 認証・トークン検証/更新 | **Client ID / Secret / OAuth トークン** | `server/handler.py`, `server/twitch_api.py` | 事案時はトークン失効・再認証を案内。 |
| `api.twitch.tv` | Twitch Helix API（配信情報・カテゴリ検索・報酬・ユーザー取得等） | **OAuth Bearer Token** | `server/twitch_api.py` | トークン漏洩疑い時は Twitch 側で接続解除＋再認可を案内。 |
| `eventsub.wss.twitch.tv` | Twitch EventSub WebSocket | **OAuth Bearer Token** | `CommentViewer/js/twitch-client.js` | 障害時はチャット表示・アラート連動が停止する旨を案内。 |
| `irc-ws.chat.twitch.tv` | Twitch IRC over WebSocket（匿名/認証チャット受信） | チャンネル名（任意でトークン） | `CommentViewer/js/twitch-client.js`, `StampAlert_Twitch/js/app.js` | 障害時はコメント/スタンプアラート受信が停止。 |
| `static-cdn.jtvnw.net` | Twitch エモート・バッジ画像取得 | 画像 URL 参照のみ（認証なし） | `CommentViewer/js/feed-renderer.js`, `StampAlert_Twitch/js/app.js` | 障害時はエモート画像が表示されないのみ。 |
| `www.youtube.com` | YouTube Live チャット取得（スクレイピング / InnerTube）・視聴 URL 参照 | 配信 URL / チャンネルハンドル（認証なし） | `server/youtube_chat.py`, `server/youtube_live_api.py`, `CommentViewer/js/settings.js` | YouTube 仕様変更時はチャット取得不可。Twitch 単独運用への切替を案内。 |
| `accounts.google.com` | Google OAuth 2.0 認可エンドポイント（YouTube 枠作成用） | **Client ID / OAuth 認可コード** | `server/youtube_live_api.py` | 事案時は `data/youtube_api_state.json` を削除し Google アカウント側の連携解除と再認可を案内。 |
| `oauth2.googleapis.com` | Google OAuth 2.0 トークン発行・更新 | **Client ID / Secret / OAuth トークン** | `server/youtube_live_api.py` | 同上。 |
| `www.googleapis.com` | YouTube Data API v3（チャンネル確認・既存ストリーム一覧・枠作成/紐づけ・動画カテゴリ取得/更新） | **OAuth Bearer Token** | `server/youtube_live_api.py` | API 障害・クォータ超過時は YouTube Studio からの手動作成・手動カテゴリ変更へ暫定退避を案内。 |
| `apiv2.twitcasting.tv` | ツイキャス公式 API v2（OAuth 2.0 認可・トークン交換・配信検出・コメント取得） | **Client ID / Secret / OAuth Bearer Token** | `server/twitcasting_chat.py`, `server/handler.py` | 事案時はトークン失効・ツイキャス側アプリ連携解除と再認可を案内。 |
| `dev.twitch.tv` | Twitch 開発者コンソールへの案内リンク（外部連携セットアップ） | リンク遷移のみ（アプリからの自動通信なし） | `Admin/index.html` | 開発者コンソール障害時は時間を空けて登録を実施。 |
| `twitcasting.tv` | ツイキャス開発者ページへの案内リンク（外部連携セットアップ） | リンク遷移のみ（アプリからの自動通信なし） | `Admin/index.html` | 同上。 |
| `console.cloud.google.com` | Google Cloud Console への案内リンク（YouTube 枠作成 API セットアップ） | リンク遷移のみ（アプリからの自動通信なし） | `Admin/index.html` | 同上。 |
| `translate.googleapis.com` | 非公式 Google 翻訳エンドポイント | **チャット本文・発話テキスト**（認証なし） | `server/translator.py`, `CommentViewer/js/translator-jimaku.js`, `jimakuChan-auto-lang/manifest.json`, `jimakuChan-auto-lang/page_bridge.js` | 機密情報を含むテキストを流さないよう注意喚起。障害時は翻訳機能をオフにする。 |
| `api.mymemory.translated.net` | MyMemory 翻訳 API（フォールバック） | **チャット本文**（認証なし） | `server/translator.py`, `CommentViewer/js/translator-jimaku.js` | 第三者公開翻訳 DB に送信される点に留意。不要時は翻訳機能オフを案内。 |
| `sayonari.github.io` | 音声認識字幕ちゃん (v2) ホスト | Chrome 拡張のコンテンツスクリプト注入先 | `jimakuChan-auto-lang/manifest.json`, `content.js`, `page_bridge.js` | 字幕ちゃん側の DOM 変更やドメイン事案時は拡張機能を無効化するよう案内。 |
| `www.sayonari.com` | 音声認識字幕ちゃん (v1) ホスト | Chrome 拡張のコンテンツスクリプト注入先 | `jimakuChan-auto-lang/manifest.json`, `content.js`, `page_bridge.js` | 同上。 |
| `cdn.jsdelivr.net` | `obs-websocket-js` および `tesseract.js`（WASM・言語データ含む）の配信元 | スクリプト・WASM・言語データ取得のみ（キャプチャ画像・OCR テキストは送信しない） | `KeyboardVisualizer/keyboard.html`、`ChatCanvas/js/pii.js` | `obs-websocket-js` は SRI により改ざん時自動ブロック。`tesseract.js` 本体は SRI により改ざん時自動ブロック。障害時は個人情報チェック補助を使わず目視確認で運用。 |
| `fonts.googleapis.com` / `fonts.gstatic.com` | Google Fonts 配信 | スタイル/フォント取得のみ | `Clock/Date.html`, `Ticker/info.html`, `EndRoll/index.html` | 配信障害時はブラウザの標準フォントへ自動フォールバック。 |
| `images.unsplash.com` | デモ・プレビュー用サンプル画像 | 画像 URL 参照のみ | `CommentViewer/js/feed-renderer.js`, `server/youtube_chat.py`, `server/twitcasting_chat.py` | テスト/デモ表示時のみ使用（本番配信データには影響なし）。 |
| `api.github.com` | 自己アップデーターの GitHub Releases 一覧確認（固定リポジトリ `kuroyakov/OBS_Widgets`） | 認証情報なし（User-Agent のみ） | `server/updater.py` | 障害・レート制限時は更新確認のみ一時失敗（現行版動作には影響なし）。 |
| `github.com` | 自己アップデーターの Release ZIP / `SHA256SUMS.txt` / `SHA256SUMS.txt.sig` 取得起点およびリリースノート参照リンク | 認証情報なし（HTTPS + 固定パス制限） | `server/updater.py`, `Admin/index.html`, `Admin/js/admin.js` | 固定リポジトリ以外のパスは拒否。障害時は現行版のまま継続利用可能。 |
| `objects.githubusercontent.com` | GitHub Releases アセット（配布 ZIP / `SHA256SUMS.txt` / `SHA256SUMS.txt.sig`）のリダイレクト先ダウンロード | 認証情報なし（HTTPS 必須 + Ed25519 署名検証 + SHA-256 検証） | `server/updater.py` | リダイレクト全段 Allowlist 検証＋署名検証・SHA-256 不一致時は即削除・中止。 |
| `release-assets.githubusercontent.com` | GitHub Releases アセットのリダイレクト先ダウンロード | 認証情報なし（HTTPS 必須 + Ed25519 署名検証 + SHA-256 検証） | `server/updater.py` | 同上。 |

---

## 3. Python 本体・標準ライブラリのセキュリティ監視対象

Python 本体に脆弱性（CVE）が公表された際、以下のモジュールに関連するものは本リポジトリへの影響を確認し、Python バージョンアップ推奨またはコード修正のフックとします。

| 標準モジュール | 主なリスク領域 | 利用ファイル |
| :--- | :--- | :--- |
| `http` (`http.server`, `http.client`) | HTTP リクエストスマグリング、ヘッダインジェクション、DoS | `server.py`, `server/handler.py` |
| `ssl` | 証明書検証バイパス、TLS ダウングレード、メモリリーク | `server.py`, `server/config.py`, `server/handler.py`, `server/updater.py` |
| `urllib` (`urllib.request`, `urllib.parse`) | SSRF、オープンリダイレクト、URL パース不整合 | `server/extensions.py`, `server/handler.py`, `server/pngtuber_audio.py`, `server/translator.py`, `server/twitcasting_chat.py`, `server/twitch_api.py`, `server/updater.py`, `server/updater_apply.py`, `server/voicevox.py`, `server/youtube_chat.py`, `server/youtube_live_api.py`, `tools/build_package.py`, `tools/e2e_smoke.py`, `tools/windows_smoke.py` |
| `socket` | ネットワーク境界、バインド制御、タイムアウト | `server.py`, `server/handler.py`, `server/obs_ws.py`, `server/updater.py`, `tools/e2e_smoke.py`, `tools/windows_smoke.py` |
| `ipaddress` | プライベート IP / SSRF 判定ロジック | `server/handler.py`, `server/voicevox.py` |
| `subprocess` | コマンドインジェクション、PATH 解決 | `server.py`, `server/updater.py`, `server/updater_apply.py`, `tools/build_package.py`, `tools/ci_coverage_check.py`, `tools/e2e_smoke.py`, `tools/sbom_audit.py`, `tools/sbom_cve_issue.py`, `tools/windows_smoke.py` |
| `zipfile` | Zip Slip（パストラバーサル）、Zip Bomb | `server/updater.py`, `tools/build_package.py`, `tools/e2e_smoke.py` |
| `tempfile` / `shutil` | 一時ファイル競合、シンボリックリンク攻撃 | `server/comment_viewer_users.py`, `server/config.py`, `server/updater.py`, `server/updater_apply.py`, `tools/build_package.py`, `tools/e2e_smoke.py`, `tools/sbom_cve_issue.py`, `tools/sign_release.py`, `tools/windows_smoke.py` |
| `hashlib` / `hmac` / `secrets` | 認証トークン生成、WebSocket 署名・定数時間比較、Ed25519 署名検証/生成 | `server/config.py`, `server/ed25519.py`, `server/handler.py`, `server/obs_ws.py`, `server/updater.py`, `server/updater_apply.py`, `tools/build_package.py`, `tools/e2e_smoke.py`, `tools/sign_release.py` |
| `html` | XSS エスケープ処理 | `server/handler.py` |
| `json` | 深さ制限・巨大ペイロードによる DoS | `server/*.py`, `tools/build_package.py`, `tools/ci_coverage_check.py`, `tools/e2e_smoke.py`, `tools/privacy_scan.py`, `tools/sbom_audit.py`, `tools/sbom_cve_issue.py`, `tools/sign_release.py`, `tools/windows_smoke.py` |

---

## 4. 開発・CI 依存（配布パッケージには含まれない）

| 種別 | 名前 | バージョン / ピン留め | 用途 | 定義ファイル |
| :--- | :--- | :--- | :--- | :--- |
| PyPI (CI) | `playwright` | `1.65.2` | リリース ZIP のスモーク E2E テスト | `.github/workflows/release.yml`, `tools/e2e_smoke.py` |
| PyPI (CI) | `zizmor` | `1.32.0` | GitHub Actions ワークフロー静的セキュリティ監査 | `.github/workflows/checks.yml` |
| GitHub Actions | `actions/checkout` | `v7.0.1` (`3d3c42e5aac5ba805825da76410c181273ba90b1`) | リポジトリチェックアウト | `.github/workflows/checks.yml`, `.github/workflows/release.yml`, `.github/workflows/sbom-scan.yml` |
| GitHub Actions | `actions/setup-node` | `v7.1.0` (`949feb2413d6458794dcd2491c4babbbce0c15c1`) | `node --check` 用の Node 20 セットアップ | `.github/workflows/checks.yml` |
| GitHub Actions | `actions/upload-artifact` | `v7.0.2` (`cf430e030ddbb5b0abf93d22962f4752f3646cd9`) | ビルド成果物・E2E 失敗ログ保存 | `.github/workflows/release.yml` |
| GitHub Actions | `aquasecurity/trivy-action` | `v0.36.0` (`ed142fd0673e97e23eac54620cfb913e5ce36c25`) | SBOM (`sbom.cdx.json`) の週次 CVE スキャン | `.github/workflows/sbom-scan.yml` |
