/**
 * ローカル環境個別設定テンプレート (/shared/env-config.example.local.js)
 * 必要に応じて同ディレクトリに「env-config.local.js」としてコピーし、
 * 各設定値を入力してください。
 */
window.OBS_LOCAL_ENV = {
  OBS_DEFAULT_PASSWORD: 'YOUR_OBS_PASSWORD',
  TWITCH_CHANNEL: 'your_channel',
  STREAMER_NAME: 'STREAMER_NAME'
  // OBS のシーン名・ソース名・フィルタ名が既定値と異なる場合は、必要なものだけ
  // 上書きできます（例）:
  // OBS_SCENE_NAMES: { starting: '開始画面', liveMain: 'メイン', liveChat: '雑談', ending: '終了画面', intermission: '中断画面' },
  // OBS_MEDIA_SOURCES: { intro: 'イントロ', bgm: 'BGMソース', keyboardBgm: 'BGMソース', outro: 'アウトロ', keyboardVisualizer: 'KeyboardVisualizer' },
  // 拡張モジュール等（外部プラグインのフェードフィルタ等）で利用するフィルタ名の上書き例:
  // OBS_FILTER_NAMES: { bgmFadeIn: 'フェードイン', bgmFadeOut: 'フェードアウト' },
  // OBS_AUDIO_SOURCES: { desktop: 'デスクトップ音声' },
  // KeyboardVisualizer の BGM フェード時間 (ms, 整数 0〜10000、既定 1200、0 で即時切替) のローカル上書き例:
  // KEYBOARD_BGM_FADE_OUT_MS: 1200,
  // KEYBOARD_BGM_FADE_IN_MS: 1200,
  // 統合サーバーの待ち受けポート (OBS_WIDGETS_PORT) を 8080 から変更した場合のローカル上書き例（省略時は 8080）:
  // SERVER_PORT: 8080
};
