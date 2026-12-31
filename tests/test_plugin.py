"""プラグインの配布物と、隔離先でのCodex CLIによる導入を検証する。"""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
MARKETPLACE = Path(".agents/plugins/marketplace.json")
PLUGIN = Path("plugins/agentrc")
MANIFEST = Path(".codex-plugin/plugin.json")
SKILL = Path("skills/swarm/SKILL.md")
DOCSLIM = Path("skills/docslim/SKILL.md")
SKILL_POLICY = SKILL.parent / "agents/openai.yaml"
ROLE_CHECKS = {
    "analyst": ("原因", "判断材料", "未確認"),
    "validator": ("原依頼", "受け入れ条件", "未確認"),
    "implementer": ("割り当て", "テスト担当", "検証結果"),
    "tester": ("独立", "割り当て", "条件ID"),
    "reviewer": ("独立", "回帰|既存機能", "重大|重要度"),
    "security-reviewer": ("信頼境界", "復旧", "残存リスク"),
}
MODEL_SELECTION = Path("config/model-selection.md")
OPERATIONS = Path("harness/operations.md")
REVIEW_POLICY = Path("harness/review-policy.md")
METHODS = SKILL.parent / "methods.md"
ROLE_FILES = {name: Path("roles") / f"{name}.md" for name in ROLE_CHECKS}
REFERENCE_FILES = (MODEL_SELECTION, OPERATIONS, REVIEW_POLICY, METHODS)
SKILL_DOCUMENTS = {SKILL, DOCSLIM, *REFERENCE_FILES, *ROLE_FILES.values()}
USAGE_SCRIPT = Path("harness/usage.py")
PACKAGE_FILES = {MANIFEST, SKILL_POLICY, USAGE_SCRIPT, *SKILL_DOCUMENTS}
TIERS = {
    "T1": ("gpt-6-luna", "high"),
    "T2": ("gpt-6.2-sol", "medium"),
    "T3": ("gpt-6.2-sol", "high"),
    "T4": ("gpt-6.3-astra", "medium"),
    "T5": ("gpt-6.3-astra", "high"),
    "R1": ("gpt-6.2-sol", "medium"),
    "R2": ("gpt-6.2-sol", "high"),
    "R3": ("gpt-6.3-astra", "medium"),
    "R4": ("gpt-6.3-astra", "high"),
    "S1": ("gpt-6.3-astra", "medium"),
    "S2": ("gpt-6.3-astra", "high"),
}
PLUGIN_ID = "agentrc@agentrc"
CODEX = shutil.which("codex")
LEGACY_VERSION = "0.7.0"
LEGACY_USAGE_SCRIPT = SKILL.parent / "scripts/usage.py"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_package_text(path):
    return (ROOT / PLUGIN / path).read_text(encoding="utf-8")


def policy_paragraphs(instructions):
    paragraphs = re.split(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])", instructions)
    return [re.sub(r"\s+", "", paragraph) for paragraph in paragraphs]


