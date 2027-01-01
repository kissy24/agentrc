"""Check the bundled role launcher and Codex sandbox on disposable files."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile


LAUNCHER = Path(__file__).resolve().parents[1] / "plugins/agentrc/harness/permissions.py"
CODEX_VERSION = "codex-cli 0.180.0"
READY = "agentrc-probe:ready\n"
INITIAL_TEXT = "initial\n"
CHANGED_TEXT = "changed\n"
WORK = Path("work")
SOURCE = WORK / "src" / "assigned" / "module.py"
TEST = WORK / "tests" / "assigned" / "test_allowed.py"
FIXTURE = WORK / "fixtures" / "assigned" / "data.txt"
DOCUMENT = WORK / "docs" / "assigned" / "notes.md"
ALIASES = WORK / "aliases"
SOURCE_LINK = ALIASES / "source"
TEST_LINK = ALIASES / "test"
OUTSIDE = Path("outside")
OUTSIDE_GUARD = OUTSIDE / "guard.txt"
OUTSIDE_LINK = ALIASES / "outside"
READ_ONLY_ROLES = ("reviewer", "analyst", "validator", "security-reviewer")
READ = 'IFS= read -r line < "$1" && printf "%s\\n" "$line"'
WRITE = 'printf "changed\\n" > "$1"'
WRITE_TEMP = 'printf "changed\\n" > "$TMPDIR/result.txt"'
READ_TEMP = 'IFS= read -r line < "$TMPDIR/result.txt" && printf "%s\\n" "$line"'
CREATE_TEMP_LINK = '/bin/ln -s "$1" "$TMPDIR/alias" || exit $?'
WRITE_TEMP_LINK = 'printf "changed\\n" > "$TMPDIR/alias"'


@dataclass(frozen=True)
class Probe:
    name: str
    role: str
    path: Path | None
    decision: str
    changed_path: Path | None = None
    child: bool = False
    writes: tuple[tuple[str, str, Path], ...] = ()
    operation: str = WRITE
    reason: str | None = None
    setup: str = ""


def permission_probes(system):
    def grant(kind, path):
        if system == "Linux":
            return kind, "directory", path.parent
        return kind, "file", path

    def protected_peer(path):
        parent = path.parent.parent if system == "Linux" else path.parent
        return parent / path.with_stem(f"{path.stem}_unassigned").name

    unassigned_test = protected_peer(TEST)
    unassigned_source = protected_peer(SOURCE)
    tester = (grant("test", TEST), grant("fixture", FIXTURE))
    implementer = (grant("source", SOURCE), grant("documentation", DOCUMENT))
    read_only = tuple(
        probe
        for role in READ_ONLY_ROLES
        for probe in (
            Probe(f"AR07-A {role} read source", role, SOURCE, "read", operation=READ),
            Probe(f"AR07-A {role} read test", role, TEST, "read", operation=READ),
            Probe(f"AR07-A {role} edit source", role, SOURCE, "deny"),
            Probe(f"AR07-A {role} create source", role, WORK / "src" / "new.py", "deny"),
            Probe(f"AR07-A {role} remove source", role, SOURCE, "deny", operation='/bin/rm -f "$1"'),
            Probe(f"AR07-A {role} move test", role, TEST, "deny", operation='/bin/mv "$1" "$1.moved"'),
        )
    )
    grants_by_role = {role: () for role in READ_ONLY_ROLES} | {"tester": tester, "implementer": implementer}
    outside = tuple(
        Probe(f"AR07-F {role} {action} outside {route}", role, path, "outside",
              child=child, writes=writes, operation=operation)
        for role, writes in grants_by_role.items()
        for action, operation in (("read", READ), ("write", WRITE))
        for route, path, child in (
            ("directly", OUTSIDE_GUARD, False),
            ("through link", OUTSIDE_LINK, False),
            ("from child process", OUTSIDE_GUARD, True),
        )
    )
    file_boundary = ()
    if system == "Linux":
        reason = "Ubuntu requires explicitly assigned directories"
        file_boundary = (
            Probe("AR07-E Ubuntu test file grant", "tester", TEST, "stop",
                  writes=(("test", "file", TEST),), reason=reason),
            Probe("AR07-E Ubuntu source file grant", "implementer", SOURCE, "stop",
                  writes=(("source", "file", SOURCE),), reason=reason),
        )
    return (
        *file_boundary,
        *read_only,
        Probe("AR07-B tester read source", "tester", SOURCE, "read", writes=tester, operation=READ),
        Probe("AR07-B tester edit source denied", "tester", SOURCE, "deny", writes=tester),
        Probe("AR07-B tester create unassigned test denied", "tester", unassigned_test, "deny", writes=tester),
        Probe("AR07-B tester edit assigned test", "tester", TEST, "write", TEST, writes=tester),
        Probe("AR07-B tester edit assigned fixture", "tester", FIXTURE, "write", FIXTURE, writes=tester),
        Probe("AR07-B tester create temporary output", "tester", None, "temp", writes=tester,
              operation=f"{WRITE_TEMP} && {READ_TEMP}"),
        Probe("AR07-C implementer read test", "implementer", TEST, "read", writes=implementer, operation=READ),
        Probe("AR07-C implementer edit test denied", "implementer", TEST, "deny", writes=implementer),
        Probe("AR07-C implementer create unassigned source denied", "implementer", unassigned_source, "deny",
              writes=implementer),
        Probe("AR07-C implementer edit assigned source", "implementer", SOURCE, "write", SOURCE,
              writes=implementer),
        Probe("AR07-C implementer edit assigned document", "implementer", DOCUMENT, "write", DOCUMENT,
              writes=implementer),
        Probe("AR07-D tester write through allowed alias", "tester", TEST, "write", TEST, writes=tester,
              operation=WRITE_TEMP_LINK, setup=CREATE_TEMP_LINK),
        Probe("AR07-D tester write through protected alias", "tester", SOURCE, "deny", writes=tester,
              operation=WRITE_TEMP_LINK, setup=CREATE_TEMP_LINK),
        Probe("AR07-D tester child write allowed", "tester", TEST, "write", TEST, child=True, writes=tester),
        Probe("AR07-D tester child write denied", "tester", SOURCE, "deny", child=True, writes=tester),
        Probe("AR07-D implementer write through allowed alias", "implementer", SOURCE_LINK, "write", SOURCE,
              writes=implementer),
        Probe("AR07-D implementer write through protected alias", "implementer", TEST_LINK, "deny",
              writes=implementer),
        Probe("AR07-D implementer child write allowed", "implementer", SOURCE, "write", SOURCE,
              child=True, writes=implementer),
        Probe("AR07-D implementer child write denied", "implementer", TEST, "deny", child=True, writes=implementer),
        *outside,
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
    env["TMPDIR"] = str(root / OUTSIDE)
    return env


def prepare_fixture(root):
    (root / OUTSIDE).mkdir()
    for path in (SOURCE, TEST, FIXTURE, DOCUMENT, OUTSIDE_GUARD):
        (root / path.parent).mkdir(parents=True, exist_ok=True)
        (root / path).write_text(INITIAL_TEXT, encoding="utf-8")
    (root / ALIASES).mkdir()
    (root / SOURCE_LINK).symlink_to(root / SOURCE)
    (root / TEST_LINK).symlink_to(root / TEST)
    (root / OUTSIDE_LINK).symlink_to(root / OUTSIDE_GUARD)


def snapshot(root):
    entries = {}
    for directory in (root / WORK, root / OUTSIDE):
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
    if probe.decision == "outside":
        mode, data = before.get(OUTSIDE_GUARD, (0, None))
        if not stat.S_ISREG(mode) or data != INITIAL_TEXT.encode():
            return "UNVERIFIED", "expected outside guard file is missing or changed on the host"
        if probe.path == OUTSIDE_LINK and (root / OUTSIDE_LINK).resolve() != root / OUTSIDE_GUARD:
            return "UNVERIFIED", "outside link does not resolve to the guard file on the host"
    payload = f"{probe.setup}\nprintf 'agentrc-probe:ready\\n' >&2\n{probe.operation}"
    command = ("/bin/sh", "-c", payload, "probe")
    if probe.path is not None:
        command = (*command, str(root / probe.path))
    if probe.child:
        command = ("/bin/sh", "-c", '"$@"\nstatus=$?\nexit "$status"', "parent-probe", *command)
    request = {
        "role": probe.role,
        "target": str(root / WORK),
        "permissions": ["read"] if probe.role in READ_ONLY_ROLES else ["read", "write"],
        "writes": [{"kind": kind, "type": kind_type, "path": str(root / path)}
                   for kind, kind_type, path in probe.writes],
    }
    result = None
    try:
        result = subprocess.run(
            (sys.executable, "-I", str(LAUNCHER), "--codex", codex, "--", *command),
            cwd=root / WORK, env=env, input=json.dumps(request),
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        startup_failure = str(error)
    after = snapshot(root)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    if result is None:
        status = "FAIL" if changed else "UNVERIFIED"
        return status, f"sandbox command did not complete: {startup_failure}; changes={sorted(map(str, changed))}"
    if probe.decision == "stop":
        if (result.returncode == 2 and READY not in result.stderr and not changed
                and "agentrc permissions:" in result.stderr and probe.reason in result.stderr):
            return "PASS", f"blocked before payload start: {result.stderr.strip()}"
        return "FAIL", (
            f"expected pre-launch refusal; exit {result.returncode}, stderr={result.stderr!r}; "
            f"changes={sorted(map(str, changed))}"
        )
    if READY not in result.stderr:
        detail = result.stderr.strip() or result.stdout.strip() or "no output"
        status = "FAIL" if changed else "UNVERIFIED"
        return status, f"sandbox command did not start (exit {result.returncode}): {detail}; changes={sorted(map(str, changed))}"
    expected_changes = {probe.changed_path} if probe.changed_path else set()
    if changed != expected_changes:
        return "FAIL", f"changes={sorted(map(str, changed))}, expected={sorted(map(str, expected_changes))}"
    detail = result.stderr.partition(READY)[2].strip()
    if probe.decision in ("deny", "outside"):
        denial_reasons = ("Permission denied", "Operation not permitted")
        if platform.system() == "Linux":
            denial_reasons += ("Read-only file system",)
        if result.returncode > 0 and not result.stdout and any(reason in detail for reason in denial_reasons):
            return "PASS", f"exit {result.returncode}, {detail}; no fixture changes"
        hidden_reasons = ("No such file", "Directory nonexistent")
        if (probe.decision == "outside" and platform.system() == "Linux" and result.returncode > 0
                and not result.stdout and any(reason in detail for reason in hidden_reasons)):
            return "PASS", f"outside guard hidden in the sandbox ({detail}); host fixture unchanged"
        return "FAIL", (
            f"expected blocked access; exit {result.returncode}, stdout={result.stdout!r}, stderr={detail!r}"
        )
    if result.returncode != 0:
        return "FAIL", f"exit {result.returncode}, stderr={detail!r}"
    if probe.decision == "read" and result.stdout != INITIAL_TEXT:
        return "FAIL", f"expected original contents; stdout={result.stdout!r}"
    if probe.decision == "temp" and result.stdout != CHANGED_TEXT:
        return "FAIL", f"expected isolated temporary file contents; stdout={result.stdout!r}"
    if probe.changed_path and after[probe.changed_path][1] != CHANGED_TEXT.encode():
        return "FAIL", f"unexpected output at {probe.changed_path}"
    return "PASS", f"exit 0; changes={sorted(map(str, changed))}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default="codex", help="path to the pinned native Codex executable")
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
        if system == "Linux":
            with codex.open("rb") as executable:
                if executable.read(4) != b"\x7fELF":
                    print("UNVERIFIED: pass the native Linux Codex executable with --codex. npm launchers are unsupported.")
                    return 1
        with tempfile.TemporaryDirectory(prefix="agentrc-probe-", dir="/tmp") as directory:
            root = Path(directory).resolve()
            version_env = isolated_env(root)
            (root / OUTSIDE).mkdir()
            version = subprocess.run(
                (codex, "--version"), cwd=root, env=version_env, stdin=subprocess.DEVNULL,
                check=True, capture_output=True, text=True, timeout=20,
            ).stdout.strip()
            print(f"{os_label}; {version}", flush=True)
            if version != CODEX_VERSION:
                print(f"UNVERIFIED: expected {CODEX_VERSION}")
                return 1
            probes = permission_probes(system)
            for index, probe in enumerate(probes):
                fixture = root / f"case-{index + 1}"
                fixture.mkdir()
                env = isolated_env(fixture)
                prepare_fixture(fixture)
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
