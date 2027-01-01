"""Run a parent-approved command in a role-scoped Codex sandbox."""

import argparse
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import tempfile
import unicodedata


CODEX_VERSION = "codex-cli 0.180.0"
PROFILE = "agentrc-assignment"
READ_ONLY_ROLES = {"analyst", "validator", "reviewer", "security-reviewer"}
WRITE_KINDS = {"tester": {"test", "fixture"}, "implementer": {"source", "documentation"}}
PROTECTED_NAMES = {
    ".agents", ".aws", ".codex", ".codex-plugin", ".config", ".git", ".github", ".gnupg", ".ssh",
    "agents.md", "agents.override.md",
}
PRIVATE_ENV = (
    "HOME", "CODEX_HOME", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_HOME",
    "XDG_DATA_DIRS", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
)


class RequestError(ValueError):
    pass


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise RequestError("duplicate JSON field")
    return fields


def checked_path(value):
    if not isinstance(value, str) or any(
        char in "*?[]{}!\\" or unicodedata.category(char) in {"Cc", "Cs"} for char in value
    ):
        raise RequestError("expected an absolute canonical path without glob characters")
    path = Path(value)
    if path.anchor != "/" or path == Path("/") or str(path) != value or ".." in path.parts:
        raise RequestError("expected an absolute canonical path without parent references")
    return path


def entry_type(path):
    entry = path.lstat()
    if stat.S_ISLNK(entry.st_mode):
        raise RequestError(f"symbolic link: {path}")
    if stat.S_ISDIR(entry.st_mode):
        return "directory"
    if not stat.S_ISREG(entry.st_mode):
        raise RequestError(f"unsupported file type: {path}")
    if entry.st_nlink != 1:
        raise RequestError(f"multiple hard links: {path}")
    return "file"


def inspect_path(path):
    for parent in reversed(path.parents):
        if entry_type(parent) != "directory":
            raise RequestError(f"expected a directory ancestor: {parent}")
    return entry_type(path)


def comparison_path(path):
    return Path(unicodedata.normalize("NFC", str(path)).casefold())


def overlaps(path, other):
    path, other = comparison_path(path), comparison_path(other)
    return path.is_relative_to(other) or other.is_relative_to(path)


def protected_name(path):
    return any(
        part in PROTECTED_NAMES or part == ".env" or part.startswith(".env.")
        for part in comparison_path(path).parts
    )


def inspect_directory(directory):
    device = directory.stat().st_dev
    pending = [directory]
    while pending:
        for entry in pending.pop().iterdir():
            if protected_name(entry):
                raise RequestError(f"protected path in assigned directory: {entry}")
            kind = entry_type(entry)
            if entry.stat().st_dev != device:
                raise RequestError(f"mounted path in assigned directory: {entry}")
            if kind == "directory":
                pending.append(entry)


def parse_request(request, system, codex):
    if not isinstance(request, dict) or request.keys() != {"role", "target", "permissions", "writes"}:
        raise RequestError("expected role, target, permissions and writes")
    role = request["role"]
    if not isinstance(role, str) or role not in READ_ONLY_ROLES | WRITE_KINDS.keys():
        raise RequestError("unknown role")
    permissions = request["permissions"]
    if (
        not isinstance(permissions, list)
        or any(permission not in ("read", "write") for permission in permissions)
        or "read" not in permissions
        or len(set(permissions)) != len(permissions)
    ):
        raise RequestError("invalid effective permissions: read is required")
    writes = request["writes"]
    if not isinstance(writes, list):
        raise RequestError("writes must be an array")
    if role in READ_ONLY_ROLES and ("write" in permissions or writes):
        raise RequestError("role is read-only")
    if "write" not in permissions and writes:
        raise RequestError("writes require effective write permission")

    target = checked_path(request["target"])
    if inspect_path(target) != "directory":
        raise RequestError("target must be a directory")
    if protected_name(target):
        raise RequestError(f"protected path: {target}")
    protected = [Path(__file__).resolve().parents[1], codex]
    if os.environ.get("CODEX_HOME"):
        protected.append(Path(os.environ["CODEX_HOME"]).resolve())

    paths = []
    for write in writes:
        if not isinstance(write, dict) or write.keys() != {"kind", "type", "path"}:
            raise RequestError("each write requires kind, type and path")
        kind, declared_type = write["kind"], write["type"]
        if not isinstance(kind, str) or kind not in WRITE_KINDS.get(role, ()):
            raise RequestError("write kind is not allowed for the role")
        if system == "Linux" and declared_type != "directory":
            raise RequestError("Ubuntu requires explicitly assigned directories")
        if system == "Darwin" and declared_type != "file":
            raise RequestError("macOS requires explicitly assigned existing files")
        path = checked_path(write["path"])
        if target not in path.parents:
            raise RequestError("write path is outside the target or matches the target itself")
        if protected_name(path) or any(overlaps(path, item) for item in protected):
            raise RequestError(f"protected path: {path}")
        if any(overlaps(path, item) for item in paths):
            raise RequestError("overlapping write paths")
        if inspect_path(path) != declared_type:
            raise RequestError(f"write path does not match declared type: {path}")
        if declared_type == "directory":
            inspect_directory(path)
        paths.append(path)
    return target, paths, role == "tester" and "write" in permissions


