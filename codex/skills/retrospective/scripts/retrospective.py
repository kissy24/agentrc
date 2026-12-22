"""Record delegated Codex work locally and summarize completed calendar weeks."""

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from time import sleep
from uuid import uuid4


STATE_DIR = ".codex-retrospective"
RECORD_LIMIT = 16 * 1024
HOOK_LIMIT = 1024 * 1024
MAX_TOKEN_COUNT = (1 << 63) - 1
MAX_ATTEMPT_NUMBER = (1 << 32) - 1
SCHEMA = 2
UNKNOWN = "unknown"
ID = re.compile(r"[0-9a-f]{32}")
USAGE_NAME = re.compile(r"usage-([0-9a-f]{64})\.json")
COST = re.compile(r"[0-9]{1,12}(?:\.[0-9]{1,6})?")
KINDS = ("investigation", "implementation", "documentation", "operations", "other")
OUTCOMES = ("completed", "incomplete")
ROLES = ("analyst", "validator", "implementer", "tester", "reviewer", "security-reviewer", "other")
MODELS = ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.3-astra", "other", UNKNOWN)
EFFORTS = ("low", "medium", "high", "xhigh", "other", UNKNOWN)
ESCALATIONS = ("none", "complexity", "failed-validation", "unavailable-model", "other", UNKNOWN)
VERIFICATIONS = ("passed", "failed", "partial", "not-run", UNKNOWN)
REVIEWS = ("passed", "findings", "not-required", "not-run", UNKNOWN)
ENUMS = {
    "kind": KINDS,
    "outcome": OUTCOMES,
    "escalation": ESCALATIONS,
    "verification": VERIFICATIONS,
    "review": REVIEWS,
}
FIELDS = {*ENUMS, "schema", "id", "date", "agents", "revisions"}
RECORD_OPTIONS = {*(f"--{field}" for field in ENUMS), "--id", "--agent", "--revisions"}
STOP_MARKER = "retrospective:v1"
USAGE_ROLES = (*ROLES, "default", "explorer", "worker", UNKNOWN)
USAGE_STATUSES = ("completed", "failed", "cancelled")
TOKEN_LABELS = {
    "input_tokens": "入力トークン",
    "cached_input_tokens": "キャッシュ済み入力トークン（入力の内数）",
    "output_tokens": "出力トークン",
    "total_tokens": "総トークン",
}
HOOK_WARNING = {"systemMessage": "レトロスペクティブのフック記録に失敗しました。"}


class RetrospectiveError(Exception):
    pass


class RecordLinkError(ValueError):
    pass


def valid_agent(agent):
    return (
        isinstance(agent, dict)
        and set(agent) == {"role", "model", "effort"}
        and agent["role"] in ROLES
        and agent["model"] in MODELS
        and agent["effort"] in EFFORTS
    )


def agent_argument(value):
    agent = dict(zip(("role", "model", "effort"), value.split(",", 3)))
    if value.count(",") != 2 or not valid_agent(agent):
        raise argparse.ArgumentTypeError("invalid agent")
    return agent


def revision_argument(value):
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise argparse.ArgumentTypeError("invalid revision count")
    return int(value)


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "引数が不正です。指定できる値は --help で確認できます。\n")


class HookRecordParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid hook record arguments")


def add_record_arguments(record):
    record.add_argument("--id", required=True, metavar="32桁の小文字16進数")
    record.add_argument("--kind", required=True, choices=KINDS)
    record.add_argument("--outcome", required=True, choices=OUTCOMES)
    record.add_argument(
        "--agent", action="append", type=agent_argument, required=True, metavar="ROLE,MODEL,EFFORT",
        help=(f"1起動につき1回指定。ROLE {'|'.join(ROLES)}、MODEL {'|'.join(MODELS)}、"
              f"EFFORT {'|'.join(EFFORTS)}"),
    )
    record.add_argument("--revisions", type=revision_argument, metavar="回数")
    for field in ("escalation", "verification", "review"):
        record.add_argument(f"--{field}", choices=ENUMS[field], default=UNKNOWN)


