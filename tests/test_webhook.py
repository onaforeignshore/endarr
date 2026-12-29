import time

import pytest
from models.blacklist import Blacklist
from models.downloads import Download
from models.grabs import Grab


@pytest.fixture
def client(app, db_session, mocker, temp_config_file):
    app.config["ENDARR_CONFIG"] = {"webhook_key": "testkey"}
    # Use the temporary config file created by temp_config_file fixture
    import os
    os.environ["ENDARR_CONFIG_PATH"] = temp_config_file
    # Mock download client instances
    mock_download = mocker.Mock()
    app.config["CLIENT_INSTANCES_BY_NAME"] = {"qb_1": mock_download}
    app.config["CLIENT_INSTANCES"] = [mock_download]
    # Replace SessionLocal with db_session fixture
    mocker.patch("webhook.arr_handler.SessionLocal", return_value=db_session)
    return app.test_client()


def test_webhook_no_apikey(client):
    resp = client.post("/arr", json={"eventType": "Test"})
    assert resp.status_code == 401


def test_webhook_invalid_apikey(client):
    resp = client.post("/arr?apikey=wrong", json={"eventType": "Test"})
    assert resp.status_code == 401


def test_webhook_test_event(client):
    resp = client.post("/arr?apikey=testkey", json={"eventType": "Test", "movie": {"id": 1}})
    assert resp.status_code == 200
    assert resp.json == {"status": "ignored"}


