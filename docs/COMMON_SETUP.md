# 共通セットアップガイド（OBS Widgets）

複数のウィジェットで共通して使用する基本手順をまとめています。各ウィジェットの `README.md` から必要に応じて参照してください。

## 目次

1. [配布 ZIP の展開・Lua 導入 3 ステップ・`data/` 引き継ぎ](#1-配布-zip-の展開lua-導入-3-ステップdata-引き継ぎ)
2. [OBS ブラウザソースの追加と基本設定](#2-obs-ブラウザソースの追加と基本設定)
3. [OBS WebSocket の有効化とパスワード設定](#3-obs-websocket-の有効化とパスワード設定)
4. [ローカル統合サーバー（`python3 server.py`）の起動と API トークン確認](#4-ローカル統合サーバーpython3-serverpyの起動と-api-トークン確認)
5. [LAN 経由（iPad 等）での HTTPS アクセス手順](#5-lan-経由ipad-等での-https-アクセス手順)
6. [Chrome 拡張機能の読み込み手順（`chrome://extensions`）](#6-chrome-拡張機能の読み込み手順chromeextensions)

---

## 1. 配布 ZIP の展開・Lua 導入 3 ステップ・`data/` 引き継ぎ

配布パッケージは **統合パッケージ（`obs-widgets-vX.Y.Z`）** に一本化しています（わんコメ専用テンプレートの `EndRoll` のみ単独版 `endroll-vX.Y.Z.zip` も継続提供。過去の単体ウィジェット配布版が必要な場合は GitHub の既存 Releases を参照してください・新規保守対象外）。

- **Windows (64-bit)**: `obs-widgets-vX.Y.Z-win64.zip`（`python/` に Embeddable Python を同梱、Python の別途インストール不要。Lua ランチャー対応）
- **macOS**: `obs-widgets-vX.Y.Z.zip`（Python 3 が必要。Lua ランチャー対応）
- **Linux**: `obs-widgets-vX.Y.Z.zip`（Python 3 が必要。**Lua ランチャー非対応**のため、[セクション 4](#4-ローカル統合サーバーpython3-serverpyの起動と-api-トークン確認) の手動 `python3 server.py` 起動を使用してください）

### Lua 導入 3 ステップ（Windows / macOS 推奨）

1. **固定フォルダへ展開する（解凍場所固定）**: デスクトップやダウンロードフォルダでの一時展開は避け、`C:\OBS_Widgets\` や `~/OBS_Widgets/` などの**固定の場所へ展開**します（ZIP 内のルートフォルダ名は `obs-widgets` 固定です）。OBS 登録後はフォルダを移動・リネームせず同じ場所を使い続けてください（現行バージョンは管理画面ヘッダーで確認できます）。
2. **OBS に Lua ランチャーを登録する（Windows / macOS のみ）**: OBS Studio の **「ツール」→「スクリプト」** から **「＋」** を押し、展開した `obs-widgets` フォルダ直下の `obs_widgets_launcher.lua` を登録します（OBS 起動時にローカルサーバーが自動起動し、OBS 終了時に自動停止します。Linux では非対応のため登録せず、`python3 server.py` を手動起動してください）。
3. **管理画面を開く**: スクリプト画面の **「管理画面を開く」** ボタン（またはブラウザで `http://localhost:8080/Admin/`）を開き、ダッシュボードの「はじめてガイド」に沿って時計・お知らせバーの登録から始めます（OBS 接続設定や外部連携が必要な場合は「共通設定」「外部連携」タブから設定します）。

```text
<固定の展開先>/obs-widgets/
├── Admin/                    # 統合管理画面（ヘッダーにバージョン表示・データ移行パネル）
├── <WidgetDir>/              # 各ウィジェット本体（CommentViewer/, Ticker/, EndRoll/ 等）
├── shared/                   # 共通設定・通信スクリプト（相対パス ../shared/ で参照）
├── docs/                     # 共通セットアップガイド等
├── obs_widgets_launcher.lua  # OBS 自動起動 Lua ランチャー（Windows / macOS 専用）
├── python/                   # 同梱 Embeddable Python（Windows 同梱版 -win64.zip のみ）
├── server.py                 # ローカル統合サーバー
├── server/                   # サーバーモジュール群
├── .obs-widgets-package.json # 配布パッケージ判定・バージョンマーカー（ビルド時生成）
└── LICENSE
```

※ 配布パッケージ版では、設定・認証情報・ログ・証明書・PNGTuber 画像の保存先（`data/`）は展開フォルダ内ではなく **OS 標準のユーザーデータ領域**（Windows: `%APPDATA%\OBS_Widgets\data`、macOS: `~/Library/Application Support/OBS_Widgets/data`、Linux: `$XDG_DATA_HOME/OBS_Widgets/data` または `~/.local/share/OBS_Widgets/data`）に分離されます。`git clone` 等の開発環境（`.git` 存在時）では従来どおり `<BASE_DIR>/data` が使われ、環境変数 `OBS_WIDGETS_DATA_DIR` で任意上書きできます。

> **重要（フォルダ構成の維持と EndRoll の例外）**:
> - `<WidgetDir>/` だけを取り出して別フォルダへ移動すると、HTML が相対参照している `../shared/` が読み込めず動作しません。展開されたフォルダ構成を保ったまま配置してください。
> - **EndRoll のみ配置ルールが異なります**: `EndRoll/index.html` はわんコメの `../../preset/__origin/js/onesdk.js` を相対参照するため、`http://localhost:8080/EndRoll/index.html` では動作しません（OneSDK 未検出）。`EndRoll/` フォルダごとわんコメの `templates` フォルダの **2 階層下（例: `templates/custom/EndRoll/`）** へコピーし、OBS ブラウザソースで **「ローカルファイル」** を指定してください（詳細: [EndRoll/README.md](../EndRoll/README.md)）。

### 旧版（`v1.3.1` 以前）からの `data/` 引き継ぎ手順（承認制）

`data/` が外部化されたため、バージョンごとの別フォルダ展開や手動での `data/` フォルダコピーは不要です。旧版（展開フォルダ内に `data/` がある版）から初回移行する際は、以下の承認手順で引き継ぎます。

1. 新版を起動した状態で、配信 PC 本体のブラウザから管理画面（`http://localhost:8080/Admin/`）を開きます。
2. 未設定状態で旧 `data/` 候補（同一フォルダ内または親フォルダ直下の `obs-widgets*` / `OBS_Widgets*`）が見つかると、**「旧バージョンからのデータ引き継ぎ（承認制）」** パネルが表示されます（ヘッダーの「データ移行」または「共通設定」タブからも開けます。別ドライブにある場合はフルパスを手動入力して「内容を確認」を押してください）。
3. フルパス・最終更新日時・含まれるデータ種別を確認し、候補を明示選択して **「選択した旧 data/ を承認して取り込む」** を押します（認証情報を含むため自動取り込みは行われません）。
4. 取り込み後も元の旧 `data/` フォルダは削除されず保持され、`.migrated_to_external` マーカーが記録されます（既に設定が存在する環境では上書き事故防止のため `409` で拒否されます）。

### 管理画面からの自己アップデート・ロールバック（統合パッケージ版）

`data/` 外部化後の配布パッケージ版（`obs-widgets`）では、PC 本体の管理画面（`http://localhost:8080/Admin/`）からボタン 1 つで本体を更新できます。ZIP の手動展開・フォルダ付け替え・OBS スクリプト再登録は不要です。

1. 新版が見つかると管理画面上部に更新バナーが表示されるほか、Windows / macOS で利用している OBS Lua スクリプト画面（`obs_widgets_launcher.lua`）にも現在バージョンと更新ありの案内が表示されます（Lua 画面は起動時および 6 時間ごとに非同期チェックを行い、手動の「更新を確認」ボタンも備えます。開発環境および配布パッケージ以外では外部チェックを行わず自己更新無効と表示します）。管理画面の **「共通設定」→「バージョン情報・本体アップデート・旧データ引き継ぎ」→「更新を確認」** からも手動確認でき、更新の適用は必ず管理画面から行います（Lua 画面からの直接適用は行いません）。
2. **「今すぐ更新する」** を押すと、固定 URL からダウンロード → `SHA256SUMS.txt` 検証 → ディスク容量確認 → 現行版バックアップ（`%APPDATA%\OBS_Widgets\backups\` または `~/Library/Application Support/OBS_Widgets/backups\`、上限 2 世代自動掃除）→ 外部ヘルパーによる差し替え → サーバー再起動・動作確認まで自動で実行されます。
3. 途中でエラーや再起動後の動作確認失敗が発生した場合は自動で旧版へロールバックされます（万一ロールバック自体に失敗した場合もバックアップは削除せず、画面とログに手動復旧手順が表示されます）。
4. 更新後に以前の状態へ戻したい場合は、「共通設定」タブの **「ローカルバックアップからのロールバック（上限 2 世代）」** からバックアップを選択し、確認チェックを入れて実行してください。

> **更新後のご注意**:
> - 統合版同梱の `EndRoll/` をわんコメ（OneComme）のテンプレート配下へコピーして利用している場合は、本体更新後に更新後の `EndRoll/` フォルダを再コピーしてください（standalone `endroll` 配布版は自己アップデートの対象外です）。
> - `obs_widgets_launcher.lua` が更新された場合、変更は次回の OBS Studio 再起動（またはスクリプト再読み込み）で反映されます。
> - `git clone` 等の開発環境（`.git` 存在時）および非パッケージ実行では自己更新は無効化されます。

---

## 2. OBS ブラウザソースの追加と基本設定

1. OBS Studio の「ソース」パネルで **「＋」→「ブラウザ」** を選択し、任意の名前を付けて作成します。
2. 対象ウィジェットの指定方法に合わせて入力します。
   - **ローカルサーバー経由（標準・`EndRoll` 以外の全ウィジェット）**: 「ローカルファイル」のチェックを外したまま、URL 欄に `http://localhost:8080/...` を入力します（`EndRoll` 以外のウィジェットは統合サーバー経由が必須です。`file://` 単独運用は廃止されました）。
   - **ローカルファイル指定（`EndRoll` 専用例外）**: わんコメ連携の `EndRoll` のみ、「ローカルファイル」にチェックを入れてわんコメ配下の `EndRoll/index.html` を選択します（ローカルファイル指定ではファイルパス末尾に `?channel=...` 等の URL パラメータは付けられません）。
3. **幅 / 高さ**: 各ウィジェットの `README.md` に記載された推奨サイズ（多くは `1920` × `1080`）を設定します。
4. **「表示されていないときにソースをシャットダウンする」**:
   - 各ウィジェットの `README.md` に特別な指定がある場合（例: 裏で集計・待機が必要な場合）は、指示に従ってチェックを外してください。
5. **OBS 上でウィジェットの画面をクリック・キー操作したい場合**:
   - ソース一覧で対象のブラウザソースを右クリックし、**「対話 (操作)」** を開くと、クリックやキーボード入力（`H` キーによるモニター非表示切替、`T` キーによるテスト発火など）が行えます。

---

## 3. OBS WebSocket の有効化とパスワード設定

OBS と連携するウィジェット（シーン連動・BGM 自動ダッキング・音声コマンド・Chrome 翻訳ブリッジ等）では、OBS Studio 28 以降に標準搭載されている **obs-websocket** を有効にします。

### 手順

1. OBS Studio の上部メニューから **「ツール」→「WebSocket サーバー設定」** を開きます。
2. **「WebSocket サーバーを有効にする」** にチェックを入れます。
3. **サーバーポート** は既定の `4455` のままにします。
4. **「認証を有効にする」** にチェックを入れ、任意のパスワードを設定して「OK」を押します（LAN 経由利用時は必須、同一 PC 内のみでも設定を推奨します）。
5. 設定したパスワードや OBS 共通設定（ポート・シーン名・ソース名・フィルタ名等）はサーバー設定（正本: `data/twitch_config.json`）に一元保存され、各ウィジェットへ `/api/config` 経由で自動配信されます。統合管理画面（`http://localhost:8080/Admin/`）の「共通設定」タブ先頭の「OBS WebSocket 接続設定」ブロックから接続テストと保存を行えます。

### 設定の保存先と移行

- 設定・状態・ログ・証明書・PNGTuber 画像の正本は `DATA_DIR`（配布パッケージ版では Windows `%APPDATA%\OBS_Widgets\data`・macOS `~/Library/Application Support/OBS_Widgets/data`・Linux `$XDG_DATA_HOME/OBS_Widgets/data` または `~/.local/share/OBS_Widgets/data`、`.git` 開発環境では `<BASE_DIR>/data`、環境変数 `OBS_WIDGETS_DATA_DIR` で任意上書き可能）に集約されます。
- 旧版（展開フォルダ内 `data/`）からの初回移行は、管理画面（`http://localhost:8080/Admin/`）のデータ移行パネルから承認取り込みで行えます（手動コピー不要・移行元フォルダは保持されます）。
- 既存のルート直下の設定ファイルや旧 `shared/env-config.local.js` が存在する場合は、初回起動時に `DATA_DIR/twitch_config.json` へ自動移行され、旧ファイルは `.migrated` として退避されます（以後は `DATA_DIR` のみを参照します）。
- OBS 側でパスワード認証を無効にしている場合（同一 PC 限定）は、パスワード欄を空文字 `""` のままにできます。

### シーン名・ソース名・フィルタ名の上書きと OBS Hub 共有接続

OBS 上のシーン名やソース名が既定値（`Starting` / `Live Main` / `Live Chat` / `Ending`、`BGM`、`Desktop Audio` 等）と異なる場合は、サーバー設定 API（`POST /api/twitch/save-config`）または統合管理画面（`http://localhost:8080/Admin/`）から `obs_scene_names` / `obs_media_sources` / `obs_filter_names` / `obs_audio_sources` を保存して上書きできます（各マップはキー単位でマージされるため、未指定のキーや拡張側固有キーは保持されます。`shared/env-config.local.js` の手動編集は不要です。なお `shared/env-config.local.js` に明示定義されたキーがある場合は引き続きローカル設定が優先されます）。

- **ソース名・BGM フェード設定（「共通設定」タブ）**: `KeyboardVisualizer`（BGM 自動ダッキング）用の `obs_audio_sources.desktop`（監視対象オーディオソース名）、`obs_media_sources.keyboardBgm`（BGM ソース名）、および `keyboard_bgm_fade_out_ms` / `keyboard_bgm_fade_in_ms`（フェードアウト／フェードイン時間、整数 `0〜10000 ms`、`0` で即時切替）を「OBS ソース名・BGM フェード設定」カードから一括保存できます。`KeyboardVisualizer` は OBS 標準の obs-websocket 音量制御（`GetInputVolume` / `SetInputVolume`）＋Web Worker タイマー駆動で動作するため外部プラグインや Lua スクリプトは不要です。空欄のまま保存すると既定値（`Desktop Audio` / `BGM` / 各 `1200 ms`）が使われ（旧 `obs_media_sources.bgm` へはフォールバックしません）、変更の反映には対象ウィジェット（OBS ブラウザソース等）の再読込が必要です。
- **OBS Hub 共有接続（常時有効・Phase 3 移行案内）**: 移行済みウィジェットは常時サーバー側 OBS Hub（WebSocket `/api/obs/hub/ws`）経由で状態を共有します（Admin の切替トグル・`?obs_hub=0`・`obs_hub_enabled` 切替仕様および `wss://<host>:8443/obs-ws` トンネルは廃止されました）。URL に `?obs_hub=0` や `data/twitch_config.json` に古い `"obs_hub_enabled"` キーが残っていても無害に無視されますが、URL の `?obs_hub=0` は削除を推奨します。なお、`KeyboardVisualizer/keyboard.html`（20Hz メーター・BGM 自動ダッキング）および Chrome 拡張 `jimakuChan-auto-lang` は引き続き OBS WebSocket へ直接接続するため、OBS 側の WebSocket サーバー設定（ポート・パスワード）はそのまま維持してください。
- **お知らせバーのシーン連動設定（「お知らせバー」タブ）**: 横配信側 OBS のシーン一覧を取得し、**Starting（1件）・Live（1〜5件可変・初期2件: `liveMain`/`liveChat`/`live3`〜`live5`）・Intermission（1件: `intermission`）・Ending（1件: `ending`）** ごとのシーン名と割り当てプリセット（`ticker_scene_map`）を設定・保存できます（Aitum Vertical 側のシーンは対象外。Private 版 Controller は当面 Live 1・2 のみ参照します）。

---

## 4. ローカル統合サーバー（`python3 server.py`）の起動と API トークン確認

### 起動手順

- **Windows / macOS で Lua ランチャーを使う場合（推奨）**:
  - Windows 統合パッケージ（`obs-widgets-vX.Y.Z-win64.zip`）には `python/` フォルダに Embeddable Python が同梱されているため、Python の別途インストールは不要です。macOS は Python 3 が必要です。OBS Studio の **「ツール」→「スクリプト」** から `obs_widgets_launcher.lua` を登録すると、OBS 起動時に自動で起動（Windows は窓なし）し、OBS 終了時に自動停止します。
- **手動起動（Linux の場合、または Windows / macOS で Lua ランチャーを使わない場合）**:
1. ターミナル（Windows の場合はコマンドプロンプトまたは PowerShell）を開き、展開したパッケージのルートフォルダへ移動します。
2. 以下を実行してサーバーを起動します（Python 3 標準ライブラリのみで動作し、`pip install` は不要です）。
   ```bash
   python3 server.py
   ```
   （Windows では `py server.py` または `python server.py` を使用してください。Python が未導入の場合は [python.org](https://www.python.org/downloads/windows/) から Python 3 を導入してください（`.msix` が開けない場合は PowerShell で `Add-AppxPackage .\python-manager-*.msix` と `py install --configure -y` を実行）。なお、`.py` が Python に関連付けられていれば `server.py` のダブルクリック起動も可能です。）
3. `http://localhost:8080` で待ち受けが開始されれば起動完了です。ウィジェット利用中はターミナルを閉じずに起動したままにしてください（終了は `Ctrl+C`）。
4. ブラウザで `http://localhost:8080/`（または `http://localhost:8080/Admin/`）を開くと**統合管理画面（ダッシュボード）**が表示されます。初回起動時は**「はじめてガイド」**が自動で展開されるため、案内に沿って時計・お知らせバーの OBS 登録や文面編集から始められます（「はじめてガイド」はサマリー右側のボタンからいつでも再表示できます。OBS 接続設定は「共通設定」タブから行えます）。
5. Twitch / ツイキャス / YouTube 枠作成 API の外部連携が必要な場合は、統合管理画面の **「外部連携」タブ**（`http://localhost:8080/Admin/#integrations`）を開いてください。画面内の手順ガイド・開発者コンソールへの直リンク・Redirect URI のワンクリックコピー・認証情報入力（YouTube は JSON ファイル選択/ドロップ対応）・OAuth 認可・接続テストをファイル手編集やサーバー再起動なしで完結できます（時計・お知らせバー・PNGアバター・音声コマンド・YouTube コメント読み取り等は開発者登録不要です）。連携後は **「配信準備」タブ**（`http://localhost:8080/Admin/#stream-prep`）から、連携済みサービスに応じたタイトル＋カテゴリストック・プラットフォーム別テンプレート展開プレビュー・一括適用（Twitch 更新、YouTube 枠生成、ツイキャスは API 非対応のため 1 クリックコピー支援）に加え、固定コメント（別系統ストック最大 20 件・「付けない」明示選択・1 クリックコピー支援・Twitch 無期限ピン留めおよび OBS 配信開始連動のオプトイン自動送信）を利用できます（設定は `data/stream_prep.json` へ保存されます。Twitch 固定コメントには追加スコープ `user:write:chat` / `moderator:manage:chat_messages` が必要で、既存の Twitch 連携利用者は配信準備ボード内の再認可ボタンから追加認可できます）。

### 待ち受けポートを変更する場合

他のアプリとポート `8080` が競合する場合は、環境変数 `OBS_WIDGETS_PORT` を指定して起動します。

```bash
# macOS / Linux
OBS_WIDGETS_PORT=18080 python3 server.py
```

ポートを変更した場合、Chrome 拡張（`jimakuChan-auto-lang`）のオプション画面や OBS ブラウザソースの URL にも同じポート番号を設定してください。

> **注意（ポート `8080` 固定の制約）**: YouTube Live 枠作成 API の Google OAuth 2.0 認可（`/api/youtube/auth` / `/api/youtube/callback`）は仕様上リダイレクト URI が `http://localhost:8080/api/youtube/callback`（ポート `8080`）固定です。`OBS_WIDGETS_PORT` を `8080` 以外に変更した場合は YouTube OAuth 認可を利用できないため、同機能を使う場合は既定ポート `8080` で起動してください。

### API トークン（`X-Widget-Token`）の確認方法

Chrome 拡張機能や iPad（LAN 経由）からサーバー API を呼び出す際に必要となる認証トークンです（初回に `/api/auth/token` へアクセスした際、または認証付き API 利用時に生成され、`data/twitch_config.json` に保存されます）。

- **確認方法**: `python3 server.py` を起動した状態で、配信 PC のブラウザで `http://localhost:8080/api/auth/token` を開きます。表示された JSON の `api_token` の値をコピーしてください。

> 同一 PC のブラウザから `http://localhost:8080/...` のウィジェット画面を直接開く場合は、API トークンの手動入力は不要です。

### トラブル: `[TLS WARNING]` や `CERTIFICATE_VERIFY_FAILED` が出る場合

通常は追加パッケージなしで動作しますが、macOS（python.org 版 Python）などで証明書ストアの警告が出る場合は、以下のいずれかを実施してください。

- macOS の `/Applications/Python 3.x/Install Certificates.command` を実行する
- `pip3 install certifi` を実行する
- 環境変数 `SSL_CERT_FILE` に有効な CA バンドル（`.pem`）のパスを指定して起動する

---

## 5. LAN 経由（iPad 等）での HTTPS アクセス手順

iPad の Safari など同一 LAN 上の別端末からウィジェット（配信者モードや編集ページ等）を開く場合は、HTTPS（既定ポート `8443`）と API トークン認証が必要です。

> **セキュリティ注意**:
> - LAN 経由で利用する場合は、OBS 側の WebSocket サーバー設定で**パスワード認証を必ず有効**にしてください。
> - ポート `8443` はルーターのポート開放等でインターネット側へ公開せず、信頼された自宅 LAN 内でのみ使用してください。

### 手順

1. データ保存先（`DATA_DIR`：配布パッケージ版は `%APPDATA%\OBS_Widgets\data` または `~/Library/Application Support/OBS_Widgets/data`、`.git` 開発環境は `<BASE_DIR>/data`）配下の `certs/` フォルダに `tls-cert.pem` と `tls-key.pem` を配置します（両ファイルが存在する場合のみ、サーバーがポート `8443` の HTTPS リスナーを自動起動します。旧 `<BASE_DIR>/certs/` が存在する場合は初回起動時に `DATA_DIR/certs/` へ自動移行されます）。
   - **`mkcert` を使う場合（推奨）**:
     ```bash
     mkdir -p data/certs
     mkcert -cert-file data/certs/tls-cert.pem -key-file data/certs/tls-key.pem localhost 127.0.0.1 <ホスト名>.local <PCのLAN IP>
     ```
   - **`openssl` で自己署名証明書を作る場合**:
     ```bash
     mkdir -p data/certs
     openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
       -keyout data/certs/tls-key.pem -out data/certs/tls-cert.pem \
       -subj "/CN=localhost"
     ```
2. `python3 server.py` を起動（または再起動）し、起動ログにポート `8443` の待ち受けが表示されることを確認します。
3. 別端末のブラウザから `https://<PCのLAN IP または ホスト名.local>:8443/...` を開きます。
4. 認証を求められたら、[セクション 4](#api-トークンx-widget-tokenの確認方法) で確認した API トークンを入力します。

---

## 6. Chrome 拡張機能の読み込み手順（`chrome://extensions`）

パッケージ同梱の Chrome 拡張機能（`jimakuChan-auto-lang/`）を導入する手順です。

1. Google Chrome でアドレスバーに `chrome://extensions` と入力して開きます。
2. 画面右上の **「デベロッパーモード」** を ON にします。
3. 左上に表示される **「パッケージ化されていない拡張機能を読み込む」** をクリックします。
4. 展開したパッケージ内の対象拡張フォルダ（`jimakuChan-auto-lang/`）を選択して読み込みます。
5. 拡張機能の設定（ポート番号や API トークン等）が必要な場合は、拡張機能カードの **「詳細」→「拡張機能のオプション」** を開いて値を入力・保存します。
