# `StampAlert_Twitch/` — Twitch スタンプ カットインアラート

Twitch チャット（`wss://irc-ws.chat.twitch.tv:443`）へ匿名接続で直接参加し、コメントに Twitch スタンプが含まれていたときに画面右外から斜めに飛び込み、画面左端付近でバウンドして浮遊するカットイン演出を表示するオーバーレイウィジェットです。

## 動作前提・構成イメージ

- **必須環境**: OBS Studio（インターネット接続が必要）
- **Python サーバー / Twitch 認証**: 不要（匿名 IRC 接続でチャットを閲覧します）

```mermaid
flowchart LR
  TwitchIRC["Twitch IRC<br/>(wss://irc-ws.chat.twitch.tv:443)"] -->|匿名接続・スタンプ抽出| StampAlert["StampAlert_Twitch/stamp-alert.html<br/>(OBS ブラウザソース)"]
  EnvConfig["server.py (/api/config)<br/>または ?channel="] -->|チャンネル名読込| StampAlert
```

## セットアップ（配布パッケージ利用時）

> 配布 ZIP の展開ルールや OBS ブラウザソースの追加手順の詳細は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **統合パッケージを展開する**:
   - 統合パッケージ（`obs-widgets-vX.Y.Z-win64.zip` または `obs-widgets-vX.Y.Z.zip`）を展開し、`StampAlert_Twitch/` と `shared/` のフォルダ構成を保ったまま配置します。
2. **対象の Twitch チャンネルを設定する**:
   - **ローカル統合サーバー併用時（推奨）**: `data/twitch_config.json` の `channel_name` に自分の Twitch チャンネル名（英小文字・数字・`_`）を設定すると、`/api/config` 経由で自動反映されます（旧 `shared/env-config.local.js` の手動編集は不要です）。
   - **サーバーを使わず単体で利用する場合**: URL パラメータ `?channel=your_channel` を指定してください（OBS で「ローカルファイル」ではなく `http://localhost:8080/StampAlert_Twitch/stamp-alert.html` を開く場合は `data/twitch_config.json` の設定が自動反映されます）。
3. **OBS ブラウザソースを追加する**:
   - OBS で「ブラウザ」ソースを追加し、**「ローカルファイル」** にチェックを入れて `StampAlert_Twitch/stamp-alert.html` を指定します。
   - **幅 / 高さ**: `1920` × `1080`（配信キャンバスの解像度）を設定します。
4. **動作確認とモニターパネルの非表示化**:
   - 初期表示では画面右上に動作確認用の **モニターパネル**（接続状態・ログ表示）が表示されます。
   - ソースを右クリック → **「対話 (操作)」** を開き、以下を確認します。
     - 状態が `接続完了 (#チャンネル名)` になっていること
     - 画面クリックまたは **`T` キー** でテストスタンプが 3 個連続でカットインすること
   - 確認できたら **`H` キー** を押してモニターパネルを非表示にします（OBS を再起動しても常時非表示にしたい場合は、ブラウザソースの「カスタム CSS」へ `#monitor-panel { display: none; }` を追加してください）。

## 使い方・カスタマイズ

- **ショートカットキー（OBS「対話 (操作)」またはブラウザ上）**:
  - `T` キー / 画面クリック: テストスタンプを 3 個連続発射
  - `H` キー: 右上の動作確認モニターパネルの表示 / 非表示を切替
- **軌道・出現範囲・連射間隔の調整**: [js/app.js](js/app.js) 冒頭の `CONFIG` で調整できます。
  - `minTopPercent` / `maxTopPercent`: 停止する高さの範囲（既定 `20` 〜 `70`%）
  - `staggerDelayMs`: 複数スタンプの連射間隔（既定 `120` ms）
  - `minAngleOffsetPx` / `maxAngleOffsetPx`: 斜め軌道の高低差（既定 `400` 〜 `700` px）
- **サイズ・停止位置・影の調整**: [css/style.css](css/style.css) の `:root` 変数で調整できます。
  - `--stamp-size`（既定 `130px`）、`--stop-left`（既定 `60px`）、`--stamp-shadow`

## トラブル切り分け

- **右上に黒いモニター枠が出たまま消えない**:
  - 初期状態では動作確認用に表示されます。OBS ブラウザソースの「対話 (操作)」で `H` キーを押すか、カスタム CSS に `#monitor-panel { display: none; }` を入れてください。
- **「チャンネル名が不正です」または別のチャンネルに接続される**:
  - `data/twitch_config.json` の `channel_name`（または URL パラメータ `?channel=`）が正しく設定されているか（英小文字・数字・`_`、1〜25 文字）確認してください。
  - `shared/` フォルダを移動・削除すると設定ファイルが読み込まれません。
- **スタンプが表示されない**:
  - テスト発射（`T` キー / クリック）で表示されるか確認し、表示される場合はチャンネル名と接続状態を確認してください。1 メッセージあたり最大 20 個、画面上は同時最大 40 個まで表示されます。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
StampAlert_Twitch/
├── README.md          # 本ドキュメント
├── stamp-alert.html   # OBS ブラウザソース用ステージ画面
├── css/
│   └── style.css      # スタンプサイズ・停止位置(--stop-left)・斜めカットイン/浮遊アニメ
└── js/
    └── app.js         # Twitch IRC WebSocket接続・emotesタグ解析・スタンプ順次ポップアップ描画
```

### 動作の仕組み

- `../shared/env-config.js` を読み込み、チャンネル名を `URL パラメータ (?channel=)` → `server.py (/api/config / 正本 data/twitch_config.json)` の順で解決します（互換のため旧 `OBS_LOCAL_ENV.TWITCH_CHANNEL` もフォールバック対応）。
- Twitch IRC (`wss://irc-ws.chat.twitch.tv:443`) へ匿名アカウント (`justinfan...`) で接続し、`PRIVMSG` の `emotes` タグから Twitch CDN のスタンプ画像 URL を抽出してプリロード後にアニメーション描画します。
