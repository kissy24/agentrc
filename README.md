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

新しいCodexセッションで `$agentrc:swarm` を呼び出すと、無効化を指示するまで委譲が続きます。判断待ちの変更は止め、高リスクの実機操作は実行前に通常レビューとセキュリティレビューを行います。

機能追加や移行など中規模以上の開発では、成果物・使い方・完了条件・検証方法を含む実装計画を提示します。承認後に編集を開始し、合意内容が変わる場合は影響を示して再確認します。

毎回の最終回答に委譲実績と親・各担当のトークン内訳を表示します。モデルと推論強度は指定値、記録値、実効値を区別します。環境の情報が不足する場合は、Python 3.11以上で対象スレッドのローカル記録を読み取り専用で集計します。取得できない項目には理由を添えます。

文書を作成・更新・整理・レビューするときや、実装に合わせて文書を更新すべきか判断するときは、docslim が優先候補になります。swarm が有効な間は、これらの作業に docslim を指定なしで適用します。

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

## リリース

配布するPRで [plugin.json](plugins/agentrc/.codex-plugin/plugin.json) の `version` を新しい `X.Y.Z` に更新します。`main` にマージすると、UbuntuとmacOSの検証に合格したコミットに `vX.Y.Z` タグを付け、リリースノート付きのGitHub Releaseを正式公開します。版が変わらない場合は公開をスキップします。

公開に失敗した場合や検証中に `main` が進んだ場合は、現在の `main` の内容・版・既存タグとRelease（下書き含む）を確認し、[リリースワークフロー](https://github.com/kissy24/agentrc/actions/workflows/release.yml) を `main` で手動実行します。作成済みのタグは、同じコミットを直接指し、同版のReleaseがない場合だけ再利用できます。別のコミットを指す場合はタグを動かさず、新しい版でPRを作成します。
