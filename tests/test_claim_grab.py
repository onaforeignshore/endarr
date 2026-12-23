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