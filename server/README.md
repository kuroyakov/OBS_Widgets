# `server/` — OBS Widgets ローカル Web サーバー パッケージ

ルートディレクトリの [server.py](../server.py) から呼び出されるバックエンドパッケージです（HTTP `8080` ループバック / TLS `8443`）。
各機能ごとにモジュールが分離されており、特定の機能を改修する際に他の無関係なコードを読み込む必要がありません。

## ファイル構成と主な責務

```text
server/
├── __init__.py             # パッケージ初期化・構成概要
├── version.py              # アプリ本体バージョン単一正本 (APP_VERSION) および配布パッケージ積極判定 (.obs-widgets-package.json)
├── config.py               # 定数 (PORT, TLS_PORT, BASE_DIR, DATA_DIR, SSL_CONTEXT)・パス解決/外部化/初回移行・twitch_config.json 読み書き
├── data_migration.py       # 旧 data/ 候補検出・手動パス検証プレビュー・承認制単一ロック原子コピー移行 (.migrated_to_external)
├── ed25519.py              # Pure Python RFC 8032 Ed25519 署名検証器（標準ライブラリのみ・検証専用、Issue #232）
├── updater.py              # 自己アップデーター コア（固定 Allowlist・Ed25519 署名検証・SHA-256 検証・バックアップ管理）
├── updater_apply.py        # 自己アップデーター外部デタッチ置換・ヘルスチェック・自動ロールバックヘルパー
├── obs_ws.py               # 最小 OBS WebSocket (v5) クライアント
├── ws_server.py            # Python 標準ライブラリのみの RFC 6455 サーバー側 WebSocket 実装 (Issue #197)
├── obs_hub.py              # サーバー側 OBS WebSocket Hub 基盤（単一常時接続・スナップショット・WS/SSE 配信・コマンド API、Phase 1/2a/#197）
├── twitch_api.py           # Twitch OAuth トークン検証・自動リフレッシュ・Helix API 呼び出し・カテゴリ検索・EventSub 登録
├── translator.py           # 日本語判定・Google翻訳/MyMemory翻訳
├── subtitle_lang.py        # 音声認識字幕ちゃん (jimakuChan) 連動用タイマーステート
├── subtitle_mute_link.py   # マイクミュートと字幕ソース非表示の連動 (data/voice_command_config.json 駆動)
├── tts_state.py            # TTS 読み上げ状態（speaking / idle）のクライアント別管理・集約（TTL 自動失効付き）
├── voicevox.py             # ローカル VOICEVOX Engine (127.0.0.1:50021) 話者一覧取得・WAV音声合成
├── youtube_chat.py         # YouTube Live チャット・スパチャ取得 (InnerTube方式・重複排除・テスト注入)
├── youtube_live_api.py     # YouTube Live 枠作成・カテゴリ設定・既存ストリーム選択・Google OAuth 2.0 管理 (任意モジュール)
├── twitcasting_chat.py     # ツイキャス (TwitCasting) 公式 API v2 認可・配信検出・コメントポーリング
├── comment_viewer_users.py # CommentViewer ユーザー台帳（呼び方・メモ・コメント履歴）永続化
├── voice_command.py        # 音声認識字幕ちゃん連動の OBS 音声コマンド判定・実行
├── away_state.py           # 離席状態の単一管理ストアとリアクタ通知基盤
├── away_reactors.py        # 離席状態連動リアクタ群 (Ticker 切替・マイクミュート自動復帰)
├── chatcanvas.py           # ChatCanvas 共有画像インメモリストア・SSE 配信
├── event_log.py            # サーバー常設イベントログ (data/logs/event-YYYYMMDD.jsonl、14日保持)
├── feed_log.py             # コメント・アラート履歴ログ (data/logs/feed-YYYYMMDD.jsonl)
├── pngtuber_audio.py       # PNGTuber 用 OBS 音声レベル計測・設定/画像パス解決 (data/pngtuber_config.json, data/pngtuber_images/)
├── extensions.py           # 拡張ディレクトリ機構 (静的マウント・任意モジュールの読み込み)
├── handler.py              # UnifiedWidgetHandler (静的ファイル配信・403保護・GET/POST API ルーティング)
└── test_*.py               # 各モジュール・セキュリティ・API の単体・統合テスト群
```

