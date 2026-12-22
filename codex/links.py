"""Codex用の設定と役割定義を配備・解除する。"""

import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile


# 旧版は作業ディレクトリの論理パスでリンクを作成していた。
INVOKED_FROM = Path(__file__).absolute().parent
SOURCE = INVOKED_FROM.resolve()
LINKS = ("config.toml", "AGENTS.md")
ROLES = (
    "agents/analyst.toml",
    "agents/validator.toml",
    "agents/implementer.toml",
    "agents/tester.toml",
    "agents/reviewer.toml",
    "agents/security-reviewer.toml",
)
LEGACY_EXECUTOR = "agents/executor.toml"


def check_home(home):
    if not home.is_absolute() or ".." in home.parts:
        raise ValueError("CODEX_HOME は .. を含まない絶対パスにしてください。")
    if home.is_symlink() or (home.exists() and not home.is_dir()):
        raise ValueError(f"実ディレクトリを指定してください: {home}")

    # 大文字小文字を区別しないファイルシステムでも、同一の実体を検出する。
    target = home.resolve()
    if (any(p.exists() and p.samefile(SOURCE) for p in (target, *target.parents))
            or target.exists() and any(p.samefile(target) for p in SOURCE.parents)):
        raise ValueError("CODEX_HOME と設定元のディレクトリが重なっています。")


def managed_role_digest(dest, prefix):
    try:
        if not stat.S_ISREG(dest.lstat().st_mode):
            return None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(dest, flags), "rb") as role:
            if not stat.S_ISREG(os.fstat(role.fileno()).st_mode):
                return None
            header = role.readline(len(prefix) + 65)
            if len(header) != len(prefix) + 65 or not header.startswith(prefix):
                return None
            digest = hashlib.sha256()
            for block in iter(lambda: role.read(64 * 1024), b""):
                digest.update(block)
            body_digest = digest.hexdigest().encode("ascii")
            return body_digest if header == prefix + body_digest + b"\n" else None
    except (FileNotFoundError, PermissionError):
        return None


def install_role(dest, data, replace):
    fd, staged = tempfile.mkstemp(prefix=".codex-", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as role:
            os.fchmod(role.fileno(), 0o600)
            role.write(data)
        if replace:
            os.replace(staged, dest)
        else:
            os.link(staged, dest)
    finally:
        Path(staged).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("setup", allow_abbrev=False, description="Codexの設定と役割定義を配備します。")
    setup.add_argument("--force", action="store_true", help="既存設定を退避して置き換える")
    commands.add_parser("uninstall", description="この設定元が管理する項目を解除します。")
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    check_home(home)
    agents = home / "agents"
    skip_agents = agents.is_symlink() or (agents.exists() and not agents.is_dir())
    if skip_agents:
        if args.action == "setup":
            raise ValueError(f"実ディレクトリを指定してください: {agents}")
        print(f"管理外のため配下の解除をスキップ: {agents}")
    role_bodies = {}
    if args.action == "setup":
        for name in (*LINKS, *ROLES):
            src = SOURCE / name
            if not src.is_file() or src.is_symlink() or src.parent.is_symlink():
                raise ValueError(f"設定元の通常ファイルが見つかりません: {src}")
            if name in ROLES:
                role_bodies[name] = src.read_bytes()

    for name in (*LINKS, *ROLES, LEGACY_EXECUTOR):
        src, dest = SOURCE / name, home / name
        if skip_agents and dest.parent == agents:
            continue
        managed = dest.is_symlink() and os.readlink(dest) in (str(src), str(INVOKED_FROM / name))
        is_role = name in ROLES
        if is_role:
            source_digest = hashlib.sha256(os.fsencode(src)).hexdigest()
            prefix = f"# codex-managed {source_digest} ".encode("ascii")
            current_digest = None if managed else managed_role_digest(dest, prefix)
            managed = managed or current_digest is not None
        if args.action == "uninstall" or name == LEGACY_EXECUTOR:
            if managed:
                dest.unlink()
                print(f"解除: {dest}")
            continue
        if is_role:
            body = role_bodies[name]
            body_digest = hashlib.sha256(body).hexdigest().encode("ascii")
            if current_digest == body_digest:
                continue
        elif managed:
            continue
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not managed and (dest.is_symlink() or dest.exists()):
            if not args.force:
                print(f"既存の設定を保持: {dest}")
                continue
            backup = Path(tempfile.mkdtemp(prefix=dest.name + ".backup-", dir=str(dest.parent))) / "original"
            dest.rename(backup)
            print(f"退避: {dest} → {backup}")
        if is_role:
            install_role(dest, prefix + body_digest + b"\n" + body, replace=managed)
            print(f"配備: {dest}")
        else:
            dest.symlink_to(src)
            print(f"作成: {dest} → {src}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"エラー: {error}")
