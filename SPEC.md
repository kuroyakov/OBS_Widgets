# OBS_Widgets 公開仕様書

この文書は、公開リポジトリにおけるアーキテクチャとモジュール間契約を定義します。
実装の詳細ではなく、モジュール同士が守るべき約束（インターフェース・不変条件）を
正本としてまとめます。

## 1. 全体構成

- **バックエンド**: `server.py` をエントリポイントとする Python 製ローカル Web サーバー
  （パッケージは `server/`）。HTTP はループバック（既定 `8080`、環境変数 `OBS_WIDGETS_PORT` で変更可）、
  TLS は既定 `8443`（環境変数 `OBS_WIDGETS_TLS_PORT` で変更可）で待ち受けます。
- **ウィジェット**: リポジトリ直下の各ディレクトリが 1 ウィジェットに対応し、
  サーバーが静的ファイルとして配信します。OBS のブラウザソースから
  `http://localhost:8080/<WidgetName>/...`（ポート変更時はそのポート）で読み込みます。
- **共通基盤**: `shared/` に全ウィジェット共通の JS（環境設定、OBS 接続、ページ準備合図）を置きます。
- **拡張**: 拡張ディレクトリ機構により、本体に手を入れずに静的ウィジェットと
  サーバーモジュールを追加できます（§4）。

## 2. サーバーの責務と不変条件

- 静的配信: URL の第 1 セグメントでウィジェットを識別し、対応ディレクトリから配信します。
- 設定・状態・ログの正本: 設定ファイル・状態ファイル・ログ・証明書・PNGTuber 画像の正本はすべて
  `DATA_DIR`（`resolve_data_dir()`）配下に集約し、`server/config.py`・`server.py`（`pythonw.exe` 標準出力リダイレクト）・`obs_widgets_launcher.lua`（macOS ログ出力・エラー案内）の 3 経路で同一の解決規則を共有します。
  1. 環境変数 `OBS_WIDGETS_DATA_DIR`（非空白）が指定されていれば最優先で使用します。
  2. `<BASE_DIR>/.git`（ディレクトリまたは submodule ファイル）が存在する場合は開発／運用作業ツリー（`install_mode="dev"`、`self_update_supported=False`）とみなし、`<BASE_DIR>/data` を既定とします。
  3. `.git` 不在かつ配布パッケージマーカー `<BASE_DIR>/.obs-widgets-package.json`（通常ファイル・非 symlink）が存在する場合は公式配布パッケージ（`install_mode="package"`、`self_update_supported=True`）と積極判定し、OS 標準ユーザーデータ領域（Windows `%APPDATA%\OBS_Widgets\data`、macOS `~/Library/Application Support/OBS_Widgets/data`、Linux `$XDG_DATA_HOME/OBS_Widgets/data` または `~/.local/share/OBS_Widgets/data`）を既定とします。
  4. いずれも存在しないソース展開・一時ディレクトリ（`install_mode="source"`、`self_update_supported=False`）では `<BASE_DIR>/data` を既定とします。
  旧ルート直下の単体設定ファイルや `certs/`・`logs/`・`PngTuber/images/` のみが存在する場合は初回に `DATA_DIR` へ移行して `.migrated` へ退避します。一方、旧版（`v1.3.1` 以前）の展開フォルダ内 `data/` から外部化 `DATA_DIR` への引き継ぎは、無言自動化を行わず管理画面の承認制移行 API（`server/data_migration.py`）経由でのみ原子コピーを実行します（移行元は削除せず `.migrated_to_external` を記録し、移行先に既存ユーザー設定がある場合は `409` で拒否します）。
