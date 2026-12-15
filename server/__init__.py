"""
OBS Widgets バックエンドサーバーパッケージ
各機能モジュール:
- config.py               : ポート・パス・SSL設定・data/twitch_config.json の読み書き・プリセット定義
- twitch_api.py           : Twitch OAuth トークン検証・自動リフレッシュ・Helix API 呼び出し・カテゴリ検索・EventSub 登録
- translator.py           : 外国語コメントの日本語翻訳 (不在時は翻訳エンドポイントのみ縮退)
- subtitle_lang.py        : 音声認識字幕ちゃん (jimakuChan) 翻訳言語ステート管理 (不在時は字幕言語エンドポイントのみ縮退)
- subtitle_mute_link.py   : マイクミュートと字幕ソース非表示の連動 (data/voice_command_config.json 駆動)
- tts_state.py            : TTS 読み上げ状態のクライアント別管理・集約 (TTL 自動失効付き)
- voicevox.py             : ローカル VOICEVOX Engine 話者一覧取得・WAV音声合成
- youtube_chat.py         : YouTube Live チャット＆スパチャ直接取得マネージャー (InnerTube 方式)
- youtube_live_api.py     : YouTube Live 枠作成・既存ストリーム選択・Google OAuth 2.0 管理 (任意モジュール)
- twitcasting_chat.py     : ツイキャス (TwitCasting) 公式 API v2 認可・配信検出・コメントポーリング
- comment_viewer_users.py : CommentViewer ユーザー台帳（呼び方・メモ・履歴）永続化
- voice_command.py        : 音声認識字幕ちゃん連動の OBS 音声コマンド判定・実行
- away_state.py           : 離席状態の単一管理ストアとリアクタ通知基盤
- away_reactors.py        : 離席状態連動リアクタ群 (Ticker 切替・マイクミュート自動復帰)
- chatcanvas.py           : ChatCanvas 共有画像インメモリストア・SSE 配信
- obs_ws.py               : 最小 OBS WebSocket (v5) クライアント (ブラウザソース再読み込み・PNGTuber 音声メーター監視用)
- event_log.py            : サーバー常設イベントログ (data/logs/event-YYYYMMDD.jsonl、14日保持)
- feed_log.py             : コメント・アラート履歴ログ (data/logs/feed-YYYYMMDD.jsonl、無期限、UC-09)
- pngtuber_audio.py       : PNGTuber 用 OBS 音声レベル計測・設定管理
- extensions.py           : 拡張ディレクトリ機構 (OBS_WIDGETS_EXTENSIONS_DIR / extensions/、静的マウント・任意モジュール読み込み)
- handler.py              : HTTP リクエストハンドラ (UnifiedWidgetHandler)

拡張ディレクトリ側 (extensions/server_modules/) にも任意モジュールを配置でき、
同名モジュールがパッケージ内に無い場合に読み込まれる (詳細は SPEC.md の拡張機構)。
"""