def parse_args():
    parser = ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    record = subparsers.add_parser("record", help="委譲を伴う依頼を1件記録")
    add_record_arguments(record)
    weekly = subparsers.add_parser("weekly", help="完了した週を集計し、先週と先々週を比較")
    weekly.add_argument("--weeks", type=int, choices=range(2, 13), default=2, metavar="2..12",
                        help="集計する完了週の数（既定は2週）")
    weekly.add_argument("--by-model", action="store_true", help="期間全体の担当別集計を追加")
    hook = subparsers.add_parser("hook", help="標準入力からCodexフックを処理")
    hook.add_argument("event", choices=("stop", "usage"))
    return parser.parse_args()


def open_state():
    try:
        directory = Path.home() / STATE_DIR
        if not directory.is_absolute():
            raise RetrospectiveError("ホームディレクトリは絶対パスで指定してください。")
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (OSError, RuntimeError) as error:
        raise RetrospectiveError("記録ディレクトリを開けません。利用手順に沿って確認してください。") from error
    try:
        metadata = os.fstat(fd)
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise RetrospectiveError("記録ディレクトリには本人所有と権限 0700 が必要です。")
    except (OSError, RetrospectiveError):
        os.close(fd)
        raise
    return fd


def valid_cost(value):
    return value is None or isinstance(value, str) and COST.fullmatch(value) is not None


def write_record(directory, args, today):
    if not ID.fullmatch(args.id):
        raise RetrospectiveError("依頼IDの形式が不正です。")
    record = {field: getattr(args, field) for field in ENUMS}
    record.update(schema=SCHEMA, id=args.id, date=today.isoformat(), agents=args.agent, revisions=args.revisions)
    return publish_record(directory, f"{args.id}.json", record)


def publish_record(directory, name, record):
    payload = (json.dumps(record, sort_keys=True) + "\n").encode("ascii")
    if len(payload) > RECORD_LIMIT:
        raise RetrospectiveError("1件の記録に指定できる起動数を超えました。")

    temporary = f".record-{uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish the complete record without replacing any existing entry.
        try:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            return False
    finally:
        os.unlink(temporary, dir_fd=directory)
    return True


def check_private_record(metadata):
    if not (
        stat.S_ISREG(metadata.st_mode)
        and stat.S_IMODE(metadata.st_mode) == 0o600
        and metadata.st_uid == os.geteuid()
        and metadata.st_size <= RECORD_LIMIT
    ):
        raise ValueError("unsafe record")
    if metadata.st_nlink == 2:
        raise RecordLinkError("record has two links")
    if metadata.st_nlink != 1:
        raise ValueError("unsafe record")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON keys")
    return result


def read_private_json(directory, name):
    check_private_record(os.stat(name, dir_fd=directory, follow_symlinks=False))
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        check_private_record(os.fstat(stream.fileno()))
        payload = stream.read(RECORD_LIMIT + 1)
    if len(payload) > RECORD_LIMIT:
        raise ValueError("record too large")
    return json.loads(payload, object_pairs_hook=unique_object)


def record_date(record):
    if not isinstance(record["date"], str):
        raise ValueError("invalid date")
    recorded_on = date.fromisoformat(record["date"])
    if recorded_on.isoformat() != record["date"]:
        raise ValueError("invalid date format")
    return recorded_on


def read_record(directory, name):
    record = read_private_json(directory, name)
    if not isinstance(record, dict) or type(record.get("schema")) is not int:
        raise ValueError("invalid record")
    schema = record["schema"]
    if schema == 1 and set(record) == FIELDS | {"cost_usd"}:
        if not valid_cost(record.pop("cost_usd")):
            raise ValueError("invalid legacy cost")
    elif schema != SCHEMA:
        raise ValueError("invalid record schema")
    if (
        set(record) != FIELDS
        or record["id"] != name[:-5]
        or any(record[field] not in choices for field, choices in ENUMS.items())
        or not isinstance(record["agents"], list)
        or not record["agents"]
        or not all(valid_agent(agent) for agent in record["agents"])
    ):
        raise ValueError("invalid record")
    revisions = record["revisions"]
    if revisions is not None and (type(revisions) is not int or not 0 <= revisions < 10**9):
        raise ValueError("invalid revision count")
    return record_date(record), record


