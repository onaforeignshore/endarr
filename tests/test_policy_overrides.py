"""Tests for per-ARR and per-category policy override resolution.

Mirrors the design brief's override matrix:
    defaults  ->  per-ARR override (arrs_overrides.deletion)  ->  per-category override
"""

from config_loader import get_policy_for_torrent


BASE_POLICY = {
    "delete_policy": "none",
    "operator": "any",
    "deletion_rules": {"operator": "any", "conditions": []},
    "strike_threshold": 3,
    "strike_action": "delete",
    "strike_blacklist": False,
    "policy_blacklist": False,
    "search_on_delete": False,
    "upgrade_action": "move_category",
    "upgrade_category": "upgraded",
}


def _config():
    return {
        "defaults": dict(BASE_POLICY),
        "arrs": [{"id": "radarr_1", "type": "radarr"}, {"id": "sonarr_1", "type": "sonarr"}],
        "arrs_overrides": {
            "deletion": [
                {
                    "arr_id": "radarr_1",
                    "enabled": True,
                    "delete_policy": "calculated",
                    "deletion_rules": {
                        "operator": "all",
                        "conditions": [
                            {"type": "ratio", "threshold": 5.0},
                            {"type": "time", "threshold": 604800},
                        ],
                    },
                }
            ]
        },
        "categories": {
            "4k": {
                "delete_policy": "calculated",
                "deletion_rules": {
                    "operator": "any",
                    "conditions": [{"type": "ratio", "threshold": 8.0}],
                },
            }
        },
    }


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

def test_defaults_when_no_override_matches():
    policy = get_policy_for_torrent(_config(), "sonarr_1", "movies")
    assert policy["delete_policy"] == "none"
    assert policy["deletion_rules"]["conditions"] == []


def test_unknown_arr_and_category_fall_back_to_defaults():
    policy = get_policy_for_torrent(_config(), "nonexistent", "nonexistent")
    assert policy["delete_policy"] == "none"


# ---------------------------------------------------------------------------
# Per-ARR overrides
# ---------------------------------------------------------------------------

def test_arr_override_applies_by_arr_id():
    policy = get_policy_for_torrent(_config(), "radarr_1", "movies")
    assert policy["delete_policy"] == "calculated"
    assert policy["deletion_rules"]["operator"] == "all"
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 5.0, "time": 604800}


def test_arr_override_does_not_leak_to_other_arrs():
    policy = get_policy_for_torrent(_config(), "sonarr_1", "movies")
    assert policy["delete_policy"] == "none"


def test_disabled_arr_override_is_ignored():
    cfg = _config()
    cfg["arrs_overrides"]["deletion"][0]["enabled"] = False
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies")
    assert policy["delete_policy"] == "none"


def test_only_first_matching_arr_override_applies():
    cfg = _config()
    cfg["arrs_overrides"]["deletion"].append({
        "arr_id": "radarr_1",
        "enabled": True,
        "delete_policy": "immediate",
    })
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies")
    # First matching entry wins
    assert policy["delete_policy"] == "calculated"


# ---------------------------------------------------------------------------
# Per-category overrides
# ---------------------------------------------------------------------------

def test_category_override_applies_over_defaults():
    policy = get_policy_for_torrent(_config(), "sonarr_1", "4k")
    assert policy["delete_policy"] == "calculated"
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 8.0}


def test_category_override_beats_arr_override():
    # Category wins when both would apply (deep-merge order: arr first, then category)
    policy = get_policy_for_torrent(_config(), "radarr_1", "4k")
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 8.0}
    assert policy["deletion_rules"]["operator"] == "any"


def test_category_override_without_arr_override():
    policy = get_policy_for_torrent(_config(), "lidarr_1", "4k")
    assert policy["delete_policy"] == "calculated"


# ---------------------------------------------------------------------------
# Guards travel through overrides
# ---------------------------------------------------------------------------

def test_guards_in_defaults_reach_resolved_policy():
    cfg = _config()
    cfg["defaults"]["deletion_rules"] = {
        "operator": "any",
        "conditions": [{"type": "ratio", "threshold": 2.0}],
        "guards": [{"type": "min_seeders", "threshold": 5}],
    }
    policy = get_policy_for_torrent(cfg, None, "unknown")
    assert policy["deletion_rules"]["guards"] == [{"type": "min_seeders", "threshold": 5}]


def test_category_override_replaces_rules_entirely():
    # A category that defines its own deletion_rules replaces the arr's rules
    cfg = _config()
    cfg["categories"]["4k"]["deletion_rules"]["guards"] = [{"type": "min_upload", "threshold": 100}]
    policy = get_policy_for_torrent(cfg, "radarr_1", "4k")
    # '4k' rules deep-merge over the arr override: conditions replaced by key,
    # guards added
    assert policy["deletion_rules"]["guards"] == [{"type": "min_upload", "threshold": 100}]
