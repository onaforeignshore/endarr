import pytest
import requests_mock

from services.qbittorrent import QBittorrentClient


@pytest.fixture
def download_client():
    return QBittorrentClient("localhost", 8080, "admin", "pass", timeout=5)

def test_login_success(download_client):
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        download_client._ensure_login()
        assert download_client._logged_in is True

def test_login_failure(download_client):
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Fails.")
        with pytest.raises(Exception):
            download_client._ensure_login()

def test_get_torrents(download_client):
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.get("http://localhost:8080/api/v2/torrents/info", json=[{"hash": "abc", "name": "test"}])
        torrents = download_client.get_torrents()
        assert len(torrents) == 1
        assert torrents[0]["hash"] == "abc"

def test_delete_torrent(download_client):
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.post("http://localhost:8080/api/v2/torrents/delete")
        download_client.delete_torrent("abc123", delete_files=True)
        assert m.call_count == 2  # login + delete


def test_get_torrents_maps_api_fields(download_client):
    # Field names exactly as GET /torrents/info returns them.
    payload = [{
        "hash": "abc",
        "name": "test",
        "category": "movies",
        "save_path": "/downloads",
        "size": 1024,
        "added_on": 1234567890,
        "progress": 0.5,
        "state": "uploading",
        "ratio": 0.5,
        "seeding_time": 3600,
        "uploaded": 2048,
        "last_activity": 1234569999,
        "upspeed": 1024,
        "dlspeed": 2048,
        "num_seeds": 5,
        "num_leechs": 7,
        "num_complete": 100,
        "tags": "movies, 4k",
    }]
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.get("http://localhost:8080/api/v2/torrents/info", json=payload)
        t = download_client.get_torrents()[0]

    assert t["upspeed"] == 1024
    assert t["dlspeed"] == 2048
    assert t["num_seeds"] == 5
    assert t["num_peers"] == 7  # connected leechers, not the swarm total
    assert t["seeding_time"] == 3600
    assert t["total_uploaded"] == 2048
    assert t["last_activity"] == 1234569999
    assert t["tags"] == ["movies", "4k"]
    assert t["state"] == "seeding"
