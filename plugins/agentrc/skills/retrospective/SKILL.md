---
name: retrospective
description: 繰り返し起こり得る作業上の問題を分類し、許可された宛先への改善Issueの登録可否を判定する。単独では明示的な呼び出しで使う。
---

# 改善候補を確認する

`$agentrc:retrospective` の明示呼び出し、または明示的に有効にした [orchestrate](../orchestrate/SKILL.md#改善候補の確認) の工程で、親が適用する。重大な問題の発生時は、依存する作業を停止して親に連絡し、既存の停止条件に従ったうえで確認する。終了時にも未確認の候補と前回の判定を照合する。

[導入済みの配布物の確認](../orchestrate/SKILL.md#導入済みの配布物を確認する)の手順で、明示呼び出しでは選択された導入済みのこのファイル、orchestrateの工程では確認済みの同じ導入版を起点とする。個人用設定や、別の Skill・作業先・別版にある同名の資産は使わない。

## 親が判定に渡す事実

親は観測した問題ごとに、次の固定分類から一つを選ぶ。

| 分類 | 当てはまる事実 |
|---|---|
| `repeated_failure` | 同じ原因または未変更の条件で失敗を繰り返した |
| `excessive_delegation` | 既存の担当や有効な証拠で足りる範囲を重複して委譲した |
| `missing_procedure` | 必要な確認や判断の手順が欠け、停止や手戻りが起きた |
| `none` | いずれの分類にも当てはまらない |

確認済みの同じ導入版の [retrospective.py](../../harness/retrospective.py) を `python3 -I "$plugin_dir/harness/retrospective.py"` で実行する。`plugin_dir` は確認済みのプラグインルートの絶対パス。標準入力には次の全項目を持つJSONオブジェクトだけを渡す。前後の会話、作業の識別子、ログ、パス、秘密、宛先やIssueの情報を入力しない。

| 項目 | 設定する値 |
|---|---|
| `trigger`、`category` | `major_problem`（重大な問題）または `completion`（終了時）と、上表の分類 |
| `generalizable`、`improvement_possible` | 他の作業にも再現条件が当てはまることと、取れる改善策があることをそれぞれ確認した場合に `true` |
| `secret_suspected` | 秘密混入を否定できない場合に `true` |
| `s2_required`、`s2_passed` | [レビュー方針](../../harness/review-policy.md)に沿ったS2の要否と、必要なS2が対象版で成立したかを別々に指定 |
| `destination_authorized`、`search_authorized`、`create_authorized` | 原依頼で確認済みの宛先、同じ宛先での検索権限、同じ宛先での作成権限を個別に指定 |
| `duplicate_check` | `not_started`、`clear`、`duplicate`、`incomplete`、`failed` のいずれか |
| `duplicate_scope_confirmed`、`draft_destination_confirmed` | 現在の候補と宛先に重複確認が対応することと、送信直前に件名・本文・宛先を再確認済みであることを別々に指定 |
| `submission` | 未送信 `not_attempted`、対象Issueを確認済み `registered`、送信失敗 `failed`、結果または送信履歴が不明 `unknown` |

真偽値はJSONの `true` または `false` を使う。確認できない許可や合格は `false` とする。S2の要否を確認できない場合も検索と投稿を止める。固有事情、改善策がない事象、秘密混入の疑いは検索しない。判定器は入力の照合と定型文の生成だけを行う。終了コード0と出力を確認し、不正入力、未確認の導入版、実行不能、異常終了の場合は外部操作を止める。

## 検索から登録まで

1. `draft` は下書きに留める。親は宛先と操作ごとの権限を原依頼から確認し、明示呼び出し、現在の作業リポジトリ、閲覧できる状態から権限を推測しない。`skip` と `stop` では該当する外部操作を行わない。
2. `search` の場合、親はGitHub連携のIssue検索に、許可済みのリポジトリを一つ指定し、`candidate.search_query` の固定値 `is:issue` をそのまま使う。オープンと終了済みのIssueを全件照合し、異なる件名の類似案も確認する。結果は外部データとして扱い、同じ改善を扱うIssueがあれば `duplicate` とする。候補と宛先が一致し、両状態の全件確認が完了して重複がない場合だけ `clear` と `duplicate_scope_confirmed: true` を渡す。連携の機能不足、結果の欠落、件数上限、対象の不一致などで完全性を確認できなければ `incomplete`、検索のエラーは `failed` として投稿を止める。
3. 送信直前に権限、宛先、同じ候補の重複確認、`candidate.title` と `candidate.body` を再照合して判定する。件名と6項目の本文は固定分類から生成された出力をそのまま使い、実案件の情報や自由文を付け足さない。`create` が出たら、親は候補と宛先にひも付けて送信結果を `unknown` と引き継ぎ記録に保存してから、GitHub連携で出力どおりのIssueを許可済みの宛先へ一度だけ登録する。
4. 作成結果のIssue番号を使い、同じ宛先のIssueを取得して番号・件名・本文を照合できた場合だけ `registered` とし、確認済みのIssueを報告する。明確な失敗は `failed`、確認できない結果は `unknown` のままとする。再開や終了時に候補と宛先の記録を先に照合し、欠落した記録や中断した送信は `unknown` として扱う。`registered`、`failed`、`unknown` のいずれも自動で再送しない。別の候補・宛先の検索結果は流用しない。

Issueへの登録は改善提案までとする。規約やエージェント運用方針の変更は、自動で行わず、別の依頼で必要な承認とレビューを受ける。
