# `CommentViewer/` — Twitch ＆ YouTube Live ＆ ツイキャス統合コメント＆アラートビュワー

> **初めて導入する方へ**: まずは [セットアップ（配布パッケージ利用時）](#セットアップ配布パッケージ利用時) から読み始めてください。直前の「動作前提・構成イメージ」は全体概要のため、初回導入時は読み飛ばして問題ありません。

Twitch（IRC チャット ＆ EventSub アラート）、YouTube Live（チャット・スパチャ・メンバーシップ）、ツイキャス / TwitCasting（公式 API v2 コメント）を 1 つの透過オーバーレイに統合表示し、**外国語コメントの日本語自動翻訳**・**VOICEVOX ずんだもん等による音声読み上げ**・**音声認識字幕ちゃん（`jimakuChan`）の翻訳言語 5 分間自動切替**を行うウィジェットです。

## 動作前提・構成イメージ

- **必須環境**: Python 3（同梱の `python3 server.py`、標準ライブラリのみ）＋ OBS Studio
- **Twitch 連携**: Twitch 開発者コンソールで作成したアプリの Client ID / Client Secret
- **任意連携**:
  - **OBS WebSocket（ポート `4455`）**: Chrome 内蔵翻訳ブリッジ・配信者モードのステータス表示・緊急操作を使う場合に有効化
  - **VOICEVOX Engine**: コメント・アラートの音声読み上げを使う場合に起動（既定 `http://127.0.0.1:50021`）
  - **Chrome 拡張 `jimakuChan-auto-lang/`**: 音声認識字幕ちゃんの言語自動切替・Chrome 内蔵翻訳ブリッジを使う場合に導入
  - **YouTube Live / ツイキャス**: 必要に応じて設定を追加

```mermaid
flowchart LR
  Platforms["Twitch / YouTube Live / ツイキャス"] --> Server["python3 server.py<br/>(localhost:8080)"]
  Server --> Overlay["CommentViewer/index.html<br/>(OBS ブラウザソース)"]
  Server <--> Settings["CommentViewer/settings.html<br/>(管理・認可・設定・テスト発火)"]
  Overlay -.->|任意| VOICEVOX["VOICEVOX Engine<br/>(127.0.0.1:50021)"]
  Overlay -.->|OBS WebSocket| Jimaku["Chrome: 字幕ちゃん<br/>+ jimakuChan-auto-lang"]
  Server -.->|HTTPS :8443 任意| Streamer["配信者モード<br/>index.html?mode=streamer"]
```

## セットアップ（配布パッケージ利用時）

> **ツイキャス単体で利用する場合の最短ルート**:
> 以下の順に進めてください（Twitch 用の記入・認可は不要です）。
> 1. [0. Python を用意する（Windows 初回のみ）](#0-python-を用意するwindows-初回のみ)
> 2. [1. 設定ファイル（`data/twitch_config.json`）を作成する](#1-設定ファイルdatatwitch_configjsonを作成する)（Twitch 項目は空欄または `YOUR_...` のまま作成）
> 3. [2. ローカル統合サーバーを起動する](#2-ローカル統合サーバーを起動する)
> 4. [3. OBS にブラウザソースを追加する](#3-obs-にブラウザソースを追加する)
> 5. [5. 任意機能のセットアップ > ツイキャス（TwitCasting）連携](#ツイキャスtwitcasting連携)（※「4. 管理ページから Twitch 認可と動作確認を行う」は読み飛ばせます）

> 配布 ZIP の展開・OBS ブラウザソース追加・OBS WebSocket・LAN 経由 HTTPS などの共通手順は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) も参照してください。

### 0. Python を用意する（Windows 初回のみ）

ローカル統合サーバー（`server.py`）の実行には **Python 3** が必要です（標準ライブラリのみで動作するため `pip install` は不要です）。macOS / Linux で `python3` が使える場合はこの手順を飛ばして「1. 設定ファイルを作成する」へ進んでください。

1. [python.org のダウンロードページ](https://www.python.org/downloads/windows/) から Python を入手してインストールします。
2. **配布ファイル（Python Install Manager の `.msix`）をダブルクリックしても開けない場合**は、PowerShell を開いてダウンロードしたフォルダへ移動し、以下を順に実行します。
   ```powershell
   # 1) ダウンロードした Python Install Manager (.msix) を登録
   Add-AppxPackage .\python-manager-*.msix

   # 2) Python 本体を導入し、パス・関連付けを設定
   py install --configure -y
   ```
3. PowerShell（またはコマンドプロンプト）で `py --version` を実行し、`Python 3.x.x` と表示されれば導入完了です。

### 1. 設定ファイル（`data/twitch_config.json`）を作成する

パッケージ直下の `twitch_config.example.json` を `data/twitch_config.json` にコピーし（`data/` フォルダが無ければ作成）、利用するプラットフォームの項目を記入します（**メモ帳などで編集する際は、引用符に全角やスマートクォート `“ ”` を混ぜず、半角の直線 `"` だけを使用してください**）。旧ルート直下の `twitch_config.json` がある場合は初回起動時に自動で `data/twitch_config.json` へ移行されます。

- **Twitch を使う場合**:
  - `client_id` / `client_secret`: [Twitch 開発者コンソール](https://dev.twitch.tv/console) で作成したアプリの値。
    - アプリの **OAuth リダイレクト URL** には `http://localhost:8080/api/twitch/callback` を登録してください（ポートを変更している場合は `8080` を読み替え）。
  - `channel_name`: 自分の Twitch チャンネル名
- **ツイキャス単体で使う場合**: Twitch 関連項目は空欄（またはテンプレートの `YOUR_...` のまま）にして、[ツイキャス（TwitCasting）連携](#ツイキャスtwitcasting連携) で `twitcasting_client_id` / `twitcasting_client_secret` を記入します。
- `obs_password`: OBS WebSocket のパスワード（OBS の「ツール → WebSocket サーバー設定」で設定したもの。OBS 連携を使わない場合は空欄または `YOUR_OBS_PASSWORD` のまま可）

### 2. ローカル統合サーバーを起動する

パッケージのルートフォルダでサーバーを起動します（`http://localhost:8080` で待ち受けます）。

- **Windows（コマンド起動・推奨）**: PowerShell またはコマンドプロンプトでパッケージのルートフォルダを開き、以下を実行します（Windows では `python3` ではなく `py` または `python` を使います）。
  ```powershell
  py server.py
  ```
  （`py` が使えない環境では `python server.py` を実行してください。）
- **Windows（ダブルクリック起動）**: エクスプローラーで `server.py` をダブルクリックしても起動できます（作業ディレクトリや `data/twitch_config.json` の参照はスクリプト位置基準で行われます）。
  - `.py` ファイルが Python に関連付けられている必要があります。
  - 開いた黒いコンソール窓を閉じるとサーバーが停止するため、配信中は開いたままにしてください（終了時は `Ctrl+C` または窓を閉じる）。
  - 起動に失敗するとコンソール窓がすぐ閉じてエラー内容が読めないため、うまく起動しない場合は PowerShell / コマンドプロンプトから `py server.py` を実行してエラーを確認してください。
- **macOS / Linux**:
  ```bash
  python3 server.py
  ```

### 3. OBS にブラウザソースを追加する

1. OBS のソースに **「ブラウザ」** を追加します（「ローカルファイル」のチェックは外したまま）。
2. **URL**: `http://localhost:8080/CommentViewer/`（テーマ指定例: `?theme=comic` / `?theme=default`）
3. **幅 / 高さ**: 配信レイアウトに合わせて設定します（例: `500` × `900` や `1920` × `1080`）。

### 4. 管理ページから Twitch 認可と動作確認を行う

1. PC のブラウザで管理ページ `http://localhost:8080/CommentViewer/settings.html` を開きます。
2. 画面内の **「🔑 Twitch 認可」**（または **「🔑 Twitch 全スコープを一括認可する」**）ボタンから **Twitch OAuth 認可** を完了します（コメント表示・EventSub アラート・同画面からの Twitch タイトル／カテゴリ変更が有効になります）。
3. **動作確認**: 管理ページの **「🧪 テスト発火・画面操作」** から **「⚡ サンプル一括テスト」**（または各種テストボタン）を押し、OBS 側の `CommentViewer` にテストコメント／アラートが表示されれば基本セットアップ完了です。

### 5. 任意機能のセットアップ

- **VOICEVOX 読み上げ**:
  - VOICEVOX Engine を起動し、管理ページ（`http://localhost:8080/CommentViewer/settings.html`）から読み上げ ON/OFF・話者・速度・音量を調整します（設定は `data/twitch_config.json` の `viewer_settings` に自動保存されます）。
- **YouTube Live チャット取得**:
  - `data/twitch_config.json` の `youtube_handle`（または `youtube_video_id`）を設定します。
- **YouTube 配信枠作成（API 連携）**:
  - Google Cloud Console で取得した OAuth クライアント JSON を `data/youtube_api_client_secret.json` として配置すると、管理ページから Google 認可・紐付け先ストリーム選択・枠作成（任意カテゴリ指定対応）を行えます（詳細手順は [../docs/youtube_live_setup.md](../docs/youtube_live_setup.md) を参照。ファイル未配置時は不活性のままです）。
- **音声認識字幕ちゃん連動 ＆ Chrome 内蔵翻訳ブリッジ**:
  - 同梱の `jimakuChan-auto-lang/` を Chrome に読み込み、拡張オプションへ API トークンを設定したうえで字幕ちゃんページを開いておきます（手順は [../jimakuChan-auto-lang/README.md](../jimakuChan-auto-lang/README.md) を参照）。

#### ツイキャス（TwitCasting）連携

1. [ツイキャス開発者ページ](https://twitcasting.tv/developer.php) でアプリを新規登録し、**Callback URL** に `http://localhost:8080/api/twitcasting/callback` を設定します（ポート変更時は `8080` を読み替え）。
2. 発行された Client ID / Client Secret を `data/twitch_config.json` の `twitcasting_client_id` / `twitcasting_client_secret` に記入し、ローカル統合サーバーを起動（すでに起動中なら再起動）します。
   - **重要（コメントログを残す場合）**: feed ログ（`data/logs/feed-YYYYMMDD.jsonl`）は既定で Twitch 配信マーカーに連動するため、**ツイキャス単体配信でコメントログを残す場合は `data/twitch_config.json` の `feed_log.record_off_stream_comments` を `true` に設定してください**。なお、`data/logs/` フォルダは最初の記録時に自動作成されるため、起動直後にフォルダが無くても異常ではありません。
3. 管理ページ（`http://localhost:8080/CommentViewer/settings.html`）を開き、「🔵 ツイキャス（TwitCasting）接続設定」の **「🔑 ツイキャス認可 / 再認可」** を実行します（`twitcasting_user_id` は認可アカウントの `screen_id` が自動補完されます）。
   - **認可ボタンが押せない（無効になっている）場合**:
     - 「🔑 ツイキャス認可 / 再認可」ボタンは常時表示されますが、`data/twitch_config.json` が見つからない・読み込めない・`twitcasting_client_id` / `twitcasting_client_secret` が未記入の場合は無効状態となり、ボタンの下に押せない理由が表示されます。
     - `data/twitch_config.json` に書式エラー（スマートクォート `“ ”` の混入、末尾カンマなど）がある場合は、管理ページ上部に **読込エラーバナー**（行・列番号付き）が表示されます。引用符は半角の直線 `"` のみを使用してください。
     - 秘密情報（Client Secret 等）を画面に表示・共有せずに設定の読込状態だけを確認したい場合は、パッケージのルートフォルダで以下を実行します（`True` / `False` のみ出力され、値は表示されません）。
       ```powershell
       # Windows（macOS / Linux は py を python3 に読み替え）
       py -c "import json; d=json.load(open('data/twitch_config.json', encoding='utf-8')); print({k: bool(str(d.get(k) or '').strip()) for k in ('twitcasting_client_id','twitcasting_client_secret')})"
       ```
       - 正常かつ記入済みなら `{'twitcasting_client_id': True, 'twitcasting_client_secret': True}` と表示されます。
       - `False` が出る場合はキー未記入、`JSONDecodeError` が出る場合は書式エラー（スマートクォート混入等）です。
4. アクセストークン有効期限は約 180 日（リフレッシュトークンなし）です。期限 14 日以内または失効時は管理ページに警告が出るため再認可してください。
5. 初回対応範囲外: コメント投稿・削除等の書込 API、WebHook/Realtime 受信、アイテム専用アラート、合言葉・保護配信。

## 使い方・カスタマイズ

- **表示テーマ切替**: 管理ページ（`settings.html`）または URL パラメータ（`?theme=comic` スト6風コミック吹き出し / `?theme=default` ダークグラス）で即座に切り替えられます。
- **スタンプのみのコメントを非表示（Stamp Alert 併用向け）**: 管理ページ（`settings.html`）の「🎨 表示スタイル」→「スタンプのみのコメントを非表示（Stamp Alert 併用向け）」（`viewer_settings.hide_emote_only`、**既定 OFF**）を ON にすると、通常オーバーレイにおいて Twitch エモートまたは YouTube カスタム絵文字のみ（空白混在を含む）で構成されたコメントの表示・翻訳・字幕連動・VOICEVOX 読み上げをスキップします。テキスト付きコメント（テキスト＋スタンプ混在）・Unicode 標準絵文字のみ・ツイキャス・アラート・配信者モード（`?mode=streamer`）は非表示対象外です。なお、非表示になったコメントも重複排除・ユーザー台帳来訪記録・履歴（FeedLog）には従来どおり記録されます。
- **管理ページ（`settings.html`）でできること**: 接続ステータス確認（Twitch / YouTube / ツイキャス / VOICEVOX / 翻訳）、読み上げ・翻訳・表示件数設定、スタンプのみコメント非表示切替、Twitch タイトル／カテゴリ変更、YouTube 枠作成、ユーザー台帳（呼び方・メモ）、テスト発火。
- **配信者モード（`?mode=streamer`）**:
  - 配信画面には映さない配信者本人向けのダークテーマ監視・緊急操作画面です。
  - PC からは `http://localhost:8080/CommentViewer/index.html?mode=streamer`、iPad 等の LAN 端末からは `https://<PCのLAN IP または ホスト名.local>:8443/CommentViewer/index.html?mode=streamer` を開きます（HTTPS 設定は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md#5-lan-経由ipad-等での-https-アクセス手順) を参照）。
  - OBS 側の通常オーバーレイと同時に開いても、配信者モード側からは読み上げ・FeedLog 送信・字幕連動・設定保存は一切発生しません。
  - 中断用シーン切替ボタンは `data/twitch_config.json` の `obs_scene_names.intermission`（`/api/config` 経由で自動反映。統合管理画面の「お知らせバー」タブの Intermission シーン連動と共通設定です）にシーン名を設定した場合のみ表示されます（既定は空文字で非表示）。未導入の拡張機能 UI も自動で非表示になります。

## トラブル切り分け

- **サーバー起動ログに `[TLS WARNING]` や `CERTIFICATE_VERIFY_FAILED` が出る**:
  - macOS（python.org 版 Python）では `Install Certificates.command` を実行するか、`pip3 install certifi` または環境変数 `SSL_CERT_FILE` で CA バンドル（`.pem`）を指定してください（詳細は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md#トラブル-tls-warning-や-certificate_verify_failed-が出る場合)）。
- **コメントが出ない / EventSub アラートが来ない**:
  - `http://localhost:8080/CommentViewer/settings.html` で接続ステータスを確認し、Twitch 認可が完了しているか・`data/twitch_config.json` の `channel_name` が正しいか確認してください。
- **読み上げが鳴らない**:
  - VOICEVOX Engine が起動しているか、管理ページの VOICEVOX 接続ステータスと **「VOICEVOX 読み上げ」** チェックを確認してください。

---

## 開発者向け情報

### ファイル構成と主な責務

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
    ├── feed-logger.js       # コメント・アラート履歴送信 (/api/feed-log) とセッション状態復元
    ├── translator-jimaku.js # Chrome内蔵翻訳(直接＆OBS WebSocket×Chrome拡張ブリッジ)・Webフォールバック・字幕ちゃん連動
    ├── voicevox-tts.js      # VOICEVOX話者リスト取得・読み上げテキスト整形・音声合成再生キュー・読み上げ状態通知
    ├── feed-renderer.js     # Twitch/YouTube/TwitCastingバッジ生成・コメント/アラートDOM描画・配信者モード用コンパクト描画・重複耐性テスト発火
    ├── twitch-client.js     # Twitch IRC ＆ EventSub 接続・全イベント横断重複排除・マルチパケットテスト注入
    ├── youtube-poller.js    # YouTube Live ポーリング (/api/youtube/poll)・リロード時過去コメスキップ
    ├── twitcasting-poller.js # ツイキャス ポーリング (/api/twitcasting/poll)・リロード時過去コメスキップ
    └── streamer-mode.js     # 配信者モード (?mode=streamer) 専用コントローラ（通常モード時は不活性）
```

### 各 JS モジュールの責務（`index.html` 読み込み順）

1. **[js/state-settings.js](js/state-settings.js)**
   - `API_BASE`、`VOICEVOX_DIRECT_URL`、全 DOM 要素の参照、設定オブジェクト `settings` の `localStorage` ＆ `server.py` 同期、`VIEWER_MODE` 単一切り替え点、IRC / EventSub 横断重複排除用 `markProcessed(id)` を管理します。
   - 配信画面に出る `index.html` からは `#hud-panel` と `H` キー切替を撤去済み（`?hud=0` は互換維持のため無視）。設定操作はすべて `settings.html` へ集約しています。
2. **[js/feed-logger.js](js/feed-logger.js)**
   - 配信開始／終了マーカーに連動して `alert` / `deletion` を配信中のみ送信し、`comment` は `data/twitch_config.json` の `feed_log.record_off_stream_comments` をリロードなしで反映するため配信外でも `POST /api/feed-log` へ送信します（記録可否と `off_stream` 印の付与はサーバー側で判定）。リロード時は `GET /api/feed-log/status` からセッション状態を復元します。
   - 各コメント記録に `platform`（ツイキャス時は `movie_id`）が付与され、ツイキャス配信の開始・枠切替・終了境界も `kind: "movie"` として記録されます。
3. **[js/translator-jimaku.js](js/translator-jimaku.js)**
   - **多段翻訳パイプライン（`convertCommentToJapanese`）**:
     - **ステージ 0-A**: Chrome で直接開いている場合は `window.Translator` / `window.LanguageDetector` でオンデバイス翻訳。
     - **ステージ 0-B**: OBS ブラウザソース（CEF）時は OBS WebSocket（`realm: 'obs-chrome-translate-v1'`）経由で Chrome 側 `jimakuChan-auto-lang` 拡張へ `CHROME_TRANSLATE_REQ` を送り、`CHROME_TRANSLATE_RES` を受信。
     - **ステージ 1〜3（フォールバック）**: メモリキャッシュ（200 件）＋配信スラング辞書 → ブラウザ直接 Google 翻訳（429 時は 60 秒クールダウン） → `POST /api/translate` → MyMemory API。
   - 外国語コメント翻訳時、OBS WebSocket と `POST /api/subtitle/lang` の両方で字幕ちゃんの翻訳先言語を切り替え、5 分無発言で英語（`en`）に自動復帰します（`notifyForeignCommentToJimakuChan()`）。
4. **[js/voicevox-tts.js](js/voicevox-tts.js)**
   - ローカル VOICEVOX Engine（`127.0.0.1:50021` 直接または `/api/voicevox/*` 経由）で音声合成再生キューを実行し、読み上げ開始・5 秒ハートビート・完了・ページ離脱時に `POST /api/tts/state` へ best-effort で通知します。
5. **[js/feed-renderer.js](js/feed-renderer.js)**
   - プラットフォーム識別バッジ（Twitch / YouTube / ツイキャス）の SVG 生成、コメント／アラートカード描画、テスト発火（`runTestTrigger`）を担当します。ツイキャスのアバターは `from_user.image` を使用し、欠落時は頭文字アバターへフォールバックします。
6. **[js/twitch-client.js](js/twitch-client.js)**
   - Twitch IRC WebSocket と Twitch EventSub WebSocket の同時接続および横断重複排除を担当します。
7. **[js/youtube-poller.js](js/youtube-poller.js)**
   - 2 秒間隔で `/api/youtube/poll` をポーリング（初回 `since=-1` で過去コメント再読み上げを防止）。
8. **[js/twitcasting-poller.js](js/twitcasting-poller.js)**
   - 5 秒間隔で `/api/twitcasting/poll` をポーリング（初回 `since=-1`）。サーバー側（`server/twitcasting_chat.py`）は非配信時 15 秒・配信中 30 秒間隔で `current_live` を確認し、配信中のみ 5 秒間隔で `comments` を差分取得（`slice_id`）します。
9. **[js/streamer-mode.js](js/streamer-mode.js)**
   - `?mode=streamer` 時のみ有効化される監視・緊急操作コントローラ（通常モード時は即 return）。最大 300 件のスクロールバック・未読カウンタ・単一既読ライン・イベントフィルタ・OBS ステータスヘッダー・折りたたみ式緊急操作ドロワー（離席トグル・2 段階確認付き中断シーン切替・確認モーダル付き緊急配信停止）を提供します。
