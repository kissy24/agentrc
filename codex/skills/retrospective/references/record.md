# 委譲実績の記録

利用者がSkillを導入した場合に、委譲を伴う依頼を終了する親が記録します。振り返り自体は対象外です。通常は [安全な起動手順](invocation.md)で `record` を実行します。記録先の新規作成と権限変更は利用者が行います。

1件の依頼を1個のJSONファイルとして保存します。同じ依頼の記録を再試行する場合は同じIDを使います。同じIDで保存済みの場合は元の記録が保持され、手動の `record` はエラーを返します。

| 引数 | 値 |
|---|---|
| `--id` | 依頼ごとに生成するランダムな32桁の小文字16進数 |
| `--kind` | `investigation`、`implementation`、`documentation`、`operations`、`other` |
| `--outcome` | `completed`、`incomplete` |
| `--agent` | 確認できた起動ごとに `役割,モデル,推論強度` を1回以上。役割は `analyst`、`validator`、`implementer`、`tester`、`reviewer`、`security-reviewer`、`other`。モデルは `gpt-6-luna`、`gpt-6.2-sol`、`gpt-6.3-astra`、`other`、`unknown`。推論強度は `low`、`medium`、`high`、`xhigh`、`other`、`unknown` |
| `--revisions` | 修正を戻して再検証した回数。0回と確認できた場合は `0` |
| `--escalation` | 主な上位移行理由。`none`、`complexity`、`failed-validation`、`unavailable-model`、`other`、`unknown` |
| `--verification` | 確認できた最終結果。`passed`、`failed`、`partial`、`not-run`、`unknown` |
| `--review` | 確認できた最終結果。`passed`、`findings`、`not-required`、`not-run`、`unknown` |

修正回数、上位移行理由、検証、レビューは省略できます。親を除く実際の起動結果を `--agent` に指定します。モデルや推論強度が不明なら `unknown`、既知で選択肢になければ `other` を使います。`not-run` は未実施を確認した場合、`not-required` は独立レビューが不要な場合に使います。依頼本文、ファイルパス、URL、PR番号、セッションID、ログ、認証情報は引数に含めないでください。

### Stopフックに渡す場合

[安全な起動手順](invocation.md)に従って、本人が作成した `~/.codex-retrospective/stop.enabled` を確認できた場合は、`record` の直接実行に代えて、親の最終回答の末尾に次の形式で1行だけ付けます。`retrospective:v1` に続けて `record` の引数と値をASCIIの空白で区切ります。引用符、コードフェンス、改行による折り返し、`record` サブコマンドは含めません。`--id` は依頼ごとに生成した値に置き換えます。

```text
retrospective:v1 --id 621aceca10de44b2aa8916ac983e3bd0 --kind implementation --outcome completed --agent implementer,gpt-6.2-sol,medium --revisions 0 --verification passed
```

Stopフックは親の自己申告として、この行の許可済み項目を読み取ります。別のStopフックが継続を要求した場合はターンが続くことがあります。フックが無効、未信頼、実行失敗などの場合は記録できません。

利用者が警告を確認した場合や記録が見つからない場合は、末尾の行を端末に貼り付けず、上の表に照らして同じIDと許可された値を確認し、[安全な起動手順](invocation.md)の `record` 引数を組み立て直してください。同名の既存ファイルに破損やリンクなどの問題がある場合は、フックがその項目を保持して定型警告を返します。利用者が該当項目を記録先の外の私有ディレクトリへ退避してから、同じIDで再試行してください。

### 直接記録に失敗した場合

導入済みで実行条件を確認できない場合や、記録先へ書き込めない場合は、記録できなかったことを報告します。利用者が安全な起動条件を確認して端末で再実行できるよう、確認済みの値と同じIDを使った `record` コマンドを示します。手動実行時は、その端末で実行した日付で記録されます。記録のための承認要求や実行場所の変更は行わず、依頼を終了します。