def sandbox_environment(root, scratch):
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TMPDIR": str(scratch)}
    for key in PRIVATE_ENV:
        directory = root / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    return env


def run_in_sandbox(codex, system, request, command):
    target, writes, tester_scratch = parse_request(request, system, codex)
    if inspect_path(codex) != "file" or not os.access(codex, os.X_OK):
        raise RequestError("Codex CLI must be a trusted executable file")
    if system == "Linux":
        with codex.open("rb") as executable:
            if executable.read(4) != b"\x7fELF":
                raise RequestError("Ubuntu requires the native Codex CLI executable")

    temp_base = Path("/tmp").resolve(strict=True)
    if temp_base.is_relative_to(target):
        raise RequestError("target contains the sandbox temporary base")
    with tempfile.TemporaryDirectory(prefix="agentrc-permissions-", dir=temp_base) as directory:
        root = Path(directory)
        scratch = root / "scratch"
        work = root / "work"
        scratch.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        env = sandbox_environment(root, scratch)
        version = subprocess.run(
            (codex, "--version"), cwd=work, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=20,
        )
        if version.returncode != 0 or version.stdout.strip() != CODEX_VERSION.encode():
            raise RequestError(f"expected Codex CLI version {CODEX_VERSION}")

        config = [
            'approval_policy = "never"', 'project_root_markers = []',
            f'default_permissions = "{PROFILE}"', f"[permissions.{PROFILE}.filesystem]",
            '":minimal" = "read"',
        ]
        read_paths = [target, work]
        if system == "Linux":
            # Bubblewrap re-executes Codex and needs explicit mount paths beneath /tmp.
            read_paths.append(codex)
            if tester_scratch:
                writes.append(scratch)
        else:
            config.extend((
                '":root" = "deny"', '":slash_tmp" = "deny"', '"/private/var/tmp" = "deny"',
                f'":tmpdir" = "{"write" if tester_scratch else "deny"}"',
            ))
        for mode, paths in (("read", read_paths), ("write", writes)):
            config.extend(f'{json.dumps(str(path), ensure_ascii=False)} = "{mode}"' for path in paths)
        config.extend((f"[permissions.{PROFILE}.network]", "enabled = false", ""))
        (Path(env["CODEX_HOME"]) / "config.toml").write_text("\n".join(config), encoding="utf-8")

        sandbox = (codex, "sandbox", "--permission-profile", PROFILE, "--cd", str(work), "--")
        guard_file = work / "unassigned"
        guard_contents = b"agentrc-sandbox-ready\n"
        guard_file.write_bytes(guard_contents)
        guard_paths = [str(guard_file)]
        if system == "Darwin":
            guard_paths.append(str(root / "unassigned"))
        guard = subprocess.run(
            (*sandbox, "/bin/sh", "-c",
             'IFS= read -r marker < "$1" || exit 1\n'
             'if ( : > "$1" ); then exit 1; fi\n'
             'if [ "$#" -gt 1 ] && (umask 077; : > "$2") 2>/dev/null; then exit 1; fi\n'
             'printf "%s\\n" "$marker"', "agentrc-check", *guard_paths),
            cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        denied = (b"Permission denied", b"Operation not permitted", b"Read-only file system")
        if (guard.returncode != 0 or guard.stdout != guard_contents or guard_file.read_bytes() != guard_contents
                or not any(reason in guard.stderr for reason in denied) or (root / "unassigned").exists()):
            raise RequestError("sandbox did not enforce the restricted permission profile")

        result = subprocess.run((*sandbox, *command), cwd=work, env=env, stdin=subprocess.DEVNULL)
        return result.returncode if result.returncode >= 0 else 128 - result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--codex", required=True, help="trusted Codex executable as a canonical absolute path")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- followed by the command and its arguments")
    args = parser.parse_args()
    if len(args.command) < 2 or args.command[0] != "--" or not args.command[1]:
        parser.error("expected -- followed by a command")

    try:
        system = platform.system()
        if system != "Darwin" and (system != "Linux" or platform.freedesktop_os_release().get("ID") != "ubuntu"):
            raise RequestError("expected macOS or Ubuntu")
        request = json.load(sys.stdin, object_pairs_hook=unique_fields)
        return run_in_sandbox(checked_path(args.codex), system, request, args.command[1:])
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"agentrc permissions: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
