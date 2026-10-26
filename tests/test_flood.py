import time

from services.flood import FloodClient


def flood_payload(**overrides):
    """One torrent exactly as Flood's GET /api/torrents returns it.

    Shape: {id, torrents: {<hash>: TorrentProperties}} with camelCase keys
    (flood: shared/types/Torrent.ts).
    """
    torrent = {
        'hash': 'ABC123',
        'name': 'Test Torrent',
        'directory': '/downloads',
        'sizeBytes': 1024,
        'dateAdded': 1234567890,
        'dateActive': 1234569999,
        'percentComplete': 50.0,
        'status': ['downloading'],
        'ratio': 0.5,
        'upTotal': 2048,
        'upRate': 1024,
        'downRate': 2048,
        'seedsConnected': 5,
        'peersConnected': 10,
        'tags': ['movies'],
    }
    torrent.update(overrides)
    return {'id': 0, 'torrents': {torrent['hash']: torrent}}


def make_client(mocker, payload):
    mock_session = mocker.patch('requests.Session')
    mock_instance = mock_session.return_value
    mock_instance.post.return_value.raise_for_status.return_value = None
    mock_instance.request.return_value.json.return_value = payload
    return FloodClient('localhost', 3000, 'user', 'pass')


def test_get_torrents(mocker):
    client = make_client(mocker, flood_payload())
    torrents = client.get_torrents()

    assert len(torrents) == 1
    t = torrents[0]
    assert t['hash'] == 'ABC123'
    assert t['name'] == 'Test Torrent'
    assert t['category'] == 'movies'
    assert t['save_path'] == '/downloads'
    assert t['total_size'] == 1024
    assert t['progress'] == 0.5
    assert t['state'] == 'downloading'
    assert t['ratio'] == 0.5
    assert t['total_uploaded'] == 2048
    assert t['upspeed'] == 1024
    assert t['dlspeed'] == 2048
    assert t['num_seeds'] == 5
    assert t['num_peers'] == 10
    assert t['tags'] == ['movies']


def test_last_activity_comes_from_date_active(mocker):
    client = make_client(mocker, flood_payload())
    assert client.get_torrents()[0]['last_activity'] == 1234569999


def test_last_activity_active_now_maps_to_now(mocker):
    # dateActive is -1 while the torrent is active right now.
    client = make_client(mocker, flood_payload(dateActive=-1))
    before = time.time()
    last_activity = client.get_torrents()[0]['last_activity']
    after = time.time()
    assert before <= last_activity <= after


def test_last_activity_unavailable_stays_zero(mocker):
    # dateActive is 0 when the backend has no data: idle stays off.
    client = make_client(mocker, flood_payload(dateActive=0))
    assert client.get_torrents()[0]['last_activity'] == 0


def test_seeding_time_is_zero(mocker):
    # Flood exposes no seeding-time property, so 'time' cannot fire here.
    client = make_client(mocker, flood_payload())
    assert client.get_torrents()[0]['seeding_time'] == 0


def test_stalled_download(mocker):
    client = make_client(mocker, flood_payload(percentComplete=40.0, downRate=0))
    assert client.get_torrents()[0]['state'] == 'stalled_download'


def test_status_modifier_is_skipped(mocker):
    # Flood's status array can carry active/inactive next to the real state.
    client = make_client(mocker, flood_payload(status=['active', 'seeding']))
    assert client.get_torrents()[0]['state'] == 'seeding'


def test_unexpected_payload_returns_empty(mocker):
    client = make_client(mocker, {'unexpected': True})
    assert client.get_torrents() == []


def test_get_torrent_files(mocker):
    client = make_client(mocker, [{
        'path': 'Season 1/Episode.mkv',
        'sizeBytes': 512,
        'percentComplete': 100.0,
    }])
    files = client.get_torrent_files('ABC123')

    assert files == [{
        'name': 'Season 1/Episode.mkv',
        'size': 512,
        'progress': 1.0,
    }]


def test_delete_torrent(mocker):
    client = make_client(mocker, None)
    client.delete_torrent('abc123', delete_files=True)

    client._session.request.assert_called_with(
        'POST',
        'http://localhost:3000/api/torrents/delete',
        json={'hashes': ['abc123'], 'deleteData': True},
        timeout=10
    )


def test_set_torrent_category(mocker):
    client = make_client(mocker, None)
    client.set_torrent_category('abc123', 'movies')

    client._session.request.assert_called_with(
        'PATCH',
        'http://localhost:3000/api/torrents/tags',
        json={'hashes': ['abc123'], 'tags': ['movies']},
        timeout=10
    )