def test_webhook_grab_radarr(client, db_session):
    # Field locations per Radarr's WebhookGrabPayload/WebhookRelease on
    # develop: release.releaseTitle, release.quality (a NAME string),
    # release.indexer, release.size - nothing at the payload root.
    payload = {
        "eventType": "Grab",
        "movie": {"id": 123, "title": "Test Movie"},
        "release": {
            "releaseTitle": "Test.Movie.2024.1080p",
            "quality": "WEBDL-1080p",
            "indexer": "NZBgeek",
            "size": 123456,
        },
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    assert resp.json == {"status": "grabbed"}
    # Check database
    grab = db_session.query(Grab).first()
    assert grab.release_title == "Test.Movie.2024.1080p"
    assert grab.arr_name == "radarr"
    assert grab.indexer == "NZBgeek"
    assert grab.quality == "WEBDL-1080p"
    assert grab.size == 123456


def test_webhook_grab_lidarr_uses_artist_id(client, db_session):
    # Lidarr's Grab payload has an `albums` array (never `album`) and its
    # media id matches what its Download event reports: the artist id.
    payload = {
        "eventType": "Grab",
        "artist": {"id": 7, "name": "Test Artist"},
        "albums": [{"id": 456, "title": "Test Album"}],
        "release": {"releaseTitle": "Test.Artist.Album.FLAC", "quality": "FLAC"},
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    grab = db_session.query(Grab).first()
    assert grab.arr_name == "lidarr"
    assert grab.media_id == "7"
    assert grab.quality == "FLAC"


def test_webhook_grab_blacklisted(client, db_session):
    # Insert blacklist
    blacklist = Blacklist(release_title="Test.Movie.2024.1080p", reason="test", blocked_at=123)
    db_session.add(blacklist)
    db_session.commit()
    payload = {
        "eventType": "Grab",
        "movie": {"id": 123},
        "release": {"releaseTitle": "Test.Movie.2024.1080p"}
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    assert resp.json == {"status": "blacklisted"}


def test_webhook_grab_blacklisted_truncated_title(client, db_session):
    """A blacklisted full release title also blocks a truncated *Arr title."""
    blacklist = Blacklist(release_title="Married.at.First.Sight.S14E05.Its.Not.a.Shore.Thing.720p.WEB.h264-KOMPOST[TGx]", reason="test", blocked_at=123)
    db_session.add(blacklist)
    db_session.commit()
    payload = {
        "eventType": "Grab",
        "movie": {"id": 123},
        "release": {"releaseTitle": "Married.at.First.Sight.S14E05.Its.Not.a.Shore.Thing.720p.WEB.h264..."}
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    assert resp.json == {"status": "blacklisted"}


def test_webhook_download(client, db_session, mocker):
    """Test Download event marks import_completed_at."""
    # Insert a download
    dl = Download(hash='abc123', grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()

    payload = {
        'eventType': 'Download',
        'downloadId': 'abc123',
        'movie': {'id': 1},
        'isUpgrade': False
    }
    resp = client.post('/arr?apikey=testkey', json=payload)
    assert resp.status_code == 200
    assert resp.json == {'status': 'ok'}

    # Re‑query to get updated state
    updated_dl = db_session.query(Download).filter_by(hash='abc123').first()
    assert updated_dl.import_completed_at is not None


def test_webhook_grab_blacklisted_rejects_release(client, db_session, mocker):
    """Test that a blacklisted grab triggers rejection via ArrClient."""
    # Insert blacklist entry
    blacklist = Blacklist(
        release_title='Blacklisted.Movie.2024.1080p',
        reason='test',
        blocked_at=123
    )
    db_session.add(blacklist)
    db_session.commit()

    # Mock ArrClient reject_release method
    mock_arr_client = mocker.Mock()
    mock_arr_client.reject_release.return_value = True
    client.application.config['ENDARR_CONFIG'] = {'webhook_key': 'testkey', 'arrs': [{'id': 'radarr', 'type': 'radarr', 'enabled': True}]}
    client.application.config['ARR_CLIENTS'] = {'radarr': mock_arr_client}

    payload = {
        'eventType': 'Grab',
        'movie': {'id': 123, 'title': 'Blacklisted Movie'},
        'release': {'releaseTitle': 'Blacklisted.Movie.2024.1080p', 'quality': 'WEBDL-1080p', 'indexer': 'NZBgeek'},
        'downloadId': 'ABCDEF123456',
    }
    resp = client.post('/arr?apikey=testkey', json=payload)
    assert resp.status_code == 200
    assert resp.json == {'status': 'blacklisted'}

    # Verify reject_release was called with the webhook's downloadId, which
    # the queue-blocklist path matches on.
    mock_arr_client.reject_release.assert_called_once_with(
        'Blacklisted.Movie.2024.1080p',
        reason='Blacklisted: test',
        download_id='ABCDEF123456',
    )


def test_webhook_download_upgrade_delete_immediate(client, db_session, mocker):
    import time

    # Old download with a grab
    old_grab = Grab(
        release_title='Old Movie',
        arr_name='radarr',
        media_id='123',
        media_type='movie',
        grabbed_at=time.time()
    )
    db_session.add(old_grab)
    db_session.commit()

    old_dl = Download(
        hash='old123',
        grab_id=old_grab.id,
        ignored=False,
        category='movies',
        client_id='qb_1'
    )
    db_session.add(old_dl)
    db_session.commit()

    # New download – different grab
    new_grab = Grab(
        release_title='New Movie',
        arr_name='radarr',
        media_id='123',
        media_type='movie',
        grabbed_at=time.time()
    )
    db_session.add(new_grab)
    db_session.commit()

    new_dl = Download(
        hash='new456',
        grab_id=new_grab.id,
        ignored=False,
        client_id='qb_1'
    )
    db_session.add(new_dl)
    db_session.commit()

    # Mock policy
    policy = {'upgrade_action': 'delete_immediate', 'upgrade_category': 'upgraded'}
    mocker.patch('webhook.arr_handler.get_policy_for_torrent', return_value=policy)

    # The client fixture already sets CLIENT_INSTANCES_BY_NAME with qb_1
    mock_download = client.application.config['CLIENT_INSTANCES_BY_NAME']['qb_1']

    payload = {
        'eventType': 'Download',
        'downloadId': 'new456',
        'movie': {'id': 123},
        'isUpgrade': True
    }
    resp = client.post('/arr?apikey=testkey', json=payload)
    assert resp.status_code == 200

    mock_download.delete_torrent.assert_called_once_with('old123', delete_files=True)

    updated_old = db_session.query(Download).filter_by(hash='old123').first()
    assert updated_old.deleted_at is not None
    assert updated_old.delete_reason == 'upgraded'

def test_duplicate_grab_within_60_seconds_ignored(api_client, db_session):
    """Second identical grab within 60 seconds should be ignored."""
    payload = {
        "eventType": "Grab",
        "movie": {"id": 999, "title": "Duplicate Test"},
        "release": {"releaseTitle": "Duplicate.Release.2024"},
    }
    # First grab
    resp1 = api_client.post("/arr?apikey=test-key", json=payload)
    assert resp1.status_code == 200
    assert resp1.json == {"status": "grabbed"}

    # Second grab (same payload, same media_id)
    resp2 = api_client.post("/arr?apikey=test-key", json=payload)
    assert resp2.status_code == 200
    assert resp2.json == {"status": "duplicate"}

    # Only one grab record in DB
    assert db_session.query(Grab).count() == 1
def test_download_unmonitor_radarr_called_when_flag_set(client, db_session, mocker):
    dl = Download(hash="radarr_um", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    mock_arr.unmonitor_media.return_value = True
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": True},
        "arrs": [{"id": "radarr_1", "type": "radarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"radarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "radarr_um", "movie": {"id": 5}, "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_called_once_with("movie", 5)


def test_download_unmonitor_radarr_not_called_when_flag_unset(client, db_session, mocker):
    dl = Download(hash="radarr_um2", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": False},
        "arrs": [{"id": "radarr_1", "type": "radarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"radarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "radarr_um2", "movie": {"id": 5}, "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_not_called()


def test_download_unmonitor_sonarr_called_when_flag_set(client, db_session, mocker):
    dl = Download(hash="sonarr_um", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    mock_arr.unmonitor_media.return_value = True
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": True},
        "arrs": [{"id": "sonarr_1", "type": "sonarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"sonarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "sonarr_um", "series": {"id": 7},
               "episodes": [{"id": 10}, {"id": 11}], "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_called_once_with("episode", [10, 11])


def test_download_unmonitor_sonarr_not_called_when_flag_unset(client, db_session, mocker):
    dl = Download(hash="sonarr_um2", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": False},
        "arrs": [{"id": "sonarr_1", "type": "sonarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"sonarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "sonarr_um2", "series": {"id": 7},
               "episodes": [{"id": 10}], "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_not_called()


def test_download_unmonitor_lidarr_called_when_flag_set(client, db_session, mocker):
    dl = Download(hash="lidarr_um", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    mock_arr.unmonitor_media.return_value = True
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": True},
        "arrs": [{"id": "lidarr_1", "type": "lidarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"lidarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "lidarr_um", "artist": {"id": 3},
               "album": {"id": 9}, "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_called_once_with("album", 9)


def test_download_unmonitor_lidarr_not_called_when_flag_unset(client, db_session, mocker):
    dl = Download(hash="lidarr_um2", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()
    mock_arr = mocker.Mock()
    client.application.config["ENDARR_CONFIG"] = {
        "webhook_key": "testkey",
        "defaults": {"unmonitor_on_import": False},
        "arrs": [{"id": "lidarr_1", "type": "lidarr", "enabled": True}],
        "categories": {},
        "arrs_overrides": {"deletion": []},
    }
    client.application.config["ARR_CLIENTS"] = {"lidarr_1": mock_arr}
    payload = {"eventType": "Download", "downloadId": "lidarr_um2", "artist": {"id": 3},
               "album": {"id": 9}, "isUpgrade": False}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_arr.unmonitor_media.assert_not_called()


def test_webhook_grab_triggers_watchdog_scan(client, db_session, mocker):
    mock_watchdog = mocker.Mock()
    mock_watchdog.client_id = None
    mock_watchdog.name = "w1"

    class SyncThread:
        def __init__(self, target=None, args=(), daemon=None):
            self.target = target
            self.args = args or ()

        def start(self):
            if self.target:
                self.target(*self.args)

    mocker.patch("webhook.arr_handler.threading.Thread", SyncThread)
    client.application.config["WATCHDOGS"] = [mock_watchdog]

    payload = {
        "eventType": "Grab",
        "movie": {"id": 123, "title": "Test Movie"},
        "release": {"releaseTitle": "Test.Movie.2024.1080p", "quality": "WEBDL-1080p"},
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_watchdog._cycle.assert_called_once()


def test_webhook_download_triggers_watchdog_scan(client, db_session, mocker):
    mock_watchdog = mocker.Mock()
    mock_watchdog.client_id = None
    mock_watchdog.name = "w1"

    class SyncThread:
        def __init__(self, target=None, args=(), daemon=None):
            self.target = target
            self.args = args or ()

        def start(self):
            if self.target:
                self.target(*self.args)

    mocker.patch("webhook.arr_handler.threading.Thread", SyncThread)
    client.application.config["WATCHDOGS"] = [mock_watchdog]

    dl = Download(hash="abc123", grab_id=None, ignored=False)
    db_session.add(dl)
    db_session.commit()

    payload = {"eventType": "Download", "downloadId": "abc123", "movie": {"id": 1}}
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_watchdog._cycle.assert_called_once()


def test_webhook_scan_skips_when_scan_in_progress(client, db_session, mocker):
    import threading
    from services.watchdog import Watchdog

    mock_download = mocker.Mock()
    watchdog = Watchdog({}, mock_download, {}, check_interval=1)
    watchdog._scan_lock.acquire()
    try:
        class SyncThread:
            def __init__(self, target=None, args=(), daemon=None):
                self.target = target
                self.args = args or ()

            def start(self):
                if self.target:
                    self.target(*self.args)

        mocker.patch("webhook.arr_handler.threading.Thread", SyncThread)
        client.application.config["WATCHDOGS"] = [watchdog]
        impl = mocker.patch.object(watchdog, "_cycle_impl")

        payload = {
            "eventType": "Grab",
            "movie": {"id": 123, "title": "Test Movie"},
            "release": {"releaseTitle": "Test.Movie.2024.1080p", "quality": "WEBDL-1080p"},
        }
        resp = client.post("/arr?apikey=testkey", json=payload)
        assert resp.status_code == 200
        impl.assert_not_called()
    finally:
        watchdog._scan_lock.release()


def test_webhook_scan_disabled_by_config(client, db_session, mocker):
    mock_watchdog = mocker.Mock()
    mock_watchdog.client_id = None
    mock_watchdog.name = "w1"

    class SyncThread:
        def __init__(self, target=None, args=(), daemon=None):
            self.target = target
            self.args = args or ()

        def start(self):
            if self.target:
                self.target(*self.args)

    mocker.patch("webhook.arr_handler.threading.Thread", SyncThread)
    client.application.config["WATCHDOGS"] = [mock_watchdog]
    client.application.config["ENDARR_CONFIG"] = {"webhook_key": "testkey", "webhook_driven_scans": False}

    payload = {
        "eventType": "Grab",
        "movie": {"id": 123, "title": "Test Movie"},
        "release": {"releaseTitle": "Test.Movie.2024.1080p", "quality": "WEBDL-1080p"},
    }
    resp = client.post("/arr?apikey=testkey", json=payload)
    assert resp.status_code == 200
    mock_watchdog._cycle.assert_not_called()
