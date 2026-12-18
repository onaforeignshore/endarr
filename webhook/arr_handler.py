"""Webhook handler for *Arr events (Grab, Download, Test)."""

import json
import logging
import secrets
import time
from typing import Any, Dict, Optional

from config_loader import get_policy_for_torrent
from flask import current_app, jsonify, request
from models.blacklist import Blacklist
from sqlalchemy import func
from models.database import SessionLocal
from models.downloads import Download
from models.grabs import Grab
from models.pending_import import PendingImport

logger = logging.getLogger(__name__)


def format_kv(key: str, value: Any) -> str:
    """Format a key=value pair with cyan colouring.

    Args:
        key: The key name.
        value: The value to display.

    Returns:
        Coloured string like "{cyan}key=value{reset}".
    """
    return f"{{cyan}}{key}{{reset}}={value}"


def handle_arr_webhook():
    """Process incoming webhook from *Arr (Radarr, Sonarr, Lidarr).

    Returns:
        Flask response (JSON).
    """
    webhook_key = current_app.config.get("ENDARR_CONFIG", {}).get("webhook_key", "")
    if webhook_key:
        key = request.args.get("apikey")
        if not key or not secrets.compare_digest(key, webhook_key):
            logger.warning("{bold}Webhook{reset} {red}[ERROR]{reset} Invalid API key from {cyan}%s{reset}", request.remote_addr)
            return jsonify({"status": "unauthorized"}), 401

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"status": "no json"}), 200

    if "eventType" in data:
        if data["eventType"] == "Grab":
            return handle_grab(data)
        if data["eventType"] == "Download":
            return handle_download(data)
        event_type = data.get("eventType")
        if event_type == "Test":
            # Identify which *Arr sent the test
            if "movie" in data:
                arr_name = "Radarr"
            elif "series" in data:
                arr_name = "Sonarr"
            elif "artist" in data or "album" in data:
                arr_name = "Lidarr"
            else:
                arr_name = "Unknown *Arr"
            logger.info("{bold}Webhook{reset} {green}[TEST]{reset} Received test from {cyan}%s{reset} (eventType=%s)", arr_name, event_type)
        else:
            logger.debug("{bold}Webhook{reset} Ignored unknown eventType: {cyan}%s{reset}", event_type)
        return jsonify({"status": "ignored"}), 200

    logger.debug("{bold}Webhook{reset} Ignored unknown webhook payload structure")
    return jsonify({"status": "ignored"}), 200


def _resolve_arr_id(arr_client: Optional[str], arr_name: str, arrs: list) -> Optional[str]:
    """Resolve the ARR client id for a grab.

    When a single instance of the given arr type is configured, the webhook
    may omit arr_client; fall back to that instance's id so policy overrides
    keyed by arr_id still apply.
    """
    if arr_client:
        return arr_client
    matches = [a.get("id") for a in (arrs or [])
               if a.get("type") == arr_name and a.get("enabled", True) and a.get("id")]
    if len(matches) == 1:
        return matches[0]
    return None


