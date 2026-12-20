# `Ticker/` — 配信情報スクロールティッカー

OBS の配信画面上部・下部にお知らせテキストをシームレスにスクロール表示するティッカーウィジェットです。OBS WebSocket 連携を有効にすると、OBS のシーン切替に合わせた定型文の自動切替や、外部操作ページからのリアルタイム更新にも対応します。

## 動作前提・構成イメージ

- **必須環境**: OBS Studio
- **Python サーバー**: 不要（単体で動作します）
- **OBS WebSocket（任意）**: シーン連動の定型文切替や、外部操作ページからのリアルタイム更新を使う場合に有効化

```mermaid
flowchart LR
  OBS["OBS Studio<br/>(シーン切替 / CustomEvent)"] -.->|"OBS WebSocket (任意)"| Ticker["Ticker/info.html<br/>(OBS ブラウザソース)"]
  Local["js/info.js 初期文面<br/>または localStorage"] --> Ticker
```

## セットアップ（配布パッケージ利用時）

> 配布 ZIP の展開・OBS ブラウザソース追加・OBS WebSocket 設定の詳細は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **表示テキスト・定型文を確認・編集する**:
   - 統合パッケージのローカルサーバー起動時は、統合管理画面（`http://localhost:8080/Admin/`）の「お知らせバー」タブから文面・プリセット・速度を編集できます。
   - サーバーを使わずローカルファイル単体で利用する場合は、[js/info.js](js/info.js) 冒頭の `CONFIG.defaultText` / `CONFIG.defaultPresets` / `CONFIG.speedPxPerSec` を編集します。
   - **注意**: `info.html` を一度開くと表示文面がブラウザの `localStorage` に保存され、それ以降は `js/info.js` の `defaultText` を書き換えても上書きされません（後から変更する場合は「トラブル切り分け」を参照）。
2. **OBS ブラウザソースを追加する**:
   - OBS で「ブラウザ」ソースを追加し、**「ローカルファイル」** にチェックを入れて `Ticker/info.html` を指定します。
   - **幅 / 高さ**: `1920` × `60`（帯の高さは既定 `56px`、下端に張り付く設計のため `1920` × `1080` にして画面下端へ配置することも可能です）。
   - この時点で既定のお知らせテキストが右から左へスクロール表示されます。