def stop_arguments(payload):
    if payload.get("hook_event_name") != "Stop" or payload.get("stop_hook_active") is not False:
        return None
    message = payload.get("last_assistant_message")
    if message is None:
        return None
    if not isinstance(message, str):
        raise ValueError("invalid assistant message")
    line = message.rstrip(" \t\r\n").rsplit("\n", 1)[-1]
    parts = re.split(r"[ \t]+", line)
    if parts[0] != STOP_MARKER:
        return None
    options = parts[1::2]
    single_options = [option for option in options if option != "--agent"]
    if (
        len(parts) % 2 != 1
        or not RECORD_OPTIONS.issuperset(options)
        or len(set(single_options)) != len(single_options)
        # Each serialized agent needs at least 32 bytes. Bound argparse's repeated appends.
        or options.count("--agent") > RECORD_LIMIT // 32
    ):
        raise ValueError("invalid hook record arguments")
    parser = HookRecordParser(add_help=False, allow_abbrev=False)
    add_record_arguments(parser)
    return parser.parse_args(parts[1:])


def usage_tokens(values):
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise ValueError("invalid token usage")
    tokens = {field: values.get(field) for field in TOKEN_LABELS}
    if any(
        value is not None and not (type(value) is int and 0 <= value <= MAX_TOKEN_COUNT)
        for value in tokens.values()
    ):
        raise ValueError("invalid token count")
    input_tokens = tokens["input_tokens"]
    cached_tokens = tokens["cached_input_tokens"]
    if input_tokens is not None and cached_tokens is not None and cached_tokens > input_tokens:
        raise ValueError("cached tokens exceed input tokens")
    return tokens


def normalize(value, allowed):
    if value is None:
        return UNKNOWN
    return value if value in allowed else "other"


def model_usage(payload, today):
    if payload.get("hook_event_name") != "PostModelRequest":
        return None
    identity = [payload.get(field) for field in ("session_id", "thread_id", "request_id")]
    attempt = payload.get("attempt_number")
    status = payload.get("status")
    if (
        not all(isinstance(value, str) and value for value in identity)
        or not (type(attempt) is int and 1 <= attempt <= MAX_ATTEMPT_NUMBER)
        or status not in USAGE_STATUSES
    ):
        raise ValueError("invalid model request")
    session, thread, _ = identity
    role = normalize(payload.get("agent_type"), USAGE_ROLES)
    if session == thread and payload.get("agent_id") is None:
        role = "parent"
    # Keep the deduplication key independent of the date of delivery.
    digest = sha256(json.dumps([*identity, attempt]).encode("ascii")).hexdigest()
    return {
        "schema": 1,
        "id": digest,
        "date": today.isoformat(),
        "role": role,
        "model": normalize(payload.get("model"), MODELS),
        "status": status,
        "token_usage": usage_tokens(payload.get("token_usage")),
    }


def read_usage(directory, name, digest):
    record = read_private_json(directory, name)
    if (
        not isinstance(record, dict)
        or set(record) != {"schema", "id", "date", "role", "model", "status", "token_usage"}
        or type(record["schema"]) is not int
        or record["schema"] != 1
        or record["id"] != digest
        or record["role"] not in (*USAGE_ROLES, "parent")
        or record["model"] not in MODELS
        or record["status"] not in USAGE_STATUSES
        or record["token_usage"] != usage_tokens(record["token_usage"])
    ):
        raise ValueError("invalid usage record")
    return record_date(record), record


def reject_json_constant(value):
    raise ValueError("invalid JSON constant")


def confirm_replay(read, *args):
    # The publishing process can still hold its temporary hard link.
    for delay in (0.005, 0.010, 0.020):
        try:
            read(*args)
            return
        except RecordLinkError:
            sleep(delay)
    read(*args)


