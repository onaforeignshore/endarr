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