"""Tests for per-tracker policy override resolution.

Mirrors test_policy_overrides.py for the new tracker_overrides.deletion layer.
Resolution order: defaults -> per-ARR -> per-tracker -> per-category.
"""


def _config():
    return {
        "defaults": {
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
        },
        "arrs": [{"id": "radarr_1", "type": "radarr"}],
        "categories": {
            "4k": {
                "delete_policy": "calculated",
                "deletion_rules": {
                    "operator": "any",
                    "conditions": [{"type": "ratio", "threshold": 8.0}],
                },
            }
        },
        "tracker_overrides": {
            "deletion": [
                {
                    "tracker_domain": "*.what.cd",
                    "enabled": True,
                    "delete_policy": "calculated",
                    "deletion_rules": {
                        "operator": "all",
                        "conditions": [
                            {"type": "ratio", "threshold": 2.0},
                            {"type": "time", "threshold": 86400},
                        ],
                        "guards": [{"type": "ratio", "threshold": 1.0}],
                    },
                }
            ]
        },
    }


def test_tracker_override_applies_by_exact_domain():
    from config_loader import get_policy_for_torrent

    cfg = _config()
    cfg["tracker_overrides"]["deletion"][0]["tracker_domain"] = "what.cd"
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies", "what.cd")
    assert policy["delete_policy"] == "calculated"
    assert policy["deletion_rules"]["operator"] == "all"
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 2.0, "time": 86400}
    assert policy["deletion_rules"]["guards"] == [{"type": "ratio", "threshold": 1.0}]


def test_tracker_override_applies_by_wildcard_subdomain():
    from config_loader import get_policy_for_torrent

    policy = get_policy_for_torrent(_config(), "radarr_1", "movies", "broadcasthe.what.cd")
    assert policy["delete_policy"] == "calculated"


def test_tracker_override_applies_to_bare_domain_with_wildcard_pattern():
    from config_loader import get_policy_for_torrent

    policy = get_policy_for_torrent(_config(), "radarr_1", "movies", "what.cd")
    assert policy["delete_policy"] == "calculated"


def test_tracker_override_does_not_leak_to_other_trackers():
    from config_loader import get_policy_for_torrent

    policy = get_policy_for_torrent(_config(), "radarr_1", "movies", "example.com")
    assert policy["delete_policy"] == "none"


def test_disabled_tracker_override_is_ignored():
    from config_loader import get_policy_for_torrent

    cfg = _config()
    cfg["tracker_overrides"]["deletion"][0]["enabled"] = False
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies", "what.cd")
    assert policy["delete_policy"] == "none"


def test_tracker_override_without_tracker_domain_arg():
    from config_loader import get_policy_for_torrent

    policy = get_policy_for_torrent(_config(), "radarr_1", "movies")
    assert policy["delete_policy"] == "none"


def test_category_override_beats_tracker_override():
    from config_loader import get_policy_for_torrent

    policy = get_policy_for_torrent(_config(), "radarr_1", "4k", "what.cd")
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 8.0}
    assert policy["deletion_rules"]["operator"] == "any"


def test_tracker_override_beats_arr_override():
    from config_loader import get_policy_for_torrent

    cfg = _config()
    cfg["arrs_overrides"] = {
        "deletion": [
            {
                "arr_id": "radarr_1",
                "enabled": True,
                "delete_policy": "calculated",
                "deletion_rules": {
                    "operator": "any",
                    "conditions": [{"type": "ratio", "threshold": 9.0}],
                },
            }
        ]
    }
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies", "what.cd")
    thresholds = {c["type"]: c["threshold"] for c in policy["deletion_rules"]["conditions"]}
    assert thresholds == {"ratio": 2.0, "time": 86400}


def test_first_matching_tracker_override_wins():
    from config_loader import get_policy_for_torrent

    cfg = _config()
    cfg["tracker_overrides"]["deletion"].append(
        {
            "tracker_domain": "what.cd",
            "enabled": True,
            "delete_policy": "immediate",
        }
    )
    policy = get_policy_for_torrent(cfg, "radarr_1", "movies", "what.cd")
    assert policy["delete_policy"] == "calculated"