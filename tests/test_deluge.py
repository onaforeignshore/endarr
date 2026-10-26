import pytest

from services.deluge import DelugeClient


@pytest.fixture
def mock_deluge_client(mocker):
    """Mock the _connect method of DelugeClient to return a MagicMock."""
    mock_connection = mocker.MagicMock()
    mocker.patch.object(DelugeClient, '_connect', return_value=mock_connection)
    return mock_connection


def make_status(**overrides):
    """Torrent status with the keys Deluge's core supplies.

    deluge-client is used with its default decode_utf8=False, so keys and
    string values arrive as bytes.
    """
    status = {
        b'hash': b'abc123',
        b'name': b'Test Torrent',
        b'save_path': b'/downloads',
        b'total_size': 1024,
        b'time_added': 1234567890,
        b'progress': 50.0,
        b'state': b'Downloading',
        b'ratio': 0.5,
        b'seeding_time': 3600,
        b'upload_payload_rate': 1024,
        b'download_payload_rate': 2048,
        b'num_seeds': 5,
        b'num_peers': 10,
        b'label': b'movies',
        b'time_since_transfer': 60,
    }
    status.update(overrides)
    return status


def test_get_torrents(mock_deluge_client):
    mock_deluge_client.call.return_value = {b'abc123': make_status()}

    client = DelugeClient('localhost', 58846, 'user', 'pass')
    torrents = client.get_torrents()

    assert len(torrents) == 1
    t = torrents[0]
    assert t['hash'] == b'abc123'
    assert t['name'] == 'Test Torrent'
    assert t['category'] == 'movies'
    assert t['save_path'] == '/downloads'
    assert t['progress'] == 0.5
    assert t['seeding_time'] == 3600
    assert t['num_seeds'] == 5
    assert t['num_peers'] == 10
    assert t['state'] == 'downloading'


def test_last_activity_from_time_since_transfer(mock_deluge_client):
    import time
    mock_deluge_client.call.return_value = {b'abc123': make_status()}

    before = time.time()
    last_activity = DelugeClient('localhost', 58846, 'user', 'pass').get_torrents()[0]['last_activity']
    after = time.time()

    assert before - 61 <= last_activity <= after - 59


def test_last_activity_never_transferred_stays_zero(mock_deluge_client):
    # Deluge reports -1 when a torrent has never transferred anything; that
    # must not become a timestamp in the future.
    status = make_status()
    status[b'time_since_transfer'] = -1
    mock_deluge_client.call.return_value = {b'abc123': status}

    client = DelugeClient('localhost', 58846, 'user', 'pass')
    assert client.get_torrents()[0]['last_activity'] == 0


def test_label_plugin_disabled_falls_back(mock_deluge_client):
    # 'label' comes from the Label plugin; Deluge faults the whole call for an
    # unknown key, so the client retries without it.
    without_label = {k: v for k, v in make_status().items() if k != b'label'}
    mock_deluge_client.call.side_effect = [
        Exception('label'),
        {b'abc123': without_label},
    ]

    client = DelugeClient('localhost', 58846, 'user', 'pass')
    torrents = client.get_torrents()

    assert len(torrents) == 1
    assert torrents[0]['category'] == ''
    second_keys = mock_deluge_client.call.call_args_list[1][0][2]
    assert 'label' not in second_keys


def test_get_torrent_files(mock_deluge_client):
    # 'files' carries no progress; Deluge reports file_progress separately as
    # a list of 0.0-1.0 fractions.
    mock_deluge_client.call.return_value = {
        b'files': [
            {b'index': 0, b'path': b'Season 1/Episode.mkv', b'size': 1024, b'offset': 0},
            {b'index': 1, b'path': b'Season 1/Episode.nfo', b'size': 256, b'offset': 1024},
        ],
        b'file_progress': [0.5, 1.0],
    }

    client = DelugeClient('localhost', 58846, 'user', 'pass')
    files = client.get_torrent_files('abc123')

    assert files == [
        {'name': 'Season 1/Episode.mkv', 'size': 1024, 'progress': 0.5},
        {'name': 'Season 1/Episode.nfo', 'size': 256, 'progress': 1.0},
    ]


def test_delete_torrent(mock_deluge_client):
    client = DelugeClient('localhost', 58846, 'user', 'pass')
    client.delete_torrent('abc123', delete_files=True)

    mock_deluge_client.call.assert_called_with('core.remove_torrent', 'abc123', True)


def test_set_torrent_category(mock_deluge_client):
    client = DelugeClient('localhost', 58846, 'user', 'pass')
    client.set_torrent_category('abc123', 'movies')

    # Labels are the Label plugin's: there is no core.set_torrent_label.
    mock_deluge_client.call.assert_called_with('label.set_torrent', 'abc123', 'movies')
