# Agentrc

Codex CLIで使う共通作業ルールと、6つの専門担当の定義を管理します。利用にはBashとPython 3.9以上が必要です。

## Install

このリポジトリを配置したディレクトリで実行します。

```sh
./codex/setup.sh
```

配備先は `CODEX_HOME`（未設定または空の場合は `~/.codex`）です。
解除は `./codex/uninstall.sh` です。詳細は [Codex設定の利用手順](codex/README.md)を参照してください。

利用者がレトロスペクティブSkillを手動導入すると、委譲した依頼の実績を端末に記録し、`$retrospective` で週次振り返りを作れます。依頼の自動記録とモデル試行のトークン計測は、CodexのHookで個別に有効化できます。[委譲の実績記録と週次振り返り](codex/README.md#委譲の実績記録と週次振り返り)

## 開発時の検証

Python 3.11以上を使用します。pre-commitは `uv tool install --exclude-newer '7 days' --no-build pre-commit` で導入できます。

```sh
bash -n codex/setup.sh
bash -n codex/uninstall.sh
python3 -I codex/test_links.py
python3 -I codex/test_retrospective.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```

GitHub Actionsでは `ubuntu-latest` で検証します。macOSのCIは一時停止中です。

