# Agentrc

Agentrcは、Codex CLIでサブエージェントへの委譲を手動で起動するプラグインです。

旧版の `./codex/setup.sh` を使った場合は、チェックアウトの更新・移動やプラグイン登録の前に[旧版の管理リンクを解除](https://github.com/kissy24/agentrc/blob/16feaf39d63c4f49af8661df709e718592b22974dbef7eb62cc79650e6f04617/README.md#旧版からの移行)してください。

## 導入

```sh
codex plugin marketplace add kissy24/agentrc
codex plugin add agentrc@agentrc
```

## 使い方

新しいCodexセッションで、依頼文に `$agentrc:swarm` を指定します。

## 開発時の検証

Python 3.11以上が必要です。

```sh
python3 -I tests/test_plugin.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```
