# `jimakuChan-auto-lang/` — 音声認識字幕ちゃん 翻訳言語自動切替 ＆ Chrome内蔵翻訳ブリッジ拡張

`CommentViewer` や `VoiceCommand` と「音声認識字幕ちゃん（`https://sayonari.github.io/jimakuChan/*` および `https://www.sayonari.com/trans_asr/*`）」を連携する Chrome 拡張機能（Manifest V3）です。以下の 3 つの役割を担います。

1. **字幕ちゃんの翻訳先言語自動切替（5 分タイマー）**: 海外コメントの言語に合わせて字幕ちゃんの第 1 翻訳言語を自動切替し、5 分間外国語コメントがなければ英語（`en`）に自動復帰します。
2. **OBS 向け Chrome 内蔵翻訳代行ブリッジ**: OBS のブラウザソース（CEF）は `window.Translator` を持たないため、`CommentViewer` からの翻訳リクエストを OBS WebSocket 経由で受け取り、Google Chrome 上のオンデバイス翻訳（`window.LanguageDetector` / `window.Translator`、利用不可時は Google 翻訳へフォールバック）の結果を返却します。
3. **OBS 音声コマンド連携（`VoiceCommand`）**: 字幕ちゃんの確定発話を非破壊で取得してローカル統合サーバーへ送信し、コマンド一致時に画面右下のバッジ付近へ実行結果トーストを表示します。

## 動作前提・構成イメージ

- **前提パッケージ**: 統合パッケージ（`obs-widgets`）に同梱されています（単体では動作しません）。
- **必須環境**: Google Chrome ＋ `python3 server.py`（起動済み）＋ OBS Studio 28+（obs-websocket 有効、翻訳ブリッジ／字幕言語切替時）

```mermaid
flowchart LR
  OBS["OBS: CommentViewer<br/>(OBS WebSocket)"] <-->|翻訳リクエスト / 言語通知| Content["jimakuChan-auto-lang<br/>(content.js / page_bridge.js)"]
  Content <-->|X-Widget-Token 付き通信| Bg["background.js<br/>(Service Worker)"]
  Bg <-->|HTTP localhost:8080| Server["python3 server.py<br/>(VoiceCommand / CommentViewer)"]
```

## セットアップ（配布パッケージ利用時）

> サーバー起動・API トークン確認・Chrome 拡張読み込みの基本手順は [docs/COMMON_SETUP.md](../docs/COMMON_SETUP.md) を参照してください。

1. **ローカル統合サーバーを起動し、API トークンを確認する**:
   - 統合パッケージ（`obs-widgets`）の Lua ランチャー（`obs_widgets_launcher.lua`）またはルートフォルダでの `python3 server.py` でローカル統合サーバーを起動します。
   - PC のブラウザで `http://localhost:8080/api/auth/token` を開き、`api_token` の値をコピーします（初回に `/api/auth/token` へアクセスした際、または認証付き API 利用時に生成されます。生成済みの場合は `data/twitch_config.json` の `api_token` でも確認できます）。
2. **Chrome へ拡張機能を読み込む**:
   - Chrome で `chrome://extensions` を開き、右上の **「デベロッパーモード」** を ON にします。
   - **「パッケージ化されていない拡張機能を読み込む」** をクリックし、この `jimakuChan-auto-lang/` フォルダを選択します。
3. **拡張機能のオプションでポートと API トークンを保存する**:
   - `chrome://extensions` で本拡張の **「詳細」→「拡張機能のオプション」** を開きます。
   - **統合サーバー ポート番号**（既定 `8080`、`OBS_WIDGETS_PORT` を変更している場合は合わせる）と、手順 1 でコピーした **API トークン（`X-Widget-Token`）** を入力して **「保存」** をクリックします。
4. **音声認識字幕ちゃんを開いて動作を確認する**:
   - Chrome で音声認識字幕ちゃん（`https://sayonari.github.io/jimakuChan/v2/`）を開きます。
   - 画面右下に拡張機能のステータスバッジが表示され、エラー（トークン未設定や認証エラー）が出ていなければ準備完了です。
   - サーバーと OBS 側の詳しい手順は、統合パッケージ同梱の [CommentViewer/README.md](../CommentViewer/README.md) または [VoiceCommand/README.md](../VoiceCommand/README.md) を参照してください。

## 使い方・カスタマイズ

- **通常運用**: 配信中は Chrome で音声認識字幕ちゃんのタブを開いたままにしておきます。言語自動切替・翻訳ブリッジ・音声コマンド送信はすべてバックグラウンドで自動動作します。
- **設定のリセット**: 拡張機能のオプション画面にある「デフォルトに戻す (8080・トークン消去)」で設定を初期化できます。

