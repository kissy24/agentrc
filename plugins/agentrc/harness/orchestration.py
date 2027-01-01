"""Check an orchestration transition using facts confirmed by the parent."""

import argparse
import hashlib
import json
import os
import re
import stat
import struct
import sys
from contextlib import contextmanager
from itertools import chain


REQUIRED_FACTS = {
    "active",
    "medium_or_larger",
    "high_risk",
    "pending_decision",
    "requirements_changed",
    "resume_pending",
    "blocking_findings",
}
OPTIONAL_FACTS = {
    "remediation_authorized",
    "plan_approved",
    "reviewer_available",
    "design_s2_passed",
    "design_s2_independent",
    "operation_authorized",
    "final_review_passed",
    "final_reviewer_independent",
    "final_s2_passed",
    "final_s2_independent",
    "required_checks_passed",
}
EVIDENCE_KINDS = {"check", "review", "design_s2", "final_s2"}
RESULTS = {"passed", "failed", "blocked", "pending", "skipped", "invalidated", "not_run"}
SNAPSHOT_FIELDS = {"head", "index", "worktree", "scope", "context"}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
GIT_METADATA_LIMIT = 128 * 1024 * 1024


def read_facts(facts):
    if not isinstance(facts, dict) or not REQUIRED_FACTS <= facts.keys():
        raise ValueError("missing facts")
    if facts.keys() - (REQUIRED_FACTS | OPTIONAL_FACTS | {"evidence"}):
        raise ValueError("unexpected facts")
    if any(type(value) is not bool for key, value in facts.items() if key != "evidence"):
        raise ValueError("facts must be boolean")
    return facts


def unique_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate key")
        values[key] = value
    return values


def fields(value, required, optional=()):
    if not isinstance(value, dict) or not required <= value.keys() <= required | set(optional):
        raise ValueError("unexpected evidence fields")


def token(value):
    if not isinstance(value, str) or not TOKEN.fullmatch(value):
        raise ValueError("expected an identifier")
    return value


def relative_path(value):
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("invalid relative path")
    if any(part in ("", ".", "..", ".git") for part in value.split("/")):
        raise ValueError("invalid relative path")
    return os.fsencode(value)


def absolute_path(value):
    if (not isinstance(value, str) or not value.startswith("/") or value.startswith("//")
            or value == "/" or value != os.path.normpath(value) or "\0" in value):
        raise ValueError("expected a canonical absolute target path")


def validate_snapshot(snapshot):
    fields(snapshot, SNAPSHOT_FIELDS)
    if snapshot["head"] is not None:
        if not OID.fullmatch(token(snapshot["head"]).encode("ascii")):
            raise ValueError("invalid HEAD")
    for key in SNAPSHOT_FIELDS - {"head"}:
        value = snapshot[key]
        if value is None and key in {"index", "scope"}:
            continue
        if not isinstance(value, str) or not SHA256.fullmatch(value):
            raise ValueError("invalid fingerprint")


def validate_measurement(value, result):
    if value is None and result != "passed":
        return
    if isinstance(value, dict):
        fields(value, {"exit_code"})
        code = value["exit_code"]
        if type(code) is not int or not -255 <= code <= 255:
            raise ValueError("invalid exit code")
        if code != 0 and result == "passed":
            raise ValueError("inconsistent exit code")
    elif type(value) is not int:
        token(value)


