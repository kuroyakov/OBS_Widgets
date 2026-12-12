# `VoiceCommand/` — 音声認識字幕ちゃん連動 OBS 音声コマンド

音声認識字幕ちゃん（Chrome 拡張 `jimakuChan-auto-lang`）の確定発話を受け取り、OBS Studio の **音量調整・ミュート・フィルタ切替・ホットキー実行・離席中モード切替**（およびマイクミュート連動の字幕ソース自動非表示）を行う設定 UI とバックエンド連携です。

## 動作前提・構成イメージ

- **必須環境**:
  - Python 3（同梱の `python3 server.py` を起動、標準ライブラリのみ）
  - OBS Studio 28+（**obs-websocket 有効化が必須**）
  - Google Chrome ＋ 同梱 Chrome 拡張 `jimakuChan-auto-lang/`
  - 音声認識字幕ちゃん（`https://sayonari.github.io/jimakuChan/v2/` 等を Chrome で開く）

```mermaid
flowchart LR
  Mic["マイク発話"] --> Jimaku["Chrome: 音声認識字幕ちゃん<br/>+ jimakuChan-auto-lang 拡張"]
  Jimaku -->|"POST /api/voice-command/utterance<br/>(X-Widget-Token 必須)"| Server["python3 server.py<br/>(localhost:8080)"]
  Settings["Chrome: VoiceCommand/settings.html<br/>(コマンド設定・テスト実行)"] <--> Server
  Server -->|OBS WebSocket :4455| OBS["OBS Studio<br/>(音量・ミュート・フィルタ・ホットキー)"]
```

## セットアップ（配布パッケージ利用時）

> OBS WebSocket の有効化・サーバー起動・API トークン確認・Chrome 拡張の読み込み手順の詳細は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **OBS WebSocket の有効化とパスワード設定**:
   - OBS Studio の「ツール → WebSocket サーバー設定」で WebSocket サーバーを ON（ポート `4455`）にし、パスワードを設定します。
   - パッケージ直下の `shared/env-config.example.local.js` を `shared/env-config.local.js` にコピーし、`OBS_DEFAULT_PASSWORD` に同じパスワードを記入します（`twitch_config.json` に `obs_password` を設定している場合はそちらが優先されます）。
2. **ローカル統合サーバーを起動する**:
   - パッケージ直下で `python3 server.py` を実行します（`http://localhost:8080` で待ち受け開始）。
   - API トークンは初回に `http://localhost:8080/api/auth/token` へアクセスした際（または認証付き API 利用時）に生成されます。ブラウザで `http://localhost:8080/api/auth/token` を開き、`api_token` の値をコピーしておきます（生成済みの場合は `twitch_config.json` の `api_token` でも確認できます）。
3. **同梱 Chrome 拡張機能（`jimakuChan-auto-lang/`）を導入し、API トークンを設定する**:
   - Chrome で `chrome://extensions` を開き、右上の「デベロッパーモード」を ON にして「パッケージ化されていない拡張機能を読み込む」からパッケージ内の `jimakuChan-auto-lang/` を選択します。
   - 拡張機能の **「詳細」→「拡張機能のオプション」** を開き、手順 2 でコピーした **API トークン**（およびポートを変更した場合はポート番号）を入力して **「保存」** します（トークン未設定のままでは発話がサーバーへ送信されません。詳細は [../jimakuChan-auto-lang/README.md](../jimakuChan-auto-lang/README.md) を参照）。
4. **音声コマンドを設定し、テスト実行で OBS 連携を確認する**:
   - Chrome で `http://localhost:8080/VoiceCommand/settings.html` を開きます。
   - 右上の接続バッジが OBS 接続済みになっていることを確認し、以下を設定して保存します（`voice_command_config.json` に保存され、サーバー再起動なしで即反映されます）。
     - ウェイクワード（既定 `コマンド`）
     - 音量・ミュート対象マッピング（対象エイリアスと OBS 音声入力の紐付け）
     - カスタムコマンド（OBS フィルタ切替 / OBS ホットキー実行 / 離席中モード切替）
     - 任意: 字幕ソース連動（対象マイクのミュートに連動して字幕ソースを非表示・解除時に連動が隠したもののみ復帰）／ 離席時マイクミュート連動
   - 画面内のテスト実行ボタンで OBS が反応することを確認します。
5. **音声認識字幕ちゃんでの発話テスト**:
   - Chrome で「音声認識字幕ちゃん（`https://sayonari.github.io/jimakuChan/v2/`）」を開いて音声認識を開始し、「コマンド、ゲーム音上げて」のように発話します。
   - OBS が操作され、字幕ちゃん画面右下に実行結果トーストが表示されれば完了です。

## 使い方・カスタマイズ

- **基本的な発話形式**: `「<ウェイクワード>、<対象エイリアス><操作>」`（例: 「コマンド、ゲーム音上げて」「コマンド、BGM ミュート」「コマンド、離席」）
- **音量・ミュート自動展開**: 設定した対象エイリアスに対して「上げて / 下げて / ミュート / ミュート解除」が自動で認識されます。
- **離席時マイクミュート連動**: 離席 ON で対象マイクを自動ミュートし、復帰時に自分がミュートしたもののみ解除します（対象マイク未指定時は字幕ソース連動の対象マイクを使用）。
- **設定ファイル**: 保存先はパッケージ直下の `voice_command_config.json` です（テンプレートは `voice_command_config.example.json`）。

## トラブル切り分け

- **発話しても OBS が反応しない / 字幕ちゃん側でトークン未設定と表示される**:
  - `jimakuChan-auto-lang` 拡張の「拡張機能のオプション」に `http://localhost:8080/api/auth/token` の `api_token` が正しく保存されているか確認してください。
  - `python3 server.py` が起動中か確認してください。
- **設定画面（`settings.html`）で OBS ソース一覧が取得できない**:
  - OBS WebSocket サーバーが有効（ポート `4455`）か、`shared/env-config.local.js` の `OBS_DEFAULT_PASSWORD`（または `twitch_config.json` の `obs_password`）が一致しているか確認し、「OBS リソース再取得」ボタンを押してください。
- **ウェイクワードが認識されにくい**:
  - 音声認識字幕ちゃんで実際に文字起こしされる表記に合わせて、`settings.html` のウェイクワード（カンマ区切りで複数登録可）や対象エイリアスを調整してください。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
VoiceCommand/
├── README.md        # 本ドキュメント
├── settings.html    # 音声コマンド設定・テスト実行・履歴確認ページ
├── css/
│   └── settings.css # 設定ページ用スタイル
└── js/
    └── settings.js  # 設定読込/保存・OBSリソース取得・テスト発話・履歴表示ロジック
```

### API（認証必須: ループバック接続または `X-Widget-Token`）

- `GET /api/voice-command/config` / `POST /api/voice-command/config`
- `GET /api/voice-command/obs-resources`
- `GET /api/voice-command/history`
- `POST /api/voice-command/utterance`
- `POST /api/voice-command/test`
- `GET /api/away-state`（読み取り専用） / `POST /api/away-state`（認証必須）
