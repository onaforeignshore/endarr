"""Endarr Flask application.

Provides REST API, webhook endpoint, configuration management,
download client integration, and watchdog orchestration.
"""

import glob
import logging
import re
import yaml
import os
import secrets
import shutil
import signal
import string
import tempfile
import threading
import time
from functools import wraps
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from config_loader import get_config_issues, load_config
from config_loader import save_config as save_yaml_config
from flask import Flask, jsonify, redirect, request, send_file, send_from_directory
from models.blacklist import Blacklist
from models.database import SessionLocal, init_db
from models.downloads import Download
from models.grabs import Grab
from services.arr_client import LidarrClient, RadarrClient, SonarrClient
import xmlrpc.client

from services.deluge import DelugeClient
from services.download_client import DownloadClient
from services.flood import FloodClient
from services.qbittorrent import QBittorrentClient
from services.rtorrent import RTorrentClient
from services.transmission import TransmissionClient
from services.utorrent import UTorrentClient
from services.watchdog import Watchdog, RUNTIME_ERRORS
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from utils.logging import setup_logging
from utils.time_utils import format_duration
from webhook.arr_handler import handle_arr_webhook


def generate_webhook_key(length: int = 32) -> str:
    """Generate a secure random webhook key."""
    alphabet = string.ascii_letters + string.digits
    return ''.join(secrets.choice(alphabet) for _ in range(length))

# -----------------------------------------------------------------------------
# Environment detection
# -----------------------------------------------------------------------------

def _is_docker() -> bool:
    """Detect if running inside a Docker container.

    Returns:
        True if inside Docker, False otherwise.
    """
    if os.path.exists('/.dockerenv'):
        return True
    try:
        with open('/proc/1/cgroup') as f:
            return any('docker' in line for line in f)
    except (FileNotFoundError, PermissionError):
        return False

IS_DOCKER = _is_docker()

# Setup logging first
setup_logging()
logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# Helper: apply sort to SQLAlchemy query
# -----------------------------------------------------------------------------
from utils.query_utils import apply_sort


# -----------------------------------------------------------------------------
# Flask app initialisation
# -----------------------------------------------------------------------------
app = Flask(__name__)

# Lock serialising restore vs. readers of module-level watchdog/client lists.
_restore_lock = threading.RLock()
SCAN_LOCK_TIMEOUT = 10

# Load configuration
config_path = os.getenv("ENDARR_CONFIG_PATH", "/app/config.yaml")
try:
    config = load_config(config_path)
    app.config["ENDARR_CONFIG"] = config

    # Apply persisted log level from config (overrides environment)
    ui_prefs = config.get("ui_preferences", {})
    desired_level = ui_prefs.get("log_level", "INFO")
    numeric = getattr(logging, desired_level, logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric)
    for handler in root.handlers:
        handler.setLevel(numeric)

    logger.info("{bold}Config{reset} Loaded from {cyan}%s{reset}", config_path)
except (OSError, ValueError, yaml.YAMLError) as e:
    logger.critical("{bold}Config{reset} {red}[ERROR]{reset} Failed to load config: %s", e)
    raise

def ensure_webhook_key(cfg: dict[str, Any], cfg_path: str) -> str:
    """Generate and persist an API key on first boot.

    If the config has no webhook_key, generate a secure random key, persist it
    to the config file, and print it to the log so the operator can retrieve it
    via `docker logs`. The key is never served over HTTP.

    Args:
        cfg: The loaded configuration dictionary (modified in-place).
        cfg_path: Path to the config file for persistence.

    Returns:
        The effective webhook key (existing or newly generated).
    """
    if cfg.get("webhook_key"):
        return cfg["webhook_key"]

    generated_key = generate_webhook_key()
    try:
        cfg["webhook_key"] = generated_key
        save_yaml_config(cfg, cfg_path)
        logger.info("=" * 62)
        logger.info("{bold}API{reset} {green}Generated new API key:{reset} {cyan}%s{reset}", generated_key)
        logger.info("{bold}API{reset} Copy this key into the WebUI when prompted.")
        logger.info("{bold}API{reset} It is also used in *Arr webhook URLs:?apikey=<key>")
        logger.info("=" * 62)
    except OSError as e:
        # Most likely a read-only config mount: the key exists only for this
        # process and will change on every restart, silently breaking webhook
        # URLs. Make this loud.
        logger.critical(
            "{bold}Config{reset} {red}[ERROR]{reset} Could not persist generated API key: %s", e
        )
        logger.critical(
            "{bold}Config{reset} The API key will change on EVERY restart and all webhook URLs will stop working."
        )
        logger.critical(
            "{bold}Config{reset} Remove the ':ro' flag from the config.yaml volume mount (first boot only)"
            " or set webhook_key manually in config.yaml."
        )
        logger.info("=" * 62)
        logger.info("{bold}API{reset} {yellow}TEMPORARY API key (not persisted):{reset} {cyan}%s{reset}", generated_key)
        logger.info("=" * 62)
    return generated_key


def _load_arr_clients(config):
    """Build Arr clients from config and return (clients, names) dicts."""
    arr_clients = {}
    arr_names = {}
    for arr in config.get("arrs", []):
        if not arr.get("enabled", True):
            logger.info("{bold}ArrClient{reset} Skipping disabled {cyan}%s{reset}", arr.get("name"))
            continue
        arr_type = arr.get("type")
        url = arr.get("url")
        api_key = arr.get("api_key")
        if url and api_key:
            _retry = config.get("retry", {}) or {}
            if arr_type == "sonarr":
                arr_client = SonarrClient(url, api_key,
                                         retry_retries=_retry.get("arr_retries", 3),
                                         retry_base_delay=_retry.get("arr_base_delay", 0.5),
                                         retry_factor=_retry.get("arr_factor", 2.0),
                                         rate_limit_rps=_retry.get("arr_rate_limit_rps", 0.0))
            elif arr_type == "radarr":
                arr_client = RadarrClient(url, api_key,
                                         retry_retries=_retry.get("arr_retries", 3),
                                         retry_base_delay=_retry.get("arr_base_delay", 0.5),
                                         retry_factor=_retry.get("arr_factor", 2.0),
                                         rate_limit_rps=_retry.get("arr_rate_limit_rps", 0.0))
            elif arr_type == "lidarr":
                arr_client = LidarrClient(url, api_key,
                                         retry_retries=_retry.get("arr_retries", 3),
                                         retry_base_delay=_retry.get("arr_base_delay", 0.5),
                                         retry_factor=_retry.get("arr_factor", 2.0),
                                         rate_limit_rps=_retry.get("arr_rate_limit_rps", 0.0))
            else:
                continue
            client_id = arr["id"]
            if hasattr(arr_client, "detect_api_version"):
                try:
                    detected = arr_client.detect_api_version()
                    logger.info("{bold}ArrClient{reset} Detected {cyan}%s{reset} API version {cyan}%s{reset}",
                                arr.get("name", client_id), detected)
                except RUNTIME_ERRORS as e:  # pragma: no cover - defensive
                    logger.warning("{bold}ArrClient{reset} API version detection failed for {cyan}%s{reset}: %s",
                                   arr.get("name", client_id), e)
            arr_client._arr_type = arr_type
            arr_clients[client_id] = arr_client
            arr_names[client_id] = arr.get("name", client_id)
            logger.info("{bold}ArrClient{reset} Initialized {cyan}%s{reset} client for {cyan}%s{reset}",
                       arr.get("name"), url)
        else:
            logger.warning("{bold}ArrClient{reset} Missing url or api_key for {cyan}%s{reset}, skipping",
                           arr.get("name"))
    return arr_clients, arr_names


def _build_download_clients(config, arr_clients):
    """Build download client instances and (unstarted) watchdogs from config."""
    download_clients = config.get("download_clients", []) or []
    enabled_download_clients = [dl for dl in download_clients if dl.get("enabled", True)]

    client_instances = []
    client_instances_by_name = {}
    watchdogs = []

    if not enabled_download_clients:
        logger.warning("{bold}DownloadClient{reset} No enabled download client found. Watchdog will not start.")
        return client_instances, client_instances_by_name, watchdogs

    for client_config in enabled_download_clients:
        client_type = client_config.get("type")
        client: DownloadClient | None = None

        if client_type == "qbittorrent":
            host = client_config.get("host", "qbittorrent")
            port = int(client_config.get("port", 8080))
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            timeout = client_config.get("timeout_seconds", 10)
            client = QBittorrentClient(host, port, username, password, timeout)

        elif client_type == "transmission":
            host = client_config.get("host", "transmission")
            port = int(client_config.get("port", 9091))
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            timeout = client_config.get("timeout_seconds", 10)
            client = TransmissionClient(host, port, username, password, timeout)

        elif client_type == "deluge":
            host = client_config.get("host", "deluge")
            port = int(client_config.get("port", 58846))
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            timeout = client_config.get("timeout_seconds", 10)
            client = DelugeClient(host, port, username, password, timeout)

        elif client_type == "rtorrent":
            host = client_config.get("host", "rtorrent")
            port = int(client_config.get("port", 80))
            rpc_path = client_config.get("rpc_path", "/RPC2")
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            use_ssl = client_config.get("use_ssl", False)
            timeout = client_config.get("timeout_seconds", 10)
            client = RTorrentClient(host, port, rpc_path, username, password, use_ssl, timeout)

        elif client_type == "utorrent":
            host = client_config.get("host", "utorrent")
            port = int(client_config.get("port", 8080))
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            use_ssl = client_config.get("use_ssl", False)
            timeout = client_config.get("timeout_seconds", 10)
            client = UTorrentClient(host, port, username, password, use_ssl, timeout)

        elif client_type == "flood":
            host = client_config.get("host", "flood")
            port = int(client_config.get("port", 3000))
            username = client_config.get("username", "")
            password = client_config.get("password", "")
            use_ssl = client_config.get("use_ssl", False)
            timeout = client_config.get("timeout_seconds", 10)
            client = FloodClient(host, port, username, password, use_ssl, timeout)

        else:
            logger.warning("{bold}DownloadClient{reset} Unsupported client type: {cyan}%s{reset}", client_type)
            continue

        if client:
            client_instances.append(client)
            name = client_config.get("name", client_config.get("id", "unknown"))
            client_instances_by_name[name] = client

            # Determine interval: client override or global
            client_interval = client_config.get("watchdog_interval")
            if client_interval is None:
                watchdog_cfg = config.get("watchdog", {})
                client_interval = int(watchdog_cfg.get("interval_seconds", 900))

            w = Watchdog(config, client, arr_clients,
                         client_interval,
                         client_config.get("name", client_config.get("id")),
                         client_id=client_config.get("id"))
            watchdogs.append(w)

    return client_instances, client_instances_by_name, watchdogs