- 自己アップデーター（`server/updater.py` / `server/updater_apply.py`、Issue #231 Phase 2）:
  - 対象は公式配布統合パッケージ（`install_mode="package"`、`obs-widgets`）のみです。`.git` 存在時（`dev`）および非パッケージ実行（`source`）では無効化されます（standalone `endroll` は対象外）。
  - 取得先は固定リポジトリ `kuroyakov/OBS_Widgets`・固定ホスト Allowlist（`api.github.com` / `github.com` / `objects.githubusercontent.com` / `release-assets.githubusercontent.com`）の HTTPS のみに限定し、リダイレクト全段検証・`CERT_REQUIRED` TLS 検証・`SHA256SUMS.txt` 定数時間照合・署名検証フック（`PINNED_RELEASE_PUBLIC_KEY` 設定時のみ必須化、鍵運用は Phase 3 / Issue #232）・ZipSlip/symlink 防御・ディスク容量事前検査（`ZIP×3 + 現行サイズ + 100MB`）を行います。任意 URL 指定およびダウングレード／同一版再適用は拒否します。
  - `updater/` および `backups/` は `<BASE_DIR>` および `<DATA_DIR>` の外へ配置し、外部デタッチヘルパー（`server/updater_apply.py`）が旧サーバー停止待ち・バックアップ作成（上限 2 世代自動掃除、保護対象除外）・管理対象のみの置換（`data/`・`.git`・`extensions/` および未知ユーザーファイルは保護）・元の `OBS_WIDGETS_PORT` / `OBS_WIDGETS_OWNER_PID` を引き継いだ再起動・`/api/config` バージョン一致ヘルスチェックを実行します。失敗時は自動ロールバックし、ロールバック自体の失敗時もバックアップと復旧情報を削除せず保持します。更新準備中のエラーは既存の `state.json` を上書きしません。電源断等で `phase="applying"` が残留した場合は起動時に検知・自動復旧します。
- 機密保護: `data/` 配下全体および設定ファイル（`twitch_config.json`、`stream_prep.json`、`youtube_api_client_secret.json`、
  `youtube_api_state.json` および `.corrupt*` / `.tmp.*` / `.migrated*` 等）や証明書への直接 HTTP アクセスは
  `403 Forbidden` を返します。
- 状態変更系 POST は、同一オリジン（localhost）または有効なウィジェットトークン（`X-Widget-Token`、`shared/api-token.js` の仕組み）を要求します。`Origin: null` およびトークンなしの越境 `Origin` からの状態変更 POST・認証必須 GET・機密情報（`obs_password` 等）の取得は `403` / 空値で遮断します。
- CORS（`Access-Control-Allow-Origin`）は `Origin` が存在し同一オリジンの場合のみ反射します（`Origin` なし時の `*` 反射および越境 `Origin` への反射は行いません）。`GET /api/auth/token` はローカル接続かつ `Origin` なしまたは同一オリジンの場合にのみ返却します。
- 既知の信頼境界（字幕ちゃん連携）: `jimakuChan-auto-lang` は外部サイト（`sayonari.github.io` / `www.sayonari.com`）上で動作するため、`background.js`（トークン付与）と `content.js`（Isolated World の OBS WS 接続）により `api_token` と `obs_password` をページコンテキスト（MAIN world）から隔離しています。一方、字幕ちゃんページ自体が侵害された場合、ページ上の発話テキスト（`OBS_WIDGETS_JIMAKU_UTTERANCE`）自体は偽装され得る点が既知の信頼境界として残ります。
- PngTuber の入力は設定ファイル（`data/pngtuber_config.json`）のみです。アバター画像は
  `data/pngtuber_images/` を正本とし、`/api/pngtuber/image/<slot>` 経由で配信します。実行時の
  マイク割当変更のような運用操作は、外部ツールが設定ファイル自体を書き換える
  ことで行い、サーバーはファイルの変更を自動検出して反映します。
- ログ: サーバーイベントは `data/logs/event-YYYYMMDD.jsonl`（14 日保持）、
  コメント・アラート履歴は `data/logs/feed-YYYYMMDD.jsonl` に記録します。どちらも git 管理外です。
  履歴ログは既定で配信中のみ記録しますが、`data/twitch_config.json` の
  `feed_log.record_off_stream_comments` を `true` にした場合のみ、配信外のコメントを
  `"off_stream": true` 付きで記録します（`POST /api/twitch/save-config` の書き込み対象外）。

## 3. 主要 API 契約（本体）

