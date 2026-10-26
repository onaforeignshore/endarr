import pytest
from services.transmission import TransmissionClient


def make_torrent(mocker, **overrides):
    """A torrent mock carrying only the properties transmission-rpc 7 has."""
    torrent = mocker.Mock()
    torrent.hashString = 'abc123'
    torrent.name = 'Test Torrent'
    torrent.download_dir = '/downloads'
    torrent.total_size = 1024
    torrent.added_date = mocker.Mock()
    torrent.added_date.timestamp.return_value = 1234567890
    torrent.progress = 50.0
    torrent.status = 'downloading'
    torrent.ratio = 0.5
    # transmission-rpc 7 exposes seconds_seeding, not the old seeding_time.
    torrent.seconds_seeding = 3600
    torrent.rate_upload = 1024
    torrent.rate_download = 2048
    # Transmission has no connected-seed count; peers_sending_to_us stands in.
    torrent.peers_sending_to_us = 5
    torrent.peers_connected = 10
    torrent.uploaded_ever = 2048
    torrent.labels = []
    # A plain string; unset, the Mock's auto-attribute would read as an error.
    torrent.error_string = ''
    for name, value in overrides.items():
        setattr(torrent, name, value)
    return torrent


def make_client(mocker, torrents):
    mock_client = mocker.patch('transmission_rpc.Client')
    mock_instance = mock_client.return_value
    mock_instance.get_torrents.return_value = torrents
    return TransmissionClient('localhost', 9091)


def test_get_torrents(mocker):
    client = make_client(mocker, [make_torrent(mocker)])
    torrents = client.get_torrents()

    assert len(torrents) == 1
    t = torrents[0]
    assert t['hash'] == 'abc123'
    assert t['name'] == 'Test Torrent'
    assert t['progress'] == 0.5
    assert t['save_path'] == '/downloads'
    assert t['seeding_time'] == 3600
    assert t['total_uploaded'] == 2048
    assert t['num_seeds'] == 5
    assert t['num_peers'] == 10
    assert t['state'] == 'downloading'


def test_last_activity(mocker):
    activity = mocker.Mock()
    activity.timestamp.return_value = 1234569999
    client = make_client(mocker, [make_torrent(mocker, activity_date=activity)])
    assert client.get_torrents()[0]['last_activity'] == 1234569999


def test_no_activity_date(mocker):
    client = make_client(mocker, [make_torrent(mocker, activity_date=None)])
    assert client.get_torrents()[0]['last_activity'] == 0


@pytest.mark.parametrize(
    "status,expected",
    [
        ("stopped", "stopped"),
        ("checking", "checking"),
        ("downloading", "downloading"),
        ("seeding", "seeding"),
        ("seed pending", "seeding"),
        ("download pending", "downloading"),
        ("something else", "unknown"),
    ],
)
def test_map_state(status, expected):
    assert TransmissionClient._map_state(status) == expected


def test_delete_torrent(mocker):
    mock_client = mocker.patch('transmission_rpc.Client')
    mock_instance = mock_client.return_value

    client = TransmissionClient('localhost', 9091)
    client.delete_torrent('abc123', delete_files=True)

    mock_instance.remove_torrent.assert_called_once_with(ids=['abc123'], delete_data=True)


def test_get_torrent_files(mocker):
    mock_client = mocker.patch('transmission_rpc.Client')
    mock_instance = mock_client.return_value
    mock_instance.get_torrent_files.return_value = {
        'abc123': [
            {'name': 'file1.mkv', 'length': 1024, 'bytes_completed': 512},
            {'name': 'file2.nfo', 'length': 256, 'bytes_completed': 256}
        ]
    }

    client = TransmissionClient('localhost', 9091)
    files = client.get_torrent_files('abc123')

    assert len(files) == 2
    assert files[0]['name'] == 'file1.mkv'
    assert files[0]['progress'] == 0.5
    assert files[1]['progress'] == 1.0


def test_error_string_maps_to_error_state(mocker):
    # Transmission reports failures through error_string; the status itself
    # stays downloading/seeding/stopped, so only error_string can surface
    # the canonical error state the watchdog's error handling keys off.
    client = make_client(
        mocker,
        [make_torrent(mocker, error_string='Error: connection refused by tracker')],
    )
    assert client.get_torrents()[0]['state'] == 'error'


def test_clean_torrent_keeps_status_state(mocker):
    client = make_client(mocker, [make_torrent(mocker, status='seeding')])
    assert client.get_torrents()[0]['state'] == 'seeding'