def handle_grab(data: Dict[str, Any]):
    """Process a Grab event.

    Args:
        data: The webhook payload.

    Returns:
        Flask response JSON.
    """
    arr_name = None
    if "series" in data:
        arr_name = "sonarr"
        media_id = str(data.get("series", {}).get("id"))
        media_type = "episode"
        release_title = data.get("release", {}).get("releaseTitle", "") or data.get("title", "")
    elif "movie" in data:
        arr_name = "radarr"
        media_id = str(data.get("movie", {}).get("id"))
        media_type = "movie"
        release_title = data.get("release", {}).get("releaseTitle", "") or data.get("title", "")
    elif "artist" in data or "album" in data:
        arr_name = "lidarr"
        # Lidarr's Grab payload has an `albums` ARRAY; `album` only exists
        # on its Download event.
        albums = data.get("albums") or []
        media_id = str(data.get("artist", {}).get("id") or (albums[0].get("id") if albums else ""))
        media_type = "album"
        release_title = data.get("release", {}).get("releaseTitle", "") or data.get("title", "")
    else:
        logger.warning("Unknown *Arr type in grab")
        return jsonify({"status": "unknown arr"}), 200

    arr_client = request.args.get("arr_client")
    # Validate arr_client only if multiple ARRs of same type exist in config
    config = current_app.config["ENDARR_CONFIG"]
    arrs = config.get("arrs", [])
    same_type_count = sum(1 for a in arrs if a.get("type") == arr_name and a.get("enabled", True))
    if same_type_count > 1:
        if arr_client:
            # Check if arr_client matches any enabled ARR of this type
            valid = any(a.get("id") == arr_client for a in arrs if a.get("type") == arr_name and a.get("enabled", True))
            if not valid:
                logger.warning("{bold}Webhook{reset} Invalid arr_client '%s' for %s, falling back to auto-detection", arr_client, arr_name)
                arr_client = None
        else:
            logger.warning("{bold}Webhook{reset} Multiple %s instances detected but no arr_client provided. Using auto-detection (first instance).", arr_name)
    # else: ignore arr_client (single instance)

    client_id = request.args.get("client")

    db = SessionLocal()
    try:
        blacklisted = db.query(Blacklist).filter(
            func.lower(Blacklist.release_title) == (release_title or "").lower(),
            (Blacklist.arr_name == arr_name) | (Blacklist.arr_name.is_(None))
        ).first()
        if blacklisted:
            logger.info("{bold}Grab{reset} {yellow}[BLOCKED]{reset} Release {cyan}%s{reset} is blacklisted (reason=%s). Ignoring.",
                        release_title, blacklisted.reason)
            arr_client = current_app.config.get("ARR_CLIENTS", {}).get(arr_name)
            if arr_client:
                arr_client.reject_release(
                    release_title,
                    reason=f"Blacklisted: {blacklisted.reason}",
                    download_id=data.get("downloadId"),
                )
            return jsonify({"status": "blacklisted"}), 200

        # Check for duplicate within last 60 seconds
        recent = db.query(Grab).filter(
            Grab.release_title == release_title,
            Grab.arr_name == arr_name,
            Grab.media_id == media_id,
            Grab.grabbed_at > time.time() - 60
        ).first()
        if recent:
            logger.info("{bold}Grab{reset} Duplicate grab ignored: %s", release_title)
            return jsonify({"status": "duplicate"}), 200
    finally:
        db.close()

    # indexer/quality/size live on the `release` object, not at the payload
    # root (verified against Sonarr/Radarr/Lidarr WebhookRelease.cs on
    # develop, 2026-10-26: release.quality is the quality NAME string, e.g.
    # "WEBDL-1080p"). Null fields are omitted from the JSON entirely.
    release_obj = data.get("release") or {}
    indexer = release_obj.get("indexer", "")
    quality = release_obj.get("quality", "")
    size = release_obj.get("size", 0) or 0
    grabbed_at = time.time()

    db = SessionLocal()
    try:
        grab = Grab(
            release_title=release_title,
            arr_name=arr_name,
            grabbed_at=grabbed_at,
            media_id=media_id,
            media_type=media_type,
            indexer=indexer,
            quality=quality,
            size=size,
            raw_payload=json.dumps(data),
            client_id=client_id,     # download client ID (existing)
            arr_id=_resolve_arr_id(arr_client, arr_name, arrs),  # ARR client ID (or first matching instance)
        )
        db.add(grab)
        db.commit()
        logger.info("{bold}Grab{reset} {green}[SUCCESS]{reset} Recorded grab: {cyan}%s{reset} from {cyan}%s{reset} (%s, %s, %s)",
                    release_title, arr_name,
                    format_kv("client_ip", request.remote_addr),
                    format_kv("method", request.method),
                    format_kv("path", request.path))
    except Exception as e:
        logger.exception("{bold}Grab{reset} {red}[ERROR]{reset} Failed to store grab: %s", e)
        db.rollback()
    finally:
        db.close()
    return jsonify({"status": "grabbed"}), 200