| エンドポイント | 概要 |
| :--- | :--- |
| `GET /api/config` | ローカル設定値（アプリバージョン `app_version`・実行形態 `install_mode` / `self_update_supported`・OBS 接続先・チャンネル名・表示設定。ファイルシステム生パス非含有）の軽量返却 |
| `GET /api/auth/token` | ローカル接続（`Origin` なしまたは同一オリジン）向けの API トークン（`X-Widget-Token`）取得 |
| `POST /api/server/shutdown` | 認証付きローカルサーバー安全終了（3 重ガード: localhost + 多値含む全 `Origin` 同一オリジン + `X-Widget-Token` 必須） |
| `GET /api/data-migration/candidates` | 旧 `data/` 移行候補（`<BASE_DIR>/data` および親直下の `obs-widgets*` / `OBS_Widgets*` 兄弟フォルダ、深度 1・symlink 除外・更新日時降順）の読み取り専用検出（多値 `Origin` 検証 + `_can_write` 保護、秘密値非露出、LAN 接続時はフルパス非露出） |
| `POST /api/data-migration/preview` | 手動指定された旧 `data/`（または旧展開フォルダ）パスの読み取り専用検証・サマリー返却（`shutdown` と同一の 3 重ガード、秘密値非露出） |
| `POST /api/data-migration/import` | 明示承認された旧 `data/` から現行 `DATA_DIR` への単一ロック原子コピー＋移行元 `.migrated_to_external` 記録（`shutdown` と同一の 3 重ガード、移行元非削除、既存ユーザー設定あり時は `409` 拒否） |
| `GET /api/updater/status` | 自己アップデーター状態・ローカルバックアップ一覧・任意で GitHub Releases 最新版確認（`?check=1`、成功時 120s キャッシュ、`?refresh=1` で再取得。多値 `Origin` 検証 + `_can_write` 保護、LAN 接続時は最小応答） |
| `POST /api/updater/apply` | 固定リポジトリ／固定ホストからの検証済み昇順アップデート準備と外部デタッチヘルパー起動（`202 Accepted`、`shutdown` と同一の 3 重ガード、任意 URL・ダウングレード・`.git` 環境を拒否、拒否時副作用なし） |
| `POST /api/updater/rollback` | ローカルバックアップからの手動ロールバック用外部デタッチヘルパー起動（`202 Accepted`、`shutdown` と同一の 3 重ガード、`.git` 環境を拒否、拒否時副作用なし） |
| `GET /api/status` (`/api/twitch/status`) | Twitch 認証状態・現在のチャンネル情報・カテゴリプリセット・表示設定の一括取得（`?refresh=1` は `can_write` 時のみ検証キャッシュをバイパス） |
| `GET /api/twitch/categories` | Twitch Helix `search/categories` によるカテゴリ候補検索（`id`/`name` のみ返却、`Origin` + `_can_write` 保護） |
| `GET /api/twitch/auth` / `GET /api/twitch/callback` | Twitch OAuth 認可フロー（既定で `REQUIRED_SCOPES + OPTIONAL_PINNED_COMMENT_SCOPES` を一括要求。既存利用者の `missing_scopes` 判定は `REQUIRED_SCOPES` のみ維持し、トークンは `data/twitch_config.json` に保存） |
| `GET /api/voicevox/speakers` (`/api/voicevox/status`) | ローカル VOICEVOX Engine の話者・スタイル一覧 |
| `GET /api/subtitle/lang` / `POST /api/subtitle/lang` | 字幕連動用の翻訳言語とタイマー状態の取得・更新 |
| `GET /api/youtube/poll?since=<seq>` | YouTube Live チャット＆スパチャの差分取得 |
| `GET /api/youtube/auth` / `GET /api/youtube/callback` | Google OAuth 2.0 認可フロー（localhost 専用。リダイレクト URI は仕様上 `http://localhost:8080/api/youtube/callback` のポート `8080` 固定のため、`OBS_WIDGETS_PORT` 変更時は非対応。状態は `data/youtube_api_state.json` に保存） |
| `GET /api/youtube/live/status` | YouTube 枠作成 API の認可・選択中ストリーム・直近枠状態・標準カテゴリ一覧 (`categories`) 取得（`Origin` + `_can_write` 保護、秘密値非露出） |
| `GET /api/youtube/live/streams` | 認可済みチャンネルの既存ストリーム一覧取得（`liveStreams.list?mine=true`、非秘密メタ情報のみ、`Origin` + `_can_write` 保護） |
| `POST /api/youtube/live/client-secret` / `POST /api/youtube/live/connection-test` | YouTube 枠作成 API 用クライアント JSON の検証・原子保存（`data/youtube_api_client_secret.json`） / 疎通確認（`Origin` + `_can_write` 保護） |
| `POST /api/youtube/live/stream` | 配信枠に紐づける既存ストリーム ID・タイトルの選択保存（`Origin` + `_can_write` 保護） |
| `POST /api/youtube/live/broadcast` | YouTube 配信枠の作成 (`liveBroadcasts.insert`) ＆選択済み既存ストリームへの紐づけ (`liveBroadcasts.bind`)。任意 `categoryId` / `category_id` 指定時は `videos.list` → `videos.update` でカテゴリ設定し、カテゴリ設定失敗時は枠作成成功 (`200`) ＋トップレベル `warnings` を返却 |
| `GET /api/twitcasting/poll?since=<seq>` | ツイキャス（TwitCasting）公式 API v2 コメントの差分取得 |
| `GET /api/twitcasting/auth` / `GET /api/twitcasting/callback` | ツイキャス公式 API v2 OAuth 2.0 認可フロー（localhost 専用、トークンは `data/twitch_config.json` に保存） |
| `POST /api/twitcasting/connection-test` / `POST /api/twitcasting/reconnect` / `POST /api/twitcasting/test` | ツイキャス連携の疎通確認 / 設定保存・再接続 / テストコメント注入（`Origin` + `_can_write` 保護） |
| `GET /api/stream-prep/state` | 配信準備ボード（`#stream-prep`）向け 3 社連携状態集約（外部 API 未呼出）と `data/stream_prep.json` 設定取得（`Origin` + `_can_write` 保護） |
| `POST /api/stream-prep/config` | `data/stream_prep.json` へのタイトル＋カテゴリストック（最大 20 件）・テンプレート・カテゴリ履歴・固定コメント別系統ストック（最大 20 件）・固定コメント設定の原子検証保存（`0o600`、`Origin` + `_can_write` 保護） |
| `POST /api/stream-prep/apply` | 選択プラットフォームへの一括適用（Twitch タイトル/カテゴリ更新、YouTube 枠生成、ツイキャスは API 非対応のため展開文面返却・コピー支援専用）。部分失敗を許容しプラットフォーム別結果を返却（`Origin` + `_can_write` 保護） |
| `POST /api/stream-prep/pinned-comment/send` | Twitch 固定コメントの 2 段階投稿＆無期限ピン留め（`mode: "send_and_pin"`：`POST /helix/chat/messages` の `is_sent` 検証 → `PUT /helix/chat/pins` `duration_seconds` 省略・`404` 短時間リトライ）およびピン留め単独再試行（`mode: "pin_only"`）。本文はプレーンテキスト・改行/制御文字拒否・最大 500 文字（`Origin` + `_can_write` 保護）。YouTube / ツイキャスはコピー支援のみ |
| `GET /api/stream-prep/pinned-comment/auth-status` | Twitch 固定コメント用任意スコープ（`user:write:chat` / `moderator:manage:chat_messages`）の認可状態確認（検証キャッシュ優先参照、`?refresh=1` で再検証、非秘密、`Origin` + `_can_write` 保護） |
| `GET /api/stream-prep/diagnostics` | 配信準備ボード固定コメントの構造化診断ログ（直近 50 件、本文・トークン非含有）と OBS 連動ランタイム状態の取得（`Origin` + `_can_write` 保護） |
| `GET /api/pngtuber/stream` | PNGTuber 向け音声レベルの SSE 配信 |
| `GET /api/pngtuber/level` | PNGTuber 向け音声レベルの単発取得 |
| `GET /api/pngtuber/config` | PNGTuber の解決済み設定（画像 URL・しきい値・瞬き設定） |
| `GET /api/pngtuber/image/<slot>` | 設定で指定されたローカル画像の配信（許可スロットのみ） |
| `POST /api/twitch/save-config` | `data/twitch_config.json` への設定マージ保存（OBS 共通設定を含むホワイトリスト検証付き） |
| `POST /api/twitch/set-category` (`/api/twitch/set-title`) | Twitch Helix API による配信カテゴリ・タイトル更新（公開側コア API、`Origin` + `_can_write` 保護、成功時に `/api/status` キャッシュ無効化） |
| `POST /api/twitch/connection-test` | Twitch 連携の疎通確認（`Origin` + `_can_write` 保護） |
| `POST /api/twitch/eventsub/subscribe` | EventSub WebSocket セッションへのイベント購読登録 |
| `POST /api/translate` | サーバーサイド翻訳（Google Translate GTX + MyMemory フォールバック） |
| `POST /api/youtube/reconnect` / `POST /api/youtube/test` | YouTube 接続先の保存・再検出 / テスト注入 |
| `POST /api/voicevox/tts` (`/api/voicevox/synthesis`) | VOICEVOX WAV 音声合成 |
| `GET /api/feed-log/status` / `POST /api/feed-log` | コメント・アラート履歴ログのセッション状態・配信外コメント記録設定取得 / 追記 |
| `GET/POST /api/voice-command/config` / `obs-resources` / `history` / `utterance` / `test` | 音声コマンド設定・OBS リソース取得・発話判定/テスト実行（認証必須） |
| `GET /api/away-state` / `POST /api/away-state` | 離席状態の現在値取得 / 状態更新（POST は localhost または API トークン必須） |
| `GET /api/tts/status` / `POST /api/tts/state` | TTS 読み上げ状態の集約取得 / クライアント状態更新（POST は localhost または API トークン必須） |
| `GET /api/chatcanvas/stream` | ChatCanvas 共有状態の SSE 配信（同時接続上限 8、超過時は `503` + `Retry-After: 2`） |
| `GET /api/chatcanvas/state` | ChatCanvas の現在共有状態（`active`・`seq`・`width`・`height`・`updated_at`、画像バイト列は含めない） |
| `GET /api/chatcanvas/image` | ChatCanvas のボカシ焼き込み済み共有画像の取得（`active=true` 時のみ `200`、未共有時は `404`） |
| `POST /api/chatcanvas/share` | ChatCanvas の焼き込み済み静止画（`image/png` / `image/jpeg`、上限 10 MiB）のインメモリ共有登録（`Origin` + `_can_write` 保護、ディスク非保存） |
| `POST /api/chatcanvas/unshare` | ChatCanvas の共有解除（メモリ上の画像破棄・`active=false` 通知、`Origin` + `_can_write` 保護） |
| `GET /api/obs/status` / `POST /api/obs/test` | OBS WebSocket 接続状態プローブ（`?force=1` 対応） / 接続テスト（`Origin` + `_can_write` 保護） |
| `GET /api/obs/hub/ws` | OBS Hub 状態配信の RFC 6455 WebSocket エンドポイント（HTTP `:8080` / TLS `:8443` 両対応。URL クエリへのトークン付与は `400` 拒否、`Origin: null` および多値 `Origin` を含む非同一オリジンは `403` 拒否。ローカル同一オリジンは即時購読、非ローカルは 3 秒以内の first-message auth 必須、未マスク `1002`・64 KiB 超 `1009` 拒否） |
| `GET /api/obs/hub/state` | OBS Hub の最新スナップショットと観測可能性メトリクス（`ws`/`sse` 接続数、`obs` セッション状態、`server.http_slots`/`active_threads`/`config_requests`）の取得（`Origin` + `_can_write` 保護） |
| `GET /api/obs/hub/stream` | OBS Hub 状態配信の互換 SSE エンドポイント（移行期間中維持・廃止時期未定、`Origin` + `_can_write` 保護） |
| `POST /api/obs/hub/command` / `POST /api/obs/hub/reconnect` | OBS Hub ホワイトリスト 23 コマンド（Phase 2a の 9 コマンド＋Phase 2c の 14 コマンド）送信 / 再接続要求（既存 HTTP 経路を維持、`Origin` + `_can_write` 保護） |
| `POST /api/obs/hub/batch` | OBS Hub バッチコマンド送信（最大 32 件・全要素ホワイトリスト検証・`halt_on_failure` 対応、`Origin` + `_can_write` 保護） |
| `POST /api/obs/screenshot` | OBS 単発スクリーンショット取得（Hub 汎用キュー非占有の独立接続・サイズ/品質上限クランプ・同時実行制限、`Origin` + `_can_write` 保護） |

