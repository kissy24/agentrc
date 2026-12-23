# Agentrc

Agentrcは、Codex CLIでサブエージェントへの委譲を手動で起動するプラグインです。6つの役割を使って、調査、要件検証、実装、テスト、独立レビューを進めます。

旧版の `./codex/setup.sh` で配備した設定を使っている場合は、更新、チェックアウトの移動、プラグインの登録より先に、旧版の管理リンクを解除してください。[旧版からの移行](#旧版からの移行)

## 導入

導入はCodex CLI 0.179.0で確認しています。次のどちらか一方でマーケットプレイスを登録し、プラグインを追加します。

GitHubから導入する場合

```sh
codex plugin marketplace add kissy24/agentrc
codex plugin add agentrc@agentrc
codex plugin list --marketplace agentrc
```

ローカルで導入する場合は、内容を確認したチェックアウトのルートで実行します。

```sh
codex plugin marketplace add "$(pwd -P)"
codex plugin add agentrc@agentrc
codex plugin list --marketplace agentrc
```

導入後は新しいCodexセッションを開きます。

## 使い方

通常の依頼ではAgentrcは起動しません。Agentrcで委譲するには、依頼文で `$agentrc:swarm` を指定します。Codex CLIで `$` を入力し、Agentrcの `swarm` を選べます。

> `$agentrc:swarm` このリポジトリのREADMEにある開発時の検証手順を、サブエージェントに読み取り専用で調べさせてください。結果には根拠のファイルと行を含めてください。

Skillは汎用サブエージェントに6つの役割（`analyst`、`validator`、`implementer`、`tester`、`reviewer`、`security-reviewer`）の担当範囲と作業規約を渡します。親は要件と結果を統合します。実行担当（T1〜T5）、通常レビュー（R1〜R4）、セキュリティレビュー（S1・S2）のモデル選択を案内します。本Skillの同時起動上限は3で、実行環境の上限がより低ければその値を使います。サブエージェントの権限と隔離は実行環境の設定に従います。

## 更新・解除

0.3.0から、委譲を依頼する際の指定は `$agentrc:swarm` です。以前の手順に従って `AGENTS.md` に `$agentrc:delegation` を常時使う指示を追加した場合は、更新時に該当する指示を削除してください。

GitHub版は、マーケットプレイスをアップグレードしてからプラグインを解除・再追加します。

```sh
codex plugin marketplace upgrade agentrc
codex plugin remove agentrc@agentrc
codex plugin add agentrc@agentrc
```

ローカル版はチェックアウトを更新し、同じローカルパスのマーケットプレイスから解除・再追加します。

```sh
codex plugin remove agentrc@agentrc
codex plugin add agentrc@agentrc
```

更新後は新しいCodexセッションを開きます。

利用を終えるときはプラグインを解除し、不要ならマーケットプレイスも削除します。

```sh
codex plugin remove agentrc@agentrc
codex plugin marketplace remove agentrc
```

## 旧版からの移行

### 更新・移動・プラグイン登録の前に

旧版の `./codex/setup.sh` が配備した `config.toml` と `AGENTS.md` は、チェックアウト内のファイルへのシンボリックリンクです。リンク先を更新、削除、移動すると、既存設定が変わったりリンク切れになったりします。プラグイン登録もCodexの設定を更新するため、旧版の配備を先に解除してください。

配備した当時と同じチェックアウトの場所・経路から、同じ `CODEX_HOME`（未設定または空だった場合は `~/.codex`）を使って実行します。

```sh
cd /path/to/old/agentrc
./codex/uninstall.sh
```

旧版の解除スクリプトは、その設定元を指す管理リンクと、同じ設定元から配備した未編集の役割定義のコピーを解除します。個人設定、管理外ファイル、編集した役割定義、認証情報、履歴、バックアップは保持します。旧 `./codex/setup.sh --force` で退避した設定を復元する場合は、隣の `<ファイル名>.backup-*/original` の内容と復元先を確認します。復元先に別の設定がある場合はそれを先に退避し、必要な設定を元の場所に戻してください。

すでに更新や移動をした場合は、現行チェックアウトの作業を保全し、配備した当時の版の `codex/` を元のチェックアウトの場所に復元します。シンボリックリンクを経由して配備した場合は、その経路も復元します。旧版の解除は設定元のパスを照合するため、別の場所に用意したチェックアウトから直接実行しても元の配備は解除できません。元の場所と経路を復元できたら、配備時と同じ `CODEX_HOME` で旧 `./codex/uninstall.sh` を実行します。

旧版へ戻す場合は、プラグインを解除し、不要になったマーケットプレイスを削除してから、使う旧版のチェックアウトで旧 `./codex/setup.sh` を実行します。プラグイン解除後に残った `config.toml` や復元済みの個人設定が競合する場合、旧スクリプトはその設定を保持します。必要な項目を既存の個人設定に統合するか、競合する設定を本人だけがアクセスできる場所に退避して旧 `./codex/setup.sh` を再実行してください。新しいCodexセッションで `/status` と `/subagents` を開き、必要な設定と役割が反映されたことを確認します。[旧版の配備・解除手順](https://github.com/kissy24/agentrc/blob/0fc13bd/codex/README.md)

### 手動で導入した旧レトロスペクティブ機能の停止

1. 週次振り返り用のCodexローカルオートメーションを無効化します。ユーザーのcrontabを使っていた場合は、旧CLIや集計スクリプトを呼ぶ行を取り除きます。
2. `$CODEX_HOME/hooks.json`（未設定または空なら `~/.codex/hooks.json`）を本人だけがアクセスできる場所にバックアップします。`/hooks` で旧 `retrospective.py` を呼ぶ `Stop` と `PostModelRequest` を確認し、該当する設定だけを無効化するか `hooks.json` から取り除きます。同じイベントのほかのフックは保持します。
3. フックと定期実行を停止し、旧ルールを読み込んだセッションを終了します。`~/.codex-retrospective/stop.enabled` があればそのマーカーだけを退避し、`~/.codex/skills/retrospective` をSkillの検索対象外にある私有ディレクトリへ移します。旧ルールを手動でコピーしていた場合は、旧機能の記録指示も取り除きます。
4. 新しいCodexセッションで `/hooks` を開き、対象の旧フックが有効になっていないことを確認します。

`~/.codex-retrospective` 内の記録JSONや保存済みの週報ログは保持し、必要に応じて本人だけがアクセスできる場所にバックアップしてください。

## 開発時の検証

Python 3.11以上を使います。pre-commitが未導入なら次で導入できます。

```sh
uv tool install --exclude-newer '7 days' --no-build pre-commit
```

```sh
python3 -I tests/test_plugin.py
git diff --check
pre-commit run --all-files
pre-commit run betterleaks-working-tree --hook-stage manual --all-files
```

`tests/test_plugin.py` はCodex CLIがPATHにない環境ではCLI連携テストをスキップします。GitHub Actionsとpre-commitの固定SHA、Betterleaksの検査を維持してください。
