"""Seeding policy evaluation logic.

Supports two policy dialects:

* Legacy: ``delete_policy`` of ``ratio`` / ``time`` / ``idle`` / ``availability``
  / ``all`` with flat threshold fields (``ratio_goal``, ``seed_time_seconds``, ...).
* Calculated (preferred): ``delete_policy: "calculated"`` with a
  ``deletion_rules`` structure of the form::

      {
          "operator": "any",  # or "all"
          "conditions": [     # triggers: deletion happens when met per operator
              {"type": "ratio", "threshold": 2.0},
              {"type": "time", "threshold": 86400},
              {"type": "idle", "threshold": 3600},
              {"type": "availability", "threshold": 7200},
              {"type": "upload", "threshold": 10737418240},
              {"type": "seeders", "threshold": 1},
          ],
          "guards": [         # constraints: deletion is ALLOWED only when all met
              {"type": "seeders", "threshold": 5},
              {"type": "upload", "threshold": 1073741824},
          ],
      }

Deletion requires the trigger conditions (per operator) AND every guard.
Guards preserve the legacy semantics of ``min_seeders`` and
``upload_amount_bytes`` (deletion vetoes), which are otherwise easy to invert
when expressed as triggers.

Legacy dialects are evaluated by translating them to calculated rules, so all
paths share one implementation.
"""

import time
from typing import Any, Dict, List, Optional, Tuple


def _evaluate_condition(
    condition: Dict[str, Any],
    torrent_info: Dict[str, Any],
    availability_zero_since: Optional[float],
    now: float,
) -> bool:
    """Evaluate a single calculated-policy condition.

    Args:
        condition: Condition dict with ``type`` and ``threshold``.
        torrent_info: Torrent info dictionary from the download client.
        availability_zero_since: Timestamp when seeds+peers first became 0.
        now: Current unix timestamp.

    Returns:
        True if the condition is met, False otherwise.
    """
    cond_type = condition.get("type")
    threshold = condition.get("threshold") or 0

    if cond_type == "ratio":
        return float(torrent_info.get("ratio", 0.0)) >= float(threshold)

    if cond_type == "time":
        return float(torrent_info.get("seeding_time", 0)) >= float(threshold)

    if cond_type == "idle":
        upload_speed = torrent_info.get("upspeed", 0)
        last_activity = torrent_info.get("last_activity", 0)
        idle_seconds = now - last_activity if last_activity > 0 else 0
        return upload_speed == 0 and idle_seconds >= float(threshold)

    if cond_type == "availability":
        seeds = torrent_info.get("num_seeds", 0)
        peers = torrent_info.get("num_peers", 0)
        if seeds + peers > 0:
            return False
        if availability_zero_since is None:
            return False
        return (now - availability_zero_since) >= float(threshold)

    if cond_type == "upload":
        return float(torrent_info.get("total_uploaded", 0)) >= float(threshold)

    if cond_type == "min_upload":
        # Guard form of upload: allow deletion only once uploaded >= threshold
        return float(torrent_info.get("total_uploaded", 0)) >= float(threshold)

    if cond_type == "seeders":
        # Trigger form: delete when seeders have dropped to/below threshold
        return torrent_info.get("num_seeds", 0) <= int(threshold)

    if cond_type == "min_seeders":
        # Guard form (legacy min_seeders veto): allow deletion only while
        # connected seeds remain >= threshold
        return torrent_info.get("num_seeds", 0) >= int(threshold)

    # Unknown condition types never match (fail-safe: do not delete)
    return False


def _translate_legacy(policy: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]]]:
    """Translate a legacy policy into an (operator, conditions) pair.

    Args:
        policy: Policy dictionary (legacy flat fields).

    Returns:
        Tuple of (operator, conditions list).
    """
    delete_policy = policy.get("delete_policy", "ratio")

    conditions: List[Dict[str, Any]] = []
    wanted: List[str] = []
    if delete_policy in ("ratio", "all"):
        wanted.append("ratio")
    if delete_policy in ("time", "all"):
        wanted.append("time")
    if delete_policy in ("idle", "all"):
        wanted.append("idle")
    if delete_policy in ("availability", "all"):
        wanted.append("availability")

    if "ratio" in wanted:
        conditions.append({"type": "ratio", "threshold": policy.get("ratio_goal", 2.0)})
    if "time" in wanted:
        conditions.append({"type": "time", "threshold": policy.get("seed_time_seconds", 86400)})
    if "idle" in wanted:
        conditions.append({"type": "idle", "threshold": policy.get("idle_seconds", 3600)})
    if "availability" in wanted:
        conditions.append({
            "type": "availability",
            "threshold": policy.get("no_availability_seconds", 7200),
        })

    operator = policy.get("operator")
    if operator is None:
        operator = "all" if policy.get("require_all_conditions", False) else "any"
    return operator, conditions


