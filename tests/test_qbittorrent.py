import pytest
import requests_mock

from client_payloads import qbittorrent_torrent, qbittorrent_trackers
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
        m.get("http://localhost:8080/api/v2/torrents/info", json=[qbittorrent_torrent()])
        torrents = download_client.get_torrents()
        assert len(torrents) == 1
        assert torrents[0]["hash"] == "abc123"

def test_delete_torrent(download_client):
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.post("http://localhost:8080/api/v2/torrents/delete")
        download_client.delete_torrent("abc123", delete_files=True)
        assert m.call_count == 2  # login + delete


def test_get_torrents_maps_api_fields(download_client):
    # The builder's field names are exactly as GET /torrents/info returns
    # them (see client_payloads.qbittorrent_torrent).
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.get("http://localhost:8080/api/v2/torrents/info", json=[qbittorrent_torrent()])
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


def test_get_torrent_trackers_filters_pseudo_rows(download_client):
    # qBittorrent prepends DHT/PeX/LSD pseudo-rows (tier -1, "** [DHT] **")
    # before real trackers; only announce URLs may reach the watchdog.
    with requests_mock.Mocker() as m:
        m.post("http://localhost:8080/api/v2/auth/login", text="Ok.")
        m.get(
            "http://localhost:8080/api/v2/torrents/trackers",
            json=qbittorrent_trackers(),
        )
        trackers = download_client.get_torrent_trackers("abc123")

    assert trackers == [
        {"url": "https://tracker.example.com/announce", "status": "Working", "tier": 0,
         "num_peers": 10, "num_seeds": 5, "num_leeches": 5, "num_downloaded": 1, "msg": ""},
    ]
