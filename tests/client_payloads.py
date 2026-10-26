"""Real-API payload fixtures for the download-client adapter tests.

Each builder returns one torrent (or file list) exactly as that
client's own API returns it, so a test fixture models the API's
contract rather than the adapter's assumption. Shapes were verified
against the upstream sources cited in each docstring on 2026-10-26
(the adapter audit); when a client's API changes, fix the builder
here and every adapter test follows.

Standing rule (endarr design/AGENTS.md section 6): download-client
capabilities verify against the API.
"""

from typing import Any, Dict, List
from unittest.mock import Mock


def qbittorrent_torrent(**overrides: Any) -> Dict[str, Any]:
    """One torrent as GET /api/v2/torrents/info returns it.

    Keys per the qBittorrent WebUI API v2 documentation
    (github.com/qbittorrent/qBittorrent/wiki/WebUI-API-(qBittorrent-4.1)):
    ``upspeed``/``dlspeed`` (no underscore), connected counts as
    ``num_seeds``/``num_leechs``, swarm totals as
    ``num_complete``/``num_incomplete`` (no ``num_peers`` key), and
    ``tags`` as a comma-separated string.
    """
    torrent = {
        "hash": "abc123",
        "name": "Test Torrent",
        "category": "movies",
        "save_path": "/downloads",
        "size": 1024,
        "added_on": 1234567890,
        "progress": 0.5,
        "state": "uploading",
        "ratio": 0.5,
        "seeding_time": 3600,
        "uploaded": 2048,
        "last_activity": 1234569999,
        "upspeed": 1024,
        "dlspeed": 2048,
        "num_seeds": 5,
        "num_leechs": 7,
        "num_complete": 100,
        "num_incomplete": 200,
        "tags": "movies, 4k",
    }
    torrent.update(overrides)
    return torrent


def qbittorrent_trackers() -> List[Dict[str, Any]]:
    """Tracker list as GET /api/v2/torrents/trackers returns it.

    qBittorrent prepends pseudo-rows for DHT, PeX and LSD (tier -1,
    urls like ``** [DHT] **``) before the real trackers - see
    torrentscontroller.cpp. The adapter must filter them out.
    """
    return [
        {"url": "** [DHT] **", "status": "Disabled", "tier": -1},
        {"url": "** [PeX] **", "status": "Disabled", "tier": -1},
        {"url": "** [LSD] **", "status": "Disabled", "tier": -1},
        {"url": "https://tracker.example.com/announce", "status": "Working", "tier": 0,
         "num_peers": 10, "num_seeds": 5, "num_leeches": 5, "num_downloaded": 1, "msg": ""},
    ]


def qbittorrent_files(**overrides: Any) -> List[Dict[str, Any]]:
    """File entries as GET /api/v2/torrents/files returns them.

    Each entry carries ``index``, ``name``, ``size`` and ``progress``
    (0..1 fraction); no download-progress column exists here.
    """
    files: List[Dict[str, Any]] = [
        {"index": 0, "name": "Season 1/Episode.mkv", "size": 1024, "progress": 0.5},
        {"index": 1, "name": "Season 1/Episode.nfo", "size": 256, "progress": 1.0},
    ]
    if overrides:
        files[0].update(overrides)
    return files


def transmission_torrent(mocker, **overrides: Any) -> Mock:
    """A transmission-rpc 7 Torrent carrying only real properties.

    Property names verified against the installed transmission-rpc's
    ``transmission_rpc.torrent.Torrent``: ``seconds_seeding`` (the old
    ``seeding_time`` alias is gone), ``uploaded_ever``,
    ``activity_date``, ``peers_sending_to_us`` (there is no
    ``seeds_connected``) and ``error_string`` (Transmission reports
    failures there, not through a distinct status).
    """
    torrent = mocker.Mock()
    torrent.hashString = "abc123"
    torrent.name = "Test Torrent"
    torrent.download_dir = "/downloads"
    torrent.total_size = 1024
    torrent.added_date = mocker.Mock()
    torrent.added_date.timestamp.return_value = 1234567890
    torrent.progress = 50.0
    torrent.status = "downloading"
    torrent.ratio = 0.5
    torrent.seconds_seeding = 3600
    torrent.rate_upload = 1024
    torrent.rate_download = 2048
    torrent.peers_sending_to_us = 5
    torrent.peers_connected = 10
    torrent.uploaded_ever = 2048
    torrent.activity_date = None
    torrent.labels = []
    torrent.error_string = ""
    for name, value in overrides.items():
        setattr(torrent, name, value)
    return torrent