def handle_download(data: Dict[str, Any]):
    """Process a Download event.

    Args:
        data: The webhook payload.

    Returns:
        Flask response JSON.
    """
    download_id = data.get("downloadId")
    if not download_id:
        logger.error("{bold}DownloadEvent{reset} {red}[ERROR]{reset} Missing downloadId from %s (%s, %s)",
                     request.remote_addr, format_kv("method", request.method), format_kv("path", request.path))
        return jsonify({"status": "missing downloadId"}), 200

    arr_name = None
    if "series" in data:
        arr_name = "sonarr"
    elif "movie" in data:
        arr_name = "radarr"
    elif "artist" in data or "album" in data:
        arr_name = "lidarr"
    else:
        return jsonify({"status": "unknown arr"}), 200

    is_upgrade = data.get("isUpgrade", False)
    media_id = None
    if "series" in data:
        media_id = str(data["series"].get("id"))
    elif "movie" in data:
        media_id = str(data["movie"].get("id"))
    elif "artist" in data:
        media_id = str(data["artist"].get("id"))

    arr_client = request.args.get("arr_client")
    # Validate arr_client only if multiple ARRs of same type exist in config
    config = current_app.config["ENDARR_CONFIG"]
    arrs = config.get("arrs", [])
    same_type_count = sum(1 for a in arrs if a.get("type") == arr_name and a.get("enabled", True))
    if same_type_count > 1:
        if arr_client:
            # Check if arr_client matches any enabled ARR of this type
            valid = any(a.get("id") == arr_client for a in arrs if a.get("type") == arr_name and a.get("enabled", True))
            if not valid:
                logger.warning("{bold}Webhook{reset} Invalid arr_client '%s' for %s, falling back to auto-detection", arr_client, arr_name)
                arr_client = None
        else:
            logger.warning("{bold}Webhook{reset} Multiple %s instances detected but no arr_client provided. Using auto-detection (first instance).", arr_name)
    # else: ignore arr_client (single instance)

    db = SessionLocal()
    try:
        download = db.query(Download).filter(Download.hash == download_id.lower()).first()
        if not download:
            # No download record yet – create pending import entry
            pending = PendingImport(
                hash=download_id.lower(),
                import_completed_at=time.time(),
                arr_name=arr_name,
                media_id=media_id,
                created_at=time.time(),
            )
            db.add(pending)
            db.commit()
            logger.info("{bold}DownloadEvent{reset} {yellow}[PENDING]{reset} Recorded pending import for {cyan}%s{reset} (torrent not yet seen in client)", download_id)
            return jsonify({"status": "pending"}), 200

        # else existing download: set import_completed_at as before...
        download.import_completed_at = time.time()

        if is_upgrade and media_id:
            old_download = db.query(Download).join(Grab).filter(
                Grab.media_id == media_id,
                Download.hash != download_id,
                Download.deleted_at.is_(None)
            ).first()
            if old_download:
                category = download.category or ""
                policy = get_policy_for_torrent(current_app.config["ENDARR_CONFIG"], arr_name, category)
                upgrade_action = policy.get("upgrade_action", "move_category")
                upgrade_category = policy.get("upgrade_category", "upgraded")

                client_instances_by_name = current_app.config.get("CLIENT_INSTANCES_BY_NAME", {})
                download_client = None
                for name, instance in client_instances_by_name.items():
                    if name == old_download.client_id:
                        download_client = instance
                        break

                if download_client:
                    if upgrade_action == "delete_immediate":
                        download_client.delete_torrent(old_download.hash, delete_files=True)
                        old_download.deleted_at = time.time()
                        old_download.delete_reason = "upgraded"
                        logger.info("{bold}Upgrade{reset} Deleted old torrent {cyan}%s{reset} (delete_immediate)", old_download.hash)
                    elif upgrade_action == "move_category":
                        download_client.set_torrent_category(old_download.hash, upgrade_category)
                        old_download.category = upgrade_category
                        logger.info("{bold}Upgrade{reset} Moved old torrent {cyan}%s{reset} to category {cyan}%s{reset}", old_download.hash, upgrade_category)
                    else:
                        logger.info("{bold}Upgrade{reset} Took no action on old torrent {cyan}%s{reset} (do_nothing)", old_download.hash)

                download.replaces_hash = old_download.hash
                old_download.replaced_by_hash = download.hash
                download.upgraded_at = time.time()
        db.commit()
        logger.info("{bold}DownloadEvent{reset} {green}[SUCCESS]{reset} Processed for {cyan}%s{reset} (upgrade=%s)", download_id, is_upgrade)
    except Exception as e:
        logger.exception("{bold}DownloadEvent{reset} {red}[ERROR]{reset} %s", e)
        db.rollback()
    finally:
        db.close()
    return jsonify({"status": "ok"}), 200
