# リリース署名鍵（Ed25519）運用ランブック

本書は、`OBS_Widgets` のリリース資産（`SHA256SUMS.txt` / `SHA256SUMS.txt.sig`）に対する Ed25519 署名の鍵生成・保管・CI 設定・計画的ローテーション・紛失／漏洩時の復旧手順を定義します（Issue #232）。

---

## 1. 適用範囲と信頼境界

- **2 層防御の役割分担**:
  1. **第 1 層（Ed25519 署名検証）**: `SHA256SUMS.txt` の生バイト列が、`server/updater.py` の `PINNED_RELEASE_PUBLIC_KEYS` にピン留めされた正規公開鍵の秘密鍵で署名されていることを `SHA256SUMS.txt.sig` により検証します（Release アセット差し替え・不正 Release 作成の検知）。検証は `parse_sha256sums` および ZIP ダウンロードより前に実行されます。
  2. **第 2 層（SHA-256 検証）**: 認証済み `SHA256SUMS.txt` と配布 ZIP 全バイトを定数時間比較（`hmac.compare_digest`）で照合します（転送破損・部分改ざんの検知）。
- **パッケージ別適用範囲**:
  - **統合パッケージ `obs-widgets`（配布版）**: 自己アップデーター（`server/updater.py` + `server/ed25519.py`）が自動で Ed25519 署名検証と SHA-256 検証を実行します。
  - **単独配布 `endroll`**: `release.yml` が同じく `SHA256SUMS.txt.sig` を添付します。自己アップデーター対象外のため、手動検証対象となります（§6 参照）。
  - **開発環境（`.git` 存在時）および非パッケージ実行**: 自己アップデーター自体が無効化されます。
- **検証器と鍵形式**:
  - 配布側 `server/ed25519.py` は Python 標準ライブラリのみ・**検証専用**（RFC 8032 §5.1.7 厳格準拠）。秘密鍵処理・署名生成コードは同梱されません。
  - 鍵生成・署名・検証ツールは `tools/sign_release.py`（Python 標準ライブラリのみ）を使用します。
  - 秘密鍵は raw 32 バイトシードの標準 Base64、公開鍵は raw 32 バイト点の標準 Base64 を使用します。
  - `SHA256SUMS.txt.sig` は UTF-8 テキスト・1 行 1 署名形式（上限 8 行・上限 8 KB）：
    ```text
    ed25519:<key_id>:<base64_raw_64B_signature>
    ```
- **脅威モデルの現実的境界**:
  - GitHub Environment `release` の Secrets 保管＋手動承認ゲート（Required reviewers = オーナー）により、Release アセット差し替え・不正 Release 作成・トークン単独漏洩に対する防御を強化します。
  - リポジトリ管理者アカウント自体の完全奪取とワークフロー改ざんまでは Secrets 単独では防げないため、GitHub アカウントの 2FA・Environment 承認ゲート・タグ保護ルール（`obs-widgets-v*.*.*` / `endroll-v*.*.*`）を併用します。

---

## 2. 初回セットアップ（鍵生成・GitHub Environment / Secrets 登録・公開鍵ピン留め）

所要目安: 約 5 分（初回のみ）。秘密鍵は **絶対にリポジトリへコミットしない** でください。

### 2.1 ローカル環境での鍵ペア生成

```bash
python3 tools/sign_release.py keygen --key-id 2026-primary
```

出力される値:
- `RELEASE_ED25519_KEY_ID`（例: `2026-primary`）
- `RELEASE_ED25519_PRIVATE_KEY`（32 バイト raw シードの標準 Base64）
- `PINNED_RELEASE_PUBLIC_KEYS` へ記載する公開鍵エントリ（32 バイト raw 公開鍵の標準 Base64）

> **注意**: 画面出力に残したくない場合は `--private-key-out /path/to/secure_seed.key` を指定し、転記完了後に一時ファイルを確実に削除してください。

### 2.2 オフライン正本バックアップ

1. `RELEASE_ED25519_KEY_ID` と `RELEASE_ED25519_PRIVATE_KEY` の組を、パスワードマネージャー（1Password / Apple Passwords 等）または暗号化オフラインストレージへ正本バックアップとして保存します。
2. ローカルディスク上に一時保存した秘密鍵ファイルがあれば削除します。

### 2.3 GitHub Environment `release` と Secrets の登録

1. GitHub リポジトリの **Settings → Environments** を開き、`release` という名前の Environment を作成します。
2. **Deployment protection rules** で **Required reviewers** を有効にし、リポジトリオーナーを追加します（タグ push 後、オーナーの 1 クリック承認まで `publish` ジョブの秘密鍵利用が保留されます）。
3. 必要に応じて **Deployment branches and tags** で保護対象をリリース用タグ（`obs-widgets-v*.*.*`, `endroll-v*.*.*`）に制限し、**Settings → Rules → Rulesets** でタグ保護ルール（削除・強制更新禁止）を設定します。
4. Environment `release` 配下の **Environment secrets** に以下 2 件を登録します：
   - `RELEASE_ED25519_KEY_ID`: `2026-primary`
   - `RELEASE_ED25519_PRIVATE_KEY`: 生成した 32 バイトシードの Base64 文字列

> **補足**: `release.yml` の `dry_run=true`（`build` ジョブのみ）は Secrets 不要のまま動作します。本番 `publish` ジョブでは Secrets 未設定時に fail-closed で即失敗し、無署名 Release の誤公開を防止します。

### 2.4 公開鍵のコード内ピン留めと自己検証

1. `server/updater.py` の `PINNED_RELEASE_PUBLIC_KEYS` に、公開鍵のみを登録します：
   ```python
   PINNED_RELEASE_PUBLIC_KEYS: dict[str, str] = {
       "2026-primary": "<生成された32バイト公開鍵のBase64>",
   }
   ```