def validate_evidence(evidence):
    fields(evidence, {"target", "requirements", "conditions", "authors", "testers", "records"}, {"design"})
    target = evidence["target"]
    fields(target, {"kind", "root"}, {"git_dir", "common_dir"})
    if target["kind"] not in ("git", "files"):
        raise ValueError("unsupported target kind")
    absolute_path(target["root"])
    if "git_dir" in target or "common_dir" in target:
        if target["kind"] != "git" or not {"git_dir", "common_dir"} <= target.keys():
            raise ValueError("expected both Git metadata paths")
        absolute_path(target["git_dir"])
        absolute_path(target["common_dir"])
        if target["git_dir"] == target["common_dir"]:
            raise ValueError("expected separate Git metadata directories")
    token(evidence["requirements"])
    if "design" in evidence:
        token(evidence["design"])
    for role in ("authors", "testers"):
        people = evidence[role]
        if not isinstance(people, list) or (role == "authors" and not people):
            raise ValueError("missing roster")
        if len(set(map(token, people))) != len(people):
            raise ValueError("duplicate assignee")

    conditions = evidence["conditions"]
    if not isinstance(conditions, dict) or not conditions:
        raise ValueError("missing conditions")
    for condition_id, condition in conditions.items():
        token(condition_id)
        fields(condition, {"kind", "assignee", "procedure", "environment"}, {"paths"})
        kind = token(condition["kind"])
        if kind not in EVIDENCE_KINDS or (kind == "design_s2" and "design" not in evidence):
            raise ValueError("invalid evidence kind")
        for key in ("assignee", "procedure", "environment"):
            token(condition[key])
        if "paths" in condition:
            paths = condition["paths"]
            if kind != "check" or not isinstance(paths, list) or not paths:
                raise ValueError("invalid evidence scope")
            if len(set(map(relative_path, paths))) != len(paths):
                raise ValueError("duplicate scope path")

    records = evidence["records"]
    if not isinstance(records, list):
        raise ValueError("expected an ordered record list")
    for record in records:
        fields(record, {"condition", "assignee", "started", "finished", "result", "measurement"})
        if token(record["condition"]) not in conditions:
            raise ValueError("record references an unknown condition")
        token(record["assignee"])
        result = token(record["result"])
        if result not in RESULTS:
            raise ValueError("invalid result")
        for boundary in ("started", "finished"):
            if record[boundary] is not None or result == "passed":
                validate_snapshot(record[boundary])
        validate_measurement(record["measurement"], result)
    return evidence


def file_state(information):
    return (information.st_dev, information.st_ino, information.st_mode, information.st_nlink,
            information.st_size, information.st_mtime_ns, information.st_ctime_ns)


def check_unchanged(before, after):
    if file_state(before) != file_state(after):
        raise ValueError("target changed during fingerprinting")


