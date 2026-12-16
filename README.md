# OBS_Widgets

Twitch / YouTube Live / ツイキャス配信のための OBS Studio 向けウィジェット集です。コメント表示、PNGアバター、時計、お知らせバー、安心画面共有＋注記などを、1つの統合アプリで提供します。

**WindowsではPythonのインストール不要**（同梱済み）。ZIPを展開してOBSにLuaスクリプトを登録するだけで、OBSの起動・終了に合わせてローカルサーバーが自動で立ち上がります。設定は管理画面のウィザードから行い、設定ファイルの手編集は不要です。

![統合管理画面と配信画面](docs/images/hero-admin-stream.jpg)

*統合管理画面（初回セットアップウィザード）と、時計・コメント・お知らせバー・PNGアバターを表示した配信画面*

## 含まれるもの

| 名前 | 内容 |
| :--- | :--- |
| **統合管理画面** | 初回セットアップウィザード・初回セットアップウィザード・外部連携ガイド（Twitch / ツイキャス / YouTube）・OBS 接続テスト・ウィジェット見た目設定・お知らせバー編集 |
| **コメント＆リスナー管理** | Twitch ＆ YouTube Live ＆ ツイキャス統合コメント＆アラートビュワー（自動翻訳・VOICEVOX 読み上げ・字幕連動） |
| **PNGアバター** | OBS の音声レベルに連動する口パク・瞬き付き PNGTuber オーバーレイ |
| **お知らせバー** | 配信画面上部・下部のスクロールティッカー |
| **時計** | 日付・曜日・デジタル時計ウィジェット |
| **エンドロール** | わんコメ連携エンドロール（チャット参加者自動集計。統合版同梱＋単独配布 `endroll` あり） |
| **スタンプ演出** | Twitch IRC 直接接続のスタンプカットインアラート |
| **MIDI鍵盤表示** | MIDI 鍵盤ビジュアライザー（Web MIDI API） |
| **安心画面共有＋注記** | 画面を共有する前に個人情報をモザイクで隠して焼き込み、そのまま手描き注記もできる統合キャンバス。生キャプチャは編集ブラウザの外へ出ません |
| **音声コマンド** | 音声認識字幕ちゃん連動の OBS 音声コマンド設定・実行バックエンド |
| **jimakuChan-auto-lang** | 音声認識字幕ちゃんの翻訳言語自動切替・音声コマンド連携 Chrome 拡張 |
| **server/** | 上記を配信するローカル Web サーバー（HTTP `8080` / TLS `8443`）と拡張機構 |

各ウィジェットの導入手順はそれぞれのフォルダ内の `README.md` が正本です。OBS WebSocket・サーバー起動・API トークン確認・Chrome 拡張読み込みなどの共通手順は [docs/COMMON_SETUP.md](docs/COMMON_SETUP.md) にまとめています。

## 安心画面共有＋注記

画面共有で一番怖いのは、見せたくない個人情報まで映ってしまうことです。安心画面共有では、キャプチャした画面をまず編集画面で確認し、隠したい箇所にモザイクを焼き込んでから配信へ出します。生キャプチャは編集ブラウザの外へ送信されません。共有した画面には、そのままペン・矢印・図形で手描き注記もできます。

![安心画面共有＋注記（編集画面）](docs/images/chatcanvas-annotate.jpg)

*個人情報をモザイクで隠し、赤枠と手描きで注記した編集画面*

| 見せたい範囲だけ切り取る | 隠したい箇所だけ消す |
| :--- | :--- |
| ![見せる](docs/images/chatcanvas-show.jpg) | ![隠す](docs/images/chatcanvas-hide.jpg) |

![配信画面での表示例](docs/images/chatcanvas-on-stream.jpg)

*配信画面に映っている状態（マスク済み共有画像＋注記）*

## セットアップ（配布パッケージ利用時）

配布形態は **統合パッケージ（`obs-widgets-vX.Y.Z`）** に一本化しています（わんコメ専用テンプレートの `EndRoll` のみ単独配布 `endroll-vX.Y.Z.zip` も継続提供）。

### 統合パッケージの導入（Lua 導入 3 ステップ・推奨）

1. **ZIP を固定フォルダへ展開する（解凍場所固定）**
   - **Windows (64-bit)**: Releases から `obs-widgets-vX.Y.Z-win64.zip` をダウンロードして展開します。`python/` フォルダに Windows Embeddable Python が同梱されているため、**別途 Python をインストールする必要はありません**。
   - **macOS / Linux（または Python 導入済みの環境）**: `obs-widgets-vX.Y.Z.zip` をダウンロードして展開します（Python 3 が必要です）。
   - **重要（解凍場所を固定してください）**: OBS のスクリプト登録パスが展開先フォルダを参照します。デスクトップやダウンロードフォルダでの一時展開は避け、`C:\OBS_Widgets\` や `~/OBS_Widgets/` のような**固定フォルダへ展開し、登録後はフォルダを移動・リネームしないでください**。
2. **OBS Studio に Lua ランチャーを登録する**
   - OBS Studio を開き、メニューの **「ツール」→「スクリプト」** から **「＋」** を押し、展開フォルダ内の `obs_widgets_launcher.lua` を登録します。
   - 登録すると OBS 起動時にローカルサーバーが自動起動（Windows は窓なし）し、OBS 終了時に自動停止します（macOS / Linux では展開フォルダで `python3 server.py` を手動起動することもできます）。
3. **管理画面を開いて初回セットアップを完了する**
   - スクリプト画面の **「管理画面を開く」** ボタン（またはブラウザで `http://localhost:8080/admin/`）を開き、初回セットアップウィザードに沿って機能選択・OBS 接続テスト・OBS ブラウザソース登録を行います。

### アップデート時の設定引き継ぎ（`data/` フォルダ）

設定・認証情報・ログ・証明書・PNGTuber 画像の正本は展開フォルダ内の `data/` フォルダに集約されています。新バージョンへ更新する際は以下の手順で引き継いでください（既存フォルダへの上書き展開ではなく、新フォルダ展開＋`data/` コピーを推奨します）。

1. **OBS Studio を終了**し、ローカルサーバーが完全に停止していることを確認します。
2. 新しいバージョンの ZIP を別の固定フォルダ（例: `C:\OBS_Widgets_v1.1.0\`）へ展開します。
3. 旧フォルダ内の `data/` フォルダを、新しい展開フォルダ直下へ丸ごとコピーします。
4. OBS Studio を起動し、「ツール → スクリプト」から旧フォルダの `obs_widgets_launcher.lua` を削除して、新フォルダの `obs_widgets_launcher.lua` を登録し直します。

### EndRoll（わんコメ連携エンドロール）の導入導線

- `EndRoll/` は統合パッケージ内に同梱されているほか、単独パッケージ（`endroll-vX.Y.Z.zip`）でも入手できます。
- `EndRoll/index.html` はわんコメの OneSDK（`../../preset/__origin/js/onesdk.js`）を相対参照するため、**`http://localhost:8080/EndRoll/index.html` では動作しません**（OneSDK 未検出になります）。
- 必ず展開フォルダ内の `EndRoll/` を**わんコメの `templates` フォルダの 2 階層下（例: `templates/custom/EndRoll/`）へコピー**し、OBS のブラウザソースで **「ローカルファイル」にチェックを入れて `EndRoll/index.html` を指定**してください（詳細: [EndRoll/README.md](EndRoll/README.md)）。

### 過去の単体ウィジェット配布版について

- 旧来の単体ウィジェット配布パッケージ（`clock` / `commentviewer` / `pngtuber` 等）は統合版 `obs-widgets` へ一本化しました。過去の単体版が必要な場合は GitHub の既存 Releases を参照してください（新規保守対象外）。
- Chrome 拡張機能 `twitch-audio-panner`（MixConsole）は独立リポジトリ [kuroyakov/mix-console](https://github.com/kuroyakov/mix-console) へ切り出しました。過去リリース（`twitch-audio-panner-v0.1.0`〜`v0.1.2`）は引き続き本リポジトリの [Releases](https://github.com/kuroyakov/OBS_Widgets/releases) に残っています。

## 使い方

### リポジトリから動かす

```bash
git clone <this repository>
cd OBS_Widgets
python3 server.py
```

サーバー起動後、ブラウザで `http://localhost:8080/admin/`を開くと**統合管理画面**が表示され、初回アクセス時は**セットアップウィザード**が自動で開きます（使う機能の選択、OBS WebSocket 接続テスト、配信者名・チャンネル設定、OBS ブラウザソース URL コピーを案内します）。

ブラウザソースの URL は `http://localhost:8080/<WidgetName>/` の形式です（統合管理画面の各機能カードからワンクリックでコピーできます。なお、`EndRoll` のみわんコメ配置＋ローカルファイル指定が必要です）。

### 設定

- **統合管理画面・初回セットアップウィザード（推奨）**: `http://localhost:8080/admin/`から、機能の有効/無効切替、OBS 接続テスト、共通設定（OBS ポート/パスワード・配信者名・チャンネル名）、外部連携（Twitch / ツイキャス / YouTube 枠作成の認証情報入力・OAuth 認可・接続テスト）、時計・お知らせバー・スタンプ演出・コメント＆リスナー管理の見た目設定（プリセット＋カスタム CSS）、お知らせバーの文面編集を行えます。

- Twitch / YouTube / ツイキャス連携: 統合管理画面（`http://localhost:8080/admin/#integrations`）の「外部連携」タブに表示される手順ガイドに沿って、各プラットフォームの開発者コンソールで取得した Client ID / Client Secret を画面から入力・保存し、そのまま OAuth 認可と接続テストを実行できます（設定ファイルの手編集やサーバー再起動は不要で、保存先は `data/` に集約されます。なお、YouTube コメント読み取りのみの場合は開発者登録不要で、共通設定に YouTube ハンドルを入力するだけで利用できます）。配信中のタイトル・カテゴリ変更や枠作成などの日常操作は `CommentViewer/settings.html` から行えます。
- YouTube 枠作成（API 連携・任意）: 統合管理画面の「外部連携」タブから Google Cloud のクライアント JSON ファイルを選択／ドロップ（または Client ID / Secret を手入力）して保存すると `data/youtube_api_client_secret.json` へ自動保存され、サーバー再起動なしで Google 認可・接続テストへ進めます（詳細手順は [docs/youtube_live_setup.md](docs/youtube_live_setup.md)、データ取り扱い方針は [PRIVACY.md](PRIVACY.md) を参照）。
- PngTuber: サーバー起動後にブラウザで設定ページ（`http://localhost:8080/PngTuber/settings.html`）を開いて、画像（4枚1組）・しきい値・対象マイクを設定できます（`data/pngtuber_config.json` と `data/pngtuber_images/` に自動保存されます。手動編集する場合は `pngtuber_config.example.json` を `data/pngtuber_config.json` にコピーして使います。動作前提や詳細は [PngTuber/README.md](PngTuber/README.md) を参照）。
- OBS 共通設定（パスワード・ポート・シーン名・ソース名・フィルタ名等）: 正本は `data/twitch_config.json` に一元保存され、各ウィジェットへ `GET /api/config` 経由で自動反映されます（旧 `shared/env-config.local.js` の手動編集は不要。既存ファイルは初回起動時に `data/twitch_config.json` へ自動移行されます）。
- **待ち受けポートの変更（既定 `8080` / TLS `8443` と競合する場合）**:
  - サーバー側: 環境変数 `OBS_WIDGETS_PORT`（HTTP）と `OBS_WIDGETS_TLS_PORT`（HTTPS）で変更できます（例: `OBS_WIDGETS_PORT=18080 python3 server.py`）。不正値（非数値・`1〜65535` 範囲外・TLS 有効時の HTTP と TLS の重複）を指定した場合はエラーを出して起動を中止します。
  - サーバー経由（`http://localhost:<PORT>/...`）で開くウィジェットは接続先ポートを自動追従するため追加設定は不要です（`file://` 直接起動時のみ既定 `8080` へ接続します）。
  - Chrome 拡張 `jimakuChan-auto-lang`: `chrome://extensions` から対象拡張機能の「拡張機能のオプション」を開き、統合サーバーのポート番号を変更・保存してください（既定値 `8080`）。
  - **ポート `8080` 固定の制約（YouTube OAuth 認可）**: YouTube Live 枠作成 API の Google OAuth 2.0 認可リダイレクト URI は仕様上 `http://localhost:8080/api/youtube/callback`（ポート `8080`）固定です。`OBS_WIDGETS_PORT` を `8080` 以外に変更している場合は `/api/youtube/auth` / `/api/youtube/callback` による YouTube 認可は利用できないため、YouTube 認可を行う場合は既定ポート `8080` で起動してください。
  - **セキュリティ注意（TLS ポート `8443` / `/obs-ws` トンネル利用時）**:
    - TLS（ポート `8443`）および `/obs-ws` トンネルを利用する場合は、**OBS 側の「ツール → WebSocket サーバー設定」でパスワード認証を必ず有効にしてください**（設定したパスワードを `data/twitch_config.json` の `obs_password` または設定 API 経由で保存します）。
    - ポート `8443` をルーターのポート開放等でインターネット側へ公開せず、信頼された自宅 LAN 内でのみ使用してください。

- **TLS 証明書ストアの警告 (`CERTIFICATE_VERIFY_FAILED` / `tls_store_ok: false`) が出る場合**:
  - サーバーは Python 標準ライブラリのみで動作し、OS の CA バンドルを自動探索しますが、環境によっては CA 証明書が見つからないことがあります。
  - macOS（python.org 版 Python）の場合は `/Applications/Python 3.x/Install Certificates.command` を実行してください。その他の環境では `pip3 install certifi` を実行するか、環境変数 `SSL_CERT_FILE` に CA バンドル（`.pem`）を指定してください。

設定ファイルの実物（トークン等を含むもの）は `.gitignore` で除外されており、リポジトリには含まれません。

## 設計

アーキテクチャとモジュール間契約は [SPEC.md](SPEC.md) にまとめています。自分の配信環境向けの追加ウィジェットやサーバーモジュールは、拡張ディレクトリ機構（`OBS_WIDGETS_EXTENSIONS_DIR`）で本体に手を入れずに足せます。

## サポートについて

質問・不具合報告・要望は [GitHub Issues](https://github.com/kuroyakov/OBS_Widgets/issues) で受け付けています。個人開発のため、対応や返信は保証できませんが、報告は今後の改善の参考にさせていただきます。秘密情報（Client Secret、トークン、パスワード等）をIssueに貼らないでください。

## 免責事項 (Disclaimer)

* 本プロジェクトは個人開発によるオープンソースの配信支援ツール群であり、OBS Project、Twitch Interactive, Inc.、Google LLC (YouTube)、および各関連企業の公式製品ではありません。
* YouTube Live チャット取得機能は非公式内部 API を利用した実験的機能です。仕様変更等により予告なく利用できなくなる場合があります。
* 本ソフトウェアの利用により発生したいかなるトラブルや損害に対しても、開発者は一切の責任を負いません。自己責任のもとでご利用ください。

## 関連ツール・謝辞

本プロジェクトは以下の素晴らしいソフトウェア・サービスの存在により成り立っています。開発者の皆様に深く感謝いたします。

* [OBS Studio / obs-websocket](https://obsproject.com/)
* [VOICEVOX](https://voicevox.hiroshiba.jp/) (AI 音声合成ソフトウェア)
* [わんコメ (OneComme)](https://onecomme.com/) (配信者向けコメントビューア)
* [音声認識字幕ちゃん](https://sayonari.github.io/jimakuChan/) (開発: さよなり @sayonari 氏)

## ライセンス

本ソフトウェアは [MIT License](LICENSE) のもとで公開されています。
