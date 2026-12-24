# プライバシーポリシー (OBS_Widgets)

本ドキュメントは、本リポジトリ（`OBS_Widgets`）に含まれる YouTube Live 枠作成・既存ストリーム選択機能（`server/youtube_live_api.py` および `CommentViewer/settings.html`）における Google OAuth 2.0 認可および YouTube Data API v3 のデータ取り扱い方針を定めるものです。

## 1. 利用形態（所有者本人のローカル環境専用）

- 本機能は、**リポジトリ所有者（設定者）本人が自身のコンピュータ（ローカル環境 `http://localhost:8080`）上でのみ実行・利用すること**を目的としています。
- 第三者向けのホスティングサービスやマルチテナントサービスとしては提供しません。

## 2. アクセス範囲と利用スコープ

- 本機能が Google OAuth 2.0 で要求するスコープは、枠作成に必要な最小権限 **`https://www.googleapis.com/auth/youtube.force-ssl`** のみです。
- アクセス対象は、認可された**所有者本人の YouTube チャンネルにおける配信枠（`liveBroadcasts`）の作成・紐づけ、任意指定時の動画カテゴリ取得・更新（`videos.list?part=snippet`・`videos.update?part=snippet` による既存メタデータ保全と `categoryId` 設定）、既存ストリーム一覧の参照（`liveStreams.list?mine=true`）、ならびに自身のチャンネル確認（`channels.list?mine=true`）**に限定されます。
- チャット投稿・モデレーションや他人のチャンネルデータの収集は行いません。

## 3. 取得情報の保存と第三者非共有

- Google OAuth 2.0 で取得したリフレッシュトークン（`refresh_token`）、認可チャンネル情報（チャンネル ID・チャンネル名）、および選択されたストリームの非秘密識別情報（ストリーム ID・タイトル）と直近作成枠情報は、**所有者のローカルマシン上の `data/youtube_api_state.json`（POSIX `0o600` 保護・`.gitignore` 対象・HTTP 静的配信 `403` 遮断対象）にのみ保存**されます（ストリームキーや RTMPS URL は保存・表示しません）。
- アクセストークン（`access_token`）はローカルサーバーのメモリ上にのみ一時キャッシュし、ファイルへの永続化は行いません。
- これらの認証情報およびチャンネル情報は、Google / YouTube API との通信以外の目的で使用せず、**第三者へ送信・提供・共有することは一切ありません**。

## 4. 認可の取り消し（アクセス権の削除）

- 利用者はいつでも、[Google アカウントのセキュリティ・権限管理ページ](https://myaccount.google.com/permissions) から本アプリに対するアクセス権限を取り消すことができます。
- ローカル環境から認証情報を削除する場合は、展開フォルダ（またはリポジトリ）内の `data/youtube_api_state.json` および `data/youtube_api_client_secret.json` を削除してください（旧バージョンからの自動移行により直下に `youtube_api_state.json.migrated*` / `youtube_api_client_secret.json.migrated*` の退避ファイルが残っている場合は、あわせて削除してください）。
