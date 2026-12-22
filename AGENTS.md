# このリポジトリの作業ルール

- `codex/AGENTS.md` は利用者に配備する共通作業ルールです。利用手順や配備の仕様を変更した場合は、関連するREADMEを更新します。
- 設定配備を変更する場合は、macOSとUbuntuを対象とし、利用者の既存設定を保護します。通常の配備先で検証せず、一時ディレクトリを使う `codex/test_links.py` で確認します。
- 変更後は[開発時の検証](README.md#開発時の検証)を実行し、結果と未実施項目を報告します。GitHub Actionsとpre-commitの固定SHA、Betterleaksの検査を維持します。
- 依頼対象の変更だけをステージし、Conventional Commits形式でコミットします。`main` への直接コミットやPushを避け、作業ブランチでPRを作成します。マージは明示的な依頼がある場合に限ります。
