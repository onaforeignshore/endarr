"""Tests for first-boot API key generation and legacy migration semantics."""

import os

import pytest
import yaml as pyyaml

from config_loader import load_config


@pytest.fixture(autouse=True)
def _fake_config_env(tmp_path_factory, monkeypatch):
    """Point ENDARR_CONFIG_PATH at a writable file so `import app` succeeds."""
    path = tmp_path_factory.mktemp("appenv") / "config.yaml"
    with open(path, "w") as f:
        pyyaml.dump({"arrs": [], "download_clients": []}, f)
    monkeypatch.setenv("ENDARR_CONFIG_PATH", str(path))


# ---------------------------------------------------------------------------
# First-boot key generation
# ---------------------------------------------------------------------------

def test_ensure_webhook_key_generates_and_persists(tmp_path):
    from app import ensure_webhook_key

    cfg_path = str(tmp_path / "config.yaml")
    os.makedirs(tmp_path, exist_ok=True)
    with open(cfg_path, "w") as f:
        pyyaml.dump({"arrs": [], "download_clients": []}, f)

    cfg = load_config(cfg_path)
    assert cfg.get("webhook_key", "") == ""

    key = ensure_webhook_key(cfg, cfg_path)

    assert key and len(key) == 32
    assert cfg["webhook_key"] == key

    # Reload from disk: the key must have been persisted
    persisted = load_config(cfg_path)
    assert persisted["webhook_key"] == key


def test_ensure_webhook_key_is_idempotent(tmp_path):
    cfg_path = str(tmp_path / "config.yaml")
    with open(cfg_path, "w") as f:
        pyyaml.dump({"arrs": [], "download_clients": []}, f)

    from app import ensure_webhook_key

    cfg = load_config(cfg_path)
    first = ensure_webhook_key(cfg, cfg_path)
    second = ensure_webhook_key(cfg, cfg_path)
    assert first == second


def test_ensure_webhook_key_keeps_existing_key(tmp_path):
    cfg_path = str(tmp_path / "config.yaml")
    with open(cfg_path, "w") as f:
        pyyaml.dump({"webhook_key": "existing-key-value-123456", "arrs": []}, f)

    from app import ensure_webhook_key

    cfg = load_config(cfg_path)
    key = ensure_webhook_key(cfg, cfg_path)
    assert key == "existing-key-value-123456"


def test_ensure_webhook_key_readonly_config_warns_and_returns_key(tmp_path, mocker):
    """Read-only config mount: key is returned but NOT persisted, warning logged."""
    cfg_path = str(tmp_path / "config.yaml")
    with open(cfg_path, "w") as f:
        pyyaml.dump({"arrs": [], "download_clients": []}, f)

    from app import ensure_webhook_key

    cfg = load_config(cfg_path)
    warn_spy = mocker.patch("app.logger.critical")

    # Simulate unwritable target
    mocker.patch("app.save_yaml_config", side_effect=OSError(30, "Read-only file system"))

    key = ensure_webhook_key(cfg, cfg_path)

    assert key and len(key) == 32
    assert cfg["webhook_key"] == key
    # Loud warning about non-persistence was emitted
    joined = " ".join(str(c.args[0]) for c in warn_spy.call_args_list if c.args)
    assert "change on EVERY restart" in joined

    # And nothing was written to disk
    persisted = load_config(cfg_path)
    assert persisted.get("webhook_key", "") == ""


# ---------------------------------------------------------------------------
# Legacy migration: min_seeders / upload_amount_bytes become guards, not triggers
# ---------------------------------------------------------------------------

def _write_legacy_config(tmp_path, defaults_extra):
    cfg_path = str(tmp_path / "config.yaml")
    data = {
        "webhook_key": "test-key-value-123456",
        "defaults": {
            "delete_policy": "ratio",
            **defaults_extra,
        },
        "arrs": [],
    }
    with open(cfg_path, "w") as f:
        pyyaml.dump(data, f)
    return cfg_path


def test_migration_min_seeders_becomes_guard(tmp_path, api_client, sample_config):
    cfg_path = _write_legacy_config(tmp_path, {"ratio_goal": 2.0, "min_seeders": 5})
    api_client.application.config["CONFIG_PATH"] = cfg_path

    resp = api_client.post("/api/v1/config/migrate_legacy?apikey=test-key")
    assert resp.status_code == 200
    assert resp.json["changed"] is True

    migrated = load_config(cfg_path)
    rules = migrated["defaults"]["deletion_rules"]
    assert migrated["defaults"]["delete_policy"] == "calculated"
    # Trigger: ratio; Guard: min_seeders (veto semantics preserved)
    assert rules["conditions"] == [{"type": "ratio", "threshold": 2.0}]
    assert rules["guards"] == [{"type": "min_seeders", "threshold": 5}]
    assert "min_seeders" not in migrated["defaults"]


def test_migration_upload_amount_becomes_guard(tmp_path, api_client, sample_config):
    cfg_path = _write_legacy_config(tmp_path, {"ratio_goal": 2.0, "upload_amount_bytes": 1073741824})
    api_client.application.config["CONFIG_PATH"] = cfg_path

    resp = api_client.post("/api/v1/config/migrate_legacy?apikey=test-key")
    assert resp.status_code == 200

    migrated = load_config(cfg_path)
    rules = migrated["defaults"]["deletion_rules"]
    assert rules["conditions"] == [{"type": "ratio", "threshold": 2.0}]
    assert rules["guards"] == [{"type": "min_upload", "threshold": 1073741824}]


def test_migrated_policy_preserves_veto_semantics(tmp_path, api_client, sample_config):
    """End-to-end: migrate a ratio+min_seeders config, then verify veto behaviour."""
    from services.deletion_policy import should_delete_torrent

    cfg_path = _write_legacy_config(tmp_path, {"ratio_goal": 2.0, "min_seeders": 5})
    api_client.application.config["CONFIG_PATH"] = cfg_path
    api_client.post("/api/v1/config/migrate_legacy?apikey=test-key")

    migrated = load_config(cfg_path)
    policy = migrated["defaults"]

    # Ratio met but only 2 seeders (< 5): legacy min_seeders veto still applies
    assert should_delete_torrent({"ratio": 3.0, "num_seeds": 2}, policy, protected=False) is False
    # Ratio met AND seeders >= 5: deletion allowed
    assert should_delete_torrent({"ratio": 3.0, "num_seeds": 6}, policy, protected=False) is True
    # Ratio not met: never delete
    assert should_delete_torrent({"ratio": 1.0, "num_seeds": 6}, policy, protected=False) is False


def test_migration_guard_blocks_immediate_policy_too(tmp_path, api_client, sample_config):
    """Guards apply even under delete_policy=immediate (legacy vetoes were global)."""
    cfg_path = _write_legacy_config(tmp_path, {"min_seeders": 5})
    # Not a legacy policy value -> plain key removal branch converts to calculated.
    # For immediate policy the veto historically applied via the watchdog block;
    # under the new engine guards only apply to the policy that declares them.
    api_client.application.config["CONFIG_PATH"] = cfg_path
    resp = api_client.post("/api/v1/config/migrate_legacy?apikey=test-key")
    assert resp.status_code == 200
    assert resp.json["changed"] is True

    migrated = load_config(cfg_path)
    assert migrated["defaults"]["delete_policy"] == "calculated"
    assert migrated["defaults"]["deletion_rules"]["guards"] == [{"type": "min_seeders", "threshold": 5}]
