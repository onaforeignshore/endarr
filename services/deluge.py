"""Deluge client implementation."""

import logging
import time
from typing import Any, Dict, List, Optional

from deluge_client import DelugeRPCClient

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class DelugeClient(DownloadClient):
    """Deluge RPC client."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 58846,
        username: str = "",
        password: str = "",
        timeout: int = 10,
    ) -> None:
        """Initialise the Deluge client.

        Args:
            host: Hostname or IP address.
            port: Port number (default 58846).
            username: Username for authentication.
            password: Password for authentication.
            timeout: RPC timeout in seconds.
        """
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._client = None

    def _connect(self) -> DelugeRPCClient:
        """Establish a connection to Deluge RPC.

        Returns:
            Connected DelugeRPCClient instance.

        Raises:
            Exception: If connection fails.
        """
        if self._client is not None:
            return self._client
        try:
            self._client = DelugeRPCClient(
                self.host, self.port, self.username, self.password, timeout=self.timeout
            )
            self._client.connect()
            logger.debug("{bold}Deluge{reset} Connected to {cyan}%s:%d{reset}", self.host, self.port)
            return self._client
        except Exception as e:
            logger.error("{bold}Deluge{reset} {red}[ERROR]{reset} Connection failed: %s", e)
            raise

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from Deluge.

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        client = self._connect()
        keys = [
            "hash", "name", "save_path", "total_size", "time_added", "progress",
            "state", "ratio", "seeding_time", "upload_payload_rate", "download_payload_rate",
            "num_seeds", "num_peers", "label", "tracker_host", "total_uploaded",
            "time_since_transfer",
        ]
        try:
            torrents = client.call("core.get_torrents_status", {}, keys)
        except Exception:
            # 'label' is contributed by the Label plugin. Current Deluge
            # routes unknown keys through the plugin manager and drops them
            # (verified against torrentmanager.separate_keys), but the call
            # can still fault on daemons where the plugin is absent - retry
            # without 'label' so a plugin-less daemon reports its torrents.
            logger.debug("{bold}Deluge{reset} Retrying without 'label' (Label plugin disabled?)")
            torrents = client.call(
                "core.get_torrents_status", {}, [k for k in keys if k != "label"]
            )
        result = []
        for h, t in torrents.items():
            result.append({
                "hash": h,
                "name": t.get(b"name", b"").decode(),
                "category": t.get(b"label", b"").decode(),
                "save_path": t.get(b"save_path", b"").decode(),
                "total_size": t.get(b"total_size", 0),
                "added_on": t.get(b"time_added", 0),
                "progress": t.get(b"progress", 0) / 100.0,
                "state": self._map_state(t.get(b"state", b"").decode()),
                "ratio": t.get(b"ratio", 0.0),
                "seeding_time": t.get(b"seeding_time", 0),
                "upspeed": t.get(b"upload_payload_rate", 0),
                "dlspeed": t.get(b"download_payload_rate", 0),
                "total_uploaded": t.get(b"total_uploaded", 0),
                # time_since_transfer is -1 when the torrent has never
                # transferred anything, which would put last_activity in the
                # future; keep 0 (unknown) so idle tracking stays off instead.
                "last_activity": (
                    time.time() - t[b"time_since_transfer"]
                    if t.get(b"time_since_transfer", -1) > 0
                    else 0
                ),
                "num_seeds": t.get(b"num_seeds", 0),
                "num_peers": t.get(b"num_peers", 0),
                "tags": [],
            })
        return result

    @staticmethod
    def _map_state(state: str) -> str:
        """Map a Deluge state string to a canonical Endarr state.

        Args:
            state: Deluge state ("Downloading", "Seeding", ...).

        Returns:
            Canonical state string.
        """
        mapping = {
            "downloading": "downloading",
            "seeding": "seeding",
            "paused": "stopped",
            "checking": "checking",
            "queued": "queued",
            "allocating": "downloading",
            "moving": "downloading",
            "error": "error",
        }
        return mapping.get(state.strip().lower(), "unknown")

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries with keys: name, size, progress.
        """
        client = self._connect()
        status = client.call("core.get_torrent_status", torrent_hash, ["files", "file_progress"])
        files = status.get(b"files", [])
        # 'files' carries no progress (only index/path/size/offset); Deluge
        # reports progress separately as file_progress, a list of 0.0-1.0
        # fractions in file order.
        progress = status.get(b"file_progress", [])
        result = []
        for i, f in enumerate(files):
            result.append({
                "name": f[b"path"].decode(),
                "size": f[b"size"],
                "progress": progress[i] if i < len(progress) else 0.0,
            })
        return result

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            delete_files: If True, also delete data.
        """
        client = self._connect()
        client.call("core.remove_torrent", torrent_hash, delete_files)
        logger.info("{bold}Deluge{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)", torrent_hash, delete_files)

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set torrent label (category) in Deluge.

        Args:
            torrent_hash: Hash of the torrent.
            category: Label name.
        """
        client = self._connect()
        # Labels come from Deluge's Label plugin; there is no
        # core.set_torrent_label method.
        client.call("label.set_torrent", torrent_hash, category)
        logger.info("{bold}Deluge{reset} Set label of {cyan}%s{reset} to {cyan}%s{reset}", torrent_hash, category)

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of tracker dictionaries with 'url' key.
        """
        client = self._connect()
        status = client.call("core.get_torrent_status", torrent_hash, ["trackers"])
        trackers = []
        for t in status.get(b"trackers", []):
            trackers.append({"url": t[b"url"].decode()})
        return trackers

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