init_db()
logger.info("{bold}Database{reset} Initialized")

# First-boot API key generation
webhook_key = ensure_webhook_key(config, config_path)
config["webhook_key"] = webhook_key
app.config["ENDARR_CONFIG"] = config
if not webhook_key:
    logger.warning("{bold}Config{reset} No webhook_key configured - API and webhooks are UNAUTHENTICATED until one is set.")

# -----------------------------------------------------------------------------
# Load ARR clients
# -----------------------------------------------------------------------------
arr_clients, arr_names = _load_arr_clients(config)
app.config["ARR_CLIENTS"] = arr_clients
app.config["ARR_CLIENT_NAMES"] = arr_names

# -----------------------------------------------------------------------------
# Download clients and watchdogs
# -----------------------------------------------------------------------------
client_instances, client_instances_by_name, watchdogs = _build_download_clients(
    config, app.config["ARR_CLIENTS"]
)
for w in watchdogs:
    w.start()
    logger.info("{bold}Watchdog{reset} Started for {cyan}%s{reset} (interval={cyan}%d{reset}s)",
                w.name, w.interval)

# Store client instances and watchdogs for webhook access
app.config["CLIENT_INSTANCES"] = client_instances
app.config["WATCHDOGS"] = watchdogs
app.config["CLIENT_INSTANCES_BY_NAME"] = client_instances_by_name

# -----------------------------------------------------------------------------
# Health checker (background thread)
# -----------------------------------------------------------------------------
app.config['CLIENT_HEALTH'] = {}
app.config['ARR_HEALTH'] = {}

def start_health_checker() -> None:
    """Start a background thread to periodically check download and ARR client health."""
    def health_check_loop() -> None:
        while True:
            with _restore_lock:
                current_clients = dict(app.config.get("CLIENT_INSTANCES_BY_NAME", client_instances_by_name))
                arr_clients = dict(app.config.get("ARR_CLIENTS", {}))
            # Check download clients
            for name, client in current_clients.items():
                try:
                    client.get_torrents()
                    app.config['CLIENT_HEALTH'][name] = True
                except RUNTIME_ERRORS as e:
                    app.config['CLIENT_HEALTH'][name] = False
                    logger.warning("{bold}HealthChecker{reset} Download client {cyan}%s{reset} unhealthy: %s", name, e)

            # Check ARR clients
            for arr_id, arr_client in arr_clients.items():
                try:
                    app.config['ARR_HEALTH'][arr_id] = arr_client.health()
                except RUNTIME_ERRORS as e:
                    app.config['ARR_HEALTH'][arr_id] = False
                    logger.warning("{bold}HealthChecker{reset} ARR client {cyan}%s{reset} unhealthy: %s", arr_id, e)

            time.sleep(60)

    thread = threading.Thread(target=health_check_loop, daemon=True)
    thread.start()

start_health_checker()

# -----------------------------------------------------------------------------
# Shutdown signal handlers
# -----------------------------------------------------------------------------
def shutdown_gracefully(signum: int, frame: Any) -> None:
    """Handle SIGTERM/SIGINT to stop watchdogs and exit cleanly."""
    logger.info("{bold}Shutdown{reset} Received signal, stopping watchdogs...")
    with _restore_lock:
        current_watchdogs = list(watchdogs)
    for w in current_watchdogs:
        w.stop()
    SessionLocal.remove()
    logger.info("{bold}Shutdown{reset} Complete")
    raise SystemExit(0)

signal.signal(signal.SIGTERM, shutdown_gracefully)
signal.signal(signal.SIGINT, shutdown_gracefully)

app.config["CONFIG_PATH"] = config_path

# -----------------------------------------------------------------------------
# Config helpers
# -----------------------------------------------------------------------------
def get_config() -> dict[str, Any]:
    """Return the current configuration dictionary from app config."""
    return app.config["ENDARR_CONFIG"]

def save_config(config_dict: dict[str, Any]) -> None:
    """Save configuration to YAML file and update in‑memory config.

    Args:
        config_dict: The configuration dictionary to save.

    Raises:
        Exception: On save failure.
    """
    config_path = app.config.get("CONFIG_PATH", os.getenv("ENDARR_CONFIG_PATH", "/app/config.yaml"))
    try:
        save_yaml_config(config_dict, config_path)
        app.config["ENDARR_CONFIG"] = config_dict
        # Keep running watchdogs in sync with the saved config
        with _restore_lock:
            for w in list(watchdogs):
                w.config = config_dict
        logger.info("{bold}Config{reset} Saved to {cyan}%s{reset}", config_path)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as e:
        logger.exception("{bold}Config{reset} {red}[ERROR]{reset} Failed to save config to %s: %s", config_path, e)
        raise

# -----------------------------------------------------------------------------
# Authentication decorator
# -----------------------------------------------------------------------------
def require_apikey(f):
    """Decorator to require a valid API key for endpoints."""
    @wraps(f)
    def decorated(*args, **kwargs):
        webhook_key = get_config().get("webhook_key", "")
        if webhook_key:
            key = request.args.get("apikey") or request.headers.get("X-Api-Key")
            if not key or not secrets.compare_digest(key, webhook_key):
                logger.warning("{bold}API{reset} {yellow}[UNAUTHORIZED]{reset} Invalid API key from {cyan}%s{reset} for %s %s",
                               request.remote_addr, request.method, request.path)
                return jsonify({"error": "Unauthorized"}), 401
        logger.debug("{bold}API{reset} Authenticated request: %s %s from %s", request.method, request.path, request.remote_addr)
        return f(*args, **kwargs)
    return decorated

