"""Report token usage recorded for a Codex parent thread and selected direct children."""

import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


COUNTS = ("uncached", "cached", "output", "total")
TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "total_tokens")
THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AGENT_PATH = re.compile(r"/root/[a-z0-9_]+")
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
UTC_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(?:Z|\+00:00)"
)
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class Unavailable(Exception):
    """A fixed reason that can be included in the report."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "usage.py: invalid arguments\n")


def utc_time(value):
    match = UTC_TIME.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError
    # Canonical UTC text preserves chronological ordering and sub-microsecond precision.
    second = value[:19]
    datetime.fromisoformat(second)
    fraction = (match[1] or ".")[1:].ljust(9, "0")
    return f"{second}.{fraction}Z"


def format_time(value):
    return value[:-1].rstrip("0").rstrip(".") + "Z" if value else None


def unique_record(records):
    return records[0] if len(records) == 1 else None


def regular_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def thread_records(home, parent_id, agents):
    databases = list(home.glob("state_*.sqlite"))
    if len(databases) != 1:
        raise Unavailable("database_unavailable")
    database, = databases
    with os.fdopen(os.open(database, READ_FLAGS), "rb") as file:
        if not regular_file(os.fstat(file.fileno())):
            raise Unavailable("database_unavailable")
        header = file.read(20)

    # Require existing WAL sidecars to keep SQLite from creating them in a live home.
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            info = database.with_name(database.name + suffix).lstat()
        except FileNotFoundError:
            if header[18:20] == b"\x02\x02" and suffix != "-journal":
                raise Unavailable("database_unavailable") from None
        else:
            if not regular_file(info):
                raise Unavailable("database_unavailable")

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as connection:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("BEGIN")
        parent = unique_record(connection.execute(
            "SELECT id, rollout_path, model, reasoning_effort FROM threads "
            "WHERE id = ? AND (agent_path = '/root' OR agent_path IS NULL) LIMIT 2",
            (parent_id,),
        ).fetchall())
        if parent is None:
            raise Unavailable("parent_unavailable")
        records = {"/root": parent}
        for agent in agents:
            try:
                records[agent] = unique_record(connection.execute(
                    "SELECT t.id, t.rollout_path, t.model, t.reasoning_effort FROM threads AS t "
                    "JOIN thread_spawn_edges AS edge ON edge.child_thread_id = t.id "
                    "WHERE edge.parent_thread_id = ? AND t.agent_path = ? AND t.id <> ? LIMIT 2",
                    (parent_id, agent, parent_id),
                ).fetchall())
            except sqlite3.Error:
                records[agent] = None
        return records


def rollout_path(home, configured_home, thread_id, stored_path):
    if not isinstance(thread_id, str) or THREAD_ID.fullmatch(thread_id) is None:
        raise Unavailable("rollout_unavailable")
    if not isinstance(stored_path, str):
        raise Unavailable("rollout_unavailable")
    path = Path(stored_path)
    for root in (home, configured_home):
        sessions = root / "sessions"
        if path.is_relative_to(sessions):
            relative = path.relative_to(sessions)
            if ".." not in relative.parts and relative.name.endswith(f"-{thread_id}.jsonl"):
                return relative
    raise Unavailable("rollout_unavailable")


def token_counts(info):
    usage = info["total_token_usage"]
    values = [usage[field] for field in TOKEN_FIELDS]
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError
    input_tokens, cached, output, total = values
    if cached > input_tokens or total != input_tokens + output:
        raise ValueError
    return input_tokens - cached, cached, output, total


def read_rollout(home, configured_home, record):
    thread_id, stored_path, _, _ = record
    path = rollout_path(home, configured_home, thread_id, stored_path)
    starts, samples = [], []
    previous_time = None
    count_error = None
    with ExitStack() as stack:
        directory = os.open(home / "sessions", READ_FLAGS | os.O_DIRECTORY)
        stack.callback(os.close, directory)
        for part in path.parts[:-1]:
            directory = os.open(part, READ_FLAGS | os.O_DIRECTORY, dir_fd=directory)
            stack.callback(os.close, directory)
        file = stack.enter_context(os.fdopen(os.open(path.name, READ_FLAGS, dir_fd=directory), "rb"))
        info = os.fstat(file.fileno())
        if not regular_file(info) or info.st_size == 0:
            raise Unavailable("rollout_unavailable")
        remaining = info.st_size
        first = True
        while remaining:
            line = file.readline(remaining)
            if not line.endswith(b"\n"):
                raise Unavailable("rollout_incomplete")
            remaining -= len(line)
            entry = json.loads(line)
            kind = entry["type"]
            if first or kind == "session_meta":
                if kind != "session_meta" or entry["payload"]["id"] != thread_id:
                    raise Unavailable("rollout_unavailable")
                first = False
            if kind != "event_msg":
                continue
            payload = entry["payload"]
            event = payload["type"]
            if event not in ("task_started", "token_count"):
                continue
            if event == "token_count" and "info" in payload and payload["info"] is None:
                continue
            timestamp = utc_time(entry["timestamp"])
            if previous_time is not None and timestamp < previous_time:
                raise Unavailable("rollout_invalid")
            previous_time = timestamp
            position = (timestamp, info.st_size - remaining)
            if event == "task_started":
                starts.append(position)
                continue
            try:
                counters = token_counts(payload["info"])
                if samples and any(current < previous for current, previous in zip(counters, samples[-1][1])):
                    raise ValueError
            except (KeyError, TypeError, ValueError):
                count_error = "token_usage_invalid"
            else:
                samples.append((position, counters))
    return starts, samples, count_error


def usage_since(starts, samples, count_error, since, parent_start):
    if count_error:
        raise Unavailable(count_error)
    if not starts or not samples or samples[-1][0] <= starts[-1]:
        raise Unavailable("usage_unavailable")
    if parent_start is None:
        # Positions only order entries within the same rollout.
        if any(position[0] == since for position, _ in samples):
            raise Unavailable("boundary_unavailable")
        boundary = (since, 0)
    else:
        boundary = parent_start
    if samples[-1][0] < boundary:
        raise Unavailable("usage_unavailable")
    baseline = next((counters for position, counters in reversed(samples) if position < boundary), None)
    if baseline is None:
        if starts[0] < boundary or samples[0][0] < starts[0]:
            raise Unavailable("baseline_unavailable")
        baseline = (0, 0, 0, 0)
    return {field: latest - before for field, latest, before in zip(COUNTS, samples[-1][1], baseline)}


def report(agents, requested_since):
    since = None
    records = {}
    rows = []
    database_error = None
    try:
        parent_id = os.environ.get("CODEX_THREAD_ID", "")
        if THREAD_ID.fullmatch(parent_id) is None:
            raise Unavailable("parent_unavailable")
        configured_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()
        home = configured_home.resolve(strict=True)
        records = thread_records(home, parent_id, agents)
    except Unavailable as error:
        database_error = str(error)
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        database_error = "database_unavailable"

    for agent in ("/root", *agents):
        row = dict(agent=agent, model=None, reasoning_effort=None, **dict.fromkeys(COUNTS), error=None)
        rows.append(row)
        record = records.get(agent)
        if record is None:
            row["error"] = database_error or "thread_unavailable"
            continue
        _, _, model, effort = record
        if isinstance(model, str) and MODEL.fullmatch(model):
            row["model"] = model
        if effort in EFFORTS:
            row["reasoning_effort"] = effort
        try:
            if agent != "/root" and since is None:
                raise Unavailable("scope_unavailable")
            starts, samples, count_error = read_rollout(home, configured_home, record)
            parent_start = None
            if agent == "/root":
                candidate = requested_since or (starts[-1][0] if starts else None)
                matching_starts = [position for position in starts if position[0] == candidate]
                if len(matching_starts) != 1:
                    raise Unavailable("scope_unavailable")
                parent_start, = matching_starts
                since = candidate
            row.update(usage_since(starts, samples, count_error, since, parent_start))
            if row["model"] is None or row["reasoning_effort"] is None:
                row["error"] = "metadata_unavailable"
        except Unavailable as error:
            row["error"] = str(error)
        except OSError:
            row["error"] = "rollout_unavailable"
        except (KeyError, TypeError, ValueError, RecursionError):
            row["error"] = "rollout_invalid"

    totals = None
    if all(row["total"] is not None for row in rows):
        totals = {field: sum(row[field] for row in rows) for field in COUNTS}
    return dict(since=format_time(since), rows=rows, totals=totals)


def main():
    parser = Parser(prog="usage.py", allow_abbrev=False)
    parser.add_argument("agents", nargs="*", metavar="/root/name")
    parser.add_argument("--since", metavar="UTC-time")
    arguments = parser.parse_intermixed_args()
    if any(AGENT_PATH.fullmatch(agent) is None for agent in arguments.agents):
        parser.error("invalid agent path")
    try:
        since = utc_time(arguments.since) if arguments.since is not None else None
    except ValueError:
        parser.error("invalid start time")
    print(json.dumps(report(tuple(dict.fromkeys(arguments.agents)), since)))


if __name__ == "__main__":
    main()
