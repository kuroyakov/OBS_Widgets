# `jimakuChan-auto-lang/` — 音声認識字幕ちゃん 翻訳言語自動切替 ＆ Chrome内蔵翻訳ブリッジ拡張

[CommentViewer](../CommentViewer/README.md) や [VoiceCommand](../VoiceCommand/README.md) と「音声認識字幕ちゃん (`https://sayonari.github.io/jimakuChan/*`)」を連携し、以下の **3つ** の役割を担う Chrome 拡張機能（Manifest V3）です。

1. **字幕ちゃんの翻訳先言語自動切替（5分タイマー）**: 海外コメントの言語に合わせて字幕ちゃんの第1翻訳言語を自動切替し、5分間外国語コメントがなければ英語 (`en`) に自動復帰。
2. **OBS ブラウザソース向け「Chrome内蔵（高速・無料）翻訳」代行ブリッジ**: OBS のブラウザソース（CEF）自体は `window.Translator` を持たないため、`CommentViewer` からの翻訳リクエスト（`CHROME_TRANSLATE_REQ`）を OBS WebSocket 経由で受け取り、**本物の Google Chrome 上の `window.LanguageDetector` ＆ `window.Translator` で高速・無料に日本語へオンデバイス翻訳**して `CHROME_TRANSLATE_RES` を返却します（Chrome 内蔵翻訳が利用できない言語ペアや環境では、外部の Google 翻訳エンドポイント `translate.googleapis.com` へフォールバックして翻訳します）。
3. **OBS 音声コマンド連携（`VoiceCommand`）**: 字幕ちゃんの確定発話を非破壊で取得して `POST http://localhost:8080/api/voice-command/utterance` へ送信し、コマンド一致時は右下バッジ付近に実行結果トーストを表示します。

## ファイル構成と主な責務

```text
jimakuChan-auto-lang/
├── README.md        # 本ドキュメント
├── manifest.json    # Chrome拡張 Manifest V3 定義 (対象URL: sayonari.github.io/jimakuChan/*)
├── background.js    # MV3 Service Worker（X-Widget-Token 付きで server.py への HTTP 通信を代行）
├── content.js       # Isolated World（OBS WebSocket 接続・server.py 同期・バッジUI）
├── page_bridge.js   # MAIN world 純粋ブリッジ（言語セレクト切替・Chrome内蔵翻訳・SpeechRecognitionフック）
├── options.html     # 拡張設定ページ（統合サーバーのポート番号・APIトークン設定）
└── options.js       # options.html 用設定保存スクリプト
```

## 連携フロー

1. OBS ブラウザソース内の [CommentViewer/js/translator-jimaku.js](../CommentViewer/js/translator-jimaku.js) が外国語コメントを受信すると、OBS WebSocket (`BroadcastCustomEvent` / `realm: 'obs-chrome-translate-v1'`) で `CHROME_TRANSLATE_REQ` を送信。
2. 字幕ちゃんタブの Isolated World で動作する [content.js](content.js) が OBS WebSocket でそれを受信し（`obs_password` は [background.js](background.js) が `X-Widget-Token` 付き `GET /api/config` で取得してページ側へ露出させない）、[page_bridge.js](page_bridge.js) へ翻訳を依頼します。
3. [page_bridge.js](page_bridge.js) が Chrome 内蔵の `window.LanguageDetector` と `window.Translator` で日本語へオンデバイス翻訳（利用不可時は Google 翻訳へフォールバック）して `content.js` へ返し、`content.js` が `CHROME_TRANSLATE_RES` を OBS WebSocket で返却します。
4. 同時に `FOREIGN_COMMENT_LANG` イベントで字幕ちゃんの第1翻訳言語セレクトボックスを該当言語へ切り替え、5分カウントダウンを開始します。

## セキュリティと信頼境界

- `api_token`（`X-Widget-Token`）と `obs_password` は `background.js` および `content.js`（Isolated World）内に留め、字幕ちゃんページ本体（MAIN world / `page_bridge.js`）からは参照できない構成です。
- **既知の信頼境界**: 字幕ちゃんページ自体（MAIN world）が侵害された場合、ページ上の発話確定イベント（`OBS_WIDGETS_JIMAKU_UTTERANCE`）に載せる発話テキスト自体は偽装され得ます（資格情報の窃取や設定書き換えは上記隔離とサーバー側トークン検証により遮断されます）。
- トークン未設定・通信失敗・`401` / `403` 発生時も字幕ちゃん本体の音声認識は停止せず、バッジに状態を表示して継続します。

## セットアップ（配布パッケージ利用時）

`CommentViewer` または `VoiceCommand` パッケージに同梱されています。単体では動作しません。

1. Chrome で `chrome://extensions` を開き、右上の「デベロッパーモード」を有効にします。
2. 「パッケージ化されていない拡張機能を読み込む」から、このフォルダを選択します。
3. `chrome://extensions` でこの拡張機能の「詳細」→「拡張機能のオプション」を開き、統合サーバーの待ち受けポート（`OBS_WIDGETS_PORT`、既定 `8080`）と API トークン（`twitch_config.json` の `api_token` またはウィジェット設定画面で確認できるトークン）を保存してください。
4. 音声認識字幕ちゃん（`https://sayonari.github.io/jimakuChan/v2/`）のページを Chrome で開いておきます。サーバーと OBS の起動手順は `CommentViewer/README.md` または `VoiceCommand/README.md` の「セットアップ（配布パッケージ利用時）」を参照してください。