class PluginPackage(unittest.TestCase):
    def assert_policy_paragraph(self, paragraphs, *terms):
        self.assertTrue(
            any(all(term in paragraph for term in terms) for paragraph in paragraphs),
            f"同じ段落に必要な条件がそろっていません（{'、'.join(terms)}）",
        )

    def test_marketplace_resolves_to_the_bundled_plugin(self):
        for relative in (MARKETPLACE, MARKETPLACE.parent, Path(".agents"), PLUGIN, PLUGIN.parent):
            self.assertFalse((ROOT / relative).is_symlink(), relative)
        marketplace = read_json(ROOT / MARKETPLACE)
        self.assertEqual(marketplace["name"], "agentrc")
        entry, = marketplace["plugins"]
        self.assertEqual(entry["name"], "agentrc")
        self.assertEqual(entry["source"]["source"], "local")
        self.assertEqual(entry["source"]["path"], f"./{PLUGIN.as_posix()}")

    def test_package_contains_only_declared_files(self):
        package = ROOT / PLUGIN
        files = set()
        for path in package.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            if not path.is_dir():
                self.assertTrue(path.is_file(), path)
                files.add(path.relative_to(package))
        self.assertEqual(files, PACKAGE_FILES)
        manifest = read_json(package / MANIFEST)
        self.assertEqual(manifest["name"], "agentrc")
        self.assertTrue(manifest["version"].strip())
        self.assertTrue(manifest["description"].strip())
        skills = manifest.get("skills", "./skills/")
        if isinstance(skills, str):
            skills = [skills]
        self.assertEqual([Path(path) for path in skills], [Path("skills")])
        for component in ("hooks", "mcpServers", "apps"):
            self.assertNotIn(component, manifest)

    def test_skill_metadata_and_local_links(self):
        package = ROOT / PLUGIN
        skill = read_package_text(SKILL)
        for document in (*REFERENCE_FILES, *ROLE_FILES.values(), USAGE_SCRIPT):
            with self.subTest(document=document):
                self.assertIn(f"]({os.path.relpath(document, SKILL.parent)})", skill)
        for relative in sorted(SKILL_DOCUMENTS):
            path = package / relative
            content = read_package_text(relative)
            if relative in (SKILL, DOCSLIM):
                header = re.match(r"\A---\n(.+?)\n---\n(.+)", content, re.DOTALL)
                self.assertIsNotNone(header, path)
                self.assertRegex(header[1], rf"(?m)^name: {relative.parent.name}\s*$")
                self.assertRegex(header[1], r"(?m)^description:[ \t]*\S")
                self.assertTrue(header[2].strip(), path)
            for link in re.findall(r"\]\(([^)\s]+)\)", content):
                if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", link) or link.startswith("#"):
                    continue
                destination = (path.parent / link.split("#", 1)[0]).resolve()
                self.assertTrue(destination.is_relative_to(package), (path, link))
                self.assertTrue(destination.is_file(), (path, link))

    def test_swarm_disables_implicit_invocation(self):
        self.assertRegex(read_package_text(SKILL_POLICY), r"(?m)^policy:\n  allow_implicit_invocation: false$")

    def test_swarm_uses_docslim_for_document_work_without_explicit_invocation(self):
        instructions = read_package_text(SKILL)
        policy, = (line for line in instructions.splitlines() if "../docslim/SKILL.md" in line)
        for required in (
            "文書の作成・更新・整理・レビュー",
            "実装に伴う文書更新の要否を判断",
            "明示的な呼び出しがなくても",
            "適用する",
            "依頼範囲を広げず",
            "調査・レビューのみの依頼では編集しない",
        ):
            self.assertIn(required, policy)

    def test_docslim_description_prioritizes_document_update_decisions(self):
        instructions = read_package_text(DOCSLIM)
        header = re.match(r"\A---\n(.+?)\n---\n", instructions, re.DOTALL)
        self.assertIsNotNone(header)
        self.assertIn("優先して使う", header[1])
        self.assertIn("文書更新の要否", header[1])

    def test_swarm_session_policy(self):
        instructions = read_package_text(SKILL)
        self.assertIn("各セッションの開始時は無効", instructions)
        self.assertIn("`$agentrc:swarm` を明示的に呼び出した依頼から有効", instructions)
        self.assertIn("明示的に無効化を指示するまで、新しい依頼にも適用", instructions)
        self.assertIn("無効化後は再び明示的に呼び出されるまで適用しない", instructions)

    def test_pending_user_decision_stops_dependent_changes(self):
        paragraphs = policy_paragraphs(read_package_text(SKILL))
        self.assert_policy_paragraph(paragraphs, "停止", "回答を受けるまで", "依存")
        self.assert_policy_paragraph(paragraphs, "承認", "回答", "技術条件", "代用しない")

    def test_medium_and_larger_changes_require_plan_approval_before_editing(self):
        paragraphs = policy_paragraphs(read_package_text(SKILL))
        self.assert_policy_paragraph(paragraphs, "中規模以上", "編集", "前", "計画", "承認", "必須")
        self.assert_policy_paragraph(paragraphs, "小規模", "原則", "不要")
        self.assert_policy_paragraph(
            paragraphs,
            "目的", "成果物", "利用方法", "設計方針", "変更範囲", "対象外", "完了条件", "検証方法",
            "リスク", "到達点",
        )

    def test_completion_requires_agreed_conditions_and_current_verification(self):
        paragraphs = policy_paragraphs(read_package_text(SKILL))
        self.assert_policy_paragraph(paragraphs, "個別", "共通", "完了")
        self.assert_policy_paragraph(paragraphs, "変更", "再合意")
        self.assert_policy_paragraph(paragraphs, "変更", "検証", "失効")
        self.assert_policy_paragraph(paragraphs, "同じ", "検証", "再利用")

    def test_handoff_preserves_unrun_checks_and_changed_requirements(self):
        paragraphs = policy_paragraphs(read_package_text(SKILL))
        self.assert_policy_paragraph(paragraphs, "失敗", "未実行", "引き継", "必須", "次工程")
        self.assert_policy_paragraph(paragraphs, "要件変更", "失効", "validator", "再照合")

    def test_delegation_report_defines_which_agents_to_count(self):
        skill = read_package_text(SKILL)
        self.assertIn("## 委譲実績", skill)
        report = skill.split("## 委譲実績", 1)[1].split("\n## ", 1)[0]
        paragraphs = policy_paragraphs(report)
        self.assertIn("親を除く", report)
        self.assert_policy_paragraph(paragraphs, "今回", "累計", "範囲")
        self.assert_policy_paragraph(paragraphs, "別の依頼", "除外")
        self.assert_policy_paragraph(paragraphs, "再開", "新規起動", "数えない")
        self.assert_policy_paragraph(paragraphs, "拒否", "成功", "分け")

    def test_every_report_discloses_token_usage_by_agent(self):
        instructions = read_package_text(SKILL)
        paragraphs = policy_paragraphs(instructions)
        self.assert_policy_paragraph(paragraphs, "毎回", "親", "担当", "トークン", "内訳")
        self.assert_policy_paragraph(paragraphs, "入力", "キャッシュ", "出力", "推論")
        self.assert_policy_paragraph(paragraphs, "委譲", "効率")

    def test_role_documents_define_distinct_scopes(self):
        for role, checks in ROLE_CHECKS.items():
            with self.subTest(role=role):
                instructions = read_package_text(ROLE_FILES[role])
                for check in (*checks, "再委譲", "マージ", "配備"):
                    self.assertRegex(instructions, check)
                if role not in ("implementer", "tester"):
                    self.assertRegex(instructions, "読み取り専用|(?:ファイル|成果物)の?変更[^。\n]*行わない")

    def test_technical_methods_preserve_existing_checks(self):
        paragraphs = policy_paragraphs(read_package_text(METHODS))
        for terms in (
            ("仮説", "原因", "再現"),
            ("代替案", "復旧"),
            ("実装案を見る前", "期待結果", "境界値", "既存動作", "再現"),
            ("差分", "検証の証拠", "直接確認"),
            ("認証", "認可", "データ保全"),
        ):
            with self.subTest(terms=terms):
                self.assert_policy_paragraph(paragraphs, *terms)

    def test_model_and_review_tiers(self):
        rows = {}
        for line in read_package_text(MODEL_SELECTION).splitlines():
            match = re.match(r"\|\s*([TRS]\d+)\s*\|\s*`?([^|`\s]+)`?\s*\|\s*`?([^|`\s]+)`?\s*\|", line)
            if match:
                tier, model, effort = match.groups()
                self.assertNotIn(tier, rows)
                rows[tier] = (model, effort)
        self.assertEqual(rows, TIERS)

    def test_follow_up_requires_rechecking_independence_and_model_level(self):
        paragraphs = policy_paragraphs(read_package_text(MODEL_SELECTION))
        self.assert_policy_paragraph(paragraphs, "追加依頼", "独立性", "モデル水準", "再判定")
        self.assert_policy_paragraph(paragraphs, "別PR", "新規起動")
        self.assert_policy_paragraph(paragraphs, "指定値", "実効値", "未確認")

    def test_delegation_evidence_preserves_scope_and_uncertainty(self):
        instructions = read_package_text(MODEL_SELECTION)
        paragraphs = policy_paragraphs(instructions)
        self.assertRegex(instructions, r"(?s)(?:起動結果.*担当一覧|担当一覧.*起動結果).*読み取り専用")
        self.assert_policy_paragraph(paragraphs, "必要", "参照可能", "読み取り専用")
        self.assert_policy_paragraph(paragraphs, "直接の子", "対象", "依頼")
        self.assert_policy_paragraph(paragraphs, "指定値", "記録", "モデル", "推論強度")
        self.assertRegex(instructions, r"(?<!不)一致")
        for terms in (
            ("指定値", "記録", "不一致"),
            ("欠損", "未確認"),
            ("参照不可", "未確認"),
            ("記録", "実効値", "未確認"),
        ):
            with self.subTest(terms=terms):
                self.assert_policy_paragraph(paragraphs, *terms)

    def test_destructive_tests_require_isolation_and_contamination_checks(self):
        operations = read_package_text(OPERATIONS)
        for variable in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
            self.assertIn(f"`{variable}`", operations)
        for invariant in ("一時チェックアウト", "作業ディレクトリ", "リンク", "隔離外への書き込み", "元の状態と照合"):
            self.assertIn(invariant, operations)

    def test_live_change_gates_precede_retiring_the_old_environment(self):
        paragraphs = policy_paragraphs(read_package_text(OPERATIONS))
        steps = (paragraph for paragraph in paragraphs if re.match(r"^\d+[.)]", paragraph))
        gates = (
            ("操作前", "通常レビュー", "S2", "復旧可能性"),
            ("承認", "ユーザーに求めた確認"),
            ("未実行", "次の変更を止め"),
            ("必須検証", "旧環境を解除"),
        )
        for terms in gates:
            with self.subTest(terms=terms):
                # 一致した項目まで読み進め、次の条件は後続の項目で確認する。
                self.assert_policy_paragraph(steps, *terms)

    def test_delegation_and_independent_review_rules(self):
        skill = read_package_text(SKILL)
        for required in ("汎用", "受け入れ条件", "再委譲", "最大3件"):
            self.assertIn(required, skill)
        self.assertRegex(skill, r"本文[^。\n]*起動[^。\n]*")
        no_history = r"""fork_turns\s*[:=]\s*["']none["']"""
        self.assertRegex(skill, no_history)
        reviews = read_package_text(REVIEW_POLICY)
        for required in (
            r"別(?:の)?\s*スレッド", no_history, "自己評価",
            r"実装前[^。]*S2", r"実装後[^。]*S2", r"通常(?:の独立)?レビュー",
        ):
            self.assertRegex(reviews, required)
        for relative in SKILL_DOCUMENTS:
            content = read_package_text(relative)
            assigned_types = re.findall(r"""agent_type["']?\s*[:=]\s*["']([a-z-]+)["']""", content)
            self.assertLessEqual(set(assigned_types), {"default"}, relative)

    def test_changed_security_boundary_invalidates_review_and_requires_another_s2(self):
        paragraphs = policy_paragraphs(read_package_text(REVIEW_POLICY))
        self.assert_policy_paragraph(paragraphs, "コミットSHA", "未追跡ファイル", "異なる版")
        self.assert_policy_paragraph(paragraphs, "失効", "最終版", "S2", "再実施")
        self.assert_policy_paragraph(paragraphs, "ID", "修正済み", "再確認済み", "判定根拠")

    def test_delegation_reporting_counts_initial_and_follow_up_work(self):
        skill = read_package_text(SKILL)
        for term in ("委譲実績", "起動数（親を除く）", "新規起動", "再利用", "追加依頼", "最大同時稼働", "未確認"):
            self.assertIn(term, skill)