# -----------------------------------------------------------------------------
# CSRF protection: reject state-changing cross-origin browser requests.
# API clients (curl, *Arr webhooks) are unaffected; they never send Origin.
# -----------------------------------------------------------------------------
@app.before_request
def _csrf_guard():
    """Reject state-changing requests whose Origin mismatches the Host."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("Origin")
        if origin:
            try:
                origin_host = urlparse(origin).netloc
            except ValueError:
                origin_host = None
            host = request.headers.get("Host", "")
            if not origin_host or origin_host != host:
                logger.warning("{bold}API{reset} {yellow}[FORBIDDEN]{reset} Cross-origin %s from %s (Origin=%s)",
                               request.path, request.remote_addr, origin)
                return jsonify({"error": "Cross-origin request rejected"}), 403
    return None


# -----------------------------------------------------------------------------
# Static & core endpoints
# -----------------------------------------------------------------------------
@app.route("/health", methods=["GET"])
def health():
    """Simple health check endpoint."""
    logger.debug("{bold}Health{reset} Check from %s", request.remote_addr)
    return jsonify({"status": "ok"}), 200

@app.route('/ui')
@app.route('/ui/<path:filename>')
def serve_ui(filename: str = 'index.html'):
    """Serve static UI files."""
    return send_from_directory('ui', filename)

@app.route("/")
def root():
    return redirect("/ui")

# -----------------------------------------------------------------------------
# System information endpoints
# -----------------------------------------------------------------------------
@app.route("/api/v1/status", methods=["GET"])
@require_apikey
def api_status():
    """Return system status including downloaded and ARR client health."""
    uptime_seconds = int(time.time() - start_time) if 'start_time' in globals() else 0
    uptime_str = format_duration(uptime_seconds)

    config = get_config()

    download_clients_status = []
    with _restore_lock:
        watchdogs_snapshot = list(watchdogs)
    for client_config in config.get("download_clients", []):
        if not client_config.get("enabled", True):
            continue
        client_name = client_config.get("name", client_config.get("id", "Unknown"))

        # Find corresponding watchdog
        watchdog_instance = next((w for w in watchdogs_snapshot if w.name == client_name), None)

        connected = app.config['CLIENT_HEALTH'].get(client_name, False)
        interval = watchdog_instance.interval if watchdog_instance else 0
        last_run = watchdog_instance.last_run if watchdog_instance else None
        running = watchdog_instance.thread.is_alive() if (watchdog_instance and watchdog_instance.thread) else False

        download_clients_status.append({
            "name": client_name,
            "connected": connected,
            "watchdog_interval": interval,
            "watchdog_last_run": last_run,
            "watchdog_running": running
        })

    arr_clients_status = []
    arr_clients_dict = app.config.get("ARR_CLIENTS", {})
    arr_client_names = app.config.get("ARR_CLIENT_NAMES", {})
    for client_id, client in arr_clients_dict.items():
        name = arr_client_names.get(client_id, client_id)
        connected = app.config['ARR_HEALTH'].get(client_id, False)
        arr_clients_status.append({"name": name, "connected": connected})

    status = {
        "version": "0.3.2",
        "download_clients": download_clients_status,
        "arr_clients": arr_clients_status,
        "uptime": uptime_str
    }
    return jsonify(status)

@app.route("/api/v1/system/environment", methods=["GET"])
@require_apikey
def api_system_environment():
    """Return whether the application is running inside Docker."""
    return jsonify({"is_docker": IS_DOCKER})

@app.route("/api/v1/system/restart", methods=["POST"])
@require_apikey
def api_system_restart():
    """Restart the application (works in both Docker and standalone)."""
    def _restart():
        time.sleep(0.5)
        os._exit(0)
    threading.Thread(target=_restart, daemon=True).start()
    return jsonify({"status": "restarting"})

@app.route("/api/v1/system/shutdown", methods=["POST"])
@require_apikey
def api_system_shutdown():
    """Shutdown the application (not allowed in Docker)."""
    if IS_DOCKER:
        return jsonify({"error": "Shutdown is not available in Docker. Use 'docker stop' instead."}), 400
    def _shutdown():
        time.sleep(0.5)
        os._exit(0)
    threading.Thread(target=_shutdown, daemon=True).start()
    return jsonify({"status": "shutting down"})

@app.route("/api/v1/system/log-level", methods=["GET"])
@require_apikey
def api_get_log_level():
    """Return the current log level of the root logger."""
    level = logging.getLogger().getEffectiveLevel()
    level_name = logging.getLevelName(level)
    handler_info = [{"class": h.__class__.__name__, "level": logging.getLevelName(h.level)} for h in logging.getLogger().handlers]
    return jsonify({"level": level_name, "handlers": handler_info})

@app.route("/api/v1/system/log-level", methods=["POST"])
@require_apikey
def api_set_log_level():
    """Set the log level (persists in config.yaml)."""
    data = request.get_json()
    new_level = data.get("level", "").upper()
    valid_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    if new_level not in valid_levels:
        return jsonify({"error": f"Invalid level. Must be one of: {', '.join(valid_levels)}"}), 400

    numeric_level = getattr(logging, new_level)
    root = logging.getLogger()
    root.setLevel(numeric_level)
    for handler in list(root.handlers):
        try:
            handler.setLevel(numeric_level)
        except (ValueError, TypeError, AttributeError):
            pass

    gunicorn_logger = logging.getLogger('gunicorn.error')
    if gunicorn_logger:
        gunicorn_logger.setLevel(numeric_level)

    # Persist in config
    config = get_config()
    if "ui_preferences" not in config:
        config["ui_preferences"] = {}
    config["ui_preferences"]["log_level"] = new_level
    try:
        save_config(config)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as e:
        logger.error("{bold}System{reset} Failed to save log level preference: %s", e)

    logger.warning("{bold}System{reset} Log level changed to {cyan}%s{reset} by %s",
                   new_level, request.remote_addr)
    return jsonify({"status": "ok", "level": new_level})

@app.route("/api/v1/stats", methods=["GET"])
@require_apikey
def api_stats():
    """Return dashboard statistics: active torrents, grabs (24h), deletions (24h)."""
    db = SessionLocal()
    try:
        active = db.query(Download).filter(Download.deleted_at.is_(None)).count()
        yesterday = time.time() - 86400
        grabs = db.query(Grab).filter(Grab.grabbed_at > yesterday).count()
        deletions = db.query(Download).filter(Download.deleted_at > yesterday).count()
        return jsonify({"active_torrents": active, "grabs_24h": grabs, "deletions_24h": deletions})
    finally:
        db.close()

@app.route("/api/v1/db_info", methods=["GET"])
@require_apikey
def api_db_info():
    """Return database file size and record counts."""
    db = SessionLocal()
    try:
        db_path = os.getenv("ENDARR_DATA_DIR", "/data") + "/endarr.db"
        if not os.path.exists(db_path):
            db_path = os.path.join(os.path.dirname(app.config["CONFIG_PATH"]), "endarr.db")
        size_bytes = os.path.getsize(db_path) if os.path.exists(db_path) else 0
        size_mb = round(size_bytes / (1024 * 1024), 2)
        grabs_count = db.query(Grab).count()
        downloads_count = db.query(Download).count()
        blacklist_count = db.query(Blacklist).count()
        return jsonify({"size_mb": size_mb, "grabs_count": grabs_count, "downloads_count": downloads_count, "blacklist_count": blacklist_count})
    except (OSError, SQLAlchemyError) as e:
        logger.exception("Failed to get db info")
        return jsonify({"error": str(e)}), 500
    finally:
        db.close()

@app.route("/api/v1/logs", methods=["GET"])
@require_apikey
def api_logs_list():
    """Return list of available log files with metadata."""
    log_dir = os.getenv('ENDARR_DATA_DIR', '/data')
    log_files = sorted(glob.glob(os.path.join(log_dir, 'endarr.txt*')), key=os.path.getmtime, reverse=True)
    files = []
    for path in log_files:
        try:
            st = os.stat(path)
            files.append({"name": os.path.basename(path), "size": st.st_size, "last_modified": st.st_mtime})
        except OSError:
            continue
    return jsonify({"files": files})

@app.route("/api/v1/logs/download", methods=["GET"])
@require_apikey
def api_logs_download():
    """Download a specific log file."""
    filename = request.args.get('file', '')
    if not filename or '..' in filename or '/' in filename:
        return jsonify({"error": "Invalid filename"}), 400
    log_dir = os.getenv('ENDARR_DATA_DIR', '/data')
    file_path = os.path.join(log_dir, filename)
    if not os.path.isfile(file_path):
        return jsonify({"error": "File not found"}), 404
    return send_file(file_path, mimetype='text/plain', as_attachment=True, download_name=filename)

@app.route("/api/v1/logs", methods=["DELETE"])
@require_apikey
def api_logs_clear():
    """Delete all log files (current and rotated)."""
    log_dir = os.getenv('ENDARR_DATA_DIR', '/data')
    pattern = os.path.join(log_dir, 'endarr.txt*')
    deleted = 0
    for file_path in glob.glob(pattern):
        try:
            os.remove(file_path)
            deleted += 1
        except OSError:
            pass
    new_log = os.path.join(log_dir, 'endarr.txt')
    with open(new_log, 'w'):
        pass
    logger.info("{bold}API{reset} Cleared %d log file(s) by %s", deleted, request.remote_addr)
    return jsonify({"status": "ok", "deleted": deleted})

# -----------------------------------------------------------------------------
# Configuration endpoints
# -----------------------------------------------------------------------------
# Sentinel value used to redact secrets in API responses. The UI echoes it back
# unchanged; the server replaces it with the stored value before saving.
from utils.config_secrets import SECRET_SENTINEL, redact_config_secrets, unredact_config_secrets


@app.route("/api/v1/config", methods=["GET"])
@require_apikey
def api_get_config():
    """Return the configuration with secrets redacted."""
    config = get_config()
    logger.info("{bold}API{reset} {green}[SUCCESS]{reset} Config fetched (keys: %s)", list(config.keys()))
    return jsonify(redact_config_secrets(config))

@app.route("/api/v1/config", methods=["POST"])
@require_apikey
def api_post_config():
    """Save the entire configuration (must include all required keys)."""
    new_config = request.get_json()
    if not new_config:
        logger.warning("{bold}API{reset} {yellow}[BAD REQUEST]{reset} No JSON body in POST /api/v1/config from %s", request.remote_addr)
        return jsonify({"error": "No JSON body"}), 400
    required = ["webhook_key", "defaults", "arrs", "categories", "protection", "dangerous_extensions", "grabs_retention_days"]
    for key in required:
        if key not in new_config:
            logger.warning("{bold}API{reset} {yellow}[BAD REQUEST]{reset} Missing required key '%s' in config from %s", key, request.remote_addr)
            return jsonify({"error": f"Missing required key: {key}"}), 400
    # Never allow the API key to be changed through the generic config endpoint
    new_config["webhook_key"] = get_config().get("webhook_key", "")
    # Restore redacted secrets from the stored config
    unredact_config_secrets(new_config)
    try:
        old_extensions = get_config().get("dangerous_extensions", [])
        save_config(new_config)
        if new_config.get("dangerous_extensions", []) != old_extensions:
            # Re-evaluate cached dangerous-file verdicts with the new list.
            db = SessionLocal()
            try:
                db.query(Download).update({"dangerous_files": 0})
                db.commit()
            finally:
                db.close()
        logger.info("{bold}API{reset} {green}[SUCCESS]{reset} Config updated by %s", request.remote_addr)
        return jsonify({"status": "ok"}), 200
    except (OSError, ValueError, KeyError, yaml.YAMLError) as e:
        logger.exception("{bold}API{reset} {red}[ERROR]{reset} Failed to save config: %s", e)
        return jsonify({"error": str(e)}), 500

@app.route("/api/v1/config/issues", methods=["GET"])
@require_apikey
def api_config_issues():
    """Return list of configuration validation issues."""
    issues = get_config_issues()
    return jsonify({"issues": [i.to_dict() if hasattr(i, 'to_dict') else {"field": i.field, "message": i.message} for i in issues]})

@app.route("/api/v1/config/deprecated", methods=["GET"])
@require_apikey
def api_config_deprecated():
    """Return whether the config contains deprecated legacy fields."""
    from config_loader import has_deprecated_fields
    config = get_config()
    return jsonify({"has_deprecated": has_deprecated_fields(config)})

@app.route("/api/v1/config/migrate_legacy", methods=["POST"])
@require_apikey
def api_config_migrate_legacy():
    """Convert legacy seeding policy fields to the calculated policy."""
    from config_loader import load_config, yaml
    config_path = app.config.get("CONFIG_PATH", os.getenv("ENDARR_CONFIG_PATH", "/app/config.yaml"))

    # Load the existing file's data structure (with comments)
    with open(config_path) as f:
        data = yaml.load(f) or {}

    defaults = data.get("defaults", {})
    legacy_keys = [
        "ratio_goal", "seed_time_seconds", "upload_amount_bytes",
        "min_seeders", "idle_seconds", "no_availability_seconds"
    ]

    conditions = []
    guards = []
    if "ratio_goal" in defaults:
        conditions.append({"type": "ratio", "threshold": defaults.pop("ratio_goal")})
    if "seed_time_seconds" in defaults:
        conditions.append({"type": "time", "threshold": defaults.pop("seed_time_seconds")})
    if "idle_seconds" in defaults:
        conditions.append({"type": "idle", "threshold": defaults.pop("idle_seconds")})
    if "no_availability_seconds" in defaults:
        conditions.append({"type": "availability", "threshold": defaults.pop("no_availability_seconds")})
    # Legacy vetoes become guards (deletion is ALLOWED only when these are met),
    # preserving their original "don't delete until uploaded/seeded enough" semantics.
    if "upload_amount_bytes" in defaults:
        guards.append({"type": "min_upload", "threshold": defaults.pop("upload_amount_bytes")})
    if "min_seeders" in defaults:
        guards.append({"type": "min_seeders", "threshold": defaults.pop("min_seeders")})

    delete_policy = defaults.get("delete_policy")
    if delete_policy in ("ratio", "time", "idle", "availability", "all"):
        defaults["delete_policy"] = "calculated"
        if conditions or guards:
            if "deletion_rules" not in defaults or not isinstance(defaults.get("deletion_rules"), dict):
                defaults["deletion_rules"] = {}
            # Preserve an existing operator, else mirror the legacy semantics
            if "operator" not in defaults["deletion_rules"]:
                defaults["deletion_rules"]["operator"] = defaults.get("operator", "any")
            # Legacy 'all' used the flat fields as an AND list; map to conditions
            if delete_policy == "all" and not defaults["deletion_rules"].get("conditions"):
                defaults["deletion_rules"]["operator"] = "all"
            if conditions:
                defaults["deletion_rules"]["conditions"] = conditions
            if guards:
                defaults["deletion_rules"]["guards"] = guards
        changed = True
    else:
        changed = False
        for key in legacy_keys:
            defaults.pop(key, None)
        # Convert leftover thresholds only when the policy is not a deliberate
        # non-legacy choice (immediate/none/calculated).
        if conditions or guards:
            if defaults.get("delete_policy") not in ("immediate", "none", "calculated"):
                defaults["delete_policy"] = "calculated"
                if "deletion_rules" not in defaults or not isinstance(defaults.get("deletion_rules"), dict):
                    defaults["deletion_rules"] = {}
                defaults["deletion_rules"].setdefault("operator", defaults.get("operator", "any"))
                if conditions:
                    defaults["deletion_rules"]["conditions"] = conditions
                if guards:
                    defaults["deletion_rules"]["guards"] = guards
                changed = True

    if changed:
        # Save the modified data structure (preserves comments)
        with open(config_path, 'w') as f:
            yaml.dump(data, f)
        # Reload the config to update the in‑memory copy
        app.config["ENDARR_CONFIG"] = load_config(config_path)
        logger.info("Legacy fields converted to calculated policy (comments preserved)")

    return jsonify({"status": "ok", "changed": changed})

@app.route("/api/v1/webhook_key/reset", methods=["POST"])
@require_apikey
def api_reset_webhook_key():
    """Reset the webhook key to a new random value."""
    try:
        config = get_config()
        new_key = generate_webhook_key()
        config["webhook_key"] = new_key
        save_config(config)
        app.config["ENDARR_CONFIG"]["webhook_key"] = new_key
        logger.info("{bold}API{reset} Webhook key reset by %s", request.remote_addr)
        return jsonify({"webhook_key": new_key})
    except (OSError, ValueError, KeyError, yaml.YAMLError) as e:
        logger.exception("Webhook key reset error")
        return jsonify({"error": str(e)}), 500

# -----------------------------------------------------------------------------
# Client management endpoints (test connections)
# -----------------------------------------------------------------------------
@app.route("/api/v1/test_arr", methods=["POST"])
@require_apikey
def api_test_arr():
    """Test connection to an ARR client."""
    data = request.get_json()
    arr_type = data.get("type")
    url = data.get("url")
    api_key = data.get("api_key")
    # Resolve redacted sentinel to the stored API key (match by client id)
    if api_key == SECRET_SENTINEL:
        api_key = next(
            (a.get("api_key", "") for a in (get_config().get("arrs") or [])
             if isinstance(a, dict) and a.get("id") == data.get("id")),
            "",
        )
    if not arr_type or not url or not api_key:
        logger.warning("{bold}API{reset} {yellow}[BAD REQUEST]{reset} Missing fields in /api/v1/test_arr from %s", request.remote_addr)
        return jsonify({"error": "Missing type, url, or api_key"}), 400
    logger.info("{bold}API{reset} Testing connection to {cyan}%s{reset} at {cyan}%s{reset}", arr_type, url)
    try:
        if arr_type == "radarr":
            client = RadarrClient(url, api_key)
        elif arr_type == "sonarr":
            client = SonarrClient(url, api_key)
        elif arr_type == "lidarr":
            client = LidarrClient(url, api_key)
        else:
            logger.warning("{bold}API{reset} Unknown arr type: %s", arr_type)
            return jsonify({"error": f"Unknown arr type: {arr_type}"}), 400
        if client.health():
            logger.info("{bold}API{reset} {green}[SUCCESS]{reset} Connection to %s at %s succeeded", arr_type, url)
            return jsonify({"status": "ok", "message": f"Connected to {arr_type} successfully"}), 200
        else:
            logger.warning("{bold}API{reset} {yellow}[FAIL]{reset} Connection to %s at %s failed", arr_type, url)
            return jsonify({"status": "error", "message": "Invalid API key or unreachable"}), 400
    except RUNTIME_ERRORS as e:
        logger.exception("{bold}API{reset} {red}[ERROR]{reset} Test connection to %s at %s failed: %s", arr_type, url, e)
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/api/v1/test_download_client", methods=["POST"])
@require_apikey
def api_test_download_client():
    """Test connection to a download client (uses the same logic as initialisation)."""
    data = request.get_json()
    client_type = data.get("type")
    # Resolve redacted sentinel to the stored password (match by client id)
    if data.get("password") == SECRET_SENTINEL:
        data["password"] = next(
            (c.get("password", "") for c in (get_config().get("download_clients") or [])
             if isinstance(c, dict) and c.get("id") == data.get("id")),
            "",
        )

    # --- qBittorrent ---
    if client_type == "qbittorrent":
        host = data.get("host")
        port = data.get("port")
        username = data.get("username", "")
        password = data.get("password", "")
        use_ssl = data.get("use_ssl", False)
        protocol = "https" if use_ssl else "http"
        url = f"{protocol}://{host}:{port}"
        try:
            import requests
            session = requests.Session()
            login_url = f"{url}/api/v2/auth/login"
            resp = session.post(login_url, data={"username": username, "password": password}, timeout=10)
            if resp.status_code not in (200, 204):
                return jsonify({"error": "Invalid credentials"}), 400
            torrents_url = f"{url}/api/v2/torrents/info"
            resp2 = session.get(torrents_url, timeout=10)
            if resp2.status_code != 200:
                return jsonify({"error": "Failed to fetch torrents"}), 400
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    # --- Transmission ---
    elif client_type == "transmission":
        host = data.get("host")
        port = data.get("port")
        username = data.get("username", "")
        password = data.get("password", "")
        try:
            from transmission_rpc import Client
            client = Client(
                host=host,
                port=port,
                username=username or None,
                password=password or None,
                timeout=10
            )
            client.get_session()
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    # --- Deluge ---
    elif client_type == "deluge":
        host = data.get("host")
        port = data.get("port")
        username = data.get("username", "")
        password = data.get("password", "")
        try:
            from deluge_client import DelugeRPCClient
            client = DelugeRPCClient(host, port, username, password, timeout=10)
            client.connect()
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    # --- rTorrent ---
    elif client_type == "rtorrent":
        host = data.get("host")
        port = data.get("port")
        rpc_path = data.get("rpc_path", "/RPC2")
        use_ssl = data.get("use_ssl", False)
        protocol = "https" if use_ssl else "http"
        url = f"{protocol}://{host}:{port}{rpc_path}"
        try:
            server = xmlrpc.client.ServerProxy(url)
            server.system.listMethods()
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    # --- uTorrent ---
    elif client_type == "utorrent":
        host = data.get("host")
        port = data.get("port")
        username = data.get("username", "")
        password = data.get("password", "")
        use_ssl = data.get("use_ssl", False)
        protocol = "https" if use_ssl else "http"
        url = f"{protocol}://{host}:{port}/gui/token.html"
        try:
            import requests
            session = requests.Session()
            resp = session.get(url, auth=(username, password), timeout=10)
            resp.raise_for_status()
            import re
            match = re.search(r"<div[^>]*id=[\"']token[\"'][^>]*>([^<]+)</div>", resp.text)
            if not match:
                return jsonify({"error": "Could not extract token"}), 400
            token = match.group(1)
            list_url = f"{protocol}://{host}:{port}/gui/"
            params = {"list": 1, "token": token}
            resp2 = session.get(list_url, params=params, auth=(username, password), timeout=10)
            resp2.raise_for_status()
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    # --- Flood ---
    elif client_type == "flood":
        host = data.get("host")
        port = data.get("port")
        username = data.get("username", "")
        password = data.get("password", "")
        use_ssl = data.get("use_ssl", False)
        protocol = "https" if use_ssl else "http"
        base_url = f"{protocol}://{host}:{port}/api"
        try:
            import requests
            session = requests.Session()
            auth_resp = session.post(
                f"{base_url}/auth/authenticate",
                json={"username": username, "password": password},
                timeout=10
            )
            auth_resp.raise_for_status()
            torrents_resp = session.get(f"{base_url}/torrents", timeout=10)
            torrents_resp.raise_for_status()
            return jsonify({"status": "ok"}), 200
        except RUNTIME_ERRORS as e:
            logger.exception("Test download client failed")
            return jsonify({"error": str(e)}), 400

    else:
        return jsonify({"error": f"Unsupported client type: {client_type}"}), 400

# -----------------------------------------------------------------------------
# Data retrieval endpoints
# -----------------------------------------------------------------------------
@app.route("/api/v1/torrents", methods=["GET"])
@require_apikey
def api_torrents():
    """Return list of torrents with optional filtering and pagination."""
    db = SessionLocal()
    try:
        query = db.query(Download)

        status = request.args.get("status")
        if status == "active":
            query = query.filter(Download.deleted_at.is_(None))
        elif status == "deleted":
            query = query.filter(Download.deleted_at.isnot(None))
        elif status == "ignored":
            query = query.filter(Download.ignored == True, Download.deleted_at.is_(None))

        arr_name_filter = request.args.get("arr_name")
        sort_by = request.args.get("sort_by", "")
        sort_order = request.args.get("sort_order", "asc")

        # arr_name is derived from the joined Grab, not a Download column, so
        # it needs an explicit join + order. state is not stored at all (the
        # API returns an empty placeholder), so sorting by it is a no-op.
        need_grab_join = bool(arr_name_filter) or sort_by == "arr_name"
        if need_grab_join:
            query = query.outerjoin(Grab, Download.grab_id == Grab.id)
        if arr_name_filter:
            query = query.filter(Grab.arr_name == arr_name_filter)
        if sort_by == "state":
            sort_by = ""
        query = apply_sort(query, Download, sort_by, sort_order,
                          extra_columns={"arr_name": Grab.arr_name})

        limit = request.args.get("limit", default=100, type=int)
        offset = request.args.get("offset", default=0, type=int)
        total = query.count()
        items = query.offset(offset).limit(limit).all()

        # Batch-fetch the grabs for this page instead of one query per row.
        grab_ids = [d.grab_id for d in items if d.grab_id]
        grabs_by_id = {}
        if grab_ids:
            for g in db.query(Grab).filter(Grab.id.in_(grab_ids)).all():
                grabs_by_id[g.id] = g

        result = []
        for d in items:
            grab = grabs_by_id.get(d.grab_id)
            result.append({
                "hash": d.hash,
                "name": d.name or (grab.release_title if grab else None) or d.hash,
                "category": d.category,
                "client_id": d.client_id,
                "arr_name": grab.arr_name if grab else None,
                "added_to_client_at": d.added_to_client_at,
                "import_completed_at": d.import_completed_at,
                "deleted_at": d.deleted_at,
                "delete_reason": d.delete_reason,
                "dangerous_files": d.dangerous_files,
                "ignored": d.ignored,
                "stall_strikes": d.stall_strikes,
                "total_size": d.total_size or 0,
                "save_path": d.save_path or "",
                "state": "",
                "protected": False
            })
        return jsonify({"total": total, "items": result})
    finally:
        db.close()

@app.route("/api/v1/torrents/<hash>/import", methods=["POST"])
@require_apikey
def api_mark_torrent_imported(hash: str):
    """Manually mark a torrent as imported."""
    db = SessionLocal()
    try:
        download = db.query(Download).filter(Download.hash == hash).first()
        if not download:
            return jsonify({"error": "Torrent not found"}), 404
        if download.deleted_at is not None:
            return jsonify({"error": "Torrent already deleted"}), 400
        download.import_completed_at = time.time()
        db.commit()
        logger.info("{bold}API{reset} Marked torrent {cyan}%s{reset} as imported manually by %s", hash, request.remote_addr)
        return jsonify({"status": "ok"}), 200
    except (OSError, SQLAlchemyError) as e:
        logger.exception("Failed to mark torrent %s as imported: %s", hash, e)
        db.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        db.close()

from services.claim_grab import (
    _arr_queue_cache,
    _arr_queue_cache_ttl,
    _arr_client_type,
    _hinted_arr_types,
    _titles_match,
    _get_cached_arr_queue,
    _arr_queue_fallback_candidates,
)

@app.route("/api/v1/torrents/<hash>/claim-grab", methods=["POST"])
@require_apikey
def api_claim_torrent_grab(hash: str):
    """Manually claim a matching grab for an ignored (unmatched) torrent.

    Only succeeds when the grab's current owner is already deleted or imported,
    so two active torrents never share one grab.
    """
    db = SessionLocal()
    try:
        download = db.query(Download).filter(Download.hash == hash).first()
        if not download:
            return jsonify({"error": "Torrent not found"}), 404
        if download.deleted_at is not None:
            return jsonify({"error": "Torrent already deleted"}), 400
        if not download.ignored:
            return jsonify({"error": "Torrent is already managed"}), 400

        from utils.titles import normalize_release_title

        norm_name = normalize_release_title(download.name or "")
        all_grabs = db.query(Grab).all()

        def _grab_descriptor(g):
            return {
                "kind": "grab",
                "grab": g,
                "id": g.id,
                "release_title": g.release_title,
                "arr_name": g.arr_name,
                "grabbed_at": g.grabbed_at,
            }

        # Prefer exact normalised title matches.
        exact_candidates = [
            _grab_descriptor(g) for g in all_grabs
            if normalize_release_title(g.release_title or "") == norm_name
        ]

        # Fall back to a broader, reviewable candidate list when there is no
        # exact match, so the user can still confirm a grab manually.
        fuzzy_candidates = []
        if not exact_candidates:
            match_window = time.time() - 7 * 86400
            for g in all_grabs:
                gn = normalize_release_title(g.release_title or "")
                if not gn or g.grabbed_at < match_window:
                    continue
                if _titles_match(gn, norm_name):
                    fuzzy_candidates.append(_grab_descriptor(g))
            # Most recent first, cap the list for reviewability.
            fuzzy_candidates.sort(key=lambda c: c["grabbed_at"] or 0, reverse=True)
            fuzzy_candidates = fuzzy_candidates[:20]

        data = request.get_json(silent=True) or {}
        requested_grab_id = data.get("grab_id")
        category = data.get("category")

        is_fuzzy = not exact_candidates
        candidate_grabs = exact_candidates if exact_candidates else fuzzy_candidates

        # Fall back to *Arr queues when no local grab matches.
        if not candidate_grabs:
            fallback = _arr_queue_fallback_candidates(db, download, norm_name, category)
            if fallback:
                candidate_grabs = fallback
                is_fuzzy = True

        def _eligible(candidate):
            if candidate["kind"] == "queue":
                return True
            g = candidate["grab"]
            owner = db.query(Download).filter(Download.grab_id == g.id).first()
            if owner is None or owner.hash == download.hash:
                return True
            return owner.deleted_at is not None or owner.import_completed_at is not None

        if requested_grab_id is not None:
            chosen = next(
                (c for c in candidate_grabs if str(c["id"]) == str(requested_grab_id)),
                None,
            )
            if chosen is None:
                return jsonify({"error": "Grab not found among matches"}), 400
        else:
            if not candidate_grabs:
                return jsonify({"error": "No matching grab found"}), 404

            eligible_candidates = [c for c in candidate_grabs if _eligible(c)]

            if not eligible_candidates:
                return jsonify({"error": "All matching grabs are still in use"}), 409

            # Fuzzy matches are never auto-attached; the user must confirm one.
            if is_fuzzy or len(eligible_candidates) > 1:
                return jsonify({
                    "error": "Multiple matching grabs; choose one",
                    "candidates": [
                        {
                            "id": c["id"],
                            "release_title": c["release_title"],
                            "arr_name": c["arr_name"],
                            "grabbed_at": c["grabbed_at"],
                        }
                        for c in eligible_candidates
                    ],
                }), 409
            chosen = eligible_candidates[0]

        # Create the grab now if it came from an *Arr queue.
        if chosen["kind"] == "queue":
            grab = Grab(
                release_title=chosen["release_title"],
                arr_name=chosen["arr_name"],
                grabbed_at=time.time(),
                arr_id=chosen["arr_id"],
            )
            db.add(grab)
            db.flush()
        else:
            grab = chosen["grab"]

        old_owner = db.query(Download).filter(Download.grab_id == grab.id).first()
        if old_owner is not None and old_owner.hash != download.hash:
            if old_owner.deleted_at is None and old_owner.import_completed_at is None:
                return jsonify({"error": "Grab is still in use by an active download"}), 409

        if old_owner is not None and old_owner.hash != download.hash:
            old_owner.grab_id = None
            old_owner.replaced_by_hash = download.hash
            db.flush()
        download.grab_id = grab.id
        download.ignored = False
        download.replaces_hash = old_owner.hash if old_owner else None
        download.upgraded_at = time.time()
        db.commit()
        logger.info("{bold}API{reset} Claimed grab {cyan}%d{reset} for ignored torrent {cyan}%s{reset}", grab.id, hash)
        return jsonify({"status": "ok", "grab_id": grab.id}), 200
    except RUNTIME_ERRORS + (SQLAlchemyError,) as e:
        db.rollback()
        logger.exception("Failed to claim grab for %s: %s", hash, e)
        return jsonify({"error": str(e)}), 500
    finally:
        db.close()

@app.route("/api/v1/torrents/<hash>", methods=["DELETE"])
@require_apikey
def api_delete_torrent(hash: str):
    """Delete a tracked torrent from the download client and mark as deleted."""
    db = SessionLocal()
    try:
        download = db.query(Download).filter(Download.hash == hash).first()
        if not download:
            return jsonify({"error": "Torrent not found"}), 404
        if download.deleted_at is not None:
            return jsonify({"error": "Torrent already deleted"}), 400

        client_name = download.client_id
        client = app.config["CLIENT_INSTANCES_BY_NAME"].get(client_name)
        if not client:
            # Fallback to first client
            client = app.config["CLIENT_INSTANCES"][0] if app.config["CLIENT_INSTANCES"] else None
        if not client:
            return jsonify({"error": "Download client not found"}), 500

        client.delete_torrent(hash, delete_files=True)
        download.deleted_at = time.time()
        download.delete_reason = "manual"
        db.commit()

        logger.info("{bold}API{reset} Deleted torrent {cyan}%s{reset} manually by %s", hash, request.remote_addr)
        return jsonify({"status": "ok"}), 200
    except RUNTIME_ERRORS + (SQLAlchemyError,) as e:
        logger.exception("Failed to delete torrent %s: %s", hash, e)
        db.rollback()
        return jsonify({"error": str(e)}), 500
    finally:
        db.close()

@app.route("/api/v1/torrents/batch", methods=["POST"])
@require_apikey
def api_batch_delete_torrents():
    """Delete multiple torrents at once."""
    data = request.get_json()
    hashes = data.get("hashes", [])
    if not hashes or not isinstance(hashes, list):
        return jsonify({"error": "Missing or invalid 'hashes' list"}), 400

    db = SessionLocal()
    deleted = 0
    failed = []
    for h in hashes:
        try:
            download = db.query(Download).filter(Download.hash == h).first()
            if not download or download.deleted_at is not None:
                failed.append({"hash": h, "error": "Not found or already deleted"})
                continue
            client_name = download.client_id
            client = app.config["CLIENT_INSTANCES_BY_NAME"].get(client_name)
            if not client:
                client = app.config["CLIENT_INSTANCES"][0] if app.config["CLIENT_INSTANCES"] else None
            if not client:
                failed.append({"hash": h, "error": "Download client not available"})
                continue
            client.delete_torrent(h, delete_files=True)
            download.deleted_at = time.time()
            download.delete_reason = "manual_batch"
            deleted += 1
        except RUNTIME_ERRORS + (SQLAlchemyError,) as e:
            logger.exception("Batch delete failed for %s", h)
            failed.append({"hash": h, "error": str(e)})

    try:
        db.commit()
    except (OSError, SQLAlchemyError) as e:
        db.rollback()
        return jsonify({"error": f"Database commit failed: {str(e)}"}), 500
    finally:
        db.close()

    return jsonify({"status": "ok", "deleted_count": deleted, "failed_count": len(failed), "failed": failed})


@app.route("/api/v1/torrents/batch-import", methods=["POST"])
@require_apikey
def api_batch_import_torrents():
    """Mark multiple torrents as imported at once."""
    data = request.get_json()
    hashes = data.get("hashes", [])
    if not hashes or not isinstance(hashes, list):
        return jsonify({"error": "Missing or invalid 'hashes' list"}), 400

    db = SessionLocal()
    imported = 0
    failed = []
    for h in hashes:
        try:
            download = db.query(Download).filter(Download.hash == h).first()
            if not download or download.deleted_at is not None:
                failed.append({"hash": h, "error": "Not found or already deleted"})
                continue
            download.import_completed_at = time.time()
            imported += 1
        except (OSError, SQLAlchemyError) as e:
            logger.exception("Batch import failed for %s", h)
            failed.append({"hash": h, "error": str(e)})

    try:
        db.commit()
    except (OSError, SQLAlchemyError) as e:
        db.rollback()
        return jsonify({"error": f"Database commit failed: {str(e)}"}), 500
    finally:
        db.close()

    return jsonify({"status": "ok", "imported_count": imported, "failed_count": len(failed), "failed": failed})


@app.route("/api/v1/torrents/batch-blacklist", methods=["POST"])
@require_apikey
def api_batch_blacklist_torrents():
    """Add blacklist entries for multiple torrents at once."""
    from utils.titles import is_blacklisted_match
    data = request.get_json()
    hashes = data.get("hashes", [])
    if not hashes or not isinstance(hashes, list):
        return jsonify({"error": "Missing or invalid 'hashes' list"}), 400

    db = SessionLocal()
    added = 0
    skipped = 0
    failed = []
    try:
        for h in hashes:
            try:
                download = db.query(Download).filter(Download.hash == h).first()
                if not download:
                    failed.append({"hash": h, "error": "Torrent not found"})
                    continue
                title = download.name or h
                existing = next(
                    (entry for entry in db.query(Blacklist).all() if is_blacklisted_match(title, entry.release_title)),
                    None,
                )
                if existing:
                    skipped += 1
                    continue
                entry = Blacklist(
                    release_title=title,
                    reason="manual",
                    source="user",
                    blocked_at=time.time(),
                )
                db.add(entry)
                added += 1
            except (OSError, SQLAlchemyError) as e:
                logger.exception("Batch blacklist failed for %s", h)
                failed.append({"hash": h, "error": str(e)})
        db.commit()
    except (OSError, SQLAlchemyError) as e:
        db.rollback()
        return jsonify({"error": f"Database commit failed: {str(e)}"}), 500
    finally:
        db.close()

    return jsonify({"status": "ok", "added_count": added, "skipped_count": skipped, "failed_count": len(failed), "failed": failed})
@app.route("/api/v1/history", methods=["GET"])
@require_apikey
def api_history():
    """Return combined history of grabs, imports, deletions, upgrades, etc."""
    db = SessionLocal()
    try:
        event_type = request.args.get("eventType")
        limit = request.args.get("limit", 100, type=int)
        offset = request.args.get("offset", 0, type=int)
        sort_by = request.args.get("sort_by", "timestamp")
        sort_order = request.args.get("sort_order", "desc")

        allowed_sort = {'timestamp', 'title', 'arr_name', 'indexer', 'quality', 'size', 'type'}
        if sort_by not in allowed_sort:
            sort_by = 'timestamp'
        if sort_order not in ('asc', 'desc'):
            sort_order = 'desc'

        union_sql = """
            SELECT g.grabbed_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'grab' AS type,
                   NULL AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   NULL AS hash
              FROM grabs g
             WHERE g.release_title IS NOT NULL
             UNION ALL
            SELECT d.import_completed_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'import' AS type,
                   NULL AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   d.hash
              FROM downloads d
              LEFT JOIN grabs g ON d.grab_id = g.id
             WHERE d.import_completed_at IS NOT NULL
             UNION ALL
            SELECT d.deleted_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'deletion' AS type,
                   d.delete_reason AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   d.hash
              FROM downloads d
              LEFT JOIN grabs g ON d.grab_id = g.id
             WHERE d.deleted_at IS NOT NULL
             UNION ALL
            SELECT d.upgraded_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'upgrade' AS type,
                   NULL AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   d.hash
              FROM downloads d
              LEFT JOIN grabs g ON d.grab_id = g.id
             WHERE d.upgraded_at IS NOT NULL
             UNION ALL
            SELECT d.deleted_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'stall' AS type,
                   d.delete_reason AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   d.hash
              FROM downloads d
              LEFT JOIN grabs g ON d.grab_id = g.id
             WHERE d.delete_reason = 'stalled_strikes'
             UNION ALL
            SELECT b.blocked_at AS timestamp,
                   b.release_title AS title,
                   b.arr_name,
                   b.indexer,
                   b.reason AS reason,
                   NULL AS size,
                   'blacklist' AS type,
                   b.reason AS reason,
                   NULL AS media_id,
                   NULL AS media_type,
                   b.grab_id,
                   NULL AS hash
              FROM blacklist b
             WHERE b.release_title IS NOT NULL
             UNION ALL
            SELECT d.deleted_at AS timestamp,
                   g.release_title AS title,
                   g.arr_name,
                   g.indexer,
                   g.quality,
                   g.size,
                   'malicious' AS type,
                   d.delete_reason AS reason,
                   g.media_id,
                   g.media_type,
                   g.id AS grab_id,
                   d.hash
              FROM downloads d
              LEFT JOIN grabs g ON d.grab_id = g.id
             WHERE d.delete_reason = 'malicious'
        """
        filter_clause = ""
        if event_type:
            filter_clause = " WHERE type = :event_type"
        sort_clause = f" ORDER BY {sort_by} {sort_order}"
        count_sql = f"SELECT COUNT(*) FROM ({union_sql}) AS all_events{filter_clause}"
        count_params = {"event_type": event_type} if filter_clause else {}
        total = db.execute(text(count_sql), count_params).scalar()
        data_sql = f"SELECT * FROM ({union_sql}) AS all_events{filter_clause}{sort_clause} LIMIT :limit OFFSET :offset"
        data_params: dict = {"limit": limit, "offset": offset}
        if filter_clause:
            data_params["event_type"] = event_type
        rows = db.execute(text(data_sql), data_params).fetchall()
        result = [{
            "timestamp": row.timestamp,
            "title": row.title or 'Unknown',
            "arr_name": row.arr_name or '',
            "indexer": row.indexer or '',
            "quality": row.quality or '',
            "size": row.size or 0,
            "type": row.type,
            "reason": row.reason or '',
            "media_id": row.media_id or '',
            "media_type": row.media_type or '',
            "grab_id": row.grab_id or None,
            "hash": row.hash or '',
        } for row in rows]
        return jsonify({"total": total, "items": result})
    finally:
        db.close()

@app.route("/api/v1/grabs", methods=["GET"])
@require_apikey
def api_grabs():
    """Return list of grab events (deprecated, but kept for compatibility)."""
    db = SessionLocal()
    try:
        query = db.query(Grab)
        arr_name = request.args.get("arr_name")
        if arr_name:
            query = query.filter(Grab.arr_name == arr_name)
        sort_by = request.args.get("sort_by", "")
        sort_order = request.args.get("sort_order", "asc")
        query = apply_sort(query, Grab, sort_by, sort_order)
        limit = request.args.get("limit", default=100, type=int)
        offset = request.args.get("offset", default=0, type=int)
        total = query.count()
        items = query.offset(offset).limit(limit).all()
        from utils.titles import is_blacklisted_match
        blacklist_entries = db.query(Blacklist.release_title).all()
        matched_grab_ids = set(d.grab_id for d in db.query(Download.grab_id).filter(Download.grab_id.isnot(None)).all())
        result = []
        for g in items:
            status = "pending"
            if any(is_blacklisted_match(g.release_title, b.release_title) for b in blacklist_entries):
                status = "blacklisted"
            elif g.id in matched_grab_ids:
                status = "matched"
            result.append({
                "id": g.id,
                "release_title": g.release_title,
                "arr_name": g.arr_name,
                "grabbed_at": g.grabbed_at,
                "media_id": g.media_id,
                "media_type": g.media_type,
                "indexer": g.indexer,
                "quality": g.quality,
                "size": g.size,
                "status": status,
            })
        return jsonify({"total": total, "items": result})
    finally:
        db.close()

@app.route("/api/v1/downloads", methods=["GET"])
@require_apikey
def api_downloads():
    """Return list of download records (deprecated)."""
    db = SessionLocal()
    try:
        query = db.query(Download).filter(Download.import_completed_at.isnot(None))
        sort_by = request.args.get("sort_by", "")
        sort_order = request.args.get("sort_order", "asc")
        query = apply_sort(query, Download, sort_by, sort_order)
        limit = request.args.get("limit", default=100, type=int)
        offset = request.args.get("offset", default=0, type=int)
        total = query.count()
        items = query.offset(offset).limit(limit).all()
        result = []
        for d in items:
            grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
            result.append({
                "hash": d.hash,
                "release_title": grab.release_title if grab else None,
                "category": d.category,
                "import_completed_at": d.import_completed_at,
                "deleted_at": d.deleted_at,
                "delete_reason": d.delete_reason,
            })
        return jsonify({"total": total, "items": result})
    finally:
        db.close()

@app.route("/api/v1/blacklist", methods=["GET"])
@require_apikey
def api_blacklist():
    """Return list of blacklist entries."""
    db = SessionLocal()
    try:
        query = db.query(Blacklist)
        sort_by = request.args.get("sort_by", "blocked_at")
        sort_order = request.args.get("sort_order", "desc")
        query = apply_sort(query, Blacklist, sort_by, sort_order)
        limit = request.args.get("limit", default=100, type=int)
        offset = request.args.get("offset", default=0, type=int)
        total = query.count()
        items = query.offset(offset).limit(limit).all()
        result = [{
            "id": b.id,
            "release_title": b.release_title,
            "arr_name": b.arr_name,
            "reason": b.reason,
            "source": b.source,
            "blocked_at": b.blocked_at,
            "expires_at": b.expires_at,
            "grab_id": b.grab_id,
        } for b in items]
        return jsonify({"total": total, "items": result})
    finally:
        db.close()

@app.route("/api/v1/activity", methods=["GET"])
@require_apikey
def api_activity():
    """Return a combined feed of recent activity for the dashboard."""
    db = SessionLocal()
    try:
        limit = request.args.get("limit", default=10, type=int)
        event_type = request.args.get("eventType")
        events = []
        # Grabs
        if not event_type or event_type == "grab":
            grabs = db.query(Grab).order_by(Grab.grabbed_at.desc()).limit(limit).all()
            for g in grabs:
                events.append({"type": "grab", "timestamp": g.grabbed_at, "title": g.release_title, "arr": g.arr_name, "reason": None})
        # Imports
        if not event_type or event_type == "import":
            downloads = db.query(Download).filter(Download.import_completed_at.isnot(None)).order_by(Download.import_completed_at.desc()).limit(limit).all()
            for d in downloads:
                grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
                events.append({"type": "import", "timestamp": d.import_completed_at, "title": grab.release_title if grab else d.hash, "arr": grab.arr_name if grab else "unknown", "reason": None})
        # Deletions
        if not event_type or event_type == "deletion":
            deletions = db.query(Download).filter(Download.deleted_at.isnot(None)).order_by(Download.deleted_at.desc()).limit(limit).all()
            for d in deletions:
                grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
                events.append({"type": "deletion", "timestamp": d.deleted_at, "title": grab.release_title if grab else d.hash, "arr": grab.arr_name if grab else "unknown", "reason": d.delete_reason})
        # Upgrades
        if not event_type or event_type == "upgrade":
            upgrades = db.query(Download).filter(Download.upgraded_at.isnot(None)).order_by(Download.upgraded_at.desc()).limit(limit).all()
            for d in upgrades:
                grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
                events.append({"type": "upgrade", "timestamp": d.upgraded_at, "title": grab.release_title if grab else d.hash, "arr": grab.arr_name if grab else "unknown", "reason": None})
        # Stall strikes
        if not event_type or event_type == "stall":
            stall_deletions = db.query(Download).filter(Download.delete_reason == "stalled_strikes").order_by(Download.deleted_at.desc()).limit(limit).all()
            for d in stall_deletions:
                grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
                events.append({"type": "stall", "timestamp": d.deleted_at, "title": grab.release_title if grab else d.hash, "arr": grab.arr_name if grab else "unknown", "reason": d.delete_reason})
        # Blacklist additions
        if not event_type or event_type == "blacklist":
            blacklists = db.query(Blacklist).order_by(Blacklist.blocked_at.desc()).limit(limit).all()
            for b in blacklists:
                events.append({"type": "blacklist", "timestamp": b.blocked_at, "title": b.release_title, "arr": b.arr_name or "", "reason": b.reason})
        # Malicious file detections
        if not event_type or event_type == "malicious":
            malicious = db.query(Download).filter(Download.delete_reason == "malicious").order_by(Download.deleted_at.desc()).limit(limit).all()
            for d in malicious:
                grab = db.query(Grab).filter(Grab.id == d.grab_id).first()
                events.append({"type": "malicious", "timestamp": d.deleted_at, "title": grab.release_title if grab else d.hash, "arr": grab.arr_name if grab else "unknown", "reason": d.delete_reason})
        events.sort(key=lambda x: x["timestamp"], reverse=True)
        events = events[:limit]
        return jsonify(events)
    finally:
        db.close()

# -----------------------------------------------------------------------------
# Action endpoints
# -----------------------------------------------------------------------------
@app.route("/api/v1/blacklist", methods=["POST"])
@require_apikey
def api_blacklist_add():
    """Add a release to the blacklist."""
    data = request.get_json()
    release_title = data.get("release_title")
    if not release_title:
        return jsonify({"error": "Missing release_title"}), 400
    db = SessionLocal()
    try:
        from utils.titles import is_blacklisted_match
        candidates = db.query(Blacklist).all()
        existing = next((entry for entry in candidates if is_blacklisted_match(release_title, entry.release_title)), None)
        if existing:
            return jsonify({"error": "Already blacklisted"}), 409
        bl = Blacklist(
            release_title=release_title,
            arr_name=data.get("arr_name"),
            reason=data.get("reason", "manual"),
            source="user",
            blocked_at=time.time(),
            expires_at=data.get("expires_at")
        )
        db.add(bl)
        db.commit()
        logger.info("{bold}API{reset} Added blacklist entry for %s", release_title)
        return jsonify({"status": "ok", "id": bl.id}), 201
    finally:
        db.close()

@app.route("/api/v1/blacklist", methods=["DELETE"])
@require_apikey
def api_blacklist_delete():
    """Remove a release from the blacklist."""
    data = request.get_json()
    entry_id = data.get("id")
    if not entry_id:
        return jsonify({"error": "Missing id"}), 400
    db = SessionLocal()
    try:
        entry = db.query(Blacklist).filter(Blacklist.id == entry_id).first()
        if not entry:
            return jsonify({"error": "Not found"}), 404
        db.delete(entry)
        db.commit()
        logger.info("{bold}API{reset} Blacklist entry %d deleted", entry_id)
        return jsonify({"status": "ok"}), 200
    finally:
        db.close()


@app.route("/api/v1/blacklist/batch", methods=["DELETE"])
@require_apikey
def api_batch_delete_blacklist():
    """Remove multiple blacklist entries at once."""
    data = request.get_json()
    ids = data.get("ids", [])
    if not ids or not isinstance(ids, list):
        return jsonify({"error": "Missing or invalid 'ids' list"}), 400

    db = SessionLocal()
    deleted = 0
    failed = []
    for entry_id in ids:
        try:
            entry = db.query(Blacklist).filter(Blacklist.id == entry_id).first()
            if not entry:
                failed.append({"id": entry_id, "error": "Not found"})
                continue
            db.delete(entry)
            deleted += 1
        except (OSError, SQLAlchemyError) as e:
            logger.exception("Batch blacklist delete failed for %s", entry_id)
            failed.append({"id": entry_id, "error": str(e)})

    try:
        db.commit()
    except (OSError, SQLAlchemyError) as e:
        db.rollback()
        return jsonify({"error": f"Database commit failed: {str(e)}"}), 500
    finally:
        db.close()

    return jsonify({"status": "ok", "deleted_count": deleted, "failed_count": len(failed), "failed": failed})

@app.route("/api/v1/restart_watchdog", methods=["POST"])
@require_apikey
def api_restart_watchdog():
    """Restart a specific watchdog instance."""
    data = request.get_json() or {}
    client_name = data.get("client_name")
    logger.info("{bold}API{reset} Restart requested for client: {cyan}%s{reset}", client_name)
    target_watchdog = None
    for w in watchdogs:
        if client_name and w.name == client_name:
            target_watchdog = w
            break
        elif not client_name and watchdogs:
            target_watchdog = watchdogs[0]
            break
    if not target_watchdog:
        logger.warning("{bold}API{reset} No watchdog found for client: {cyan}%s{reset}", client_name)
        return jsonify({"error": f"Watchdog not found for client '{client_name}'"}), 404
    logger.info("{bold}API{reset} Stopping watchdog {cyan}%s{reset}...", target_watchdog.name)
    target_watchdog.stop()
    logger.info("{bold}API{reset} Starting watchdog {cyan}%s{reset}...", target_watchdog.name)
    target_watchdog.start()
    logger.info("{bold}API{reset} Watchdog {cyan}%s{reset} restarted successfully", target_watchdog.name)
    return jsonify({"status": "ok", "message": f"Watchdog '{target_watchdog.name}' restarted"}), 200

@app.route("/api/v1/force_watchdog_scan", methods=["POST"])
@require_apikey
def api_force_watchdog_scan():
    """Force an immediate scan of a watchdog."""
    data = request.get_json() or {}
    client_name = data.get("client_name")
    logger.info("{bold}API{reset} Force scan requested for client: {cyan}%s{reset}", client_name)
    target_watchdog = None
    for w in watchdogs:
        if client_name and w.name == client_name:
            target_watchdog = w
            break
        elif not client_name and watchdogs:
            target_watchdog = watchdogs[0]
            break
    if not target_watchdog:
        logger.warning("{bold}API{reset} No watchdog found for client: {cyan}%s{reset}", client_name)
        return jsonify({"error": f"Watchdog not found for client '{client_name}'"}), 404
    # Reset cached scan state so config changes (e.g. new dangerous extensions)
    # are re-evaluated during this scan.
    db = SessionLocal()
    try:
        if getattr(target_watchdog, "client_id", None):
            db.query(Download).filter(Download.client_id == target_watchdog.client_id).update({"dangerous_files": 0})
        else:
            db.query(Download).update({"dangerous_files": 0})
        db.commit()
    finally:
        db.close()

    def run_cycle():
        logger.info("{bold}Watchdog{reset} Manual scan thread started for {cyan}%s{reset}", target_watchdog.name)
        try:
            target_watchdog._cycle()
            logger.info("{bold}Watchdog{reset} Manual scan completed for {cyan}%s{reset}", target_watchdog.name)
        except RUNTIME_ERRORS + (SQLAlchemyError,):
            logger.exception("{bold}Watchdog{reset} Manual scan failed for {cyan}%s{reset}", target_watchdog.name)
    threading.Thread(target=run_cycle, daemon=True).start()
    return jsonify({"status": "ok", "message": f"Scan triggered for {target_watchdog.name}"}), 200

@app.route("/api/v1/watchdog_metrics", methods=["GET"])
@require_apikey
def api_watchdog_metrics():
    """Return per-watchdog cycle and prefetch metrics."""
    result = []
    for w in watchdogs:
        result.append({
            "name": w.name,
            "client_id": getattr(w, "client_id", None),
            "last_run": w.last_run,
            "last_cycle_seconds": getattr(w, "last_cycle_seconds", None),
            "last_prefetch_ms": getattr(w, "last_prefetch_ms", None),
            "deletions_this_cycle": getattr(w, "_deletions_this_cycle", 0),
            "max_deletions_this_cycle": getattr(w, "_max_deletions_this_cycle", 0),
        })
    return jsonify({"watchdogs": result}), 200

@app.route("/api/v1/dry_run_pending", methods=["GET"])
@require_apikey
def api_dry_run_pending():
    """Return torrents that would be deleted in dry-run mode."""
    result = []
    for w in watchdogs:
        result.append({
            "name": w.name,
            "client_id": getattr(w, "client_id", None),
            "pending": getattr(w, "_dry_run_pending", []),
        })
    return jsonify({"watchdogs": result}), 200

@app.route("/api/v1/stalled_imports", methods=["GET"])
@require_apikey
def api_stalled_imports():
    """Return torrents with stalled imports."""
    result = []
    for w in watchdogs:
        result.append({
            "name": w.name,
            "client_id": getattr(w, "client_id", None),
            "stalled": getattr(w, "_stalled_imports", []),
        })
    return jsonify({"watchdogs": result}), 200

@app.route("/api/v1/deletions", methods=["GET"])
@require_apikey
def api_deletions():
    """Return an audit log of deleted torrents and their reasons."""
    db = SessionLocal()
    try:
        limit = request.args.get("limit", default=100, type=int)
        offset = request.args.get("offset", default=0, type=int)
        query = db.query(Download).filter(Download.deleted_at.isnot(None))
        total = query.count()
        items = query.order_by(Download.deleted_at.desc()).offset(offset).limit(limit).all()
        grab_ids = [d.grab_id for d in items if d.grab_id]
        grabs_by_id = {}
        if grab_ids:
            for g in db.query(Grab).filter(Grab.id.in_(grab_ids)).all():
                grabs_by_id[g.id] = g
        result = []
        for d in items:
            grab = grabs_by_id.get(d.grab_id)
            result.append({
                "hash": d.hash,
                "name": d.name or (grab.release_title if grab else None) or d.hash,
                "delete_reason": d.delete_reason,
                "deleted_at": d.deleted_at,
                "arr_name": grab.arr_name if grab else None,
                "client_id": d.client_id,
            })
        return jsonify({"total": total, "items": result}), 200
    finally:
        db.close()

# -----------------------------------------------------------------------------
# Database backup & restore helpers
# -----------------------------------------------------------------------------
def validate_sqlite_file(file_path: str) -> bool:
    """Check if the file is a valid SQLite database by reading the header."""
    try:
        with open(file_path, 'rb') as f:
            header = f.read(16)
        return header[:13] == b'SQLite format 3\x00' or header[:13] == b'SQLite format 3\0'
    except (OSError,):
        return False

@app.route("/api/v1/db/backup", methods=["GET"])
@require_apikey
def api_db_backup():
    """Download the current database file."""
    db_path = os.getenv("ENDARR_DATA_DIR", "/data") + "/endarr.db"
    if not os.path.exists(db_path):
        logger.warning("{bold}DB Backup{reset} Database file not found at {cyan}%s{reset}", db_path)
        return jsonify({"error": "Database file not found"}), 404
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    filename = f"endarr_backup_{timestamp}.db"
    logger.info("{bold}DB Backup{reset} Downloaded by %s", request.remote_addr)
    return send_file(db_path, as_attachment=True, download_name=filename, mimetype="application/octet-stream")

@app.route("/api/v1/db/restore", methods=["POST"])
@require_apikey
def api_db_restore():
    """Replace the database with an uploaded backup file."""
    if 'file' not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({"error": "No file selected"}), 400
    db_path = os.getenv("ENDARR_DATA_DIR", "/data") + "/endarr.db"
    pre_backup_path = None
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            file.save(tmp.name)
            tmp_path = tmp.name
        if not validate_sqlite_file(tmp_path):
            os.unlink(tmp_path)
            logger.warning("{bold}DB Restore{reset} Invalid database file uploaded by %s", request.remote_addr)
            return jsonify({"error": "Invalid or corrupted database file"}), 400
        if os.path.exists(db_path):
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            pre_backup_path = f"{db_path}.{timestamp}.pre_restore.bak"
            shutil.copy2(db_path, pre_backup_path)
            logger.info("{bold}DB Restore{reset} Pre-restore backup saved to {cyan}%s{reset}", pre_backup_path)
        # Pause watchdogs
        logger.info("{bold}DB Restore{reset} Pausing %d watchdogs...", len(watchdogs))
        for w in watchdogs:
            w.stop()
        shutil.move(tmp_path, db_path)
        logger.info("{bold}DB Restore{reset} Database replaced with uploaded file")
        for w in watchdogs:
            w.start()
        logger.info("{bold}DB Restore{reset} Watchdogs restarted")
        return jsonify({"status": "ok", "message": "Database restored successfully."})
    except (OSError, RuntimeError, SQLAlchemyError) as e:
        logger.exception("{bold}DB Restore{reset} Failed: %s", e)
        if pre_backup_path and os.path.exists(pre_backup_path):
            try:
                shutil.move(pre_backup_path, db_path)
                logger.info("{bold}DB Restore{reset} Rolled back to pre-restore backup")
            except (OSError, RuntimeError, SQLAlchemyError) as rollback_err:
                logger.exception("{bold}DB Restore{reset} Rollback failed: %s", rollback_err)
        for w in watchdogs:
            try:
                w.start()
            except (OSError, RuntimeError):
                pass
        return jsonify({"error": str(e)}), 500
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

# -----------------------------------------------------------------------------
# Config backup & restore
# -----------------------------------------------------------------------------
@app.route("/api/v1/config/backup", methods=["GET"])
@require_apikey
def api_config_backup():
    """Download the current config file."""
    config_path = app.config.get("CONFIG_PATH", os.getenv("ENDARR_CONFIG_PATH", "/app/config.yaml"))
    if not os.path.exists(config_path):
        return jsonify({"error": "Config file not found"}), 404
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    filename = f"endarr_config_{timestamp}.yaml"
    return send_file(config_path, as_attachment=True, download_name=filename, mimetype="text/yaml")


def _apply_runtime_config(new_config: dict[str, Any]) -> None:
    """Swap in-memory config, Arr clients, download clients and watchdogs.

    Builds all new objects first, so a failure during construction leaves the
    running system untouched. Acquires ``_restore_lock`` for the whole swap so
    readers cannot observe a half-swapped state. On any failure after the old
    watchdogs have been stopped, the partially started new watchdogs are stopped
    and the previous in-memory state is restored.
    """
    # Build replacements first (no side effects on failure).
    new_arr_clients, new_arr_names = _load_arr_clients(new_config)
    new_client_instances, new_clients_by_name, new_watchdogs = _build_download_clients(
        new_config, new_arr_clients
    )

    with _restore_lock:
        # Snapshot previous state for rollback.
        old_config = app.config.get("ENDARR_CONFIG")
        old_arr_clients = app.config.get("ARR_CLIENTS")
        old_arr_names = app.config.get("ARR_CLIENT_NAMES")
        old_watchdogs = list(watchdogs)
        old_client_instances = list(client_instances)
        old_clients_by_name = dict(client_instances_by_name)
        old_health_clients = app.config.get("CLIENT_HEALTH", {})
        old_health_arr = app.config.get("ARR_HEALTH", {})

        acquired_locks = []
        try:
            # Wait for any in-flight scan to finish, then stop old watchdogs.
            scan_lock_timeout = SCAN_LOCK_TIMEOUT
            for w in old_watchdogs:
                lock = getattr(w, "_scan_lock", None)
                if isinstance(lock, type(threading.Lock())):
                    if lock.acquire(timeout=scan_lock_timeout):
                        acquired_locks.append(lock)
                    else:
                        logger.warning(
                            "{bold}Config{reset} Timed out waiting for watchdog {cyan}%s{reset} scan to finish; proceeding anyway",
                            getattr(w, "name", w),
                        )
            for w in old_watchdogs:
                w.stop()

            # Start replacements before swapping so a start failure rolls back.
            for w in new_watchdogs:
                w.start()

            app.config["ENDARR_CONFIG"] = new_config
            app.config["ARR_CLIENTS"] = new_arr_clients
            app.config["ARR_CLIENT_NAMES"] = new_arr_names
            watchdogs[:] = new_watchdogs
            client_instances[:] = new_client_instances
            client_instances_by_name.clear()
            client_instances_by_name.update(new_clients_by_name)
            app.config["CLIENT_INSTANCES"] = client_instances
            app.config["CLIENT_INSTANCES_BY_NAME"] = client_instances_by_name
            app.config["WATCHDOGS"] = watchdogs
            app.config["CLIENT_HEALTH"] = {}
            app.config["ARR_HEALTH"] = {}
        except Exception:
            # Clean up any (partially) started new watchdogs.
            for w in new_watchdogs:
                try:
                    w.stop()
                except Exception:
                    pass
            # Restart the previous watchdogs.
            for w in old_watchdogs:
                try:
                    w.start()
                except Exception:
                    pass
            # Restore previous in-memory state.
            app.config["ENDARR_CONFIG"] = old_config
            app.config["ARR_CLIENTS"] = old_arr_clients
            app.config["ARR_CLIENT_NAMES"] = old_arr_names
            watchdogs[:] = old_watchdogs
            client_instances[:] = old_client_instances
            client_instances_by_name.clear()
            client_instances_by_name.update(old_clients_by_name)
            app.config["CLIENT_INSTANCES"] = client_instances
            app.config["CLIENT_INSTANCES_BY_NAME"] = client_instances_by_name
            app.config["WATCHDOGS"] = watchdogs
            app.config["CLIENT_HEALTH"] = old_health_clients
            app.config["ARR_HEALTH"] = old_health_arr
            raise
        finally:
            for lock in acquired_locks:
                try:
                    lock.release()
                except RuntimeError:
                    pass


@app.route("/api/v1/config/restore", methods=["POST"])
@require_apikey
def api_config_restore():
    """Replace the config file with an uploaded backup after full validation."""
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    file = request.files["file"]
    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400
    config_path = app.config.get("CONFIG_PATH", os.getenv("ENDARR_CONFIG_PATH", "/app/config.yaml"))
    tmp_path = None
    pre_backup = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".yaml") as tmp:
            file.save(tmp.name)
            tmp_path = tmp.name

        # Parse and fully validate the uploaded YAML before touching the live file.
        import yaml
        from copy import deepcopy
        from config_loader import load_config
        from config_validator import validate_config

        with open(tmp_path) as f:
            uploaded = yaml.safe_load(f) or {}
        if not isinstance(uploaded, dict):
            raise ValueError("Config must be a YAML mapping")

        merged = load_config(tmp_path)
        issues = validate_config(deepcopy(uploaded), merged)
        if issues:
            raise ValueError("; ".join(i.message for i in issues))

        if os.path.exists(config_path):
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            pre_backup = f"{config_path}.{timestamp}.pre_restore.bak"
            shutil.copy2(config_path, pre_backup)

        # Atomic replace so a partial write cannot leave a broken config.
        os.replace(tmp_path, config_path)
        tmp_path = None

        # Reload the in-memory config, Arr clients, download clients and
        # watchdogs so restored settings apply now.
        new_config = load_config(config_path)
        with _restore_lock:
            _apply_runtime_config(new_config)
        return jsonify({"status": "ok", "message": "Config restored successfully."})
    except (OSError, RuntimeError, yaml.YAMLError, ValueError) as e:
        logger.exception("Config restore failed: %s", e)
        if pre_backup and os.path.exists(pre_backup):
            try:
                shutil.copy2(pre_backup, config_path)
                # Best-effort rollback of in-memory state to the previous file.
                try:
                    with _restore_lock:
                        _apply_runtime_config(load_config(config_path))
                except Exception:
                    logger.exception("Failed to roll back in-memory config after restore failure")
            except (OSError, RuntimeError):
                pass
        return jsonify({"error": str(e)}), 400
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)


# -----------------------------------------------------------------------------
# Webhook endpoint (external)
# -----------------------------------------------------------------------------
@app.route("/arr", methods=["POST"])
def arr_webhook():
    """Receive webhooks from *Arr applications."""
    return handle_arr_webhook()

# Record start time for uptime calculation
start_time = time.time()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7070, debug=False)
