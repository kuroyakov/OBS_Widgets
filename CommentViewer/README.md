# `CommentViewer/` — Twitch ＆ YouTube Live ＆ ツイキャス統合コメント＆アラートビュワー

Twitch（IRC チャット ＆ EventSub アラート）、YouTube Live（チャット・スパチャ・メンバーシップ）、ツイキャス / TwitCasting（公式 API v2 コメント）を1つの透過オーバーレイに統合表示し、**外国語コメントの日本語自動翻訳**・**VOICEVOX ずんだもん等による音声読み上げ**・**音声認識字幕ちゃん (jimakuChan) の翻訳言語5分間自動切替**を行うウィジェットです。

## ファイル構成と主な責務

```text
CommentViewer/
├── README.md                # 本ドキュメント
├── index.html               # ステージ領域 (#viewer-stage) のみの配信オーバーレイ本体
├── settings.html            # 管理ページ（接続ステータス・設定・Twitch配信情報・YouTube枠作成・ユーザー台帳・テスト発火）
├── css/
│   ├── style.css            # コメントカード・アラートカード・アニメーションのスタイル
│   └── streamer.css         # 配信者モード (?mode=streamer) 専用スタイル (body.mode-streamer 配下のみ)
└── js/
    ├── settings.js          # 管理ページ（settings.html）のステータス・Twitch配信情報・YouTube枠作成・ユーザー台帳ロジック
    ├── state-settings.js    # DOM参照・VIEWER_MODE単一切り替え点・設定(settings)の読込/保存・重複ID排除
    ├── translator-jimaku.js # Chrome内蔵翻訳(直接＆OBS WebSocket×Chrome拡張ブリッジ)・Webフォールバック・字幕ちゃん連動
    ├── voicevox-tts.js      # VOICEVOX話者リスト取得・読み上げテキスト整形・音声合成再生キュー・読み上げ状態通知
    ├── feed-renderer.js     # Twitch/YouTube/TwitCastingバッジ生成・コメント/アラートDOM描画・配信者モード用コンパクト描画・重複耐性テスト発火
    ├── feed-logger.js       # コメント・アラート履歴送信 (/api/feed-log) とセッション状態復元
    ├── twitch-client.js     # Twitch IRC ＆ EventSub 接続・全イベント横断重複排除・マルチパケットテスト注入
    ├── youtube-poller.js    # YouTube Live ポーリング (/api/youtube/poll)・リロード時過去コメスキップ
    ├── twitcasting-poller.js # ツイキャス ポーリング (/api/twitcasting/poll)・リロード時過去コメスキップ
    └── streamer-mode.js     # 配信者モード (?mode=streamer) 専用コントローラ（通常モード時は不活性）
```

## 各JSモジュールの責務（`index.html` 読み込み順）

1. **[js/state-settings.js](js/state-settings.js)**
   * `API_BASE`、`VOICEVOX_DIRECT_URL`、全DOM要素の参照、設定オブジェクト `settings` の `localStorage` ＆ `server.py` 同期を管理。
   * **表示スタイル/テーマ切替 (`settings.theme`)**: `comic`（スト6風コミック吹き出し）と `default`（スタンダード・ダークグラス）をHUD選択またはURLパラメータ（`?theme=comic` / `?theme=default`）で即座に切替可能。
   * IRC と EventSub の二重受信や再送を防ぐ `markProcessed(id)` セットを管理。
   * 管理ページ（`/CommentViewer/settings.html`）から接続ステータス（Twitch IRC / EventSub / YouTube / VOICEVOX / 翻訳）、各種設定、OAuth 一括認可、Twitch 配信情報（現在タイトル・カテゴリ確認、タイトル変更、カテゴリ検索・変更）、YouTube 枠作成（既存ストリーム選択・任意カテゴリ指定と自動開始付き枠作成・カテゴリ部分失敗時の警告表示）、ユーザー台帳（呼び方・メモ）を操作可能（配信画面に出る `index.html` からは `#hud-panel` と `H` キー切替を撤去、`?hud=0` は互換維持のため無視）。
2. **[js/translator-jimaku.js](js/translator-jimaku.js)**
   * **多段翻訳パイプライン (`convertCommentToJapanese`)**:
     * **ステージ0-A（ローカル Chrome 内蔵翻訳）**: CommentViewer 自体を Chrome で開いている場合は、直接 `window.Translator` ＆ `window.LanguageDetector` でオンデバイス翻訳（高速・無料・429なし）。
     * **ステージ0-B（OBS ブラウザソース ⇄ OBS WebSocket ⇄ Chrome 拡張ブリッジ）**: CommentViewer を OBS のブラウザソース（CEF）で表示している場合、OBS WebSocket (`BroadcastCustomEvent` / `realm: 'obs-chrome-translate-v1'`) 経由で、裏で開いている Google Chrome の `jimakuChan-auto-lang` 拡張へ翻訳リクエスト（`CHROME_TRANSLATE_REQ`）を送信。本物の Chrome 側の `window.Translator` で高速・無料に日本語化して結果（`CHROME_TRANSLATE_RES`）を受け取ります。
     * **ステージ1〜3（Chrome を開いていない時のフォールバック）**: メモリキャッシュ（200件）＋ 配信スラング辞書 → ブラウザ直接 Google 翻訳（429時は60秒クールダウン） → `POST /api/translate` → MyMemory API。
   * 外国語コメントを翻訳した際、OBS WebSocket `BroadcastCustomEvent` と `POST /api/subtitle/lang` の両方で「音声認識字幕ちゃん」の翻訳先言語を該当言語へ切り替え、5分無発言で英語 (`en`) に自動復帰する `notifyForeignCommentToJimakuChan()`。
