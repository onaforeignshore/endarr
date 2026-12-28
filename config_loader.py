"""Configuration loading, merging, and policy resolution.

Uses ruamel.yaml to preserve comments and formatting.
"""

import logging
import os
from copy import deepcopy
from typing import Any, Dict, List, Optional

from config_validator import (  # noqa: F401
    ValidationIssue,
    normalize_config,
    validate_config,
)
from ruamel.yaml import YAML

logger = logging.getLogger(__name__)

# Use ruamel.yaml for round‑trip preservation
yaml = YAML()
yaml.preserve_quotes = True
yaml.indent(mapping=2, sequence=4, offset=2)

DEFAULT_CONFIG: Dict[str, Any] = {
    "webhook_key": "",
    "defaults": {
        "delete_policy": "none",
        "operator": "any",     # "any" = OR, "all" = AND
        "deletion_rules": {"operator": "any", "conditions": []},
        "search_on_delete": False,
        "strike_threshold": 3,
        "strike_action": "delete",
        "strike_blacklist": False,
        "policy_blacklist": False,
        "upgrade_action": "move_category",
        "upgrade_category": "upgraded",
        "unmonitor_on_import": False,
        "import_mode": "auto",  # copy | move | auto
    },
    "arrs": [],
    "categories": {},
    "protection": {
        "tags": [],
        "categories": [],
        "tracker_domains": [],
    },
    "dangerous_extensions": [".exe", ".scr", ".lnk", ".com", ".vbs", ".ps1"],
    "grabs_retention_days": 30,
    "watchdog": {
        "interval_seconds": 900,
    },
    "retry": {
        "arr_retries": 3,
        "arr_base_delay": 0.5,
        "arr_factor": 2.0,
        "arr_rate_limit_rps": 0.0,
        "watchdog_retries": 2,
        "watchdog_base_delay": 1.0,
        "watchdog_factor": 2.0,
    },
    "problematic_torrents": {
        "idle_enabled": False,
        "idle_seconds": 3600,
        "availability_enabled": False,
        "availability_seconds": 7200,
        "stalled_enabled": False,
        "stalled_min_age": 300,
        "stalled_min_progress": 0.05,
        "slow_speed_enabled": False,
        "slow_speed_kb": 10,
        "slow_speed_duration": 300,
        "search_on_delete": False,
        "policy_blacklist": False,
        "error_state_enabled": False,
        "ignored_error_messages": [],
        "max_download_time_hours": 0,
    },
    "general_cleanup": {
        "torrent_age_days": 0,
    },
    "ui_preferences": {
        "show_advanced": False,
        "hide_uncategorized_by_default": True,
        "confirm_data_deletion": True,
        "confirm_config_modification": True,
        "default_page_size": 50,
        "toast_duration_seconds": 5,
        "log_level": "INFO",
    },
    "pending_imports_cleanup_hours": 1,
    "prefetch_max_workers": 8,
    "stalled_import_hours": 24,
    "dry_run": False,
    "webhook_driven_scans": True,
    "dry_run_track_state": False,
    "max_deletable_percentage": 0,
}

def _ensure_arr_ids(config: Dict[str, Any]) -> None:
    """Ensure every ARR client has a unique ID. Assigns type name as default ID."""
    arrs = config.get("arrs", [])
    type_counters = {}
    for arr in arrs:
        if "id" not in arr or not arr["id"]:
            # Assign default ID: type name, or type_name_2 if conflict
            base_id = arr.get("type", "unknown")
            if base_id in type_counters:
                type_counters[base_id] += 1
                arr["id"] = f"{base_id}_{type_counters[base_id]}"
            else:
                type_counters[base_id] = 1
                arr["id"] = base_id
        else:
            # Ensure ID is URL-safe
            arr["id"] = arr["id"].replace(" ", "_").lower()

_config_issues: List[ValidationIssue] = []

def has_deprecated_fields(config: Dict[str, Any]) -> bool:
    """Check if config contains legacy seeding policy fields.

    Legacy fields are the flat threshold keys (ratio_goal, seed_time_seconds, ...)
    and the legacy delete_policy values. The current "calculated" policy is not
    considered deprecated.
    """
    defaults = config.get("defaults", {})
    delete_policy = defaults.get("delete_policy")
    # Only legacy delete_policy values make the flat threshold fields active.
    # Leftover flat keys with a non-legacy policy (immediate/none/calculated)
    # are unused and do not require migration.
    if delete_policy in ("ratio", "time", "idle", "availability", "all"):
        return True
    return False

def _migrate_stalled_download_cleanup(user_config: Dict[str, Any]) -> None:
    """Migrate a legacy stalled_download_cleanup block into problematic_torrents.

    Older configs carried a separate stalled_download_cleanup block. Its fields
    now live in problematic_torrents. Values are copied only when the new field
    is not already set, so an explicit problematic_torrents value wins.
    The legacy block is removed from user_config.
    """
    old = user_config.pop("stalled_download_cleanup", None)
    if not isinstance(old, dict):
        return
    prob = user_config.setdefault("problematic_torrents", {})
    if not isinstance(prob, dict):
        prob = {}
        user_config["problematic_torrents"] = prob

    if "enabled" in old:
        enabled = bool(old.get("enabled", False))
        if "slow_speed_enabled" not in prob:
            prob["slow_speed_enabled"] = enabled
        if "stalled_enabled" not in prob:
            prob["stalled_enabled"] = enabled

    field_map = (
        ("min_age_seconds", "stalled_min_age"),
        ("min_progress", "stalled_min_progress"),
        ("min_speed_kb", "slow_speed_kb"),
        ("min_speed_duration", "slow_speed_duration"),
    )
    for src, dst in field_map:
        if src in old and dst not in prob:
            prob[dst] = old[src]

    if old.get("blacklist") and "policy_blacklist" not in prob:
        prob["policy_blacklist"] = True

    if old.get("action") == "ignore" and "slow_speed_enabled" not in prob:
        prob["slow_speed_enabled"] = False

    logger.info("Migrated legacy stalled_download_cleanup into problematic_torrents")


