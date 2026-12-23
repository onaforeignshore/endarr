import time

from models.downloads import Download
from models.grabs import Grab


def test_claim_grab_success(api_client, db_session):
    now = time.time()
    grab = Grab(release_title="Test Movie 2024", arr_name="radarr", grabbed_at=now)
    db_session.add(grab)
    db_session.commit()

    old = Download(
        hash="old1",
        name="Test Movie 2024",
        grab_id=grab.id,
        added_to_client_at=now,
        import_completed_at=now,
    )
    new = Download(
        hash="new1",
        name="Test Movie 2024",
        ignored=True,
        added_to_client_at=now,
    )
    db_session.add_all([old, new])
    db_session.commit()

    resp = api_client.post("/api/v1/torrents/new1/claim-grab?apikey=test-key")
    assert resp.status_code == 200
    data = resp.json
    assert data["status"] == "ok"
    assert data["grab_id"] == grab.id

    new_row = db_session.query(Download).filter(Download.hash == "new1").first()
    old_row = db_session.query(Download).filter(Download.hash == "old1").first()
    assert new_row.ignored is False
    assert new_row.grab_id == grab.id
    assert old_row.grab_id is None


def test_claim_grab_refused_when_owner_active(api_client, db_session):
    now = time.time()
    grab = Grab(release_title="Test Movie 2024", arr_name="radarr", grabbed_at=now)
    db_session.add(grab)
    db_session.commit()

    old = Download(
        hash="old2",
        name="Test Movie 2024",
        grab_id=grab.id,
        added_to_client_at=now,
    )
    new = Download(
        hash="new2",
        name="Test Movie 2024",
        ignored=True,
        added_to_client_at=now,
    )
    db_session.add_all([old, new])
    db_session.commit()

    resp = api_client.post("/api/v1/torrents/new2/claim-grab?apikey=test-key")
    assert resp.status_code == 409
    new_row = db_session.query(Download).filter(Download.hash == "new2").first()
    assert new_row.ignored is True
    assert new_row.grab_id is None


def test_claim_grab_not_found(api_client, db_session):
    resp = api_client.post("/api/v1/torrents/missing/claim-grab?apikey=test-key")
    assert resp.status_code == 404


def test_claim_grab_not_ignored(api_client, db_session):
    now = time.time()
    dl = Download(hash="managed", name="Managed Torrent", ignored=False, added_to_client_at=now)
    db_session.add(dl)
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/managed/claim-grab?apikey=test-key")
    assert resp.status_code == 400
    assert "already managed" in resp.json.get("error", "")


def test_claim_grab_already_deleted(api_client, db_session):
    now = time.time()
    dl = Download(hash="deleted", name="Deleted Torrent", ignored=True, deleted_at=now, added_to_client_at=now)
    db_session.add(dl)
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/deleted/claim-grab?apikey=test-key")
    assert resp.status_code == 400
    assert "already deleted" in resp.json.get("error", "")


def test_claim_grab_no_matching_grab(api_client, db_session):
    now = time.time()
    dl = Download(hash="orphan", name="Orphan Torrent", ignored=True, added_to_client_at=now)
    db_session.add(dl)
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/orphan/claim-grab?apikey=test-key")
    assert resp.status_code == 404


def test_claim_grab_false_match(api_client, db_session):
    now = time.time()
    grab = Grab(release_title="Totally Different Movie 2024", arr_name="radarr", grabbed_at=now)
    db_session.add(grab)
    db_session.commit()
    old = Download(hash="oldfalse", name="Totally Different Movie 2024", grab_id=grab.id, added_to_client_at=now, import_completed_at=now)
    new = Download(hash="newfalse", name="Another Movie 2025", ignored=True, added_to_client_at=now)
    db_session.add_all([old, new])
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/newfalse/claim-grab?apikey=test-key")
    assert resp.status_code == 404


def test_claim_grab_owner_deleted(api_client, db_session):
    now = time.time()
    grab = Grab(release_title="Test Movie 2024", arr_name="radarr", grabbed_at=now)
    db_session.add(grab)
    db_session.commit()
    old = Download(hash="olddeleted", name="Test Movie 2024", grab_id=grab.id, added_to_client_at=now, deleted_at=now)
    new = Download(hash="newdeleted", name="Test Movie 2024", ignored=True, added_to_client_at=now)
    db_session.add_all([old, new])
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/newdeleted/claim-grab?apikey=test-key")
    assert resp.status_code == 200
    new_row = db_session.query(Download).filter(Download.hash == "newdeleted").first()
    old_row = db_session.query(Download).filter(Download.hash == "olddeleted").first()
    assert new_row.ignored is False
    assert new_row.grab_id == grab.id
    assert old_row.grab_id is None


