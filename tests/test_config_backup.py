import io


def test_config_backup_and_restore(api_client):
    resp = api_client.get("/api/v1/config/backup?apikey=test-key")
    assert resp.status_code == 200
    assert resp.data

    data = io.BytesIO(b"webhook_key: this-is-a-long-enough-key\n")
    data.name = "config.yaml"
    resp = api_client.post(
        "/api/v1/config/restore?apikey=test-key",
        data={"file": (data, "config.yaml")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
