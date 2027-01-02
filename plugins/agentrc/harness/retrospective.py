"""Classify an improvement candidate without reading or submitting project data."""

import json
import sys


PERMISSIONS = ("destination_authorized", "search_authorized", "create_authorized")
BOOLEAN_FIELDS = (*PERMISSIONS, "generalizable", "improvement_possible", "secret_suspected",
                  "s2_required", "s2_passed", "duplicate_scope_confirmed", "draft_destination_confirmed")
HEADINGS = ("分類", "再現条件", "期待と実測", "原因仮説", "改善案", "回帰条件")
TEMPLATES = {
    "repeated_failure": (
        "Agentrc retrospective repeated failure",
        "反復失敗",
        "合成課題で初回の検証を失敗させ、条件を変えずに同じ確認を繰り返す。",
        "期待は再試行前の原因の切り分け。実測では、同じ原因または同一条件で失敗を繰り返した。",
        "前回の失敗条件や再試行の上限が記録されていない可能性がある。",
        "再試行前に変更点と根拠を照合する手順を検討する。",
        "同一条件の失敗後、根拠のない再試行が止まることを合成課題で確認する。",
    ),
    "excessive_delegation": (
        "Agentrc retrospective excessive delegation",
        "過剰委譲",
        "合成課題で同じ役割・同じ範囲の追加依頼を計画する。",
        "期待は必要な独立性を保って重複を抑えること。実測では、既存の担当や有効な証拠で足りる範囲を重複して委譲した。",
        "既存担当の再利用と新規起動の比較が不足している可能性がある。",
        "追加依頼前に有効な証拠、担当の独立性、再利用の可否を照合する手順を検討する。",
        "必須レビューを維持しながら重複する割当を避けられることを合成課題で確認する。",
    ),
    "missing_procedure": (
        "Agentrc retrospective missing procedure",
        "手順不足",
        "合成課題で必要な確認手順の記載がない工程に進もうとする。",
        "期待は事前条件と判断根拠を確認できること。実測では、必要な確認や判断の手順が欠け、作業の停止または手戻りが起きた。",
        "参照先や作業を止める条件が手順に不足している可能性がある。",
        "既存手順に必要な参照先と確認条件を追加する案を検討する。",
        "手順だけで事前条件を確認し、不明なときに停止できることを合成課題で確認する。",
    ),
}
ENUM_FIELDS = {
    "trigger": ("major_problem", "completion"),
    "category": ("none", *TEMPLATES),
    "duplicate_check": ("not_started", "clear", "duplicate", "incomplete", "failed"),
    "submission": ("not_attempted", "registered", "failed", "unknown"),
}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError


def validate(record):
    if not isinstance(record, dict) or record.keys() != {*BOOLEAN_FIELDS, *ENUM_FIELDS}:
        raise ValueError
    if any(type(record[field]) is not bool for field in BOOLEAN_FIELDS):
        raise ValueError
    if any(record[field] not in values for field, values in ENUM_FIELDS.items()):
        raise ValueError


def result(action, reason, category=None):
    candidate = None
    if category is not None:
        title, *sections = TEMPLATES[category]
        candidate = dict(
            id=category,
            search_query="is:issue",
            title=title,
            body="\n\n".join(f"## {heading}\n\n{section}" for heading, section in zip(HEADINGS, sections)),
        )
    return dict(action=action, reason=reason, candidate=candidate)


def evaluate(record):
    validate(record)
    category = record["category"]
    submission = record["submission"]
    duplicate_check = record["duplicate_check"]

    if record["secret_suspected"]:
        return result("stop", "secret_suspected")
    if category == "none" or not record["improvement_possible"]:
        return result("skip", "no_improvement")
    if not record["generalizable"]:
        return result("skip", "case_specific")

    if submission == "registered":
        return result("registered", "issue_confirmed")
    if submission != "not_attempted":
        return result("stop", f"submission_{submission}")

    if not all(record[field] for field in PERMISSIONS):
        return result("draft", "permission_unconfirmed", category)
    if record["s2_required"] and not record["s2_passed"]:
        return result("stop", "s2_unconfirmed")
    if duplicate_check == "not_started":
        return result("search", "duplicate_check_needed", category)
    if duplicate_check != "clear":
        return result("stop", f"duplicate_check_{duplicate_check}")
    if not record["duplicate_scope_confirmed"]:
        return result("stop", "duplicate_scope_unconfirmed")
    if not record["draft_destination_confirmed"]:
        return result("draft", "preflight_unconfirmed", category)
    return result("create", "checks_passed", category)


def main():
    try:
        if len(sys.argv) != 1:
            raise ValueError
        record = json.load(sys.stdin, object_pairs_hook=unique_object, parse_constant=reject_constant)
        decision = evaluate(record)
    except (ValueError, OSError, RecursionError):
        print("invalid_retrospective_input", file=sys.stderr)
        return 2
    print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
