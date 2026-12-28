import time


def test_deletions_audit_endpoint(api_client, db_session):
    from models.downloads import Download

    dl = Download(hash="del1", name="Deleted Torrent", deleted_at=time.time(), delete_reason="policy_met")
    db_session.add(dl)
    db_session.commit()

    resp = api_client.get("/api/v1/deletions?apikey=test-key")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["total"] >= 1
    items = payload["items"]
    assert any(i["hash"] == "del1" and i["delete_reason"] == "policy_met" for i in items)
