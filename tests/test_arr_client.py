import pytest

from services.arr_client import LidarrClient, RadarrClient, SonarrClient


def make_response(mocker, json_data=None):
    resp = mocker.Mock()
    resp.status_code = 200
    resp.json.return_value = json_data
    resp.raise_for_status.return_value = None
    return resp


@pytest.fixture
def sonarr(mocker):
    client = SonarrClient('http://sonarr:8989', 'key')
    mocker.patch.object(client.session, 'request')
    mocker.patch.object(client.session, 'delete')
    return client


def test_reject_release_blocklists_queue_item(sonarr, mocker):
    # The queue item is matched on the webhook's downloadId; the blocklist
    # call is DELETE /queue/{id}?blocklist=true&skipRedownload=true, the
    # Servarr API's real blocklist path (QueueController.RemoveAction).
    sonarr.session.request.return_value = make_response(mocker, {
        'records': [
            {'id': 1, 'downloadId': 'OTHER'},
            {'id': 55, 'downloadId': 'ABC123'},
        ],
    })

    ok = sonarr.reject_release('Some.Release', reason='Blacklisted: test', download_id='abc123')

    assert ok is True
    sonarr.session.delete.assert_called_once_with(
        'http://sonarr:8989/api/v3/queue/55',
        params={'blocklist': 'true', 'skipRedownload': 'true'},
        timeout=30,
    )


def test_reject_release_without_download_id(sonarr):
    ok = sonarr.reject_release('Some.Release')
    assert ok is False
    sonarr.session.request.assert_not_called()
    sonarr.session.delete.assert_not_called()


def test_reject_release_not_in_queue(sonarr, mocker):
    sonarr.session.request.return_value = make_response(mocker, {'records': []})
    ok = sonarr.reject_release('Some.Release', download_id='missing')
    assert ok is False
    sonarr.session.delete.assert_not_called()


def test_reject_release_never_touches_release_push(sonarr, mocker):
    # POST /release/push is a download-push API: a valid push makes the
    # *Arr DOWNLOAD the release. Rejection must never call it.
    sonarr.session.request.return_value = make_response(mocker, {'records': []})
    sonarr.reject_release('Some.Release', download_id='x')
    for call in sonarr.session.request.call_args_list:
        assert '/release/push' not in str(call)


def test_reject_release_v5_uses_v5_params(mocker):
    client = SonarrClient('http://sonarr:8989', 'key', api_version='v5')
    mocker.patch.object(client.session, 'request')
    mocker.patch.object(client.session, 'delete')
    client.session.request.return_value = make_response(mocker, {
        'records': [{'id': 7, 'downloadId': 'XYZ'}],
    })
    ok = client.reject_release('Some.Release', download_id='xyz')
    assert ok is True
    client.session.delete.assert_called_once_with(
        'http://sonarr:8989/api/v5/queue/7',
        params={'removalMethod': 'RemoveFromClient', 'blocklistMethod': 'BlocklistOnly'},
        timeout=30,
    )


@pytest.mark.parametrize('client_cls, param', [
    (SonarrClient, 'includeUnknownSeriesItems'),
    (RadarrClient, 'includeUnknownMovieItems'),
    (LidarrClient, 'includeUnknownArtistItems'),
])
def test_get_queue_uses_real_param_names(mocker, client_cls, param):
    client = client_cls('http://arr:8989', 'key')
    mocker.patch.object(client.session, 'request')
    client.session.request.return_value = make_response(mocker, {'records': [{'id': 1}]})

    records = client.get_queue()

    assert records == [{'id': 1}]
    _, kwargs = client.session.request.call_args
    params = kwargs['params']
    assert params[param] == 'true'
    assert 'includeUnknown' not in params
    assert params['pageSize'] == 200


def test_find_queue_record_includes_unknown_param(sonarr, mocker):
    # _find_queue_record must pass the app-specific includeUnknown*Items param
    # (matching get_queue), so unmatched (unknown) queue items are reachable.
    sonarr.session.request.return_value = make_response(mocker, {
        "records": [{"id": 7, "downloadId": "abc123"}],
    })
    ok = sonarr.reject_release("Some.Release", download_id="abc123")
    assert ok is True
    _, kwargs = sonarr.session.request.call_args
    params = kwargs["params"]
    assert params.get("includeUnknownSeriesItems") == "true"
