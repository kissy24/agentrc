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

新しいCodexセッションで、目的に合わせて依頼します。

```text
$agentrc:swarm このリポジトリを読み取り専用で調べてください。
Agentrcに任せられる作業を、依頼文の例と一緒に教えてください。
```

```text
$agentrc:docslim 今回の変更で追加した文書を見直し、
コードから再現できる説明と、残すべき情報を編集せずに教えてください。
```

```text
$agentrc:docslim リポジトリの文書全体を編集せずにレビューしてください。
廃止できる文書やディレクトリも検討し、推奨する構成と変更の制約・影響を教えてください。
```
