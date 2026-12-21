# `shared/` — 全 Widget 共通基盤モジュール

複数の Widget（`CommentViewer`, `Ticker`, `WebCanvas`, `KeyboardVisualizer`, `PngTuber` 等）で共通利用する環境設定および OBS WebSocket クライアントラッパーを格納するフォルダです。

## ファイル構成と主な責務

```text
shared/
├── README.md          # 本ドキュメント
├── api-token.js       # 状態変更 API・Hub WS first-message auth 用ウィジェットトークン管理 (`getWidgetApiToken` / `authFetch`)
├── env-config.js      # 接続先ホスト自動判別・OBSパスワード・シーン名・ソース名・BroadcastChannel名の一元定義（`/api/config` 5秒タイムアウト・失敗計測付き）
├── obs-client.js      # KeyboardVisualizer/keyboard.html（20Hz メーター専用直接接続）向け OBS WebSocket ラッパー
├── obs-hub-client.js  # OBS Hub 共通クライアント（既定 WebSocket `/api/obs/hub/ws`・LAN 時 first-message auth・SSE 互換維持・`POST /api/obs/hub/command`・`ui.sseConnected` 後方互換維持）
└── page-ready.js      # ページ読み込み完了合図
```

## 主なメリット

1. **固定IPハードコードの撤廃**: `WS_HOST` が `location.hostname || 'localhost'` を自動解決するため、Mac ローカル（OBS ブラウザソース）から開いても iPad Safari（LAN 経由）から開いても、Mac の IP アドレス変更に影響されずそのまま接続できます。
2. **OBS パスワード・シーン名の一元管理とハング防止**: 設定の正本はサーバー側の `data/twitch_config.json` に集約されており、[env-config.js](env-config.js) が `GET /api/config` から取得して全 Widget へ自動反映します。取得には `AbortController` タイムアウト（既定 5000ms）を備え、失敗・タイムアウト時は `console.warn` と `window.__obsWidgetsConfigMetrics` へ記録して `configReady` のハングを防ぎます。
3. **ゾンビ接続・メモリリーク防止**: [obs-client.js](obs-client.js) の `createManagedObsClient()`（`KeyboardVisualizer/keyboard.html` 20Hz メーター専用）が再接続時の `removeAllListeners()`・`disconnect()` および単一タイマー排他制御を保証します。
4. **OBS Hub WebSocket 配信と CEF 接続枠枯渇対策**: [obs-hub-client.js](obs-hub-client.js) は既定で WebSocket（`ws://` / `wss://` → `/api/obs/hub/ws`）を用いて Hub 状態を受信し、OBS CEF の HTTP/1.1 同一オリジン 6 接続上限を消費しません。ローカル同一オリジンは即時購読、LAN / iPad Safari 等は `onopen` 直後に `getWidgetApiToken()` で first-message auth を送信します（URL クエリにトークンを露出しません）。コマンド実行は既存 `POST /api/obs/hub/command` を維持し、互換用に `transport: 'sse'` および `ui.sseConnected` エイリアスも残置しています（SSE エンドポイント廃止時期は未定）。
