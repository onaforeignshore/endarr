"""uTorrent client implementation (web API)."""

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import requests

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class UTorrentClient(DownloadClient):
    """uTorrent Web API client."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8080,
        username: str = "",
        password: str = "",
        use_ssl: bool = False,
        timeout: int = 10,
    ) -> None:
        """Initialise the uTorrent client.

        Args:
            host: Hostname or IP address.
            port: Port number (default 8080).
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
        self._token = None
        self._cookies = None
        self._session = requests.Session()

    def _build_url(self, path: str) -> str:
        """Build full URL for uTorrent API.

        Args:
            path: API endpoint (e.g., "token.html").

        Returns:
            Full URL.
        """
        protocol = "https" if self.use_ssl else "http"
        base = f"{protocol}://{self.host}:{self.port}/gui/"
        return urljoin(base, path)

    def _get_token(self) -> str:
        """Retrieve authentication token from uTorrent.

        Returns:
            Token string.

        Raises:
            Exception: If token cannot be extracted.
        """
        url = self._build_url("token.html")
        resp = self._session.get(url, auth=(self.username, self.password), timeout=self.timeout)
        resp.raise_for_status()
        match = re.search(r"<div[^>]*id=[\"']token[\"'][^>]*>([^<]+)</div>", resp.text)
        if match:
            self._token = match.group(1)
            return self._token
        raise Exception("Could not extract uTorrent token")

    def _request(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Make an authenticated API request.

        Args:
            params: Query parameters for the request.

        Returns:
            JSON response as dictionary.
        """
        if self._token is None:
            self._get_token()
        params["token"] = self._token
        url = self._build_url("")
        resp = self._session.get(url, params=params, auth=(self.username, self.password), timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _col(row: List[Any], index: int, default: Any = 0) -> Any:
        """Read a positional column, tolerating shorter rows from other builds."""
        return row[index] if len(row) > index else default

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from uTorrent.

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        data = self._request({"list": 1})
        torrents = data.get("torrents", [])
        result = []
        # Column layout from the Web UI API documentation:
        # 1 status, 4 progress (per-mille), 6 uploaded bytes, 7 ratio
        # (per-mille), 11 label, 12 peers connected, 14 seeds connected.
        # The documented list has no added-time, seeding-time or last-activity
        # column, and later builds append columns beyond 18 that this API
        # documentation does not define.
        for t in torrents:
            result.append({
                "hash": t[0],
                "name": t[2],
                "category": self._col(t, 11, ""),
                # Save path is not in the documented columns; index 26 is an
                # unverified guess from later builds, so keep it length-guarded.
                "save_path": self._col(t, 26, ""),
                "total_size": t[3],
                "added_on": 0,
                "progress": t[4] / 1000.0,
                "state": self._map_state(t[1], t[4]),
                "ratio": t[7] / 1000.0 if t[7] else 0,
                # No actual seeding-time or last-activity value is exposed
                # (getprops 'seed_time' is a minimum-seed-time setting).
                "seeding_time": 0,
                "total_uploaded": self._col(t, 6),
                "last_activity": 0,
                "upspeed": t[8],
                "dlspeed": t[9],
                "num_seeds": self._col(t, 14),
                "num_peers": self._col(t, 12),
                "tags": [],
            })
        return result

    @staticmethod
    def _map_state(status: int, progress: int) -> str:
        """Map uTorrent status flags to a state string.

        Args:
            status: Status bitmask: 1 started, 2 checking, 4 start-after-check,
                8 checked, 16 error, 32 paused, 64 queued, 128 loaded.
            progress: Progress thousandths.

        Returns:
            State string.
        """
        if status & 16:
            return "error"
        if status & 2:
            return "checking"
        if status & 32:
            return "stopped"  # paused
        if status & 64:
            return "queued"
        if status & 1:
            # Started: downloading while incomplete, seeding when complete
            return "downloading" if progress < 1000 else "seeding"
        return "stopped"

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries with keys: name, size, progress.
        """
        data = self._request({"action": "getfiles", "hash": torrent_hash})
        files = data.get("files", [])
        # The documented response is ["TORRENT_HASH", [[name, size,
        # downloaded, priority], ...]] - the hash first, then the row array.
        # Older builds returned the bare row array, so unwrap either shape.
        if len(files) == 2 and isinstance(files[0], str) and isinstance(files[1], list):
            files = files[1]
        result = []
        # Entries are [name, size, downloaded bytes, priority]; the third
        # column is bytes downloaded, not a per-mille progress value.
        for f in files:
            size = f[1] if len(f) > 1 else 0
            downloaded = f[2] if len(f) > 2 else 0
            result.append({
                "name": f[0],
                "size": size,
                "progress": downloaded / size if size else 0.0,
            })
        return result

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            delete_files: If True, also delete data.
        """
        action = "removedata" if delete_files else "remove"
        self._request({"action": action, "hash": torrent_hash})
        logger.info("{bold}uTorrent{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)", torrent_hash, delete_files)

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set label (category) for a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            category: Category name.
        """
        self._request({"action": "setprops", "hash": torrent_hash, "s": "label", "v": category})
        logger.info("{bold}uTorrent{reset} Set label of {cyan}%s{reset} to {cyan}%s{reset}", torrent_hash, category)

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of tracker dictionaries with 'url' key.
        """
        data = self._request({"action": "getprops", "hash": torrent_hash})
        props = data.get("props", [])
        for prop in props:
            if prop.get("name") == "trackers":
                trackers_str = prop.get("value", "")
                # The WebUI API docs do not pin the separator; builds have
                # used commas and CRLF, so split on both.
                return [
                    {"url": url.strip()}
                    for url in trackers_str.replace("\r\n", ",").split(",")
                    if url.strip()
                ]
        return []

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