def transmission_files() -> List[Any]:
    """File entries as Torrent.get_files() returns them.

    Real transmission-rpc 7 File NamedTuples (name, size, completed,
    priority, selected, id); ``files`` is part of the default
    torrent-get arguments, so get_torrents() populates it. There is
    no Client.get_torrent_files method.
    """
    from transmission_rpc.constants import Priority
    from transmission_rpc.types import File
    return [
        File(name="file1.mkv", size=1024, completed=512,
             priority=Priority.Normal, selected=True, id=0),
        File(name="file2.nfo", size=256, completed=256,
             priority=Priority.Normal, selected=True, id=1),
    ]


def transmission_trackers() -> List[Any]:
    """Trackers as Torrent.trackers returns them.

    Real transmission-rpc 7 Tracker objects; Transmission reports a
    first row with an empty announce URL. There is no
    Client.get_torrent_trackers method.
    """
    from transmission_rpc.torrent import Tracker
    return [
        Tracker(fields={"id": -1, "announce": "", "scrape": "", "tier": -1}),
        Tracker(fields={"id": 0, "announce": "https://tracker.example.com/announce",
                        "scrape": "https://tracker.example.com/scrape", "tier": 0}),
    ]


# Column indexes of the uTorrent / BitTorrent WebUI list=1 response,
# per the Web UI API documentation
# (github.com/bittorrent/webui/wiki/Web-UI-API).
UTORRENT_COLUMNS = {
    "hash": 0,
    "status": 1,
    "name": 2,
    "size": 3,
    "progress": 4,        # per-mille
    "downloaded": 5,
    "uploaded": 6,
    "ratio": 7,           # per-mille
    "upspeed": 8,
    "dlspeed": 9,
    "eta": 10,
    "label": 11,
    "peers_connected": 12,
    "peers_in_swarm": 13,
    "seeds_connected": 14,
    "seeds_in_swarm": 15,
    "availability": 16,
    "queue_order": 17,
    "remaining": 18,
}


def utorrent_row(**values: Any) -> List[Any]:
    """One positional torrent row as the WebUI list=1 response holds it.

    The documented list has no added-time, seeding-time or
    last-activity column; later builds append columns beyond 18, so
    pass ``extra`` for those rows.
    """
    extra = values.pop("extra", ())
    row = [None] * 19
    defaults = {
        "hash": "abc123",
        "status": 129,           # started + loaded
        "name": "Test Torrent",
        "size": 1024,
        "progress": 500,         # per-mille
        "downloaded": 512,
        "uploaded": 256,
        "ratio": 500,            # per-mille
        "upspeed": 1024,
        "dlspeed": 2048,
        "eta": 0,
        "label": "movies",
        "peers_connected": 10,
        "peers_in_swarm": 20,
        "seeds_connected": 5,
        "seeds_in_swarm": 50,
        "availability": 65536,
        "queue_order": 1,
        "remaining": 0,
    }
    defaults.update(values)
    for name, index in UTORRENT_COLUMNS.items():
        row[index] = defaults[name]
    return row + list(extra)


def utorrent_files() -> List[Any]:
    """File listing as action=getfiles returns it.

    The documented response wraps the rows: ["TORRENT_HASH",
    [[name, size, bytes downloaded, priority], ...]] - the third
    column is bytes, not a per-mille progress value. Older builds
    returned the bare row array.
    """
    return ["ABC123", [["a.mkv", 1024, 512, 2]]]


def deluge_status(**overrides: Any) -> Dict[bytes, Any]:
    """One torrent status as core.get_torrents_status returns it.

    Keys per Deluge's deluge/core/torrent.py status hooks;
    deluge-client is used with its default decode_utf8=False, so keys
    and string values arrive as bytes. ``seeding_time`` and
    ``total_uploaded`` are core keys; ``label`` comes from the Label
    plugin; ``time_since_transfer`` is seconds since the last
    transfer, -1 when the torrent never transferred.
    """
    status: Dict[bytes, Any] = {
        b"hash": b"abc123",
        b"name": b"Test Torrent",
        b"save_path": b"/downloads",
        b"total_size": 1024,
        b"time_added": 1234567890,
        b"progress": 50.0,
        b"state": b"Downloading",
        b"ratio": 0.5,
        b"seeding_time": 3600,
        b"upload_payload_rate": 1024,
        b"download_payload_rate": 2048,
        b"num_seeds": 5,
        b"num_peers": 10,
        b"label": b"movies",
        b"time_since_transfer": 60,
    }
    status.update(overrides)
    return status


