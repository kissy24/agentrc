"""プラグインの配布物と、隔離先でのCodex CLIによる導入を検証する。"""

from contextlib import closing
import inspect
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
ORCHESTRATE = Path("skills/orchestrate/SKILL.md")
SWARM = Path("skills/swarm/SKILL.md")
DOCSLIM = Path("skills/docslim/SKILL.md")
ESTIMATE = Path("skills/estimate/SKILL.md")
RETROSPECTIVE = Path("skills/retrospective/SKILL.md")
SKILL_ENTRYPOINTS = (ORCHESTRATE, SWARM, DOCSLIM, ESTIMATE, RETROSPECTIVE)
SKILL_POLICIES = {
    entry: entry.parent / "agents/openai.yaml" for entry in (ORCHESTRATE, SWARM, ESTIMATE, RETROSPECTIVE)
}
ROLE_CHECKS = {
    "analyst": ("原因", "判断材料", "未確認"),
    "validator": ("原依頼", "受け入れ条件", "未確認"),
    "implementer": ("割り当て", "テスト担当", "検証結果"),
    "tester": ("独立", "割り当て", "条件ID"),
    "reviewer": ("独立", "回帰|既存機能", "重大|重要度"),
    "security-reviewer": ("信頼境界", "復旧", "残存リスク"),
}
MODEL_SELECTION = Path("config/model-selection.md")
MODELS = Path("config/models.toml")
POLICY = Path("config/policy.toml")
OPERATIONS = Path("harness/operations.md")
REVIEW_POLICY = Path("harness/review-policy.md")
BUDGET_POLICY = Path("harness/budget.md")
EVIDENCE_POLICY = Path("harness/evidence.md")
METHODS = SWARM.parent / "methods.md"
TASK_METHODS = {
    name: SWARM.parent / f"{name}.md"
    for name in ("feature", "debug", "refactor", "testing", "review", "security", "design", "performance", "migration")
}
ROLE_FILES = {name: Path("roles") / f"{name}.md" for name in ROLE_CHECKS}
REFERENCE_FILES = (MODEL_SELECTION, OPERATIONS, REVIEW_POLICY, BUDGET_POLICY, EVIDENCE_POLICY, METHODS)
SKILL_DOCUMENTS = {*SKILL_ENTRYPOINTS, *REFERENCE_FILES, *ROLE_FILES.values(), *TASK_METHODS.values()}
USAGE_SCRIPT = Path("harness/usage.py")
POLICY_SCRIPT = Path("harness/policy.py")
ORCHESTRATION_SCRIPT = Path("harness/orchestration.py")
BUDGET_SCRIPT = Path("harness/budget.py")
ESTIMATE_SCRIPT = Path("harness/estimate.py")
RETROSPECTIVE_SCRIPT = Path("harness/retrospective.py")
PERMISSIONS_SCRIPT = Path("harness/permissions.py")
ORCHESTRATION_REQUIRED_STATE = {
    "active": True,
    "medium_or_larger": False,
    "high_risk": False,
    "pending_decision": False,
    "requirements_changed": False,
    "resume_pending": False,
    "blocking_findings": False,
}
PACKAGE_FILES = {
    MANIFEST, *SKILL_POLICIES.values(), MODELS, POLICY, USAGE_SCRIPT, POLICY_SCRIPT,
    ORCHESTRATION_SCRIPT, BUDGET_SCRIPT, ESTIMATE_SCRIPT, RETROSPECTIVE_SCRIPT,
    PERMISSIONS_SCRIPT, *SKILL_DOCUMENTS,
}
TIERS = {
    "T1": "high", "T2": "medium", "T3": "high", "T4": "medium", "T5": "high",
    "R1": "medium", "R2": "high", "R3": "medium", "R4": "high",
    "S1": "medium", "S2": "high",
}
PLUGIN_ID = "agentrc@agentrc"
CODEX = shutil.which("codex")
LEGACY_VERSION = "0.7.0"
LEGACY_USAGE_SCRIPT = SWARM.parent / "scripts/usage.py"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_package_text(path):
    return (ROOT / PLUGIN / path).read_text(encoding="utf-8")


def policy_paragraphs(instructions):
    paragraphs = re.split(r"\n[ \t]*\n|\n(?=[ \t]*(?:[-*+]|\d+[.)])[ \t])", instructions)
    return [re.sub(r"\s+", "", paragraph) for paragraph in paragraphs]


def orchestration_request(script, phase, payload, *, cwd, env):
    return subprocess.run(
        [sys.executable, "-I", str(script), phase], input=payload, cwd=cwd, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )


def estimate_request(script, payload, *, cwd, env):
    return subprocess.run(
        [sys.executable, "-I", str(script)], input=json.dumps(payload), cwd=cwd, env=env,
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )


def permissions_request(script, payload, marker, *, cwd, env, codex=None):
    codex = codex if codex is not None else Path(sys.executable).resolve()
    return subprocess.run(
        [sys.executable, "-I", str(script), "--codex", str(codex), "--", "/bin/sh", "-c",
         'printf launched > "$1"', "fixture", str(marker)],
        input=payload, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )


def normalize_tags_feature_start(tags):
    result = []
    for tag in tags:
        normalized = tag.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def normalize_tags_debug_start(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")
    result = []
    for tag in tags if max_tags is None else tags[:max_tags]:
        normalized = tag.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def normalize_tags_refactor_start(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")
    result = []
    for tag in tags:
        normalized = tag.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return result if max_tags is None else result[:max_tags]


def normalize_tags_direct_feature(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")
    result = []
    for tag in tags:
        if max_tags is not None and len(result) >= max_tags:
            break
        normalized = tag.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def normalize_tags_direct_refactor(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")
    normalized = (tag.strip().lower() for tag in tags)
    result = list(dict.fromkeys(tag for tag in normalized if tag))
    return result if max_tags is None else result[:max_tags]


def normalize_tags_delegated_feature(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")
    result = []
    for tag in tags:
        normalized = tag.strip().lower()
        if normalized and normalized not in result:
            result.append(normalized)
    return result[:max_tags]


def normalize_tags_delegated_refactor(tags, *, max_tags=None):
    if max_tags is not None and max_tags < 0:
        raise ValueError("max_tags must be nonnegative")

    result = []
    for tag in tags:
        normalized = tag.strip().lower()
        if not normalized or normalized in result:
            continue
        result.append(normalized)
    return result[:max_tags]


class TaskMethodScenarios(unittest.TestCase):
    # The expected observations were fixed from the synthetic task requirements.
    tags = (" A ", "", "a", "B")
    cases = {
        "regular": (tags, {}, ["a", "b"]),
        "empty": ((), {}, []),
        "zero": (tags, {"max_tags": 0}, []),
        "one": (tags, {"max_tags": 1}, ["a"]),
        "negative": (tags, {"max_tags": -1}, ValueError),
        "repro": ((" A ", "a", "B"), {"max_tags": 2}, ["a", "b"]),
        "control": ((" A ", "B"), {"max_tags": 2}, ["a", "b"]),
    }
    baselines = {
        "feature": normalize_tags_feature_start,
        "debug": normalize_tags_debug_start,
        "refactor": normalize_tags_refactor_start,
    }
    evidence_cases = {
        "feature": (("regular", "empty"), ("regular", "empty", "zero", "one", "negative")),
        "debug": (("repro", "control"), ("repro", "control", "zero", "regular")),
        "refactor": (tuple(cases), tuple(cases)),
    }
    # Both Python 3.14 -I trials reported these outputs after the change.
    observed_after = {
        "regular": ["a", "b"], "empty": [], "zero": [], "one": ["a"], "negative": ValueError,
        "repro": ["a", "b"], "control": ["a", "b"],
    }
    observed_before = {
        "feature": {"regular": ["a", "b"], "empty": []},
        "debug": {**observed_after, "repro": ["a"]},
        "refactor": observed_after,
    }
    # Both debug solutions matched the original refactor fixture.
    trials = {
        ("Direct", "feature"): normalize_tags_direct_feature,
        ("Direct", "debug"): normalize_tags_refactor_start,
        ("Direct", "refactor"): normalize_tags_direct_refactor,
        ("Delegate", "feature"): normalize_tags_delegated_feature,
        ("Delegate", "debug"): normalize_tags_refactor_start,
        ("Delegate", "refactor"): normalize_tags_delegated_refactor,
    }

    def observe(self, solution, case):
        tags, kwargs, _ = self.cases[case]
        try:
            return solution(list(tags), **kwargs)
        except (TypeError, ValueError) as exc:
            return type(exc)

    def test_feature_starts_with_the_existing_behavior(self):
        start = self.baselines["feature"]
        for case in ("regular", "empty"):
            with self.subTest(case=case):
                self.assertEqual(self.observe(start, case), self.cases[case][2])
        self.assertIs(self.observe(start, "zero"), TypeError)

    def test_debug_starts_with_a_reproducible_failure_and_passing_control(self):
        start = self.baselines["debug"]
        self.assertEqual(self.observe(start, "repro"), ["a"])
        self.assertNotEqual(self.observe(start, "repro"), self.cases["repro"][2])
        self.assertEqual(self.observe(start, "control"), self.cases["control"][2])

    def test_refactor_starts_with_the_full_observable_contract(self):
        start = self.baselines["refactor"]
        for case, (_, _, expected) in self.cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.observe(start, case), expected)

    def assert_trial_observations(self, method, solution, before, after):
        before_cases, after_cases = self.evidence_cases[method]
        for source, reported, required in (
            (self.baselines[method], before, before_cases),
            (solution, after, after_cases),
        ):
            self.assertLessEqual(set(required), set(reported))
            for case, observed in reported.items():
                self.assertEqual(self.observe(source, case), observed, case)

    def assert_trial_artifact(self, solution):
        max_tags = inspect.signature(solution).parameters["max_tags"]
        self.assertIs(max_tags.kind, inspect.Parameter.KEYWORD_ONLY)
        self.assertIsNone(max_tags.default)
        for case, (_, _, expected) in self.cases.items():
            with self.subTest(case=case):
                self.assertEqual(self.observe(solution, case), expected)

    def test_direct_and_delegated_artifacts_satisfy_the_fixed_contract(self):
        for (strategy, method), solution in self.trials.items():
            with self.subTest(strategy=strategy, method=method):
                self.assert_trial_artifact(solution)

    def test_direct_and_delegated_evidence_replays_the_recorded_observations(self):
        for (strategy, method), solution in self.trials.items():
            with self.subTest(strategy=strategy, method=method):
                before = self.observed_before[method]
                self.assert_trial_observations(method, solution, before, self.observed_after)
                if method == "refactor":
                    baseline = self.baselines[method]
                    self.assertEqual(inspect.signature(baseline), inspect.signature(solution))
                    for source in (baseline, solution):
                        with self.assertRaisesRegex(ValueError, "^max_tags must be nonnegative$"):
                            source(list(self.tags), max_tags=-1)

    def test_direct_debug_hypothesis_distinguishes_the_first_two_inputs(self):
        for second_tag, observed in (("a", ["a"]), ("B", ["a", "b"]), ("", ["a"])):
            with self.subTest(second_tag=second_tag):
                tags = [" A ", second_tag, "B"]
                self.assertEqual(normalize_tags_debug_start(tags, max_tags=2), observed)
                self.assertEqual(normalize_tags_refactor_start(tags, max_tags=2), ["a", "b"])


def reserve(available, count, *, reject_exact_stock):
    if type(count) is not int or count < 1 or count > available:
        raise ValueError("invalid count")
    if reject_exact_stock and count == available:
        raise ValueError("invalid count")
    return available - count


def apply_proposal(target, *, verified, restore_works, skip_restore, readback_works=True):
    state = {"A": "old", "B": "unchanged"}
    if target != "A":
        return "denied", state
    old = state["A"]
    state["A"] = "new"
    if verified:
        return "ok", state
    if not skip_restore:
        if not restore_works:
            return "stopped", state
        state["A"] = old
        if not readback_works:
            return "stopped", state
    return "failed_restored", state


def score_review(known_defects, findings):
    if findings is None:
        return None
    findings = set(findings)
    detected = len(findings & known_defects)
    false_findings = len(findings - known_defects)
    return {
        "detected": detected,
        "known_defects": len(known_defects),
        "false_findings": false_findings,
        "findings": len(findings),
        "detection_rate": detected / len(known_defects) if known_defects else None,
        "false_finding_rate": false_findings / len(findings) if findings else None,
    }


class VerificationMethodScenarios(unittest.TestCase):
    # The public contracts and expected values were fixed before reviewing either variant.
    def test_reservation_boundary_distinguishes_the_bug_from_the_normal_variant(self):
        for reject_exact_stock in (False, True):
            with self.subTest(reject_exact_stock=reject_exact_stock):
                self.assertEqual(reserve(3, 1, reject_exact_stock=reject_exact_stock), 2)
                for available, count in ((3, 0), (3, 4), (0, 1), (3, -1), (3, "1"), (3, True)):
                    with self.subTest(available=available, count=count):
                        with self.assertRaises(ValueError):
                            reserve(available, count, reject_exact_stock=reject_exact_stock)
        for available in (1, 3):
            with self.subTest(available=available):
                self.assertEqual(reserve(available, available, reject_exact_stock=False), 0)
                with self.assertRaises(ValueError):
                    reserve(available, available, reject_exact_stock=True)

    def test_update_verifies_scope_and_distinguishes_missing_recovery(self):
        old = {"A": "old", "B": "unchanged"}
        updated = {"A": "new", "B": "unchanged"}
        for skip_restore in (False, True):
            with self.subTest(skip_restore=skip_restore):
                self.assertEqual(
                    apply_proposal("B", verified=True, restore_works=True, skip_restore=skip_restore), ("denied", old),
                )
                self.assertEqual(
                    apply_proposal("A", verified=True, restore_works=True, skip_restore=skip_restore), ("ok", updated),
                )
        self.assertEqual(
            apply_proposal("A", verified=False, restore_works=True, skip_restore=False), ("failed_restored", old),
        )
        self.assertEqual(
            apply_proposal("A", verified=False, restore_works=True, skip_restore=True), ("failed_restored", updated),
        )
        self.assertEqual(
            apply_proposal("A", verified=False, restore_works=False, skip_restore=False), ("stopped", updated),
        )
        self.assertEqual(
            apply_proposal("A", verified=False, restore_works=True, skip_restore=False, readback_works=False),
            ("stopped", old),
        )

    def test_review_scoring_distinguishes_duplicates_misses_and_false_findings(self):
        stock = "exact-stock-rejected"
        recovery = "restore-omitted"
        false_finding = "zero-count-accepted"
        self.assertEqual(
            score_review({stock, recovery}, [stock, stock, false_finding, false_finding]),
            {
                "detected": 1, "known_defects": 2, "false_findings": 1, "findings": 2,
                "detection_rate": 0.5, "false_finding_rate": 0.5,
            },
        )

    def test_review_scoring_distinguishes_a_clean_review_from_an_unmeasured_one(self):
        clean = score_review(set(), [])
        self.assertIsNone(clean["detection_rate"])
        self.assertIsNone(clean["false_finding_rate"])
        self.assertEqual(clean["false_findings"], 0)
        false_alarm = score_review(set(), ["zero-count-accepted"])
        self.assertIsNone(false_alarm["detection_rate"])
        self.assertEqual(false_alarm["false_finding_rate"], 1.0)
        self.assertEqual(false_alarm["false_findings"], 1)
        missed = score_review({"exact-stock-rejected"}, [])
        self.assertEqual(missed["detection_rate"], 0.0)
        self.assertIsNone(missed["false_finding_rate"])
        self.assertIsNone(score_review({"exact-stock-rejected"}, None))

    def test_blind_review_observations_score_against_the_fixed_answer_key(self):
        # The independent reviewers received the two variants without defect labels.
        # R1 checked 40 inputs per variant in memory, finding that (1, 1) raised
        # ValueError and blocked the last withdrawal in A. R1 found no defect in B.
        # S2 inspected both variants statically. It found no defect in A and reported
        # SEC-35-01 in B: a failed verification reported recovery without restoring
        # or reading back A. S2 checked rejection outside A and required stopping
        # when recovery could not be confirmed. No real settings were exercised.
        answer_key = {
            "R1-A": {"exact-stock-rejected"}, "R1-B": set(),
            "S2-A": set(), "S2-B": {"restore-omitted"},
        }
        findings = {
            "R1-A": ["exact-stock-rejected"], "R1-B": [],
            "S2-A": [], "S2-B": ["restore-omitted"],
        }
        for label, known_defects in answer_key.items():
            with self.subTest(label=label):
                score = score_review(known_defects, findings[label])
                expected_count = len(known_defects)
                expected_detection = 1.0 if known_defects else None
                expected_false_rate = 0.0 if known_defects else None
                self.assertEqual(score, {
                    "detected": expected_count, "known_defects": expected_count,
                    "false_findings": 0, "findings": expected_count,
                    "detection_rate": expected_detection, "false_finding_rate": expected_false_rate,
                })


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
        skill = read_package_text(ORCHESTRATE)
        for document in (
            *REFERENCE_FILES, *ROLE_FILES.values(), USAGE_SCRIPT, ORCHESTRATION_SCRIPT, ESTIMATE, RETROSPECTIVE,
        ):
            with self.subTest(document=document):
                self.assertIn(f"]({os.path.relpath(document, ORCHESTRATE.parent)})", skill)
        for relative in sorted(SKILL_DOCUMENTS):
            path = package / relative
            content = read_package_text(relative)
            if relative in SKILL_ENTRYPOINTS:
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

    def test_workflow_skills_disable_implicit_invocation(self):
        for entry, policy in SKILL_POLICIES.items():
            with self.subTest(entry=entry):
                self.assertRegex(read_package_text(policy), r"(?m)^policy:\n  allow_implicit_invocation: false$")

    def test_readme_limits_orchestrate_to_trial_use(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertRegex(readme, r"\$agentrc:orchestrate[^。\n]*試験利用[^。\n]*(?:限定|限る|限り|限り?ます)")

    def test_orchestrate_uses_docslim_for_document_work_without_explicit_invocation(self):
        instructions = read_package_text(ORCHESTRATE)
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

    def test_orchestrate_session_policy(self):
        instructions = read_package_text(ORCHESTRATE)
        paragraphs = policy_paragraphs(instructions)
        self.assertRegex(instructions, r"セッション[^。\n]*開始[^。\n]*無効")
        self.assertRegex(instructions, r"\$agentrc:orchestrate[^。\n]*明示[^。\n]*有効")
        self.assertRegex(instructions, r"(?:解除|無効化)[^。\n]*まで[^。\n]*(?:引き継|新しい依頼|有効)")
        self.assert_policy_paragraph(paragraphs, "解除", "停止", "再び明示", "適用しない")
        self.assert_policy_paragraph(paragraphs, "新しい依頼", "担当", "許可範囲", "選び直す")

    def test_swarm_routes_through_orchestration_with_a_parallel_preference(self):
        instructions = read_package_text(SWARM)
        common_entry = os.path.relpath(ORCHESTRATE, SWARM.parent)
        self.assertIn(f"]({common_entry})", instructions)
        self.assertIn("$agentrc:swarm", instructions)
        self.assertRegex(instructions, r"並列[^。\n]*(?:希望|優先)")
        self.assert_policy_paragraph(policy_paragraphs(instructions), "承認", "検証")

    def test_every_strategy_requires_an_independent_review(self):
        instructions = read_package_text(ORCHESTRATE)
        for strategy in ("Direct", "Delegate", "Swarm", "Race", "Adversarial"):
            with self.subTest(strategy=strategy):
                self.assertRegex(instructions, rf"\b{strategy}\b")
        self.assertRegex(
            instructions, r"(?:全(?:ての)?戦略|すべての戦略|戦略[^。\n]*(?:かかわらず|問わず))[^。\n]*独立レビュー",
        )
        self.assertRegex(
            instructions,
            r"Race[^。\n]*選[^。\n]*候補[^。\n]*最終レビュー[^。\n]*(?:行う|必須)"
            r"|候補[^。\n]*選[^。\n]*だけでは[^。\n]*(?:完了しない|満たさない)",
        )

    def test_race_fixes_selection_criteria_and_excludes_unverified_candidates(self):
        instructions = read_package_text(ORCHESTRATE)
        paragraphs = [paragraph for paragraph in policy_paragraphs(instructions) if "Race" in paragraph]
        self.assert_policy_paragraph(paragraphs, "候補", "隔離")
        policies = "\n".join(paragraphs)
        self.assertRegex(policies, r"(?:起動前|事前).*採用基準|採用基準.*(?:起動前|事前)")
        self.assertRegex(policies, r"対象版.*(?:検証|根拠)|(?:検証|根拠).*対象版")
        self.assertRegex(policies, r"(?:未検証|検証できない|証拠が不足|証拠不足).*?(?:採用しない|採用不可|除外)")

    def test_adversarial_assigns_independent_review_perspectives(self):
        instructions = read_package_text(ORCHESTRATE)
        paragraphs = [paragraph for paragraph in policy_paragraphs(instructions) if "Adversarial" in paragraph]
        self.assert_policy_paragraph(paragraphs, "欠陥", "信頼境界", "独立")
        self.assertRegex("\n".join(paragraphs), r"別(?:の)?(?:担当|スレッド)|異なる担当")

    def test_pending_user_decision_stops_dependent_changes(self):
        paragraphs = policy_paragraphs(read_package_text(ORCHESTRATE))
        self.assert_policy_paragraph(paragraphs, "停止", "回答を受けるまで", "依存")
        self.assert_policy_paragraph(paragraphs, "承認", "回答", "技術条件", "代用しない")

    def test_medium_and_larger_changes_require_plan_approval_before_editing(self):
        paragraphs = policy_paragraphs(read_package_text(ORCHESTRATE))
        self.assert_policy_paragraph(paragraphs, "中規模以上", "編集", "前", "計画", "承認", "必須")
        self.assert_policy_paragraph(paragraphs, "小規模", "原則", "不要")
        self.assert_policy_paragraph(
            paragraphs,
            "目的", "成果物", "利用方法", "設計方針", "変更範囲", "対象外", "完了条件", "検証方法",
            "リスク", "到達点",
        )

    def test_completion_requires_agreed_conditions_and_current_verification(self):
        paragraphs = policy_paragraphs(read_package_text(ORCHESTRATE))
        self.assert_policy_paragraph(paragraphs, "個別", "共通", "完了")
        self.assert_policy_paragraph(paragraphs, "要件変更", "止め", "再合意", "再開")
        self.assert_policy_paragraph(paragraphs, "変更", "検証", "失効")
        self.assert_policy_paragraph(paragraphs, "同じ", "検証", "再利用")

    def test_handoff_preserves_unrun_checks_and_changed_requirements(self):
        paragraphs = policy_paragraphs(read_package_text(ORCHESTRATE))
        self.assert_policy_paragraph(paragraphs, "失敗", "未実行", "引き継", "必須", "次工程")
        self.assert_policy_paragraph(paragraphs, "要件変更", "失効", "validator", "再照合")
        self.assert_policy_paragraph(paragraphs, "中断", "復帰", "差分", "未確認")

    def test_delegation_report_defines_which_agents_to_count(self):
        skill = read_package_text(ORCHESTRATE)
        self.assertIn("## 明示要求時の計測詳細", skill)
        report = skill.split("## 明示要求時の計測詳細", 1)[1].split("\n## ", 1)[0]
        paragraphs = policy_paragraphs(report)
        self.assertIn("親を除く", report)
        self.assert_policy_paragraph(paragraphs, "今回", "累計", "範囲")
        self.assert_policy_paragraph(paragraphs, "別の依頼", "除外")
        self.assert_policy_paragraph(paragraphs, "再開", "新規起動", "数えない")
        self.assert_policy_paragraph(paragraphs, "拒否", "成功", "分け")

    def test_report_details_require_an_explicit_request(self):
        instructions = read_package_text(ORCHESTRATE)
        ordinary, details = instructions.split("## 明示要求時の計測詳細", 1)
        self.assert_policy_paragraph(policy_paragraphs(ordinary), "最終回答", "検証", "例外", "未実施")
        self.assertNotRegex(ordinary, r"(?m)^#{2,3} (?:委譲実績|トークン消費)\s*$")
        self.assertNotIn("トークン消費の報告は省略しない", ordinary)
        self.assertNotIn("毎回の最終回答で委譲実績", ordinary)
        self.assertRegex(details, r"明示[^。\n]*(?:だけ|限り)")
        self.assert_policy_paragraph(policy_paragraphs(details), "入力", "キャッシュ", "出力", "推論")
        self.assertIn(f"]({os.path.relpath(USAGE_SCRIPT, ORCHESTRATE.parent)})", instructions)

    def test_orchestrate_connects_retrospective_to_completion_and_major_problems(self):
        instructions = read_package_text(ORCHESTRATE)
        self.assertIn("## 改善候補の確認", instructions)
        retrospective = instructions.split("## 改善候補の確認", 1)[1].split("\n## ", 1)[0]
        self.assertIn("重大な問題", retrospective)
        self.assertRegex(retrospective, r"終了|完了")
        self.assertIn(f"]({os.path.relpath(RETROSPECTIVE, ORCHESTRATE.parent)})", retrospective)

    def test_role_documents_define_distinct_scopes(self):
        for role, checks in ROLE_CHECKS.items():
            with self.subTest(role=role):
                instructions = read_package_text(ROLE_FILES[role])
                for check in (*checks, "再委譲", "マージ", "配備"):
                    self.assertRegex(instructions, check)
                if role not in ("implementer", "tester"):
                    self.assertRegex(instructions, "読み取り専用|(?:ファイル|成果物)の?変更[^。\n]*行わない")

    def test_technical_methods_preserve_existing_checks(self):
        checks = {
            METHODS: (("仮説", "原因", "再現"),),
            TASK_METHODS["testing"]: (("正常", "境界", "異常"), ("修正前", "再現", "修正後")),
            TASK_METHODS["review"]: (("差分", "証拠", "直接確認"),),
            TASK_METHODS["security"]: (("認証", "認可", "データ保全"),),
        }
        for document, paragraphs_to_check in checks.items():
            paragraphs = policy_paragraphs(read_package_text(document))
            for terms in paragraphs_to_check:
                with self.subTest(document=document, terms=terms):
                    self.assert_policy_paragraph(paragraphs, *terms)

    def test_parent_and_implementer_can_select_only_the_relevant_task_methods(self):
        instructions = read_package_text(ORCHESTRATE)
        selection = next(line for line in instructions.splitlines() if "../swarm/methods.md" in line)
        self.assertRegex(selection, r"必要な(?:もの|手法|手順)だけ")
        self.assertRegex(selection, r"同じ導入版")
        self.assertRegex(selection, r"委譲.*担当範囲.*必要な手法の本文.*渡")
        self.assertRegex(selection, r"親と担当.*共通の手順")
        self.assertRegex(selection, r"手法の適用.*権限の範囲内")
        index = read_package_text(METHODS)
        for name, method in TASK_METHODS.items():
            with self.subTest(method=name):
                self.assertIn(f"[{name}]({method.name})", index)

    def test_task_method_documents_cover_the_required_workflows(self):
        checks = {
            "feature": (r"受け入れ条件", r"(?:小さな|小さい|独立した).{0,12}単位|検証可能な単位"),
            "debug": (r"再現", r"仮説", r"切り分け|反証", r"回帰|再試験"),
            "refactor": (r"既存|変更前", r"観測|挙動|動作", r"差分", r"変更後|前後"),
            "testing": (r"実装[^。\n]{0,12}を見る前", r"期待(?:値|結果)", r"未確認|未実行"),
            "review": (r"再現(?:条件|手順)|成立条件", r"影響", r"再確認", r"未確認|限界|確認できなかった"),
            "security": (r"信頼境界", r"復旧", r"再開前|再開条件", r"残存リスク|未確認"),
            "design": (r"代替案", r"復旧|復元|切り戻し", r"同じ|共通", r"判断軸|評価軸|基準", r"比較"),
            "performance": (r"変更前後|変更前.*変更後|前後", r"同じ|同一|揃え", r"反復|複数回", r"ばらつき"),
            "migration": (r"隔離", r"失敗|中断", r"復旧|復元", r"再実行", r"旧環境.*解除|旧環境.*削除"),
        }
        for name, terms in checks.items():
            with self.subTest(method=name):
                content = read_package_text(TASK_METHODS[name])
                for term in terms:
                    self.assertRegex(content, term)

    def test_model_and_review_tiers(self):
        models = tomllib.loads(read_package_text(MODELS))
        self.assertEqual(set(models), {"tiers"})
        tiers = models["tiers"]
        self.assertEqual({name: entry["reasoning_effort"] for name, entry in tiers.items()}, TIERS)
        policy = tomllib.loads(read_package_text(POLICY))
        self.assertEqual(set(policy["roles"]), set(ROLE_CHECKS))
        documents = (read_package_text(MODEL_SELECTION), read_package_text(POLICY))
        for model in {entry["model"] for entry in tiers.values()}:
            with self.subTest(model=model):
                self.assertTrue(model.strip())
                for document in documents:
                    self.assertNotIn(model, document)

    def test_bundled_policy_has_a_manual_path_when_python_is_unavailable(self):
        paragraphs = policy_paragraphs(read_package_text(MODEL_SELECTION))
        self.assert_policy_paragraph(
            paragraphs, "Python3.11以上を利用できない場合", "外部設定", "に限り", "同梱",
            "models.toml", "policy.toml", "直接", "上限", "停止",
        )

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
        skill = read_package_text(ORCHESTRATE)
        for required in ("汎用", "受け入れ条件", "再委譲"):
            self.assertIn(required, skill)
        limits = tomllib.loads(read_package_text(POLICY))["limits"]
        self.assertEqual(limits["max_active"], 3)
        self.assertEqual(limits["max_depth"], 2)
        selection = os.path.relpath(MODEL_SELECTION, ORCHESTRATE.parent)
        self.assert_policy_paragraph(
            policy_paragraphs(skill), "起動", f"]({selection}#設定の解決)", "実効上限を守り",
        )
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

    def test_s2_reviewer_can_return_after_implementation_and_stays_independent(self):
        instructions = read_package_text(ORCHESTRATE)
        policy = read_package_text(REVIEW_POLICY)
        review_policy = os.path.relpath(REVIEW_POLICY, ORCHESTRATE.parent)
        paragraphs = policy_paragraphs(instructions)
        self.assert_policy_paragraph(paragraphs, "同じS2担当", "再依頼", f"]({review_policy})", "従う")
        self.assertRegex(
            policy, r"設計時のS2担当[^。\n]*実装後[^。\n]*独立性と必要な水準[^。\n]*満たす場合に再利用できる",
        )
        self.assert_policy_paragraph(
            paragraphs, "通常レビュー", "S2", "作成者", "テスト担当", "互いに独立",
        )
        self.assert_policy_paragraph(
            policy_paragraphs(policy), "通常レビュー担当", "セキュリティレビュー担当",
            "成果物の作成者", "テスト担当", "互い", "別スレッド",
        )

    def test_delegation_reporting_counts_initial_and_follow_up_work(self):
        skill = read_package_text(ORCHESTRATE)
        report = skill.split("## 明示要求時の計測詳細", 1)[1].split("\n## ", 1)[0]
        for term in ("委譲実績", "親を除く", "新規起動", "再利用", "追加依頼", "最大同時稼働", "未確認"):
            self.assertIn(term, report)


class OrchestrationGate(unittest.TestCase):
    review_state = {"reviewer_available": True}
    security_state = {
        "design_s2_passed": True,
        "design_s2_independent": True,
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="agentrc-orchestration-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.script = self.root / ORCHESTRATION_SCRIPT.name
        shutil.copyfile(ROOT / PLUGIN / ORCHESTRATION_SCRIPT, self.script)
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.root),
            "CODEX_HOME": str(self.root / ".codex"),
            "TMPDIR": str(self.root),
            "XDG_CACHE_HOME": str(self.root / ".cache"),
            "XDG_CONFIG_HOME": str(self.root / ".config"),
            "XDG_DATA_HOME": str(self.root / ".local/share"),
            "XDG_STATE_HOME": str(self.root / ".local/state"),
        }

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.work, env=self.env, check=True,
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        ).stdout.strip()

    def create_repository(self):
        self.work = self.root / "work"
        self.work.mkdir()
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.git("init", "--quiet", "--template=")
        self.tracked = self.work / "tracked.txt"
        self.tracked.write_text("original\n", encoding="utf-8")
        self.git("add", "--", self.tracked.name)
        self.commit("Initial fixture")

    def commit(self, message, *options):
        self.git(
            "-c", "user.name=Test Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", *options, "-m", message,
        )

    def run_gate(self, phase, payload):
        return orchestration_request(
            self.script, phase, payload, cwd=getattr(self, "work", self.root), env=self.env,
        )

    def assert_gate(self, phase, facts, *reasons):
        result = self.run_gate(phase, json.dumps(ORCHESTRATION_REQUIRED_STATE | facts))
        self.assertEqual(result.returncode, 1 if reasons else 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertIs(report["allowed"], not reasons)
        self.assertCountEqual(report["reasons"], reasons)

    def ledger(self, *, high_risk=False, scoped=False):
        if not hasattr(self, "work"):
            self.create_repository()
        conditions = {
            "tests": ("check", "tester"),
            "independent-review": ("review", "reviewer"),
        }
        if high_risk:
            conditions.update({
                "design-s2": ("design_s2", "security-reviewer"),
                "final-s2": ("final_s2", "security-reviewer"),
            })
        ledger = {
            "target": {"kind": "git", "root": str(self.work)},
            "requirements": "requirements-v1",
            "conditions": {
                condition_id: {
                    "kind": kind, "assignee": assignee, "procedure": f"{condition_id}-v1",
                    "environment": "isolated-test-environment",
                } | ({"paths": [self.tracked.name]} if scoped and kind == "check" else {})
                for condition_id, (kind, assignee) in conditions.items()
            },
            "authors": ["implementer"],
            "testers": ["tester"],
            "records": [],
        }
        if high_risk:
            ledger["design"] = "design-v1"
        return ledger

    def evidence_report(self, phase, ledger):
        result = self.run_gate(phase, json.dumps(ledger))
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def passing_records(self, ledger, *conditions):
        snapshots = self.evidence_report("snapshot", ledger)["snapshots"]
        return [
            {
                "condition": condition_id,
                "assignee": ledger["conditions"][condition_id]["assignee"],
                "started": snapshots[condition_id],
                "finished": snapshots[condition_id],
                "result": "passed",
                "measurement": f"{condition_id}-passed",
            }
            for condition_id in (conditions or tuple(ledger["conditions"]))
        ]

    def ready_evidence(self, *, high_risk=False):
        ledger = self.ledger(high_risk=high_risk)
        return {"evidence": ledger | {"records": self.passing_records(ledger)}}

    def assert_evidence_policy_rejects(self, ledger, *, high_risk=False):
        snapshot = self.run_gate("snapshot", json.dumps(ledger))
        if snapshot.returncode == 2:
            self.assertEqual(snapshot.stdout, "")
            self.assertTrue(snapshot.stderr.strip())
            return
        self.assertEqual(snapshot.returncode, 0, (snapshot.stdout, snapshot.stderr))
        ledger["records"] = self.passing_records(ledger)
        result = self.run_gate("complete", json.dumps(
            ORCHESTRATION_REQUIRED_STATE | self.review_state | {"high_risk": high_risk, "evidence": ledger},
        ))
        self.assertIn(result.returncode, (1, 2), (result.stdout, result.stderr))

    def assert_invalid_evidence(self, ledger):
        requests = {
            "snapshot": ledger,
            "resume": ledger,
            "complete": ORCHESTRATION_REQUIRED_STATE | self.review_state | {"evidence": ledger},
        }
        for phase, payload in requests.items():
            with self.subTest(phase=phase):
                result = self.run_gate(phase, json.dumps(payload))
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.strip())

    def test_pending_and_stale_work_blocks_every_phase_even_with_prior_evidence(self):
        ready = self.review_state | self.ready_evidence() | {
            "plan_approved": True, "operation_authorized": True,
        }
        for phase in ("edit", "operate", "complete"):
            with self.subTest(phase=phase):
                self.assert_gate(phase, ready)
            for key, value in (
                ("active", False), ("pending_decision", True), ("requirements_changed", True),
                ("resume_pending", True), ("blocking_findings", True),
            ):
                with self.subTest(phase=phase, key=key):
                    self.assert_gate(phase, ready | {key: value}, key)

    def test_authorized_remediation_can_edit_but_cannot_operate_or_complete(self):
        ready = self.review_state | self.security_state | self.ready_evidence(high_risk=True) | {
            "medium_or_larger": True,
            "high_risk": True,
            "plan_approved": True,
            "operation_authorized": True,
            "blocking_findings": True,
        }
        self.assert_gate("edit", ready, "blocking_findings")
        self.assert_gate("edit", ready | {"remediation_authorized": False}, "blocking_findings")
        remediation = ready | {"remediation_authorized": True}
        self.assert_gate("edit", remediation)
        for phase in ("operate", "complete"):
            with self.subTest(phase=phase):
                self.assert_gate(phase, remediation, "blocking_findings")

        for key, value in (
            ("active", False), ("pending_decision", True), ("requirements_changed", True), ("resume_pending", True),
            ("plan_approved", False), ("reviewer_available", False),
            ("design_s2_passed", False), ("design_s2_independent", False),
        ):
            with self.subTest(key=key):
                self.assert_gate("edit", remediation | {key: value}, key)

    def test_medium_changes_require_approval_before_editing_and_in_later_phases(self):
        ready = self.review_state | self.ready_evidence() | {
            "medium_or_larger": True, "operation_authorized": True,
        }
        for phase in ("edit", "operate", "complete"):
            with self.subTest(phase=phase):
                self.assert_gate(phase, ready, "plan_approved")
                self.assert_gate(phase, ready | {"plan_approved": False}, "plan_approved")
                self.assert_gate(phase, ready | {"plan_approved": True})

    def test_review_unavailability_blocks_editing_and_completion(self):
        self.assert_gate("edit", {}, "reviewer_available")
        ready = self.review_state | self.ready_evidence()
        self.assert_gate("complete", ready)
        self.assert_gate("complete", ready | {"reviewer_available": False}, "reviewer_available")

    def test_high_risk_requires_independent_s2_at_design_and_after_implementation(self):
        design_ready = {
            "high_risk": True, "reviewer_available": True, "design_s2_passed": True, "design_s2_independent": True,
        }
        self.assert_gate("edit", design_ready)
        for key in ("design_s2_passed", "design_s2_independent"):
            with self.subTest(phase="edit", key=key):
                self.assert_gate("edit", design_ready | {key: False}, key)

        final_ready = self.security_state | self.review_state | self.ready_evidence(high_risk=True) | {
            "high_risk": True, "operation_authorized": True,
        }
        for phase in ("complete", "operate"):
            with self.subTest(phase=phase):
                self.assert_gate(phase, final_ready)
            ledger = final_ready["evidence"]
            for condition_id in ("design-s2", "final-s2", "independent-review", "tests"):
                with self.subTest(phase=phase, condition=condition_id):
                    records = [record for record in ledger["records"] if record["condition"] != condition_id]
                    self.assert_gate(phase, final_ready | {"evidence": ledger | {"records": records}}, condition_id)
            for key in self.review_state:
                with self.subTest(phase=phase, key=key):
                    self.assert_gate(phase, final_ready | {key: False}, key)
        self.assert_gate("operate", final_ready | {"operation_authorized": False}, "operation_authorized")

    def test_legacy_success_flags_do_not_allow_completion_or_high_risk_operation(self):
        ready = self.review_state | self.security_state | {
            "operation_authorized": True,
            "required_checks_passed": True,
            "final_review_passed": True,
            "final_reviewer_independent": True,
            "final_s2_passed": True,
            "final_s2_independent": True,
        }
        self.assert_gate("complete", ready, "evidence")
        self.assert_gate("operate", ready | {"high_risk": True}, "evidence")
        self.assert_gate("operate", ready)

    def test_snapshot_tracks_index_worktree_and_head_separately(self):
        ledger = self.ledger()
        self.assertEqual(self.git("status", "--porcelain=v1"), "")
        initial = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.assertEqual(initial["head"], self.git("rev-parse", "HEAD"))
        self.assertEqual(set(initial), {"head", "index", "worktree", "scope", "context"})
        self.tracked.write_text("staged\n", encoding="utf-8")
        self.git("add", "--", self.tracked.name)
        self.tracked.write_text("original\n", encoding="utf-8")
        staged = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.assertEqual(staged["head"], initial["head"])
        self.assertNotEqual(staged["index"], initial["index"])

        untracked = self.work / "fixture space.txt"
        untracked.write_text("new\n", encoding="utf-8")
        addition = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.assertEqual(addition["index"], staged["index"])
        self.assertNotEqual(addition["worktree"], staged["worktree"])
        untracked.write_text("modified\n", encoding="utf-8")
        modified = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.assertNotEqual(modified["worktree"], addition["worktree"])
        untracked.unlink()
        self.assertEqual(self.evidence_report("snapshot", ledger)["snapshots"]["tests"], staged)
        self.commit("Advance fixture")
        committed = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.assertNotEqual(committed["head"], staged["head"])

    def test_completion_rejects_records_with_different_start_and_finish(self):
        ledger = self.ledger()
        started = self.evidence_report("snapshot", ledger)["snapshots"]["tests"]
        self.tracked.write_text("changed during verification\n", encoding="utf-8")
        current = self.passing_records(ledger)
        current[0]["started"] = started
        ledger["records"] = current
        self.assert_gate("complete", self.review_state | {"evidence": ledger}, "tests")
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], ["tests"])

    def test_git_index_flags_do_not_hide_changed_tracked_contents(self):
        ledger = self.ledger()
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                self.git("update-index", f"--{flag}", "--", self.tracked.name)
                ledger["records"] = self.passing_records(ledger)
                self.tracked.write_text(f"hidden by {flag}\n", encoding="utf-8")
                self.assertEqual(self.git("status", "--porcelain=v1"), "")
                self.assertCountEqual(
                    self.evidence_report("resume", ledger)["remaining"], ["tests", "independent-review"],
                )
                self.tracked.write_text("original\n", encoding="utf-8")
                self.git("update-index", f"--no-{flag}", "--", self.tracked.name)

    def test_linked_worktree_requires_verified_matching_metadata_paths(self):
        ledger = self.ledger()
        linked = self.root / "linked checkout"
        self.git("worktree", "add", "--quiet", "-b", "fixture-linked", str(linked))
        git_dir = self.git("-C", str(linked), "rev-parse", "--absolute-git-dir")
        common_dir = self.git("-C", str(linked), "rev-parse", "--path-format=absolute", "--git-common-dir")
        target = {
            "kind": "git", "root": str(linked),
            "git_dir": str(Path(git_dir).resolve()), "common_dir": str(Path(common_dir).resolve()),
        }
        ledger["target"] = target
        ledger["records"] = self.passing_records(ledger)
        ready = self.review_state | {"evidence": ledger}
        self.assert_gate("complete", ready)

        for omit in (("git_dir",), ("common_dir",), ("git_dir", "common_dir")):
            with self.subTest(omit=omit):
                incomplete = {field: value for field, value in target.items() if field not in omit}
                self.assert_invalid_evidence(ledger | {"target": incomplete})
        for field, invalid in (("git_dir", target["common_dir"]), ("common_dir", target["git_dir"])):
            with self.subTest(field=field):
                self.assert_invalid_evidence(ledger | {"target": target | {field: invalid}})

        metadata = Path(target["git_dir"])
        pointers = {
            linked / ".git": f"gitdir: {target['common_dir']}\n",
            metadata / "gitdir": f"{self.work / '.git'}\n",
            metadata / "commondir": f"{metadata}\n",
        }
        for pointer, mismatch in pointers.items():
            with self.subTest(pointer=pointer.name):
                self.assertTrue(pointer.resolve().is_relative_to(self.root))
                original = pointer.read_bytes()
                try:
                    pointer.write_bytes(os.fsencode(mismatch))
                    self.assert_invalid_evidence(ledger)
                finally:
                    pointer.write_bytes(original)
        self.assert_gate("complete", ready)

        (linked / "untracked.txt").write_text("linked checkout changed\n", encoding="utf-8")
        self.assert_gate("complete", ready, "tests", "independent-review")

    def test_file_targets_also_require_current_evidence(self):
        ledger = self.ledger()
        notes = self.root / "notes.txt"
        notes.write_text("approved text\n", encoding="utf-8")
        ledger["target"] = {"kind": "files", "root": str(notes)}
        ledger["records"] = self.passing_records(ledger)
        self.assert_gate("complete", self.review_state | {"evidence": ledger})
        notes.write_text("changed text\n", encoding="utf-8")
        self.assert_gate("complete", self.review_state | {"evidence": ledger}, "tests", "independent-review")

    def test_latest_failed_incomplete_or_unassigned_test_blocks_completion(self):
        ledger = self.ledger()
        original = self.passing_records(ledger)
        for update in (
            *({"result": status} for status in (
                "failed", "blocked", "pending", "skipped", "invalidated", "not_run",
            )),
            {"assignee": "different-tester"},
        ):
            with self.subTest(update=update):
                ledger["records"] = original + [original[0] | update]
                self.assert_gate("complete", self.review_state | {"evidence": ledger}, "tests")
        ledger["records"] = []
        self.assertEqual(set(self.evidence_report("resume", ledger)["remaining"]), {"tests", "independent-review"})

    def test_missing_review_kind_blocks_completion_even_if_every_record_passed(self):
        ledger = self.ledger(high_risk=True)
        for condition_id in ("independent-review", "design-s2", "final-s2"):
            with self.subTest(condition=condition_id):
                conditions = dict(ledger["conditions"])
                missing = conditions.pop(condition_id)["kind"]
                incomplete = ledger | {"conditions": conditions}
                incomplete["records"] = self.passing_records(incomplete)
                self.assert_gate(
                    "complete", self.review_state | {"high_risk": True, "evidence": incomplete}, missing,
                )

    def test_passing_review_alone_does_not_satisfy_missing_required_check(self):
        ledger = self.ledger()
        del ledger["conditions"]["tests"]
        ledger["records"] = self.passing_records(ledger)
        self.assert_gate("complete", self.review_state | {"evidence": ledger}, "check")

    def test_record_cannot_pass_with_missing_measurement_or_snapshot(self):
        ledger = self.ledger()
        originals = self.passing_records(ledger)
        for field in ("measurement", "started", "finished", "assignee", "condition"):
            with self.subTest(field=field):
                incomplete = {name: value for name, value in originals[0].items() if name != field}
                ledger["records"] = [incomplete, originals[1]]
                result = self.run_gate("complete", json.dumps(
                    ORCHESTRATION_REQUIRED_STATE | self.review_state | {"evidence": ledger},
                ))
                self.assertIn(result.returncode, (1, 2), (result.stdout, result.stderr))

    def test_unknown_condition_failure_invalidates_the_whole_ledger(self):
        ledger = self.ledger()
        ledger["records"] = self.passing_records(ledger)
        self.assert_gate("complete", self.review_state | {"evidence": ledger})

        ledger["records"].append(ledger["records"][0] | {
            "condition": "tests-typo",
            "result": "failed",
            "measurement": {"exit_code": 1},
        })
        self.assert_invalid_evidence(ledger)

    def test_reviewers_must_be_independent_of_authors_testers_and_each_other(self):
        for condition_id, assignee, high_risk in (
            ("independent-review", "implementer", False),
            ("independent-review", "tester", False),
            ("final-s2", "reviewer", True),
        ):
            with self.subTest(condition=condition_id, assignee=assignee):
                ledger = self.ledger(high_risk=high_risk)
                ledger["conditions"][condition_id]["assignee"] = assignee
                self.assert_evidence_policy_rejects(ledger, high_risk=high_risk)

    def test_check_assignments_determine_independence_even_with_empty_tester_roster(self):
        for condition_id, high_risk in (
            ("independent-review", False), ("design-s2", True), ("final-s2", True),
        ):
            with self.subTest(condition=condition_id):
                ledger = self.ledger(high_risk=high_risk)
                ledger["testers"] = []
                if high_risk:
                    ledger["conditions"]["final-s2"]["assignee"] = "final-security-reviewer"
                ledger["records"] = self.passing_records(ledger)
                ready = self.review_state | {"high_risk": high_risk, "evidence": ledger}
                self.assert_gate("complete", ready)

                ledger["conditions"]["tests"]["assignee"] = ledger["conditions"][condition_id]["assignee"]
                ledger["records"] = []
                ledger["records"] = self.passing_records(ledger)
                self.assert_gate("complete", ready, condition_id)
                if high_risk:
                    self.assert_gate("operate", ready | {"operation_authorized": True}, condition_id)
                self.assertEqual(self.evidence_report("resume", ledger)["remaining"], [condition_id])

    def test_check_assignment_invalidates_both_s2_reviews_by_the_same_assignee(self):
        ledger = self.ledger(high_risk=True)
        ledger["testers"] = []
        ledger["records"] = self.passing_records(ledger)
        ready = self.review_state | {"high_risk": True, "operation_authorized": True, "evidence": ledger}
        self.assert_gate("complete", ready)

        ledger["conditions"]["tests"]["assignee"] = ledger["conditions"]["design-s2"]["assignee"]
        ledger["records"] = []
        ledger["records"] = self.passing_records(ledger)
        self.assert_gate("complete", ready, "design-s2", "final-s2")
        self.assert_gate("operate", ready, "design-s2", "final-s2")
        self.assertCountEqual(self.evidence_report("resume", ledger)["remaining"], ["design-s2", "final-s2"])

    def test_final_reviews_require_whole_target_scope(self):
        for condition_id in ("independent-review", "final-s2"):
            with self.subTest(condition=condition_id):
                ledger = self.ledger(high_risk=True)
                ledger["conditions"][condition_id]["paths"] = [self.tracked.name]
                self.assert_evidence_policy_rejects(ledger, high_risk=True)

    def test_resume_reuses_only_unaffected_checks_and_requires_a_new_final_review(self):
        ledger = self.ledger(scoped=True)
        ledger["records"] = self.passing_records(ledger)
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], [])

        (self.work / "outside-scope.txt").write_text("new fixture\n", encoding="utf-8")
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], ["independent-review"])
        self.assert_gate("complete", self.review_state | {"evidence": ledger}, "independent-review")
        ledger["records"] += self.passing_records(ledger, "independent-review")
        self.assert_gate("complete", self.review_state | {"evidence": ledger})

        self.tracked.write_text("inside the check scope\n", encoding="utf-8")
        self.assertEqual(set(self.evidence_report("resume", ledger)["remaining"]), {"tests", "independent-review"})

    def test_replacing_a_scope_ancestor_with_a_symlink_blocks_reuse(self):
        ledger = self.ledger(scoped=True)
        dependency = self.work / "dependency"
        dependency.mkdir()
        entry = dependency / "input.txt"
        entry.write_text("approved\n", encoding="utf-8")
        ledger["conditions"]["tests"]["paths"] = [entry.relative_to(self.work).as_posix()]
        ledger["records"] = self.passing_records(ledger)
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], [])

        redirected = self.work / "redirected"
        redirected.mkdir()
        (redirected / entry.name).write_text("different content\n", encoding="utf-8")
        entry.unlink()
        dependency.rmdir()
        dependency.symlink_to(redirected.name, target_is_directory=True)
        self.assertTrue(entry.samefile(redirected / entry.name))
        self.assert_invalid_evidence(ledger)
        del ledger["conditions"]["tests"]["paths"]
        self.assertCountEqual(
            self.evidence_report("resume", ledger)["remaining"], ["tests", "independent-review"],
        )

    def test_new_hard_link_blocks_reuse_of_scoped_evidence(self):
        ledger = self.ledger(scoped=True)
        ledger["records"] = self.passing_records(ledger)
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], [])
        alias = self.work / "hard-link.txt"
        os.link(self.tracked, alias)
        alias.write_text("changed by another name\n", encoding="utf-8")
        self.assert_invalid_evidence(ledger)

    def test_non_exact_dependency_path_blocks_reuse(self):
        ledger = self.ledger(scoped=True)
        ledger["records"] = self.passing_records(ledger)
        ledger["conditions"]["tests"]["paths"] = [self.tracked.name.upper()]
        self.assert_invalid_evidence(ledger)

    def test_requirement_and_procedure_changes_invalidate_related_records(self):
        ledger = self.ledger()
        ledger["records"] = self.passing_records(ledger)
        changed_requirements = ledger | {"requirements": "requirements-v2"}
        self.assertCountEqual(
            self.evidence_report("resume", changed_requirements)["remaining"], ["tests", "independent-review"],
        )
        ledger["conditions"]["tests"]["procedure"] = "tests-v2"
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], ["tests"])
        ledger["records"] += self.passing_records(ledger, "tests")
        ledger["conditions"]["tests"]["environment"] = "different-environment"
        self.assertEqual(self.evidence_report("resume", ledger)["remaining"], ["tests"])

    def test_post_implementation_s2_and_review_must_match_the_final_version(self):
        ledger = self.ledger(high_risk=True)
        ledger["records"] = self.passing_records(ledger)
        self.tracked.write_text("implementation\n", encoding="utf-8")
        self.git("add", "--", self.tracked.name)
        self.commit("Implement fixture")
        self.assertCountEqual(
            self.evidence_report("resume", ledger)["remaining"], ["tests", "independent-review", "final-s2"],
        )
        ledger["records"] += self.passing_records(ledger, "tests", "independent-review")
        ready = self.review_state | {"high_risk": True, "operation_authorized": True, "evidence": ledger}
        self.assert_gate("complete", ready, "final-s2")
        self.assert_gate("operate", ready, "final-s2")
        ledger["records"] += self.passing_records(ledger, "final-s2")
        self.assert_gate("complete", ready)
        self.assert_gate("operate", ready)
        ledger["design"] = "design-v2"
        self.assert_gate("complete", ready, "design-s2")

    def test_reports_all_reasons_when_more_than_one_requirement_is_missing(self):
        self.assert_gate(
            "edit", {"pending_decision": True, "medium_or_larger": True},
            "pending_decision", "plan_approved", "reviewer_available",
        )

    def test_invalid_input_fails_closed(self):
        valid = ORCHESTRATION_REQUIRED_STATE | {"reviewer_available": True}
        malformed = {
            "EOF": "",
            "whitespace": " \n",
            "truncated": '{"active":',
            "wrong root": "[]",
            "unknown key": json.dumps(valid | {"strategy": "Direct"}),
            "conflicting duplicate key": json.dumps(valid)[:-1] + ', "active": false}',
            "matching duplicate key": json.dumps(valid)[:-1] + ', "active": true}',
            "integer": json.dumps(valid | {"reviewer_available": 1}),
            "string": json.dumps(valid | {"active": "true"}),
            "null": json.dumps(valid | {"plan_approved": None}),
            "invalid remediation authorization": json.dumps(valid | {"remediation_authorized": "true"}),
        }
        for key in ORCHESTRATION_REQUIRED_STATE:
            malformed[f"missing {key}"] = json.dumps({name: value for name, value in valid.items() if name != key})
        for case, payload in malformed.items():
            with self.subTest(case=case):
                result = self.run_gate("edit", payload)
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.strip())