class DelegationUsage(unittest.TestCase):
    earlier = "2026-12-30T12:00:00Z"
    latest = "2026-12-30T12:02:00Z"
    secret = "private-fixture-content"

    def setUp(self):
        self.fixtures = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="agentrc-usage-")))
        self.codex_directory = self.fixtures / "codex"
        session_directory = self.codex_directory / "sessions/2026/12/30"
        session_directory.mkdir(parents=True)
        self.database = self.codex_directory / "state_5.sqlite"
        self.rollouts = {}
        self.thread_ids = {}
        with closing(sqlite3.connect(self.database)) as database, database:
            database.executescript(
                "CREATE TABLE threads (id TEXT, agent_path TEXT, rollout_path TEXT, model TEXT, reasoning_effort TEXT);"
                "CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT);"
            )
            agents = (
                ("/root", None),
                ("/root/tester", "/root"),
                ("/root/unselected", "/root"),
                ("/root/tester/grandchild", "/root/tester"),
                ("/other/tester", None),
            )
            for index, (agent, parent) in enumerate(agents, 1):
                thread_id = f"00000000-0000-4000-8000-{index:012d}"
                rollout = session_directory / f"rollout-2026-12-30T12-00-00-{thread_id}.jsonl"
                self.thread_ids[agent] = thread_id
                self.rollouts[agent] = rollout
                database.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    (thread_id, agent, str(rollout), "fixture-model", "high"),
                )
                if parent:
                    database.execute("INSERT INTO thread_spawn_edges VALUES (?, ?)", (self.thread_ids[parent], thread_id))
            # 同じ担当名でも親子関係が一致しない記録は候補にならない。
            database.execute(
                "UPDATE threads SET agent_path = '/root/tester' WHERE id IN (?, ?)",
                (self.thread_ids["/root/tester/grandchild"], self.thread_ids["/other/tester"]),
            )
        self.write_rollout("/root", (20, 5, 3), (50, 20, 8))
        self.write_rollout("/root/tester", (15, 5, 2), (35, 15, 6))
        for agent in ("/root/unselected", "/root/tester/grandchild", "/other/tester"):
            self.rollouts[agent].write_text(self.secret, encoding="utf-8")

    def write_rollout(self, agent, before, after, *, first_count="2026-12-30T12:01:00Z", resumed=False):
        last_count = "2026-12-30T12:03:00Z"
        events = [
            {"timestamp": self.earlier, "type": "session_meta", "payload": {"id": self.thread_ids[agent]}},
            {"timestamp": self.earlier, "type": "response_item", "payload": {"type": "message", "text": self.secret}},
            {"timestamp": self.earlier, "type": "event_msg", "payload": {"type": "task_started"}},
        ]
        counts = [(first_count, before)]
        if after is not None:
            counts.extend([(last_count, after), (last_count, after)])
        for timestamp, (inputs, cached, outputs) in counts:
            usage = {
                "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs,
                "reasoning_output_tokens": outputs, "total_tokens": inputs + outputs,
            }
            events.append({
                "timestamp": timestamp, "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": usage}},
            })
        if agent == "/root" or resumed:
            events.append({"timestamp": self.latest, "type": "event_msg", "payload": {"type": "task_started"}})
        # 同時刻では先に追加したトークン通知が開始イベントより前に残る。
        events[2:] = sorted(events[2:], key=lambda event: event["timestamp"])
        self.rollouts[agent].write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    def report(self, *args):
        original = self.database.read_bytes()
        result = subprocess.run(
            [sys.executable, "-I", str(ROOT / PLUGIN / USAGE_SCRIPT), *args],
            env={"CODEX_HOME": str(self.codex_directory), "CODEX_THREAD_ID": self.thread_ids["/root"]},
            cwd=self.fixtures, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(original, self.database.read_bytes())
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_collects_only_selected_direct_children_and_uses_cumulative_deltas(self):
        for requested, since, expected, expected_rows in (
            ((), self.latest, (25, 25, 9, 59), [(15, 15, 5, 35), (10, 10, 4, 24)]),
            (("--since", self.earlier), self.earlier, (50, 35, 14, 99), [(30, 20, 8, 58), (20, 15, 6, 41)]),
        ):
            with self.subTest(since=since):
                report = self.report("/root/tester", *requested)
                self.assertEqual(report["since"].replace("+00:00", "Z"), since)
                fields = ("uncached", "cached", "output", "total")
                self.assertEqual(tuple(report["totals"][field] for field in fields), expected)
                self.assertEqual([row["agent"] for row in report["rows"]], ["/root", "/root/tester"])
                self.assertEqual([tuple(row[field] for field in fields) for row in report["rows"]], expected_rows)
                for row in report["rows"]:
                    self.assertEqual((row["model"], row["reasoning_effort"]), ("fixture-model", "high"))
                    self.assertIsNone(row["error"])

    def test_uses_parent_event_order_but_marks_child_sample_at_boundary_unknown(self):
        self.write_rollout("/root", (20, 5, 3), (50, 20, 8), first_count=self.latest)
        parent = self.report("/root/tester")
        self.assertEqual(parent["rows"][0]["total"], 35)
        self.assertEqual(parent["totals"]["total"], 59)

        self.write_rollout("/root/tester", (15, 5, 2), (35, 15, 6), first_count=self.latest)
        child = self.report("/root/tester")
        self.assertEqual(child["rows"][0]["total"], 35)
        self.assertIsNone(child["rows"][1]["total"])
        self.assertTrue(child["rows"][1]["error"])
        self.assertIsNone(child["totals"])

    def test_continuation_requires_samples_after_each_agents_latest_start(self):
        for missing_agent, available_agent, available_total in (
            ("/root", "/root/tester", 41),
            ("/root/tester", "/root", 58),
        ):
            with self.subTest(agent=missing_agent):
                self.write_rollout("/root", (20, 5, 3), None if missing_agent == "/root" else (50, 20, 8))
                child_resumed = missing_agent == "/root/tester"
                self.write_rollout(
                    "/root/tester", (15, 5, 2), None if child_resumed else (35, 15, 6), resumed=child_resumed,
                )
                report = self.report("/root/tester", "--since", self.earlier)
                rows = {row["agent"]: row for row in report["rows"]}
                self.assertIsNone(rows[missing_agent]["total"])
                self.assertTrue(rows[missing_agent]["error"])
                self.assertEqual(rows[available_agent]["total"], available_total)
                self.assertIsNone(report["totals"])

    def test_continuation_includes_usage_of_child_that_did_not_resume(self):
        self.write_rollout("/root/tester", (15, 5, 2), None)
        report = self.report("/root/tester", "--since", self.earlier)
        self.assertEqual([row["total"] for row in report["rows"]], [58, 17])
        self.assertEqual(report["totals"]["total"], 75)

    def test_reports_uncertainty_for_invalid_counters_ambiguous_children_and_escaping_links(self):
        self.write_rollout("/root/tester", (15, 5, 2), (35, 40, 6))
        invalid = self.report("/root/tester")
        self.assertIsNone(invalid["totals"])
        self.assertTrue(invalid["rows"][1]["error"])
        self.assertIsNone(invalid["rows"][1]["total"])

        self.write_rollout("/root/tester", (15, 5, 2), (35, 15, 6))
        rollout = self.rollouts["/root/tester"]
        escaped = self.fixtures / self.secret
        rollout.rename(escaped)
        rollout.symlink_to(escaped)
        outside = self.report("/root/tester")
        self.assertIsNone(outside["totals"])
        self.assertTrue(outside["rows"][1]["error"])
        self.assertIsNone(outside["rows"][1]["total"])

        rollout.unlink()
        escaped.rename(rollout)
        other_id = self.thread_ids["/root/unselected"]
        with closing(sqlite3.connect(self.database)) as database, database:
            database.execute("UPDATE threads SET agent_path = '/root/tester' WHERE id = ?", (other_id,))
        ambiguous = self.report("/root/tester")
        self.assertIsNone(ambiguous["totals"])
        self.assertTrue(ambiguous["rows"][1]["error"])
        self.assertIsNone(ambiguous["rows"][1]["total"])


@unittest.skipUnless(CODEX, "Codex CLIがPATHにありません")
class PluginCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentrc-plugin-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "marketplace source"
        self.target = self.root / "codex config"
        self.work = self.root / "work"
        self.home = self.root / "home"
        for directory in (self.target, self.work, self.home):
            directory.mkdir()
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.home),
            "CODEX_HOME": str(self.target),
            "TMPDIR": str(self.root),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
        }
        (self.source / MARKETPLACE).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / MARKETPLACE, self.source / MARKETPLACE)
        shutil.copytree(ROOT / PLUGIN, self.source / PLUGIN, symlinks=True)

    def invoke(self, *args):
        result = subprocess.run(
            [CODEX, *args], cwd=self.work, env=self.env,
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, f"{args}\n{result.stderr}")
        return json.loads(result.stdout)

    def visible_plugin_skills(self, prompt):
        return {
            name
            for item in prompt if item.get("type") == "message"
            for content in item.get("content", [])
            for name in re.findall(r"\bagentrc:[\w-]+", content.get("text", ""))
        }

    def register_and_install(self):
        registration = self.invoke("plugin", "marketplace", "add", str(self.source), "--json")
        self.assertEqual(registration["marketplaceName"], "agentrc")
        return self.install_plugin()

    def install_plugin(self):
        install = self.invoke("plugin", "add", PLUGIN_ID, "--json")
        self.assertEqual(install["pluginId"], PLUGIN_ID)
        installed = Path(install["installedPath"]).resolve()
        self.assertTrue(installed.is_relative_to(self.target), installed)
        return installed

    def remove_plugin_and_marketplace(self):
        self.invoke("plugin", "remove", PLUGIN_ID, "--json")
        self.invoke("plugin", "marketplace", "remove", "agentrc", "--json")

    def assert_current_package_installed(self, installed):
        for relative in sorted(PACKAGE_FILES):
            self.assertEqual(
                (installed / relative).read_bytes(),
                (self.source / PLUGIN / relative).read_bytes(),
                relative,
            )
        self.assertFalse((installed / LEGACY_USAGE_SCRIPT).exists())
        plugins = self.invoke("plugin", "list", "--marketplace", "agentrc", "--json")
        plugin, = plugins["installed"]
        self.assertEqual(plugin["pluginId"], PLUGIN_ID)
        self.assertTrue(plugin["enabled"])

    def test_install_removal_and_skill_visibility(self):
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), set())
        installed = self.register_and_install()
        self.assert_current_package_installed(installed)

        prompt = self.invoke("debug", "prompt-input", "READMEを調べてください。")
        self.assertEqual(self.visible_plugin_skills(prompt), {"agentrc:docslim"})
        spawn = [
            tool
            for item in prompt if item.get("type") == "additional_tools"
            for namespace in item["tools"] if namespace["name"] == "collaboration"
            for tool in namespace["tools"] if tool["name"] == "spawn_agent"
        ]
        self.assertEqual(len(spawn), 1)
        parameters = spawn[0]["parameters"]["properties"]
        self.assertLessEqual({"message", "model", "reasoning_effort", "fork_turns"}, set(parameters))

        self.remove_plugin_and_marketplace()
        self.assertFalse(installed.exists())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), set())
        marketplaces = self.invoke("plugin", "marketplace", "list", "--json")
        self.assertEqual(marketplaces["marketplaces"], [])

    def test_installed_usage_ignores_same_named_work_files(self):
        installed = self.register_and_install()
        instructions = (installed / MODEL_SELECTION).read_text(encoding="utf-8")
        command, = re.findall(r'`python3 -I "(\$plugin_dir/[^"\n]+)"', instructions)
        script = Path(command.replace("$plugin_dir", str(installed), 1))
        self.assertEqual(script.resolve(), installed / USAGE_SCRIPT)
        for path in (self.work / script.name, self.work / USAGE_SCRIPT):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("raise SystemExit('wrong usage.py')\n", encoding="utf-8")

        usage_home = self.root / "usage state"
        thread_id = "00000000-0000-4000-8000-000000000001"
        rollout = usage_home / "sessions" / f"rollout-{thread_id}.jsonl"
        rollout.parent.mkdir(parents=True)
        database_path = usage_home / "state_5.sqlite"
        with closing(sqlite3.connect(database_path)) as database, database:
            database.execute(
                "CREATE TABLE threads (id TEXT, agent_path TEXT, rollout_path TEXT, model TEXT, reasoning_effort TEXT)"
            )
            database.execute(
                "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                (thread_id, "/root", str(rollout), "fixture-model", "high"),
            )
        start = "2026-12-30T12:00:00Z"
        tokens = {"input_tokens": 20, "cached_input_tokens": 5, "output_tokens": 3, "total_tokens": 23}
        events = (
            {"type": "session_meta", "payload": {"id": thread_id}},
            {"timestamp": start, "type": "event_msg", "payload": {"type": "task_started"}},
            {
                "timestamp": "2026-12-30T12:01:00Z", "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": tokens}},
            },
        )
        rollout.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", str(script)], cwd=self.work,
            env=self.env | {"CODEX_HOME": str(usage_home), "CODEX_THREAD_ID": thread_id},
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["since"], start)
        self.assertEqual(report["totals"], {"uncached": 15, "cached": 5, "output": 3, "total": 23})
        row, = report["rows"]
        self.assertEqual(
            (row["agent"], row["model"], row["reasoning_effort"], row["error"]),
            ("/root", "fixture-model", "high", None),
        )

    def write_legacy_package(self):
        # 同じプラグインIDと旧パスの検証に必要な最小限のローカル配布物を作る。
        files = {
            MANIFEST: json.dumps({"name": "agentrc", "version": LEGACY_VERSION, "description": "Legacy layout"}),
            SKILL: "---\nname: swarm\ndescription: Legacy swarm\n---\n\nLegacy swarm\n",
            DOCSLIM: "---\nname: docslim\ndescription: Legacy docslim\n---\n\nLegacy docslim\n",
            SKILL_POLICY: "policy:\n  allow_implicit_invocation: false\n",
            LEGACY_USAGE_SCRIPT: "# Legacy usage path\n",
        }
        for relative, content in files.items():
            path = self.source / PLUGIN / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def test_preserves_existing_assets_through_update_and_removal(self):
        config = self.target / "config.toml"
        settings = 'model = "gpt-6.2-sol"\nmodel_reasoning_effort = "medium"\n'
        config.write_text(settings, encoding="utf-8")
        original_settings = tomllib.loads(settings)
        store = self.home / ".codex-retrospective"
        store.mkdir(mode=0o700)
        fixtures = {
            self.target / "agents/reviewer.toml": b'name = "reviewer"\n',
            self.target / "AGENTS.md": b"Personal project rules\n",
            self.target / "hooks.json": b'{"hooks":{}}\n',
            self.target / "skills/retrospective/SKILL.md": b"Old personal skill\n",
            store / ("a" * 32 + ".json"): b'{"kind":"implementation"}\n',
            store / "stop.enabled": b"",
        }
        for path, data in fixtures.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o600)

        def assert_assets_preserved(stage):
            with self.subTest(stage=stage):
                current_settings = tomllib.loads(config.read_text(encoding="utf-8"))
                for setting, value in original_settings.items():
                    self.assertEqual(current_settings[setting], value, setting)
                self.assertEqual(stat.S_IMODE(store.lstat().st_mode), 0o700)
                for path, data in fixtures.items():
                    mode = path.lstat().st_mode
                    self.assertTrue(stat.S_ISREG(mode), path)
                    self.assertEqual(stat.S_IMODE(mode), 0o600, path)
                    self.assertEqual(path.read_bytes(), data, path)

        package = self.source / PLUGIN
        new_package = self.root / "new package"
        package.rename(new_package)
        self.write_legacy_package()
        previous = self.register_and_install()
        self.assertEqual(read_json(previous / MANIFEST)["version"], LEGACY_VERSION)
        self.assertTrue((previous / LEGACY_USAGE_SCRIPT).is_file())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), {"agentrc:docslim"})
        assert_assets_preserved("install legacy layout")

        shutil.rmtree(package)
        new_package.rename(package)
        installed = self.install_plugin()
        self.assertNotEqual(installed, previous)
        self.assert_current_package_installed(installed)
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), {"agentrc:docslim"})
        assert_assets_preserved("update")

        self.assertEqual(self.install_plugin(), installed)
        self.assert_current_package_installed(installed)
        assert_assets_preserved("repeat update")

        self.remove_plugin_and_marketplace()
        self.assertFalse(installed.exists())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), set())
        assert_assets_preserved("remove")


if __name__ == "__main__":
    unittest.main(verbosity=2)
