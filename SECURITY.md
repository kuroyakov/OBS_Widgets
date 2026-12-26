# Security Policy

## Supported Versions

セキュリティ修正は、原則として最新の `main` ブランチおよび各ウィジェットの最新リリースに対して提供されます。

| Target | Supported |
| --- | --- |
| `main` (latest) / latest widget releases | Yes |
| Older releases | No |

## Reporting a Vulnerability

セキュリティ上の脆弱性を発見した場合は、**公開 Issue（Public Issue）には投稿せず**、GitHub リポジトリの **Security** タブにある **Report a vulnerability**（Private Vulnerability Reporting）からご報告ください。

### 報告時のご注意（重要）

* **認証情報・個人情報を公開しない**: 公開 Issue、ディスカッション、スクリーンショット、ログ貼り付け欄などに、以下のような秘密情報・個人情報を絶対に掲載しないでください。
  * `data/twitch_config.json` / `data/voice_command_config.json` / `data/youtube_api_client_secret.json` / `data/youtube_api_state.json` / `data/stream_prep.json` / `data/pngtuber_config.json` / `data/comment_viewer_users.json` / `data/certs/`（`.pem`・`.key`）/ `data/logs/`（`.jsonl`）、外部データ領域直下の `updater/`（`state.json`・`helper.log`）および `backups/`（`config_snapshot/` 内に設定 JSON スナップショットを含む）、および旧 `shared/env-config.local.js` や退避ファイル（`.corrupt*` / `.migrated*` / `.tmp.*`）の内容
  * `api_token`、`obs_password`、Twitch / ツイキャス / YouTube の `access_token` / `refresh_token` / `client_secret`
  * ご自身のローカル環境情報（ユーザー名を含むホームディレクトリパス、LAN 内 IP アドレス、マイク・デバイス名など）
* 再現手順、影響範囲、想定される攻撃経路を可能な範囲でお知らせいただけると調査がスムーズです。

## Self-Updater Security Model

管理画面からの自己アップデーター（`server/updater.py` / `server/updater_apply.py`）は以下の信頼境界で動作します。

* **固定信頼起点・HTTPS・リダイレクト全段検証**: 取得元は `kuroyakov/OBS_Widgets` の GitHub Releases のみとし、`api.github.com` / `github.com` / `objects.githubusercontent.com` / `release-assets.githubusercontent.com` の HTTPS（`CERT_REQUIRED`・`check_hostname=True`）に限定します。リダイレクトは全段でスキーム・ホスト・パスを検証し、認証ヘッダを除去します。任意 URL 指定・HTTP ダウングレード・認証情報付き URL・ダウングレード版適用は拒否します。
* **2 層整合性検証（Ed25519 署名 + SHA-256）**:
  * **第 1 層（Ed25519 署名検証）**: `PINNED_RELEASE_PUBLIC_KEYS` に公開鍵がピン留めされている場合、標準ライブラリのみ・検証専用の RFC 8032 Ed25519 検証器（`server/ed25519.py`）により、`SHA256SUMS.txt` のパースおよび ZIP ダウンロードより前に `SHA256SUMS.txt.sig` を fail-closed 検証します（複数鍵ローテーション対応）。`.sig` 不在・書式不正・サイズ超過・署名不一致は HTTP 422（`transient=False`）で ZIP 未取得のまま中止し、`.sig` 取得の一時通信エラーは `UpdaterNetworkError`（HTTP 502、`transient=True`）として分離します。鍵の緊急差し替え等で自動更新が拒否された場合も、`data/` は外部領域に保持されているため公式 GitHub Releases から最新 ZIP を手動上書き展開して安全に復旧できます（鍵運用・ローテーション・復旧手順の詳細は [docs/RELEASE_KEY_RUNBOOK.md](docs/RELEASE_KEY_RUNBOOK.md) を参照）。なお、単独配布 `endroll` にも `SHA256SUMS.txt.sig` を添付します（自己アップデーター対象外のため手動検証対象）。
  * **第 2 層（SHA-256 検証・安全展開）**: 認証済み `SHA256SUMS.txt` と配布 ZIP を定数時間比較（`hmac.compare_digest`）で全バイト検証し、不一致・中断時は `.part` ファイルを即削除して中止します。展開時は ZipSlip・シンボリックリンク・特殊ファイル・大文字小文字衝突・サイズ／ファイル数上限・必須ファイル・パッケージマーカーを検証します。
* **3 重認可ガード**: `POST /api/updater/apply` および `POST /api/updater/rollback` は `POST /api/server/shutdown` と同じく「多値 `Origin` 全件同一オリジン + localhost 限定（LAN は有効トークン所持でも 403）+ 有効な `X-Widget-Token`」を要求し、拒否時は副作用なし・`Connection: close` で遮断します。
* **開発環境保護**: `.git`（ディレクトリまたは submodule ファイル）存在時および非パッケージ実行時は自己更新を無効化します。