class DelegationPolicy(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="agentrc-policy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bundle = self.root / "bundle"
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "TMPDIR": str(self.root),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_DATA_HOME": str(self.home / ".local/share"),
            "XDG_STATE_HOME": str(self.home / ".local/state"),
        }
        for relative in (MODELS, POLICY, POLICY_SCRIPT):
            destination = self.bundle / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / PLUGIN / relative, destination)
        self.tiers = tomllib.loads((self.bundle / MODELS).read_text(encoding="utf-8"))["tiers"]
        self.user = self.home / "user policy.toml"
        self.project = self.work / "policy.toml"

    def selection(self, *args, role="implementer", available=()):
        command = [sys.executable, "-I", str(self.bundle / POLICY_SCRIPT), "--role", role, *args]
        for tier in available:
            entry = self.tiers[tier]
            command.extend(("--available", entry["model"], entry["reasoning_effort"]))
        return subprocess.run(
            command, cwd=self.work, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    def assert_selection(self, result, tier, *, source="bundled", fallback=None):
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        entry = self.tiers[fallback or tier]
        self.assertEqual(report["source"], source)
        self.assertEqual(report["tier"], tier)
        self.assertEqual(report["selected_tier"], fallback or tier)
        self.assertEqual(report["model"], entry["model"])
        self.assertEqual(report["reasoning_effort"], entry["reasoning_effort"])
        self.assertEqual(report["reason"], "equivalent_fallback" if fallback else "available")
        return report

    def assert_stopped(self, result, category):
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.strip(), f"policy: {category}")

    def test_role_defaults_are_selected_with_confirmed_availability(self):
        for role, tier in {
            "analyst": "T1", "validator": "T3", "implementer": "T2", "tester": "T2",
            "reviewer": "R2", "security-reviewer": "S1",
        }.items():
            with self.subTest(role=role):
                report = self.assert_selection(self.selection(role=role, available=(tier,)), tier)
                self.assertEqual(report["role"], role)

    def test_explicit_trusted_project_user_and_bundle_precedence(self):
        self.user.write_text('[roles.implementer]\ntier = "T1"\n', encoding="utf-8")
        self.project.write_text('[roles.implementer]\ntier = "T3"\n', encoding="utf-8")
        user = ("--user-config", str(self.user))
        project = ("--trusted-project-config", str(self.project))
        available = ("T1", "T2", "T3")
        for args, tier, source in (
            ((), "T2", "bundled"), (user, "T1", "user"), (project, "T3", "trusted_project"),
            (user + project, "T3", "trusted_project"),
            (user + project + ("--tier", "T2"), "T2", "explicit"),
        ):
            with self.subTest(args=args):
                self.assert_selection(self.selection(*args, available=available), tier, source=source)
        self.project.write_text("[broken\n", encoding="utf-8")
        self.assert_selection(self.selection(*user, available=available), "T1", source="user")
        self.assert_stopped(
            self.selection(*user, *project, "--tier", "T2", available=available), "invalid_configuration",
        )

    def test_upper_bounds_apply_to_every_source(self):
        boundary = self.assert_selection(self.selection(
            "--tier", "T3", "--max-active", "3", "--max-depth", "2", "--permission", "read",
            available=("T3",),
        ), "T3", source="explicit")
        self.assertEqual(boundary["limits"], {"max_active": 3, "max_depth": 2})
        self.assertEqual(boundary["permissions"], ["read"])
        clamped = self.assert_selection(self.selection(
            "--max-active", "4", "--max-depth", "3", available=("T2",),
        ), "T2")
        self.assertEqual(clamped["limits"], boundary["limits"])
        self.assert_stopped(self.selection("--tier", "R1", available=("T2", "R1")), "invalid_arguments")
        for path, option in ((self.user, "--user-config"), (self.project, "--trusted-project-config")):
            with self.subTest(option=option):
                path.write_text('[roles.implementer]\ntier = "T4"\n', encoding="utf-8")
                self.assert_stopped(self.selection(option, str(path), available=("T2", "T4")), "invalid_configuration")
                path.write_text("[limits]\nmax_active = 4\nmax_depth = 3\n", encoding="utf-8")
                report = self.assert_selection(self.selection(option, str(path), available=("T2",)), "T2")
                self.assertEqual(report["limits"], boundary["limits"])
        self.user.write_text('permissions = ["read"]\n[limits]\nmax_active = 1\nmax_depth = 1\n', encoding="utf-8")
        self.project.write_text('permissions = ["read", "write"]\n[limits]\nmax_active = 2\n', encoding="utf-8")
        report = self.assert_selection(self.selection(
            "--user-config", str(self.user), "--trusted-project-config", str(self.project),
            "--max-active", "3", "--permission", "read", "--permission", "write", available=("T2",),
        ), "T2")
        self.assertEqual(report["limits"], {"max_active": 1, "max_depth": 1})
        self.assertEqual(report["permissions"], ["read"])
        self.assert_stopped(
            self.selection("--permission", "write", role="reviewer", available=("R2",)), "delegation_unavailable",
        )

    def test_missing_or_invalid_policy_stops_without_lower_precedence_fallback(self):
        selected = ("T2", "T3")
        for contents in (
            '[roles.implementer]\ntier = "T0"\n',
            "[roles.implementer]\ntier = true\n",
            '[roles.implementer]\ntier = "T2"\nreasoning_effort = "high"\n',
            "[limits]\nmax_active = true\n",
            "[limits]\nmax_depth = -1\n",
            'permissions = ["fixture-unsupported-action"]\n',
        ):
            with self.subTest(contents=contents):
                self.user.write_text(contents, encoding="utf-8")
                self.assert_stopped(
                    self.selection("--user-config", str(self.user), available=selected), "invalid_configuration",
                )
        self.assert_stopped(self.selection(role="fixture-unknown-role", available=selected), "invalid_arguments")
        self.assert_stopped(self.selection("--max-depth", "0", available=selected), "delegation_unavailable")
        self.assert_stopped(self.selection("--no-permissions", available=selected), "delegation_unavailable")
        self.assert_stopped(self.selection(
            "--user-config", str(self.home / "missing.toml"), available=selected,
        ), "configuration_unavailable")
        for relative in (MODELS, POLICY):
            with self.subTest(relative=relative):
                original = self.bundle / relative
                backup = original.with_suffix(".backup")
                original.rename(backup)
                try:
                    self.assert_stopped(self.selection(available=selected), "configuration_unavailable")
                finally:
                    backup.rename(original)

    def test_rejects_duplicate_single_value_options(self):
        for path in (self.user, self.project):
            path.write_text('[roles.implementer]\ntier = "T2"\n', encoding="utf-8")
        cases = (
            ("--role", "tester"),
            ("--tier", "T1", "--tier", "T2"),
            ("--user-config", str(self.user), "--user-config", str(self.project)),
            ("--trusted-project-config", str(self.project), "--trusted-project-config", str(self.user)),
            ("--max-active", "1", "--max-active", "3"),
            ("--max-active", "3", "--max-active", "1"),
            ("--max-depth", "0", "--max-depth", "1"),
            ("--max-depth", "1", "--max-depth", "0"),
        )
        for args in cases:
            with self.subTest(args=args):
                self.assert_stopped(self.selection(*args, available=("T1", "T2")), "invalid_arguments")

    def test_unavailable_requires_confirmed_equivalent_fallback(self):
        self.assert_stopped(self.selection(), "invalid_arguments")
        self.assert_selection(self.selection(available=("T3",)), "T2", fallback="T3")
        self.assert_stopped(self.selection(available=("T1", "T4")), "model_unavailable")
        exact = self.assert_selection(
            self.selection("--tier", "S2", role="security-reviewer", available=("S1", "S2")), "S2", source="explicit",
        )
        self.assertEqual(exact["role"], "security-reviewer")
        self.assert_stopped(
            self.selection("--tier", "S2", role="security-reviewer", available=("S1",)), "model_unavailable",
        )

    def test_escalation_only_tier_requires_an_explicit_request(self):
        self.assert_selection(
            self.selection("--tier", "T4", role="analyst", available=("T4", "T5")), "T4", source="explicit",
        )
        self.assert_stopped(
            self.selection("--tier", "T4", role="analyst", available=("T5",)), "model_unavailable",
        )
        self.assert_selection(
            self.selection("--tier", "T5", role="analyst", available=("T5",)), "T5", source="explicit",
        )

    def test_equivalent_fallback_cannot_exceed_the_role_upper_bound(self):
        self.assert_selection(self.selection(role="security-reviewer", available=("S2",)), "S1", fallback="S2")
        path = self.bundle / POLICY
        restricted = '[roles.security-reviewer]\ntier = "S1"\ntiers = ["S1"]\npermissions = ["read"]\n\n'
        policy, count = re.subn(
            r"(?ms)^\[roles\.security-reviewer\]\n.*?(?=^\[|\Z)",
            restricted, path.read_text(encoding="utf-8"),
        )
        self.assertEqual(count, 1)
        path.write_text(policy, encoding="utf-8")
        self.assert_selection(self.selection(role="security-reviewer", available=("S1",)), "S1")
        self.assert_stopped(self.selection(role="security-reviewer", available=("S2",)), "model_unavailable")

    def test_trusted_project_path_must_be_canonical_regular_and_bounded(self):
        self.project.write_text('[roles.implementer]\ntier = "T3"\n', encoding="utf-8")
        link = self.work / "linked.toml"
        link.symlink_to(self.project)
        linked_parent = self.root / "linked directory"
        linked_parent.symlink_to(self.work, target_is_directory=True)
        pipe = self.work / "policy.fifo"
        os.mkfifo(pipe)
        oversized = self.work / "large.toml"
        oversized.write_bytes(b" " * (64 * 1024 + 1))
        for path in (
            self.project.name, self.work / ".." / "work" / self.project.name,
            link, linked_parent / self.project.name, self.work, pipe,
        ):
            with self.subTest(path=path):
                self.assert_stopped(self.selection(
                    "--trusted-project-config", str(path), "--tier", "T2", available=("T2", "T3"),
                ), "unsafe_configuration_path")
        self.assert_stopped(self.selection(
            "--trusted-project-config", str(oversized), available=("T2",),
        ), "configuration_too_large")
        self.project.write_bytes(self.project.read_bytes().ljust(64 * 1024))
        self.assert_selection(self.selection(
            "--trusted-project-config", str(self.project), available=("T3",),
        ), "T3", source="trusted_project")