3. **[js/voicevox-tts.js](js/voicevox-tts.js)**
   * ローカル VOICEVOX Engine (`127.0.0.1:50021` 直接または `/api/voicevox/*` 経由) から話者一覧を取得し、コメントやアラートを順番に音声合成して再生するキュー (`enqueueTts`, `processTtsQueue`)。
   * 読み上げ開始・継続中ハートビート（5 秒間隔）・キュー完了・ページ離脱（`pagehide` / `beforeunload`）のタイミングで `POST /api/tts/state` へ best-effort で読み上げ状態（`speaking` / `idle`）を通知します。
4. **[js/feed-renderer.js](js/feed-renderer.js)**
   * プラットフォーム識別バッジ（🟣 Twitch / 🔴 YouTube / 🔵 ツイキャス）のSVG生成、コメントカード描画 (`handleIncomingChat`)、アラートカード描画 (`handleIncomingAlert`)、およびテスト発火 (`runTestTrigger`)。
   * ツイキャスのアバター画像はコメントペイロードの `from_user.image` を `avatarUrl` として表示します（URL 欠落時は頭文字アバターにフォールバックし、Twitch API は呼びません）。
5. **[js/feed-logger.js](js/feed-logger.js)**
   * 配信開始／終了マーカーに連動して `alert` / `deletion` を配信中のみ送信し、`comment` はサーバー側の設定変更（`twitch_config.json` の `feed_log.record_off_stream_comments`）をリロードなしで反映するため配信外でも `POST /api/feed-log` へ送信します（記録可否と `off_stream` 印の付与はサーバー側で判定）。リロード時は `GET /api/feed-log/status` からセッション状態を復元します。
   * 各コメント記録には `platform`（およびツイキャス配信時は配信枠 ID `movie_id`）が付与され、ツイキャス配信の開始・枠切替・終了境界も `kind: "movie"` として記録されます（配信枠ごとの集計・抽出に利用可能）。
6. **[js/twitch-client.js](js/twitch-client.js)**
   * Twitch IRC WebSocket と Twitch EventSub WebSocket の同時接続および横断的な重複排除（チャネポ・ビッツ・継続サブスクの通常チャット混入防止、および IRC `USERNOTICE` と EventSub の二重発火防止）。
7. **[js/youtube-poller.js](js/youtube-poller.js)**
   * 2秒間隔で `/api/youtube/poll` をポーリング（初回 `since=-1` でリロード前の過去コメント再読み上げを防止）。
8. **[js/twitcasting-poller.js](js/twitcasting-poller.js)**
   * 5秒間隔で `/api/twitcasting/poll` をポーリング（初回 `since=-1` でリロード前の過去コメント再読み上げを防止）。サーバー側 (`server/twitcasting_chat.py`) は非配信時15秒間隔・配信中30秒間隔で `current_live` を確認し、配信中のみ5秒間隔で `comments` を差分取得（`slice_id`）します。
9. **[js/streamer-mode.js](js/streamer-mode.js)**
   * `?mode=streamer` で開いた場合のみ有効化される配信者向け監視・緊急操作コントローラ（通常モード時は先頭で即 return し完全に不活性）。
   * `state-settings.js` の単一切り替え点 `VIEWER_MODE` により、VOICEVOX 読み上げ・FeedLog 記録・字幕ちゃん連動・Chrome 拡張翻訳ブリッジ・ブラウザ直接翻訳・設定書き込み・BroadcastChannel 同期・ステータス上書き・ユーザー台帳更新・リモートコマンド実行をすべて抑止し、OBS 側オーバーレイとの同時起動でも二重読み上げやログ重複を起こしません。
   * 最大300件のスクロールバック可能なタイムライン（未読カウンタ付き「最新へ戻る」、単一既読ライン、「イベントのみ」フィルタ、翻訳文＋原文併記、CLEARMSG/CLEARCHAT 削除マーク、`hype_train` / `stream.online` / `stream.offline` 表示）と、OBS WebSocket 共用接続によるステータスヘッダー（ON AIR/OFFLINE・経過時間・現在シーン・縦型出力・接続状態ドット・ドロップ警告）および折りたたみ式緊急操作ドロワー（離席トグル・2段階確認付き中断用シーン切替・チェックボックス付きモーダル確認による緊急配信停止）を提供します。
   * 中断用シーン切替ボタンは `shared/env-config.local.js` の `OBS_SCENE_NAMES.intermission` にシーン名を設定した場合のみ表示されます（既定は空文字で非表示）。