2. `server/test_updater.py` のデフォルト定数アサートを必要に応じて同期し、単体テストを実行します：
   ```bash
   python3 -m unittest discover -s server -p 'test_*.py'
   python3 -m unittest discover -s tools -p 'test_*.py'
   ```
3. `release.yml` の `publish` ジョブは `SHA256SUMS.txt.sig` 生成直後に `python3 tools/sign_release.py verify --input dist/SHA256SUMS.txt --signature dist/SHA256SUMS.txt.sig` を実行し、Secrets 側の秘密鍵と `server/updater.py` のピン留め公開鍵が一致しない場合は Release 作成前に必ず失敗させます。

---

## 3. 計画的ローテーション（年 1 回または必要時・無停止 2 ステップ）

複数鍵ピン留め（`PINNED_RELEASE_PUBLIC_KEYS`）と複数行 `.sig` 形式により、既存ユーザーの自動更新を止めずに鍵を交代できます（所要目安: 約 10 分）。

### Step 1: 新公開鍵の事前配布（旧鍵と併記）

1. ローカルで新鍵ペアを生成します（例: `2027-primary`）：
   ```bash
   python3 tools/sign_release.py keygen --key-id 2027-primary
   ```
2. 新秘密鍵をオフライン正本バックアップへ保存します（この時点では GitHub Secrets はまだ旧鍵のまま）。
3. `server/updater.py` の `PINNED_RELEASE_PUBLIC_KEYS` に **旧鍵を残したまま新公開鍵を追加** して通常リリースします：
   ```python
   PINNED_RELEASE_PUBLIC_KEYS: dict[str, str] = {
       "2026-primary": "<旧公開鍵>",
       "2027-primary": "<新公開鍵>",
   }
   ```

### Step 2: 署名鍵の切替と旧公開鍵の削除

1. 十分な移行期間（または次期リリース準備）後、GitHub Environment `release` の Secrets を新鍵（`RELEASE_ED25519_KEY_ID=2027-primary`, `RELEASE_ED25519_PRIVATE_KEY=<新秘密鍵>`）へ切り替えます。
   - 移行期に 1 リリースだけ手動で二重署名したい場合は、`tools/sign_release.py sign --append` で 2 行目の署名を追加できます。
2. 新鍵でのリリースが安定したことを確認した後、`PINNED_RELEASE_PUBLIC_KEYS` から旧公開鍵を削除します。

---

## 4. インシデント復旧手順（秘密鍵の漏洩・紛失）

### 4.1 秘密鍵の漏洩が疑われる場合

1. **即時遮断**: GitHub Environment `release` から漏洩した `RELEASE_ED25519_PRIVATE_KEY` / `RELEASE_ED25519_KEY_ID` を直ちに削除します。
2. **不正資産の点検**: GitHub Releases に身に覚えのないタグ・リリース・差し替え済みアセットがないか確認し、不正なものがあれば削除・告知します。
3. **新鍵の生成と差し替え**: ローカルで新鍵ペア（例: `2026-emergency-1`）を生成し、オフライン保管＋Environment Secrets へ登録します。
4. **旧公開鍵の即時失効**: `server/updater.py` の `PINNED_RELEASE_PUBLIC_KEYS` から **漏洩した旧公開鍵を削除し、新公開鍵のみ** にして緊急リリースを公開します。
5. **ユーザーへの手動復旧案内**: 旧公開鍵のみを持つ既存環境は仕様どおり自動更新を fail-closed（HTTP 422）で拒否するため、§5 の手順で最新 ZIP の手動上書き展開を案内します。

### 4.2 秘密鍵を紛失した場合

1. ローカルで新鍵ペアを生成し、オフライン保管＋Environment `release` Secrets へ登録します。
2. `server/updater.py` の `PINNED_RELEASE_PUBLIC_KEYS` を新公開鍵へ差し替えて新リリースを公開します。
3. 既存ユーザーは §5 の手動上書き展開で安全に新鍵版へ復帰できます。

---

## 5. 既存ユーザーの安全弁（署名検証失敗からの手動復旧）

署名検証に失敗した場合、自己アップデーターは **ZIP ダウンロード前に即時中止（HTTP 422）** し、現行インストール・`data/`・`state.json`・既存バックアップへ一切副作用を与えません。

万一、鍵の緊急差し替え等により既存環境からの自動更新が署名検証エラーで止まった場合でも、`data/` はインストールフォルダ外の OS 標準データ領域へ分離されています：

- **Windows**: `%APPDATA%\OBS_Widgets\data`
- **macOS**: `~/Library/Application Support/OBS_Widgets/data`
- **Linux**: `$XDG_DATA_HOME/OBS_Widgets/data`（既定 `~/.local/share/OBS_Widgets/data`）

そのため、**公式 GitHub Releases（`https://github.com/kuroyakov/OBS_Widgets/releases`）から最新版 ZIP を手動ダウンロードし、既存の展開フォルダへ上書き展開するだけ**で、設定・認証情報・ログを失わずに最新のピン留め公開鍵版へ復帰できます。

---

## 6. 手動署名検証（`endroll` 単独版・手動ダウンロード確認）

`obs-widgets` / `endroll` の Release から `SHA256SUMS.txt` と `SHA256SUMS.txt.sig` を取得し、リポジトリのピン留め公開鍵に対して検証できます：

```bash
python3 tools/sign_release.py verify \
  --input SHA256SUMS.txt \
  --signature SHA256SUMS.txt.sig
```

検証成功後、`sha256sum -c SHA256SUMS.txt`（Windows PowerShell は `Get-FileHash -Algorithm SHA256`）で ZIP のハッシュ一致を確認します。
