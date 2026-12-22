# `KeyboardVisualizer/` — MIDI 鍵盤ビジュアライザー ＆ OBS 自動ダッキング

Web MIDI API で MIDI キーボードの演奏をリアルタイムに検知し、OBS 上の透過オーバーレイに **88 鍵盤の発光** と **コード名表示** を反映するウィジェットです。演奏している間だけ OBS の BGM を自動でフェードアウト（ダッキング）し、弾き終えて無音が続くと自動でフェードイン復帰させる機能も備えています。

## 動作前提・構成イメージ

- **必須環境**:
  - OBS Studio 28+（**obs-websocket 有効化が必須**）
  - Google Chrome 等の Web MIDI API 対応ブラウザ（OBS のブラウザソースは Web MIDI に直接アクセスできない場合があるため、入力は Chrome 側で受けます）
  - MIDI キーボード（PC に接続済み）
- **Python サーバー**: 不要

```mermaid
flowchart LR
  MIDI["MIDI キーボード"] -->|Web MIDI API| Chrome["Google Chrome<br/>KeyboardVisualizer/keyboard.html<br/>(入力検知・BGM自動ダッキング)"]
  Chrome -->|OBS WebSocket<br/>BroadcastCustomEvent| OBS["OBS Studio<br/>(obs-websocket:4455)"]
  OBS -->|鍵盤・コードイベント転送| Viewer["KeyboardVisualizer/viewer.html<br/>(OBS ブラウザソース)"]
  Chrome -.->|BGM 音量フェード制御 (WS)| OBS
```

## セットアップ（配布パッケージ利用時）

> 配布 ZIP の展開・OBS ブラウザソース追加・OBS WebSocket 設定の詳細は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **OBS WebSocket を有効にし、パスワードを設定する**:
   - OBS Studio の「ツール → WebSocket サーバー設定」で WebSocket サーバーを有効にします（既定ポート `4455`）。
   - サーバー利用時は `data/twitch_config.json` の `obs_password` に OBS 側のパスワードを保存すると `/api/config` 経由で自動反映されます（OBS 側で認証を無効にしている場合は省略可）。
2. **OBS に表示用ブラウザソース（`viewer.html`）を追加する**:
   - OBS で「ブラウザ」ソースを追加し、ソース名を **`KeyboardVisualizer`**（任意ですが外部連携時の既定名）にします。
   - **「ローカルファイル」** にチェックを入れ、`KeyboardVisualizer/viewer.html` を指定します。
   - **幅 / 高さ**: `1920` × `320` など、鍵盤画像を横長に収めたいサイズを設定します（配信画面下部に配置する想定）。
3. **Google Chrome で入力用マスター画面（`keyboard.html`）を開く**:
   - `KeyboardVisualizer/keyboard.html` を Google Chrome で開き、MIDI デバイスへのアクセス許可を求められたら「許可」します。
   - 画面上のステータスで **MIDI** が接続済み、**OBS** が接続済みになっていることを確認します。
4. **動作確認**:
   - MIDI キーボードを弾き、Chrome 側の `keyboard.html` と OBS 側の `viewer.html` の両方で鍵盤が光れば完了です（初期状態ではコード名表示 `chordDisplay` がオフのため、単体利用時は鍵盤発光のみ表示されます。コード名表示は外部コントロール連携時に有効化できます）。
   - ※ 配信中は Chrome の `keyboard.html` タブを開いたままにしておきます（OBS 側へ配信するのは `viewer.html` のみ）。

## 使い方・カスタマイズ

- **Chrome 側（`keyboard.html`）のショートカットキー**:
  - `S` キー: MIDI 受信と BGM 自動ダッキングの一時停止（`PAUSED`）／再開（`ACTIVE`）を切替（一時停止時は点灯中の鍵盤をクリアし、BGM を通常音量へ戻します）
  - `H` キー: ステータスモニターの表示 / 非表示を切替
- **鍵盤背景画像の差し替え**:
  - 初期状態では同梱のサンプル画像（`keyboard.example.png`）が表示されます。
  - お手持ちのキーボード写真や専用画像を使いたい場合は、同フォルダ内へ `keyboard.png` という名前で配置してください（`keyboard.png` が優先表示され、未配置時のみ `keyboard.example.png` にフォールバックします）。
