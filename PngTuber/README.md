# `PngTuber/` — PNGTuber オーバーレイウィジェット

OBS ブラウザソース上でアバターを直接描画する透過オーバーレイウィジェットです。OBS のマイク音量（フィルタ通過後）に連動した口パク・瞬きに対応し、複数アバター（体ごとに画像セットとマイクを指定可能）やクロストーク抑制にも対応します。

## 動作前提・構成イメージ

- **必須環境**:
  - OBS Studio 28+（**obs-websocket 有効化が必須**）
  - Python 3（同梱の `python3 server.py`、標準ライブラリのみ、`ffmpeg` や外部音声ライブラリは不要）
- **用意するもの**: 4 枚 1 組のアバター画像（`.png`: 口開/目開・口開/目閉・口閉/目開・口閉/目閉）

```mermaid
flowchart LR
  OBS["OBS Studio<br/>(マイク音量 InputVolumeMeters)"] -->|"OBS WebSocket :4455"| Server["python3 server.py<br/>(server/pngtuber_audio.py)"]
  Server -->|"SSE /api/pngtuber/stream"| Overlay["PngTuber/index.html<br/>(OBS ブラウザソース)"]
  Settings["ブラウザ: PngTuber/settings.html<br/>(画像アップロード・しきい値調整)"] <--> Server
```

## セットアップ（配布パッケージ利用時）

> 配布 ZIP の展開・OBS WebSocket の有効化・サーバー起動の共通手順は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **OBS WebSocket の有効化とパスワード設定**:
   - OBS Studio の「ツール → WebSocket サーバー設定」で WebSocket サーバーを ON（ポート `4455`）にし、パスワードを設定します。
   - 設定したパスワードは `data/twitch_config.json` の `obs_password`（または設定 API）に保存します（`/api/config` 経由で各ウィジェットへ自動反映されます。旧 `shared/env-config.local.js` の手動編集は不要です）。
2. **ローカル統合サーバーを起動する**:
   - パッケージ直下で `python3 server.py` を起動します（`http://localhost:8080` で待ち受け開始）。
3. **アバター画像・マイク・しきい値を設定する**:
   - 通常ブラウザで `http://localhost:8080/PngTuber/settings.html` を開きます（初期状態ではサンプル画像は未配置のため、初回はここから設定します）。
   - **対象マイクソース** を選択します（OBS 接続時はドロップダウンから選択可、空欄で自動選択）。
   - **4 枚 1 組のアバター画像（`.png`）** をアップロードします（`data/pngtuber_images/` へ保存されプレビュー確認できます）。
   - マイクに向かって話しながら、ライブメーター上で **`open_threshold` / `close_threshold`**（必要に応じてクロストーク抑制マージン）を調整して保存します（`data/pngtuber_config.json` に保存され、サーバー再起動なしで即反映されます）。
4. **OBS にブラウザソースを追加する**:
   - OBS のソースに **「ブラウザ」** を追加し、「ローカルファイル」のチェックを外したまま以下を設定します。
   - **URL**: `http://localhost:8080/PngTuber/index.html`（複数アバターを出し分ける場合は `?avatar=<名前>`）
   - **幅 / 高さ**: アバター画像サイズまたは配置したい領域サイズ（例: `800` × `800`）
5. **動作確認**:
   - マイクに向かって話し、OBS 上のアバターが口パク・瞬きすれば完了です。動作詳細を確認したい場合は一時的に `?debug=1` を付けて開くと左上にレベル・状態オーバーレイが表示されます。

## 使い方・カスタマイズ

- **複数アバターの切替・追加**: `http://localhost:8080/PngTuber/settings.html` 上部の「対象アバター」からメインアバターと追加アバターを切り替え・新規追加できます。OBS 側では `?avatar=<名前>` を付けてソースごとに別アバターを表示できます。
- **デバッグ表示（調整用）**: `http://localhost:8080/PngTuber/index.html?debug=1` を開くと、レベル値（表示値・生値）・しきい値マーカー付きメーター・口/目状態・OBS マイク接続状態・転送方式（`[sse]` / `[poll]`）を確認できます。
- **手動設定ファイル（`data/pngtuber_config.json`）**:
  - GUI を使わず手動編集する場合は、パッケージ直下の [pngtuber_config.example.json](../pngtuber_config.example.json) を `data/pngtuber_config.json` にコピーして使用します。
  - 主な設定項目:

| 設定項目 | 説明 | 既定値 |
| --- | --- | --- |
| `images.mouth_open_eye_open` 等 4 キー | 4 状態の画像パス（`images/<file>.png` 形式で `data/pngtuber_images/` を参照、`http(s)://`、またはローカル絶対パス） | `images/mouth_*.png` |
| `obs_input_name` | 計測対象の OBS 音声ソース名（空文字で自動選択。旧キー `mic_device_name` も受理） | `""` |
| `obs_ws_host` / `obs_ws_port` / `obs_ws_password` | OBS WebSocket 接続先の上書き（未設定時は `127.0.0.1` / `4455` / `data/twitch_config.json` の `obs_password`） | 省略可 |
| `open_threshold` / `close_threshold` | 口を開く／閉じる正規化音量しきい値（`0.0`〜`1.0`） | `0.05` / `0.025` |
| `crosstalk_margin_db` | 複数アバター運用時のクロストーク抑制マージン（dB、`0.0`〜`24.0`、`0.0` で無効。`settings.html` からも調整可） | `0.0` |
| `dip_close_ratio` | 発話中の音節切れ目で一瞬閉じる感度（`0.0`〜`0.98`、`0` で無効。コンプレッサー適用時は `0.85` 前後推奨、`data/pngtuber_config.json` 直接編集） | `0.82` |
| `min_open_ms` / `min_closed_ms` | 口を開いてから／閉じてからの最小維持時間（ms） | `80` / `45` |
| `blink_min_ms` / `blink_max_ms` | 瞬き間隔の下限／上限（ms） | `2200` / `5500` |
| `poll_ms` | SSE 非対応・エラー時フォールバック用ポーリング間隔（ms） | `120` |

## トラブル切り分け

- **アバター画像が表示されない**:
  - 初期パッケージにはサンプル画像は含まれていません。`http://localhost:8080/PngTuber/settings.html` から 4 枚の `.png` 画像をアップロードして保存してください（`data/pngtuber_images/` に保存されます）。
- **話しても口が動かない / OBS マイク一覧が出ない**:
  - OBS Studio で WebSocket サーバーが有効（ポート `4455`）で、`data/twitch_config.json` の `obs_password` が一致しているか確認してください。
  - OBS 側で対象マイクがミュートになっていると即座に口を閉じる仕様です。`?debug=1` で `device_connected` とレベル値を確認してください。
- **口が開きっぱなしになる**:
  - コンプレッサー等を強くかけている場合は、`settings.html` で `open_threshold` / `close_threshold` を調整するか、`data/pngtuber_config.json` を直接編集して `dip_close_ratio`（`0.85` 前後、`settings.html` には設定 UI がありません）を調整してください。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
PngTuber/
├── README.md          # 本ドキュメント
├── index.html         # OBS ブラウザソース用エントリ（4 枚レイヤー + ?debug=1 表示）
├── settings.html      # 通常ブラウザ用設定ページ（4 枚画像・しきい値・対象マイク設定）
├── css/
│   ├── style.css      # 透過背景・無ちらつきレイヤー切替・デバッグオーバーレイ装飾
│   └── settings.css   # 設定ページ用スタイル
└── js/
    ├── app.js         # 画像プリロード・SSE レベル受信・音節切れ目(dip)対応口パク・瞬き・BroadcastChannel 受け口
    └── settings.js    # 設定ページ制御（画像アップロード/選択・ライブメーター付きしきい値調整・OBS マイク選択）
```

### 音声レベル計測・低遅延配信方式と予約契約

- バックエンドは [server/pngtuber_audio.py](../server/pngtuber_audio.py) と [server/obs_ws.py](../server/obs_ws.py) が担います。
- **OBS WebSocket 経由計測（外部依存ゼロ）**: `obs-websocket` v5 の `InputVolumeMeters`（OBS 側仕様で約 50ms / 20Hz 配信）を購読し、OBS ミキサーのフィルタ適用後音量（`magnitude` `0.0`〜`1.0`）を SSE（`GET /api/pngtuber/stream`）で即時プッシュします。音声の録音・保存は行わず、全クライアント切断後 15 秒で自動一時停止します。
- **ローカル画像保護**: 設定ファイル上のローカル絶対パスは `GET /api/pngtuber/image/<slot>` 経由で配信し、フルパスをブラウザや LAN へ露出しません。
- **将来の `state` 切替契約（予約済み）**: 同一オリジンの `BroadcastChannel('pngtuber')` で `{"type": "state", "name": "happy"}`（`^[a-z0-9_-]+$`、予約名 `"default"`）を受信・記録します（現在は `?debug=1` 表示のみ）。

### 関連 API

- **読み取り（GET）**:
  - `GET /api/pngtuber/stream`: SSE による音量レベル・発話判定・接続状態のリアルタイム配信（2 秒ごと `: keepalive`）
  - `GET /api/pngtuber/level`: 単発 JSON 取得（SSE フォールバック・外部確認用）
  - `GET /api/pngtuber/config`: 解決済み画像 URL・対象ソース・しきい値・瞬き設定
  - `GET /api/pngtuber/image/<slot>`: 設定されたローカル画像ファイル（4 スロット限定）の配信
  - `GET /api/pngtuber/inputs`: OBS 音声入力ソース名一覧（ループバックまたは有効な API トークン必須）
  - `GET /api/pngtuber/images`: `data/pngtuber_images/` 配下の既存画像ファイル一覧
- **書き込み（POST・localhost または API トークン必須）**:
  - `POST /api/pngtuber/config`: `data/pngtuber_config.json` へ原子的にマージ保存（`avatar` 指定で複数アバター対応）
  - `POST /api/pngtuber/image/<slot>`: `.png` をサニタイズして `data/pngtuber_images/` へ保存・設定更新（`?avatar=` 対応）
