"""GitHub APIに接続せず、リリースワークフローの公開条件を検証する。"""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
REPOSITORY = "fixture/agentrc"
BEFORE = "b" * 40
AFTER = "a" * 40
LATER = "c" * 40
TAG = "v0.7.0"
TAG_REF = f"refs/tags/{TAG}"
CONTENTS = "contents/plugins/agentrc/.codex-plugin/plugin.json?ref="
MATCHING = f"git/matching-refs/tags/{TAG}"
RELEASES = "releases?per_page=100"
MAIN = "git/ref/heads/main"
CREATE_TAG = "git/refs"
READ_TAG = f"git/ref/tags/{TAG}"
CREATE_RELEASE = "release create"


def job(workflow, name):
    match = re.search(rf"(?ms)^  {name}:\n(.*?)(?=^  [\w-]+:|\Z)", workflow)
    if match is None:
        raise AssertionError(f"Job not found: {name}")
    return match[1]


def stub_gh(arguments):
    endpoint = next((arg for arg in arguments if arg.startswith(f"repos/{REPOSITORY}/")), "")
    operation = endpoint.removeprefix(f"repos/{REPOSITORY}/")
    if arguments[:2] == ["release", "create"]:
        operation = CREATE_RELEASE

    log = Path("calls.jsonl")
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    with log.open("a") as stream:
        stream.write(json.dumps([operation, arguments]) + "\n")

    responses = json.loads(Path("responses.json").read_text())
    replies = responses.get(operation, [])
    index = sum(previous == operation for previous, _ in calls)
    if index >= len(replies):
        sys.exit(f"Unexpected gh call: {arguments}")
    if replies[index] is None:
        sys.exit(f"Simulated API failure: {operation}")
    print(json.dumps(replies[index]))


def ref(sha=AFTER, *, kind="commit", name=TAG_REF):
    return {"ref": name, "object": {"type": kind, "sha": sha}}


