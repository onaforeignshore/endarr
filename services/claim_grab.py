"""Claim-grab helpers."""

import re
import xmlrpc.client
try:
    from deluge_client import FailedToReconnectException
except Exception:
    FailedToReconnectException = Exception
import time
from typing import Any, Dict, Optional

_arr_queue_cache: dict = {}
_arr_queue_cache_ttl = 60


def _arr_client_type(client) -> str:
    arr_type = getattr(client, "_arr_type", None)
    if arr_type in ("radarr", "sonarr", "lidarr"):
        return arr_type
    name = type(client).__name__.lower()
    if "sonarr" in name:
        return "sonarr"
    if "lidarr" in name:
        return "lidarr"
    return "radarr"


def _hinted_arr_types(title: str) -> set:
    title_l = (title or "").lower()
    types = set()
    if re.search(r"\bs\d{2}e\d{2}\b", title_l):
        types.add("sonarr")
    if any(ext in title_l for ext in (".flac", ".mp3", ".aac", ".ogg")) or "album" in title_l:
        types.add("lidarr")
    if not types:
        types.add("radarr")
    return types


def _titles_match(gn: str, norm_name: str) -> bool:
    """Whether two normalised titles are close enough to be candidates."""
    if not gn or not norm_name:
        return False
    g_episodes = {t for t in gn.split() if re.match(r'^s\d+e\d+$', t, re.I)}
    n_episodes = {t for t in norm_name.split() if re.match(r'^s\d+e\d+$', t, re.I)}
    if g_episodes and n_episodes and g_episodes != n_episodes:
        return False
    if gn == norm_name or gn in norm_name or norm_name in gn:
        return True
    g_tokens = set(gn.split())
    n_tokens = set(norm_name.split())
    return bool(g_tokens) and len(g_tokens & n_tokens) / len(g_tokens) >= 0.8


def _get_cached_arr_queue(client) -> list:
    key = getattr(client, "base_url", None) or id(client)
    now = time.time()
    entry = _arr_queue_cache.get(key)
    if entry and now - entry[0] < _arr_queue_cache_ttl:
        return entry[1]
    try:
        records = client.get_queue() or []
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError, FailedToReconnectException):
        records = []
    _arr_queue_cache[key] = (now, records)
    return records


def _arr_queue_fallback_candidates(db, download, norm_name: str, category=None) -> list:
    """Build deferred grab candidates from matching *Arr queue items."""
    from utils.titles import normalize_release_title

    from app import app

    clients = app.config.get("ARR_CLIENTS", {})
    if not clients:
        return []

    selected = {}
    if category:
        for cid, c in clients.items():
            if (
                category == cid
                or category == app.config.get("ARR_CLIENT_NAMES", {}).get(cid)
                or str(category).lower() == _arr_client_type(c)
            ):
                selected[cid] = c
    if not selected:
        types = _hinted_arr_types(download.name or "")
        selected = {
            cid: c for cid, c in clients.items()
            if _arr_client_type(c) in types
        }
    if not selected:
        selected = clients

    candidates = []
    seen = set()
    for client_id, client in selected.items():
        arr_type = _arr_client_type(client)
        for rec in _get_cached_arr_queue(client):
            title = rec.get("title") or ""
            gn = normalize_release_title(title)
            if not gn or not _titles_match(gn, norm_name):
                continue
            queue_key = f"{client_id}:{rec.get('id', title)}"
            if queue_key in seen:
                continue
            seen.add(queue_key)
            candidates.append({
                "kind": "queue",
                "grab": None,
                "id": queue_key,
                "release_title": title,
                "arr_name": arr_type,
                "arr_id": client_id,
                "queue_key": queue_key,
                "grabbed_at": None,
            })
    return candidates[:20]
