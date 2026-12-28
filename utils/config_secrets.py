"""Config secret redaction helpers."""

import copy


SECRET_SENTINEL = "__ENDARR_REDACTED__"


def redact_config_secrets(config: dict) -> dict:
    """Return a copy of the config with secrets replaced by a sentinel."""
    safe = copy.deepcopy(config)
    for arr in safe.get("arrs", []) or []:
        if isinstance(arr, dict) and arr.get("api_key"):
            arr["api_key"] = SECRET_SENTINEL
    for client in safe.get("download_clients", []) or []:
        if isinstance(client, dict) and client.get("password"):
            client["password"] = SECRET_SENTINEL
    return safe


def unredact_config_secrets(new_config: dict) -> None:
    """Replace sentinel values in new_config with stored secrets (in-place)."""
    from app import get_config

    current = get_config()
    current_arrs = {a.get("id"): a for a in (current.get("arrs", []) or []) if isinstance(a, dict)}
    for arr in new_config.get("arrs", []) or []:
        if not isinstance(arr, dict):
            continue
        old_id = arr.pop("old_id", None)
        if arr.get("api_key") == SECRET_SENTINEL:
            existing = current_arrs.get(arr.get("id")) or (current_arrs.get(old_id, {}) if old_id else {})
            arr["api_key"] = existing.get("api_key", "")
    current_clients = {c.get("id"): c for c in (current.get("download_clients", []) or []) if isinstance(c, dict)}
    for client in new_config.get("download_clients", []) or []:
        if not isinstance(client, dict):
            continue
        old_id = client.pop("old_id", None)
        if client.get("password") == SECRET_SENTINEL:
            existing = current_clients.get(client.get("id")) or (current_clients.get(old_id, {}) if old_id else {})
            client["password"] = existing.get("password", "")
