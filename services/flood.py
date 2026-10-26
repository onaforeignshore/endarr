"""Flood client implementation (REST API)."""

import logging
import time
from typing import Any, Dict, List, Optional

import requests

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class FloodClient(DownloadClient):
    """Flood API client."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 3000,
        username: str = "",
        password: str = "",
        use_ssl: bool = False,
        timeout: int = 10,
    ) -> None:
        """Initialise the Flood client.

        Args:
            host: Hostname or IP address.
            port: Port number (default 3000).
            username: Username for authentication.
            password: Password for authentication.
            use_ssl: Use HTTPS if True.
            timeout: Request timeout in seconds.
        """
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.use_ssl = use_ssl
        self.timeout = timeout
        self._session = requests.Session()
        self._base_url = f"{'https' if use_ssl else 'http'}://{host}:{port}/api"
        self._authenticated = False

    def _authenticate(self) -> None:
        """Authenticate with Flood API."""
        if self._authenticated:
            return
        resp = self._session.post(
            f"{self._base_url}/auth/authenticate",
            json={"username": self.username, "password": self.password},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        self._authenticated = True

    def _request(self, method: str, endpoint: str, **kwargs) -> Any:
        """Make an authenticated API request.

        Args:
            method: HTTP method (GET, POST, DELETE, etc.).
            endpoint: API endpoint (without leading slash).
            **kwargs: Additional arguments for requests.

        Returns:
            JSON response data.
        """
        self._authenticate()
        url = f"{self._base_url}/{endpoint}"
        resp = self._session.request(method, url, timeout=self.timeout, **kwargs)
        resp.raise_for_status()
        return resp.json()

    # Flood status strings -> canonical Endarr states. Flood's status field is
    # an array that can also carry the modifiers "active"/"inactive"; those are
    # not states Endarr tracks, so get_torrents takes the first entry this map
    # knows instead of blindly the first element.
    STATE_MAP = {
        "downloading": "downloading",
        "seeding": "seeding",
        "complete": "seeding",
        "stopped": "stopped",
        "pause": "stopped",
        "checking": "checking",
        "error": "error",
        "metadata": "downloading",
        "allocating": "downloading",
    }

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from Flood.

        Flood answers ``GET /api/torrents`` with a list summary
        ``{id, torrents: {<hash>: TorrentProperties}}`` and camelCase
        property names (flood: shared/types/Torrent.ts).

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        data = self._request("GET", "torrents")
        torrents = data.get("torrents") if isinstance(data, dict) else None
        if not isinstance(torrents, dict):
            logger.error(
                "Flood: unexpected torrent list payload (%s), expected "
                "{id, torrents}; check the server version",
                type(data).__name__,
            )
            return []

        now = time.time()
        result = []
        for hash_key, t in torrents.items():
            statuses = [str(s).strip().lower() for s in (t.get("status") or [])]
            state = next(
                (self.STATE_MAP[s] for s in statuses if s in self.STATE_MAP),
                "unknown",
            )
            if (
                state == "downloading"
                and t.get("downRate", 0) == 0
                and t.get("percentComplete", 0) < 100
            ):
                state = "stalled_download"

            tags = list(t.get("tags") or [])
            # dateActive is "last time the torrent was active": -1 while it is
            # active now, 0 when the backend has no data. Endarr computes idle
            # as now - last_activity only when the value is > 0, so 0 leaves
            # idle tracking off for that torrent rather than firing it.
            date_active = t.get("dateActive", 0)
            if date_active == -1:
                date_active = now

            result.append({
                "hash": t.get("hash", hash_key),
                "name": t.get("name", ""),
                "category": tags[0] if tags else "",
                "save_path": t.get("directory", ""),
                "total_size": t.get("sizeBytes", 0),
                "added_on": t.get("dateAdded", 0),
                "progress": t.get("percentComplete", 0) / 100.0,
                "state": state,
                "ratio": t.get("ratio", 0.0),
                # Flood exposes no seeding-time property; report 0 (as rTorrent
                # and uTorrent do) so the 'time' condition never fires here.
                "seeding_time": 0,
                "total_uploaded": t.get("upTotal", 0),
                "last_activity": date_active,
                "upspeed": t.get("upRate", 0),
                "dlspeed": t.get("downRate", 0),
                "num_seeds": t.get("seedsConnected", 0),
                "num_peers": t.get("peersConnected", 0),
                "tags": tags,
            })
        return result

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries with keys: name, size, progress.
        """
        # Flood lists file properties under /contents (GET /api/torrents/
        # {hash}/files does not exist) with camelCase keys.
        data = self._request("GET", f"torrents/{torrent_hash}/contents")
        if not isinstance(data, list):
            logger.error(
                "Flood: unexpected contents payload for %s (%s)",
                torrent_hash,
                type(data).__name__,
            )
            return []
        result = []
        for f in data:
            result.append({
                "name": f.get("path", ""),
                "size": f.get("sizeBytes", 0),
                "progress": f.get("percentComplete", 0) / 100.0,
            })
        return result

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            delete_files: If True, also delete data.
        """
        # Flood: POST /api/torrents/delete (DELETE /api/torrents is not a route)
        self._request("POST", "torrents/delete", json={
            "hashes": [torrent_hash],
            "deleteData": delete_files,
        })
        logger.info("{bold}Flood{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)", torrent_hash, delete_files)

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set label (category) for a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            category: Category name.
        """
        # Flood has tags, not a label: PATCH /api/torrents/tags with an array.
        # Flood rejects any tag containing a comma.
        self._request("PATCH", "torrents/tags", json={
            "hashes": [torrent_hash],
            "tags": [category],
        })
        logger.info("{bold}Flood{reset} Set label of {cyan}%s{reset} to {cyan}%s{reset}", torrent_hash, category)

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of tracker dictionaries with 'url' key.
        """
        data = self._request("GET", f"torrents/{torrent_hash}/trackers")
        return [{"url": t["url"]} for t in data]

    def get_torrent_by_save_path(self, path: str) -> Optional[Dict[str, Any]]:
        """Find torrent by save path.

        Args:
            path: File path prefix.

        Returns:
            Torrent dictionary if found, else None.
        """
        torrents = self.get_torrents()
        for t in torrents:
            if t.get("save_path") and path.startswith(t["save_path"]):
                return t
        return None