def load_config(config_path: str) -> Dict[str, Any]:
    """Load configuration from YAML file and merge with defaults.

    Args:
        config_path: Path to the YAML configuration file.

    Returns:
        Merged configuration dictionary.

    Raises:
        FileNotFoundError: If config file does not exist.
    """
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with open(config_path, 'r') as f:
        user_config = yaml.load(f) or {}

    # Keep a copy for validation
    user_config_copy = deepcopy(user_config)

    # Migrate legacy stalled_download_cleanup into problematic_torrents
    _migrate_stalled_download_cleanup(user_config)
    _migrate_stalled_download_cleanup(user_config_copy)

    # Merge with defaults
    config = deepcopy(DEFAULT_CONFIG)
    _deep_merge(config, user_config)

    _ensure_arr_ids(config)

    # Normalize the merged config
    normalize_config(config)

    # Validate user-provided values
    global _config_issues
    _config_issues = validate_config(user_config_copy, config)

    # Log issues
    for issue in _config_issues:
        logger.warning(f"Config issue: {issue.field} - {issue.message}")

    logger.debug("{bold}Config{reset} Merged defaults with user config")
    return config


def save_config(config_dict: Dict[str, Any], config_path: str) -> None:
    """Save configuration to YAML file while preserving comments and formatting.

    Args:
        config_dict: The configuration dictionary to save.
        config_path: Path to the YAML configuration file.
    """
    # Load existing file to get its comment structure
    if os.path.exists(config_path):
        with open(config_path, 'r') as f:
            data = yaml.load(f)
    else:
        data = {}

    # Update the loaded data with the new values (preserves comments)
    _deep_merge(data, config_dict)

    with open(config_path, 'w') as f:
        yaml.dump(data, f)

    logger.debug("{bold}Config{reset} Saved to {cyan}%s{reset}", config_path)


def _deep_merge(base: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """Recursively merge updates into base dictionary in-place.

    Args:
        base: Target dictionary.
        updates: Source dictionary.
    """
    for key, value in updates.items():
        if value is None:
            # Explicit None removes the key so stale settings don't linger
            base.pop(key, None)
            continue
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _tracker_domain_matches(pattern: str, domain: str) -> bool:
    """Match a tracker domain against a (possibly wildcard) pattern.

    Mirrors the protection tracker-domain matching: a leading ``*.`` matches
    the bare domain and any subdomain.
    """
    if not pattern or not domain:
        return False
    if pattern.startswith("*."):
        suffix = pattern[2:]
        return domain == suffix or domain.endswith("." + suffix)
    return domain == pattern


def get_policy_for_torrent(
    config: Dict[str, Any],
    arr_id: Optional[str],
    category: str,
    tracker_domain: Optional[str] = None,
) -> Dict[str, Any]:
    """Get the effective deletion policy for a torrent.

    Resolution order (each layer deep-merges over the previous):
    defaults -> per-ARR override -> per-tracker override -> per-category override.

    Args:
        config: Full configuration dictionary.
        arr_id: ID of the ARR client (can be None).
        category: Torrent category.
        tracker_domain: Tracker domain for the torrent (optional). When given,
            a matching ``tracker_overrides.deletion`` entry is applied.

    Returns:
        Policy dictionary with all applicable overrides.
    """
    policy = deepcopy(config["defaults"])
    overrides = config.get("arrs_overrides", {}).get("deletion", [])
    for ov in overrides:
        if ov.get("arr_id") == arr_id and ov.get("enabled", True):
            _deep_merge(policy, ov)
            break

    tracker_overrides = config.get("tracker_overrides", {}).get("deletion", [])
    for ov in tracker_overrides:
        if not ov.get("enabled", True):
            continue
        if _tracker_domain_matches(ov.get("tracker_domain", ""), tracker_domain or ""):
            _deep_merge(policy, ov)
            break

    cat_overrides = config["categories"].get(category, {})
    _deep_merge(policy, cat_overrides)
    return policy


def is_protected(
    config: Dict[str, Any],
    torrent_tags: List[str],
    torrent_category: str,
    tracker_domain: str,
) -> bool:
    """Check if a torrent is protected from automatic deletion.

    Args:
        config: Full configuration dictionary.
        torrent_tags: List of tags on the torrent.
        torrent_category: Category of the torrent.
        tracker_domain: Domain of the tracker.

    Returns:
        True if torrent is protected, False otherwise.
    """
    prot = config["protection"]
    if any(tag in prot["tags"] for tag in torrent_tags):
        return True
    if torrent_category in prot["categories"]:
        return True
    for domain in prot["tracker_domains"]:
        if domain.startswith("*."):
            suffix = domain[2:]
            if tracker_domain == suffix or tracker_domain.endswith("." + suffix):
                return True
        elif tracker_domain == domain:
            return True
    return False


def get_config_issues() -> List[ValidationIssue]:
    """Return the list of configuration validation issues from the last load.

    Returns:
        List of ValidationIssue objects.
    """
    return _config_issues
