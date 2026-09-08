"""Tests for API security hardening: key handling, redaction, CSRF guard."""


# ---------------------------------------------------------------------------
# Config secret redaction
# ---------------------------------------------------------------------------

def test_redact_config_secrets_masks_all_credentials(sample_config):
    from app import SECRET_SENTINEL, redact_config_secrets

    sample_config["arrs"][0]["api_key"] = "super-secret-arr-key"
    sample_config["download_clients"][0]["password"] = "super-secret-dc-pass"
    safe = redact_config_secrets(sample_config)
    for arr in safe["arrs"]:
        assert arr["api_key"] == SECRET_SENTINEL
    for client in safe["download_clients"]:
        assert client["password"] == SECRET_SENTINEL
    # Original untouched
    assert sample_config["arrs"][0]["api_key"] == "super-secret-arr-key"


def test_unredact_restores_by_client_id(api_client):
    from app import SECRET_SENTINEL, unredact_config_secrets

    api_client.application.config["ENDARR_CONFIG"] = {
        "arrs": [{"id": "radarr_1", "api_key": "stored-arr-key"}],
        "download_clients": [{"id": "qb_1", "password": "stored-dc-pass"}],
    }
    new_config = {
        "arrs": [{"id": "radarr_1", "api_key": SECRET_SENTINEL}],
        "download_clients": [{"id": "qb_1", "password": SECRET_SENTINEL}],
    }
    unredact_config_secrets(new_config)
    assert new_config["arrs"][0]["api_key"] == "stored-arr-key"
    assert new_config["download_clients"][0]["password"] == "stored-dc-pass"


# ---------------------------------------------------------------------------
# Endpoint exposure
# ---------------------------------------------------------------------------

def test_public_key_endpoint_removed(api_client):
    resp = api_client.get("/api/v1/public_key")
    assert resp.status_code == 404


def test_generate_key_endpoint_removed(api_client):
    resp = api_client.post("/api/v1/webhook_key/generate")
    assert resp.status_code == 404


def test_get_config_returns_redacted_secrets(api_client, sample_config):
    from app import SECRET_SENTINEL

    sample_config["arrs"][0]["api_key"] = "super-secret-arr-key"
    api_client.application.config["ENDARR_CONFIG"] = sample_config
    resp = api_client.get("/api/v1/config?apikey=test-key")
    assert resp.status_code == 200
    assert resp.json["arrs"][0]["api_key"] == SECRET_SENTINEL
    assert "super-secret-arr-key" not in resp.get_data(as_text=True)


def test_post_config_cannot_change_webhook_key(api_client, sample_config, temp_config_file):
    api_client.application.config["ENDARR_CONFIG"] = sample_config
    api_client.application.config["CONFIG_PATH"] = temp_config_file

    malicious = dict(sample_config)
    malicious["webhook_key"] = "attacker-controlled-key"

    resp = api_client.post("/api/v1/config?apikey=test-key", json=malicious)
    assert resp.status_code == 200

    from config_loader import load_config
    saved = load_config(temp_config_file)
    assert saved["webhook_key"] != "attacker-controlled-key"


# ---------------------------------------------------------------------------
# CSRF guard
# ---------------------------------------------------------------------------

def test_post_with_mismatched_origin_rejected(api_client, db_session):
    resp = api_client.post(
        "/api/v1/blacklist?apikey=test-key",
        json={"release_title": "CSRF.Test.1"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert resp.status_code == 403


def test_post_with_matching_origin_allowed(api_client, db_session):
    resp = api_client.post(
        "/api/v1/blacklist?apikey=test-key",
        json={"release_title": "CSRF.Test.2"},
        headers={"Origin": "http://localhost"},
    )
    assert resp.status_code == 201


def test_post_without_origin_allowed(api_client, db_session):
    # curl / *Arr webhooks never send Origin
    resp = api_client.post("/api/v1/blacklist?apikey=test-key", json={"release_title": "CSRF.Test.3"})
    assert resp.status_code == 201


def test_get_with_evil_origin_allowed(api_client):
    # Only state-changing methods are guarded
    resp = api_client.get("/api/v1/status?apikey=test-key", headers={"Origin": "https://evil.example.com"})
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Webhook auth
# ---------------------------------------------------------------------------

def test_webhook_empty_apikey_rejected(client):
    resp = client.post("/arr?apikey=", json={"eventType": "Test"})
    assert resp.status_code == 401