## トラブル切り分け

- **バッジにトークン未設定・認証エラー（`401` / `403`）が出る**:
  - 拡張機能のオプション画面で、`http://localhost:8080/api/auth/token` の最新の `api_token` を再入力して保存し、字幕ちゃんタブをリロードしてください（トークン未設定や通信失敗時でも字幕ちゃん本体の音声認識は停止しません）。
- **OBS WebSocket に接続できない（翻訳ブリッジが動かない）**:
  - 接続先ポートとパスワードは、接続・再接続のたびに `/api/config`（Admin「共通設定」／`data/twitch_config.json` の `obs_ws_port`〔既定 `4455`〕と `obs_password`）へ自動追従します。タブを開いたまま OBS と Admin の設定を合わせれば、リロードなしで自動再接続されます。
  - 認証に失敗した場合（close code `4009`）は画面右下のバッジに `OBS認証失敗` が表示され、DevTools コンソールにパスワードを含まない診断ログ（ポート番号・close code 等）が出力されます。OBS 側と Admin 側の設定を一致させて自動再接続に成功すると、バッジ表示は自動で解除されます。
  - 接続が拒否される場合は、OBS Studio の WebSocket サーバーが有効になっているか、および Admin の `obs_ws_port` が OBS 側ポートと一致しているか確認してください。
- **拡張が字幕ちゃんページで動かない**:
  - 対象 URL は `https://sayonari.github.io/jimakuChan/*` および `https://www.sayonari.com/trans_asr/*` です。拡張を読み込み直した場合は字幕ちゃんタブをリロードしてください。

---

## 開発者向け情報

### ファイル構成と主な責務

```text
jimakuChan-auto-lang/
├── README.md        # 本ドキュメント
├── manifest.json    # Chrome拡張 Manifest V3 定義 (対象URL: sayonari.github.io/jimakuChan/*, www.sayonari.com/trans_asr/*)
├── background.js    # MV3 Service Worker（X-Widget-Token 付きで server.py への HTTP 通信を代行）
├── content.js       # Isolated World（OBS WebSocket 接続・server.py 同期・バッジUI）
├── page_bridge.js   # MAIN world 純粋ブリッジ（言語セレクト切替・Chrome内蔵翻訳・SpeechRecognitionフック）
├── options.html     # 拡張設定ページ（統合サーバーのポート番号・APIトークン設定）
└── options.js       # options.html 用設定保存スクリプト
```

### 連携フロー

1. OBS ブラウザソース内の `CommentViewer/js/translator-jimaku.js` が外国語コメントを受信すると、OBS WebSocket（`BroadcastCustomEvent` / `realm: 'obs-chrome-translate-v1'`）で `CHROME_TRANSLATE_REQ` を送信します。
2. 字幕ちゃんタブの Isolated World で動作する [content.js](content.js) が OBS WebSocket で受信し（`obs_password` は [background.js](background.js) が `X-Widget-Token` 付き `GET /api/config` で取得してページ側へ露出させない）、[page_bridge.js](page_bridge.js) へ翻訳を依頼します。
3. [page_bridge.js](page_bridge.js) が Chrome 内蔵の `window.LanguageDetector` と `window.Translator` で日本語へオンデバイス翻訳（利用不可時は `translate.googleapis.com` へフォールバック）して `content.js` へ返し、`content.js` が `CHROME_TRANSLATE_RES` を OBS WebSocket で返却します。
4. 同時に `FOREIGN_COMMENT_LANG` イベントで字幕ちゃんの第 1 翻訳言語セレクトボックスを該当言語へ切り替え、5 分カウントダウンを開始します。

### セキュリティと信頼境界

- `api_token`（`X-Widget-Token`）と `obs_password` は `background.js` および `content.js`（Isolated World）内に留め、字幕ちゃんページ本体（MAIN world / `page_bridge.js`）からは参照できない構成です。
- **既知の信頼境界**: 字幕ちゃんページ自体（MAIN world）が侵害された場合、ページ上の発話確定イベント（`OBS_WIDGETS_JIMAKU_UTTERANCE`）に載せる発話テキスト自体は偽装され得ます（資格情報の窃取や設定書き換えは上記隔離とサーバー側トークン検証により遮断されます）。
- トークン未設定・通信失敗・`401` / `403` 発生時も字幕ちゃん本体の音声認識は停止せず、バッジに状態を表示して継続します。
