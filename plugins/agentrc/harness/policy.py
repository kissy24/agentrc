"""Resolve delegation settings without launching agents or changing permissions."""

import argparse
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import re
import stat
import sys
import tomllib


MAX_CONFIG_BYTES = 64 * 1024
LIMIT_NAMES = {"max_active", "max_depth"}
PERMISSIONS = {"read", "write"}
EFFORTS = ("medium", "high")
ROLE_FAMILIES = {
    "analyst": "T",
    "validator": "T",
    "implementer": "T",
    "tester": "T",
    "reviewer": "R",
    "security-reviewer": "S",
}


class PolicyError(Exception):
    """A fixed error code that can be reported without disclosing input."""


class PolicyParser(argparse.ArgumentParser):
    def error(self, message):
        raise PolicyError("invalid_arguments")


class StoreOnce(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise PolicyError("invalid_arguments")
        setattr(namespace, self.dest, values)


@dataclass(frozen=True)
class Tier:
    model: str
    reasoning_effort: str
    fallbacks: tuple[str, ...]

    @property
    def pair(self):
        return self.model, self.reasoning_effort


@dataclass(frozen=True)
class Role:
    tier: str
    tiers: set[str]
    escalation_tiers: set[str]
    permissions: set[str]


@dataclass(frozen=True)
class Preferences:
    tiers: dict[str, str]
    limits: dict[str, int]
    permissions: set[str]


def read_config(path):
    parts = path.split("/")
    if parts[0] or any(part in {"", ".", ".."} or "\0" in part for part in parts[1:]):
        raise PolicyError("unsafe_configuration_path")
    if len(parts) < 2:
        raise PolicyError("unsafe_configuration_path")

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    try:
        directory = os.open("/", directory_flags)
        try:
            for name in parts[1:-1]:
                child = os.open(name, directory_flags, dir_fd=directory)
                os.close(directory)
                directory = child
            name = parts[-1]
            expected = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(expected.st_mode):
                raise PolicyError("unsafe_configuration_path")
            if expected.st_size > MAX_CONFIG_BYTES:
                raise PolicyError("configuration_too_large")

            # Recheck the opened descriptor before reading, including after a path swap.
            descriptor = os.open(name, file_flags, dir_fd=directory)
            with os.fdopen(descriptor, "rb") as config:
                opened = os.fstat(config.fileno())
                if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(expected, opened):
                    raise PolicyError("unsafe_configuration_path")
                if opened.st_size > MAX_CONFIG_BYTES:
                    raise PolicyError("configuration_too_large")
                contents = config.read(MAX_CONFIG_BYTES + 1)
        finally:
            os.close(directory)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise PolicyError("unsafe_configuration_path") from None
        raise PolicyError("configuration_unavailable") from None

    if len(contents) > MAX_CONFIG_BYTES:
        raise PolicyError("configuration_too_large")
    try:
        return tomllib.loads(contents.decode("utf-8"))
    except (ValueError, RecursionError):
        raise PolicyError("invalid_configuration") from None


def check_table(value, required, optional=()):
    if not isinstance(value, dict) or not required <= value.keys():
        raise PolicyError("invalid_configuration")
    if value.keys() - (set(required) | set(optional)):
        raise PolicyError("invalid_configuration")


def check_list(value, allowed):
    if not isinstance(value, list):
        raise PolicyError("invalid_configuration")
    if any(not isinstance(item, str) or item not in allowed for item in value):
        raise PolicyError("invalid_configuration")
    if len(set(value)) != len(value):
        raise PolicyError("invalid_configuration")
    return value


def parse_limits(values, required=False):
    check_table(values, LIMIT_NAMES if required else set(), LIMIT_NAMES)
    if any(type(limit) is not int or limit < 0 for limit in values.values()):
        raise PolicyError("invalid_configuration")
    return values


def load_models(config):
    check_table(config, {"tiers"})
    tiers = config["tiers"]
    tier_names = {"T1", "T2", "T3", "T4", "T5", "R1", "R2", "R3", "R4", "S1", "S2"}
    check_table(tiers, tier_names)
    models = {}
    for tier, options in tiers.items():
        check_table(options, {"model", "reasoning_effort"}, {"fallback_tiers"})
        model = options["model"]
        effort = options["reasoning_effort"]
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", model):
            raise PolicyError("invalid_configuration")
        if effort not in EFFORTS:
            raise PolicyError("invalid_configuration")
        fallbacks = check_list(options.get("fallback_tiers", []), tier_names - {tier})
        models[tier] = Tier(model, effort, tuple(fallbacks))

    for tier, requested in models.items():
        for fallback in requested.fallbacks:
            candidate = models[fallback]
            if (
                fallback[0] != tier[0]
                or candidate.model != requested.model
                or EFFORTS.index(candidate.reasoning_effort) < EFFORTS.index(requested.reasoning_effort)
            ):
                raise PolicyError("invalid_configuration")
    return models


def load_policy(config, models):
    check_table(config, {"roles", "limits"})
    check_table(config["roles"], ROLE_FAMILIES.keys())
    roles = {}
    for role, family in ROLE_FAMILIES.items():
        options = config["roles"][role]
        check_table(options, {"tier", "tiers", "permissions"}, {"escalation_tiers"})
        family_tiers = {tier for tier in models if tier.startswith(family)}
        tiers = check_list(options["tiers"], family_tiers)
        if options["tier"] not in tiers:
            raise PolicyError("invalid_configuration")
        escalation = check_list(options.get("escalation_tiers", []), family_tiers - set(tiers))
        permissions = check_list(options["permissions"], PERMISSIONS)
        roles[role] = Role(options["tier"], set(tiers), set(escalation), set(permissions))
    return roles, parse_limits(config["limits"], required=True)


def load_preferences(path, roles):
    config = read_config(path)
    check_table(config, set(), {"roles", "limits", "permissions"})
    role_options = config.get("roles", {})
    check_table(role_options, set(), roles)
    tiers = {}
    for role, options in role_options.items():
        check_table(options, {"tier"})
        tier = options["tier"]
        if not isinstance(tier, str) or tier not in roles[role].tiers:
            raise PolicyError("invalid_configuration")
        tiers[role] = tier

    permissions = check_list(config.get("permissions", sorted(PERMISSIONS)), PERMISSIONS)
    return Preferences(tiers, parse_limits(config.get("limits", {})), set(permissions))


def resolve(args, models, roles, bundled_limits):
    role = roles[args.role]
    limits = bundled_limits.copy()
    permissions = role.permissions.copy()
    tier, source = role.tier, "bundled"

    for source_path, preference_source in (
        (args.user_config, "user"), (args.trusted_project_config, "trusted_project")
    ):
        if source_path is None:
            continue
        preferences = load_preferences(source_path, roles)
        if args.role in preferences.tiers:
            tier, source = preferences.tiers[args.role], preference_source
        permissions.intersection_update(preferences.permissions)
        for name, limit in preferences.limits.items():
            limits[name] = min(limits[name], limit)

    if args.tier is not None:
        if args.tier not in role.tiers | role.escalation_tiers:
            raise PolicyError("invalid_arguments")
        tier, source = args.tier, "explicit"
    if args.no_permissions:
        permissions.clear()
    elif args.permission is not None:
        permissions.intersection_update(args.permission)
    for name in LIMIT_NAMES:
        limit = getattr(args, name)
        if limit is not None:
            if limit < 0:
                raise PolicyError("invalid_arguments")
            limits[name] = min(limits[name], limit)
    if not permissions or 0 in limits.values():
        raise PolicyError("delegation_unavailable")

    available = {tuple(pair) for pair in args.available}
    candidates = [tier]
    if tier in role.tiers:
        candidates.extend(fallback for fallback in models[tier].fallbacks if fallback in role.tiers)
    for selected_tier in candidates:
        selected = models[selected_tier]
        if selected.pair in available:
            return {
                "role": args.role,
                "tier": tier,
                "selected_tier": selected_tier,
                "model": selected.model,
                "reasoning_effort": selected.reasoning_effort,
                "source": source,
                "reason": "available" if selected_tier == tier else "equivalent_fallback",
                "limits": limits,
                "permissions": sorted(permissions),
            }
    raise PolicyError("model_unavailable")


def main():
    parser = PolicyParser(prog="policy.py", allow_abbrev=False, description=__doc__)
    parser.add_argument("--role", action=StoreOnce, choices=ROLE_FAMILIES, required=True)
    parser.add_argument("--available", nargs=2, action="append", metavar=("MODEL", "EFFORT"), required=True)
    parser.add_argument("--tier", action=StoreOnce)
    parser.add_argument("--user-config", action=StoreOnce, metavar="ABSOLUTE_PATH")
    parser.add_argument("--trusted-project-config", action=StoreOnce, metavar="ABSOLUTE_PATH")
    parser.add_argument("--max-active", action=StoreOnce, type=int)
    parser.add_argument("--max-depth", action=StoreOnce, type=int)
    permissions = parser.add_mutually_exclusive_group()
    permissions.add_argument("--permission", choices=sorted(PERMISSIONS), action="append")
    permissions.add_argument("--no-permissions", action="store_true")
    try:
        args = parser.parse_args()
        try:
            config_dir = Path(__file__).resolve().parents[1] / "config"
        except (OSError, RuntimeError):
            raise PolicyError("configuration_unavailable") from None
        models = load_models(read_config(str(config_dir / "models.toml")))
        roles, limits = load_policy(read_config(str(config_dir / "policy.toml")), models)
        result = resolve(args, models, roles, limits)
    except PolicyError as exc:
        print(f"policy: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