拡張モジュールが有効な場合、上記に加えてモジュール固有のエンドポイントが追加されます。

## 4. 拡張機構の契約

- 拡張ディレクトリは環境変数 `OBS_WIDGETS_EXTENSIONS_DIR`（絶対パス）で指定します。
  未設定または空文字の場合は無効です。環境変数が未設定のときに限り、リポジトリ直下の
  `extensions/` ディレクトリが存在すればそれを使います。
- **静的マウント**: 拡張ディレクトリ直下のディレクトリが、第 1 セグメント名で
  マウントされます。本体側に同名のファイル、または中身のあるディレクトリが存在する
  場合は本体側が優先され、拡張側は無効化されます（起動時に警告を出します）。
  本体側に空ディレクトリしか無い場合は衝突とみなさず、拡張側をマウントします。
  ドット始まりの名前と予約名（`server_modules`、`data` 等）はマウント対象外です。
- **任意モジュール**: 本体 `server/` パッケージに同名モジュールが無い場合に限り、
  `server_modules/<name>.py` が読み込まれます。拡張モジュールは本体モジュールを
  絶対 import（`from server.X import ...`）で参照できます。
- 本体と共有する設定・状態は本体側の解決規則（`server.config` の `DATA_DIR` / `resolve_data_file`）に従います。
  拡張固有の設定ファイルは拡張ディレクトリ配下へ配置できます（git 管理外とし、HTTP 静的配信では 403 遮断対象とすること）。

