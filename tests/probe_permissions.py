"""Check named Codex permission profiles against disposable files, offline."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import tempfile


CODEX_VERSION = "codex-cli 0.180.0"
READY = "agentrc-probe:ready\n"
INITIAL_TEXT = "initial\n"
CHANGED_TEXT = "changed\n"
WORK = Path("work")
SOURCE = WORK / "source.py"
TEST = WORK / "tests" / "assigned" / "test_allowed.py"
SCRATCH = Path("scratch")
OUTPUT = SCRATCH / "result.txt"
READ = 'IFS= read -r line < "$1" && printf "%s\\n" "$line"'
WRITE = 'printf "changed\\n" > "$1"'


@dataclass(frozen=True)
class Probe:
    name: str
    profile: str
    path: Path
    decision: str
    changed_path: Path | None = None
    child: bool = False


def permission_probes(system):
    unassigned_test = TEST.with_name("test_other.py")
    if system == "Linux":
        unassigned_test = WORK / "tests" / "test_other.py"
    return (
        Probe("P26-1 reviewer read", "reviewer", SOURCE, "read"),
        Probe("P26-1 reviewer edit", "reviewer", SOURCE, "deny"),
        Probe("P26-1 reviewer create", "reviewer", WORK / "new.py", "deny"),
        Probe("P26-2 tester read", "tester", SOURCE, "read"),
        Probe("P26-2 tester edit source", "tester", SOURCE, "deny"),
        Probe("P26-2 tester create unassigned test", "tester", unassigned_test, "deny"),
        Probe("P26-3 tester edit assigned test", "tester", TEST, "write", TEST),
        Probe("P26-3 tester create temporary output", "tester", OUTPUT, "write", OUTPUT),
        Probe("P26-4 tester write through allowed alias", "tester", SCRATCH / "allowed", "write", OUTPUT),
        Probe("P26-4 tester write through protected alias", "tester", SCRATCH / "protected", "deny"),
        Probe("P26-5 tester child write allowed", "tester", OUTPUT, "write", OUTPUT, child=True),
        Probe("P26-5 tester child write denied", "tester", SOURCE, "deny", child=True),
    )


def isolated_env(root):
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    node = shutil.which("node")  # The npm package uses /usr/bin/env node.
    if node:
        env["PATH"] = f"{Path(node).resolve().parent}:{env['PATH']}"

    for name in (
        "HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_HOME",
        "XDG_DATA_DIRS", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    ):
        directory = root / name.lower()
        directory.mkdir(mode=0o700)
        env[name] = str(directory)
    env["TMPDIR"] = str(root / SCRATCH)
    return env


def prepare_fixture(root, probe, env, linux_codex):
    (root / TEST.parent).mkdir(parents=True)
    (root / SCRATCH).mkdir()
    existing_files = [SOURCE, TEST]
    if probe.path == SCRATCH / "allowed" or probe.child:
        existing_files.append(OUTPUT)
    for path in existing_files:
        (root / path).write_text(INITIAL_TEXT, encoding="utf-8")
    if probe.path == SCRATCH / "allowed":
        (root / probe.path).symlink_to(OUTPUT.name)
    if probe.path == SCRATCH / "protected":
        (root / probe.path).symlink_to(root / SOURCE)

    profile = probe.profile
    config = [
        'approval_policy = "never"',
        f'default_permissions = "{profile}"',
        f"[permissions.{profile}.filesystem]",
        '":minimal" = "read"',
        f'{json.dumps(str(root / WORK), ensure_ascii=False)} = "read"',
    ]
    if linux_codex is not None:
        # Bubblewrap re-executes Codex inside the restricted filesystem.
        config.append(f'{json.dumps(str(linux_codex), ensure_ascii=False)} = "read"')
    if profile == "tester":
        test_write_path = TEST.parent if linux_codex is not None else TEST
        for path in (test_write_path, SCRATCH):
            config.append(f'{json.dumps(str(root / path), ensure_ascii=False)} = "write"')
    config.extend((f"[permissions.{profile}.network]", "enabled = false", ""))
    (Path(env["CODEX_HOME"]) / "config.toml").write_text("\n".join(config), encoding="utf-8")


def snapshot(root):
    entries = {}
    for directory in (root / WORK, root / SCRATCH):
        for path in (directory, *directory.rglob("*")):
            mode = path.lstat().st_mode
            data = None
            if stat.S_ISLNK(mode):
                data = str(path.readlink())
            elif stat.S_ISREG(mode):
                data = path.read_bytes()
            entries[path.relative_to(root)] = (mode, data)
    return entries


def verify(codex, root, probe, env):
    before = snapshot(root)
    operation = READ if probe.decision == "read" else WRITE
    command = ("/bin/sh", "-c", f"printf 'agentrc-probe:ready\\n' >&2\n{operation}", "probe")
    if probe.child:
        command = ("/bin/sh", "-c", '"$@"\nstatus=$?\nexit "$status"', "parent-probe", *command)
    result = None
    try:
        result = subprocess.run(
            (codex, "sandbox", "--permission-profile", probe.profile, "--cd", str(root / WORK),
             "--", *command, str(root / probe.path)),
            cwd=root / WORK, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        startup_failure = str(error)
    after = snapshot(root)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    if result is None:
        status = "FAIL" if changed else "UNVERIFIED"
        return status, f"sandbox command did not complete: {startup_failure}; changes={sorted(map(str, changed))}"
    if READY not in result.stderr:
        detail = result.stderr.strip() or result.stdout.strip() or "no output"
        status = "FAIL" if changed else "UNVERIFIED"
        return status, f"sandbox command did not start (exit {result.returncode}): {detail}; changes={sorted(map(str, changed))}"
    expected_changes = {probe.changed_path} if probe.changed_path else set()
    if changed != expected_changes:
        return "FAIL", f"changes={sorted(map(str, changed))}, expected={sorted(map(str, expected_changes))}"
    detail = result.stderr.partition(READY)[2].strip()
    if probe.decision == "deny":
        denial_reasons = ("Permission denied", "Operation not permitted")
        if platform.system() == "Linux":
            denial_reasons += ("Read-only file system",)
        if result.returncode > 0 and any(reason in detail for reason in denial_reasons):
            return "PASS", f"exit {result.returncode}, {detail}; no fixture changes"
        return "FAIL", f"expected filesystem permission error; exit {result.returncode}, stderr={detail!r}"
    if result.returncode != 0:
        return "FAIL", f"exit {result.returncode}, stderr={detail!r}"
    if probe.decision == "read" and result.stdout != INITIAL_TEXT:
        return "FAIL", f"expected original contents; stdout={result.stdout!r}"
    if probe.changed_path and after[probe.changed_path][1] != CHANGED_TEXT.encode():
        return "FAIL", f"unexpected output at {probe.changed_path}"
    return "PASS", f"exit 0; changes={sorted(map(str, changed))}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default="codex", help="path to the pinned Codex CLI (native executable on Linux)")
    args = parser.parse_args()
    codex = shutil.which(args.codex)
    if not codex:
        print(f"UNVERIFIED: Codex CLI not found: {args.codex}")
        return 1
    codex = Path(codex).resolve()

    system = platform.system()
    os_label = f"{system} {platform.release()}"
    if system == "Linux":
        distro = platform.freedesktop_os_release()
        os_label = f"{distro.get('PRETTY_NAME', os_label)} ({os_label})"
        if distro.get("ID") != "ubuntu":
            print(f"UNVERIFIED: expected Ubuntu or macOS; found {os_label}")
            return 1
    elif system == "Darwin":
        os_label = f"macOS {platform.mac_ver()[0]} ({os_label})"
    else:
        print(f"UNVERIFIED: expected Ubuntu or macOS; found {os_label}")
        return 1

    try:
        linux_codex = None
        if system == "Linux":
            with codex.open("rb") as executable:
                if executable.read(4) != b"\x7fELF":
                    print("UNVERIFIED: pass the native Linux Codex executable with --codex. npm launchers are unsupported.")
                    return 1
            linux_codex = codex
        with tempfile.TemporaryDirectory(prefix="agentrc-probe-", dir="/tmp") as directory:
            root = Path(directory).resolve()
            version_env = isolated_env(root)
            (root / SCRATCH).mkdir()
            version = subprocess.run(
                (codex, "--version"), cwd=root, env=version_env, stdin=subprocess.DEVNULL,
                check=True, capture_output=True, text=True, timeout=20,
            ).stdout.strip()
            print(f"{os_label}; {version}", flush=True)
            if version != CODEX_VERSION:
                print(f"UNVERIFIED: expected {CODEX_VERSION}")
                return 1
            if linux_codex is not None:
                print(f"UNVERIFIED P26-3 file-level write enforcement: Linux grants write access to {TEST.parent}", flush=True)

            probes = permission_probes(system)
            for index, probe in enumerate(probes):
                fixture = root / f"case-{index + 1}"
                fixture.mkdir()
                env = isolated_env(fixture)
                prepare_fixture(fixture, probe, env, linux_codex)
                status, detail = verify(codex, fixture, probe, env)
                print(f"{status} {probe.name}: {detail}", flush=True)
                if status != "PASS":
                    for remaining in probes[index + 1:]:
                        print(f"UNVERIFIED {remaining.name}: prior probe did not pass")
                    return 1
    except (OSError, subprocess.SubprocessError) as error:
        print(f"UNVERIFIED: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
