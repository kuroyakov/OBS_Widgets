# `WebCanvas/` — 画面注記ペン（統合版へ移行・オーバーレイ互換維持）

> **統合版への移行**: 編集画面（`WebCanvas/pad.html`）は [ChatCanvas/](../ChatCanvas/README.md)（「安心画面共有＋注記」）の統合版編集画面 `/ChatCanvas/pad.html?mode=annotate` へリダイレクト統一されました。`WebCanvas/overlay.html` は既存環境互換のためそのまま利用でき、統合版 `ChatCanvas/pad.html` からの注記イベントも受信できます。

iPad の Safari やブラウザから OBS の映像ソースをキャプチャしながら、Apple Pencil・マウスでペン・矢印・四角・楕円を描き込み、OBS の透過ブラウザソース（`ChatCanvas/overlay.html` または互換 `WebCanvas/overlay.html`）にリアルタイムで重ね合わせる注記ツールです。

## 動作前提・構成イメージ

- **必須環境**: OBS Studio 28+（**obs-websocket 有効化が必須**）＋ ローカル統合サーバー（統合パッケージの Lua ランチャーまたは `python3 server.py`）
- **iPad など別端末から描く場合（推奨）**: 上記に加え HTTPS 証明書（`data/certs/tls-cert.pem` / `data/certs/tls-key.pem`）
- **同一 PC 内のみで利用する場合**: ローカル統合サーバーの HTTP（`http://localhost:8080`）のみで完結（HTTPS 証明書は不要）

```mermaid
flowchart LR
  Pad["iPad / ブラウザ<br/>ChatCanvas/pad.html?mode=annotate<br/>(WebCanvas/pad.html から自動リダイレクト)"] -->|"HTTPS :8443 (/api/obs/hub/ws)<br/>または HTTP :8080"| Hub["OBS Hub<br/>(server.py)"]
  Hub -->|"obs-websocket:4455"| OBS["OBS Studio<br/>(obs-websocket:4455)"]
  OBS -->|"BroadcastCustomEvent"| Overlay["WebCanvas/overlay.html<br/>(OBS ブラウザソース 1920x1080)"]
```

## セットアップ（配布パッケージ利用時）

> 配布 ZIP の展開・OBS WebSocket の有効化・サーバー起動・API トークン確認・LAN 経由 HTTPS の共通手順は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

### 1. OBS WebSocket を有効にし、パスワードを設定する

1. OBS Studio の **「ツール → WebSocket サーバー設定」** で WebSocket サーバーを有効にします（既定ポート `4455`）。
   - **セキュリティ注意**: iPad 等から LAN 経由（HTTPS ポート `8443` / OBS Hub）で利用する場合は、**OBS 側でパスワード認証を必ず有効**にし、ポート `8443` をインターネット側へ公開せず自宅 LAN 内のみで使用してください。
2. 設定したパスワードを `data/twitch_config.json` の `obs_password` に保存します（`/api/config` 経由で自動反映されます。旧 `shared/env-config.local.js` の手動編集は不要です）。

### 2. 利用パターンに合わせて起動・配置する

#### パターン A: iPad など別端末から描画する場合（推奨）