def test_claim_grab_multiple_candidates(api_client, db_session):
    now = time.time()
    grab1 = Grab(release_title="Test Movie 2024", arr_name="radarr", grabbed_at=now)
    grab2 = Grab(release_title="Test Movie 2024", arr_name="sonarr", grabbed_at=now + 1)
    db_session.add_all([grab1, grab2])
    db_session.commit()
    old1 = Download(hash="oldm1", name="Test Movie 2024", grab_id=grab1.id, added_to_client_at=now, import_completed_at=now)
    old2 = Download(hash="oldm2", name="Test Movie 2024", grab_id=grab2.id, added_to_client_at=now, deleted_at=now)
    new = Download(hash="newm", name="Test Movie 2024", ignored=True, added_to_client_at=now)
    db_session.add_all([old1, old2, new])
    db_session.commit()
    resp = api_client.post("/api/v1/torrents/newm/claim-grab?apikey=test-key")
    assert resp.status_code == 409
    data = resp.json
    assert "candidates" in data
    assert len(data["candidates"]) == 2
    # Choosing the eligible grab succeeds.
    resp2 = api_client.post(
        "/api/v1/torrents/newm/claim-grab?apikey=test-key",
        json={"grab_id": grab2.id},
    )
    assert resp2.status_code == 200
    assert resp2.json["grab_id"] == grab2.id


def test_claim_grab_arr_queue_fallback(api_client, db_session, mocker):
    from app import app as real_app
    import app as app_module

    app_module._arr_queue_cache.clear()
    mock_client = mocker.Mock()
    mock_client.base_url = "http://radarr"
    mock_client.get_queue.return_value = [
        {"title": "Fallback Movie 2024 1080p WEB"},
    ]
    real_app.config["ARR_CLIENTS"] = {"radarr": mock_client}
    real_app.config["ARR_CLIENT_NAMES"] = {"radarr": "radarr"}

    now = time.time()
    new = Download(
        hash="newfb",
        name="Fallback Movie 2024",
        ignored=True,
        added_to_client_at=now,
    )
    db_session.add(new)
    db_session.commit()

    resp = api_client.post(
        "/api/v1/torrents/newfb/claim-grab?apikey=test-key",
        json={"category": "radarr"},
    )
    assert resp.status_code == 409
    data = resp.json
    assert data["candidates"]
    assert "Fallback Movie 2024" in data["candidates"][0]["release_title"]

    grab_id = data["candidates"][0]["id"]
    assert isinstance(grab_id, str)
    resp2 = api_client.post(
        "/api/v1/torrents/newfb/claim-grab?apikey=test-key",
        json={"category": "radarr", "grab_id": grab_id},
    )
    assert resp2.status_code == 200
    assert isinstance(resp2.json["grab_id"], int)


def test_claim_grab_arr_queue_category_picks_client(api_client, db_session, mocker):
    from app import app as real_app
    import app as app_module

    app_module._arr_queue_cache.clear()
    class RadarrFake:
        def __init__(self):
            self.base_url = "http://radarr"
            self.called = False
        def get_queue(self):
            self.called = True
            return []

    class SonarrFake:
        def __init__(self):
            self.base_url = "http://sonarr"
            self.called = False
        def get_queue(self):
            self.called = True
            return [{"title": "Show S01E01 1080p"}]

    radarr_client = RadarrFake()
    sonarr_client = SonarrFake()
    real_app.config["ARR_CLIENTS"] = {
        "radarr": radarr_client,
        "sonarr": sonarr_client,
    }
    real_app.config["ARR_CLIENT_NAMES"] = {
        "radarr": "radarr",
        "sonarr": "sonarr",
    }

    now = time.time()
    new = Download(
        hash="newcat",
        name="Show S01E01",
        ignored=True,
        added_to_client_at=now,
    )
    db_session.add(new)
    db_session.commit()

    # Category points to sonarr, so radarr queue is not queried.
    resp = api_client.post(
        "/api/v1/torrents/newcat/claim-grab?apikey=test-key",
        json={"category": "sonarr"},
    )
    assert resp.status_code == 409
    assert resp.json["candidates"]
    assert not radarr_client.called
    assert sonarr_client.called