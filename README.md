# agentrc

Codex CLIで使う共通作業ルールと、6つの専門担当の定義を管理します。利用にはBashとPython 3.9以上が必要です。

## 利用方法

このリポジトリを配置したディレクトリで実行します。

```sh
./codex/setup.sh
```

配備先は `CODEX_HOME`（未設定または空の場合は `~/.codex`）です。既存の個人設定は保持します。6つの専門担当の定義は通常ファイルとして配備するため、このリポジトリを更新したら `./codex/setup.sh` を再実行し、新しいCodexセッションを開始してください。解除は `./codex/uninstall.sh` です。詳細は [Codex設定の利用手順](codex/README.md)を参照してください。

利用者がレトロスペクティブSkillを手動導入すると、委譲した依頼の実績を端末に記録し、`$retrospective` で週次振り返りを作れます。依頼の自動記録とモデル試行のトークン計測は、CodexのHookで個別に有効化できます。[委譲の実績記録と週次振り返り](codex/README.md#委譲の実績記録と週次振り返り)

### dotfilesから移行する

1. 旧dotfilesリポジトリのルートで `./codex/uninstall.sh` を実行します。解除は配備時と同じパスから実行してください。更新済みで `codex/` がない場合は、元のdotfilesディレクトリで、作業ツリーに変更がないことを確認してから `git switch --detach 08b540c` で一時的に戻り、解除後に `git switch -` で元のブランチに戻ります。
2. このリポジトリのルートで `./codex/setup.sh` を実行します。旧配備で `CODEX_HOME` を指定していた場合は、解除と配備の両方で同じ値を使います。
3. 新しいCodexセッションで `/status` と `/subagents` を確認します。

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

## 出典とライセンス

`codex/` は [kissy24/dotfiles の 08b540c](https://github.com/kissy24/dotfiles/tree/08b540c/codex) から移管しました。元の著作権表示を含むライセンスは [LICENSE](LICENSE) を参照してください。
