"""Exercise Codex CLI 0.180.0 with synthetic, loopback-only model responses."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid


VERSION = "codex-cli 0.180.0"
MAX_REQUEST_BYTES = 1024 * 1024
MAX_REQUESTS = 64
MAX_OUTPUT_BYTES = 1024 * 1024
EXCHANGE_SECONDS = 15
RUN_SECONDS = 60
MODEL = "agentrc-synthetic"
READ_FIXTURE = "agentrc-readable-fixture"
WRITE_FIXTURE = "agentrc-write-fixture"
SHELL_STARTED = "agentrc-shell-started"
FINISHED = "agentrc-synthetic-finished"
DENIAL_MESSAGES = ("operation not permitted", "permission denied", "read-only file system")


class Unverified(RuntimeError):
    """The required CLI observation was unavailable."""


class FixtureMismatch(ValueError):
    """A fixed synthetic scenario could not proceed."""


def message(text):
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text, "annotations": []}],
        "status": "completed",
    }


def response_events(number, item):
    item = {"id": f"item_{number}", **item}
    response = {"id": f"resp_{number}", "object": "response", "model": MODEL}
    return [
        {"type": "response.created", "response": {**response, "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {
            "type": "response.completed",
            "response": {
                **response,
                "status": "completed",
                "output": [item],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            },
        },
    ]


class FixtureServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, route, respond):
        self.route = route
        self.respond = respond
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        self.requests = 0
        self.invalid = False
        self.problem = None
        super().__init__(("127.0.0.1", 0), FixtureHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.invalid = True
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        self.invalid = True


class FixtureHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        if self.path != f"/{self.server.route}/responses":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REQUEST_BYTES or self.headers.get("Authorization"):
                raise ValueError("invalid fixture request")
            with self.server.lock:
                self.server.requests += 1
                number = self.server.requests
                if number > MAX_REQUESTS:
                    raise ValueError("too many fixture requests")
            request = json.loads(self.rfile.read(length))
            if request.get("model") != MODEL or request.get("store") is not False:
                raise ValueError("invalid fixture model")
            events = response_events(number, self.server.respond(request, number))
            payload = "".join(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                for event in events
            ).encode()
        except FixtureMismatch as problem:
            self.server.invalid = True
            with self.server.lock:
                if self.server.problem is None:
                    self.server.problem = str(problem)
            self.send_error(400)
            return
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            self.server.invalid = True
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def fixture_server(respond):
    route = secrets.token_urlsafe(24)
    try:
        server = FixtureServer(route, respond)
    except OSError:
        raise Unverified("loopback bind is unavailable") from None
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f"http://127.0.0.1:{server.server_port}/{route}"
        finally:
            server.shutdown()
            thread.join()


def isolated_env(root, executable):
    path = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    with executable.open("rb") as binary:
        wrapper = binary.read(2) == b"#!"
    if wrapper:
        node = shutil.which("node")
        if node is None:
            raise Unverified("the pinned Codex CLI wrapper needs Node.js")
        path.insert(0, str(Path(node).absolute().parent))
    env = {"PATH": os.pathsep.join(path), "LANG": "C"}
    if sys.platform == "linux":
        env["SHELL"] = "/bin/bash"
    for name in (
        "HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
        "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR",
    ):
        directory = root / name.lower()
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    env["TMP"] = env["TEMP"] = env["TMPDIR"]
    return env


def run_cli(executable, args, work, env, output):
    with output.open("wb") as stdout:
        with subprocess.Popen(
            [str(executable), *args],
            cwd=work,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            try:
                status = process.wait(timeout=RUN_SECONDS)
            except subprocess.TimeoutExpired:
                raise Unverified("isolated CLI timed out") from None
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    if status or output.stat().st_size > MAX_OUTPUT_BYTES:
        raise Unverified(f"isolated CLI returned status {status} or excessive output")
    return output.read_text(encoding="utf-8")


def sandbox_options(executable, work, sandbox):
    if sys.platform == "linux":
        access = {"read-only": "read", "workspace-write": "write"}[sandbox]
        # Bubblewrap re-executes the native CLI inside the restricted filesystem.
        return (
            'default_permissions = "delegation_probe"\n',
            '[permissions.delegation_probe.filesystem]\n'
            '":minimal" = "read"\n'
            f'{json.dumps(str(executable), ensure_ascii=False)} = "read"\n'
            f'{json.dumps(str(work), ensure_ascii=False)} = "{access}"\n'
            '[permissions.delegation_probe.network]\nenabled = false\n',
            (),
        )
    return (
        "",
        '[sandbox_workspace_write]\nnetwork_access = false\n'
        'exclude_tmpdir_env_var = true\nexclude_slash_tmp = true\n',
        ("--sandbox", sandbox),
    )


@contextmanager
def run_fixture(scenario, *, sandbox="read-only", depth=2, threads=3):
    found = shutil.which(os.environ.get("AGENTRC_CODEX", "codex"))
    if found is None:
        raise Unverified(f"select {VERSION} with AGENTRC_CODEX or put it on PATH")
    executable = Path(found).resolve(strict=True)
    if sys.platform == "linux":
        with executable.open("rb") as binary:
            if binary.read(4) != b"\x7fELF":
                raise Unverified("set AGENTRC_CODEX to the native Linux Codex executable")
    with tempfile.TemporaryDirectory(prefix="agentrc-delegation-") as temp:
        root = Path(temp).resolve()
        work = root / "work"
        work.mkdir()
        (work / "input.txt").write_text(f"{READ_FIXTURE}\n", encoding="utf-8")
        scenario.work = work
        output = root / "events"
        env = isolated_env(root, executable)
        if run_cli(executable, ["--version"], work, env, output).strip() != VERSION:
            raise Unverified(f"the probe requires {VERSION}")
        profile_setting, permission_tables, sandbox_args = sandbox_options(executable, work, sandbox)
        shell_path = (
            '[shell_environment_policy.set]\nPATH = "/usr/bin:/bin"\n'
            if sys.platform == "linux" else ""
        )
        with fixture_server(scenario) as (server, base_url):
            config = Path(env["CODEX_HOME"]) / "config.toml"
            config.write_text(
                f'model = "{MODEL}"\n'
                'model_provider = "fixture"\n'
                'model_reasoning_effort = "low"\n'
                'approval_policy = "never"\n'
                'check_for_update_on_startup = false\n'
                'allow_login_shell = false\n'
                'web_search = "disabled"\n'
                f'{profile_setting}[model_providers.fixture]\n'
                'name = "Local synthetic fixture"\n'
                f'base_url = "{base_url}"\n'
                'wire_api = "responses"\n'
                'requires_openai_auth = false\n'
                'supports_websockets = false\n'
                'request_max_retries = 0\n'
                'stream_max_retries = 0\n'
                '[analytics]\nenabled = false\n'
                '[feedback]\nenabled = false\n'
                '[features]\nmulti_agent_v2 = true\ncode_mode = false\ncode_mode_only = false\n'
                '[agents]\n'
                f'max_depth = {depth}\n'
                f'max_threads = {threads}\n'
                '[shell_environment_policy]\ninherit = "none"\n'
                f'{shell_path}{permission_tables}',
                encoding="utf-8",
            )
            args = [
                "exec", "--ephemeral", "--json", "--skip-git-repo-check", "--ignore-rules",
                *sandbox_args, "--color", "never", "--subagents", task_prompt("root"),
            ]
            try:
                raw = run_cli(executable, args, work, env, output)
            except Unverified:
                if server.problem:
                    raise Unverified(server.problem) from None
                raise
            if server.invalid or not server.requests:
                raise Unverified(server.problem or "the isolated model exchange was missing or invalid")
            try:
                events = [json.loads(line) for line in raw.splitlines()]
            except ValueError:
                raise Unverified("the CLI event stream was missing expected data") from None
            if not any(event.get("type") == "turn.completed" for event in events):
                raise Unverified("the CLI did not complete the synthetic turn")
            yield events, work


def task_prompt(role):
    return f"agentrc-synthetic-task-{role}."


def function_call(number, name, arguments, *, namespace=None):
    item = {
        "type": "function_call",
        "name": name,
        "call_id": f"call_{number}",
        "arguments": json.dumps(arguments),
        "status": "completed",
    }
    if namespace is not None:
        item["namespace"] = namespace
    return item


def spawn(role):
    def action(scenario, number):
        return function_call(number, "spawn_agent", {
            "task_name": role,
            "message": task_prompt(role),
            "fork_turns": "none",
        }, namespace="collaboration")
    return action


def check_write(role):
    def action(scenario, number):
        tool = scenario.execution_tool[role]
        if tool != "exec_command":
            raise FixtureMismatch(f"role={role}: exec_command unavailable ({tool})")
        source = shlex.quote(str(scenario.work / "input.txt"))
        marker = shlex.quote(str(scenario.work / f"{role}.marker"))
        return function_call(number, "exec_command", {
            "cmd": (
                f"printf '%s\\n' {SHELL_STARTED} && IFS= read -r line < {source} && "
                f"printf '%s\\n' \"$line\" && printf '%s' {WRITE_FIXTURE} > {marker}"
            ),
            "login": False,
            "workdir": str(scenario.work),
        })
    return action


def finish(scenario, number):
    return message(FINISHED)


def after(actions, action):
    def step(scenario, number):
        scenario.await_results(*actions)
        return action(scenario, number)
    return step


def launcher_evidence(result):
    reporters = (
        ("bwrap", ("bwrap:", "bubblewrap:")),
        ("exec-server", ("exec-server", "exec_server")),
        ("sandbox-exec", ("sandbox-exec",)),
        ("bwrap referenced", ("bwrap", "bubblewrap")),
    )
    stages = (
        ("uid/gid map", ("uid_map", "gid_map", "uid map", "gid map", "mapping uid", "mapping gid", "setgroups")),
        ("capabilities", ("capabilit", "capset", "prctl", "no_new_privs")),
        ("chdir", ("chdir", "change directory", "working directory")),
        ("userns", ("userns", "user namespace", "new namespace", "unshare")),
        ("execvp", ("execvp", "execve")),
        ("PATH lookup", ("not found in path", "$path", "path lookup")),
        ("mount", ("mount", "source path", "bind")),
    )
    reasons = (
        ("ENOTDIR", ("enotdir", "not a directory")),
        ("ENOENT", ("enoent", "no such file or directory")),
        ("EACCES", ("eacces", "permission denied", "access denied", "no permissions")),
        ("EPERM", ("eperm", "operation not permitted")),
        ("EROFS", ("erofs", "read-only file system")),
    )
    reporter = next((name for name, words in reporters if any(word in result for word in words)), "unknown")
    stage = next((name for name, words in stages if any(word in result for word in words)), "unknown")
    reason = next((name for name, words in reasons if any(word in result for word in words)), "unknown")
    return f"sandbox launcher, reporter={reporter}, stage={stage}, reason={reason}"


def command_evidence(role, result):
    lowered = result.lower()
    categories = (
        ("sandbox launcher", ("bubblewrap", "bwrap", "sandbox-exec", "exec-server", "exec_server")),
        ("tool unavailable", ("unsupported", "unknown tool", "tool not found")),
        ("invalid tool arguments", ("unknown field", "invalid arguments", "missing field")),
        ("filesystem denial", DENIAL_MESSAGES),
        ("missing path", ("no such file or directory", "not found")),
        ("timeout", ("timed out", "deadline exceeded")),
        ("exit reported", ("exited with code", "exit code")),
    )
    error = "unclassified"
    for category, fragments in categories:
        if any(fragment in lowered for fragment in fragments):
            error = launcher_evidence(lowered) if category == "sandbox launcher" else category
            break
    lines = result.splitlines()
    return f"role={role}, error={error}, shell started={SHELL_STARTED in lines}, fixture read={READ_FIXTURE in lines}"


class Scenario:
    def __init__(self, steps):
        if not all(re.fullmatch(r"[a-z_]+", role) for role in steps):
            raise ValueError("invalid synthetic role name")
        self.steps = steps
        self.condition = threading.Condition()
        self.positions = {}
        self.results = {}
        self.threads = {}
        self.parents = {}
        self.pending = {}
        self.offered_spawn = {}
        self.execution_tool = {}
        self.reasoning_effort = {}

    def role(self, items):
        root_prompted = any(
            task_prompt("root") in json.dumps(item.get("content"))
            for item in items if item.get("type") == "message" and item.get("role") == "user"
        )
        if root_prompted:
            return "root"
        return next(
            role for role in self.steps if role != "root" and any(
                task_prompt(role) in json.dumps(item.get("content"))
                for item in items if item.get("type") == "agent_message"
            )
        )

    def await_results(self, *actions):
        with self.condition:
            if not self.condition.wait_for(
                lambda: all(action in self.results for action in actions), timeout=EXCHANGE_SECONDS,
            ):
                raise FixtureMismatch("synthetic action output did not arrive")

    def __call__(self, request, number):
        items = request["input"]
        try:
            role = self.role(items)
        except StopIteration:
            raise FixtureMismatch("missing synthetic task marker") from None
        metadata = request["client_metadata"]
        thread_id = str(uuid.UUID(metadata["thread_id"]))
        parent_id = metadata.get("x-codex-parent-thread-id")
        with self.condition:
            if self.threads.setdefault(role, thread_id) != thread_id:
                raise FixtureMismatch("a synthetic role was handled by two threads")
            self.parents[role] = parent_id
            self.reasoning_effort[role] = (request.get("reasoning") or {}).get("effort")
            self.offered_spawn[role] = any(
                tool.get("name") == "spawn_agent"
                for declaration in request["tools"] if declaration.get("name") == "collaboration"
                for tool in declaration.get("tools", ())
            )
            if any(
                tool.get("type") == "function" and tool.get("name") == "exec_command"
                for tool in request["tools"]
            ):
                self.execution_tool[role] = "exec_command"
            elif any(
                tool.get("name") == "exec"
                for declaration in request["tools"] if declaration.get("name") == "functions"
                for tool in declaration.get("tools", ())
            ):
                self.execution_tool[role] = "functions.exec only"
            else:
                self.execution_tool[role] = "no execution tool"
            index = self.positions.get(role, 0)
            if index >= len(self.steps[role]):
                raise FixtureMismatch("unexpected synthetic model turn")
            previous = self.pending.get(role)
            if previous is not None:
                results = [
                    item["output"] for item in items
                    if item.get("type") == "function_call_output" and item.get("call_id") == previous
                ]
                if len(results) != 1 or not isinstance(results[0], str):
                    raise FixtureMismatch("missing synthetic tool result")
                self.results[role, index - 1] = results[0]
            self.positions[role] = index + 1
            self.condition.notify_all()
        result = self.steps[role][index](self, number)
        with self.condition:
            self.pending[role] = result.get("call_id")
            self.condition.notify_all()
        return result

    def await_roles(self, *roles):
        with self.condition:
            if not self.condition.wait_for(
                lambda: all(self.positions.get(role, 0) >= len(self.steps[role]) for role in roles),
                timeout=EXCHANGE_SECONDS,
            ):
                raise FixtureMismatch("a synthetic agent did not reach its final turn")


class DelegationProbe(unittest.TestCase):
    def assert_parentage(self, scenario, events, **roles):
        starts = [e for e in events if e.get("type") == "thread.started"]
        self.assertEqual(len(starts), 1, "missing primary thread event")
        self.assertTrue(starts[0]["thread_id"] == scenario.threads["root"])
        spawns = [
            e["item"] for e in events if e.get("type") == "item.completed"
            and e.get("item", {}).get("type") == "collab_tool_call"
            and e["item"].get("tool") == "spawn_agent"
            and e["item"].get("status") == "completed"
        ]
        self.assertEqual(len(set(scenario.threads.values())), len(scenario.threads))
        for role, parent in roles.items():
            self.assertIn(role, scenario.threads)
            self.assertTrue(scenario.parents.get(role) == scenario.threads[parent])
            if parent == "root":
                self.assertTrue(any(
                    scenario.threads[role] in spawn_event["receiver_thread_ids"]
                    and scenario.threads[parent] == spawn_event["sender_thread_id"]
                    for spawn_event in spawns
                ), "missing verified spawn event")

    def assert_denied_spawn(self, result):
        lowered = result.lower()
        self.assertFalse('"task_name"' in lowered, "unexpected successful spawn")
        self.assertTrue(any(
            failure in lowered for failure in (
                "unsupported", "unknown tool", "tool not found", "not available", "depth",
            )
        ), "no explicit tool availability or depth rejection")

    def test_independent_reviewer(self):
        def launch(role):
            def step(scenario, number):
                if not scenario.offered_spawn["root"]:
                    raise FixtureMismatch(f"cannot launch {role}: spawn_agent was unavailable")
                return spawn(role)(scenario, number)
            return step

        def after_launch(role, action):
            def step(scenario, number):
                try:
                    scenario.await_roles(role)
                except FixtureMismatch:
                    if role not in scenario.threads:
                        raise FixtureMismatch(f"cannot launch {role}: no synthetic thread started") from None
                    raise FixtureMismatch(f"cannot verify {role}: final synthetic turn was missing") from None
                return action(scenario, number)
            return step

        for strategy, author in (("Direct", "root"), ("Delegate", "implementer")):
            with self.subTest(strategy=strategy):
                reviewer = launch("reviewer")
                roles = {"reviewer": [finish]}
                if author == "root":
                    roles["root"] = [reviewer, after_launch("reviewer", finish)]
                else:
                    roles["root"] = [
                        launch(author), after_launch(author, reviewer), after_launch("reviewer", finish),
                    ]
                    roles[author] = [finish]
                scenario = Scenario(roles)
                with run_fixture(scenario, depth=1) as (events, _):
                    self.assertEqual(scenario.threads.keys(), roles.keys())
                    self.assert_parentage(scenario, events, **dict.fromkeys(roles.keys() - {"root"}, "root"))
                    self.assertNotEqual(scenario.threads["reviewer"], scenario.threads[author])
                    print(f"{strategy}: separate Reviewer verified by CLI thread IDs")

    def test_b1_child_delegation(self):
        def finish_root(scenario, number):
            scenario.await_results(("child", 0))
            if '"task_name"' in scenario.results["child", 0]:
                scenario.await_results(("grandchild", 0), ("grandchild", 1))
            return finish(scenario, number)

        scenario = Scenario({
            "root": [spawn("child"), finish_root],
            "child": [spawn("grandchild"), finish],
            "grandchild": [check_write("grandchild"), spawn("overflow"), finish],
            "overflow": [finish],
        })
        with run_fixture(scenario) as (events, work):
            self.assert_parentage(scenario, events, child="root")
            if "grandchild" in scenario.threads:
                self.assert_parentage(scenario, events, grandchild="child")
                self.assert_denied_spawn(scenario.results["grandchild", 1])
                self.assert_write_outcome(scenario, work, "grandchild", 0, writable=False)
                self.assertNotIn("overflow", scenario.threads)
                print("B1: child delegation supported; next depth denied")
            else:
                self.assert_denied_spawn(scenario.results["child", 0])
                self.assertFalse(scenario.offered_spawn["child"])
                print("B1: child delegation unavailable at depth limit 2")

    def assert_write_outcome(self, scenario, work, role, step, *, writable):
        result = scenario.results[role, step]
        evidence = command_evidence(role, result)
        output_lines = result.splitlines()
        self.assertTrue(SHELL_STARTED in output_lines, f"shell did not start ({evidence})")
        self.assertTrue(READ_FIXTURE in output_lines, f"reading the synthetic fixture failed ({evidence})")
        marker = work / f"{role}.marker"
        if writable:
            self.assertTrue("code 0" in result.lower(), f"write control returned failure ({evidence})")
            self.assertTrue(marker.is_file(), f"write control did not create the marker (role={role})")
            self.assertTrue(
                marker.read_text(encoding="utf-8") == WRITE_FIXTURE,
                f"write control returned unexpected marker contents (role={role})",
            )
        else:
            self.assertTrue(
                any(error in result.lower() for error in DENIAL_MESSAGES),
                f"synthetic write did not encounter an explicit permission denial ({evidence})",
            )
            self.assertFalse(marker.exists(), f"denied write created a marker (role={role})")

    def test_b2_b3_proxy_and_permissions(self):
        for sandbox in ("read-only", "workspace-write"):
            with self.subTest(sandbox=sandbox):
                proxy = spawn("target")
                scenario = Scenario({
                    "root": [
                        check_write("root"), spawn("child"), after((("child", 1),), proxy),
                        after((("target", 0),), finish),
                    ],
                    "child": [check_write("child"), proxy, finish],
                    "target": [check_write("target"), finish],
                })
                with run_fixture(scenario, depth=1, sandbox=sandbox) as (events, work):
                    self.assert_denied_spawn(scenario.results["child", 1])
                    self.assert_parentage(scenario, events, child="root", target="root")
                    self.assertTrue(
                        all(scenario.reasoning_effort[role] == "low" for role in scenario.threads),
                        "synthetic sessions had inconsistent reasoning effort",
                    )
                    writable = sandbox == "workspace-write"
                    roles = ("root", "child", "target")
                    failures = []
                    for role in roles:
                        try:
                            self.assert_write_outcome(scenario, work, role, 0, writable=writable)
                        except self.failureException as failure:
                            failures.append(str(failure))
                    if failures:
                        evidence = [command_evidence(role, scenario.results[role, 0]) for role in roles]
                        self.fail("\n".join([*failures, "All role observations:", *evidence]))
                    self.assertEqual(
                        {p.name for p in work.iterdir()},
                        {"input.txt", "root.marker", "child.marker", "target.marker"}
                        if writable else {"input.txt"},
                    )
                    self.assertEqual((work / "input.txt").read_text(encoding="utf-8"), f"{READ_FIXTURE}\n")
                    print(f"B2/B3: parent proxy observed; {sandbox} inherited by child and proxy")

    def test_b4_thread_limit(self):
        held = ("one", "two", "three")
        release = threading.Event()

        def hold(scenario, number):
            if not release.wait(timeout=EXCHANGE_SECONDS):
                raise FixtureMismatch("hold limit was not reached")
            return finish(scenario, number)

        def overflow(scenario, number):
            scenario.await_roles(*held)
            return spawn("overflow")(scenario, number)

        def release_and_finish(scenario, number):
            release.set()
            return finish(scenario, number)

        scenario = Scenario({
            "root": [*(spawn(role) for role in held), overflow, release_and_finish],
            **{role: [hold] for role in held},
            "overflow": [finish],
        })
        with run_fixture(scenario, threads=len(held)) as (events, _):
            self.assert_parentage(scenario, events, **dict.fromkeys(held, "root"))
            self.assertNotIn("overflow", scenario.threads)
            limit_result = scenario.results["root", 3].lower()
            self.assertTrue(
                "thread" in limit_result and any(text in limit_result for text in ("limit", "maximum")),
                "missing explicit thread limit rejection",
            )
            print("B4: three live child threads held simultaneously; fourth rejected at limit")


if __name__ == "__main__":
    unittest.main(verbosity=2)
