"""Replay the parent's trusted assignment ledger and check a proposed event."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sys


ROOT = "root"
REVIEW_ROLES = {"reviewer", "security-reviewer"}
READ_ONLY_ROLES = REVIEW_ROLES | {"analyst", "validator"}
ROLES = READ_ONLY_ROLES | {"implementer", "tester"}
SCOPE_FIELDS = {"permissions", "read_paths", "write_paths"}
EVENT_FIELDS = {
    "reserve": {"parent", "role", "mode", "scope_enforced"} | SCOPE_FIELDS,
    "start": set(),
    "stop": set(),
    "release": {"confirmed", "outcome"},
}


class Denied(Exception):
    """A fixed reason for rejecting a ledger event."""


@dataclass(frozen=True)
class Scope:
    permissions: set[str]
    read_paths: list[str]
    write_paths: list[str]

    def within(self, outer):
        return (
            self.permissions <= outer.permissions
            and all(any(contains(base, path) for base in outer.read_paths) for path in self.read_paths)
            and all(any(contains(base, path) for base in outer.write_paths) for path in self.write_paths)
        )


@dataclass
class Assignment:
    parent: str
    role: str
    mode: str
    depth: int
    scope: Scope
    lineage: str
    status: str = "reserved"
    started: bool = False


def require_fields(record, required, optional=()):
    if not isinstance(record, dict) or not required <= record.keys():
        raise ValueError
    if record.keys() - required - set(optional):
        raise ValueError


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def is_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value)


def is_path(value):
    return isinstance(value, str) and value.startswith("/") and "\0" not in value and (
        value == "/" or all(part not in {"", ".", ".."} for part in value.split("/")[1:])
    )


def contains(base, path):
    return base == path or path.startswith(base.rstrip("/") + "/")


def parse_scope(record):
    permissions = record["permissions"]
    if not isinstance(permissions, list) or any(item not in ("read", "write") for item in permissions):
        raise ValueError
    if len(set(permissions)) != len(permissions):
        raise ValueError
    for permission in ("read", "write"):
        paths = record[f"{permission}_paths"]
        if not isinstance(paths, list) or any(not is_path(path) for path in paths):
            raise ValueError
        if len(set(paths)) != len(paths) or bool(paths) != (permission in permissions):
            raise ValueError
    return Scope(set(permissions), record["read_paths"], record["write_paths"])


class Ledger:
    def __init__(self, root, max_active, max_depth):
        self.root = root
        self.max_active = max_active
        self.max_depth = max_depth
        self.assignments = {}
        self.active = {}
        self.unfinished = set()
        self.revision = 0

    def parent_lineage(self, parent_id):
        return ROOT if parent_id == ROOT else self.assignments[parent_id].lineage

    def unfinished_children(self, lineage):
        return [
            self.assignments[child_id] for child_id in self.unfinished
            if self.parent_lineage(self.assignments[child_id].parent) == lineage
        ]

    def reserve(self, assignment_id, event, scope):
        parent_id, role, mode = event["parent"], event["role"], event["mode"]
        if assignment_id in self.assignments:
            raise Denied("duplicate_assignment")
        if not event["scope_enforced"]:
            raise Denied("scope_not_enforced")
        parent = self.active.get(parent_id)
        if parent_id == ROOT and mode != "direct":
            raise Denied("invalid_proxy_parent")
        if parent_id != ROOT and (parent is None or parent.status != "active"):
            raise Denied("parent_unavailable")
        depth = parent.depth + 1 if parent else 1
        if depth > self.max_depth:
            raise Denied("depth_limit")
        if parent:
            if parent.role != "implementer" or role in REVIEW_ROLES:
                raise Denied("parent_role")
            if not event.get("parent_write_paused", False):
                raise Denied("parent_write_not_paused")
        parent_scope = parent.scope if parent else self.root
        if not scope.within(parent_scope) or (role in READ_ONLY_ROLES and scope.write_paths):
            raise Denied("scope_escalation")

        resumed = event.get("resumes")
        lineage = assignment_id
        if resumed is not None:
            if resumed not in self.unfinished:
                raise Denied("resume_unavailable")
            previous = self.assignments[resumed]
            if previous.role != role or self.parent_lineage(previous.parent) != self.parent_lineage(parent_id):
                raise Denied("resume_scope_changed")
            if not scope.within(previous.scope):
                raise Denied("scope_escalation")
            lineage = previous.lineage
            if any(not child.scope.within(scope) for child in self.unfinished_children(lineage)):
                raise Denied("unfinished_child_scope")

        if len(self.active) >= self.max_active:
            raise Denied("active_limit")
        if role not in REVIEW_ROLES and self.max_active > 1:
            non_review_count = sum(item.role not in REVIEW_ROLES for item in self.active.values())
            if non_review_count >= self.max_active - 1:
                raise Denied("review_slot_reserved")
        for other_id, other in self.active.items():
            if other_id == parent_id:
                continue
            if any(
                contains(path, their_path) or contains(their_path, path)
                for path in scope.write_paths for their_path in other.scope.write_paths
            ):
                raise Denied("write_overlap")

        assignment = Assignment(parent_id, role, mode, depth, scope, lineage)
        self.assignments[assignment_id] = self.active[assignment_id] = assignment
        if resumed is not None:
            self.unfinished.remove(resumed)

    def release(self, assignment_id, assignment, event):
        if not event["confirmed"]:
            raise Denied("termination_unconfirmed")
        if any(other.parent == assignment_id for other in self.active.values()):
            raise Denied("children_still_active")
        if event["outcome"] == "finished":
            if not assignment.started:
                raise Denied("invalid_transition")
            if self.unfinished_children(assignment.lineage):
                raise Denied("unfinished_children")
        else:
            self.unfinished.add(assignment_id)
        del self.active[assignment_id]

    def apply(self, event):
        if not isinstance(event, dict):
            raise ValueError
        event_type = event.get("type")
        if not isinstance(event_type, str) or event_type not in EVENT_FIELDS:
            raise ValueError
        optional = {"parent_write_paused", "resumes"} if event_type == "reserve" else ()
        require_fields(event, {"type", "id"} | EVENT_FIELDS[event_type], optional)
        assignment_id = event["id"]
        if not is_id(assignment_id) or assignment_id == ROOT:
            raise ValueError

        if event_type == "reserve":
            if (
                not is_id(event["parent"])
                or not isinstance(event["role"], str) or event["role"] not in ROLES
                or event["mode"] not in ("direct", "proxy")
                or type(event["scope_enforced"]) is not bool
                or type(event.get("parent_write_paused", False)) is not bool
                or ("resumes" in event and not is_id(event["resumes"]))
            ):
                raise ValueError
            scope = parse_scope(event)
            if not scope.permissions:
                raise ValueError
            self.reserve(assignment_id, event, scope)
        else:
            if event_type == "release" and (
                type(event["confirmed"]) is not bool or event["outcome"] not in ("finished", "unfinished")
            ):
                raise ValueError
            assignment = self.active.get(assignment_id)
            if assignment is None:
                raise Denied("assignment_not_active")
            if event_type == "start" and assignment.status == "reserved":
                if assignment.parent != ROOT and self.active[assignment.parent].status != "active":
                    raise Denied("parent_unavailable")
                assignment.status = "active"
                assignment.started = True
            elif event_type == "stop" and assignment.status != "stopping":
                assignment.status = "stopping"
            elif event_type == "release":
                self.release(assignment_id, assignment, event)
            else:
                raise Denied("invalid_transition")
        self.revision += 1

    def snapshot(self):
        return {
            "revision": self.revision,
            "active": [
                {
                    "id": assignment_id, "parent": item.parent, "role": item.role,
                    "mode": item.mode, "depth": item.depth, "status": item.status,
                }
                for assignment_id, item in self.active.items()
            ],
            "unfinished": sorted(self.unfinished),
        }


def check(record):
    require_fields(record, {"limits", "root", "expected_revision", "events"}, {"next_event"})
    limits, root = record["limits"], record["root"]
    require_fields(limits, {"max_active", "max_depth"})
    require_fields(root, SCOPE_FIELDS)
    max_active, max_depth = limits["max_active"], limits["max_depth"]
    events, expected_revision = record["events"], record["expected_revision"]
    if (
        type(max_active) is not int or not 0 <= max_active <= 3
        or type(max_depth) is not int or not 0 <= max_depth <= 2
        or type(expected_revision) is not int or expected_revision < 0
        or not isinstance(events, list)
    ):
        raise ValueError
    ledger = Ledger(parse_scope(root), max_active, max_depth)
    if len(events) != expected_revision:
        return {"allowed": False, "reasons": ["stale_revision"]}
    try:
        for event in events:
            ledger.apply(event)
    except Denied:
        return {"allowed": False, "reasons": ["invalid_history"]}
    reasons = []
    if "next_event" in record:
        try:
            ledger.apply(record["next_event"])
        except Denied as exc:
            reasons.append(str(exc))
    return {"allowed": not reasons, "reasons": reasons, **ledger.snapshot()}


def main():
    try:
        result = check(json.load(sys.stdin, object_pairs_hook=unique_object))
    except (ValueError, OSError, RecursionError):
        print("invalid_budget_input", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["allowed"] else 1


if __name__ == "__main__":
    sys.exit(main())
