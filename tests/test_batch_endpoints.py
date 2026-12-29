def test_batch_import_success(api_client, db_session):
    from models.downloads import Download

    dl = Download(hash="to_import", name="Test Torrent", added_to_client_at=0)
    db_session.add(dl)
    db_session.commit()

    resp = api_client.post(
        "/api/v1/torrents/batch-import?apikey=test-key",
        json={"hashes": ["to_import"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["imported_count"] == 1
    assert data["failed_count"] == 0


def test_batch_import_missing(api_client):
    resp = api_client.post(
        "/api/v1/torrents/batch-import?apikey=test-key",
        json={"hashes": ["nonexistent"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["imported_count"] == 0
    assert data["failed_count"] == 1


def test_batch_import_partial(api_client, db_session):
    from models.downloads import Download

    dl = Download(hash="valid_import", name="Valid Torrent", added_to_client_at=0)
    db_session.add(dl)
    db_session.commit()

    resp = api_client.post(
        "/api/v1/torrents/batch-import?apikey=test-key",
        json={"hashes": ["valid_import", "missing_import"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["imported_count"] == 1
    assert data["failed_count"] == 1


def test_batch_blacklist_success(api_client, db_session):
    from models.downloads import Download

    dl = Download(hash="to_blacklist", name="Blocked Title", added_to_client_at=0)
    db_session.add(dl)
    db_session.commit()

    resp = api_client.post(
        "/api/v1/torrents/batch-blacklist?apikey=test-key",
        json={"hashes": ["to_blacklist"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["added_count"] == 1
    assert data["failed_count"] == 0


def test_batch_blacklist_missing(api_client):
    resp = api_client.post(
        "/api/v1/torrents/batch-blacklist?apikey=test-key",
        json={"hashes": ["nonexistent"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["added_count"] == 0
    assert data["failed_count"] == 1


def test_batch_blacklist_partial(api_client, db_session):
    from models.downloads import Download

    dl = Download(hash="valid_blacklist", name="Valid Title", added_to_client_at=0)
    db_session.add(dl)
    db_session.commit()

    resp = api_client.post(
        "/api/v1/torrents/batch-blacklist?apikey=test-key",
        json={"hashes": ["valid_blacklist", "missing_blacklist"]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["added_count"] == 1
    assert data["failed_count"] == 1


def test_blacklist_batch_delete_success(api_client, db_session):
    from models.blacklist import Blacklist

    entry = Blacklist(release_title="Title", reason="manual", source="user", blocked_at=0)
    db_session.add(entry)
    db_session.commit()
    entry_id = entry.id

    resp = api_client.delete(
        "/api/v1/blacklist/batch?apikey=test-key",
        json={"ids": [entry_id]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["deleted_count"] == 1
    assert data["failed_count"] == 0


def test_blacklist_batch_delete_missing(api_client):
    resp = api_client.delete(
        "/api/v1/blacklist/batch?apikey=test-key",
        json={"ids": [99999]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["deleted_count"] == 0
    assert data["failed_count"] == 1


def test_blacklist_batch_delete_partial(api_client, db_session):
    from models.blacklist import Blacklist

    entry = Blacklist(release_title="Title2", reason="manual", source="user", blocked_at=0)
    db_session.add(entry)
    db_session.commit()
    entry_id = entry.id

    resp = api_client.delete(
        "/api/v1/blacklist/batch?apikey=test-key",
        json={"ids": [entry_id, 99999]},
    )
    assert resp.status_code == 200
    data = resp.json
    assert data["deleted_count"] == 1
    assert data["failed_count"] == 1
