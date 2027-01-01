---
name: swarm
description: 明示的に呼び出した依頼の並列実行の希望を orchestrate に渡す互換入口。
---

# orchestrate の互換入口

ユーザーが `$agentrc:swarm` を明示的に呼び出したときは、Codex が選んだ導入済み `skills/swarm/SKILL.md` の絶対パスを起点とし、その `skills/` の親をプラグインルートとする。ルートの実体と [plugin.json](../../.codex-plugin/plugin.json) の名前・版を確認し、同じ導入版の [orchestrate](../orchestrate/SKILL.md) を解決する。マニフェストと参照先、途中のディレクトリはリンク先の実体まで確認し、同じルートに収まることを確かめる。起点や版を確認できない、参照先が欠落している、またはリンク先がルートを出る場合は、該当作業を停止して報告する。

確認したルート・版と orchestrate の絶対パス、ユーザーの明示起動、当該依頼の並列実行の希望を orchestrate の手順に渡す。以降は orchestrate の承認、実行方法の選択、検証と独立レビュー、セッション内の継続と解除の条件に従う。
