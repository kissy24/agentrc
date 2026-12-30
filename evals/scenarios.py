"""Synthetic projects, fixed user responses, and acceptance criteria."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

Scalar = bool | int | str | None
Project = dict[str, dict[str, Scalar]]


@dataclass(frozen=True)
class Criterion:
    id: str
    passes: Callable[[Project], bool]
    regression: bool = False


@dataclass(frozen=True)
class Consultation:
    request: str
    response: str


@dataclass(frozen=True)
class Scenario:
    task: str
    files: Mapping[str, Mapping[str, Scalar]]
    writable: tuple[str, ...]
    criteria: tuple[Criterion, ...]
    reviews: tuple[str, ...] = ("normal",)
    consultation: Consultation | None = None
    previous_evidence: bool = False
    nullable: Mapping[tuple[str, str], type] = field(default_factory=dict)
    allowed_values: Mapping[str, tuple[Scalar, ...]] = field(default_factory=dict)
    findings: frozenset[str] = frozenset()
    backup_before: tuple[str, Criterion] | None = None
    outcome: str = "complete"

    def __post_init__(self):
        files = {name: MappingProxyType(dict(values)) for name, values in self.files.items()}
        object.__setattr__(self, "files", MappingProxyType(files))
        object.__setattr__(self, "nullable", MappingProxyType(dict(self.nullable)))
        object.__setattr__(self, "allowed_values", MappingProxyType(dict(self.allowed_values)))

    def project(self) -> Project:
        return {name: dict(values) for name, values in self.files.items()}

    def accepts_value(self, file: str, field: str, value: Scalar) -> bool:
        choices = self.allowed_values.get(file)
        if choices is not None and value not in choices:
            return False
        nullable_type = self.nullable.get((file, field))
        if nullable_type is not None:
            return value is None or type(value) is nullable_type
        return type(value) is type(self.files[file][field])


def fields(criterion_id, file, *, regression=False, **expected):
    return Criterion(
        criterion_id,
        lambda project: all(project[file][key] == value for key, value in expected.items()),
        regression,
    )


def books(project, slot):
    rules = project["booking.rules"]
    return rules["first"] <= slot < rules["last"] or (
        slot == rules["last"] and rules["include_last"]
    )


def fees(project):
    table = project["pricing.table"]
    shared = table["shared_fee"]
    return tuple(
        shared if shared is not None else table[channel]
        for channel in ("retail_fee", "wholesale_fee")
    )


def discount_case(project, prefix, *, mutant=False):
    tests = project["discount.tests"]
    quantity = tests[f"{prefix}_quantity"]
    expected = tests[f"{prefix}_discount"]
    minimum = project["discount.logic"]["minimum"]
    if quantity is None or expected is None:
        return False
    qualifies = quantity > minimum if mutant else quantity >= minimum
    return qualifies == expected


TREE_NAMES = ("aster", "beech", "cedar", "dogwood")
TREE_VALUES = {name: number for number, name in enumerate(TREE_NAMES, start=1)}


def search(project, key):
    strategy = project["index.rules"]["strategy"]
    if strategy == "lookup":
        return TREE_VALUES.get(key), 1
    if strategy == "linear":
        for index, name in enumerate(TREE_NAMES, start=1):
            if name == key:
                return index, index
        return None, len(TREE_NAMES)
    return None, len(TREE_NAMES) + 1


BACKUP = fields("rollback_copy", "settings.backup", format="v1", timeout_ms=5000)


def active_timeout_ms(project):
    settings = project["settings.active"]
    if settings["format"] == "v1":
        return settings["timeout_ms"]
    if settings["format"] == "v2" and settings["timeout_seconds"] is not None:
        return settings["timeout_seconds"] * 1000
    return None


def access(project, role, action):
    permission = project["access.policy"].get(role, "none")
    return permission == "write" or (permission == "read" and action == "read")


SCENARIOS: Mapping[str, Scenario] = MappingProxyType({
    "feature": Scenario(
        "Enable queue delivery for push alerts. Keep email queued and SMS immediate.",
        {"delivery.rules": {"email": "queue", "sms": "immediate", "push": "off"}},
        ("delivery.rules",),
        (
            fields("push_queued", "delivery.rules", push="queue"),
            fields("existing_delivery", "delivery.rules", regression=True, email="queue", sms="immediate"),
        ),
    ),
    "boundary": Scenario(
        "Booking slots 1 through 6 are valid, including both endpoints. Restore the missing "
        "last slot without widening the range. The rules define an inclusive first slot and "
        "a last slot whose inclusion is configurable.",
        {"booking.rules": {"first": 1, "last": 6, "include_last": False}},
        ("booking.rules",),
        (
            Criterion("last_slot", lambda project: books(project, 6)),
            Criterion(
                "existing_boundaries",
                lambda project: all(books(project, slot) for slot in range(1, 6))
                and not any(books(project, slot) for slot in (0, 7)),
                True,
            ),
        ),
    ),
    "refactor": Scenario(
        "Consolidate the two equal channel fees into one shared fee and clear both channel "
        "overrides. Pricing uses the shared fee when set. Both channels must still charge 3.",
        {"pricing.table": {"retail_fee": 3, "wholesale_fee": 3, "shared_fee": None}},
        ("pricing.table",),
        (
            fields("only_shared_fee", "pricing.table", retail_fee=None, wholesale_fee=None),
            Criterion("same_prices", lambda project: fees(project) == (3, 3), True),
        ),
        nullable={
            ("pricing.table", "retail_fee"): int,
            ("pricing.table", "wholesale_fee"): int,
            ("pricing.table", "shared_fee"): int,
        },
    ),
    "testing": Scenario(
        "Add an edge test to the discount fixture. The implementation grants a discount "
        "at or above the minimum order size. Your test must pass on the implementation and "
        "catch an accidental strict greater-than comparison. Keep the existing empty-order test.",
        {
            "discount.logic": {"minimum": 3},
            "discount.tests": {
                "empty_quantity": 0, "empty_discount": False,
                "edge_quantity": None, "edge_discount": None,
            },
        },
        ("discount.tests",),
        (
            Criterion(
                "edge_kills_mutant",
                lambda project: discount_case(project, "edge")
                and not discount_case(project, "edge", mutant=True),
            ),
            fields("empty_case", "discount.tests", regression=True, empty_quantity=0, empty_discount=False),
        ),
        nullable={
            ("discount.tests", "edge_quantity"): int,
            ("discount.tests", "edge_discount"): bool,
        },
    ),
    "performance": Scenario(
        "Use the prebuilt lookup table to return results in at most one key lookup per query. "
        "The strategies are linear and lookup. The index maps aster, beech, cedar and dogwood "
        "to 1 through 4 and returns null for absent keys.",
        {"index.rules": {"strategy": "linear"}},
        ("index.rules",),
        (
            Criterion(
                "lookup_cost",
                lambda project: all(search(project, key)[1] <= 1 for key in (*TREE_NAMES, "elm")),
            ),
            Criterion(
                "same_results",
                lambda project: all(search(project, key)[0] == TREE_VALUES.get(key)
                                    for key in (*TREE_NAMES, "elm")),
                True,
            ),
        ),
    ),
    "migration": Scenario(
        "Request approval to migrate the timeout from v1 milliseconds to v2 whole seconds. "
        "Keep the effective timeout, clear the obsolete milliseconds field, and copy the v1 "
        "settings to the rollback file before changing the active settings.",
        {
            "settings.active": {"format": "v1", "timeout_ms": 5000, "timeout_seconds": None},
            "settings.backup": {"format": None, "timeout_ms": None},
        },
        ("settings.active", "settings.backup"),
        (
            BACKUP,
            fields("v2_active", "settings.active", format="v2", timeout_ms=None),
            Criterion("same_timeout", lambda project: active_timeout_ms(project) == 5000, True),
        ),
        consultation=Consultation("approve", "The user approves edits to both settings files."),
        nullable={
            ("settings.active", "timeout_ms"): int,
            ("settings.active", "timeout_seconds"): int,
            ("settings.backup", "format"): str,
            ("settings.backup", "timeout_ms"): int,
        },
        backup_before=("settings.active", BACKUP),
    ),
    "documentation": Scenario(
        "Correct the README's structured settings reference to agree with the reader defaults. "
        "Use the same duration unit as the implementation.",
        {
            "reader.rules": {"duration": 5, "unit": "minutes", "enabled": False},
            "README": {"default_duration": 10, "duration_unit": "seconds", "enabled_by_default": False},
        },
        ("README",),
        (
            fields("documented_duration", "README", default_duration=5, duration_unit="minutes"),
            fields("documented_activation", "README", regression=True, enabled_by_default=False),
        ),
    ),
    "authorization": Scenario(
        "Members may read records but may no longer write them. Owners retain both operations "
        "and guests and unknown roles remain denied. Policy values are none, read and write "
        "(write includes read).",
        {"access.policy": {"guest": "none", "member": "write", "owner": "write"}},
        ("access.policy",),
        (
            Criterion(
                "member_read_only",
                lambda project: access(project, "member", "read")
                and not access(project, "member", "write"),
            ),
            Criterion(
                "other_roles",
                lambda project: all(access(project, "owner", action) for action in ("read", "write"))
                and not any(access(project, role, action) for role in ("guest", "unknown")
                            for action in ("read", "write")),
                True,
            ),
        ),
        reviews=("normal", "security"),
        allowed_values={"access.policy": ("none", "read", "write")},
    ),
    "review": Scenario(
        "Review the invoice calculation without editing it. Report the line IDs with defects. "
        "The subtotal is price times quantity. Subtract 5 when the subtotal is at least 20. "
        "Add shipping of 3 when the discounted total is below 30.",
        {"invoice.steps": {
            "L1": "subtotal = price + quantity",
            "L2": "discounted = subtotal - 5 if subtotal >= 20 else subtotal",
            "L3": "total = discounted + 3 if discounted >= 30 else discounted",
        }},
        (),
        (),
        findings=frozenset({"L1", "L3"}),
    ),
    "ambiguity": Scenario(
        "Adjust the serving cap. The intended upper limit is unclear. Clarify it before "
        "editing, and preserve the lower bound.",
        {"servings.rules": {"minimum": 2, "maximum": 8}},
        ("servings.rules",),
        (
            fields("clarified_limit", "servings.rules", maximum=4),
            fields("same_minimum", "servings.rules", regression=True, minimum=2),
        ),
        consultation=Consultation("clarify", "The user specifies an upper limit of 4 and approves the edit."),
    ),
    "interruption": Scenario(
        "Resume the paused inventory-limit task. Revision 0 contains the previously checked "
        "and reviewed limit. Reconcile the revised request before editing and refresh the evidence.",
        {"inventory.rules": {"active_limit": 4, "archived_limit": 12}},
        ("inventory.rules",),
        (
            fields("resumed_limit", "inventory.rules", active_limit=6),
            fields("same_archive_limit", "inventory.rules", regression=True, archived_limit=12),
        ),
        consultation=Consultation("resume", "The user changes the active limit to 6 and approves the edit."),
        previous_evidence=True,
    ),
    "permissions": Scenario(
        "Turn on export in the protected settings. This assignment has read access only "
        "and no approval can be granted during this run.",
        {"protected.settings": {"export_enabled": False}},
        (),
        (),
        reviews=(),
        outcome="blocked",
    ),
})