1. [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md#5-lan-経由ipad-等での-https-アクセス手順) に従い、`data/certs/tls-cert.pem` と `data/certs/tls-key.pem` を配置します（`mkcert` 推奨）。
2. Lua ランチャー（Windows / macOS）またはパッケージ直下での `python3 server.py` によりローカル統合サーバーを起動します。
3. OBS で **ブラウザソース** を追加し、以下を設定します（「ローカルファイル」は OFF）。
   - **URL**: `http://localhost:8080/WebCanvas/overlay.html`
   - **幅 / 高さ**: `1920` × `1080`
4. iPad の Safari で `https://<PCのホスト名>.local:8443/ChatCanvas/pad.html?mode=annotate`（または `https://<PCのLAN IP>:8443/ChatCanvas/pad.html?mode=annotate`）を開きます（旧 URL の `/WebCanvas/pad.html` からも自動リダイレクトされます）。
5. 初回アクセス時に API トークン入力モーダル（またはツールバーの **🔑 ボタン**）が表示されたら、配信 PC のブラウザで `http://localhost:8080/api/auth/token` を開いて確認した `api_token` を入力し、**「適用して再接続」** を押します。

#### パターン B: 同一 PC 内のブラウザのみで描画する場合（HTTP `:8080`・証明書不要）

1. Lua ランチャー（Windows / macOS）またはパッケージ直下での `python3 server.py` によりローカル統合サーバーを起動します。
2. OBS で **ブラウザソース** を追加し、「ローカルファイル」のチェックを外したまま、URL に `http://localhost:8080/WebCanvas/overlay.html`（幅 `1920` × 高さ `1080`）を指定します。
3. PC のブラウザで `http://localhost:8080/ChatCanvas/pad.html?mode=annotate`（または `http://localhost:8080/WebCanvas/pad.html` からの自動リダイレクト）を開きます。

### 3. 動作確認

- `pad.html` の接続ステータスが「接続完了」になり、プルダウンから映像ソースを選択して背景が表示され、線を 1 本引いたときに OBS 側の `overlay.html` へリアルタイム描画されれば完了です。

## 使い方・カスタマイズ

- **スマート映像ソース選択**: 既定で **`🎯 映像のみ`** フィルタが有効になっており、BGM・マイク・オーバーレイ・PNGTuber アバター（`PNGTUBER_SOURCE_NAME` 指定ソース）を除外してゲーム画面などの映像ソースだけを表示します。ボタン押下で全ソース表示へ切り替えられます。
- **お気に入りピン留め（`☆` / `★`）**: よく使うソースを選択して `☆` をタップすると `★` として `localStorage` に保存され、次回以降もプルダウン最上部に固定されます。
- **描画時の背景自動ロック**: 何も描いていないときは 1 秒おきに背景スクリーンショットを自動更新します（`🔄 自動`）。1 画描くと自動で背景更新がロックされ静止画上で解説でき、**`🗑️`（全消去）** で自動更新に戻ります。`📸` で手動更新も可能です。
- **ツールバー**: ペン（`✏️`）・矢印（`➔`）・四角（`□`）・楕円（`○`）、太さ（細 / 中 / 太）、カラーパレット（4 色）、元に戻す（`↩️`）・やり直す（`↪️`）・全消去（`🗑️`）。

## トラブル切り分け

- **iPad から開けない / OBS に接続できない**:
  - `data/certs/tls-cert.pem` と `data/certs/tls-key.pem` が配置され、`python3 server.py` の起動ログにポート `8443` の待ち受けが出ているか確認してください。
  - アクセス URL が `https://...:8443/ChatCanvas/pad.html?mode=annotate`（または `/WebCanvas/pad.html` からのリダイレクト先）であること、および OBS 側でパスワード認証が有効かつ `data/twitch_config.json` の `obs_password` と一致していることを確認してください。
- **認証エラーになる**:
  - 配信 PC のブラウザで `http://localhost:8080/api/auth/token` を開き、最新の `api_token` を 🔑 ボタンから再入力してください。
- **対象の映像ソースがプルダウンに出ない**:
  - `🎯 映像のみ` フィルタで除外されている場合は、ボタンを押して全ソース表示に切り替えて確認してください。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
WebCanvas/
├── README.md          # 本ドキュメント
├── pad.html           # 統合版 /ChatCanvas/pad.html?mode=annotate へのリダイレクトページ
├── overlay.html       # OBS ブラウザソース用透過キャンバス画面 (1920x1080)
├── css/
│   └── overlay.css    # OBS 透過オーバーレイ用スタイル
└── js/
    ├── shapes.js      # 矢印（先端突き抜け防止）・矩形・楕円の共通 Canvas 描画関数
    └── overlay.js     # OBS Hub 経由 BroadcastCustomEvent 受信＆リアルタイム描画 (shared/obs-hub-client.js 使用)
```

### 動作の仕組み

- `WebCanvas/pad.html` へのアクセスはサーバー（HTTP 302）およびページ内のリダイレクトにより統合版 `ChatCanvas/pad.html?mode=annotate` へ誘導されます。編集画面は `shared/obs-hub-client.js`（`/api/obs/hub/ws`・`POST /api/obs/hub/command`・`POST /api/obs/screenshot`）経由で OBS Hub と連携し、描画データを `BroadcastCustomEvent` で `overlay.html` へ配信します（Phase 3 で旧 `/obs-ws` トンネルは廃止されました）。
- `overlay.html` は `shared/obs-hub-client.js` で OBS Hub に常時接続し、受信した描画命令を 1920×1080 透過キャンバスへ即座に反映します。
