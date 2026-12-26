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
* **整合性検証と署名検証フック**: 配布 ZIP は `SHA256SUMS.txt` と定数時間比較（`hmac.compare_digest`）で全バイト検証し、不一致・中断時は `.part` ファイルを即削除して中止します。展開時は ZipSlip・シンボリックリンク・特殊ファイル・大文字小文字衝突・サイズ／ファイル数上限・必須ファイル・パッケージマーカーを検証します。なお、同一 Release から `SHA256SUMS.txt` を取得する方式は転送破損検知を主目的とし、暗号署名（Ed25519）の鍵運用・署名付与は Phase 3（Issue #232）で対応予定です（Phase 2 では公開鍵設定時のみ検証するフックを実装済み）。
* **3 重認可ガード**: `POST /api/updater/apply` および `POST /api/updater/rollback` は `POST /api/server/shutdown` と同じく「多値 `Origin` 全件同一オリジン + localhost 限定（LAN は有効トークン所持でも 403）+ 有効な `X-Widget-Token`」を要求し、拒否時は副作用なし・`Connection: close` で遮断します。
* **開発環境保護**: `.git`（ディレクトリまたは submodule ファイル）存在時および非パッケージ実行時は自己更新を無効化します。
