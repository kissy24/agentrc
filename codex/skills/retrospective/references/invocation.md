# 安全な起動手順

利用者が確認したのは、既定の実ホーム直下に手動導入した `~/.codex/skills/retrospective` と、信頼するPython 3.9以上の絶対パスです。`HOME` がOSのアカウント情報にある実効ユーザーのホームと一致することを確認します。作業先にある同名Skill、古い配置のCLI、作業先の `PATH` から選んだPythonや代替CLIは実行対象外です。

実行前に、ホームから `scripts` まで各ディレクトリがリンクを介さない本人所有の通常ディレクトリで、他者の書き込みが許可されていないことを確認します。ホーム直下の記録ディレクトリにも同じ条件と `0700` を求め、CLIには本人所有、権限 `0600`、ハードリンク数1の通常ファイルを求めます。macOSで許可のACLを検出した場合は停止します。利用者が導入したCLIの内容と信頼済みのPythonを確認できない場合も実行を止めます。

次は利用者が `/usr/bin/python3` を信頼済みのPython 3.9以上として確認した場合のシェル実行例です。別のPythonを使う場合は確認した絶対パスに差し替えます。集計の引数は1行目に指定します。`record` の場合は同じ位置に [記録の引数](record.md)を指定します。

```sh
/usr/bin/python3 -I - weekly <<'PY'
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys

uid = os.geteuid()

def check(path, is_expected):
    metadata = path.lstat()
    if metadata.st_uid != uid or not is_expected(metadata):
        raise ValueError
    if sys.platform == "darwin":
        details = subprocess.check_output(["/bin/ls", "-lbde", str(path)], env={"LC_ALL": "C"})
        if any(b" allow " in line for line in details.splitlines()[1:]):
            raise ValueError

try:
    account_home = pwd.getpwuid(uid).pw_dir
    if os.environ.get("HOME") != account_home:
        raise ValueError
    home = Path(account_home)
    if not home.is_absolute() or home.resolve(strict=True) != home or sys.version_info < (3, 9):
        raise ValueError
    skill = home / ".codex" / "skills" / "retrospective"
    store = home / ".codex-retrospective"
    cli = skill / "scripts" / "retrospective.py"
    for directory in (home, home / ".codex", skill.parent, skill, cli.parent, store):
        check(directory, lambda s: stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o022)
    check(store, lambda s: stat.S_IMODE(s.st_mode) == 0o700)
    check(cli, lambda s: stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode) == 0o600 and s.st_nlink == 1)
    os.execv(sys.executable, [sys.executable, "-I", str(cli), *sys.argv[1:]])
except (KeyError, OSError, RuntimeError, ValueError, subprocess.CalledProcessError):
    sys.exit("本人所有のSkill、記録先、または信頼済みPythonを確認できません。")
PY
```

利用者が手動で信頼したCodexフックも、固定の `/usr/bin/python3 -I` と同等の実ホーム、所有者、モード、リンク、ACLの検査を使います。Stop用のマーカーを確認する場合は、この例と同じ `check` で `store / "stop.enabled"` を調べ、本人所有、空、`0600`、単一リンクの通常ファイルであることを確認します。記録ディレクトリの検証後にマーカーが見つからない場合は通常の直接記録を使います。マーカーがあり検証できた場合はStopフックを使います。[記録の引数](record.md)
