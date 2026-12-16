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
   - 設定したパスワードは `data/twitch_config.json` の `obs_password` に保存します（`/api/config` 経由で自動反映されます。旧 `shared/env-config.local.js` の手動編集は不要です）。
   - OBS のシーン名が既定値（`Starting` / `Live Main` / `Live Chat` / `Ending`）と異なる場合は、`data/twitch_config.json`（または設定 API）の `obs_scene_names` で自分のシーン名に合わせて上書きしてください。

## 使い方・カスタマイズ

- **シーン連動定型文**: OBS WebSocket 接続時、シーン切替（`CurrentProgramSceneChanged`）に応じて [js/info.js](js/info.js) の `defaultPresets` が自動反映されます。
  - `Starting` → 開始挨拶
  - `Live Main` / `Live Chat` → 通常挨拶
  - `Ending` → 配信終了
- **デザイン・配色・帯の高さ**: [css/info.css](css/info.css) 冒頭の `:root` 変数（`--text-color`、`--accent-color`、`--font-size`、`--bar-background`、`--bar-height` 等）で調整できます。
- **速度**: [js/info.js](js/info.js) の `CONFIG.speedPxPerSec`（既定 `80` px/秒）で調整できます。

## トラブル切り分け

- **`js/info.js` の `defaultText` を書き換えたのに表示が変わらない**:
  - 初回表示時に `localStorage`（キー `stream_ticker_message_v1`）へ文面が保存されているためです。OBS ブラウザソースのキャッシュをクリアするか、ブラウザの DevTools で `localStorage.removeItem('stream_ticker_message_v1')` を実行してから再読み込みしてください。
- **シーンを切り替えても定型文が変わらない**:
  - OBS WebSocket サーバーが有効（ポート `4455`）で、`data/twitch_config.json` の `obs_password` が一致しているか確認してください。
  - 実際の OBS シーン名が既定値（`Starting` / `Live Main` / `Live Chat` / `Ending`）と異なる場合は、`data/twitch_config.json` の `obs_scene_names` に設定してください。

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

- **OBS WebSocket（`BroadcastCustomEvent` / `shared/obs-client.js`）**: 外部操作ページから送信された `realm: 'obs-stream-ticker-v1'` の `UPDATE_TICKER` イベントを受信して即座に反映します。
- **シーン連動**: `CurrentProgramSceneChanged` イベントを受けて対応するプリセット文面へ更新し、サーバー稼働時は `POST /api/twitch/save-config` へも保存します。
- **サーバー永続化同期（任意・`GET /api/config`）**: 統合サーバー稼働時は `current_ticker`・`ticker_speed`・`ticker_presets` を定期同期します（サーバー未起動でも単体動作に影響しません）。
- **`BroadcastChannel` ＆ `storage` イベント**: 同一ブラウザ内のカスタムドック等からは `BroadcastChannel('stream_ticker_broadcast_v1')` と `storage` イベントでも即時同期されます。