def run_hook(event):
    response = {}
    try:
        raw = sys.stdin.buffer.read(HOOK_LIMIT + 1)
        if len(raw) > HOOK_LIMIT:
            raise ValueError("oversized hook input")
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                             parse_constant=reject_json_constant)
        if not isinstance(payload, dict):
            raise ValueError("invalid hook input")
        today = date.today()
        record = stop_arguments(payload) if event == "stop" else model_usage(payload, today)
        if record is not None:
            directory = open_state()
            try:
                if event == "stop":
                    if not write_record(directory, record, today):
                        confirm_replay(read_record, directory, f"{record.id}.json")
                else:
                    name = f"usage-{record['id']}.json"
                    if not publish_record(directory, name, record):
                        confirm_replay(read_usage, directory, name, record["id"])
            finally:
                os.close(directory)
    except (OSError, RetrospectiveError, ValueError, RecursionError):
        response = HOOK_WARNING
    print(json.dumps(response))
    return 0


def counts(values):
    return "、".join(f"{value} {count}" for value, count in sorted(Counter(values).items())) or "記録なし"


def print_week(label, start, end, records):
    print(f"{label}（{start}〜{end - timedelta(days=1)}）")
    if not records:
        print("有効な記録はありません。")
        return
    size = len(records)
    agents = [agent for record in records for agent in record["agents"]]
    completed = sum(record["outcome"] == "completed" for record in records)
    revisions = [record["revisions"] for record in records if record["revisions"] is not None]
    revised = sum(value > 0 for value in revisions)
    print(f"依頼 {size} 件、完了 {completed}/{size}、起動 {len(agents)} 回")
    print("依頼種別", counts(record["kind"] for record in records))
    print("役割 / モデル / 推論強度（起動数）")
    print(counts(f"{agent['role']} / {agent['model']} / {agent['effort']}" for agent in agents))
    if revisions:
        print(f"修正回数 記録 {len(revisions)}/{size} 件、うち修正あり {revised}/{len(revisions)} 件、"
              f"合計 {sum(revisions)} 回")
    else:
        print(f"修正回数 記録 0/{size} 件")
    for label, field in (("上位移行理由", "escalation"), ("検証", "verification"), ("レビュー", "review")):
        print(label, counts(record[field] for record in records))
    print(f"主要項目に欠測がある依頼 {missing_rate(records)}")


def quality_issue(record):
    if (
        record["outcome"] == "incomplete"
        or record["verification"] in ("failed", "partial", "not-run")
        or record["review"] in ("findings", "not-run")
    ):
        return True
    if UNKNOWN in (record["verification"], record["review"]):
        return None
    return False


def needed_rework(record):
    revisions = record["revisions"]
    escalation = record["escalation"]
    if (revisions is not None and revisions > 0) or escalation not in ("none", UNKNOWN):
        return True
    if revisions == 0 and escalation == "none":
        return False
    return None


def has_missing_fields(record):
    return (
        record["revisions"] is None
        or any(record[field] == UNKNOWN for field in ("escalation", "verification", "review"))
        or any(UNKNOWN in (agent["model"], agent["effort"]) for agent in record["agents"])
    )


def assessment_rate(records, assess):
    values = [assess(record) for record in records]
    unknown = values.count(None)
    known = len(values) - unknown
    rate = f"{values.count(True)}/{known}" if known else "判定可能な記録なし"
    return rate, unknown


def missing_rate(records):
    return f"{sum(map(has_missing_fields, records))}/{len(records)}" if records else "記録なし"


def print_comparison(previous, latest):
    print("依頼種別ごとの比較（先々週 → 先週）")
    print("品質と修正・上位移行は各該当数/判定可能件数")
    for kind in KINDS:
        before = [record for record in previous if record["kind"] == kind]
        after = [record for record in latest if record["kind"] == kind]
        if before or after:
            previous_quality, previous_unknown_quality = assessment_rate(before, quality_issue)
            latest_quality, latest_unknown_quality = assessment_rate(after, quality_issue)
            previous_rework, previous_unknown_rework = assessment_rate(before, needed_rework)
            latest_rework, latest_unknown_rework = assessment_rate(after, needed_rework)
            print(f"{kind} 品質 {previous_quality} → {latest_quality}、"
                  f"修正・上位移行 {previous_rework} → {latest_rework}"
                  f"（判定不可 {previous_unknown_rework} → {latest_unknown_rework} 件）、"
                  f"品質の判定不可 {previous_unknown_quality} → {latest_unknown_quality} 件")
    print(f"主要項目に欠測がある依頼 {missing_rate(previous)} → {missing_rate(latest)}")


