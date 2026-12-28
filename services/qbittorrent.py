"""qBittorrent client implementation."""

import logging
from typing import Any, Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class QBittorrentClient(DownloadClient):
    """qBittorrent API client."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        timeout: int = 10,
    ) -> None:
        """Initialise the qBittorrent client.

        Args:
            host: Hostname or IP address.
            port: Port number (usually 8080).
            username: Username for authentication.
            password: Password for authentication.
            timeout: Request timeout in seconds.
        """
        self.host = host
        self.port = port
        self.base_url = f"http://{host}:{port}"
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session = self._create_session()
        self._logged_in = False

    def _create_session(self) -> requests.Session:
        """Create a requests session with retry strategy."""
        session = requests.Session()
        retries = Retry(total=2, backoff_factor=0.5, status_forcelist=[500, 502, 503, 504])
        session.mount('http://', HTTPAdapter(max_retries=retries))
        return session

    def _ensure_login(self) -> None:
        """Authenticate with qBittorrent API."""
        if self._logged_in:
            return
        try:
            resp = self.session.post(
                f"{self.base_url}/api/v2/auth/login",
                data={"username": self.username, "password": self.password},
                headers={"Referer": self.base_url},
                timeout=self.timeout,
            )
            # For qBittorrent API v2: successful login returns 204 No Content
            if resp.status_code == 204:
                self._logged_in = True
                logger.debug("{bold}QBittorrent{reset} Login successful")
                return
            # For older API versions: check for "Ok." in response body
            resp.raise_for_status()
            if resp.text.strip() == "Ok.":
                self._logged_in = True
                logger.debug("{bold}QBittorrent{reset} Login successful")
            else:
                raise Exception("Login failed")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} {red}[ERROR]{reset} Login error: %s", e)
            raise

    # Map qBittorrent state strings to canonical Endarr states.
    # See: https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-(qBittorrent-4.1)
    STATE_MAP = {
        "error": "error",
        "missingFiles": "error",
        "uploading": "seeding",
        "pausedUP": "stopped",
        "queuedUP": "queued",
        "stalledUP": "seeding",
        "checkingUP": "checking",
        "forcedUP": "seeding",
        "allocating": "downloading",
        "downloading": "downloading",
        "metaDL": "downloading",
        "pausedDL": "stopped",
        "queuedDL": "queued",
        "stalledDL": "stalled_download",
        "checkingDL": "checking",
        "forcedDL": "downloading",
        "checkingResumeData": "checking",
        "moving": "downloading",
        "unknown": "unknown",
    }

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from qBittorrent.

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        self._ensure_login()
        try:
            resp = self.session.get(f"{self.base_url}/api/v2/torrents/info", timeout=self.timeout)
            resp.raise_for_status()
            torrents = resp.json()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} Failed to fetch torrents: %s", e)
            raise
        result = []
        for t in torrents:
            result.append({
                "hash": t.get("hash", ""),
                "name": t.get("name", ""),
                "category": t.get("category", "") or "",
                "save_path": t.get("save_path", ""),
                "total_size": t.get("size", 0),
                "added_on": t.get("added_on", 0),
                "progress": t.get("progress", 0.0),
                "state": self.STATE_MAP.get(t.get("state", "unknown"), "unknown"),
                "ratio": t.get("ratio", 0.0),
                "seeding_time": t.get("seeding_time", 0),
                "total_uploaded": t.get("uploaded", 0),
                "last_activity": t.get("last_activity", 0),
                # qBittorrent's upload rate is 'upspeed' (no underscore) in
                # /torrents/info; 'up_speed' only exists in /torrents/properties.
                "upspeed": t.get("upspeed", 0),
                "dlspeed": t.get("dlspeed", 0),
                "num_seeds": t.get("num_seeds", 0),
                # Connected leechers. This response has no 'num_peers' key:
                # num_complete/num_incomplete are swarm totals, not connections.
                "num_peers": t.get("num_leechs", 0),
                "tags": [s.strip() for s in (t.get("tags", "") or "").split(",") if s.strip()],
                "error_message": t.get("msg", "") or t.get("tracker_error", "") or "",
            })
        return result

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a specific torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries (name, size, progress).
        """
        self._ensure_login()
        try:
            resp = self.session.get(
                f"{self.base_url}/api/v2/torrents/files",
                params={"hash": torrent_hash},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} Failed to fetch files for {cyan}%s{reset}: %s", torrent_hash, e)
            raise

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent to delete.
            delete_files: If True, also delete downloaded data.
        """
        self._ensure_login()
        try:
            resp = self.session.post(
                f"{self.base_url}/api/v2/torrents/delete",
                data={"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            logger.info("{bold}QBittorrent{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)", torrent_hash, delete_files)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} Failed to delete {cyan}%s{reset}: %s", torrent_hash, e)
            raise

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set category for a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            category: Category name.
        """
        self._ensure_login()
        try:
            resp = self.session.post(
                f"{self.base_url}/api/v2/torrents/setCategory",
                data={"hashes": torrent_hash, "category": category},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            logger.info("{bold}QBittorrent{reset} Set category of {cyan}%s{reset} to {cyan}%s{reset}", torrent_hash, category)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} Failed to set category for {cyan}%s{reset}: %s", torrent_hash, e)
            raise

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of trackers, each with a 'url' key.
        """
        self._ensure_login()
        try:
            resp = self.session.get(
                f"{self.base_url}/api/v2/torrents/trackers",
                params={"hash": torrent_hash},
                timeout=self.timeout,
            )
            resp.raise_for_status()
            trackers = resp.json()
            # qBittorrent prepends pseudo-rows for DHT, PeX and LSD (tier -1,
            # urls like "** [DHT] **") before the real trackers; they carry no
            # announce URL and would poison the watchdog's tracker-domain
            # extraction (verified against torrentscontroller.cpp).
            return [
                t for t in trackers
                if not str(t.get("url", "")).startswith("**") and t.get("tier", 0) >= 0
            ]
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as e:
            logger.error("{bold}QBittorrent{reset} Failed to fetch trackers for {cyan}%s{reset}: %s", torrent_hash, e)
            raise
