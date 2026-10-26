import pytest
from services.utorrent import UTorrentClient

# Column layout from the Web UI API documentation:
# 0 hash, 1 status, 2 name, 3 size, 4 progress (per-mille), 5 downloaded,
# 6 uploaded, 7 ratio (per-mille), 8 upload speed, 9 download speed, 10 eta,
# 11 label, 12 peers connected, 13 peers in swarm, 14 seeds connected,
# 15 seeds in swarm, 16 availability, 17 queue order, 18 remaining.
TORRENT_ROW = [
    'abc123', 129, 'Test Torrent', 1024, 500, 512, 256, 500,
    1024, 2048, 0, 'movies', 10, 20, 5, 50, 65536, 1, 0,
]


def make_client(mocker, payload):
    mock_session = mocker.patch('requests.Session')
    mock_instance = mock_session.return_value
    mock_instance.get.return_value.text = '<div id="token">abc123</div>'
    mock_instance.get.return_value.json.return_value = payload
    return UTorrentClient('localhost', 8080, 'user', 'pass')


def test_get_torrents(mocker):
    client = make_client(mocker, {'torrents': [TORRENT_ROW]})
    torrents = client.get_torrents()

    assert len(torrents) == 1
    t = torrents[0]
    assert t['hash'] == 'abc123'
    assert t['name'] == 'Test Torrent'
    assert t['category'] == 'movies'      # column 11, not an appended column
    assert t['total_size'] == 1024
    assert t['progress'] == 0.5
    assert t['ratio'] == 0.5
    assert t['upspeed'] == 1024
    assert t['dlspeed'] == 2048
    assert t['num_seeds'] == 5            # column 14: seeds connected
    assert t['num_peers'] == 10           # column 12: peers connected
    assert t['total_uploaded'] == 256     # column 6: uploaded bytes
    # No added-time, seeding-time or last-activity column exists.
    assert t['added_on'] == 0
    assert t['seeding_time'] == 0
    assert t['last_activity'] == 0


def test_short_row_is_guarded(mocker):
    # Shorter rows from other builds must not raise on the appended columns.
    row = TORRENT_ROW[:12]
    client = make_client(mocker, {'torrents': [row]})
    t = client.get_torrents()[0]
    assert t['category'] == 'movies'
    assert t['save_path'] == ''
    assert t['num_seeds'] == 0
    assert t['num_peers'] == 0
    assert t['total_uploaded'] == 256  # column 6 is inside the short row


@pytest.mark.parametrize(
    "status,progress,expected",
    [
        (129, 500, "downloading"),   # started + loaded
        (129, 1000, "seeding"),      # started + loaded, complete
        (128, 500, "stopped"),       # loaded but not started
        (0, 500, "stopped"),
        (131, 500, "checking"),      # started + checking
        (161, 500, "stopped"),       # paused (Endarr has no paused state)
        (193, 500, "queued"),         # started + queued
        (145, 500, "error"),          # started + error
        (16, 500, "error"),
    ],
)
def test_map_state(mocker, status, progress, expected):
    assert UTorrentClient._map_state(status, progress) == expected


def test_get_torrent_files(mocker):
    # Entries are [name, size, downloaded bytes, priority].
    client = make_client(mocker, {'files': [['a.mkv', 1024, 512, 2]]})
    files = client.get_torrent_files('abc123')
    assert files == [{'name': 'a.mkv', 'size': 1024, 'progress': 0.5}]


def test_delete_torrent(mocker):
    client = make_client(mocker, {})
    client.delete_torrent('abc123', delete_files=True)

    client._session.get.assert_called_with(
        'http://localhost:8080/gui/',
        params={'action': 'removedata', 'hash': 'abc123', 'token': 'abc123'},
        auth=('user', 'pass'),
        timeout=10
    )