def print_model_comparison(weeks):
    print("依頼種別 / 役割 / モデル / 推論強度ごとの集計（表示期間全体）")
    groups = defaultdict(list)
    for records in weeks:
        for record in records:
            agents = {(agent["role"], agent["model"], agent["effort"]) for agent in record["agents"]}
            for agent in agents:
                groups[(record["kind"], *agent)].append(record)

    if not groups:
        print("有効な記録はありません。")
    for group, records in sorted(groups.items()):
        quality, unknown_quality = assessment_rate(records, quality_issue)
        rework, unknown_rework = assessment_rate(records, needed_rework)
        print(f"{' / '.join(group)} 依頼 {len(records)} 件、"
              f"品質 {quality}（判定不可 {unknown_quality} 件）、"
              f"修正・上位移行 {rework}（判定不可 {unknown_rework} 件）")


def print_token_usage(attempts):
    print(f"モデル要求試行 {len(attempts)} 件、状態 {counts(attempt['status'] for attempt in attempts)}")
    for field, label in TOKEN_LABELS.items():
        values = [attempt["token_usage"][field] for attempt in attempts
                  if attempt["token_usage"][field] is not None]
        measurement = f"合計 {sum(values)}" if values else "未測定"
        print(f"{label} 実測 {len(values)}/{len(attempts)} 件、{measurement}")


def print_usage_by_model(usage_weeks):
    print("役割 / モデルごとのトークン使用量（表示期間全体）")
    groups = defaultdict(list)
    for attempts in usage_weeks:
        for attempt in attempts:
            groups[(attempt["role"], attempt["model"])].append(attempt)
    if not groups:
        print("有効な記録はありません。")
    for (role, model), attempts in sorted(groups.items()):
        print(f"{role} / {model}")
        print_token_usage(attempts)


def weekly(directory, today, week_count, by_model):
    monday = today - timedelta(days=today.weekday())
    weeks = [[] for _ in range(week_count)]
    usage_weeks = [[] for _ in range(week_count)]
    excluded = 0
    for name in os.listdir(directory):
        usage_name = USAGE_NAME.fullmatch(name)
        if not usage_name and not (name.endswith(".json") and ID.fullmatch(name[:-5])):
            continue
        try:
            if usage_name:
                recorded_on, record = read_usage(directory, name, usage_name[1])
            else:
                recorded_on, record = read_record(directory, name)
        except (OSError, ValueError, RecursionError):
            excluded += 1
            continue
        days_ago = (monday - recorded_on).days
        if 1 <= days_ago <= 7 * week_count:
            series = usage_weeks if usage_name else weeks
            series[(days_ago - 1) // 7].append(record)

    for index, records in enumerate(weeks):
        label = ("先週", "先々週")[index] if index < 2 else f"{index + 1}週前"
        end = monday - timedelta(weeks=index)
        print_week(label, end - timedelta(weeks=1), end, records)
        print_token_usage(usage_weeks[index])
        print()
    if weeks[0] or weeks[1]:
        print_comparison(weeks[1], weeks[0])
    if by_model:
        print()
        print_model_comparison(weeks)
        print()
        print_usage_by_model(usage_weeks)
    if excluded:
        print(f"警告 不正または読み取れない記録 {excluded} 件を集計から除外しました。", file=sys.stderr)


def main():
    args = parse_args()
    if args.command == "hook":
        return run_hook(args.event)
    try:
        directory = open_state()
        try:
            if args.command == "record":
                if not write_record(directory, args, date.today()):
                    raise RetrospectiveError("同じ依頼IDの記録が既にあります。")
            else:
                weekly(directory, date.today(), args.weeks, args.by_model)
        finally:
            os.close(directory)
    except RetrospectiveError as error:
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print("記録の入出力に失敗しました。記録ディレクトリの状態を確認してください。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