def release(tag, *, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


class ReleaseWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
        cls.bash = shutil.which("bash")
        cls.jq = shutil.which("jq")
        if not cls.bash or not cls.jq:
            raise RuntimeError("Release workflow tests require bash and jq")

    def run_job(self, name, responses, *, event="push", before=BEFORE, after=AFTER):
        scripts = re.findall(
            r"(?m)^        run: \|\n((?:^          .*\n|^\n)+)", job(self.workflow, name)
        )
        self.assertEqual(len(scripts), 1, name)
        with tempfile.TemporaryDirectory(prefix="agentrc-release-") as directory:
            root = Path(directory)
            binary = root / "bin"
            binary.mkdir()
            (binary / "jq").symlink_to(self.jq)
            gh = binary / "gh"
            gh.write_text('#!/bin/sh\nexec "$TEST_PYTHON" -I "$TEST_SCRIPT" --gh-stub "$@"\n')
            gh.chmod(0o700)
            output = root / "output"
            output.touch()
            (root / "calls.jsonl").touch()
            (root / "responses.json").write_text(json.dumps(responses))
            result = subprocess.run(
                [self.bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", textwrap.dedent(scripts[0])],
                cwd=root,
                env={
                    "HOME": directory,
                    "TMPDIR": directory,
                    "PATH": str(binary),
                    "TEST_PYTHON": sys.executable,
                    "TEST_SCRIPT": str(Path(__file__).resolve()),
                    "GITHUB_REPOSITORY": REPOSITORY,
                    "GITHUB_REF": "refs/heads/main",
                    "GITHUB_EVENT_NAME": event,
                    "GITHUB_SHA": after,
                    "GITHUB_OUTPUT": str(output),
                    "BEFORE_SHA": before,
                    "TAG": TAG,
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            calls = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
            self.assertNotIn("Unexpected gh call", result.stderr, result.stderr)
            return result, output.read_text(), calls

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_workflow_gates_publication_on_validation_of_both_os(self):
        plan = job(self.workflow, "plan")
        validate = job(self.workflow, "validate")
        publish = job(self.workflow, "publish")
        self.assertRegex(self.workflow, r"(?m)^on:\n  push:\n    branches: \[main\]\n  workflow_dispatch:$")
        for condition in ("github.ref == 'refs/heads/main'", "!github.event.deleted", "!github.event.forced"):
            self.assertIn(condition, plan)
        self.assertRegex(self.workflow, r"(?m)^permissions:\n  contents: read$")
        self.assertEqual(self.workflow.count("contents: write"), 1)
        self.assertRegex(publish, r"(?m)^    permissions:\n      contents: write$")
        self.assertRegex(validate, r"(?m)^    needs: plan$")
        self.assertRegex(validate, r"(?m)^    if: .*needs\.plan\.outputs\.tag")
        self.assertIn("uses: ./.github/workflows/validate.yml", validate)
        self.assertIn("include_macos: true", validate)
        self.assertRegex(publish, r"(?m)^    needs: \[(?:plan, validate|validate, plan)\]$")
        self.assertNotRegex(publish, r"(?m)^    if: .*\b(?:always|failure|cancelled)\(")
        validation_workflow = (WORKFLOWS / "validate.yml").read_text(encoding="utf-8")
        self.assertRegex(
            validation_workflow, r"(?m)^        os: .*inputs\.include_macos.*ubuntu-latest.*macos-latest"
        )

    def test_plan_proposes_only_a_new_version_or_a_manual_retry(self):
        for length in (40, 64):
            after = "a" * length
            for event, previous, expected in (
                ("push", "0.6.0", f"tag={TAG}\n"),
                ("push", "0.7.0", ""),
                ("workflow_dispatch", None, f"tag={TAG}\n"),
            ):
                with self.subTest(length=length, event=event, previous=previous):
                    responses = {CONTENTS + after: [{"version": "0.7.0"}]}
                    before = ""
                    if previous is not None:
                        before = "b" * length
                        responses[CONTENTS + before] = [{"version": previous}]
                    result, output, calls = self.run_job("plan", responses, event=event, before=before, after=after)
                    self.assert_success(result)
                    self.assertEqual(output, expected)
                    self.assertCountEqual([operation for operation, _ in calls], responses.keys())
                    for _, arguments in calls:
                        self.assertIn("Accept: application/vnd.github.raw+json", arguments)

    def test_plan_fails_closed(self):
        for previous, current in (
            ({"version": "0.10.0"}, {"version": "0.7.0"}),
            ({"version": "0.6.0"}, {"version": "00.7.0"}),
            ({"version": "0.6.0"}, {"version": "0.7.0\n"}),
            ({"version": "0.6.0"}, {"version": 7}),
            (None, {"version": "0.7.0"}),
        ):
            with self.subTest(previous=previous, current=current):
                responses = {CONTENTS + BEFORE: [previous], CONTENTS + AFTER: [current]}
                result, output, _ = self.run_job("plan", responses)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, "")

    def test_plan_rejects_invalid_commit_ids_before_api_calls(self):
        for before, after in (
            ("", AFTER),
            ("0" * 40, AFTER),
            ("0" * 64, "a" * 64),
            ("main", AFTER),
            ("g" * 40, AFTER),
            ("g" * 64, "a" * 64),
            (BEFORE, "a" * 64),
            ("b" * 64, AFTER),
            (BEFORE, "0" * 40),
            ("b" * 64, "0" * 64),
            ("b" * 41, "a" * 41),
            (BEFORE, "g" * 40),
            ("b" * 64, "g" * 64),
        ):
            with self.subTest(before=before, after=after):
                result, output, calls = self.run_job("plan", {}, before=before, after=after)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output, "")
                self.assertEqual(calls, [])

    def publish(self, *, tags=(), releases=((), ()), main_heads=(AFTER, AFTER), event="push", **replies):
        responses = {
            MATCHING: [list(tags)],
            RELEASES: [releases],
            MAIN: [ref(sha, name="refs/heads/main") for sha in main_heads],
            CREATE_TAG: [ref()],
            READ_TAG: [ref()],
            CREATE_RELEASE: [{"tag_name": TAG}],
        }
        responses.update({endpoint: [reply] for endpoint, reply in replies.items()})
        return self.run_job("publish", responses, event=event)

    def assert_official_release(self, calls):
        operation, arguments = calls[-1]
        self.assertEqual(operation, CREATE_RELEASE)
        self.assertEqual(arguments[:3], ["release", "create", TAG])
        self.assertCountEqual(
            arguments[3:], ["--repo", REPOSITORY, "--verify-tag", "--target", AFTER, "--generate-notes"]
        )

    def test_publish_creates_and_verifies_tag_before_official_release(self):
        result, _, calls = self.publish(
            tags=[ref(name=TAG_REF + "-test")],
            releases=[[release("v0.6.0")], [release("v0.8.0", prerelease=True)]],
        )
        self.assert_success(result)
        self.assertEqual(
            [operation for operation, _ in calls],
            [MATCHING, RELEASES, MAIN, CREATE_TAG, READ_TAG, MAIN, CREATE_RELEASE],
        )
        self.assertIn("--paginate", calls[1][1])
        self.assertIn("--slurp", calls[1][1])
        self.assertIn("POST", calls[3][1])
        self.assertIn(f"ref={TAG_REF}", calls[3][1])
        self.assertIn(f"sha={AFTER}", calls[3][1])
        self.assert_official_release(calls)

    def test_publish_stops_before_writing_on_conflict_or_lookup_failure(self):
        for scenario in (
            {"tags": [ref()]},
            {"tags": [ref(LATER)], "event": "workflow_dispatch", READ_TAG: ref(LATER)},
            {"tags": [ref(kind="tag")], "event": "workflow_dispatch", READ_TAG: ref(kind="tag")},
            {"releases": [[], [release(TAG, draft=True)]], "event": "workflow_dispatch", "tags": [ref()]},
            {"releases": [[], [release(TAG)]]},
            {"releases": [[], [release("v0.10.0")]]},
            {"releases": [[], [{"tag_name": "v0.6.0"}]]},
            {MATCHING: None},
            {RELEASES: None},
            {"main_heads": [LATER]},
        ):
            with self.subTest(scenario=scenario):
                result, _, calls = self.publish(**scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue({CREATE_TAG, CREATE_RELEASE}.isdisjoint(operation for operation, _ in calls))

    def test_publish_stops_if_tag_creation_fails_or_target_moves(self):
        for scenario in (
            {CREATE_TAG: None},
            {READ_TAG: ref(LATER)},
            {READ_TAG: None},
            {"main_heads": [AFTER, LATER]},
        ):
            with self.subTest(scenario=scenario):
                result, _, calls = self.publish(**scenario)
                self.assertNotEqual(result.returncode, 0)
                operations = [operation for operation, _ in calls]
                self.assertIn(CREATE_TAG, operations)
                self.assertNotIn(CREATE_RELEASE, operations)

    def test_manual_retry_verifies_and_reuses_the_original_tag(self):
        result, _, calls = self.publish(**{CREATE_RELEASE: None})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls[-1][0], CREATE_RELEASE)

        result, _, calls = self.publish(tags=[ref()], event="workflow_dispatch")
        self.assert_success(result)
        self.assertEqual(
            [operation for operation, _ in calls], [MATCHING, RELEASES, MAIN, READ_TAG, MAIN, CREATE_RELEASE]
        )
        self.assert_official_release(calls)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--gh-stub"]:
        stub_gh(sys.argv[2:])
    else:
        unittest.main(verbosity=2)
