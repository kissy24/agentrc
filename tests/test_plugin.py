"""プラグインの配布物と、隔離先でのCodex CLIによる導入を検証する。"""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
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
    "analyst": ("原因", "仮説", "代替案"),
    "validator": ("原依頼", "受け入れ条件", "未確認"),
    "implementer": ("割り当て", "テスト担当", "検証結果"),
    "tester": ("期待結果", "境界値", "再現"),
    "reviewer": ("差分", "回帰|既存機能", "重大|重要度"),
    "security-reviewer": ("信頼境界", "認証|認可", "復旧"),
}
MODEL_SELECTION = SKILL.parent / "references/model-selection.md"
OPERATIONS = SKILL.parent / "references/operations.md"
REVIEW_POLICY = SKILL.parent / "references/review-policy.md"
ROLE_FILES = {name: SKILL.parent / "roles" / f"{name}.md" for name in ROLE_CHECKS}
REFERENCE_FILES = (MODEL_SELECTION, OPERATIONS, REVIEW_POLICY)
SKILL_DOCUMENTS = {SKILL, DOCSLIM, *REFERENCE_FILES, *ROLE_FILES.values()}
PACKAGE_FILES = {MANIFEST, SKILL_POLICY, *SKILL_DOCUMENTS}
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
        for document in (*REFERENCE_FILES, *ROLE_FILES.values()):
            with self.subTest(document=document):
                self.assertIn(f"]({document.relative_to(SKILL.parent).as_posix()})", skill)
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

    def test_handoff_preserves_unrun_checks_and_changed_requirements(self):
        paragraphs = policy_paragraphs(read_package_text(SKILL))
        self.assert_policy_paragraph(paragraphs, "失敗", "未実行", "引き継", "必須", "次工程")
        self.assert_policy_paragraph(paragraphs, "要件変更", "失効", "validator", "再照合")

    def test_role_documents_define_distinct_scopes(self):
        for role, checks in ROLE_CHECKS.items():
            with self.subTest(role=role):
                instructions = read_package_text(ROLE_FILES[role])
                for check in (*checks, "再委譲", "マージ", "配備"):
                    self.assertRegex(instructions, check)
                if role not in ("implementer", "tester"):
                    self.assertRegex(instructions, "読み取り専用|(?:ファイル|成果物)の?変更")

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

    def skill_is_visible(self, prompt, *names):
        return any(
            name in content.get("text", "")
            for item in prompt if item.get("type") == "message"
            for content in item.get("content", [])
            for name in names
        )

    def register_and_install(self):
        registration = self.invoke("plugin", "marketplace", "add", str(self.source), "--json")
        self.assertEqual(registration["marketplaceName"], "agentrc")
        install = self.invoke("plugin", "add", PLUGIN_ID, "--json")
        self.assertEqual(install["pluginId"], PLUGIN_ID)
        return Path(install["installedPath"])

    def remove_plugin_and_marketplace(self):
        self.invoke("plugin", "remove", PLUGIN_ID, "--json")
        self.invoke("plugin", "marketplace", "remove", "agentrc", "--json")

    def test_install_removal_and_skill_visibility(self):
        hidden_skills = ("agentrc:swarm", "agentrc:delegation")
        docslim = "agentrc:docslim"
        all_skills = (*hidden_skills, docslim)
        self.assertFalse(self.skill_is_visible(self.invoke("debug", "prompt-input"), *all_skills))
        installed = self.register_and_install()
        self.assertTrue(installed.resolve().is_relative_to(self.target), installed)
        for relative in PACKAGE_FILES:
            self.assertEqual(
                (installed / relative).read_bytes(),
                (self.source / PLUGIN / relative).read_bytes(),
                relative,
            )
        plugins = self.invoke("plugin", "list", "--marketplace", "agentrc", "--json")
        plugin, = plugins["installed"]
        self.assertEqual(plugin["pluginId"], PLUGIN_ID)
        self.assertTrue(plugin["enabled"])

        prompt = self.invoke("debug", "prompt-input", "READMEを調べてください。")
        self.assertFalse(self.skill_is_visible(prompt, *hidden_skills))
        self.assertTrue(self.skill_is_visible(prompt, docslim))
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
        self.assertFalse(self.skill_is_visible(self.invoke("debug", "prompt-input"), *all_skills))
        marketplaces = self.invoke("plugin", "marketplace", "list", "--json")
        self.assertEqual(marketplaces["marketplaces"], [])

    def test_preserves_existing_assets(self):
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

        for step in (self.register_and_install, self.remove_plugin_and_marketplace):
            with self.subTest(step=step.__name__):
                step()
                current_settings = tomllib.loads(config.read_text(encoding="utf-8"))
                for setting, value in original_settings.items():
                    self.assertEqual(current_settings[setting], value, setting)
                self.assertEqual(stat.S_IMODE(store.lstat().st_mode), 0o700)
                for path, data in fixtures.items():
                    mode = path.lstat().st_mode
                    self.assertTrue(stat.S_ISREG(mode), path)
                    self.assertEqual(stat.S_IMODE(mode), 0o600, path)
                    self.assertEqual(path.read_bytes(), data, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
