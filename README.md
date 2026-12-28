# OBS_Widgets

Twitch / YouTube Live / ツイキャス配信のための OBS Studio 向けウィジェット集です。コメント表示、PNGアバター、時計、お知らせバー、安心画面共有＋注記などを、1つの統合アプリで提供します。

**WindowsではPythonのインストール不要**（同梱済み）。ZIPを展開してOBSにLuaスクリプトを登録するだけで、OBSの起動・終了に合わせてローカルサーバーが自動で立ち上がります。設定は統合管理画面（ダッシュボード）から行い、設定ファイルの手編集は不要です。

![統合管理画面と配信画面](docs/images/hero-admin-stream.jpg)

*統合管理画面（ダッシュボード）と、時計・コメント・お知らせバー・PNGアバターを表示した配信画面*

## 含まれるもの

| 名前 | 内容 |
| :--- | :--- |
| **統合管理画面** | ダッシュボード（ヘッダーでのバージョン表示、初回「はじめてガイド」、旧版 `data/` からの承認制データ引き継ぎパネル）・**配信準備ボード**（`#stream-prep`、Twitch / YouTube Live / ツイキャスライブの連携出し分け・タイトル＋カテゴリストック・テンプレート展開プレビュー・一括適用・固定コメント別系統ストック／コピー支援／Twitch 無期限ピン留め＆OBS 配信開始連動自動送信）・OBS 接続状態表示・外部連携ガイド（Twitch / ツイキャス / YouTube）・ウィジェット見た目設定・お知らせバー編集 |
| **コメント＆リスナー管理** | Twitch ＆ YouTube Live ＆ ツイキャス統合コメント＆アラートビュワー（自動翻訳・VOICEVOX 読み上げ・字幕連動） |
| **PNGアバター** | OBS の音声レベルに連動する口パク・瞬き付き PNGTuber オーバーレイ |
| **お知らせバー** | 配信画面上部・下部のスクロールティッカー |
| **時計** | 日付・曜日・デジタル時計ウィジェット |
| **スタンプ演出** | Twitch IRC 直接接続のスタンプカットインアラート |
| **MIDI鍵盤表示** | MIDI 鍵盤ビジュアライザー（Web MIDI API） |
| **安心画面共有＋注記** | 画面を共有する前に個人情報をモザイクで隠して焼き込み、そのまま手描き注記もできる統合キャンバス。生キャプチャは編集ブラウザの外へ出ません |
| **音声コマンド** | 音声認識字幕ちゃん連動の OBS 音声コマンド設定・実行バックエンド |
| **jimakuChan-auto-lang** | 音声認識字幕ちゃんの翻訳言語自動切替・音声コマンド連携 Chrome 拡張 |
| **server/** | 上記を配信するローカル Web サーバー（HTTP `8080` / TLS `8443`）と拡張機構 |

導入と設定は統合管理画面（ダッシュボード）から行います（初回は「はじめてガイド」が時計・お知らせバーの登録から案内します）。各フォルダ内のREADMEは開発・保守向けの詳細資料です。

## 安心画面共有＋注記

画面共有で一番怖いのは、見せたくない個人情報まで映ってしまうことです。安心画面共有では、キャプチャした画面をまず編集画面で確認し、隠したい箇所にモザイクを焼き込んでから配信へ出します。生キャプチャは編集ブラウザの外へ送信されません。共有した画面には、そのままペン・矢印・図形で手描き注記もできます。

![安心画面共有＋注記（編集画面）](docs/images/chatcanvas-annotate.jpg)

*個人情報をモザイクで隠し、赤枠と手描きで注記した編集画面*

| 見せたい範囲だけ切り取る | 隠したい箇所だけ消す |
| :--- | :--- |
| ![見せる](docs/images/chatcanvas-show.jpg) | ![隠す](docs/images/chatcanvas-hide.jpg) |

![配信画面での表示例](docs/images/chatcanvas-on-stream.jpg)

*配信画面に映っている状態（マスク済み共有画像＋注記）*

## 字幕ちゃん連携（翻訳コメントと字幕の対応）

海外視聴者から英語以外のコメントが来た場合、コメント＆リスナー管理がコメントを自動翻訳して表示し、あわせて音声認識字幕ちゃんの翻訳言語をその言語へ自動で切り替えます。例えばフランス語のコメントが来れば、コメントは日本語訳付きで表示され、字幕ちゃんの翻訳先もフランス語に切り替わるため、海外視聴者は自分の言語で字幕を読めます。Chrome拡張 `jimakuChan-auto-lang` が字幕ちゃん側の言語切替を担います。

![字幕ちゃん連携](docs/images/jimakuchan-translation.jpg)

*フランス語コメント（FR→JAで日本語訳表示）と、フランス語に切り替わった字幕*

## セットアップ（配布パッケージ利用時）

配布形態は **統合パッケージ（`obs-widgets-vX.Y.Z`）** に一本化しています。

### 統合パッケージの導入（Lua 導入 3 ステップ・推奨）

1. **ZIP を固定の場所へ展開する**
   - **Windows (64-bit)**: Releases から `obs-widgets-vX.Y.Z-win64.zip` をダウンロードして展開します。`python/` フォルダに Windows Embeddable Python が同梱されているため、**別途 Python をインストールする必要はありません**。
   - **macOS（または Python 導入済みの Windows 環境）**: `obs-widgets-vX.Y.Z.zip` をダウンロードして展開します（Python 3 が必要です）。
   - **Linux**: `obs-widgets-vX.Y.Z.zip` をダウンロードして展開します（Python 3 が必要です。Lua ランチャーは Windows / macOS のみ対象のため、Linux では展開フォルダで `python3 server.py` を手動起動してください）。
   - ZIP 内のルートフォルダ名はバージョン番号を含まない `obs-widgets` 固定です（例: `C:\OBS_Widgets\obs-widgets\` や `~/OBS_Widgets/obs-widgets/`）。次の手順で Lua ランチャーを OBS へ登録するとそのパスが参照されるため、**登録した後はフォルダを移動・リネームせず同じ場所を使い続けてください**（現行バージョンは管理画面のヘッダーで確認できます）。
2. **OBS Studio に Lua ランチャーを登録する（Windows / macOS）**
   - OBS Studio を開き、メニューの **「ツール」→「スクリプト」** から **「＋」** を押し、展開フォルダ直下の `obs_widgets_launcher.lua` を登録します（例: Windows で `C:\OBS_Widgets\obs-widgets\` へ展開した場合は `C:\OBS_Widgets\obs-widgets\obs_widgets_launcher.lua`、macOS で `~/OBS_Widgets/obs-widgets/` へ展開した場合は `~/OBS_Widgets/obs-widgets/obs_widgets_launcher.lua`）。
   - 登録すると OBS 起動時にローカルサーバーが自動起動（Windows は窓なし）し、OBS 終了時に自動停止します（macOS でも展開フォルダで `python3 server.py` を手動起動できます。**Linux は Lua ランチャー非対応のため、`obs_widgets_launcher.lua` は登録せず、展開フォルダで `python3 server.py` を手動起動してください**）。
   - スクリプト画面には現在バージョンと更新状態（公式配布パッケージ版のみ起動時および 6 時間ごとに非同期チェック・手動「更新を確認」ボタン付き）が表示されます。新しいバージョンがある場合は「管理画面を開く」ボタンから管理画面を開いて更新を適用してください（競合防止のため Lua 画面からの直接適用は行いません。開発環境および配布パッケージ以外の環境では外部チェックを行わず自己更新無効と表示します）。
3. **管理画面を開いて初期確認を行う**
   - スクリプト画面の **「管理画面を開く」** ボタン（またはブラウザで `http://localhost:8080/admin/`）を開き、ダッシュボードの「はじめてガイド」に沿って時計・お知らせバーの OBS ブラウザソース登録から始められます（OBS 連携・外部連携が必要な機能は「共通設定」「外部連携」タブから設定します）。

### 設定データの保存先（外部化 `data/`）と旧版からの引き継ぎ

配布パッケージ版（パッケージマーカー `.obs-widgets-package.json` 同梱・`.git` 不在）では、設定・認証情報・ログ・TLS 証明書・PNGTuber 画像は展開フォルダ外の **OS 標準ユーザーデータ領域** に保存されます（展開フォルダと分離されているため、更新のたびに別フォルダへ展開して `data/` を手動コピーする必要はありません）。

- **Windows**: `%APPDATA%\OBS_Widgets\data`
- **macOS**: `~/Library/Application Support/OBS_Widgets/data`
- **Linux**: `$XDG_DATA_HOME/OBS_Widgets/data`（未設定時は `~/.local/share/OBS_Widgets/data`）
- **開発環境（`git clone` / `.git` 存在時）**: 従来どおりリポジトリ直下の `<BASE_DIR>/data` が既定となり、管理画面には「開発環境: 自己更新無効」と表示されます。
- **保存先の明示上書き**: 環境変数 `OBS_WIDGETS_DATA_DIR` を指定した場合は、すべての実行形態でそのパスが最優先されます。

#### 旧版（`v1.3.1` 以前）からの初回データ引き継ぎ（承認制）

展開フォルダ内に `data/` を保持していた旧版から移行する場合は、PC 本体のブラウザで管理画面（`http://localhost:8080/Admin/`）を開き、**「旧バージョンからのデータ引き継ぎ（承認制）」** パネル（またはヘッダーの「データ移行」ボタン）から取り込みを行います。

1. 同一フォルダ内や隣接する旧 `obs-widgets*` / `OBS_Widgets*` フォルダの `data/` が候補として自動検出されます（別ドライブ等にある場合はフルパスを手動指定して内容確認できます）。
2. 認証情報を含むため自動取り込みは行われません。フルパス・最終更新日時・含まれるデータ種別を確認し、取り込む候補を明示選択して承認ボタンを押してください。
3. 取り込み完了後も元の `data/` フォルダは削除されずそのまま残り、移行済みマーカー（`.migrated_to_external`）が記録されます（移行先に既に設定がある場合は上書き防止のため `409` で保護されます）。

### 管理画面からの自己アップデート（統合パッケージ版）

配布パッケージ版（`.obs-widgets-package.json` 同梱・`.git` 不在）では、PC 本体の管理画面（`http://localhost:8080/Admin/`）上部の更新バナー、または **「共通設定」→「バージョン情報・本体アップデート・旧データ引き継ぎ」** からボタン 1 つで本体を更新できます（ZIP の手動展開・`data/` コピー・OBS スクリプト再登録は不要です）。

- **安全検証**: 固定リポジトリ（`kuroyakov/OBS_Widgets`）・固定ホスト Allowlist の HTTPS（リダイレクト全段検証）からのみ取得し、`SHA256SUMS.txt` による全バイト検証・ディスク容量事前検査・ZipSlip / シンボリックリンク防御を行います。任意 URL 指定およびダウングレードは拒否されます（署名検証フック実装済み。Ed25519 署名鍵運用は Phase 3 / Issue #232 で予定）。
- **外部ヘルパー置換と自動ロールバック**: 外部デタッチプロセスが旧サーバー終了・現行版バックアップ（`%APPDATA%\OBS_Widgets\backups\` または `~/Library/Application Support/OBS_Widgets/backups\`、上限 2 世代自動掃除）・差し替え・再起動・ヘルスチェックを行います。途中失敗や再起動後ヘルスチェック失敗時は自動で旧版へロールバックし、ロールバック自体が失敗した場合もバックアップと復旧情報を保持します。また、電源断等で中断された未完トランザクションは次回起動時に検知・復旧します。
- **手動ロールバック**: 「共通設定」タブから上限 2 世代のローカルバックアップを選択して戻せます。
- **更新後の注記**:
  - 統合版同梱の `EndRoll/` をわんコメ（OneComme）で利用している場合は、更新後の `EndRoll/` をわんコメのテンプレートフォルダ（例: `templates/custom/EndRoll/`）へ再コピーしてください（standalone `endroll` 配布版は自己アップデートの対象外です）。
  - `obs_widgets_launcher.lua` が更新された場合は、次回の OBS Studio 再起動（またはスクリプト再読み込み）で反映されます。
  - 開発環境（`.git` 存在時）および非パッケージ実行では自己更新は無効化されます。

### 過去の単体ウィジェット配布版について

- 旧来の単体ウィジェット配布パッケージ（`clock` / `commentviewer` / `pngtuber` 等）は統合版 `obs-widgets` へ一本化しました。過去の単体版が必要な場合は GitHub の既存 Releases を参照してください（新規保守対象外）。
- エンドロールは統合対象ではなく、わんコメ専用テンプレートとして単独配布（`endroll-vX.Y.Z.zip`）を継続しています。導入方法は [EndRoll/README.md](EndRoll/README.md) を参照してください。
- Chrome 拡張機能 `twitch-audio-panner`（MixConsole）は独立リポジトリ [kuroyakov/mix-console](https://github.com/kuroyakov/mix-console) へ切り出しました。過去リリース（`twitch-audio-panner-v0.1.0`〜`v0.1.2`）は引き続き本リポジトリの [Releases](https://github.com/kuroyakov/OBS_Widgets/releases) に残っています。

## 使い方

### リポジトリから動かす

```bash
git clone <this repository>
cd OBS_Widgets
python3 server.py
```

サーバー起動後、ブラウザで `http://localhost:8080/admin/` を開くと**統合管理画面（ダッシュボード）**が表示されます。初回アクセス時は**「はじめてガイド」**が自動で展開され、設定不要で即動く時計・お知らせバーの URL コピー・OBS 登録・文面編集から案内します。

ブラウザソースの URL は `http://localhost:8080/<WidgetName>/` の形式です（統合管理画面の各機能カードからワンクリックでコピーできます）。

### 設定

- **統合管理画面（ダッシュボード・推奨）**: `http://localhost:8080/admin/`から、各機能の設定状況確認・OBS 登録用 URL コピー、配信準備ボード（`#stream-prep`：タイトル＋カテゴリストック、プラットフォーム別テンプレート `{title}` / `{category}` / `{end_time}` / `{date}` のリアルタイムプレビューと制約警告、Twitch タイトル/カテゴリ更新・YouTube 枠生成・ツイキャス 1 クリックコピー支援の一括実行と失敗分のみ再試行、固定コメント別系統ストック最大 20 件・「付けない」明示選択・1 クリックコピー支援・Twitch 2 段階投稿＆無期限ピン留め・OBS 配信開始連動のオプトイン自動送信と診断ログ表示）、OBS 接続状態の確認・接続テスト、共通設定（OBS ポート/パスワード・チャンネル名・配信者名）、外部連携（Twitch / ツイキャス / YouTube 枠作成の認証情報入力・OAuth 認可・接続テスト）、時計・お知らせバー・スタンプ演出・コメント＆リスナー管理の見た目設定（プリセット＋カスタム CSS）、お知らせバーの文面編集を行えます。

- Twitch / YouTube / ツイキャス連携: 統合管理画面（`http://localhost:8080/admin/#integrations`）の「外部連携」タブに表示される手順ガイドに沿って、各プラットフォームの開発者コンソールで取得した Client ID / Client Secret を画面から入力・保存し、そのまま OAuth 認可と接続テストを実行できます（設定ファイルの手編集やサーバー再起動は不要で、保存先は `data/` に集約されます。なお、YouTube コメント読み取りのみの場合は開発者登録不要で、共通設定に YouTube ハンドルを入力するだけで利用できます）。配信中のタイトル・カテゴリ変更や枠作成などの日常操作は `CommentViewer/settings.html` から行えます。
- YouTube 枠作成（API 連携・任意）: 統合管理画面の「外部連携」タブから Google Cloud のクライアント JSON ファイルを選択／ドロップ（または Client ID / Secret を手入力）して保存すると `data/youtube_api_client_secret.json` へ自動保存され、サーバー再起動なしで Google 認可・接続テストへ進めます（詳細手順は [docs/youtube_live_setup.md](docs/youtube_live_setup.md)、データ取り扱い方針は [PRIVACY.md](PRIVACY.md) を参照）。
- PngTuber: サーバー起動後にブラウザで設定ページ（`http://localhost:8080/PngTuber/settings.html`）を開いて、画像（4枚1組）・しきい値・対象マイクを設定できます（`data/pngtuber_config.json` と `data/pngtuber_images/` に自動保存されます。手動編集する場合は `pngtuber_config.example.json` を `data/pngtuber_config.json` にコピーして使います。動作前提や詳細は [PngTuber/README.md](PngTuber/README.md) を参照）。
- OBS 共通設定（パスワード・ポート・シーン名・ソース名・フィルタ名等）: 正本は `data/twitch_config.json` に一元保存され、各ウィジェットへ `GET /api/config` 経由で自動反映されます（旧 `shared/env-config.local.js` の手動編集は不要。既存ファイルは初回起動時に `data/twitch_config.json` へ自動移行されます）。
- **待ち受けポートの変更（既定 `8080` / TLS `8443` と競合する場合）**:
  - サーバー側: 環境変数 `OBS_WIDGETS_PORT`（HTTP）と `OBS_WIDGETS_TLS_PORT`（HTTPS）で変更できます（例: `OBS_WIDGETS_PORT=18080 python3 server.py`）。不正値（非数値・`1〜65535` 範囲外・TLS 有効時の HTTP と TLS の重複）を指定した場合はエラーを出して起動を中止します。
  - サーバー経由（`http://localhost:<PORT>/...`）で開くウィジェットは接続先ポートを自動追従するため追加設定は不要です（`file://` 単独起動は非サポートです）。
  - Chrome 拡張 `jimakuChan-auto-lang`: `chrome://extensions` から対象拡張機能の「拡張機能のオプション」を開き、統合サーバーのポート番号を変更・保存してください（既定値 `8080`）。
  - **ポート `8080` 固定の制約（YouTube OAuth 認可）**: YouTube Live 枠作成 API の Google OAuth 2.0 認可リダイレクト URI は仕様上 `http://localhost:8080/api/youtube/callback`（ポート `8080`）固定です。`OBS_WIDGETS_PORT` を `8080` 以外に変更している場合は `/api/youtube/auth` / `/api/youtube/callback` による YouTube 認可は利用できず、管理画面の YouTube 連携箇所にも警告が表示されます。YouTube 認可を行う場合は既定ポート `8080` で起動してください。
  - **別端末からアクセスする場合（TLS ポート `8443`）**: iPad等の別端末ブラウザから自宅LAN経由でpad等へアクセスする場合は、HTTPS（ポート `8443`）を使います。同一PCのlocalhostアクセスはHTTP（`8080`）で完結し、TLSは不要です。
    - 別端末からTLS（ポート `8443`）を利用する場合は、**OBS 側の「ツール → WebSocket サーバー設定」でパスワード認証を必ず有効にしてください**（設定したパスワードを `data/twitch_config.json` の `obs_password` または設定 API 経由で保存します）。
    - ポート `8443` をルーターのポート開放等でインターネット側へ公開せず、信頼された自宅 LAN 内でのみ使用してください。

- **TLS 証明書ストアの警告 (`CERTIFICATE_VERIFY_FAILED` / `tls_store_ok: false`) が出る場合**:
  - サーバーは Python 標準ライブラリのみで動作し、OS の CA バンドルを自動探索しますが、環境によっては CA 証明書が見つからないことがあります。
  - macOS（python.org 版 Python）の場合は `/Applications/Python 3.x/Install Certificates.command` を実行してください。その他の環境では `pip3 install certifi` を実行するか、環境変数 `SSL_CERT_FILE` に CA バンドル（`.pem`）を指定してください。

設定ファイルの実物（トークン等を含むもの）は `.gitignore` で除外されており、リポジトリには含まれません。

### OBS Hub Phase 3 移行案内（破壊的変更）

- **`file://` 単独起動の廃止**: 各ウィジェット HTML をローカルファイル（`file:///`）として直接開く運用は廃止しました。OBS ブラウザソースは統合サーバー経由（`http://localhost:8080/...` または `https://<host>:8443/...`）へ変更してください。静的版が必要な場合は過去 Release（`v1.0.x` / `v1.1.0`）をご利用ください。
- **`?obs_hub=0` および `obs_hub_enabled: false` の廃止**: 移行済み UI は常時 OBS Hub 経由で動作します。URL に `?obs_hub=0` が残っている場合は削除して再読込してください（残っていても無害に無視されます）。`data/twitch_config.json` に古い `"obs_hub_enabled"` キーが残っていても起動・読込は継続します（自動無視）。
- **`wss://<host>:8443/obs-ws` トンネルの廃止**: `/obs-ws` は `404 Not Found` を返します（HTTPS 編集画面・拡張機能は `/api/obs/hub/ws`・`POST /api/obs/hub/command`・`POST /api/obs/hub/batch`・`POST /api/obs/screenshot` を使用します）。
- **OBS WebSocket 設定の維持**: `KeyboardVisualizer/keyboard.html`（20Hz 音量メーター・BGM 自動ダッキング）および Chrome 拡張 `jimakuChan-auto-lang` は引き続き OBS WebSocket へ直接接続するため、OBS 側の WebSocket サーバー設定（ポート・パスワード）はそのまま維持してください。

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
