# `twitch-audio-panner/` — MixConsole（ブラウザタブ別パンニング・EQ・聖徳太子モード拡張）

Chrome で開いている複数タブ（Twitch 複数視点配信・YouTube・BGM 等）の音声を個別に制御し、**L/R パンニング・フェーダー音量・Mute / Solo・Arturia Pre 1973 風 3 バンド EQ＋HPF・LUFS ラウドネスメーター・ワンクリック「聖徳太子モード」（自動 L/R 振り分け＆音量均一化）** を提供する Chrome 拡張機能（Manifest V3）です。

## 動作前提・構成イメージ

- **必須環境**: Google Chrome（Chromium 系ブラウザ）
- **OBS / Python サーバー**: 不要（Chrome 拡張単体で完結します）

```mermaid
flowchart LR
  Tabs["Chrome の音声再生タブ<br/>(Twitch / YouTube / BGM 等)"] -->|"Web Audio API<br/>(content.js)"| Audio["3バンドEQ / HPF / L-Rパン / 音量制御"]
  Popup["拡張ポップアップ UI<br/>(popup.html)"] <-->|"タブ別設定・聖徳太子モード"| Audio
  Bg["background.js<br/>(同一オリジン遷移時の設定復元)"] -.-> Audio
```

## セットアップ（配布パッケージ利用時）

> **配布位置づけ**: `twitch-audio-panner/` は別リポジトリへ切り出し予定（#160）のため、切り出し完了までは統合パッケージ（`obs-widgets-vX.Y.Z`）への暫定同梱としています。過去の単体配布版が必要な場合は GitHub の既存 Releases を参照してください。

1. 統合パッケージ（`obs-widgets-vX.Y.Z-win64.zip` または `obs-widgets-vX.Y.Z.zip`）を任意のフォルダへ展開します。
2. Google Chrome でアドレスバーに `chrome://extensions` と入力して開きます。
3. 画面右上の **「デベロッパーモード」** を ON にします。
4. 左上の **「パッケージ化されていない拡張機能を読み込む」** をクリックし、展開した `twitch-audio-panner/` フォルダを選択します。
5. **動作確認**: 音声を再生しているタブを開いた状態で Chrome ツールバーの拡張機能アイコンをクリックし、タブごとのミキサーストリップとメーターが表示されれば完了です（OBS は不要です）。

## 使い方・カスタマイズ

- **チャンネルストリップ操作**: タブごとに音量フェーダー、L/R パンノブ、**Mute / Solo** を操作できます（ロータリーノブはドラッグ・ホイール微調整・ダブルクリックリセットに対応）。
- **聖徳太子モード**: 複数タブを同時に聞く際、ワンクリックで L/R 定位を自動分散し、-15 LUFS ターゲットで音量を自動均一化します。
- **Pre 1973 風 EQ モーダル**: 各チャンネルの EQ ボタンから HPF・Low Shelf・Mid Peaking・High Shelf（12kHz）を個別に調整できます。
- **リロード・遷移時の復元**: 同一オリジン内のページ遷移・リロード時はタブ別のパン・音量・EQ 設定が自動で再適用されます。

## トラブル切り分け

- **ミキサーにタブが表示されない / 音が変わらない**:
  - 拡張機能を読み込む前から開いていたタブは、一度ページをリロードしてから拡張機能アイコンを開き直してください。
  - 実際に音声（`<video>` / `<audio>`）を再生しているタブが対象になります。
- **拡張機能のアイコンが見当たらない**:
  - Chrome ツールバー右上のパズルアイコン（拡張機能）から本拡張をピン留めするとすぐ開けます。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
twitch-audio-panner/
├── README.md                  # 本ドキュメント
├── manifest.json              # Chrome拡張 Manifest V3 定義
├── popup.html                 # ミキサーラック ＆ Pre 1973 EQモーダルのHTML構造
├── popup.css                  # ミキサーストリップ・アナログノブ・LEDメーター等のスタイル
├── popup.js                   # チャンネルストリップ生成・聖徳太子オートパン/レベラー・EQモーダル連携
├── js/
│   └── rotary-and-utils.js    # 同軸ロータリーノブ操作・LUFS/RMS変換・メーター描画・フォーマット共通関数
├── content.js                 # 各タブ内に注入される Web Audio API グラフ (StereoPanner + 4段BiquadFilter + LUFS計測)
├── background.js              # タブ遷移・リロード時の設定自動再適用 Service Worker
└── icons/                     # 拡張機能アイコン ＆ 聖徳太子メダリオン画像アセット
```

### 各ファイルの役割

- **[popup.html](popup.html)** / **[popup.css](popup.css)**: ポップアップ UI のマークアップとスタイルを分離。デザイン変更時は `popup.css` のみを編集します。
- **[js/rotary-and-utils.js](js/rotary-and-utils.js)**: ドラッグ・ダブルクリックリセット・ホイール微調整に対応したロータリーノブ制御（`setupRotaryControl`）、LUFS メーター表示更新（`updateTrackMeterUI`、`setLufsDisplay`）、周波数・ゲインのフォーマット関数群。
- **[popup.js](popup.js)**: 音声再生中タブの検出、チャンネルストリップ UI 構築、Solo / Mute、聖徳太子モード（自動 L/R 定位分散＋-15 LUFS 自動ゲイン調整）、Pre 1973 EQ モーダル連携。
- **[content.js](content.js)**: ページ内の `<video>` / `<audio>` 要素を `AudioContext` に接続し、`Source → HPF → Low Shelf → Mid Peaking → High Shelf (12kHz) → Gain → StereoPanner → Destination` の処理チェーンを構築します（`High Shelf` 出力から `AnalyserNode` へ分岐し、Post-EQ / Pre-Gain のラウドネスを計測）。
- **[background.js](background.js)**: タブのリロードや同一オリジン内遷移時に `chrome.storage.session` からパン・音量・EQ 設定を自動復元し（保存時のオリジン一致時のみ注入、マスター音量・ミュート状態は `chrome.storage.local` に保持）、タブを閉じると設定をクリーンアップします。
