"""一時HOMEで、委譲実績の記録と週次振り返りのCLIを検証する。"""

from datetime import date, timedelta
import json
import os
from pathlib import Path
import pwd
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).parent / "skills" / "retrospective" / "scripts" / "retrospective.py"
HOOK_GENERATOR = Path(__file__).parent / "retrospective_hooks.py"
COMPARISON = "依頼種別ごとの比較（先々週 → 先週）"
MODEL_SUMMARY = "依頼種別 / 役割 / モデル / 推論強度ごとの集計（表示期間全体）"


class Retrospective(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), f"CLIが見つかりません: {SCRIPT}")
        temporary_home = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_home.cleanup)
        self.home = Path(temporary_home.name).resolve()
        self.store = self.home / ".codex-retrospective"
        self.store.mkdir(mode=0o700)
        self.store.chmod(0o700)
        today = date.today()
        self.current_monday = today - timedelta(days=today.weekday())
        self.latest_monday = self.current_monday - timedelta(days=7)
        self.previous_monday = self.latest_monday - timedelta(days=7)

    def run_python(self, *arguments, success=True, stdin=None, test_home=None):
        result = subprocess.run(
            [sys.executable, "-I", *arguments],
            cwd=self.home,
            env=dict(os.environ, HOME=str(test_home or self.home)),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def invoke(self, *arguments, **options):
        return self.run_python(SCRIPT, *arguments, **options)

    def path(self, number):
        return self.store / f"{number:032x}.json"

    def record(self, number, *options, success=True):
        return self.invoke(
            "record",
            "--id", f"{number:032x}",
            "--kind", "implementation",
            "--outcome", "completed",
            "--agent", "implementer,gpt-6.2-sol,medium",
            *options,
            success=success,
        )

    def hook(self, action, event):
        result = self.invoke("hook", action, stdin=json.dumps(event))
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def stop_event(self, number=1, *options):
        fields = (
            "--id", f"{number:032x}", "--kind", "implementation", "--outcome", "completed",
            "--agent", "implementer,gpt-6.2-sol,medium", *options,
        )
        return {
            "hook_event_name": "Stop",
            "stop_hook_active": False,
            "last_assistant_message": f"fixture-private-summary\n\nretrospective:v1 {' '.join(fields)}",
            "session_id": "fixture-private-session",
        }

    def usage_event(self, request, token_usage=None, **fields):
        event = {
            "hook_event_name": "PostModelRequest",
            "session_id": "fixture-private-session",
            "thread_id": "fixture-private-thread",
            "request_id": request,
            "attempt_number": 1,
            "status": "completed",
            "model": "gpt-6.2-sol",
            "agent_type": "tester",
            "token_usage": token_usage,
            "transcript_path": "fixture-private-transcript",
        }
        event.update(fields)
        return event

    def usage_fixture(self, number, day, token_usage=None, **fields):
        before = set(self.store.iterdir())
        self.assertEqual(self.hook("usage", self.usage_event(f"fixture-request-{number}", token_usage, **fields)), {})
        paths = set(self.store.iterdir()) - before
        self.assertEqual(len(paths), 1)
        path = paths.pop()
        usage = json.loads(path.read_bytes())
        usage["date"] = day.isoformat()
        path.write_text(json.dumps(usage), encoding="utf-8")

    def hook_command(self, action, event):
        result = self.run_python(HOOK_GENERATOR, action)
        self.assertEqual(result.stderr, "")
        definition = json.loads(result.stdout)
        self.assertEqual(set(definition), {"hooks"})
        self.assertEqual(set(definition["hooks"]), {event})
        group, = definition["hooks"][event]
        handler, = group["hooks"]
        self.assertEqual(handler["type"], "command")
        executable, isolation, execute, source, argument = shlex.split(handler["command"])
        self.assertEqual((executable, isolation, execute, argument), ("/usr/bin/python3", "-I", "-c", action))
        return source

    def run_launcher(self, source, action, *, test_home=None):
        launcher = """\
import pwd
from types import SimpleNamespace
import sys
source, account_home, action = sys.argv[1:]
pwd.getpwuid = lambda uid: SimpleNamespace(pw_dir=account_home)
sys.argv[:] = [sys.argv[0], action]
exec(source)
"""
        result = self.run_python(
            "-c", launcher, source, self.home, action,
            stdin="fixture-private-event", test_home=test_home,
        )
        self.assertEqual(result.stderr, "")
        self.assertNotIn("fixture-private", result.stdout)
        return json.loads(result.stdout)

    def install_hook_stub(self):
        cli = self.home / ".codex" / "skills" / "retrospective" / "scripts" / "retrospective.py"
        cli.parent.mkdir(parents=True)
        cli.write_text("""\
import json
import os
from pathlib import Path
import sys
Path('observed.json').write_text(json.dumps([sys.argv[1:], os.environ['HOME'], sys.stdin.read()]))
print('{}')
""", encoding="utf-8")
        cli.chmod(0o600)
        return cli

    def fixture(self, number, day, *options):
        self.record(number, *options)
        path = self.path(number)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["date"] = day.isoformat()
        path.write_text(json.dumps(record), encoding="utf-8")

    def legacy_fixture(self, number, day):
        record = {
            "schema": 1,
            "id": f"{number:032x}",
            "date": day.isoformat(),
            "kind": "documentation",
            "outcome": "completed",
            "agents": [{"role": "tester", "model": "gpt-6-luna", "effort": "high"}],
            "revisions": 0,
            "escalation": "none",
            "verification": "passed",
            "review": "not-required",
            "cost_usd": "1.250000",
        }
        path = self.path(number)
        path.write_text(json.dumps(record), encoding="utf-8")
        path.chmod(0o600)
        return path.read_bytes()

    def weekly_reports(self):
        result = self.invoke("weekly")
        self.assertNotIn("改善候補", result.stdout)
        labels = [
            f"{label}（{start.isoformat()}〜{(start + timedelta(days=6)).isoformat()}）"
            for label, start in (("先週", self.latest_monday), ("先々週", self.previous_monday))
        ]
        _, after_latest = result.stdout.split(labels[0], 1)
        latest, after_previous = after_latest.split(labels[1], 1)
        previous, _, comparison = after_previous.partition(COMPARISON)
        return latest, previous, comparison, result.stderr

    def test_record_saves_allowlisted_fields_with_private_permissions(self):
        self.record(
            1,
            "--agent", "reviewer,gpt-6.3-astra,high",
            "--revisions", "0",
            "--escalation", "none",
            "--verification", "passed",
            "--review", "passed",
        )
        self.record(2)
        measured = json.loads(self.path(1).read_text(encoding="utf-8"))
        missing = json.loads(self.path(2).read_text(encoding="utf-8"))
        self.assertEqual(
            set(measured),
            {"schema", "id", "date", "kind", "outcome", "agents", "revisions",
             "escalation", "verification", "review"},
        )
        self.assertEqual(measured["id"], f"{1:032x}")
        self.assertEqual(measured["schema"], 2)
        self.assertEqual(measured["date"], date.today().isoformat())
        self.assertEqual(measured["kind"], "implementation")
        self.assertEqual(measured["outcome"], "completed")
        self.assertEqual(
            measured["agents"],
            [
                {"role": "implementer", "model": "gpt-6.2-sol", "effort": "medium"},
                {"role": "reviewer", "model": "gpt-6.3-astra", "effort": "high"},
            ],
        )
        self.assertEqual(measured["revisions"], 0)
        self.assertEqual(measured["escalation"], "none")
        self.assertEqual(measured["verification"], "passed")
        self.assertEqual(measured["review"], "passed")
        self.assertIsNone(missing["revisions"])
        self.assertNotIn("cost_usd", missing)
        for key in ("escalation", "verification", "review"):
            self.assertEqual(missing[key], "unknown")
        for path in (self.path(1), self.path(2)):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_bad_inputs_do_not_create_records(self):
        for options in (
            ("--id", "42"),
            ("--kind", "fixture-private-note"),
            ("--agent", "implementer,fixture-private-model,medium"),
            ("--agent", "tester,gpt-6-luna"),
            ("--revisions", "-1"),
            ("--cost-usd", "0"),
            ("--notes", "fixture-private-note"),
        ):
            with self.subTest(options=options):
                self.record(1, *options, success=False)
                self.assertEqual(list(self.store.iterdir()), [])

    def test_duplicate_id_preserves_original_bytes(self):
        self.record(1, "--revisions", "0")
        original = self.path(1).read_bytes()
        self.record(1, "--revisions", "4", success=False)
        self.assertEqual(self.path(1).read_bytes(), original)
        self.assertEqual(list(self.store.iterdir()), [self.path(1)])

    def test_stop_records_declared_delegation_once(self):
        event = self.stop_event(
            1, "--agent", "implementer,gpt-6.2-sol,medium", "--agent", "tester,gpt-6-luna,high",
            "--revisions", "0",
        )
        self.assertEqual(self.hook("stop", event), {})
        path = self.path(1)
        original = path.read_bytes()
        self.assertEqual(json.loads(original)["agents"], [
            {"role": "implementer", "model": "gpt-6.2-sol", "effort": "medium"},
            {"role": "implementer", "model": "gpt-6.2-sol", "effort": "medium"},
            {"role": "tester", "model": "gpt-6-luna", "effort": "high"},
        ])
        self.assertEqual(json.loads(original)["revisions"], 0)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn(b"fixture-private", original)
        self.assertEqual(self.hook("stop", event), {})
        self.assertEqual(self.hook("stop", self.stop_event(1, "--revisions", "7")), {})
        self.assertEqual(list(self.store.iterdir()), [path])
        self.assertEqual(path.read_bytes(), original)

    def test_stop_ignores_missing_nonterminal_and_recursive_markers(self):
        event = self.stop_event()
        message = event["last_assistant_message"]
        for changes in (
            {"hook_event_name": "PostModelRequest"},
            {"stop_hook_active": True},
            {"last_assistant_message": "fixture-private-summary"},
            {"last_assistant_message": f"{message}\nfixture-private-footer"},
            {"last_assistant_message": f"{message}\n```"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.hook("stop", dict(event, **changes)), {})
                self.assertEqual(list(self.store.iterdir()), [])

    def test_stop_records_delegated_request_that_ended_incomplete(self):
        event = self.stop_event()
        event["last_assistant_message"] = event["last_assistant_message"].replace(
            "--outcome completed", "--outcome incomplete",
        )

        self.assertEqual(self.hook("stop", event), {})
        self.assertEqual(json.loads(self.path(1).read_bytes())["outcome"], "incomplete")

    def test_stop_rejects_invalid_record_marks_with_private_warning(self):
        missing_agent = self.stop_event()
        missing_agent["last_assistant_message"], _, _ = missing_agent["last_assistant_message"].partition(" --agent")
        for event in (
            missing_agent,
            self.stop_event(1, "--kind", "documentation"),
            self.stop_event(1, "--notes", "fixture-private-note"),
        ):
            with self.subTest(event=event):
                result = self.hook("stop", event)
                self.assertEqual(set(result), {"systemMessage"})
                self.assertIsInstance(result["systemMessage"], str)
                self.assertNotIn("fixture-private", result["systemMessage"])
                self.assertEqual(list(self.store.iterdir()), [])

    def test_usage_counts_retries_once_and_preserves_reported_tokens(self):
        measured = {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 25, "total_tokens": 130}
        event = self.usage_event("fixture-private-request", measured)
        self.assertEqual(self.hook("usage", event), {})
        files = list(self.store.iterdir())
        self.assertEqual(len(files), 1)
        path = files[0]
        self.assertRegex(path.name, r"^usage-[0-9a-f]{64}\.json$")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        original = path.read_bytes()
        record = json.loads(original)
        self.assertEqual(set(record), {"schema", "id", "date", "role", "model", "status", "token_usage"})
        self.assertEqual(record["token_usage"], measured)
        self.assertEqual(record["role"], "tester")
        self.assertNotIn(b"fixture-private", original)

        self.assertEqual(self.hook("usage", event), {})
        self.assertEqual(self.hook("usage", dict(event, token_usage=None)), {})
        self.assertEqual(list(self.store.iterdir()), [path])
        self.assertEqual(path.read_bytes(), original)

        for changes in (
            {"attempt_number": 2, "status": "failed", "model": "fixture-private-model", "agent_type": None},
            {"thread_id": "fixture-private-other-thread", "status": "cancelled"},
            {"session_id": "fixture-private-other-session"},
        ):
            self.assertEqual(self.hook("usage", dict(event, **changes)), {})
        payloads = [file.read_bytes() for file in self.store.iterdir()]
        self.assertEqual(len(payloads), 4)
        self.assertNotIn(b"fixture-private", b"".join(payloads))
        records = [json.loads(payload) for payload in payloads]
        self.assertCountEqual([record["status"] for record in records], ["completed", "completed", "failed", "cancelled"])
        failed, = [record for record in records if record["status"] == "failed"]
        self.assertEqual((failed["role"], failed["model"]), ("unknown", "other"))
        self.assertEqual(path.read_bytes(), original)

    def test_hooks_warn_and_preserve_invalid_existing_records(self):
        events = (("stop", self.stop_event()), ("usage", self.usage_event("fixture-private-request")))
        for action, event in events:
            self.assertEqual(self.hook(action, event), {})
            path, = self.store.iterdir()
            original = path.read_bytes()
            with self.subTest(action=action, conflict="valid replay"):
                self.assertEqual(self.hook(action, event), {})
                self.assertEqual(path.read_bytes(), original)

            target = self.home / f"{action}-record.json"
            path.rename(target)
            for conflict in ("damaged JSON", "symbolic link", "hard link"):
                if conflict == "damaged JSON":
                    path.write_bytes(b"fixture-private-damaged-json")
                    path.chmod(0o600)
                elif conflict == "symbolic link":
                    path.symlink_to(target)
                else:
                    os.link(target, path)
                before = path.lstat()
                contents = path.read_bytes()
                with self.subTest(action=action, conflict=conflict):
                    result = self.hook(action, event)
                    self.assertEqual(result, {"systemMessage": "レトロスペクティブのフック記録に失敗しました。"})
                    self.assertEqual(list(self.store.iterdir()), [path])
                    after = path.lstat()
                    self.assertEqual((after.st_ino, after.st_mode, after.st_nlink),
                                     (before.st_ino, before.st_mode, before.st_nlink))
                    self.assertEqual(path.read_bytes(), contents)
                    self.assertEqual(target.read_bytes(), original)
                path.unlink()

    def test_usage_rejects_invalid_measurements_without_exposing_payloads(self):
        for tokens in (
            {"input_tokens": -1},
            {"input_tokens": 2**63},
            {"input_tokens": True},
            {"output_tokens": "fixture-private-note"},
            {"input_tokens": 5, "cached_input_tokens": 6},
        ):
            with self.subTest(tokens=tokens):
                result = self.hook("usage", self.usage_event("fixture-private-request", tokens))
                self.assertEqual(set(result), {"systemMessage"})
                self.assertNotIn("fixture-private", result["systemMessage"])
                self.assertEqual(list(self.store.iterdir()), [])

        highest = 2**63 - 1
        self.assertEqual(self.hook("usage", self.usage_event("maximum", {"total_tokens": highest})), {})
        path, = self.store.iterdir()
        self.assertEqual(json.loads(path.read_bytes())["token_usage"]["total_tokens"], highest)

    def test_usage_accepts_only_positive_u32_attempt_numbers(self):
        for count in (0, -1, True, 2**32):
            with self.subTest(count=count):
                result = self.hook("usage", self.usage_event("fixture-request", attempt_number=count))
                self.assertEqual(set(result), {"systemMessage"})
                self.assertEqual(list(self.store.iterdir()), [])

        self.assertEqual(self.hook("usage", self.usage_event("fixture-request", attempt_number=2**32 - 1)), {})
        path, = self.store.iterdir()
        self.assertTrue(path.name.startswith("usage-"))

    def test_generated_hooks_route_only_the_selected_event_and_honor_stop_switch(self):
        self.install_hook_stub()
        observed = self.home / "observed.json"
        stop = self.hook_command("stop", "Stop")
        usage = self.hook_command("usage", "PostModelRequest")

        self.assertEqual(self.run_launcher(stop, "stop"), {})
        self.assertFalse(observed.exists())
        self.assertEqual(self.run_launcher(usage, "usage"), {})
        self.assertEqual(json.loads(observed.read_bytes()), [["hook", "usage"], str(self.home), "fixture-private-event"])
        observed.unlink()
        (self.store / "stop.enabled").touch(mode=0o600)
        self.assertEqual(self.run_launcher(stop, "stop"), {})
        self.assertEqual(json.loads(observed.read_bytes()), [["hook", "stop"], str(self.home), "fixture-private-event"])

    def test_generated_hook_rejects_unsafe_local_installation(self):
        cli = self.install_hook_stub()
        source = self.hook_command("stop", "Stop")
        marker = self.store / "stop.enabled"
        marker.touch(mode=0o600)
        observed = self.home / "observed.json"

        def assert_rejected(test_home=None):
            self.assertEqual(set(self.run_launcher(source, "stop", test_home=test_home)), {"systemMessage"})
            self.assertFalse(observed.exists())

        assert_rejected(self.home / "other")
        for path, unsafe_mode, private_mode in ((cli, 0o644, 0o600), (self.store, 0o755, 0o700), (marker, 0o644, 0o600)):
            with self.subTest(path=path.name):
                path.chmod(unsafe_mode)
                assert_rejected()
                path.chmod(private_mode)

        hard_link = self.home / "fixture-cli-hard-link"
        os.link(cli, hard_link)
        assert_rejected()
        hard_link.unlink()

        target = cli.with_suffix(".target")
        cli.rename(target)
        cli.symlink_to(target)
        assert_rejected()

    def test_generated_hook_suppresses_unexpected_child_output(self):
        cli = self.install_hook_stub()
        cli.write_text(
            "import sys\nprint('fixture-private-child-output')\nprint('fixture-private-child-error', file=sys.stderr)\n",
            encoding="utf-8",
        )
        usage = self.hook_command("usage", "PostModelRequest")

        self.assertEqual(set(self.run_launcher(usage, "usage")), {"systemMessage"})

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACL check")
    def test_generated_hook_rejects_mac_acl_on_private_cli(self):
        cli = self.install_hook_stub()
        username = pwd.getpwuid(os.geteuid()).pw_name
        subprocess.run(["/bin/chmod", "+a", f"user:{username} allow write", cli], check=True, timeout=5)
        self.assertEqual(stat.S_IMODE(cli.stat().st_mode), 0o600)
        usage = self.hook_command("usage", "PostModelRequest")

        self.assertEqual(set(self.run_launcher(usage, "usage")), {"systemMessage"})
        self.assertFalse((self.home / "observed.json").exists())

    def test_weekly_usage_distinguishes_zero_missing_and_cached_input(self):
        measured = {"input_tokens": 100, "cached_input_tokens": 40, "output_tokens": 25, "total_tokens": 125}
        zero = dict.fromkeys(measured, 0)
        self.usage_fixture(1, self.latest_monday, measured)
        self.usage_fixture(2, self.latest_monday, zero)
        self.usage_fixture(3, self.latest_monday)
        self.usage_fixture(4, self.latest_monday, {"output_tokens": 0}, thread_id="fixture-private-session")
        self.usage_fixture(5, self.previous_monday, {"cached_input_tokens": 0})
        self.usage_fixture(6, self.previous_monday - timedelta(days=1), measured)
        self.usage_fixture(7, self.current_monday, measured)

        latest, previous, _, warnings = self.weekly_reports()

        self.assertEqual(warnings, "")
        self.assertIn("モデル要求試行 4 件", latest)
        self.assertIn("有効な記録はありません。", latest)
        self.assertIn("入力トークン 実測 2/4 件、合計 100", latest)
        self.assertIn("キャッシュ済み入力トークン（入力の内数） 実測 2/4 件、合計 40", latest)
        self.assertIn("出力トークン 実測 3/4 件、合計 25", latest)
        self.assertIn("総トークン 実測 2/4 件、合計 125", latest)
        self.assertIn("モデル要求試行 1 件", previous)
        self.assertIn("入力トークン 実測 0/1 件、未測定", previous)
        self.assertIn("キャッシュ済み入力トークン（入力の内数） 実測 1/1 件、合計 0", previous)
        self.assertIn("総トークン 実測 0/1 件、未測定", previous)

        detailed = self.invoke("weekly", "--by-model")
        _, details = detailed.stdout.split("役割 / モデルごとのトークン使用量（表示期間全体）", 1)
        self.assertIn("tester / gpt-6.2-sol\nモデル要求試行 4 件", details)
        self.assertIn("parent / gpt-6.2-sol\nモデル要求試行 1 件", details)
        self.assertEqual(detailed.stderr, "")

    def test_missing_shared_and_symlink_stores_are_rejected(self):
        self.store.rmdir()
        self.record(1, success=False)
        self.invoke("weekly", success=False)
        self.assertFalse(self.store.exists())

        self.store.mkdir(mode=0o755)
        self.store.chmod(0o755)
        self.record(1, success=False)
        self.invoke("weekly", success=False)
        self.assertEqual(list(self.store.iterdir()), [])

        self.store.rmdir()
        other = self.home / "other"
        other.mkdir(mode=0o700)
        self.store.symlink_to(other, target_is_directory=True)
        self.record(1, success=False)
        self.invoke("weekly", success=False)
        self.assertEqual(list(other.iterdir()), [])

    def test_weekly_boundaries_exclude_current_week_and_keep_empty_week(self):
        self.fixture(1, self.latest_monday - timedelta(days=1), "--outcome", "incomplete")
        self.fixture(2, self.latest_monday)
        self.fixture(3, self.current_monday - timedelta(days=1))
        self.fixture(4, self.current_monday)
        self.fixture(5, self.previous_monday - timedelta(days=1))

        latest, previous, comparison, warnings = self.weekly_reports()
        self.assertIn("依頼 2 件、完了 2/2、起動 2 回", latest)
        self.assertIn("依頼 1 件、完了 0/1、起動 1 回", previous)
        self.assertIn("implementation 品質 1/1 → 判定可能な記録なし", comparison)
        oldest = self.previous_monday - timedelta(days=7)
        self.assertNotIn(oldest.isoformat(), latest + previous + comparison)
        self.assertEqual(warnings, "")

        self.path(1).unlink()
        latest, previous, _, warnings = self.weekly_reports()
        self.assertIn("依頼 2 件、完了 2/2、起動 2 回", latest)
        self.assertIn("有効な記録はありません。", previous)
        self.assertEqual(warnings, "")

    def test_weekly_accepts_legacy_records_without_reporting_cost(self):
        original = self.legacy_fixture(1, self.latest_monday)

        latest, _, comparison, warnings = self.weekly_reports()

        self.assertIn("依頼 1 件、完了 1/1、起動 1 回", latest)
        self.assertIn("依頼種別 documentation 1", latest)
        self.assertIn("tester / gpt-6-luna / high 1", latest)
        self.assertIn("主要項目に欠測がある依頼 記録なし → 0/1", comparison)
        self.assertNotIn("費用", latest + comparison)
        self.assertNotIn("1.25", latest + comparison)
        self.assertEqual(warnings, "")
        self.assertEqual(self.path(1).read_bytes(), original)

    def test_weekly_four_weeks_include_older_counts_and_keep_latest_comparison(self):
        oldest = self.current_monday - timedelta(weeks=4)
        self.fixture(1, self.current_monday, "--kind", "operations")
        self.fixture(2, self.latest_monday, "--kind", "implementation")
        self.fixture(3, self.previous_monday, "--kind", "implementation", "--outcome", "incomplete")
        self.fixture(4, oldest, "--kind", "documentation", "--revisions", "0",
                     "--agent", "reviewer,gpt-6.3-astra,high")
        self.fixture(5, oldest + timedelta(days=6), "--kind", "documentation")
        self.fixture(6, oldest - timedelta(days=1), "--kind", "investigation")

        result = self.invoke("weekly", "--weeks", "4")

        self.assertEqual(result.stderr, "")
        self.assertNotIn("改善候補", result.stdout)
        report, comparison = result.stdout.split(COMPARISON, 1)
        headings = []
        for weeks_ago in range(1, 5):
            monday = self.current_monday - timedelta(weeks=weeks_ago)
            sunday = monday + timedelta(days=6)
            headings.append(report.index(f"（{monday}〜{sunday}）"))
        self.assertEqual(headings, sorted(headings))
        self.assertIn("有効な記録はありません。", report[headings[2]:headings[3]])
        oldest_week = report[headings[3]:]
        self.assertIn("依頼 2 件、完了 2/2、起動 3 回", oldest_week)
        self.assertIn("依頼種別 documentation 2", oldest_week)
        self.assertIn("implementer / gpt-6.2-sol / medium 2", oldest_week)
        self.assertIn("reviewer / gpt-6.3-astra / high 1", oldest_week)
        self.assertNotIn("費用", oldest_week)
        self.assertNotIn("operations", report)
        self.assertNotIn("investigation", report)
        self.assertIn("implementation 品質 1/1 → 判定可能な記録なし", comparison)
        self.assertNotIn("documentation", comparison)

    def test_weekly_rejects_invalid_week_counts_and_accepts_limits(self):
        for value in ("1", "13", "2.5", "four"):
            with self.subTest(weeks=value):
                result = self.invoke("weekly", "--weeks", value, success=False)
                self.assertEqual(result.stdout, "")
                self.assertNotEqual(result.stderr, "")
        two_weeks = self.invoke("weekly", "--weeks", "2")
        self.assertEqual(two_weeks.stdout, self.invoke("weekly").stdout)
        twelve_weeks = self.invoke("weekly", "--weeks", "12")
        monday = self.current_monday - timedelta(weeks=12)
        sunday = monday + timedelta(days=6)
        self.assertIn(f"（{monday}〜{sunday}）", twelve_weeks.stdout)
        self.assertEqual(twelve_weeks.stderr, "")
        self.assertEqual(list(self.store.iterdir()), [])

    def test_weekly_model_summary_groups_requests_across_displayed_weeks(self):
        self.fixture(1, self.latest_monday, "--revisions", "0", "--escalation", "none",
                     "--agent", "implementer,gpt-6.2-sol,medium",
                     "--agent", "reviewer,gpt-6.3-astra,high")
        self.fixture(2, self.current_monday - timedelta(weeks=4), "--revisions", "1",
                     "--verification", "failed")
        self.fixture(3, self.previous_monday, "--kind", "documentation",
                     "--agent", "implementer,gpt-6.2-sol,high")
        self.fixture(4, self.current_monday - timedelta(weeks=4, days=1),
                     "--agent", "tester,gpt-6-luna,high")

        ordinary = self.invoke("weekly", "--weeks", "4")
        self.assertNotIn(MODEL_SUMMARY, ordinary.stdout)
        self.assertIn("起動 3 回", ordinary.stdout)
        result = self.invoke("weekly", "--weeks", "4", "--by-model")
        self.assertEqual(result.stderr, "")
        _, model_summary = result.stdout.split(MODEL_SUMMARY, 1)
        self.assertIn("implementation / implementer / gpt-6.2-sol / medium 依頼 2 件、"
                      "品質 1/1（判定不可 1 件）、修正・上位移行 1/2（判定不可 0 件）", model_summary)
        self.assertIn("implementation / reviewer / gpt-6.3-astra / high 依頼 1 件、"
                      "品質 判定可能な記録なし（判定不可 1 件）、"
                      "修正・上位移行 0/1（判定不可 0 件）", model_summary)
        self.assertIn("documentation / implementer / gpt-6.2-sol / medium 依頼 1 件", model_summary)
        self.assertIn("documentation / implementer / gpt-6.2-sol / high 依頼 1 件", model_summary)
        self.assertNotIn("tester", model_summary)
        self.assertNotIn("改善候補", result.stdout)

    def test_weekly_model_summary_handles_empty_weeks(self):
        result = self.invoke("weekly", "--by-model")
        _, model_summary = result.stdout.split(MODEL_SUMMARY, 1)
        self.assertIn("有効な記録はありません。", model_summary)
        self.assertEqual(result.stderr, "")

    def test_weekly_preserves_measured_zero_and_missing(self):
        self.fixture(1, self.latest_monday, "--revisions", "0")
        self.fixture(2, self.latest_monday)
        self.fixture(3, self.previous_monday)

        latest, previous, comparison, warnings = self.weekly_reports()
        self.assertIn("修正回数 記録 1/2 件、うち修正あり 0/1 件、合計 0 回", latest)
        self.assertIn("修正回数 記録 0/1 件", previous)
        self.assertNotIn("合計 0 回", previous)
        self.assertIn("主要項目に欠測がある依頼 1/1 → 2/2", comparison)
        self.assertEqual(warnings, "")

    def test_weekly_warns_about_corrupt_and_unsafe_files_and_preserves_valid_records(self):
        self.fixture(1, self.latest_monday)
        secret = "fixture-private-content"
        invalid_json = self.path(2)
        invalid_json.write_text(secret, encoding="utf-8")
        invalid_json.chmod(0o600)

        self.fixture(3, self.latest_monday)
        self.path(3).chmod(0o644)

        self.path(4).symlink_to(self.path(1))

        self.fixture(5, self.latest_monday)
        invalid_record = json.loads(self.path(5).read_text(encoding="utf-8"))
        invalid_record["notes"] = secret
        self.path(5).write_text(json.dumps(invalid_record), encoding="utf-8")

        latest, previous, comparison, warnings = self.weekly_reports()
        self.assertIn("依頼 1 件、完了 1/1、起動 1 回", latest)
        self.assertIn("有効な記録はありません。", previous)
        self.assertIn("警告 不正または読み取れない記録 4 件を集計から除外しました。", warnings)
        self.assertNotIn(secret, latest + previous + comparison + warnings)
        self.assertEqual(invalid_json.read_text(encoding="utf-8"), secret)

    def test_empty_weekly_report_keeps_settings(self):
        codex_home = self.home / ".codex"
        codex_home.mkdir()
        config = codex_home / "config.toml"
        original = b'model = "gpt-6.2-sol"\n'
        config.write_bytes(original)

        latest, previous, comparison, warnings = self.weekly_reports()
        self.assertIn("有効な記録はありません。", latest)
        self.assertIn("有効な記録はありません。", previous)
        self.assertEqual(comparison, "")
        self.assertEqual(warnings, "")
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(list(codex_home.iterdir()), [config])
        self.assertEqual(list(self.store.iterdir()), [])

    def test_complete_record_has_no_missing_required_data(self):
        self.fixture(
            1,
            self.latest_monday,
            "--revisions", "0",
            "--escalation", "none",
            "--verification", "passed",
            "--review", "passed",
        )

        latest, _, comparison, warnings = self.weekly_reports()
        self.assertIn("主要項目に欠測がある依頼 0/1", latest)
        self.assertIn("主要項目に欠測がある依頼 記録なし → 0/1", comparison)
        self.assertEqual(warnings, "")

    def test_failed_validation_and_rework_are_counted_in_weekly_comparison(self):
        self.fixture(
            1,
            self.latest_monday,
            "--revisions", "2",
            "--escalation", "none",
            "--verification", "failed",
            "--review", "passed",
        )
        self.fixture(
            2,
            self.latest_monday,
            "--revisions", "1",
            "--escalation", "complexity",
            "--verification", "passed",
            "--review", "passed",
        )
        self.fixture(
            3,
            self.previous_monday,
            "--revisions", "0",
            "--escalation", "none",
            "--verification", "passed",
            "--review", "passed",
        )

        latest, _, comparison, warnings = self.weekly_reports()
        self.assertIn("検証 failed 1、passed 1", latest)
        self.assertIn("上位移行理由 complexity 1、none 1", latest)
        self.assertIn("implementation 品質 0/1 → 1/2、修正・上位移行 0/1 → 2/2", comparison)
        self.assertIn("主要項目に欠測がある依頼 0/1 → 0/2", comparison)
        self.assertEqual(warnings, "")

    def test_weekly_compares_each_kind_in_chronological_order(self):
        for number, (day, kind, revisions) in enumerate(
            (
                (self.previous_monday, "implementation", "0"),
                (self.latest_monday, "implementation", "1"),
                (self.previous_monday, "documentation", "1"),
                (self.latest_monday, "documentation", "0"),
                (self.latest_monday, "investigation", "1"),
                (self.previous_monday, "operations", None),
                (self.latest_monday, "operations", "0"),
            ),
            start=1,
        ):
            measured = ("--revisions", revisions) if revisions is not None else ()
            self.fixture(number, day, "--kind", kind, "--escalation", "none",
                         "--verification", "passed", "--review", "passed", *measured)

        _, _, comparison, warnings = self.weekly_reports()
        self.assertEqual(warnings, "")
        self.assertIn("implementation 品質 0/1 → 0/1、修正・上位移行 0/1 → 1/1", comparison)
        self.assertIn("documentation 品質 0/1 → 0/1、修正・上位移行 1/1 → 0/1", comparison)
        self.assertIn("investigation 品質 判定可能な記録なし → 0/1、"
                      "修正・上位移行 判定可能な記録なし → 1/1", comparison)
        self.assertIn("operations 品質 0/1 → 0/1、修正・上位移行 判定可能な記録なし → 0/1"
                      "（判定不可 1 → 0 件）", comparison)

    def test_weekly_rework_uses_only_records_that_can_be_classified(self):
        for number, options in enumerate(
            (
                ("--revisions", "0", "--escalation", "none"),
                ("--revisions", "1"),
                ("--escalation", "complexity"),
                ("--revisions", "0"),
                ("--escalation", "none"),
                (),
            ),
            start=1,
        ):
            self.fixture(number, self.latest_monday, *options)
        self.fixture(7, self.previous_monday, "--revisions", "1", "--escalation", "none")
        self.fixture(8, self.previous_monday, "--revisions", "0")

        _, _, comparison, warnings = self.weekly_reports()
        self.assertEqual(warnings, "")
        self.assertIn("修正・上位移行 1/1 → 2/3（判定不可 1 → 3 件）", comparison)

    def test_weekly_quality_does_not_treat_unknown_verification_as_an_improvement(self):
        recorded = ("--revisions", "0", "--escalation", "none", "--review", "passed")
        self.fixture(1, self.previous_monday, *recorded, "--verification", "failed")
        self.fixture(2, self.latest_monday, *recorded)

        _, _, comparison, warnings = self.weekly_reports()
        self.assertEqual(warnings, "")
        self.assertIn("主要項目に欠測がある依頼 0/1 → 1/1", comparison)
        self.assertIn("implementation 品質 1/1 → 判定可能な記録なし", comparison)
        self.assertIn("品質の判定不可 0 → 1 件", comparison)

    def test_weekly_quality_counts_known_issues_even_with_missing_fields(self):
        for number, options in enumerate(
            (
                ("--verification", "failed"),
                ("--outcome", "incomplete"),
                ("--verification", "passed", "--review", "passed"),
                ("--verification", "passed"),
            ),
            start=1,
        ):
            self.fixture(number, self.latest_monday, "--revisions", "0", "--escalation", "none", *options)
        self.fixture(5, self.previous_monday, "--revisions", "0", "--escalation", "none",
                     "--verification", "passed", "--review", "passed")

        _, _, comparison, warnings = self.weekly_reports()
        self.assertEqual(warnings, "")
        self.assertIn("主要項目に欠測がある依頼 0/1 → 3/4", comparison)
        self.assertIn("implementation 品質 0/1 → 2/3", comparison)
        self.assertIn("品質の判定不可 0 → 1 件", comparison)


if __name__ == "__main__":
    unittest.main()
