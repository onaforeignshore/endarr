"""Watchdog configuration helpers."""

from typing import Any, Dict, List, Optional


def arr_override_for(config: Dict[str, Any], arr_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Return the per-ARR deletion override for the given arr id, if any."""
    if not arr_id:
        return None
    overrides = (config.get("arrs_overrides") or {}).get("deletion") or []
    for ov in overrides:
        if ov.get("arr_id") == arr_id or ov.get("arrId") == arr_id:
            return ov
    return None


def problematic_config(config: Dict[str, Any], arr_id: Optional[str] = None) -> Dict[str, Any]:
    """Return the effective problematic_torrents config for an arr."""
    base = dict(config.get("problematic_torrents", {}) or {})
    override = arr_override_for(config, arr_id)
    if not override:
        return base
    nested = override.get("problematic_torrents")
    if isinstance(nested, dict):
        base.update(nested)
    for key, value in override.items():
        if key in base:
            base[key] = value
    return base


def ignored_error_filters(config: Dict[str, Any], arr_id: Optional[str] = None) -> List[str]:
    """Return ignored-error-message filters (lowercased) for an arr."""
    override = arr_override_for(config, arr_id)
    if override is not None and "ignored_error_messages" in override:
        filters = override.get("ignored_error_messages") or []
    else:
        prob = config.get("problematic_torrents", {}) or {}
        filters = prob.get("ignored_error_messages", []) or []
    return [str(f).lower() for f in filters if str(f).strip()]


def torrent_error_text(torrent_info: Dict[str, Any]) -> str:
    """Extract a lowercased error message from a torrent_info dict."""
    for key in ("error_message", "error_string", "msg", "tracker_error", "message"):
        val = torrent_info.get(key)
        if val:
            return str(val).lower()
    return ""


def is_ignored_error(config: Dict[str, Any], torrent_info: Dict[str, Any],
                     arr_id: Optional[str] = None) -> bool:
    """Return True if the torrent's error text matches an ignored filter."""
    filters = ignored_error_filters(config, arr_id)
    if not filters:
        return False
    text = torrent_error_text(torrent_info)
    if not text:
        return False
    return any(f in text for f in filters)
