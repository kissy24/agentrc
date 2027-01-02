"""Compare the parent's fixed candidates without authorizing any action."""

import argparse
from datetime import datetime
import json
import re
import sys


PHASES = ("initial", "additional", "redelegation")
LEVELS = ("low", "medium", "high")
STRATEGIES = ("direct", "delegate", "swarm", "race", "adversarial")
FACTORS = ("complexity", "risk", "uncertainty", "scope", "parallelism", "context", "coordination", "rework")
COSTS = ("execution", "context", "coordination", "rework", "waiting")
CHECKS = ("approval", "permissions", "quality", "verification", "review", "budget")
COUNTS = ("uncached", "cached", "output", "total")


def require_fields(record, required, optional=()):
    if not isinstance(record, dict) or not set(required) <= record.keys():
        raise ValueError
    if record.keys() - set(required) - set(optional):
        raise ValueError


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(value)


def validate_counts(record):
    counts = [record[field] for field in COUNTS]
    if any(type(value) is not int or value < 0 for value in counts) or sum(counts[:-1]) != counts[-1]:
        raise ValueError


def summarize_usage(record):
    summary = dict.fromkeys(("since", "measured_rows", "missing_rows", "totals", "measured_subtotal"))
    if "usage" not in record:
        return dict(summary, status="not_provided")

    report = record["usage"]
    require_fields(report, ("since", "rows", "totals"))
    since, rows, totals = report["since"], report["rows"], report["totals"]
    if since is not None:
        if not isinstance(since, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?Z", since
        ):
            raise ValueError
        datetime.fromisoformat(since[:-1])
    if not isinstance(rows, list) or not rows:
        raise ValueError

    measured = []
    for row in rows:
        require_fields(row, COUNTS, ("agent", "model", "reasoning_effort", "error"))
        if any(row[field] is not None for field in COUNTS):
            validate_counts(row)
            measured.append(row)
    missing = len(rows) - len(measured)
    subtotal = {field: sum(row[field] for row in measured) for field in COUNTS} if measured else None
    if measured and since is None:
        raise ValueError
    if missing:
        if totals is not None:
            raise ValueError
        summary.update(status="partial" if measured else "unavailable", measured_subtotal=subtotal)
    else:
        require_fields(totals, COUNTS)
        validate_counts(totals)
        if totals != subtotal:
            raise ValueError
        summary.update(status="measured", totals=subtotal)
    return dict(summary, since=since, measured_rows=len(measured), missing_rows=missing)


def score_candidate(candidate):
    require_fields(candidate, ("id", "strategy", "cost", "confidence", "reason", "checks"))
    identifier, reason = candidate["id"], candidate["reason"]
    if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", identifier):
        raise ValueError
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError
    if candidate["strategy"] not in STRATEGIES or candidate["confidence"] not in LEVELS:
        raise ValueError

    cost, checks = candidate["cost"], candidate["checks"]
    require_fields(cost, COSTS)
    require_fields(checks, CHECKS)
    if any(type(value) is not int or not 0 <= value <= 3 for value in cost.values()):
        raise ValueError
    if any(type(value) is not bool for value in checks.values()):
        raise ValueError
    excluded_by = [field for field in CHECKS if not checks[field]]
    return dict(candidate, relative_cost=None if excluded_by else sum(cost.values()), excluded_by=excluded_by)


def select_candidate(candidates):
    eligible = [candidate for candidate in candidates if not candidate["excluded_by"]]
    if not eligible:
        return None, "no_eligible_candidates"

    lowest_cost = min(candidate["relative_cost"] for candidate in eligible)
    lowest = [candidate for candidate in eligible if candidate["relative_cost"] == lowest_cost]
    if len(lowest) == 1:
        return lowest[0]["id"], "lowest_relative_cost"

    confidence = max(LEVELS.index(candidate["confidence"]) for candidate in lowest)
    finalists = [candidate for candidate in lowest if candidate["confidence"] == LEVELS[confidence]]
    reason = "higher_confidence_at_equal_cost" if len(finalists) == 1 else "parent_order_at_equal_cost_and_confidence"
    return finalists[0]["id"], reason


def compare(record):
    require_fields(record, ("phase", "factors", "candidates"), ("usage",))
    phase, factors, candidates = record["phase"], record["factors"], record["candidates"]
    require_fields(factors, FACTORS)
    if phase not in PHASES or any(level not in LEVELS for level in factors.values()) or not isinstance(candidates, list):
        raise ValueError
    candidates = [score_candidate(candidate) for candidate in candidates]
    if len({candidate["id"] for candidate in candidates}) != len(candidates):
        raise ValueError
    selected, reason = select_candidate(candidates)
    return dict(
        phase=phase, factors=factors, selected=selected, selection_reason=reason,
        candidates=candidates, usage=summarize_usage(record),
    )


def main():
    argparse.ArgumentParser(description=__doc__, allow_abbrev=False).parse_args()
    try:
        result = compare(json.load(sys.stdin, object_pairs_hook=unique_object, parse_constant=reject_constant))
    except (ValueError, OSError, RecursionError):
        print("invalid_estimate_input", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["selected"] is not None else 1


if __name__ == "__main__":
    sys.exit(main())