- **BGM 自動ダッキングを使う場合の OBS 側設定（任意）**:
  - OBS Studio 28+ 標準の obs-websocket（`GetInputVolume` / `SetInputVolume`）による音量段階制御（`1200 ms` / `50 ms` 刻み）で動作するため、**Move Transition 等の外部プラグインや Lua スクリプトは不要**です。
  - 以下の名前で OBS のソースを用意すると、演奏開始（5 秒以内に 5 打鍵）で完全消音へフェードアウト、無音継続（既定 `-45 dB` 未満が `5000 ms` 継続）または `S` キー／遠隔停止で元の基準音量へ自動フェードイン復帰します。
    - BGM ソース名: 既定 `BGM`（設定キー: `obs_media_sources.keyboardBgm`）
    - 無音監視対象オーディオソース名: 既定 `Desktop Audio`（設定キー: `obs_audio_sources.desktop`）
  - 自分の OBS の名前が異なる場合は、統合管理画面（`http://localhost:8080/Admin/`）の「共通設定」タブ（OBS ソース名設定）、または `data/twitch_config.json` / 設定 API の `obs_media_sources.keyboardBgm`・`obs_audio_sources.desktop` で上書きできます（`/api/config` 経由で自動反映。空欄保存時は既定値 `BGM` / `Desktop Audio` を使用し、旧 `obs_media_sources.bgm` へはフォールバックしません）。

## トラブル切り分け

- **Chrome 側（`keyboard.html`）では光るが OBS 側（`viewer.html`）が光らない**:
  - Chrome と OBS ブラウザソースは別プロセスのため、OBS WebSocket 経由で連携しています。両方の OBS 接続状態と、`data/twitch_config.json` の `obs_password` を確認してください。
- **MIDI キーボードが認識されない**:
  - Chrome で開いているか確認し（Safari / Firefox では Web MIDI が制限される場合があります）、MIDI 権限がブロックされていないか確認してください。
- **BGM 自動ダッキングが動かない**:
  - BGM ソース名（既定 `BGM`、`obs_media_sources.keyboardBgm`）および監視音声ソース名（既定 `Desktop Audio`、`obs_audio_sources.desktop`）が OBS 側と一致しているか確認してください。ソースが存在しない場合は画面の BGM ステータス欄およびブラウザコンソールにエラーが表示されます。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
KeyboardVisualizer/
├── README.md            # 本ドキュメント
├── keyboard.html        # Chrome で開く MIDI 入力検知＆OBS制御マスター画面
├── viewer.html          # OBS ブラウザソース用の透過鍵盤・コード表示ビューア
├── keyboard.example.png # 同梱サンプルの 88 鍵盤ベース画像（keyboard.png 未配置時に使用）
├── css/
│   ├── keyboard.css     # マスター画面用スタイル（鍵盤発光・ステータス UI）
│   └── viewer.css       # OBS 透過ビューア用スタイル（鍵盤・コード表示）
└── js/
    ├── keyboard.js      # Web MIDI 入力処理・鍵盤ハイライト・OBS BGMダッキング・外部操作連携
    └── viewer.js        # OBS WebSocket / BroadcastChannel 経由の鍵盤発光・コード判定エンジン
```

### 動作の仕組みと外部コントロールパネル連携

- `keyboard.html` で受け取った MIDI イベントを OBS WebSocket の `BroadcastCustomEvent` および `BroadcastChannel('keyboard_visualizer_channel_v1')` で `viewer.html` へ転送します。
- 外部コントロールパネルからの `KEYBOARD_CONTROL` イベントを受け取り、OBS ソース `KeyboardVisualizer` の表示切替や MIDI 受信の一時停止（`KEYBOARD_STATE` で双方向同期）に対応します。
- `viewer.js` は 88 鍵盤（A0〜C8）の発光管理に加え、NoteOff 取りこぼし時の 30 秒自動消灯タイマーとコード判定エンジンを内蔵しています。