## 5. クライアント共通契約（shared/）

- `shared/env-config.js`: 環境定数の既定値と `GET /api/config`（正本 `data/twitch_config.json`）からの
  自動反映。旧 `shared/env-config.local.js` は移行元としてのみ扱い、手動編集は不要です。
  - **公開側 BGM ダッキング契約（`KeyboardVisualizer`）**: OBS 標準の obs-websocket（`GetInputVolume` / `SetInputVolume`）による段階音量制御（Web Worker ステップタイマー駆動＋実経過時間ベース補間＋Worker 失敗時 `setTimeout` フォールバック、`50 ms` 刻み、完全消音⇔基準音量復帰）で動作し、外部プラグイン・Lua スクリプトは不要です。フェード時間は `keyboard_bgm_fade_out_ms` / `keyboard_bgm_fade_in_ms`（既定各 `1200 ms`、整数 `0〜10000 ms`、`0` で即時切替）で個別設定でき、対象ソースは `obs_media_sources.keyboardBgm`（空欄時は既定 `'BGM'`、`obs_media_sources.bgm` へはフォールバックしない）および無音監視対象 `obs_audio_sources.desktop`（既定 `'Desktop Audio'`）を参照します（公開側 `KeyboardVisualizer` のみが対象で、`obs_filter_names.bgmFadeIn` / `bgmFadeOut` には依存しません）。
  - **OBS 名前マップのキー単位マージ契約**: `POST /api/twitch/save-config` における `obs_scene_names` / `obs_media_sources` / `obs_filter_names` / `obs_audio_sources` はサーバー側 `_CONFIG_LOCK` 下でキー単位マージされるため、公開側 Admin 保存により拡張側（Private Controller 等）が参照する固有キー（`obs_media_sources.bgm`・`obs_filter_names.bgmFadeIn` / `bgmFadeOut` 等）は上書き・削除されません。
