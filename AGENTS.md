# このリポジトリの作業ルール

- `plugins/agentrc/skills/swarm/SKILL.md` と同梱文書は、利用者の委譲手順を定めます。利用手順や配布の仕様を変更した場合は、READMEを更新します。
- プラグインの配布はmacOSとUbuntuを対象とし、利用者の既存設定を保護します。導入・解除は、一時ディレクトリを使う `tests/test_plugin.py` で確認します。
- 変更後は以下の検証を実行し、結果と未実施項目を報告します。GitHub Actionsとpre-commitの固定SHA、Betterleaksの検査を維持します。
- 依頼対象の変更だけをステージし、Conventional Commits形式でコミットします。`main` への直接コミットやPushを避け、作業ブランチでPRを作成します。マージは明示的な依頼がある場合に限ります。
- 配布する変更は、同じPRで `plugins/agentrc/.codex-plugin/plugin.json` の `version` を更新し、PR本文に公開予定の版を明記します。機能追加はマイナー、修正はパッチを上げ、互換性を損なう場合は版と移行方法を確認します。配布を伴わない文書・CIのみの変更では版を据え置きます。

## 開発時の検証

Python 3.11以上が必要です。リリースのテストにはBashとjqも使います。

```sh
python3 -I tests/test_plugin.py
python3 -I tests/test_release.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```