## 拡張機構

環境変数 `OBS_WIDGETS_EXTENSIONS_DIR` で拡張ディレクトリを指定すると、その直下の
ディレクトリが静的ファイルとしてマウントされ、`server_modules/` 内の Python
モジュールが任意モジュールとして読み込まれます（本体側に同名モジュールがある場合は
本体側が優先）。環境変数が未設定の場合は、リポジトリ直下の `extensions/` があれば
それを使います。契約の詳細は [SPEC.md](../SPEC.md) を参照してください。

## モジュール別詳細

* **[version.py](version.py)**: アプリバージョン単一正本（`DEFAULT_APP_VERSION` / `APP_VERSION`）および `.git` 開発環境保護・配布パッケージ積極判定マーカー（`.obs-widgets-package.json`）による実行形態解決（`resolve_install_mode` / `resolve_app_version`）を提供。
* **[data_migration.py](data_migration.py)**: 旧版 `data/` 候補（`<BASE_DIR>/data` および親直下の `obs-widgets*` / `OBS_Widgets*` 兄弟フォルダ、深度 1・symlink 除外）の読み取り専用検出、手動指定パスの検証プレビュー、承認制の単一ロック原子コピー移行（稼働中 `logs/server.log` 非破壊退避・移行元保全＋`.migrated_to_external` 記録・既存ユーザー設定あり時 `409` 拒否・秘密値非露出）を担当。
* **[ed25519.py](ed25519.py)**: Python 標準ライブラリのみ・検証専用の RFC 8032 §5.1.7 Ed25519 署名検証器（`verify_ed25519`）。$S < L$・正規点エンコーディング・小位数公開鍵拒否を厳格検証し、秘密鍵処理を持ち込まない。
* **[updater.py](updater.py)** / **[updater_apply.py](updater_apply.py)**: 公式配布パッケージ（`obs-widgets`）向けの自己アップデーター基盤。固定リポジトリ／固定ホスト Allowlist の HTTPS 取得、`PINNED_RELEASE_PUBLIC_KEYS` 複数鍵ピン留め＋`ed25519.py` による `SHA256SUMS.txt.sig` の前段検証、`SHA256SUMS.txt` 定数時間照合、ZipSlip 防御展開、外部デタッチヘルパーによる置換・自動ロールバック・起動時未完トランザクション復旧を担当。
* **[config.py](config.py)**: `PORT`（既定 `8080`、環境変数 `OBS_WIDGETS_PORT` で変更可）、`TLS_PORT`（既定 `8443`、環境変数 `OBS_WIDGETS_TLS_PORT` で変更可。`1〜65535` 範囲外・非数値・TLS 有効時の HTTP との重複時は起動失敗）、`DATA_DIR`（`OBS_WIDGETS_DATA_DIR` 最優先 → `.git` 存在時は `BASE_DIR/data` → `.obs-widgets-package.json` 配布パッケージ時は OS 標準データ領域 → その他は `BASE_DIR/data`）、`resolve_data_file()` / `resolve_log_dir()` / 旧パスからの初回一本化移行、`CONFIG_FILE` (`twitch_config.json`)、`TLS_CERT_FILE` / `TLS_KEY_FILE` (`certs/`)、OBS 共通設定（`obs_ws_port`・`obs_scene_names`・`obs_media_sources`・`obs_filter_names`・`obs_audio_sources`・`keyboard_bgm_fade_out_ms`・`keyboard_bgm_fade_in_ms`・`streamer_name`・`obs_password`）およびお知らせバーのシーン連動割り当て（`ticker_scene_map`）の検証・読み書きを管理（`obs_scene_names` / `obs_media_sources` / `obs_filter_names` / `obs_audio_sources` は保存時にサーバー側 `_CONFIG_LOCK` 下でキー単位マージされ、非公開・拡張側固有キーを保全します。`obs_scene_names` は公開 8 スロット間の重複検証も行います）。また `build_outbound_ssl_context()` でサーバー発 HTTPS 用 `SSL_CONTEXT` を構築します（既定ストア → `certifi` → OS 候補パスの順でフォールバックし、証明書検証は常時有効）。カテゴリプリセットはコードに組み込まず、`twitch_config.json` の `category_presets` キーで定義します（サーバー起動時に読み込み）。
* **[ws_server.py](ws_server.py)**: Python 標準ライブラリのみで構成した RFC 6455 サーバー側 WebSocket ヘルパー（Issue #197）。ハンドシェイク検証（`Upgrade`/`Connection`/`Sec-WebSocket-Version: 13`/`Sec-WebSocket-Key`）、クライアント送信フレームの MASK 強制（未マスク時 Close `1002`）、受信フレーム／メッセージサイズ上限（既定 64 KiB、超過時 Close `1009`）、分割フレーム再構成、Ping/Pong 自動応答・生存監視、Close 対称終了、TLS `SSLSocket.pending()` 対応および `rfile` 先読み吸い出しを提供します。
* **[obs_hub.py](obs_hub.py)**: Issue #192 Phase 1 / #194 Phase 2a / #197 / #208 Phase 2c / #211 Phase 3 のサーバー側 OBS WebSocket Hub 基盤。OBS WebSocket v5 への単一常時接続・単一リーダースレッドでの `op=5`/`op=7` 振り分け・`epoch`/`seq` 世代管理・正規化スナップショット保持・初回 `partial` 同期の欠損項目軽量リトライ（1.0s→2.0s、最大 2 回）・トランスポート非依存の有界キュー付き購読（`HubStreamSubscription`）による WebSocket 配信（`GET /api/obs/hub/ws`、HTTP `:8080` / TLS `:8443` 両対応）および後方互換 SSE 配信（`GET /api/obs/hub/stream`、移行期間中維持・廃止時期未定）、状態＋観測メトリクス取得（`GET /api/obs/hub/state`：`ws`/`sse` 接続数、`obs` セッション状態、`server.http_slots`/`active_threads`/`config_requests`）、再接続要求（`POST /api/obs/hub/reconnect`）、ホワイトリスト 23 コマンド限定の送信 API（`POST /api/obs/hub/command` および最大 32 件のバッチ送信 `POST /api/obs/hub/batch`：Phase 2a の 9 コマンド `GetStreamStatus`, `GetCurrentProgramScene`, `GetSceneList`, `GetOutputList`, `GetStats`, `SetCurrentProgramScene`, `StopOutput`, `StopStream`, `BroadcastCustomEvent` ＋ Phase 2c の 14 コマンド `GetInputList`, `GetCanvasList`, `GetSceneItemList`, `GetGroupSceneItemList`, `GetSceneItemEnabled`, `GetSceneItemTransform`, `GetMediaInputStatus`, `GetSourceFilter`, `SetInputVolume`, `SetInputMute`, `SetSourceFilterEnabled`, `TriggerMediaInputAction`, `SetSceneItemEnabled`, `SetSceneItemTransform`）、および Hub 汎用キューを占有しない独立接続の単発スクリーンショット API（`POST /api/obs/screenshot`）を提供します。WebSocket 認証は URL クエリへのトークン露出を禁止（付与時は `400` 拒否・ログ非出力）し、`Origin: null` および多値 `Origin` を含む非同一オリジンを `101` 応答前に `403` 拒否した上で、ローカル同一オリジン接続は即時購読、非ローカル（LAN / iPad Safari）接続は `101` 応答後 3 秒以内の first-message auth（`{"type":"auth","token":"..."}`、`hmac.compare_digest` 検証、失敗・タイムアウト時は購読登録の副作用なく Close `4001`）を強制します。コマンド送信経路は引き続き既存 HTTP `POST /api/obs/hub/command` / `POST /api/obs/hub/batch` を維持します。Phase 3（#211）で移行済み UI は Hub 専任となり、`/obs-ws` トンネル・`obs_ws_tunnels` メトリクス・`obs_hub_enabled` 切替仕様は廃止されました（既存 `twitch_config.json` に残存するキーは無害に無視されます）。
* **[twitch_api.py](twitch_api.py)**: OAuth トークン検証（`REQUIRED_SCOPES` に加え `OPTIONAL_PINNED_COMMENT_SCOPES` の不足判定を分離返却）・自動リフレッシュ、Helix API 呼び出し、カテゴリ検索（`search_twitch_categories`）、チャット投稿＆無期限ピン留め・ピン照合（`send_twitch_chat_message` / `pin_twitch_chat_message` / `get_twitch_pinned_message`）、EventSub イベント購読登録。
* **[translator.py](translator.py)**: 外国語コメントの日本語翻訳（LRUキャッシュ・429クールダウン制御付き）。
* **[subtitle_lang.py](subtitle_lang.py)**: 音声認識字幕ちゃん (jimakuChan) 連動用の翻訳言語ステート管理（5分無発言で英語へ自動復帰）。
* **[subtitle_mute_link.py](subtitle_mute_link.py)**: 対象マイクの OBS ミュート状態と字幕ソース表示/非表示の連動モジュール（`data/voice_command_config.json` の `subtitle_mute_link` セクション駆動、復帰用状態は `data/subtitle_mute_link_state.json` へ原子的保存）。
* **[tts_state.py](tts_state.py)**: クライアント ID 単位で TTS 読み上げ状態（`speaking` / `queue_len` / `seq` / `updated_at`）をインメモリ管理し、TTL（既定 25 秒）自動失効と複数クライアント集約結果を返すモジュール（`GET /api/tts/status`・`POST /api/tts/state`）。
* **[voicevox.py](voicevox.py)**: VOICEVOX Engine (`127.0.0.1:50021`) の話者一覧取得・WAV 音声合成。
* **[youtube_chat.py](youtube_chat.py)**: InnerTube 方式による YouTube Live チャット・スパチャ・メンバーシップ監視およびテスト注入 (`inject_test_innertube_event`)。非公式 API のため仕様変更で動作しなくなる場合があります。
* **[youtube_live_api.py](youtube_live_api.py)**: Google OAuth 2.0 認可・YouTube Data API v3 による既存ストリーム一覧取得 (`liveStreams.list`)、自動開始/停止付き枠作成・紐づけ (`liveBroadcasts.insert` → `liveBroadcasts.bind`)、および任意カテゴリ指定時の動画カテゴリ設定 (`videos.list` → `videos.update`、失敗時は枠作成成功＋警告返却)。Python 標準ライブラリ (`urllib`) のみで動作し、`data/youtube_api_client_secret.json` / `data/youtube_api_state.json` が揃うまでは不活性（外部 API 未呼出）です。不在時・import 失敗時は関連エンドポイントのみ 404 化します。なお Google OAuth 2.0 認可のリダイレクト URI は仕様上 `http://localhost:8080/api/youtube/callback`（ポート `8080`）固定のため、`OBS_WIDGETS_PORT` 変更時は認可フロー非対応です。
* **[twitcasting_chat.py](twitcasting_chat.py)**: ツイキャス（TwitCasting）公式 API v2 の OAuth 2.0 認可 URL 生成・トークン交換・配信検出（`current_live`）・コメントポーリング（`comments`）・`feed_log` への配信境界記録およびテスト注入を担当。
* **[stream_prep.py](stream_prep.py)**: 配信準備補助ボード（`Admin/#stream-prep`）のバックエンド。`data/stream_prep.json` への単一 `RLock` 原子保存（`0o600` + `fsync` + `os.replace`）と破損退避、Twitch / YouTube Live / ツイキャスライブの非秘密連携状態集約（外部 API 未呼出）、タイトル＋カテゴリストック・プラットフォーム別テンプレート（`{title}` / `{category}` / `{end_time}` / `{date}` 1 パス置換）の検証、一括適用オーケストレーション（Twitch 既存 API 更新・YouTube 既存枠作成・ツイキャスコピー支援、部分失敗許容）、および Phase 2 の固定コメント別系統ストック（最大 20 件）・設定永続化・Twitch 2 段階投稿＆無期限ピン留め（`is_sent` 検証・`404` ピン単独リトライ・`409` 冪等）・OBS Hub `OBS_WEBSOCKET_OUTPUT_STARTED` 厳密一致によるオプトイン自動送信（遅延 0〜60 秒・実ピン照合含む重複防止）・非秘密診断ログ（直近 50 件）を担当。
* **[comment_viewer_users.py](comment_viewer_users.py)**: CommentViewer のユーザー台帳（プラットフォーム＋安定 ID ごとの呼び方・メモ・コメント回数等）を `data/comment_viewer_users.json` へ永続化。
* **[voice_command.py](voice_command.py)**: 音声認識字幕ちゃん連動の OBS 音声コマンド判定・実行（`data/voice_command_config.json` ホットリロード、ウェイクワード＋最長一致マッチング、音量・ミュート・フィルタ・ホットキー・離席切替）。
* **[away_state.py](away_state.py)** / **[away_reactors.py](away_reactors.py)**: 離席状態の単一管理ストアと、状態変化を例外隔離して購読する独立リアクタ群（Ticker 文言切替・マイクミュート自動復帰、`data/away_mic_mute_state.json` へ保存）。
* **[chatcanvas.py](chatcanvas.py)**: ChatCanvas 用のボカシ焼き込み済み静止画（PNG / JPEG、上限 10 MiB）のインメモリ共有ストアと SSE 配信（ディスク非保存、同時接続上限 8）。
* **[feed_log.py](feed_log.py)**: コメント・アラート履歴ログ（`data/logs/feed-YYYYMMDD.jsonl`）。既定では配信中（`stream` の `start`〜`end` 間）のみ記録します。`data/twitch_config.json` に `"feed_log": {"record_off_stream_comments": true}` が設定されている場合のみ、配信外の `comment` を `"off_stream": true` 付きで重複排除しつつ記録します（`alert` / `deletion` は配信外では記録しません。`feed_log` キーは `POST /api/twitch/save-config` の書き込み対象外です）。
* **[pngtuber_audio.py](pngtuber_audio.py)**: `PngTuber/` 向けの OBS 音声レベル計測・SSE ストリーム配信と設定管理（`data/pngtuber_config.json` → `pngtuber_config.example.json` → 既定値の順に読み込み、画像は `data/pngtuber_images/` を正本として管理）。外部 CLI/ライブラリを使わず、[obs_ws.py](obs_ws.py) 経由で obs-websocket (v5) の `InputVolumeMeters` を購読して対象ソース（`obs_input_name` 指定またはマイク入力自動選択）のレベル値を保持・通知します（録音・保存は行いません）。`GET /api/pngtuber/stream` (SSE) で即時プッシュし、`GET /api/pngtuber/level` の単発取得も維持します。ローカル画像パスはクライアントへ生パスを出さず `/api/pngtuber/image/<slot>` 経由で配信します。入力は設定ファイルのみで、ファイルの変更は自動検出して反映します（実行時の割当変更は外部ツールが設定を書き換える形で行います）。
* **[extensions.py](extensions.py)**: 拡張ディレクトリの解決、静的マウントの発見、任意モジュールの読み込み、任意モジュール不在時の警告補助を提供します。
* **[handler.py](handler.py)**: `/api/*` のルーティングと静的ファイル配信（機密ファイルへの直接 HTTP アクセスは `403 Forbidden` で保護）。`/api/status` では `tls_store_ok` をトップレベルに、詳細 `tls_store` を `can_write` 時のみ返します（`?refresh=1` は `can_write` 時のみ検証キャッシュをバイパス）。`GET /api/twitch/categories` および `POST /api/twitch/set-category` / `set-title` は公開側コア API として常時有効で、`Origin` + `_can_write` 保護を適用します。任意モジュールが不在の場合、関連 API は無効化されます（page_ready の合図だけは 200 で受け流します）。
