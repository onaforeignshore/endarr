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


def test_config_restore_invalid_yaml(api_client):
    data = io.BytesIO(b"webhook_key: [unclosed")
    data.name = "config.yaml"
    resp = api_client.post(
        "/api/v1/config/restore?apikey=test-key",
        data={"file": (data, "config.yaml")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400


def test_config_restore_validation_error(api_client):
    data = io.BytesIO(b"webhook_key: short\n")
    data.name = "config.yaml"
    resp = api_client.post(
        "/api/v1/config/restore?apikey=test-key",
        data={"file": (data, "config.yaml")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400


def test_config_restore_invalid_yaml_leaves_config_unchanged(api_client):
    before = api_client.get("/api/v1/config?apikey=test-key").get_json()
    data = io.BytesIO(b"webhook_key: [unclosed")
    data.name = "config.yaml"
    resp = api_client.post(
        "/api/v1/config/restore?apikey=test-key",
        data={"file": (data, "config.yaml")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    after = api_client.get("/api/v1/config?apikey=test-key").get_json()
    assert after == before


def test_config_restore_validation_failure_leaves_config_unchanged(api_client):
    before = api_client.get("/api/v1/config?apikey=test-key").get_json()
    data = io.BytesIO(b"webhook_key: short\n")
    data.name = "config.yaml"
    resp = api_client.post(
        "/api/v1/config/restore?apikey=test-key",
        data={"file": (data, "config.yaml")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    after = api_client.get("/api/v1/config?apikey=test-key").get_json()
    assert after == before
