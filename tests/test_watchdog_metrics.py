"""Tests for the watchdog metrics API endpoint."""


def test_watchdog_metrics_returns_per_watchdog_data(api_client, mocker):
    from app import app

    watchdog = mocker.Mock()
    watchdog.name = "default"
    watchdog.client_id = "qb_1"
    watchdog.last_run = 123.0
    watchdog.last_cycle_seconds = 1.5
    watchdog.last_prefetch_ms = 200.0
    watchdog._deletions_this_cycle = 2
    watchdog._max_deletions_this_cycle = 5

    mocker.patch("app.watchdogs", [watchdog])

    resp = api_client.get("/api/v1/watchdog_metrics?apikey=test-key")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert "watchdogs" in payload
    assert len(payload["watchdogs"]) == 1
    entry = payload["watchdogs"][0]
    assert entry["name"] == "default"
    assert entry["client_id"] == "qb_1"
    assert entry["last_run"] == 123.0
    assert entry["last_cycle_seconds"] == 1.5
    assert entry["last_prefetch_ms"] == 200.0
    assert entry["deletions_this_cycle"] == 2
    assert entry["max_deletions_this_cycle"] == 5


def test_watchdog_metrics_empty(api_client, mocker):
    from app import app

    mocker.patch("app.watchdogs", [])

    resp = api_client.get("/api/v1/watchdog_metrics?apikey=test-key")
    assert resp.status_code == 200
    assert resp.get_json()["watchdogs"] == []


def test_dry_run_pending_endpoint(api_client, mocker):
    from app import app

    watchdog = mocker.Mock()
    watchdog.name = "default"
    watchdog.client_id = "qb_1"
    watchdog._dry_run_pending = [{"name": "Torrent A", "reason": "policy_met"}]

    mocker.patch("app.watchdogs", [watchdog])

    resp = api_client.get("/api/v1/dry_run_pending?apikey=test-key")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["watchdogs"][0]["pending"] == [
        {"name": "Torrent A", "reason": "policy_met"}
    ]


def test_stalled_imports_endpoint(api_client, mocker):
    from app import app

    watchdog = mocker.Mock()
    watchdog.name = "default"
    watchdog.client_id = "qb_1"
    watchdog._stalled_imports = [{"hash": "h1", "name": "Stalled"}]

    mocker.patch("app.watchdogs", [watchdog])

    resp = api_client.get("/api/v1/stalled_imports?apikey=test-key")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["watchdogs"][0]["stalled"] == [{"hash": "h1", "name": "Stalled"}]


def test_stalled_imports_endpoint_empty(api_client, mocker):
    from app import app

    watchdog = mocker.Mock()
    watchdog.name = "default"
    watchdog.client_id = "qb_1"
    watchdog._stalled_imports = []

    mocker.patch("app.watchdogs", [watchdog])

    resp = api_client.get("/api/v1/stalled_imports?apikey=test-key")
    assert resp.status_code == 200
    assert resp.get_json()["watchdogs"][0]["stalled"] == []
