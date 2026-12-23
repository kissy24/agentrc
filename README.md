<p align="center">
  <img src="assets/agentrc.svg" width="88" alt="担当へ分岐する端末アイコン">
</p>

<h1 align="center">Agentrc</h1>

<p align="center">Codex CLIで作業をサブエージェントに委譲するプラグインです。</p>

## 導入

```sh
codex plugin marketplace add kissy24/agentrc
codex plugin add agentrc@agentrc
```

## 使い方

新しいCodexセッションで、依頼文に `$agentrc:swarm` を指定します。

```text
$agentrc:swarm このリポジトリを読み取り専用で調べてください。
Agentrcに任せられる作業を、依頼文の例と一緒に教えてください。
```

## リリース（メンテナー向け）

1. `plugins/agentrc/.codex-plugin/plugin.json` の `version` を `X.Y.Z` 形式で更新するPRを作り、`main` にマージします。
2. GitHub Actions の **Prepare Release Draft** を `main` で実行します。検証が通ると、実行時のコミットを対象とする `vX.Y.Z` の下書きが作成されます。
3. 公開直前に、同名のGitタグがまだ存在しないこと、下書きの対象SHAがワークフローで検証したSHAと一致すること、リリースノートの内容を確認します。対象SHAは `gh release view vX.Y.Z --repo kissy24/agentrc --json targetCommitish` で確認できます。確認後、GitHub Releasesから下書きを公開します。
