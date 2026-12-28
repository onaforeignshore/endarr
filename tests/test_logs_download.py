import os


def test_logs_download_uses_api_key_header(api_client):
    log_dir = os.environ.get("ENDARR_DATA_DIR", "/tmp/endarr_test")
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "endarr.txt")
    with open(path, "w") as f:
        f.write("hello log")

    # Header-based auth
    resp = api_client.get(
        "/api/v1/logs/download?file=endarr.txt",
        headers={"X-Api-Key": "test-key"},
    )
    assert resp.status_code == 200
    assert b"hello log" in resp.data

    # Missing key is rejected
    resp = api_client.get("/api/v1/logs/download?file=endarr.txt")
    assert resp.status_code in (401, 403)
