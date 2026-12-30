# このリポジトリの作業ルール

- `plugins/agentrc/skills/swarm/SKILL.md` と同梱文書は、利用者の委譲手順を定めます。利用手順や配布の仕様を変更した場合は、READMEを更新します。
- プラグインの配布はmacOSとUbuntuを対象とし、利用者の既存設定を保護します。導入・解除は、一時ディレクトリを使う `tests/test_plugin.py` で確認します。
- 変更後は以下の検証を実行し、結果と未実施項目を報告します。GitHub Actionsとpre-commitの固定SHA、Betterleaksの検査を維持します。
- 依頼対象の変更だけをステージし、Conventional Commits形式でコミットします。`main` への直接コミットやPushを避け、作業ブランチでPRを作成します。マージは明示的な依頼がある場合に限ります。

## リリースのバージョン

配布する変更は、同じPRで `plugins/agentrc/.codex-plugin/plugin.json` の `version` を更新し、PR本文に公開予定の版と選定理由を明記します。`main` の版を基準に、利用者から見た変更内容で `メジャー.マイナー.リビジョン` を決めます。

- **メジャー**はユーザーが明示的に指示した場合だけ上げ、マイナーとリビジョンを0に戻します。`0.x.y` から `1.0.0` への移行も同様です。互換性を損なう変更は、影響と移行方法を示して版の指示を待ちます。
- **マイナー**は、既存の使い方を維持したまま、Skill・機能・対応環境を追加したり、利用手順や出力を拡張したりする場合に上げます。リビジョンは0に戻します（例 `0.7.3 → 0.8.0`）。
- **リビジョン（パッチ）**は、機能や利用手順を増やさず、不具合・配布物の誤記を修正したり、既存仕様の範囲で精度・性能・安全性を改善したりする場合に上げます（例 `0.7.3 → 0.7.4`）。

互換性を保つ機能追加と修正が混在する場合はマイナーを1回だけ上げます。配布物が変わらないREADME・開発規約・テスト・CIだけの変更は版を据え置きます。

## 開発時の検証

Python 3.11以上が必要です。リリースのテストにはBashとjqも使います。

```sh
python3 -I tests/test_plugin.py
python3 -I tests/test_release.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```
