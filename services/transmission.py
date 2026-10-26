"""Transmission client implementation."""

import logging
from typing import Any, Dict, List, Optional

import transmission_rpc

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class TransmissionClient(DownloadClient):
    """Transmission RPC client."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 9091,
        username: str = "",
        password: str = "",
        timeout: int = 10,
    ) -> None:
        """Initialise the Transmission client.

        Args:
            host: Hostname or IP address.
            port: Port number (default 9091).
            username: Username for authentication (optional).
            password: Password for authentication (optional).
            timeout: Request timeout in seconds.
        """
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._client = None

    def _connect(self) -> transmission_rpc.Client:
        """Establish a connection to Transmission RPC.

        Returns:
            Connected Transmission client instance.

        Raises:
            Exception: If connection fails.
        """
        if self._client is not None:
            return self._client
        try:
            self._client = transmission_rpc.Client(
                host=self.host,
                port=self.port,
                username=self.username or None,
                password=self.password or None,
                timeout=self.timeout,
            )
            # Test connection
            self._client.get_session()
            logger.debug(
                "{bold}Transmission{reset} Connected to {cyan}%s:%d{reset}",
                self.host,
                self.port,
            )
            return self._client
        except Exception as e:
            logger.error("{bold}Transmission{reset} {red}[ERROR]{reset} Connection failed: %s", e)
            raise

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from Transmission.

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        client = self._connect()
        torrents = client.get_torrents()
        result = []
        for t in torrents:
            # Transmission reports failures through error_string while the
            # status itself stays downloading/seeding/stopped; Endarr's
            # watchdog keys error handling off the canonical "error" state.
            error_string = getattr(t, "error_string", "") or ""
            state = "error" if error_string else self._map_state(t.status)
            result.append({
                "hash": t.hashString,
                "name": t.name,
                "category": "",  # Transmission doesn't have categories
                "save_path": t.download_dir,
                "total_size": t.total_size,
                "added_on": t.added_date.timestamp(),
                "progress": t.progress / 100.0,
                "state": state,
                "ratio": t.ratio,
                # transmission-rpc 7 names these seconds_seeding; the old
                # 'seeding_time' alias no longer exists on Torrent.
                "seeding_time": t.seconds_seeding,
                "total_uploaded": getattr(t, "uploaded_ever", 0) or 0,
                "last_activity": getattr(t, "activity_date", None).timestamp() if getattr(t, "activity_date", None) else 0,
                "upspeed": t.rate_upload,
                "dlspeed": t.rate_download,
                # Transmission reports no connected-seed count; peers sending to
                # us is the closest available measure.
                "num_seeds": t.peers_sending_to_us,
                "num_peers": t.peers_connected,
                "tags": t.labels if hasattr(t, "labels") else [],
            })
        return result

    @staticmethod
    def _map_state(status: str) -> str:
        """Map a Transmission status string to a canonical Endarr state.

        Args:
            status: transmission_rpc status string (e.g. "downloading").

        Returns:
            Canonical state string (stalled_download, downloading, ...).
        """
        mapping = {
            "stopped": "stopped",
            "check pending": "checking",
            "checking": "checking",
            "download pending": "downloading",
            "downloading": "downloading",
            "stalled download": "stalled_download",
            "stalled": "stalled_download",
            "seed pending": "seeding",
            "seeding": "seeding",
        }
        return mapping.get(str(status).strip().lower(), "unknown")

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries with keys: name, size, progress.
        """
        client = self._connect()
        # transmission-rpc 7 has no Client.get_torrent_files; file data
        # lives on the Torrent object, and 'files' is part of the default
        # torrent-get arguments (verified against the installed 7.0.11).
        torrents = client.get_torrents(ids=[torrent_hash])
        if not torrents:
            return []
        result = []
        for f in torrents[0].get_files():
            size = f.size or 0
            result.append({
                "name": f.name,
                "size": size,
                "progress": (f.completed or 0) / size if size else 0.0,
            })
        return result

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            delete_files: If True, also delete data.
        """
        client = self._connect()
        client.remove_torrent(ids=[torrent_hash], delete_data=delete_files)
        logger.info(
            "{bold}Transmission{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)",
            torrent_hash,
            delete_files,
        )

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set torrent category (not natively supported in Transmission).

        Args:
            torrent_hash: Hash of the torrent.
            category: Category name (ignored).
        """
        logger.debug(
            "{bold}Transmission{reset} Category setting not supported; ignoring %s -> %s",
            torrent_hash,
            category,
        )

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of tracker dictionaries with 'url' key.
        """
        client = self._connect()
        # Same story: no Client.get_torrent_trackers in transmission-rpc 7;
        # trackers live on the Torrent object. Transmission reports a first
        # row with an empty announce URL; only real announce URLs matter to
        # the watchdog's tracker-domain extraction.
        torrents = client.get_torrents(ids=[torrent_hash])
        if not torrents:
            return []
        return [{"url": t.announce} for t in torrents[0].trackers if t.announce]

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