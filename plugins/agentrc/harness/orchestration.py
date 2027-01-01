"""Check an orchestration transition using facts confirmed by the parent."""

import argparse
import json
import sys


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


def read_facts():
    facts = json.load(sys.stdin, object_pairs_hook=unique_object)
    if not isinstance(facts, dict) or not REQUIRED_FACTS <= facts.keys():
        raise ValueError("missing facts")
    if facts.keys() - (REQUIRED_FACTS | OPTIONAL_FACTS):
        raise ValueError("unexpected facts")
    if any(type(value) is not bool for value in facts.values()):
        raise ValueError("facts must be boolean")
    return facts


def unique_object(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate fact")
        values[key] = value
    return values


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
    if facts["high_risk"]:
        required.extend(("design_s2_passed", "design_s2_independent"))
    if transition == "edit":
        required.append("reviewer_available")
    if transition == "operate":
        required.append("operation_authorized")
    if transition == "complete":
        required.append("required_checks_passed")
    if transition == "complete" or (transition == "operate" and facts["high_risk"]):
        required.extend(("reviewer_available", "final_review_passed", "final_reviewer_independent"))
        if facts["high_risk"]:
            required.extend(("final_s2_passed", "final_s2_independent"))
    reasons.extend(fact for fact in required if not facts.get(fact, False))
    return reasons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transition", choices=("edit", "operate", "complete"))
    transition = parser.parse_args().transition
    try:
        facts = read_facts()
    except (ValueError, OSError, RecursionError):
        print("invalid_orchestration_facts", file=sys.stderr)
        return 2
    reasons = blockers(transition, facts)
    print(json.dumps({"allowed": not reasons, "reasons": reasons}))
    return 1 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())
