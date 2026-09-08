"""Tests for the calculated deletion policy engine and legacy translation."""

import time

from services.deletion_policy import should_delete_torrent


# ---------------------------------------------------------------------------
# Calculated policy
# ---------------------------------------------------------------------------

def test_calculated_ratio_any_met():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [
                {"type": "ratio", "threshold": 2.0},
                {"type": "time", "threshold": 86400},
            ],
        },
    }
    torrent_info = {"ratio": 2.5, "seeding_time": 0}
    assert should_delete_torrent(torrent_info, policy, protected=False) is True


def test_calculated_any_not_met():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [
                {"type": "ratio", "threshold": 2.0},
                {"type": "time", "threshold": 86400},
            ],
        },
    }
    torrent_info = {"ratio": 1.5, "seeding_time": 3600}
    assert should_delete_torrent(torrent_info, policy, protected=False) is False


def test_calculated_all_requires_every_condition():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "all",
            "conditions": [
                {"type": "ratio", "threshold": 2.0},
                {"type": "time", "threshold": 86400},
            ],
        },
    }
    met = {"ratio": 2.5, "seeding_time": 90000}
    partial = {"ratio": 2.5, "seeding_time": 100}
    assert should_delete_torrent(met, policy, protected=False) is True
    assert should_delete_torrent(partial, policy, protected=False) is False


def test_calculated_upload_condition():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "upload", "threshold": 1000}],
        },
    }
    assert should_delete_torrent({"total_uploaded": 2000}, policy, protected=False) is True
    assert should_delete_torrent({"total_uploaded": 500}, policy, protected=False) is False


def test_calculated_seeders_condition():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "seeders", "threshold": 1}],
        },
    }
    assert should_delete_torrent({"num_seeds": 0}, policy, protected=False) is True
    assert should_delete_torrent({"num_seeds": 2}, policy, protected=False) is False


def test_calculated_idle_condition():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "idle", "threshold": 600}],
        },
    }
    now = time.time()
    assert should_delete_torrent(
        {"upspeed": 0, "last_activity": now - 1200}, policy, protected=False
    ) is True
    assert should_delete_torrent(
        {"upspeed": 100, "last_activity": now - 1200}, policy, protected=False
    ) is False


def test_calculated_availability_condition():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "availability", "threshold": 3600}],
        },
    }
    zero_since = time.time() - 7200
    assert should_delete_torrent(
        {"num_seeds": 0, "num_peers": 0}, policy, protected=False,
        availability_zero_since=zero_since,
    ) is True
    # No dwell timestamp yet: not met
    assert should_delete_torrent(
        {"num_seeds": 0, "num_peers": 0}, policy, protected=False,
        availability_zero_since=None,
    ) is False


def test_calculated_protected_never_deletes():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "ratio", "threshold": 0.0}],
        },
    }
    assert should_delete_torrent({"ratio": 99.0}, policy, protected=True) is False


def test_calculated_empty_rules_never_deletes():
    policy = {"delete_policy": "calculated", "deletion_rules": {"operator": "any", "conditions": []}}
    assert should_delete_torrent({"ratio": 10.0}, policy, protected=False) is False


def test_calculated_unknown_condition_type_never_matches():
    policy = {
        "delete_policy": "calculated",
        "deletion_rules": {
            "operator": "any",
            "conditions": [{"type": "bogus", "threshold": 1}],
        },
    }
    assert should_delete_torrent({}, policy, protected=False) is False


# ---------------------------------------------------------------------------
# Legacy translation
# ---------------------------------------------------------------------------

def test_legacy_ratio_unchanged():
    policy = {"delete_policy": "ratio", "ratio_goal": 2.0}
    assert should_delete_torrent({"ratio": 2.5}, policy, protected=False) is True
    assert should_delete_torrent({"ratio": 1.5}, policy, protected=False) is False


def test_legacy_time_unchanged():
    policy = {"delete_policy": "time", "seed_time_seconds": 3600}
    assert should_delete_torrent({"seeding_time": 7200}, policy, protected=False) is True
    assert should_delete_torrent({"seeding_time": 100}, policy, protected=False) is False


def test_legacy_all_uses_flat_fields_as_and():
    # Legacy "all" evaluates all four legacy triggers with AND semantics
    policy = {
        "delete_policy": "all",
        "ratio_goal": 1.0,
        "seed_time_seconds": 3600,
        "idle_seconds": 600,
        "no_availability_seconds": 7200,
        "operator": "all",
    }
    now = time.time()
    all_met = {
        "ratio": 2.0,
        "seeding_time": 7200,
        "upspeed": 0,
        "last_activity": now - 1200,
        "num_seeds": 0,
        "num_peers": 0,
    }
    one_missing = dict(all_met, ratio=0.5)
    zero_since = now - 8000
    assert should_delete_torrent(all_met, policy, protected=False, availability_zero_since=zero_since) is True
    assert should_delete_torrent(one_missing, policy, protected=False, availability_zero_since=zero_since) is False


def test_legacy_none_policy_never_deletes():
    policy = {"delete_policy": "none"}
    assert should_delete_torrent({"ratio": 99.0}, policy, protected=False) is False