def deluge_files_status() -> Dict[bytes, Any]:
    """File data as core.get_torrent_status answers a files request.

    ``files`` entries carry index/path/size/offset and NO progress;
    progress arrives separately as ``file_progress``, a list of
    0.0-1.0 fractions in file order (deluge/core/torrent.py).
    """
    return {
        b"files": [
            {b"index": 0, b"path": b"Season 1/Episode.mkv", b"size": 1024, b"offset": 0},
            {b"index": 1, b"path": b"Season 1/Episode.nfo", b"size": 256, b"offset": 1024},
        ],
        b"file_progress": [0.5, 1.0],
    }


def rtorrent_row(**values: Any) -> List[Any]:
    """One positional row from the d.multicall2 Endarr issues.

    Column order mirrors RTorrentClient._get_torrent_fields():
    d.hash=, d.name=, d.directory=, d.size_bytes=, d.completed_bytes=,
    d.load_date=, d.state= (only 0 stopped / 1 started), d.complete=
    (0/1, NOT a percentage), d.ratio= (scaled by 1000), d.up.total=,
    d.up.rate=, d.down.rate=, d.peers_complete=, d.peers_connected=,
    d.message=, d.custom1=. Commands per rTorrent's doc/xmlrpc.txt
    (github.com/rakshasa/rtorrent); d.timestamp.last_active is NOT
    stock and is probed separately.
    """
    defaults = {
        # d.hash returns UPPERCASE hex; the adapter normalises to lowercase.
        "hash": "ABC123",
        "name": "Test Torrent",
        "directory": "/downloads",
        "size_bytes": 1024,
        "completed_bytes": 512,
        "load_date": 1234567890,
        "state": 1,
        "complete": 0,
        "ratio": 500,
        "up_total": 2048,
        "up_rate": 1024,
        "down_rate": 0,
        "peers_complete": 5,
        "peers_connected": 10,
        "message": "",
        "custom1": "movies",
    }
    defaults.update(values)
    return list(defaults.values())


def rtorrent_file_rows() -> List[List[Any]]:
    """Rows as f.multicall answers Endarr's field list.

    Each row: [f.path=, f.size_bytes=, f.completed_chunks=,
    f.size_chunks=]; the multicall's pattern argument is a string.
    """
    return [["dir/file.mkv", 1024, 8, 16]]


def flood_payload(**overrides: Any) -> Dict[str, Any]:
    """One torrent exactly as Flood's GET /api/torrents returns it.

    Shape: {id, torrents: {<hash>: TorrentProperties}} with camelCase
    keys (flood: shared/types/Torrent.ts and
    server/routes/api/torrents.ts). ``dateActive`` is -1 while active
    now and 0 when the backend has no data; ``status`` is an array
    that may carry the active/inactive modifiers.
    """
    torrent: Dict[str, Any] = {
        "hash": "ABC123",
        "name": "Test Torrent",
        "directory": "/downloads",
        "sizeBytes": 1024,
        "dateAdded": 1234567890,
        "dateActive": 1234569999,
        "percentComplete": 50.0,
        "status": ["downloading"],
        "ratio": 0.5,
        "upTotal": 2048,
        "upRate": 1024,
        "downRate": 2048,
        "seedsConnected": 5,
        "peersConnected": 10,
        "tags": ["movies"],
    }
    torrent.update(overrides)
    return {"id": 0, "torrents": {torrent["hash"]: torrent}}


def flood_files() -> List[Dict[str, Any]]:
    """File entries as GET /torrents/{hash}/contents returns them.

    Each entry carries ``path``, ``sizeBytes`` and
    ``percentComplete`` (0..100).
    """
    return [{"path": "Season 1/Episode.mkv", "sizeBytes": 512, "percentComplete": 100.0}]