@contextmanager
def open_at(parent, name, flags):
    fd = os.open(name, flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def directory_path(parent, components):
    current = os.dup(parent)
    try:
        for component in components:
            next_fd = os.open(component, DIRECTORY_FLAGS, dir_fd=current)
            os.close(current)
            current = next_fd
        yield current
    finally:
        os.close(current)


def read_file(parent, name, *, digest=False):
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError("unsupported regular file")
    with open_at(parent, name, FILE_FLAGS) as fd:
        check_unchanged(before, os.fstat(fd))
        with os.fdopen(fd, "rb", closefd=False) as stream:
            if digest:
                result = hashlib.file_digest(stream, "sha256").digest()
            else:
                result = stream.read(GIT_METADATA_LIMIT + 1)
                if len(result) > GIT_METADATA_LIMIT:
                    raise ValueError("Git metadata exceeds the supported size")
        check_unchanged(before, os.fstat(fd))
    check_unchanged(before, os.stat(name, dir_fd=parent, follow_symlinks=False))
    return result


def optional_file(parent, name):
    try:
        return read_file(parent, name)
    except FileNotFoundError:
        return None


def git_ref(metadata, reference):
    components = reference.split(b"/")
    if (len(components) < 3 or components[0] != b"refs" or b".." in reference or b"@{" in reference
            or any(part.startswith(b".") or part.endswith((b".", b".lock")) or not part for part in components)
            or any(byte <= 32 or byte == 127 or byte in b"~^:?*[\\" for byte in reference)):
        raise ValueError("invalid Git ref")
    try:
        with directory_path(metadata, components[:-1]) as directory:
            loose = optional_file(directory, components[-1])
    except FileNotFoundError:
        loose = None
    if loose is not None:
        return loose
    packed = optional_file(metadata, "packed-refs") or b""
    matches = [line.split(b" ")[0] for line in packed.split(b"\n") if line.endswith(b" " + reference)]
    if len(matches) > 1:
        raise ValueError("ambiguous Git ref")
    return matches[0] if matches else None


def git_head(metadata, shared):
    value = read_file(metadata, "HEAD")
    references = set()
    while value.startswith(b"ref: "):
        reference = value[5:].removesuffix(b"\n")
        if metadata != shared and not reference.startswith(b"refs/heads/"):
            raise ValueError("unsupported linked worktree HEAD ref")
        if reference in references or len(references) >= 8:
            raise ValueError("cyclic or deep Git refs")
        references.add(reference)
        value = git_ref(shared, reference)
        if value is None:
            if len(references) != 1 or not reference.startswith(b"refs/heads/"):
                raise ValueError("missing Git ref")
            return None, reference
    value = value.removesuffix(b"\n")
    if not OID.fullmatch(value) or not value.strip(b"0"):
        raise ValueError("invalid Git HEAD")
    return value.decode("ascii"), b""


def git_index(data, head):
    if data is None:
        return None
    if len(data) < 32 or data[:4] != b"DIRC":
        raise ValueError("invalid Git index")
    version, count = struct.unpack_from(">2I", data, 4)
    if version not in (2, 3, 4):
        raise ValueError("unsupported Git index version")
    algorithms = {40: "sha1", 64: "sha256"}
    if head is not None:
        algorithms = {len(head): algorithms[len(head)]}
    for length, algorithm in algorithms.items():
        end = len(data) - length // 2
        payload = memoryview(data)[:end]
        if end >= 12 and hashlib.new(algorithm, payload).digest() == data[end:]:
            break
    else:
        raise ValueError("invalid Git index checksum")

    # Git index versions 2–4 share fixed entry fields. V4 compresses each path using the previous one.
    offset, previous = 12, b""
    for _ in range(count):
        entry = offset
        mode = struct.unpack_from(">I", payload, entry + 24)[0]
        if mode not in (0o100644, 0o100755, 0o120000):
            raise ValueError("unsupported Git index entry")
        flag_offset = entry + 40 + length // 2
        flags = struct.unpack_from(">H", payload, flag_offset)[0]
        offset = flag_offset + (4 if flags & 0x4000 else 2)
        prefix = b""
        if version == 4:
            byte = payload[offset]
            remove = byte & 0x7F
            while byte & 0x80:
                offset += 1
                byte = payload[offset]
                remove = ((remove + 1) << 7) | (byte & 0x7F)
                if remove > len(previous):
                    raise ValueError("invalid compressed Git index path")
            if remove > len(previous):
                raise ValueError("invalid compressed Git index path")
            prefix = previous[:len(previous) - remove]
            offset += 1
        terminator = data.find(b"\0", offset, end)
        if terminator < 0:
            raise ValueError("unterminated Git index path")
        previous = prefix + data[offset:terminator]
        if not previous or any(part in (b"", b".", b"..", b".git") for part in previous.split(b"/")):
            raise ValueError("invalid Git index path")
        offset = terminator + 1
        if version != 4:
            offset = entry + ((offset - entry + 7) & ~7)

    # An unrecognized mandatory extension can hide index entries, as with split and sparse indexes.
    while offset < end:
        signature, size = struct.unpack_from(">4sI", payload, offset)
        if not 65 <= signature[0] <= 90:
            raise ValueError("unsupported mandatory Git index extension")
        offset += 8 + size
    if offset != end:
        raise ValueError("invalid Git index length")
    return hashlib.sha256(data).hexdigest()


def metadata_state(metadata, shared):
    for directory in {metadata, shared}:
        if "reftable" in os.listdir(directory):
            raise ValueError("unsupported Git ref storage")
    head, unborn = git_head(metadata, shared)
    index = git_index(optional_file(metadata, "index"), head)
    return head, index, unborn


def check_pointer(value, base, expected):
    value = value.removesuffix(b"\n")
    if (b"\n" in value or b"\r" in value or value != value.rstrip()
            or value not in (os.fsencode(expected), os.fsencode(os.path.relpath(expected, base)))):
        raise ValueError("Git metadata pointer does not match the authorized path")


def git_state(filesystem, root, target):
    if ".git" not in os.listdir(root):
        raise ValueError("expected a Git working tree")
    if "git_dir" not in target:
        with open_at(root, ".git", DIRECTORY_FLAGS) as metadata:
            if "commondir" in os.listdir(metadata):
                raise ValueError("Git metadata paths were not provided")
            return metadata_state(metadata, metadata)

    worktree = target["root"]
    git_dir = target["git_dir"]
    common_dir = target["common_dir"]
    pointer = read_file(root, ".git")
    if not pointer.startswith(b"gitdir: "):
        raise ValueError("expected a linked Git working tree")
    check_pointer(pointer.removeprefix(b"gitdir: "), worktree, git_dir)
    with directory_path(filesystem, git_dir[1:].split("/")) as metadata:
        check_pointer(read_file(metadata, "gitdir"), git_dir, os.path.join(worktree, ".git"))
        check_pointer(read_file(metadata, "commondir"), git_dir, common_dir)
        with directory_path(filesystem, common_dir[1:].split("/")) as shared:
            return metadata_state(metadata, shared)


def digest_parts(parts):
    digest = hashlib.sha256()
    for part in parts:
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.hexdigest()


def walk_target(parent, name, path, entries, device=None, git_root=False):
    information = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if device is not None and device != information.st_dev:
        raise ValueError("unsupported mount in target")
    mode = information.st_mode
    content = b""
    if stat.S_ISDIR(mode):
        with open_at(parent, name, DIRECTORY_FLAGS) as directory:
            check_unchanged(information, os.fstat(directory))
            for child in os.listdir(directory):
                if child.casefold() == ".git":
                    if git_root and child == ".git":
                        continue
                    raise ValueError("unsupported nested Git metadata")
                child_path = path + b"/" + os.fsencode(child) if path else os.fsencode(child)
                walk_target(directory, child, child_path, entries, information.st_dev)
            check_unchanged(information, os.fstat(directory))
    elif stat.S_ISREG(mode):
        content = read_file(parent, name, digest=True)
    elif stat.S_ISLNK(mode) and path:
        content = hashlib.sha256(os.readlink(os.fsencode(name), dir_fd=parent)).digest()
    else:
        raise ValueError("unsupported target entry")
    check_unchanged(information, os.stat(name, dir_fd=parent, follow_symlinks=False))
    entries[path] = mode.to_bytes(4, "big") + content


def target_state(target):
    components = target["root"][1:].split("/")
    name = components[-1]
    if any(part.casefold() == ".git" for part in components):
        raise ValueError("Git metadata is outside the evidence target")
    is_git = target["kind"] == "git"
    with open_at(None, "/", DIRECTORY_FLAGS) as filesystem:
        with directory_path(filesystem, components[:-1]) as parent:
            entries = {}
            if is_git:
                with open_at(parent, name, DIRECTORY_FLAGS) as root:
                    before = os.fstat(root)
                    head, index, unborn = git_state(filesystem, root, target)
                    walk_target(root, ".", b"", entries, git_root=True)
                    if (head, index, unborn) != git_state(filesystem, root, target):
                        raise ValueError("Git metadata changed during fingerprinting")
                    check_unchanged(before, os.stat(name, dir_fd=parent, follow_symlinks=False))
            else:
                walk_target(parent, name, b"", entries)
                head, index, unborn = None, None, b""
    return head, index, unborn, entries


def tree_fingerprint(entries, unborn, paths=()):
    if any(path not in entries for path in paths):
        raise ValueError("evidence scope is missing")
    selected = [path for path in sorted(entries) if not path or not paths or any(
        path == dependency or path.startswith(dependency + b"/") or dependency.startswith(path + b"/")
        for dependency in paths
    )]
    if paths and any(stat.S_ISLNK(int.from_bytes(entries[path][:4], "big")) for path in selected):
        raise ValueError("evidence scope contains a symbolic link")
    paired = (part for path in selected for part in (path, entries[path]))
    return digest_parts(chain((unborn,), paired))


def snapshots(evidence):
    target = evidence["target"]
    head, index, unborn, entries = target_state(target)
    worktree = tree_fingerprint(entries, unborn)
    current = {}
    for condition_id, condition in evidence["conditions"].items():
        paths = tuple(map(relative_path, condition.get("paths", ())))
        if paths and not stat.S_ISDIR(int.from_bytes(entries[b""][:4], "big")):
            raise ValueError("scoped evidence requires a directory target")
        context = {
            "target": target,
            "id": condition_id,
            "requirements": evidence["requirements"],
            "condition": condition,
        }
        if condition["kind"] == "design_s2":
            context["design"] = evidence["design"]
        current[condition_id] = {
            "head": head,
            "index": index,
            "worktree": worktree,
            "scope": tree_fingerprint(entries, unborn, paths) if paths else None,
            "context": hashlib.sha256(json.dumps(context, sort_keys=True).encode("ascii")).hexdigest(),
        }
    return current


def current_record(record, condition, current):
    if record is None or record["result"] != "passed" or record["assignee"] != condition["assignee"]:
        return False
    started = record["started"]
    if started != record["finished"] or started["context"] != current["context"]:
        return False
    if condition["kind"] == "design_s2":
        return True
    if started == current:
        return True
    return current["scope"] is not None and all(started[key] == current[key] for key in ("head", "index", "scope"))


def remaining_conditions(evidence, current):
    latest = {record["condition"]: record for record in evidence["records"]}
    conditions = evidence["conditions"]
    check_assignees = {condition["assignee"] for condition in conditions.values()
                       if condition["kind"] == "check"}
    contributors = set(evidence["authors"]) | set(evidence["testers"]) | check_assignees
    reviewers = {condition["assignee"] for condition in conditions.values()
                 if condition["kind"] == "review"}
    s2_reviewers = {condition["assignee"] for condition in conditions.values()
                    if condition["kind"] in {"design_s2", "final_s2"}}
    review_conflicts = contributors | (reviewers & s2_reviewers)
    remaining = []
    for condition_id, condition in conditions.items():
        kind = condition["kind"]
        assignee = condition["assignee"]
        if kind != "check" and assignee in review_conflicts:
            remaining.append(condition_id)
        elif not current_record(latest.get(condition_id), condition, current[condition_id]):
            remaining.append(condition_id)
    return remaining


def evidence_blockers(evidence, high_risk):
    if evidence is None:
        return ["evidence"]
    validate_evidence(evidence)
    current = snapshots(evidence)
    kinds = {condition["kind"] for condition in evidence["conditions"].values()}
    required = ["check", "review", "design_s2", "final_s2"] if high_risk else ["check", "review"]
    return [kind for kind in required if kind not in kinds] + remaining_conditions(evidence, current)


def blockers(transition, facts):
    reasons = []
    if not facts["active"]:
        reasons.append("active")
    for fact in ("pending_decision", "requirements_changed", "resume_pending"):
        if facts[fact]:
            reasons.append(fact)
    remediation_allowed = transition == "edit" and facts.get("remediation_authorized", False)
    if facts["blocking_findings"] and not remediation_allowed:
        reasons.append("blocking_findings")

    required = []
    if facts["medium_or_larger"]:
        required.append("plan_approved")
    final_gate = transition == "complete" or (transition == "operate" and facts["high_risk"])
    if facts["high_risk"] and not final_gate:
        required.extend(("design_s2_passed", "design_s2_independent"))
    if transition == "edit" or final_gate:
        required.append("reviewer_available")
    if transition == "operate":
        required.append("operation_authorized")
    reasons.extend(fact for fact in required if not facts.get(fact, False))
    if final_gate:
        reasons.extend(evidence_blockers(facts.get("evidence"), facts["high_risk"]))
    return reasons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transition", choices=("edit", "operate", "complete", "snapshot", "resume"))
    transition = parser.parse_args().transition
    try:
        payload = json.load(sys.stdin, object_pairs_hook=unique_object)
        if transition in ("snapshot", "resume"):
            evidence = validate_evidence(payload)
            current = snapshots(evidence)
            report = {"snapshots": current} if transition == "snapshot" else {
                "remaining": remaining_conditions(evidence, current),
            }
            print(json.dumps(report))
            return 0
        reasons = blockers(transition, read_facts(payload))
    except (ValueError, OSError, RecursionError, IndexError, struct.error):
        print("invalid_orchestration_facts", file=sys.stderr)
        return 2
    print(json.dumps({"allowed": not reasons, "reasons": reasons}))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
