# 受容済み Low 既知リスト

公開リポジトリ `kuroyakov/OBS_Widgets` で、監査裁定により「次回接触時対応」として受け入れた Low 残件の一覧（正本）。

## 適用範囲と運用ルール

- **公開リポジトリ限定**: 本ファイルは公開リポジトリ内のファイル・Issue・PR を対象とする残件のみを扱う。非公開リポジトリ固有のパス・内部仕様・機密情報は記載しない。
- **参照経路**: 監査前提シート、ブリーフィング（[brief チェックリスト](BRIEF_CHECKLIST.md)）、主レビューから本ファイルを参照する。
  - ブリーフィング時は、変更対象ファイルに該当する行がないか確認し、該当があれば同梱解消または継続受容の扱いを brief に記載する。
  - 主レビュー時は、既知残件の再発・重複指摘を防ぎつつ、接触ファイルで解消された行の削除漏れがないか確認する。
- **解消時の削除（陳腐化・肥大化防止）**: 次回接触時に該当項目を解消したら、**同一 PR 内で本表から該当行を削除する**。
- **新規登録**: 監査裁定で新たに Low 残件を受け入れた場合は、裁定コメント参照を付けて 1 行追記する。

## 既知残件一覧（初期登録 11 件）

テーマ番号（T1〜T10）は [ピットフォール集](REVIEW_PITFALLS.md) に対応する。

| ID（元 Issue / PR） | 対象ファイル | テーマ | 概要 | 次回接触時の対応方針 | 裁定参照 |
| --- | --- | --- | --- | --- | --- |
| AL-01（#213 / PR #216） | `tools/test_ci_coverage_check.py` | T7 | `tools/ci_coverage_check.py` の `-u` 読み飛ばし経路を直接検証する単体テスト未追加 | 次回 `ci_coverage_check.py` に触れる案件で単体テスト追加を検討 | [PR #216 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/216#issuecomment-7952347949) |
| AL-02（#213 / PR #216） | `tools/ci_coverage_check.py` | T3 | 直接実行分岐での `python -u <test_file>` 記法取りこぼし | 次回 `tools/ci_coverage_check.py` に触れる案件で対応を検討 | [PR #216 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/216#issuecomment-7952347949) |
| AL-03（#214 / PR #217） | `docs/REVIEW_PITFALLS.md` | T8 | T8 定義が文書中心のままで `docs/BRIEF_CHECKLIST.md` のコード残存確認（旧テスト名・未使用トップレベル変数）と境界がずれる | 次回 `docs/REVIEW_PITFALLS.md` 接触時に T8 適用範囲を揃える | [PR #217 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/217#issuecomment-7952846586) |
| AL-04（#214 / PR #217） | `docs/BRIEF_CHECKLIST.md` | T8 | 提出前チェック「トークン・中断の定型記録」に具体的記載フォーマット例および軽量ルート時の書き方がない | 次回 `docs/BRIEF_CHECKLIST.md` 接触時にフォーマット例追記を検討 | [PR #217 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/217#issuecomment-7952846586) |
| AL-05（#218 / PR #219） | `Admin/js/admin.js` | T3 | BGM フェード時間入力（`<input type="number">`）で `validity.badInput` 未チェックにより不正文字列（例: `12e`）が空欄（1200ms 復帰）に誤認され得る | 次回 `Admin/js/admin.js` 接触時に `validity.badInput` ガードを追加 | [PR #219 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/219#issuecomment-7956676954) |
| AL-06（#221 / PR #221） | `server/stream_prep.py`, `server/handler.py` | T6 | HTTP 401 応答本文に `"scope"` を含まない場合の `missing_optional_scopes` フォールバック判定が `validate_fn` 未指定時に `auth_expired` 誤分類され得る | 次回 `server/stream_prep.py` 接触時に `validate_fn or validate_twitch_token` へ揃える | [PR #221 Round 1 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/221#issuecomment-7998274213) |
| AL-07（#221 / PR #221） | `Admin/js/admin.js` | T2 | 選択中固定コメントストック削除時に未保存の編集中入力がサーバー保存値で上書きされ得る | 次回 `Admin/js/admin.js` 接触時に対応 | [PR #221 Round 1 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/221#issuecomment-7998274213) |
| AL-08（#221 / PR #221） | `Admin/js/admin.js` | T1 | 自動保存（`pinned_comment`）とストック CRUD（`pinned_comment_presets`）が同一 `sp.pinSaveEpoch` 共有のため、競合時にストック操作側の応答・エラーが破棄され得る | 次回 `Admin/js/admin.js` 接触時に epoch 分離を検討 | [PR #221 Round 2 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/221#issuecomment-7999956003) |
| AL-09（#221 / PR #221） | `Admin/js/admin.js` | T2 | デバウンス待機中（「保存待ち...」表示中）に選択中ストックを削除すると表示が残る | 次回 `Admin/js/admin.js` 接触時に対応 | [PR #221 Round 2 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/221#issuecomment-7999956003) |
| AL-10（#224 / PR #228） | `server/README.md` | T8 | 既存文言 `twitch_config.json` に `data/` 接頭辞が欠落 | 次回 `server/README.md` 接触時についで修正 | [PR #228 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/228#issuecomment-8040078023) |
| AL-11（#225 / PR #229） | `server/handler.py` | T7 | `oauth_state` 単独認可経路におけるチャンネル不一致分岐の回帰テスト未追加 | 次回 `server/handler.py` 接触時に回帰テスト追加を検討 | [PR #229 裁定](https://github.com/kuroyakov/OBS_Widgets/pull/229#issuecomment-8050505494) |

## 初期登録の補足・未検証事項

- Issue #230 初期登録時の調査対象は #213 / #214 / #218 / #221 / #224 / #225 のほか、#222（PR #226）・#191 Phase 1（PR #220）・#223（PR #227）。#222 / #191 Phase 1 の Low 各 1 件は同一 PR 内修正ラウンドで解消済み、#223 は Low 0 件のため本表へは未登録。
- 未検証: 直近マージ済み Issue #231（PR #233 / #234）における受容済み Low の有無（初期登録対象外のため未調査。確認方法: PR #233 / #234 の監査裁定コメントを確認し、受容済み Low があれば追記する）。