3. **OBS シーン連動を使う場合（任意）**:
   - OBS Studio で WebSocket サーバーを有効にします（[docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md#3-obs-websocket-の有効化とパスワード設定)）。
   - 設定したパスワードは統合管理画面（`http://localhost:8080/Admin/`）の「共通設定」タブから `data/twitch_config.json` に保存できます（`/api/config` 経由で自動反映されます。旧 `shared/env-config.local.js` の手動編集は不要です）。
   - 統合管理画面の「お知らせバー」タブにある **「シーン連動設定（任意・OBS 接続時）」** で「OBS からシーン一覧を取得」を実行すると、横配信側 OBS のシーン候補から **Starting（1件）／Live（1〜5件可変・初期2件）／Intermission（1件）／Ending（1件）** に対応するシーンと表示したい定型文プリセット（または「変更しない」）を選んで保存できます（`data/twitch_config.json` の手編集や OBS ブラウザソースの再読込は不要です。Aitum Vertical 側のシーンは取得・設定対象外です）。

## 使い方・カスタマイズ

- **シーン連動定型文**: OBS WebSocket 接続時、シーン切替（`CurrentProgramSceneChanged`）に応じて割り当てられたプリセット文面が自動反映されます。管理画面で割り当てを保存する前の既定対応は以下のとおりです（`ticker_scene_map` 未設定時の互換動作）。
  - `Starting`（`obs_scene_names.starting`） → プリセット `#1`（開始挨拶）
  - `Live 1`（`liveMain`）/ `Live 2`（`liveChat`） → プリセット `#2`（通常挨拶）
  - `Live 3`〜`Live 5`（`live3`〜`live5`）・`Intermission`（`intermission`） → 既定は連動なし（管理画面で任意プリセットを割り当て可能）
  - `Ending`（`ending`） → プリセット `#4`（配信終了）
  - 同一の OBS シーン名は公開 8 スロット間で重複設定できません。なお `shared/env-config.local.js` に明示定義された `OBS_SCENE_NAMES` キーがある場合は引き続きローカル設定が優先されます。
  - **Private 版 Controller 併用時の制約**: Private 側 Controller は当面 **Starting / Live 1（`liveMain`）/ Live 2（`liveChat`）/ Ending** および先頭 4 件プリセット固定（開始・通常・離席・終了）のみを参照します。Live 3〜5・Intermission やカスタム割り当てを使う場合は公開側 `Ticker/info.html` のみ追従し、Private 側 Controller からプリセットを保存すると 5 件目以降が切り詰められます。
- **デザイン・配色・帯の高さ**: [css/info.css](css/info.css) 冒頭の `:root` 変数（`--text-color`、`--accent-color`、`--font-size`、`--bar-background`、`--bar-height` 等）で調整できます。
- **速度**: [js/info.js](js/info.js) の `CONFIG.speedPxPerSec`（既定 `80` px/秒）で調整できます。

## トラブル切り分け

- **`js/info.js` の `defaultText` を書き換えたのに表示が変わらない**:
  - 初回表示時に `localStorage`（キー `stream_ticker_message_v1`）へ文面が保存されているためです。OBS ブラウザソースのキャッシュをクリアするか、ブラウザの DevTools で `localStorage.removeItem('stream_ticker_message_v1')` を実行してから再読み込みしてください。
- **シーンを切り替えても定型文が変わらない**:
  - OBS WebSocket サーバーが有効（ポート `4455`）で、`data/twitch_config.json` の `obs_password` が一致しているか確認してください。
  - 統合管理画面（`http://localhost:8080/Admin/#ticker`）の「シーン連動設定」で各スロットの OBS シーン名と割り当てプリセット（`obs_scene_names` / `ticker_scene_map`）を確認してください。`shared/env-config.local.js` に `OBS_SCENE_NAMES` の明示キーが残っている場合はそちらが優先されるため、管理画面設定を使う場合は該当キーを削除してください。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
Ticker/
├── README.md            # 本ドキュメント
├── info.html            # OBS ブラウザソース用ティッカー表示画面
├── css/
│   └── info.css         # ティッカー表示・スクロールアニメーション用スタイル
└── js/
    └── info.js          # ティッカー文字列生成・シームレススクロール計算・OBS WebSocket/BroadcastChannel/API同期
```

### 同期の仕組み

- **OBS WebSocket / Hub（`shared/obs-hub-client.js` / `shared/obs-client.js`）**: Phase 2a 以降は既定 ON でサーバー側 OBS Hub（`GET /api/obs/hub/stream`、`authFetch` + `ReadableStream`）経由でシーン切替や `realm: 'obs-stream-ticker-v1'` の `UPDATE_TICKER` カスタムイベントを受信します。切り戻しが必要な場合は URL クエリ `?obs_hub=0`（個別ウィジェット単位）または `data/twitch_config.json` の `"obs_hub_enabled": false`（移行済み UI 一括）でサーバー再起動なしに旧 `shared/obs-client.js` 直接接続へ戻せます（`file://` や未認証・スクリプト未読込時も直接接続へ自動フォールバックします）。
- **シーン連動**: `CurrentProgramSceneChanged` イベントを受けて対応するプリセット文面へ更新し、サーバー稼働時は `POST /api/twitch/save-config` へも保存します。
- **サーバー永続化同期（任意・`GET /api/config`）**: 統合サーバー稼働時は `current_ticker`・`ticker_speed`・`ticker_presets`・`obs_scene_names`・`ticker_scene_map` を定期同期するため、管理画面でシーン連動設定を変更したあとも OBS ブラウザソースの再読込なしで追従します（サーバー未起動でも単体動作に影響しません）。
- **`BroadcastChannel` ＆ `storage` イベント**: 同一ブラウザ内のカスタムドック等からは `BroadcastChannel('stream_ticker_broadcast_v1')` と `storage` イベントでも即時同期されます。
