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


def test_config_restore_while_scan_lock_held(api_client, mocker, temp_config_file):
    """Restore completes (without hanging) even when a scan holds its lock."""
    import threading

    import app as app_module

    mocker.patch.object(app_module, "SCAN_LOCK_TIMEOUT", 0.1)

    mock_w = mocker.Mock()
    lock = threading.Lock()
    lock.acquire()
    mock_w._scan_lock = lock
    mock_w.name = "locked-w"
    mock_w.client_id = None

    old_client = mocker.Mock()
    app_module.watchdogs[:] = [mock_w]
    app_module.client_instances[:] = [old_client]
    app_module.client_instances_by_name.clear()
    app_module.client_instances_by_name["old"] = old_client
    api_client.application.config["WATCHDOGS"] = [mock_w]
    api_client.application.config["CLIENT_INSTANCES"] = app_module.client_instances
    api_client.application.config["CLIENT_INSTANCES_BY_NAME"] = app_module.client_instances_by_name

    data = io.BytesIO(b"webhook_key: this-is-a-long-enough-key\n")
    data.name = "config.yaml"
    try:
        resp = api_client.post(
            "/api/v1/config/restore?apikey=test-key",
            data={"file": (data, "config.yaml")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        mock_w.stop.assert_called_once()
        assert old_client not in app_module.client_instances
    finally:
        lock.release()


def test_apply_runtime_config_rollback_on_start_failure(api_client, mocker):
    """A failure during watchdog start rolls back to the previous state."""
    import threading

    import app as app_module
    import pytest

    old_w = mocker.Mock()
    old_w._scan_lock = threading.Lock()
    old_w.name = "old-w"
    old_client = mocker.Mock()

    app_module.watchdogs[:] = [old_w]
    app_module.client_instances[:] = [old_client]
    app_module.client_instances_by_name.clear()
    app_module.client_instances_by_name["old"] = old_client
    app_module.app.config["ENDARR_CONFIG"] = {"webhook_key": "testkey"}
    app_module.app.config["CLIENT_INSTANCES"] = app_module.client_instances
    app_module.app.config["CLIENT_INSTANCES_BY_NAME"] = app_module.client_instances_by_name
    app_module.app.config["WATCHDOGS"] = [old_w]

    new_w = mocker.Mock()
    new_w.start.side_effect = RuntimeError("boom")
    new_client = mocker.Mock()
    mocker.patch.object(
        app_module, "_load_arr_clients", return_value=({}, {})
    )
    mocker.patch.object(
        app_module, "_build_download_clients",
        return_value=([new_client], {"new": new_client}, [new_w]),
    )

    with pytest.raises(RuntimeError):
        app_module._apply_runtime_config({"webhook_key": "this-is-a-long-enough-key"})

    assert old_w in app_module.watchdogs
    assert old_client in app_module.client_instances
    assert new_w not in app_module.watchdogs
    assert new_client not in app_module.client_instances
    new_w.stop.assert_called()
    old_w.start.assert_called()
