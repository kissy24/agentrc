# Agentrc

Codex CLI向けの委譲プラグインです。6つの役割を使い、調査、要件検証、実装、テスト、独立レビューを進めます。

## プラグインの試験導入

`codex plugin` に対応したCodex CLIを使います。旧版を配備している場合は、先に[旧版の設定リンク](#旧版の設定リンク)を確認してください。

内容を確認したチェックアウトのルートで、ローカルマーケットプレイスとプラグインを登録します。

```sh
codex plugin marketplace add "$(pwd -P)"
codex plugin add agentrc@agentrc
codex plugin list --marketplace agentrc
```

新しいCodexセッションで `$` を入力し、Agentrcの `delegation` を選択します。試すときは「サブエージェントに、このリポジトリのREADMEから開発時の検証手順を読み取り専用で調べさせてください」と依頼します。サブエージェントが起動し、親が根拠のファイルと行を示せることを確認します。

試験導入の解除は次のコマンドで行います。[Codex CLIのプラグインコマンド](https://learn.chatgpt.com/docs/developer-commands#codex-plugin)

```sh
codex plugin remove agentrc@agentrc
codex plugin marketplace remove agentrc
```

## 従来の設定の配備

従来の設定の配備にはBashとPython 3.9以上が必要です。このリポジトリを配置したディレクトリで実行します。

```sh
./codex/setup.sh
```

配備先は `CODEX_HOME`（未設定または空の場合は `~/.codex`）です。
解除は `./codex/uninstall.sh` です。詳細は [Codex設定の利用手順](codex/README.md)を参照してください。

### 旧版の設定リンク

旧版の `./codex/setup.sh` が配備した `config.toml` と `AGENTS.md` は、チェックアウト内のファイルへのリンクです。プラグインを試す前に、使用する `CODEX_HOME` の `config.toml` が旧版の管理リンクになっていないことを確認してください。プラグインの登録はユーザーの設定を書き換えます。

旧設定ファイルがなくなる版へ更新したり、チェックアウトを移動したりする前に、旧版のチェックアウトで、配備時と同じ `CODEX_HOME` を指定して `./codex/uninstall.sh` を実行してください。必要な設定は更新前に控えてください。[旧版の解除・移行手順](codex/README.md#解除移行)

旧版のレトロスペクティブSkillを手動で導入した方は、[旧レトロスペクティブ機能の停止手順](codex/README.md#旧レトロスペクティブ機能の停止)を参照してください。

## 開発時の検証

Python 3.11以上を使用します。pre-commitは `uv tool install --exclude-newer '7 days' --no-build pre-commit` で導入できます。

```sh
bash -n codex/setup.sh
bash -n codex/uninstall.sh
python3 -I codex/test_links.py
python3 -I tests/test_plugin.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```

GitHub Actionsでは `ubuntu-latest` で検証します。macOSのCIは一時停止中です。
