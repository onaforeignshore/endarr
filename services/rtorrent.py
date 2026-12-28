"""rTorrent client implementation (XML‑RPC)."""

import logging
from typing import Any, Dict, List, Optional

import xmlrpc.client

from services.download_client import DownloadClient

logger = logging.getLogger(__name__)


class RTorrentClient(DownloadClient):
    thread_safe = False
    """rTorrent XML‑RPC client."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 80,
        rpc_path: str = "/RPC2",
        username: str = "",
        password: str = "",
        use_ssl: bool = False,
        timeout: int = 10,
    ) -> None:
        """Initialise the rTorrent client.

        Args:
            host: Hostname or IP address.
            port: Port number (default 80).
            rpc_path: RPC endpoint path (default "/RPC2").
            username: Username (if using HTTP auth, typically handled by reverse proxy).
            password: Password.
            use_ssl: Use HTTPS if True.
            timeout: Request timeout in seconds.
        """
        self.host = host
        self.port = port
        self.rpc_path = rpc_path
        self.username = username
        self.password = password
        self.use_ssl = use_ssl
        self.timeout = timeout
        self._server = None

    def _connect(self) -> xmlrpc.client.ServerProxy:
        """Establish XML‑RPC connection to rTorrent.

        Returns:
            ServerProxy instance.

        Raises:
            Exception: If connection fails.
        """
        if self._server is not None:
            return self._server
        protocol = "https" if self.use_ssl else "http"
        url = f"{protocol}://{self.host}:{self.port}{self.rpc_path}"
        # rTorrent doesn't natively support HTTP auth; assume reverse proxy handles it.
        try:
            self._server = xmlrpc.client.ServerProxy(url, transport=xmlrpc.client.Transport(), verbose=False)
            self._server.system.listMethods()  # test connection
            logger.debug("{bold}rTorrent{reset} Connected to {cyan}%s{reset}", url)
            return self._server
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError) as e:
            logger.error("{bold}rTorrent{reset} {red}[ERROR]{reset} Connection failed: %s", e)
            raise

    def _get_torrent_fields(self) -> List[str]:
        """Return the list of fields to fetch for multicall.

        Kept to commands stock rTorrent ships: asking multicall2 for a field
        the build does not define faults the whole call.
        """
        return [
            "d.hash=", "d.name=", "d.directory=", "d.size_bytes=",
            "d.completed_bytes=", "d.load_date=", "d.state=", "d.complete=",
            "d.ratio=", "d.up.total=", "d.up.rate=", "d.down.rate=",
            "d.peers_complete=", "d.peers_connected=", "d.message=",
            "d.custom1=",
        ]

    def _fetch_last_active(self, server: Any, count: int) -> List[Any]:
        """Fetch last-activity timestamps, if this rTorrent build has them.

        ``d.timestamp.last_active`` is not a stock command - it needs a patch
        or a custom field - and a missing command faults the multicall, so it
        is probed on its own.

        Args:
            server: Connected XML-RPC server.
            count: Number of torrents in the main result.

        Returns:
            One timestamp per torrent, or zeros when unavailable.
        """
        if count == 0:
            return []
        try:
            rows = server.d.multicall2("", "", "d.timestamp.last_active=")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError):
            return [0] * count
        values = [row[0] if row else 0 for row in rows]
        return (values + [0] * count)[:count]

    def get_torrents(self) -> List[Dict[str, Any]]:
        """Fetch all torrents from rTorrent.

        Returns:
            List of torrent dictionaries with standardised keys.
        """
        server = self._connect()
        try:
            result = server.d.multicall2("", "", *self._get_torrent_fields())
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError) as e:
            logger.error("rTorrent multicall failed: %s", e)
            return []
        last_active = self._fetch_last_active(server, len(result))
        torrents = []
        for i, t in enumerate(result):
            # Field order mirrors _get_torrent_fields(): hash, name, directory,
            # size_bytes, completed_bytes, load_date, state, complete, ratio,
            # up.total, up.rate, down.rate, peers_complete, peers_connected,
            # message, custom1.
            size_bytes = t[3] or 0
            torrents.append({
                # d.hash returns the info hash in UPPERCASE hex. Endarr stores
                # and matches hashes lowercase (the *Arr downloadId flow and
                # pending_imports lower them), and rTorrent resolves targets
                # case-insensitively (DownloadList::find_hex decodes hex to
                # binary before comparing), so normalise here.
                "hash": str(t[0]).lower(),
                "name": t[1],
                "save_path": t[2],
                "total_size": t[3],
                # load_date is when rTorrent loaded the item; there is no
                # reliable add timestamp in stock rTorrent.
                "added_on": t[5],
                "progress": (t[4] / size_bytes) if size_bytes else 0,
                "state": self._map_state(t[6], t[7], t[10], t[11], t[14]),
                "ratio": float(t[8]) / 1000.0 if t[8] else 0,
                # rTorrent has no cumulative seeding-time command.
                "seeding_time": 0,
                "total_uploaded": t[9],
                "last_activity": last_active[i] if i < len(last_active) else 0,
                "upspeed": t[10],
                "dlspeed": t[11],
                # No connected-seeds command exists; peers_complete is the
                # closest value (peers reported complete).
                "num_seeds": t[12],
                "num_peers": t[13],
                "tags": [],
                "category": t[15] or "",
                "error_message": t[14] or "",
            })
        return torrents

    @staticmethod
    def _map_state(state: int, complete: int, up_rate: int, down_rate: int, message: str = "") -> str:
        """Map rTorrent state values to a canonical Endarr state.

        Args:
            state: ``d.state`` - only 0 (stopped) or 1 (started).
            complete: ``d.complete`` - 0 or 1, whether the item is finished.
            up_rate: ``d.up.rate`` in bytes per second.
            down_rate: ``d.down.rate`` in bytes per second.
            message: Tracker message; " Tracker: ..." indicates an error.

        Returns:
            Canonical state string (stalled_download, downloading, ...).
        """
        if message and "tracker" in str(message).lower():
            return "error"
        if not state:
            return "stopped"
        if complete:
            return "seeding"
        if up_rate or down_rate:
            return "downloading"
        return "stalled_download"

    def get_torrent_files(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get file list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of file dictionaries with keys: name, size, progress.
        """
        server = self._connect()
        try:
            files = server.f.multicall(torrent_hash, "", "f.path=", "f.size_bytes=", "f.completed_chunks=", "f.size_chunks=")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError) as e:
            logger.error("rTorrent file list failed: %s", e)
            return []
        result = []
        for f in files:
            progress = (f[2] / f[3]) if f[3] else 0
            result.append({
                "name": f[0],
                "size": f[1],
                "progress": progress,
            })
        return result

    def delete_torrent(self, torrent_hash: str, delete_files: bool = False) -> None:
        """Delete a torrent.

        Args:
            torrent_hash: Hash of the torrent.
            delete_files: If True, also delete data.
        """
        server = self._connect()
        # d.erase removes the item from the client and never touches the data
        # on disk, so delete_files cannot be honoured over XML-RPC.
        if delete_files:
            logger.warning(
                "{bold}rTorrent{reset} delete_files is not supported over XML-RPC; "
                "erasing {cyan}%s{reset} and leaving its data on disk",
                torrent_hash,
            )
        server.d.erase(torrent_hash)
        logger.info("{bold}rTorrent{reset} Deleted torrent {cyan}%s{reset} (delete_files=%s)", torrent_hash, delete_files)

    def set_torrent_category(self, torrent_hash: str, category: str) -> None:
        """Set a custom1 field as category in rTorrent.

        Args:
            torrent_hash: Hash of the torrent.
            category: Category name.
        """
        server = self._connect()
        # Stock rTorrent registers the setter as d.custom1.set; there is no
        # d.set_custom1 command (verified against src/command_download.cc and
        # the command reference, 2026-10-26).
        server.d.custom1.set(torrent_hash, category)
        logger.info("{bold}rTorrent{reset} Set label of {cyan}%s{reset} to {cyan}%s{reset}", torrent_hash, category)

    def get_torrent_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        """Get tracker list for a torrent.

        Args:
            torrent_hash: Hash of the torrent.

        Returns:
            List of tracker dictionaries with 'url' key.
        """
        server = self._connect()
        try:
            trackers = server.t.multicall(torrent_hash, "", "t.url=")
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError):
            return []
        return [{"url": t} for t in trackers]
