import pytest

from client_payloads import transmission_file_map, transmission_torrent
from services.transmission import TransmissionClient


def make_torrent(mocker, **overrides):
    """A torrent mock carrying only the properties transmission-rpc 7 has."""
    return transmission_torrent(mocker, **overrides)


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
    mock_instance.get_torrent_files.return_value = transmission_file_map()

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
