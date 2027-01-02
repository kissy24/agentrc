<p align="center">
  <img src="assets/agentrc.svg" width="88" alt="担当へ分岐する端末アイコン">
</p>

<h1 align="center">Agentrc</h1>

<p align="center">Codex CLIで作業の委譲と文書の整理を支援します。</p>

## 導入

```sh
codex plugin marketplace add kissy24/agentrc
codex plugin add agentrc@agentrc
```

## 使い方

新しい `$agentrc:orchestrate` は試験利用に限ります。呼び出すと、同じCodexセッションで解除を指示するまで、依頼ごとに実行方法と担当を選びます。中規模以上の開発は計画を承認してから編集し、すべての成果物を独立レビューします。高リスクの実機操作は実行前に通常レビューとセキュリティレビューを行います。

```text
$agentrc:orchestrate このリポジトリの導入手順を読み取り専用で調べ、つまずきやすい箇所を教えてください。
```

従来の `$agentrc:swarm` も使えます。並列実行の希望を `orchestrate` に渡し、同じ承認・検証・レビュー手順に従います。

```text
$agentrc:swarm このリポジトリの導入手順と解除手順を読み取り専用で調べてください。
```

両入口とも導入済みの同じ版の同梱ファイルを使います。参照先の欠落や導入版の外を指すリンクがある場合、該当する作業を停止します。予算判定器には Python 3.7以上、外部設定には Python 3.11以上が必要です。[モデル選択と設定](plugins/agentrc/config/model-selection.md#設定の解決)

親は、設計案の比較、性能測定、移行と復旧、実装、テスト、レビューのうち、依頼に必要な手順を同梱文書から選び、担当と共有します。[共通の技術手法](plugins/agentrc/skills/swarm/methods.md)

親は初回実行・追加依頼・再委譲の前に、必須検証と独立レビューを確保できる候補の負担を比較します。[費用対効果の見積もり](plugins/agentrc/skills/estimate/SKILL.md)

各担当の権限は作業の割当に合わせて固定します。担当の環境で制約を強制できない場合は起動を止め、親が制限下で許可済みのコマンドを代理実行します。同梱のランナーは macOS・Ubuntu、Python 3.11以上、Codex CLI 0.180.0 に対応します。[役割別の実行制約](plugins/agentrc/harness/operations.md#役割別の実行制約)

作業を分割するときは、親がレビュー枠を含む共通予算を管理します。実装担当の再委譲と親による代理起動にも、親を除く同時3枠・深さ2の上限が適用されます。環境や設定の上限が低ければそちらを優先します。[委譲の予算と再開手順](plugins/agentrc/harness/budget.md)

親は必須検査と独立レビューの結果を対象版に結び付けます。再開時は記録を照合し、残った条件だけを確認します。証拠の判定器には Python 3.11以上が必要です。リンクされたGitワークツリーでは、管理用と共有用のディレクトリを親が照合して指定します。[検証の記録と再開](plugins/agentrc/harness/evidence.md)

通常の最終回答は成果、検証結果、例外、未確認事項を伝えます。委譲実績やトークン消費の詳細は、必要なときに明示的に依頼してください。[明示要求時の計測詳細](plugins/agentrc/skills/orchestrate/SKILL.md#明示要求時の計測詳細)

重大な問題の発生時と作業終了時に、親は再発防止の候補を分類します。Issueの検索と登録には宛先と操作ごとの許可が必要です。単独で確認するときは `$agentrc:retrospective` を明示的に呼び出します。[改善候補の確認手順](plugins/agentrc/skills/retrospective/SKILL.md)

文書の作成・更新・整理・レビューや、実装に合わせた文書更新の判断には docslim を使います。`orchestrate` が有効な間は自動で適用します。文書だけを扱う場合は単独でも呼び出せます。

```text
$agentrc:docslim 今回の変更で追加した文書を見直し、
コードから再現できる説明と、残すべき情報を編集せずに教えてください。
```

```text
$agentrc:docslim リポジトリの文書全体を編集せずにレビューしてください。
廃止できる文書やディレクトリも検討し、推奨する構成と変更の制約・影響を教えてください。
```

## リリース

配布するPRで [plugin.json](plugins/agentrc/.codex-plugin/plugin.json) の `version` を新しい `X.Y.Z` に更新します。`main` にマージすると、UbuntuとmacOSの検証に合格したコミットに `vX.Y.Z` タグを付け、リリースノート付きのGitHub Releaseを正式公開します。版が変わらない場合は公開をスキップします。

公開に失敗した場合や検証中に `main` が進んだ場合は、現在の `main` の内容・版・既存タグとRelease（下書き含む）を確認し、[リリースワークフロー](https://github.com/kissy24/agentrc/actions/workflows/release.yml) を `main` で手動実行します。作成済みのタグは、同じコミットを直接指し、同版のReleaseがない場合だけ再利用できます。別のコミットを指す場合はタグを動かさず、新しい版でPRを作成します。