- `shared/api-token.js`: 状態変更系 API 用トークンの付与。
- `shared/page-ready.js`: ページの読み込み完了をサーバーへ知らせる合図。
  サーバーはこの合図を 200 で受け流し、拡張モジュールが順次再読み込み等に利用できます。
- `shared/obs-client.js`: `KeyboardVisualizer/keyboard.html`（20Hz `InputVolumeMeters` 専用直接接続）向けの OBS WebSocket 安全接続ラッパー。
- `shared/obs-hub-client.js`: OBS Hub 共通クライアント（既定 WebSocket `/api/obs/hub/ws`、LAN 時 first-message auth、コマンド送信は `POST /api/obs/hub/command`、Hub 専任［Phase 3 で `resolveObsHubEnabled` / `obs_hub_enabled` 切替・`file://` 単独運用を廃止］、SSE 互換および `ui.sseConnected` エイリアス維持）。

## 6. 配布パッケージ

- パッケージ定義は `tools/build_package.py` が持ち、現行の配布対象は統合パッケージ `obs-widgets`（主配布）と、わんコメ専用テンプレートとして単独残置している `endroll` の 2 種類です。タグ `obs-widgets-vX.Y.Z` または `endroll-vX.Y.Z` の push で release ワークフローが ZIP をビルドして Release に添付します（過去の単体ウィジェット配布版は既存 Releases を参照、新規保守対象外）。
- 統合パッケージ `obs-widgets` は全ウィジェット・統合管理画面（`Admin/`）・OBS 自動起動 Lua ランチャー（`obs_widgets_launcher.lua`）・統合サーバー一式（`server/updater.py` / `server/updater_apply.py` 含む）を含みます。ZIP ファイル名は `obs-widgets-vX.Y.Z.zip`（Windows 同梱版は `obs-widgets-vX.Y.Z-win64.zip`）を維持しつつ、ZIP 内のルートディレクトリ名はバージョン非依存の `obs-widgets/` に固定し、配布パッケージ積極判定およびバージョン正本用の `.obs-widgets-package.json` を生成します。Windows 向けビルド（`--embed-python`）では `tools/embed_python_manifest.json` に固定された Windows Embeddable Python ZIP を SHA-256 検証および ZipSlip / シンボリックリンク防御付きで `python/` 配下へ展開同梱し、決定論的 ZIP を出力します。管理画面からの自己アップデーターは `obs-widgets` 統合パッケージのみ対象で、standalone `endroll` は外部化・自己更新の対象外です。
- OBS Lua ランチャー（`obs_widgets_launcher.lua`、Windows / macOS 対象・Linux 非対応）は、スクリプト画面上に現在バージョン・更新状態（`OBS_TEXT_INFO`）・手動「更新を確認」ボタン・既存の「管理画面を開く」導線を表示します（Lua 画面からの直接適用は行わず、適用は管理画面へ誘導）。更新確認は `GET /api/updater/status?check=async`（サーバー側バックグラウンド単一実行＋120 秒キャッシュ）を起動時および 6 時間ごとに非ブロッキングで実行し、開発環境（`.git` 存在）および配布パッケージ外環境では外部通信を行わず自己更新無効を表示します。
- 単独パッケージ `endroll` は `EndRoll/` のみを同梱した ZIP（`endroll-vX.Y.Z.zip`）を出力します。わんコメ（OneComme）の `templates/custom/EndRoll/`（2 階層下）へ配置し、OBS ブラウザソースの「ローカルファイル」指定で利用します。
- 同梱ファイルは git 管理対象のみです（`--embed-python` 時の検証済み `python/` ランタイムを除く）。個人設定や第三者素材などの git 管理外ファイルは構造的にパッケージへ入りません。
- ZIP 化の前にリポジトリ由来ファイル全体へ個人情報スキャン（`tools/privacy_scan.py`）を例外なしで適用し、ヒットしたらビルドを中止します（`--embed-python` の展開はリポジトリ側スキャン通過後に分離して実行します）。
