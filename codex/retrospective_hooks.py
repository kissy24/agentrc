"""Print a user hook definition for the installed retrospective CLI."""

import argparse
import json
import shlex


EVENTS = {"stop": "Stop", "usage": "PostModelRequest"}
PYTHON = "/usr/bin/python3"

# The reviewed hook command embeds this launcher so it can run independently of
# the checkout and the working directory of the Codex session.
LAUNCHER = '''\
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys

UID = os.geteuid()
WARNING = {"systemMessage": "レトロスペクティブのフック記録に失敗しました。"}


def check(path, is_expected):
    metadata = path.lstat()
    if metadata.st_uid != UID or not is_expected(metadata):
        raise ValueError
    if sys.platform == "darwin":
        details = subprocess.check_output(
            ["/bin/ls", "-lbde", str(path)], env={"LC_ALL": "C"},
            stderr=subprocess.DEVNULL, timeout=2,
        )
        if any(b" allow " in line for line in details.splitlines()[1:]):
            raise ValueError
    return metadata


def private_file(metadata):
    return (stat.S_ISREG(metadata.st_mode) and stat.S_IMODE(metadata.st_mode) == 0o600
            and metadata.st_nlink == 1)


def run(kind):
    account_home = pwd.getpwuid(UID).pw_dir
    if os.environ.get("HOME") != account_home or sys.version_info < (3, 9):
        raise ValueError
    home = Path(account_home)
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError
    codex = home / ".codex"
    skills = codex / "skills"
    skill = skills / "retrospective"
    scripts = skill / "scripts"
    store = home / ".codex-retrospective"
    for directory in (home, codex, skills, skill, scripts):
        check(directory, lambda s: stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o022)
    check(store, lambda s: stat.S_ISDIR(s.st_mode) and stat.S_IMODE(s.st_mode) == 0o700)
    if kind == "stop":
        try:
            check(store / "stop.enabled", lambda s: private_file(s) and s.st_size == 0)
        except FileNotFoundError:
            return {}
    cli = scripts / "retrospective.py"
    check(cli, private_file)
    result = subprocess.run(
        [sys.executable, "-I", str(cli), "hook", kind], check=True,
        cwd=home, env={"HOME": account_home}, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, timeout=5,
    )
    if json.loads(result.stdout) != {}:
        return WARNING
    return {}


try:
    response = run(sys.argv[1])
except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError):
    response = WARNING
print(json.dumps(response))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", choices=EVENTS)
    event = parser.parse_args().event
    command = shlex.join([PYTHON, "-I", "-c", LAUNCHER, event])
    handler = {"type": "command", "command": command, "timeout": 30}
    print(json.dumps({"hooks": {EVENTS[event]: [{"hooks": [handler]}]}}, indent=2))


if __name__ == "__main__":
    main()
