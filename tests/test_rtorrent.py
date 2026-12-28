import pytest

from client_payloads import rtorrent_file_rows, rtorrent_row
from services.rtorrent import RTorrentClient

# Row order per rTorrent's doc/xmlrpc.txt, as documented in
# client_payloads.rtorrent_row().
TORRENT_ROW = rtorrent_row()


def make_server(mocker, rows, last_active=[[1234569999]]):
    mock_server = mocker.patch('xmlrpc.client.ServerProxy')
    mock_instance = mock_server.return_value
    # First call is the field multicall, second is the last_active probe.
    mock_instance.d.multicall2.side_effect = [rows, last_active]
    return mock_instance


def test_get_torrents(mocker):
    make_server(mocker, [TORRENT_ROW])

    client = RTorrentClient('localhost', 80)
    torrents = client.get_torrents()

    assert len(torrents) == 1
    t = torrents[0]
    # The row carries rTorrent's uppercase d.hash; Endarr normalises to
    # lowercase to match the *Arr downloadId / pending_imports convention.
    assert t['hash'] == 'abc123'
    assert t['name'] == 'Test Torrent'
    assert t['save_path'] == '/downloads'
    assert t['total_size'] == 1024
    assert t['progress'] == 0.5           # completed_bytes / size_bytes
    assert t['added_on'] == 1234567890    # load_date, not the resume timestamp
    assert t['ratio'] == 0.5              # d.ratio is scaled by 1000
    assert t['seeding_time'] == 0         # no such command in rTorrent
    assert t['total_uploaded'] == 2048
    assert t['last_activity'] == 1234569999
    assert t['upspeed'] == 1024
    assert t['dlspeed'] == 0
    assert t['num_seeds'] == 5
    assert t['num_peers'] == 10
    assert t['category'] == 'movies'      # d.custom1, same as set_torrent_category


def test_last_active_unavailable(mocker):
    # Stock rTorrent faults on d.timestamp.last_active; that must not lose the
    # torrent list.
    make_server(mocker, [TORRENT_ROW], last_active=RuntimeError('fault'))
    client = RTorrentClient('localhost', 80)
    torrents = client.get_torrents()
    assert torrents[0]['last_activity'] == 0


@pytest.mark.parametrize(
    "row,expected",
    [
        ([*TORRENT_ROW[:6], 0, 0, *TORRENT_ROW[8:]], "stopped"),
        ([*TORRENT_ROW[:6], 1, 1, *TORRENT_ROW[8:]], "seeding"),
        ([*TORRENT_ROW[:6], 1, 0, *TORRENT_ROW[8:]], "downloading"),  # up.rate set
        ([*TORRENT_ROW[:6], 1, 0, 500, 0, 0, 0, *TORRENT_ROW[12:]], "stalled_download"),
    ],
)
def test_map_state(mocker, row, expected):
    make_server(mocker, [row])
    client = RTorrentClient('localhost', 80)
    assert client.get_torrents()[0]['state'] == expected


def test_map_state_tracker_error(mocker):
    row = [*TORRENT_ROW]
    row[14] = 'Tracker: [tracker.example.com] Announce failed'
    make_server(mocker, [row])
    client = RTorrentClient('localhost', 80)
    assert client.get_torrents()[0]['state'] == 'error'


def test_delete_torrent_always_erases(mocker):
    mock_instance = make_server(mocker, [])

    client = RTorrentClient('localhost', 80)
    client.delete_torrent('abc123', delete_files=False)

    # d.erase removes the item and never touches the data; stop+close would
    # leave the torrent in the client.
    mock_instance.d.erase.assert_called_once_with('abc123')
    assert not mock_instance.d.stop.called
    assert not mock_instance.d.close.called


def test_set_torrent_category(mocker):
    mock_instance = make_server(mocker, [])

    client = RTorrentClient('localhost', 80)
    client.set_torrent_category('abc123', 'movies')

    # Stock rTorrent's setter is d.custom1.set; d.set_custom1 does not exist.
    mock_instance.d.custom1.set.assert_called_once_with('abc123', 'movies')


def test_get_torrent_files(mocker):
    mock_instance = make_server(mocker, [])
    mock_instance.f.multicall.return_value = rtorrent_file_rows()

    client = RTorrentClient('localhost', 80)
    files = client.get_torrent_files('abc123')

    # The pattern argument is a string, not an integer.
    mock_instance.f.multicall.assert_called_once_with(
        'abc123', '', 'f.path=', 'f.size_bytes=', 'f.completed_chunks=', 'f.size_chunks='
    )
    assert files == [{'name': 'dir/file.mkv', 'size': 1024, 'progress': 0.5}]