def _guards_met(
    policy: Dict[str, Any],
    torrent_info: Dict[str, Any],
    availability_zero_since: Optional[float],
    now: float,
) -> bool:
    """Check whether every guard condition allows deletion.

    Args:
        policy: Policy dictionary (reads ``deletion_rules.guards``).
        torrent_info: Torrent info dictionary from the download client.
        availability_zero_since: Timestamp when seeds+peers first became 0.
        now: Current unix timestamp.

    Returns:
        True if all guards are met (or none are configured).
    """
    rules = policy.get("deletion_rules") or {}
    guards = rules.get("guards") or []
    for guard in guards:
        if not _evaluate_condition(guard, torrent_info, availability_zero_since, now):
            return False
    return True


def should_delete_torrent(
    torrent_info: Dict[str, Any],
    policy: Dict[str, Any],
    protected: bool,
    availability_zero_since: Optional[float] = None,
    import_completed: bool = False
) -> bool:
    """Determine whether a torrent should be deleted based on policy.

    Deletion = trigger conditions met (per operator) AND all guards met.
    Guards apply to every policy mode, preserving the legacy vetoes.

    Args:
        torrent_info: Torrent information dictionary (ratio, seeding_time, upspeed, etc.).
        policy: Policy configuration (delete_policy, thresholds, etc.).
        protected: True if torrent is protected from deletion.
        availability_zero_since: Timestamp when availability first became zero.
        import_completed: Whether import has been completed.

    Returns:
        True if torrent should be deleted, False otherwise.
    """
    if protected:
        return False

    delete_policy = policy.get("delete_policy", "ratio")

    if delete_policy == "immediate":
        # Handled separately by should_delete_after_import; not a problem deletion.
        return False
    elif delete_policy == "calculated":
        rules = policy.get("deletion_rules") or {}
        conditions = rules.get("conditions") or []
        if not conditions:
            # No triggers defined - nothing to enforce
            return False
        operator = rules.get("operator", "any")
        require_all = (operator == "all")
        now = time.time()
        if require_all:
            base_decision = all(
                _evaluate_condition(c, torrent_info, availability_zero_since, now)
                for c in conditions
            )
        else:
            base_decision = any(
                _evaluate_condition(c, torrent_info, availability_zero_since, now)
                for c in conditions
            )
    elif delete_policy in ("ratio", "time", "idle", "availability", "all"):
        operator, conditions = _translate_legacy(policy)
        if not conditions:
            return False
        require_all = (operator == "all")
        now = time.time()
        if require_all:
            base_decision = all(
                _evaluate_condition(c, torrent_info, availability_zero_since, now)
                for c in conditions
            )
        else:
            base_decision = any(
                _evaluate_condition(c, torrent_info, availability_zero_since, now)
                for c in conditions
            )
    else:
        # "none" or unknown policy: never delete
        return False

    if not base_decision:
        return False

    # Guards: deletion is only allowed when every guard condition is met
    return _guards_met(policy, torrent_info, availability_zero_since, time.time())


def should_delete_after_import(
    policy: Dict[str, Any],
    import_completed: bool,
) -> bool:
    """Whether a torrent should be deleted right after import (delete-after-import).

    This is a separate path from problem-driven deletions: it fires when the
    configured delete_policy is ``immediate`` and the import has completed.
    It does not trigger replacement searches or blocklisting.

    Args:
        policy: Policy configuration.
        import_completed: Whether import has been completed.

    Returns:
        True if the torrent should be deleted after import.
    """
    if policy.get("delete_policy") != "immediate":
        return False
    return bool(import_completed)