## 配信者モード（`?mode=streamer`）の使い方

iPad などの別端末ブラウザから `https://<MacのLAN IP>:8443/CommentViewer/index.html?mode=streamer`（または `http://localhost:8080/CommentViewer/index.html?mode=streamer`）を開くと、配信画面には映さない配信者本人向けのダークテーマ画面として起動します。

* 既存の OBS ブラウザソース（`?mode=streamer` なし、または `?theme=comic&hud=0`）と同時に開いても、配信者モード側からは読み上げ・FeedLog 送信・字幕連動・設定保存が一切発生しません。
* 公開単体構成（Controller 拡張未導入・中断用シーン未設定・離席 API 無効構成）でもエラーにならず、未対応の UI は自動的に非表示になります。

## セットアップ（配布パッケージ利用時）

このパッケージは同梱のウィジェットサーバー（Python 3、標準ライブラリのみ）を使います。

1. `twitch_config.example.json` を `twitch_config.json` にコピーし、以下を記入します。
   * `client_id` / `client_secret`: [Twitch 開発者コンソール](https://dev.twitch.tv/console) で作成したアプリの値。アプリの OAuth リダイレクト URL には `http://localhost:8080/api/twitch/callback` を登録してください。
   * `channel_name`: 自分の Twitch チャンネル名
   * `obs_password`: OBS WebSocket のパスワード（OBS の「ツール → WebSocket サーバー設定」で設定したもの）
2. パッケージのルートで `python3 server.py` を実行し、サーバーを起動します（http://localhost:8080 で待ち受けます）。
3. OBS のソースに「ブラウザ」を追加し、URL に `http://localhost:8080/CommentViewer/` を指定します。
4. 初回は CommentViewer の管理ページ（`http://localhost:8080/CommentViewer/settings.html`）にある認可ボタンから Twitch 認可を行います。認可が完了するとコメント表示とアラート（EventSub）、および同画面からの Twitch タイトル・カテゴリ確認・検索・変更が有効になります。
5. 任意機能:
   * 読み上げ: VOICEVOX Engine を起動し、`twitch_config.json` の `viewer_settings`（`tts_enabled` / `speaker_id` 等）を調整します。
   * YouTube Live 連携（チャット取得）: `youtube_handle`（または `youtube_video_id`）を設定します。
   * YouTube 枠作成（API 連携・任意）: Google Cloud Console で取得した OAuth クライアント JSON をルート直下に `youtube_api_client_secret.json` として配置し、`http://localhost:8080/CommentViewer/settings.html` から Google 認可・紐付け先ストリーム選択・枠作成（任意カテゴリ指定対応）を行えます（詳細はリポジトリの `docs/youtube_live_setup.md` を参照。ファイル未配置時は不活性のままです）。
   * ツイキャス（TwitCasting）連携（任意）:
     1. [ツイキャス開発者ページ](https://twitcasting.tv/developer.php) でアプリを新規登録し、**Callback URL** に `http://localhost:8080/api/twitcasting/callback` を設定します（ポートを変更している場合は `8080` を該当ポートに読み替えてください）。
     2. 発行された Client ID と Client Secret を `twitch_config.json` の `twitcasting_client_id` / `twitcasting_client_secret` に記入し、`python3 server.py` を起動します。
     3. PC 上のブラウザで `http://localhost:8080/CommentViewer/settings.html` を開き、「🔵 ツイキャス（TwitCasting）接続設定」の **「🔑 ツイキャス認可 / 再認可」** をクリックして認可を完了します（認可アカウントの `screen_id` が `twitcasting_user_id` へ自動補完されます）。
     4. ツイキャスのアクセストークン有効期限は約180日（リフレッシュトークンなし）です。期限が14日以内になるか失効した場合は管理ページに警告が表示されるため、「🔑 ツイキャス認可 / 再認可」から再認可してください。
     5. ツイキャス単体配信でコメントログ（`logs/feed-YYYYMMDD.jsonl`）を残したい場合は、`twitch_config.json` の `feed_log.record_off_stream_comments` を `true` に設定してください（各コメントに `platform` と `movie_id`、枠境界に `kind: "movie"` が記録されます）。
     6. 初回対応範囲外: コメント投稿・削除などの書き込み系 API、WebHook/Realtime 受信、アイテム（ギフト）専用アラート、合言葉配信・保護配信。
   * 字幕ちゃん連動・Chrome 内蔵翻訳ブリッジ: 同梱の `jimakuChan-auto-lang` 拡張を Chrome に読み込み、字幕ちゃんのページを開いておきます（手順は `jimakuChan-auto-lang/README.md` を参照）。
6. トラブルシューティング（TLS 証明書ストア警告が出る場合）:
   * 通常は追加パッケージなしで動作しますが、環境によってサーバー起動ログに `[TLS WARNING]` や `CERTIFICATE_VERIFY_FAILED` が出る場合は、macOS（python.org 版 Python）では `Install Certificates.command` を実行するか、`pip3 install certifi` または環境変数 `SSL_CERT_FILE` で CA バンドル（`.pem`）を指定してください。