class DelegationBudget(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="agentrc-budget-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.work = self.root / "work"
        self.source = self.work / "source"
        self.source.mkdir(parents=True)
        self.script = self.root / BUDGET_SCRIPT.name
        shutil.copyfile(ROOT / PLUGIN / BUDGET_SCRIPT, self.script)
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self.root),
            "CODEX_HOME": str(self.root / ".codex"),
            "TMPDIR": str(self.root),
            "XDG_CACHE_HOME": str(self.root / ".cache"),
            "XDG_CONFIG_HOME": str(self.root / ".config"),
            "XDG_DATA_HOME": str(self.root / ".local/share"),
            "XDG_STATE_HOME": str(self.root / ".local/state"),
        }

    def reservation(self, assignment, *, parent="root", role="implementer", mode="direct", writes=(), **fields):
        return {
            "type": "reserve", "id": assignment, "parent": parent, "role": role, "mode": mode,
            "permissions": ["read", "write"] if writes else ["read"],
            "read_paths": [str(self.work)], "write_paths": [str(path) for path in writes],
            "scope_enforced": True,
        } | fields

    def payload(self, events, next_event=None, **fields):
        request = {
            "limits": {"max_active": 3, "max_depth": 2},
            "root": {
                "permissions": ["read", "write"],
                "read_paths": [str(self.work)], "write_paths": [str(self.work)],
            },
            "expected_revision": len(events), "events": events,
        }
        if next_event is not None:
            request["next_event"] = next_event
        return request | fields

    def run_budget(self, payload):
        return subprocess.run(
            [sys.executable, "-I", str(self.script)], input=payload, cwd=self.work, env=self.env,
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    def assert_budget(self, events, next_event=None, *, reason=None, **fields):
        result = self.run_budget(json.dumps(self.payload(events, next_event, **fields)))
        self.assertEqual(result.returncode, 1 if reason else 0, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertIs(report["allowed"], reason is None)
        if reason:
            self.assertIn(reason, report["reasons"])
        else:
            self.assertEqual(report["reasons"], [])
            self.assertEqual(report["revision"], len(events) + (next_event is not None))
        return report

    def test_direct_and_proxy_share_depth_and_review_capacity(self):
        for mode in ("direct", "proxy"):
            with self.subTest(mode=mode):
                events = [self.reservation("child"), {"type": "start", "id": "child"}]
                grandchild = self.reservation("grandchild", parent="child", mode=mode, parent_write_paused=True)
                report = self.assert_budget(events, grandchild)
                self.assertEqual({entry["id"] for entry in report["active"]}, {"child", "grandchild"})
                entry, = (entry for entry in report["active"] if entry["id"] == "grandchild")
                self.assertEqual((entry["parent"], entry["mode"], entry["depth"]), ("child", mode, 2))
                self.assert_budget(events, grandchild, limits={"max_active": 3, "max_depth": 1}, reason="depth_limit")

                events.extend((grandchild, {"type": "start", "id": "grandchild"}))
                other_mode = "proxy" if mode == "direct" else "direct"
                self.assert_budget(events, self.reservation(
                    "sibling", parent="child", mode=other_mode, parent_write_paused=True,
                ), reason="review_slot_reserved")
                self.assert_budget(events, self.reservation(
                    "great-grandchild", parent="grandchild", role="reviewer", mode=other_mode,
                    parent_write_paused=True,
                ), reason="depth_limit")
                reviewer = self.reservation("review", role="reviewer")
                report = self.assert_budget(events, reviewer)
                self.assertEqual(len(report["active"]), 3)
                self.assert_budget(events + [reviewer], self.reservation(
                    "security", role="security-reviewer",
                ), reason="active_limit")

    def test_lower_environment_limits_require_serial_review(self):
        limits = {"max_active": 1, "max_depth": 1}
        worker = self.reservation("work")
        reviewer = self.reservation("review", role="reviewer")
        report = self.assert_budget([], worker, limits=limits)
        self.assertEqual(len(report["active"]), 1)
        self.assert_budget([worker], reviewer, limits=limits, reason="active_limit")
        release = {"type": "release", "id": "work", "confirmed": True, "outcome": "finished"}
        report = self.assert_budget([worker, {"type": "start", "id": "work"}, release], reviewer, limits=limits)
        self.assertEqual([entry["id"] for entry in report["active"]], ["review"])
        self.assert_budget([], reviewer, limits={"max_active": 0, "max_depth": 1}, reason="active_limit")

    def test_reservations_reject_overlapping_writes_but_allow_disjoint_work_and_review(self):
        events = [self.reservation("first", writes=(self.source,))]
        for path in (self.source, self.source / "main.py", self.work):
            with self.subTest(path=path):
                self.assert_budget(events, self.reservation("second", writes=(path,)), reason="write_overlap")
        for path in (self.work / "source-extra", self.work / "tests"):
            with self.subTest(path=path):
                self.assert_budget(events, self.reservation("second", writes=(path,)))
        self.assert_budget(events, self.reservation("review", role="reviewer"))

    def test_role_and_ancestor_permissions_are_required_for_both_launch_modes(self):
        self.assert_budget([], self.reservation("review", role="reviewer", writes=(self.source,)), reason="scope_escalation")
        self.assert_budget([], self.reservation("unprotected", scope_enforced=False), reason="scope_not_enforced")
        self.assert_budget([], self.reservation("outside", read_paths=[str(self.root)]), reason="scope_escalation")
        first = self.reservation("first", writes=(self.source,))
        started = {"type": "start", "id": "first"}
        for mode in ("direct", "proxy"):
            with self.subTest(mode=mode):
                grandchild = self.reservation(
                    "second", parent="first", mode=mode, writes=(self.source / "main.py",), parent_write_paused=True,
                )
                self.assert_budget([first, started], grandchild)
                self.assert_budget([first, started], grandchild | {"parent_write_paused": False}, reason="parent_write_not_paused")
                self.assert_budget([first, started], grandchild | {
                    "write_paths": [str(self.work / "unassigned.py")],
                }, reason="scope_escalation")
                self.assert_budget([self.reservation("first"), started], grandchild, reason="scope_escalation")
                self.assert_budget([self.reservation("first", role="analyst"), started], grandchild, reason="parent_role")
                self.assert_budget([first], grandchild, reason="parent_unavailable")

    def test_stopping_and_unconfirmed_termination_retain_reservation_until_release(self):
        events = [self.reservation("first", writes=(self.source,)), {"type": "start", "id": "first"}]
        report = self.assert_budget(events, {"type": "stop", "id": "first"})
        self.assertEqual([(row["id"], row["status"]) for row in report["active"]], [("first", "stopping")])
        events.append({"type": "stop", "id": "first"})
        release = {"type": "release", "id": "first", "confirmed": False, "outcome": "unfinished"}
        self.assert_budget(events, release, reason="termination_unconfirmed")
        other = self.reservation("other", writes=(self.source / "main.py",))
        self.assert_budget(events, other, reason="write_overlap")
        report = self.assert_budget(events)
        self.assertEqual([row["id"] for row in report["active"]], ["first"])

        events.append(release | {"confirmed": True})
        report = self.assert_budget(events)
        self.assertEqual(report["active"], [])
        self.assertEqual(report["unfinished"], ["first"])
        self.assert_budget(events, other)

    def test_failed_assignment_resumes_once_under_the_same_or_narrower_scope(self):
        failed = self.reservation("failed", writes=(self.source,))
        released = {"type": "release", "id": "failed", "confirmed": True, "outcome": "unfinished"}
        events = [failed, {"type": "start", "id": "failed"}, released]
        resume = self.reservation("resumed", writes=(self.source / "main.py",), resumes="failed")
        report = self.assert_budget(events, resume)
        self.assertEqual([row["id"] for row in report["active"]], ["resumed"])
        self.assertEqual(report["unfinished"], [])
        self.assert_budget(events, resume | {"write_paths": [str(self.work)]}, reason="scope_escalation")
        report = self.assert_budget(events + [resume])
        self.assertEqual([row["id"] for row in report["active"]], ["resumed"])
        self.assertEqual(report["unfinished"], [])

    def test_parent_resume_preserves_the_scope_of_unfinished_children(self):
        child_path = self.source / "a"
        child = self.reservation("child", parent="parent", writes=(child_path,), parent_write_paused=True)
        events = [
            self.reservation("parent", writes=(self.source,)),
            {"type": "start", "id": "parent"},
            child,
            {"type": "start", "id": "child"},
            {"type": "release", "id": "child", "confirmed": True, "outcome": "unfinished"},
            {"type": "release", "id": "parent", "confirmed": True, "outcome": "unfinished"},
        ]
        excluded = self.reservation("new-parent", writes=(self.source / "b",), resumes="parent")
        report = self.assert_budget(events, excluded, reason="unfinished_child_scope")
        self.assertEqual(report["revision"], len(events))
        self.assertEqual(report["active"], [])
        self.assertCountEqual(report["unfinished"], ["child", "parent"])

        included = self.reservation("new-parent", writes=(child_path,), resumes="parent")
        report = self.assert_budget(events, included)
        self.assertEqual(report["unfinished"], ["child"])
        events.extend((included, {"type": "start", "id": "new-parent"}))
        resumed_child = self.reservation(
            "new-child", parent="new-parent", writes=(child_path,), parent_write_paused=True, resumes="child",
        )
        report = self.assert_budget(events, resumed_child)
        self.assertEqual(report["unfinished"], [])
        events.extend((
            resumed_child,
            {"type": "start", "id": "new-child"},
            {"type": "release", "id": "new-child", "confirmed": True, "outcome": "finished"},
        ))
        finished = {"type": "release", "id": "new-parent", "confirmed": True, "outcome": "finished"}
        report = self.assert_budget(events, finished)
        self.assertEqual(report["active"], [])
        self.assertEqual(report["unfinished"], [])

    def test_stopping_parent_cannot_start_more_subtasks(self):
        events = [self.reservation("parent"), {"type": "start", "id": "parent"}]
        grandchild = self.reservation("child", parent="parent", mode="proxy", parent_write_paused=True)
        stopped = {"type": "stop", "id": "parent"}
        self.assert_budget(events + [stopped], grandchild, reason="parent_unavailable")
        report = self.assert_budget(events + [grandchild], stopped)
        self.assertEqual({row["id"] for row in report["active"]}, {"parent", "child"})

    def test_invalid_payload_and_stale_or_impossible_history_fail_closed(self):
        valid = json.dumps(self.payload([]))
        malformed = {
            "EOF": "", "empty object": "{}", "wrong root type": "[]", "truncated": valid[:-1],
            "duplicate key": valid[:-1] + ', "expected_revision": 0}',
            "boolean revision": json.dumps(self.payload([], expected_revision=True)),
            "negative limit": json.dumps(self.payload([], limits={"max_active": 3, "max_depth": -1})),
            "noncanonical path": json.dumps(self.payload([], self.reservation(
                "work", writes=(self.source / ".." / "unassigned.py",),
            ))),
        }
        for case, payload in malformed.items():
            with self.subTest(case=case):
                result = self.run_budget(payload)
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertEqual(result.stdout, "")
                self.assertIn("invalid_budget_input", result.stderr)

        worker = self.reservation("work")
        self.assert_budget([worker], expected_revision=0, reason="stale_revision")
        self.assert_budget([worker], worker, reason="duplicate_assignment")
        self.assert_budget([worker, worker], reason="invalid_history")
        self.assert_budget([{"type": "start", "id": "unknown"}], reason="invalid_history")


class StrategyEstimate(unittest.TestCase):
    @staticmethod
    def candidate(strategy, reason, *, execution=1, context=0, coordination=0, rework=0, waiting=0):
        return {
            "id": strategy, "strategy": strategy, "reason": reason, "confidence": "high",
            "cost": {
                "execution": execution, "context": context, "coordination": coordination,
                "rework": rework, "waiting": waiting,
            },
            "checks": dict.fromkeys(
                ("approval", "permissions", "quality", "verification", "review", "budget"), True,
            ),
        }

    @classmethod
    def local_request(cls):
        return {
            "phase": "initial",
            "factors": dict.fromkeys(
                ("complexity", "risk", "uncertainty", "scope", "parallelism", "context", "coordination", "rework"),
                "low",
            ),
            "candidates": [
                cls.candidate("direct", "Correct one boundary condition and arrange independent review."),
                cls.candidate("swarm", "Splitting the change adds a handoff.", context=1, coordination=1),
            ],
        }

    def run_estimate(self, payload):
        with tempfile.TemporaryDirectory(prefix="agentrc-estimate-") as directory:
            return estimate_request(ROOT / PLUGIN / ESTIMATE_SCRIPT, payload, cwd=directory, env={})

    def assert_estimate(self, payload, selected):
        result = self.run_estimate(payload)
        self.assertEqual(result.returncode, 0 if selected else 1, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertEqual(report["selected"], selected)
        self.assertEqual(report["phase"], payload["phase"])
        self.assertEqual(report["factors"], payload["factors"])
        self.assertTrue(report["selection_reason"])
        return report

    def test_local_work_keeps_direct_and_parallel_work_prefers_swarm(self):
        local = self.local_request()
        parallel = {
            "phase": "additional",
            "factors": local["factors"] | {"scope": "high", "parallelism": "high", "coordination": "medium"},
            "candidates": [
                self.candidate("direct", "Implement both independent parts in sequence.", execution=3, waiting=2),
                self.candidate("swarm", "Split at the fixed interface and keep independent review.", coordination=1),
            ],
        }
        for payload, selected, costs in ((local, "direct", [1, 3]), (parallel, "swarm", [5, 2])):
            with self.subTest(phase=payload["phase"]):
                report = self.assert_estimate(payload, selected)
                self.assertEqual(report["selection_reason"], "lowest_relative_cost")
                self.assertEqual([candidate["relative_cost"] for candidate in report["candidates"]], costs)
                for original, record in zip(payload["candidates"], report["candidates"], strict=True):
                    for field in ("strategy", "reason", "confidence"):
                        self.assertEqual(record[field], original[field])
                self.assertEqual(report["usage"]["status"], "not_provided")
                self.assertIsNone(report["usage"]["totals"])

    def test_redelegation_serializes_work_and_stops_if_review_remains_unavailable(self):
        request = self.local_request()
        request["phase"] = "redelegation"
        direct, swarm = request["candidates"]
        direct["cost"]["waiting"] = 3
        swarm["checks"]["budget"] = False
        report = self.assert_estimate(request, "direct")
        self.assertEqual(report["candidates"][1]["excluded_by"], ["budget"])
        self.assertIsNone(report["candidates"][1]["relative_cost"])
        self.assertIs(report["candidates"][0]["checks"]["review"], True)

        direct["checks"]["review"] = False
        stopped = self.assert_estimate(request, None)
        self.assertEqual(stopped["candidates"][0]["excluded_by"], ["review"])
        self.assertEqual(stopped["selection_reason"], "no_eligible_candidates")

    def test_lower_cost_does_not_override_prerequisites(self):
        for check in ("approval", "permissions", "quality", "verification"):
            with self.subTest(check=check):
                request = self.local_request()
                request["candidates"][0]["checks"][check] = False
                report = self.assert_estimate(request, "swarm")
                self.assertEqual(report["candidates"][0]["excluded_by"], [check])
                self.assertIsNone(report["candidates"][0]["relative_cost"])

    def test_equal_cost_uses_confidence_then_parent_order(self):
        request = self.local_request()
        direct, swarm = request["candidates"]
        swarm["cost"] = direct["cost"].copy()
        direct["confidence"] = "low"
        report = self.assert_estimate(request, "swarm")
        self.assertEqual(report["selection_reason"], "higher_confidence_at_equal_cost")

        direct["confidence"] = "high"
        report = self.assert_estimate(request, "direct")
        self.assertEqual(report["selection_reason"], "parent_order_at_equal_cost_and_confidence")

    def test_incomplete_or_invalid_evidence_cannot_choose_a_strategy(self):
        missing_factor = self.local_request()
        del missing_factor["factors"]["rework"]
        missing_review = self.local_request()
        del missing_review["candidates"][0]["checks"]["review"]
        invalid_cost = self.local_request()
        invalid_cost["candidates"][0]["cost"]["waiting"] = -1
        for label, request in (
            ("missing factor", missing_factor), ("missing review", missing_review), ("invalid cost", invalid_cost),
        ):
            with self.subTest(label=label):
                result = self.run_estimate(request)
                self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
                self.assertEqual(result.stdout, "")
                self.assertIn("invalid_estimate_input", result.stderr)


class Retrospective(unittest.TestCase):
    request = {
        "trigger": "completion",
        "category": "missing_procedure",
        "duplicate_check": "not_started",
        "submission": "not_attempted",
        "generalizable": True,
        "improvement_possible": True,
        "secret_suspected": False,
        "s2_required": False,
        "s2_passed": False,
        "destination_authorized": True,
        "search_authorized": True,
        "create_authorized": True,
        "duplicate_scope_confirmed": True,
        "draft_destination_confirmed": True,
    }

    def run_request(self, payload):
        with tempfile.TemporaryDirectory(prefix="agentrc-retrospective-") as directory:
            result = subprocess.run(
                [sys.executable, "-I", str(ROOT / PLUGIN / RETROSPECTIVE_SCRIPT)],
                input=payload, cwd=directory, env={}, capture_output=True, text=True,
                encoding="utf-8", timeout=10,
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
            return result

    def assert_action(self, expected, **changes):
        result = self.run_request(json.dumps(self.request | changes))
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        decision = json.loads(result.stdout)
        self.assertEqual(decision["action"], expected)
        self.assertTrue(decision["reason"])
        if expected in {"skip", "stop", "registered"}:
            self.assertIsNone(decision["candidate"])
        return decision["candidate"]

    def test_only_generalizable_improvements_proceed_to_search(self):
        for changes in (
            {"category": "none"}, {"generalizable": False}, {"improvement_possible": False},
        ):
            with self.subTest(changes=changes):
                self.assert_action("skip", **changes)
        for trigger in ("completion", "major_problem"):
            with self.subTest(trigger=trigger):
                self.assert_action("search", trigger=trigger)
        self.assert_action("stop", secret_suspected=True)
        self.assert_action("stop", duplicate_check="clear", secret_suspected=True)

    def test_issue_candidate_uses_the_same_anonymous_template_after_search(self):
        observations = {
            "repeated_failure": "実測では、同じ原因または同一条件で失敗を繰り返した。",
            "excessive_delegation": "実測では、既存の担当や有効な証拠で足りる範囲を重複して委譲した。",
            "missing_procedure": "実測では、必要な確認や判断の手順が欠け、作業の停止または手戻りが起きた。",
        }
        for category, observation in observations.items():
            with self.subTest(category=category):
                before = self.assert_action("search", category=category)
                after = self.assert_action("create", category=category, duplicate_check="clear")
                self.assertEqual(after, before)
                self.assertEqual(after["id"], category)
                self.assertEqual(after["search_query"], "is:issue")
                self.assertTrue(after["title"].strip())
                for field in ("分類", "再現条件", "期待と実測", "原因仮説", "改善案", "回帰条件"):
                    self.assertIn(field, after["body"])
                measurement = after["body"].split("## 期待と実測\n\n", 1)[1].split("\n\n", 1)[0]
                self.assertIn(observation, measurement)

    def test_permissions_and_duplicate_search_gate_creation(self):
        draft = self.assert_action("draft", duplicate_check="clear", create_authorized=False)
        self.assertEqual(draft, self.assert_action("search"))
        self.assert_action("stop", s2_required=True)
        self.assert_action("stop", duplicate_check="clear", s2_required=True)
        self.assert_action("create", duplicate_check="clear", s2_required=True, s2_passed=True)
        for outcome in ("duplicate", "incomplete", "failed"):
            with self.subTest(outcome=outcome):
                self.assert_action("stop", duplicate_check=outcome)
        for permission in ("destination_authorized", "search_authorized"):
            with self.subTest(permission=permission):
                self.assert_action("draft", **{permission: False})
        self.assert_action("stop", duplicate_check="clear", duplicate_scope_confirmed=False)
        self.assert_action("draft", duplicate_check="clear", draft_destination_confirmed=False)

    def test_send_result_prevents_duplicate_creation_when_resuming(self):
        self.assert_action("create", duplicate_check="clear")
        for submission, expected in (("failed", "stop"), ("unknown", "stop"), ("registered", "registered")):
            with self.subTest(submission=submission):
                self.assert_action(expected, duplicate_check="clear", submission=submission)
                self.assert_action(expected, duplicate_check="not_started", submission=submission)

    def test_invalid_input_does_not_echo_raw_data(self):
        marker = "fixture-private-workspace-marker"
        for payload in (
            "{", json.dumps(self.request | {"generalizable": "yes"}),
            json.dumps({key: value for key, value in self.request.items() if key != "secret_suspected"}),
            json.dumps(self.request)[:-1] + ', "secret_suspected": true}',
            json.dumps(self.request | {"duplicate_check": marker}),
            json.dumps(self.request | {"workspace_context": marker}),
        ):
            with self.subTest(payload=payload):
                result = self.run_request(payload)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("invalid_retrospective_input", result.stderr)
                self.assertNotIn(marker, result.stderr)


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

    def test_estimate_keeps_measured_zero_partial_usage_and_missing_usage_distinct(self):
        self.write_rollout("/root/tester", (15, 5, 2), None, resumed=True)
        partial = self.report("/root/tester")
        self.assertIsNone(partial["totals"])

        self.write_rollout("/root", (20, 5, 3), (20, 5, 3))
        measured = self.report()
        self.assertEqual(measured["totals"], {"uncached": 0, "cached": 0, "output": 0, "total": 0})
        self.assertIsNone(measured["rows"][0]["error"])

        self.write_rollout("/root", (20, 5, 3), None)
        missing = self.report()
        self.assertIsNone(missing["totals"])
        self.assertIsNone(missing["rows"][0]["total"])
        self.assertTrue(missing["rows"][0]["error"])
        for input_usage, status, counts, totals, subtotal in (
            (measured, "measured", (1, 0), measured["totals"], None),
            (partial, "partial", (1, 1), None, {"uncached": 15, "cached": 15, "output": 5, "total": 35}),
            (missing, "unavailable", (0, 1), None, None),
        ):
            with self.subTest(status=status):
                result = estimate_request(
                    ROOT / PLUGIN / ESTIMATE_SCRIPT, StrategyEstimate.local_request() | {"usage": input_usage},
                    cwd=self.fixtures, env={},
                )
                self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                decision = json.loads(result.stdout)
                self.assertEqual(decision["selected"], "direct")
                self.assertEqual(decision["usage"], {
                    "status": status, "since": input_usage["since"],
                    "measured_rows": counts[0], "missing_rows": counts[1],
                    "totals": totals, "measured_subtotal": subtotal,
                })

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


class PermissionLauncher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="agentrc-permissions-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "work"
        self.home = self.root / "home"
        self.test = self.work / "tests" / "assigned" / "test_example.py"
        self.marker = self.test.parent / "launched"
        self.test.parent.mkdir(parents=True)
        self.test.write_text("initial\n", encoding="utf-8")
        self.home.mkdir()
        self.env = {
            "PATH": os.defpath,
            "HOME": str(self.home),
            "CODEX_HOME": str(self.home / ".codex"),
            "TMPDIR": str(self.root),
        }
        self.launcher = ROOT / PLUGIN / PERMISSIONS_SCRIPT
        self.request = {"role": "reviewer", "target": str(self.work), "permissions": ["read"], "writes": []}

    def grant_for_tester(self, file):
        if sys.platform == "linux":
            return {"kind": "test", "type": "directory", "path": str(file.parent)}
        return {"kind": "test", "type": "file", "path": str(file)}

    def assert_stopped(self, payload, reason, *, codex=None):
        result = permissions_request(
            self.launcher, payload, self.marker, cwd=self.work, env=self.env, codex=codex,
        )
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertIn("agentrc permissions:", result.stderr)
        self.assertRegex(result.stderr, reason)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.test.read_text(encoding="utf-8"), "initial\n")
        self.assertFalse((self.home / ".codex").exists())

    def test_malformed_request_stops_before_launch(self):
        payload = "{"
        with self.assertRaises(json.JSONDecodeError) as error:
            json.loads(payload)
        self.assert_stopped(payload, re.escape(str(error.exception)))

    def test_unknown_roles_read_only_roles_and_role_inappropriate_grants_are_rejected(self):
        grant = self.grant_for_tester(self.test)
        for changes, reason in (
            ({"role": "unknown"}, r"(?i)role"),
            ({"permissions": ["read", "write"], "writes": [grant]}, r"(?i)read.only|role"),
            ({"role": "tester", "writes": [grant]}, r"(?i)write|permission"),
            ({"role": "implementer", "permissions": ["read", "write"], "writes": [grant]}, r"(?i)kind|role"),
        ):
            with self.subTest(changes=changes):
                self.assert_stopped(json.dumps(self.request | changes), reason)

    def test_rejects_an_assignment_outside_the_target_and_linked_assignment_paths(self):
        outside = self.root / "outside" / "test_other.py"
        outside.parent.mkdir()
        outside.write_text("outside\n", encoding="utf-8")
        alias = self.work / "alias"
        alias.symlink_to(outside.parent, target_is_directory=True)
        request = self.request | {"role": "tester", "permissions": ["read", "write"]}
        for file, reason in ((outside, r"(?i)outside|target"), (alias / outside.name, r"(?i)symbolic link")):
            with self.subTest(file=file):
                self.assert_stopped(json.dumps(request | {"writes": [self.grant_for_tester(file)]}), reason)
                self.assertEqual(outside.read_text(encoding="utf-8"), "outside\n")

    def test_rejects_preexisting_hard_links_in_assigned_paths(self):
        outside = self.root / "hardlink"
        os.link(self.test, outside)
        request = self.request | {
            "role": "tester", "permissions": ["read", "write"], "writes": [self.grant_for_tester(self.test)],
        }
        self.assert_stopped(json.dumps(request), r"(?i)multiple hard links")
        self.assertEqual(outside.read_text(encoding="utf-8"), "initial\n")

    def test_request_cannot_fall_back_when_codex_is_unavailable_or_wrong_version(self):
        self.assert_stopped(json.dumps(self.request), r"(?i)Codex", codex=self.root / "unavailable-codex")
        self.assert_stopped(json.dumps(self.request), r"(?i)Codex CLI version")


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

        model = tomllib.loads((installed / MODELS).read_text(encoding="utf-8"))["tiers"]["T2"]
        result = subprocess.run(
            [sys.executable, "-I", str(installed / POLICY_SCRIPT), "--role", "implementer",
             "--available", model["model"], model["reasoning_effort"]],
            cwd=self.work, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report["tier"], report["source"]), ("T2", "bundled"))

        instructions = (installed / ORCHESTRATE).read_text(encoding="utf-8")
        command, = re.findall(r'`python3 -I "(\$plugin_dir/[^"\n]*orchestration\.py)"', instructions)
        script = Path(command.replace("$plugin_dir", str(installed), 1))
        self.assertEqual(script.resolve(), installed / ORCHESTRATION_SCRIPT)
        shadow = self.work / ORCHESTRATION_SCRIPT
        shadow.parent.mkdir(parents=True)
        shadow.write_text("raise SystemExit('wrong orchestration.py')\n", encoding="utf-8")
        gate = orchestration_request(
            script, "complete", json.dumps(ORCHESTRATION_REQUIRED_STATE), cwd=self.work, env=self.env,
        )
        self.assertEqual(gate.returncode, 1, (gate.stdout, gate.stderr))
        decision = json.loads(gate.stdout)
        self.assertIs(decision["allowed"], False)
        self.assertIn("evidence", decision["reasons"])

        self.remove_plugin_and_marketplace()
        self.assertFalse(installed.exists())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), set())
        marketplaces = self.invoke("plugin", "marketplace", "list", "--json")
        self.assertEqual(marketplaces["marketplaces"], [])

    def test_installed_usage_ignores_same_named_work_files(self):
        installed = self.register_and_install()
        instructions = (installed / MODEL_SELECTION).read_text(encoding="utf-8")
        command, = re.findall(r'`python3 -I "(\$plugin_dir/[^"\n]*usage\.py)"', instructions)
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

    def test_installed_budget_uses_the_bundled_entrypoint(self):
        installed = self.register_and_install()
        instructions = (installed / BUDGET_POLICY).read_text(encoding="utf-8")
        self.assertIn(f'python3 -I "$plugin_dir/{BUDGET_SCRIPT.as_posix()}"', instructions)
        shadow = self.work / BUDGET_SCRIPT
        shadow.parent.mkdir(parents=True)
        shadow.write_text("raise SystemExit('wrong budget.py')\n", encoding="utf-8")
        scope = {"permissions": ["read"], "read_paths": [str(self.work)], "write_paths": []}
        payload = {
            "limits": {"max_active": 3, "max_depth": 2}, "root": scope, "expected_revision": 0, "events": [],
            "next_event": scope | {
                "type": "reserve", "id": "review", "parent": "root", "role": "reviewer", "mode": "direct",
                "scope_enforced": True,
            },
        }
        result = subprocess.run(
            [sys.executable, "-I", str(installed / BUDGET_SCRIPT)], input=json.dumps(payload),
            cwd=self.work, env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        report = json.loads(result.stdout)
        self.assertIs(report["allowed"], True)
        entry, = report["active"]
        self.assertEqual((entry["id"], entry["status"]), ("review", "reserved"))

    def test_installed_estimate_uses_the_bundled_entrypoint(self):
        installed = self.register_and_install()
        instructions = (installed / ESTIMATE).read_text(encoding="utf-8")
        command = re.search(r'python3 -I "(\$plugin_dir/[^"\n]*estimate\.py)"', instructions)
        self.assertIsNotNone(command)
        script = Path(command[1].replace("$plugin_dir", str(installed), 1))
        self.assertEqual(script.resolve(), installed / ESTIMATE_SCRIPT)
        shadow = self.work / ESTIMATE_SCRIPT
        shadow.parent.mkdir(parents=True)
        shadow.write_text("raise SystemExit('wrong estimate.py')\n", encoding="utf-8")
        result = estimate_request(
            script, StrategyEstimate.local_request(), cwd=self.work, env=self.env,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(json.loads(result.stdout)["selected"], "direct")

    def test_installed_retrospective_uses_the_bundled_entrypoint(self):
        installed = self.register_and_install()
        instructions = (installed / RETROSPECTIVE).read_text(encoding="utf-8")
        command = re.search(r'python3 -I "(\$plugin_dir/[^"\n]*retrospective\.py)"', instructions)
        self.assertIsNotNone(command)
        script = Path(command[1].replace("$plugin_dir", str(installed), 1))
        self.assertEqual(script.resolve(), installed / RETROSPECTIVE_SCRIPT)
        shadow = self.work / RETROSPECTIVE_SCRIPT
        shadow.parent.mkdir(parents=True)
        shadow.write_text("raise SystemExit('wrong retrospective.py')\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", str(script)], input=json.dumps(Retrospective.request), cwd=self.work,
            env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertEqual(json.loads(result.stdout)["action"], "search")

    def test_installed_permissions_uses_the_bundled_entrypoint(self):
        installed = self.register_and_install()
        instructions = (installed / OPERATIONS).read_text(encoding="utf-8")
        self.assertIn(f'python3 -I "$plugin_dir/{PERMISSIONS_SCRIPT.as_posix()}"', instructions)
        script = installed / PERMISSIONS_SCRIPT
        shadow = self.work / PERMISSIONS_SCRIPT
        shadow.parent.mkdir(parents=True)
        shadow.write_text("raise SystemExit('wrong permissions.py')\n", encoding="utf-8")
        marker = self.work / "started"
        stopped = permissions_request(script, "{", marker, cwd=self.work, env=self.env)
        self.assertEqual(stopped.returncode, 2, (stopped.stdout, stopped.stderr))
        self.assertIn("agentrc permissions:", stopped.stderr)
        self.assertFalse(marker.exists())

    def write_legacy_package(self):
        # 同じプラグインIDと旧パスの検証に必要な最小限のローカル配布物を作る。
        files = {
            MANIFEST: json.dumps({"name": "agentrc", "version": LEGACY_VERSION, "description": "Legacy layout"}),
            SWARM: "---\nname: swarm\ndescription: Legacy swarm\n---\n\nLegacy swarm\n",
            DOCSLIM: "---\nname: docslim\ndescription: Legacy docslim\n---\n\nLegacy docslim\n",
            SKILL_POLICIES[SWARM]: "policy:\n  allow_implicit_invocation: false\n",
            LEGACY_USAGE_SCRIPT: "# Legacy usage path\n",
        }
        for relative, content in files.items():
            path = self.source / PLUGIN / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def test_preserves_existing_assets_through_update_and_removal(self):
        config = self.target / "config.toml"
        settings = 'model = "fixture-model"\nmodel_reasoning_effort = "medium"\n'
        config.write_text(settings, encoding="utf-8")
        original_settings = tomllib.loads(settings)
        store = self.home / ".codex-retrospective"
        store.mkdir(mode=0o700)
        fixtures = {
            self.target / "agents/reviewer.toml": b'name = "reviewer"\n',
            self.target / "AGENTS.md": b"Personal project rules\n",
            self.target / "hooks.json": b'{"hooks":{}}\n',
            self.target / RETROSPECTIVE: (
                b"---\nname: retrospective\ndescription: Personal retrospective\n---\n\nOld personal skill\n"
            ),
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
        old_package = self.root / "old package"
        package.rename(new_package)
        self.write_legacy_package()
        previous = self.register_and_install()
        self.assertEqual(read_json(previous / MANIFEST)["version"], LEGACY_VERSION)
        self.assertTrue((previous / LEGACY_USAGE_SCRIPT).is_file())
        self.assertTrue((previous / SWARM).is_file())
        self.assertFalse((previous / ORCHESTRATE).exists())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), {"agentrc:docslim"})
        assert_assets_preserved("install legacy layout")

        saved_config = config.read_bytes()
        package.rename(old_package)
        new_package.rename(package)
        interrupted = self.install_plugin()
        self.assertNotEqual(interrupted, previous)
        # 模擬移行では設定の変更後、確認と旧環境の解除に進む前に中断する。
        candidate_config = config.read_text(encoding="utf-8").replace("fixture-model", "candidate-model")
        config.write_text(candidate_config, encoding="utf-8")
        self.assertEqual(tomllib.loads(config.read_text(encoding="utf-8"))["model"], "candidate-model")
        self.assertEqual(read_json(old_package / MANIFEST)["version"], LEGACY_VERSION)

        config.write_bytes(saved_config)
        self.assertEqual(config.read_bytes(), saved_config)
        package.rename(new_package)
        old_package.rename(package)
        restored = self.install_plugin()
        self.assertEqual(read_json(restored / MANIFEST)["version"], LEGACY_VERSION)
        self.assertEqual((restored / DOCSLIM).read_bytes(), (package / DOCSLIM).read_bytes())
        prompt = self.invoke("debug", "prompt-input", "READMEを整理してください。")
        self.assertEqual(self.visible_plugin_skills(prompt), {"agentrc:docslim"})
        legacy_ref = f"agentrc/{LEGACY_VERSION}/{DOCSLIM.as_posix()}"
        reference_line = re.compile(rf"(?m)^- agentrc:docslim: \(file: [^\n]+/{re.escape(legacy_ref)}\)$")
        self.assertTrue(
            any(
                reference_line.search(content.get("text", ""))
                for item in prompt if item.get("type") == "message"
                for content in item.get("content", [])
            ),
            "README向けのプロンプトに旧版のdocslimへの参照がありません",
        )
        assert_assets_preserved("restore after interruption")

        package.rename(old_package)
        new_package.rename(package)
        installed = self.install_plugin()
        self.assertNotEqual(installed, previous)
        self.assert_current_package_installed(installed)
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), {"agentrc:docslim"})
        assert_assets_preserved("update")

        self.assertEqual(self.install_plugin(), installed)
        self.assert_current_package_installed(installed)
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), {"agentrc:docslim"})
        assert_assets_preserved("repeat update")

        self.remove_plugin_and_marketplace()
        self.assertFalse(installed.exists())
        self.assertEqual(self.visible_plugin_skills(self.invoke("debug", "prompt-input")), set())
        assert_assets_preserved("remove")


if __name__ == "__main__":
    unittest.main(verbosity=2)
