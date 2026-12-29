import time

import pytest

from models.blacklist import Blacklist
from models.downloads import Download
from models.grabs import Grab
from models.torrent_files import TorrentFile
from services.download_client import DownloadClient
from services.watchdog import Watchdog


def test_handle_new_torrent_matched(watchdog, db_session):
    # Insert a grab
    grab = Grab(release_title="Test Movie 2024", arr_name="radarr", grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    torrent_info = {
        "hash": "abc123",
        "name": "Test Movie 2024",
        "category": "movies",
        "save_path": "/downloads",
        "total_size": 1024,
        "added_on": time.time()
    }
    watchdog._handle_new_torrent(db_session, torrent_info)
    download = db_session.query(Download).filter_by(hash="abc123").first()
    assert download is not None
    assert download.grab_id == grab.id
    assert download.ignored is False

def test_handle_new_torrent_unmatched(watchdog, db_session):
    torrent_info = {"hash": "def456", "name": "Unknown torrent", "added_on": time.time()}
    watchdog._handle_new_torrent(db_session, torrent_info)
    download = db_session.query(Download).filter_by(hash="def456").first()
    assert download is not None
    assert download.ignored is True

def test_handle_existing_torrent_skips_ignored(watchdog, db_session):
    dl = Download(hash="ignored1", ignored=True)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {"hash": "ignored1", "name": "ignored"}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    # No changes, should not call any qb methods
    # We just check no exception
    assert True

def test_speed_threshold_cleanup(watchdog, db_session, mocker):
    # Enable speed threshold in config
    watchdog.config["problematic_torrents"] = {
        "slow_speed_enabled": True,
        "slow_speed_kb": 5,
        "slow_speed_duration": 2,
        "policy_blacklist": False
    }
    mock_download = watchdog.download_client
    dl = Download(hash="slow1", grab_id=None, ignored=False, speed_below_threshold_since=None)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "slow1",
        "name": "Slow Torrent",
        "progress": 0.5,
        "dlspeed": 1024  # 1 KB/s -> <5 KB/s
    }
    # First check: set timestamp
    watchdog._check_speed_threshold(torrent_info, dl, db_session)
    assert dl.speed_below_threshold_since is not None
    # Second check after 3 seconds (simulate time passage)
    mocker.patch('time.time', return_value=dl.speed_below_threshold_since + 3)
    deleted = watchdog._check_speed_threshold(torrent_info, dl, db_session)
    assert deleted is True
    mock_download.delete_torrent.assert_called_once()
    assert dl.deleted_at is not None
    assert dl.delete_reason == "slow_download_speed"

def test_strike_system(watchdog, db_session, mocker):
    """Test that stalled torrents accumulate strikes and get deleted."""
    # Set stall thresholds via config defaults (already in watchdog.config)
    watchdog.config["problematic_torrents"] = {"stalled_enabled": True, "stalled_min_age": 0, "stalled_min_progress": 0.05}
    watchdog.config["defaults"]["strike_threshold"] = 1
    watchdog.config["defaults"]["strike_action"] = "delete"
    watchdog.config["defaults"]["strike_blacklist"] = True

    # Mock policy (the watchdog calls get_policy_for_torrent which uses config)
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value={
        'strike_threshold': 1,
        'strike_action': 'delete',
        'strike_blacklist': True,
        'delete_policy': 'none'
    })

    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')

    dl = Download(
        hash='strike1',
        grab_id=None,
        stall_strikes=0,
        ignored=False,
        added_to_client_at=time.time() - 400
    )
    db_session.add(dl)
    db_session.commit()

    torrent_info = {
        'hash': 'strike1',
        'name': 'Stalled Torrent',
        'state': 'stalledDL',
        'progress': 0.01,
        'added_on': time.time() - 400,
        'num_seeds': 0,
        'num_peers': 0
    }

    watchdog._handle_existing_torrent(db_session, torrent_info)

    db_session.refresh(dl)
    assert dl.stall_strikes == 1
    assert dl.deleted_at is not None
    assert dl.delete_reason == 'stalled_strikes'
    mock_delete.assert_called_once_with('strike1', delete_files=True)

    blacklist = db_session.query(Blacklist).first()
    assert blacklist is not None
    assert blacklist.reason == 'stalled'

def test_trigger_search_on_deletion(watchdog, db_session, mocker):
    """Test that search_on_delete triggers ArrClient.search_for_media."""
    # Setup grab with media_id
    grab = Grab(
        id=1,
        release_title='Test Movie',
        arr_name='radarr',
        media_id='123',
        media_type='movie',
        grabbed_at=time.time()
    )
    db_session.add(grab)
    db_session.commit()

    dl = Download(
        hash='search1',
        grab_id=grab.id,
        ignored=False,
        import_completed_at=time.time()
    )
    db_session.add(dl)
    db_session.commit()

    # Mock policy with search_on_delete=True
    policy = {
        'delete_policy': 'calculated',
        'search_on_delete': True
    }
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=True)
    mocker.patch.object(watchdog.download_client, 'delete_torrent')

    # Mock ArrClient
    mock_arr_client = mocker.Mock()
    mock_arr_client.search_for_media.return_value = True
    watchdog.arr_clients = {'radarr': mock_arr_client}

    torrent_info = {
        'hash': 'search1',
        'name': 'Test Movie',
        'ratio': 0.0,
        'num_seeds': 0,
        'num_peers': 0
    }

    watchdog._handle_existing_torrent(db_session, torrent_info)

    # Verify search triggered
    mock_arr_client.search_for_media.assert_called_once_with('movie', 123)

def test_protection_prevents_deletion(watchdog, db_session, mocker):
    """Test that protected torrents are never deleted."""
    dl = Download(
        hash='protected1',
        grab_id=None,
        ignored=False,
        import_completed_at=time.time(),
        category='upgraded'
    )
    db_session.add(dl)
    db_session.commit()

    # Configure protection: category 'upgraded' is protected
    watchdog.config['protection'] = {
        'tags': [],
        'categories': ['upgraded'],
        'tracker_domains': []
    }

    # Policy that would normally delete
    policy = {'delete_policy': 'immediate', 'policy_blacklist': False}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch.object(watchdog.download_client, 'delete_torrent')

    torrent_info = {
        'hash': 'protected1',
        'name': 'Protected Torrent',
        'category': 'upgraded',
        'tags': '',
        'ratio': 0.0,
        'num_seeds': 0,
        'num_peers': 0
    }

    # Mock trackers to avoid actual API call
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])

    watchdog._handle_existing_torrent(db_session, torrent_info)

    # Torrent should not be deleted
    watchdog.download_client.delete_torrent.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_normalize_tags():
    from services.watchdog import normalize_tags
    # Adapters report tags as a list (a client's comma string is split at
    # the adapter boundary); legacy dict passthroughs carried the string.
    assert normalize_tags(['movies', ' 4k ']) == ['movies', '4k']
    assert normalize_tags('movies, 4k') == ['movies', '4k']
    assert normalize_tags('') == []
    assert normalize_tags(None) == []


def test_list_tags_do_not_break_protection(watchdog, db_session, mocker):
    """qBittorrent/Transmission/Flood-style list tags must not abort the
    protection check the way the old .split(',') did."""
    dl = Download(
        hash='protected2',
        grab_id=None,
        ignored=False,
        import_completed_at=time.time(),
        category='movies'
    )
    db_session.add(dl)
    db_session.commit()

    # Protection by tag; the torrent carries that tag as a list element.
    watchdog.config['protection'] = {
        'tags': ['private'],
        'categories': [],
        'tracker_domains': []
    }
    policy = {'delete_policy': 'immediate', 'policy_blacklist': False}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])

    torrent_info = {
        'hash': 'protected2',
        'name': 'Tagged Torrent',
        'category': 'movies',
        'tags': ['private', ' movies '],
        'ratio': 0.0,
        'num_seeds': 0,
        'num_peers': 0
    }

    watchdog._handle_existing_torrent(db_session, torrent_info)

    # No exception, protection honoured, nothing deleted.
    watchdog.download_client.delete_torrent.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_delete_after_import_does_not_search(watchdog, db_session, mocker):
    """Immediate-policy deletion must not trigger a search or blocklist."""
    grab = Grab(
        id=2,
        release_title='Imported Movie',
        arr_name='radarr',
        media_id='456',
        media_type='movie',
        grabbed_at=time.time()
    )
    db_session.add(grab)
    db_session.commit()

    dl = Download(
        hash='import1',
        grab_id=grab.id,
        ignored=False,
        import_completed_at=time.time()
    )
    db_session.add(dl)
    db_session.commit()

    policy = {'delete_policy': 'immediate', 'search_on_delete': True, 'policy_blacklist': True}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=True)
    mocker.patch.object(watchdog.download_client, 'delete_torrent')

    mock_arr_client = mocker.Mock()
    mock_arr_client.search_for_media.return_value = True
    watchdog.arr_clients = {'radarr': mock_arr_client}

    torrent_info = {'hash': 'import1', 'name': 'Imported Movie', 'ratio': 0.0, 'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    watchdog.download_client.delete_torrent.assert_called_once()
    db_session.refresh(dl)
    assert dl.deleted_at is not None
    mock_arr_client.search_for_media.assert_not_called()


def test_problem_deletion_triggers_search(watchdog, db_session, mocker):
    """Problem-driven deletion keeps search and blocklist side effects."""
    grab = Grab(
        id=3,
        release_title='Problem Movie',
        arr_name='radarr',
        media_id='789',
        media_type='movie',
        grabbed_at=time.time()
    )
    db_session.add(grab)
    db_session.commit()

    dl = Download(
        hash='problem1',
        grab_id=grab.id,
        ignored=False,
        import_completed_at=None
    )
    db_session.add(dl)
    db_session.commit()

    policy = {'delete_policy': 'calculated', 'search_on_delete': True, 'policy_blacklist': True}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=True)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])

    mock_arr_client = mocker.Mock()
    mock_arr_client.search_for_media.return_value = True
    watchdog.arr_clients = {'radarr': mock_arr_client}

    torrent_info = {'hash': 'problem1', 'name': 'Problem Movie', 'ratio': 0.0, 'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    watchdog.download_client.delete_torrent.assert_called_once()
    db_session.refresh(dl)
    assert dl.deleted_at is not None
    mock_arr_client.search_for_media.assert_called_once_with('movie', 789)


def test_dry_run_malicious_redeleted_no_delete(watchdog, db_session, mocker):
    """In dry-run, a previously-flagged malicious torrent is not re-deleted."""
    watchdog.config["dry_run"] = True
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    dl = Download(hash='mal_dry2', dangerous_files=2, deleted_at=time.time() - 100,
                  ignored=False, delete_reason=None)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        'hash': 'mal_dry2',
        'name': 'Malicious Torrent',
        'added_on': time.time(),
    }
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_not_called()
    db_session.refresh(dl)
    assert dl.delete_reason is None


def test_malicious_torrent_redeleted_on_reappear(watchdog, db_session, mocker):
    """A torrent flagged as malicious must be re-deleted, not resurrected."""
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    dl = Download(hash='mal1', dangerous_files=2, deleted_at=time.time() - 100, ignored=False)
    db_session.add(dl)
    db_session.commit()

    torrent_info = {
        'hash': 'mal1',
        'name': 'Malicious Torrent',
        'added_on': time.time(),
    }
    watchdog._handle_existing_torrent(db_session, torrent_info)

    db_session.refresh(dl)
    assert dl.deleted_at is not None
    assert dl.delete_reason == 'malicious'
    mock_delete.assert_called_once()


def test_problematic_idle_cleanup(watchdog, db_session, mocker):
    watchdog.config["problematic_torrents"] = {
        "idle_enabled": True,
        "idle_seconds": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="idle1", grab_id=None, ignored=False, category="", availability_zero_since=None)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "idle1",
        "name": "Idle Torrent",
        "upspeed": 0,
        "last_activity": time.time() - 10,
        "tags": [],
    }
    deleted = watchdog._check_problematic_idle(torrent_info, dl, db_session)
    assert deleted is True
    mock_download.delete_torrent.assert_called_once()
    assert dl.deleted_at is not None
    assert dl.delete_reason == "problematic_idle"


def test_problematic_idle_disabled(watchdog, db_session, mocker):
    watchdog.config["problematic_torrents"] = {
        "idle_enabled": False,
        "idle_seconds": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="idle2", grab_id=None, ignored=False, category="", availability_zero_since=None)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "idle2",
        "name": "Idle Torrent",
        "upspeed": 0,
        "last_activity": time.time() - 10,
        "tags": [],
    }
    deleted = watchdog._check_problematic_idle(torrent_info, dl, db_session)
    assert deleted is False
    mock_download.delete_torrent.assert_not_called()
    assert dl.deleted_at is None


def test_problematic_availability_cleanup(watchdog, db_session, mocker):
    watchdog.config["problematic_torrents"] = {
        "availability_enabled": True,
        "availability_seconds": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="avail1", grab_id=None, ignored=False, category="",
                  availability_zero_since=time.time() - 10)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "avail1",
        "name": "No-Peers Torrent",
        "num_seeds": 0,
        "num_peers": 0,
        "tags": [],
    }
    deleted = watchdog._check_problematic_availability(torrent_info, dl, db_session)
    assert deleted is True
    mock_download.delete_torrent.assert_called_once()
    assert dl.deleted_at is not None
    assert dl.delete_reason == "problematic_availability"


def test_dry_run_prevents_deletion(watchdog, db_session, mocker):
    """In dry-run mode no deletion, blocklist or search happens."""
    watchdog.config["dry_run"] = True
    watchdog.config["problematic_torrents"] = {
        "idle_enabled": True,
        "idle_seconds": 2,
        "policy_blacklist": True,
    }
    mock_download = watchdog.download_client
    mock_blacklist = mocker.patch.object(watchdog, "_blacklist_torrent")
    dl = Download(hash="dry1", grab_id=None, ignored=False, category="", availability_zero_since=None)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "dry1",
        "name": "Dry Torrent",
        "upspeed": 0,
        "last_activity": time.time() - 10,
        "tags": [],
    }
    deleted = watchdog._check_problematic_idle(torrent_info, dl, db_session)
    assert deleted is True
    mock_download.delete_torrent.assert_not_called()
    mock_blacklist.assert_not_called()
    assert dl.deleted_at is None
    assert dl.delete_reason is None


def test_dry_run_no_state_mutation(watchdog, db_session, mocker):
    """Dry-run must not set speed_below_threshold_since or stall strikes."""
    watchdog.config["dry_run"] = True
    watchdog.config["problematic_torrents"] = {
        "slow_speed_enabled": True,
        "slow_speed_kb": 5,
        "slow_speed_duration": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="drystate1", grab_id=None, ignored=False, speed_below_threshold_since=None,
                  stall_strikes=0, added_to_client_at=time.time() - 400)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "drystate1",
        "name": "Slow Torrent",
        "progress": 0.5,
        "dlspeed": 1024,
        "state": "stalledDL",
        "added_on": time.time() - 400,
    }
    watchdog._check_speed_threshold(torrent_info, dl, db_session)
    assert dl.speed_below_threshold_since is None
    db_session.refresh(dl)
    assert dl.stall_strikes == 0
    mock_download.delete_torrent.assert_not_called()


def test_dry_run_track_state_reports_deletions(watchdog, db_session, mocker):
    """With track_state, dry-run tracks state but still does not delete."""
    watchdog.config["dry_run"] = True
    watchdog.config["dry_run_track_state"] = True
    watchdog.config["problematic_torrents"] = {
        "slow_speed_enabled": True,
        "slow_speed_kb": 5,
        "slow_speed_duration": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="track1", grab_id=None, ignored=False, speed_below_threshold_since=None,
                  stall_strikes=0, added_to_client_at=time.time() - 400)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "track1",
        "name": "Slow Torrent",
        "progress": 0.5,
        "dlspeed": 1024,
        "state": "stalledDL",
        "added_on": time.time() - 400,
    }
    watchdog._check_speed_threshold(torrent_info, dl, db_session)
    db_session.refresh(dl)
    assert dl.speed_below_threshold_since is not None
    mock_download.delete_torrent.assert_not_called()


def test_dry_run_availability_no_delete(watchdog, db_session, mocker):
    """Dry-run logs availability deletion but does not delete."""
    watchdog.config["dry_run"] = True
    watchdog.config["problematic_torrents"] = {
        "availability_enabled": True,
        "availability_seconds": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="availdry", grab_id=None, ignored=False, category="",
                  availability_zero_since=time.time() - 10)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "availdry",
        "name": "No-Peers Torrent",
        "num_seeds": 0,
        "num_peers": 0,
        "tags": [],
    }
    deleted = watchdog._check_problematic_availability(torrent_info, dl, db_session)
    assert deleted is True
    mock_download.delete_torrent.assert_not_called()
    assert dl.deleted_at is None
    assert dl.delete_reason is None


def test_dry_run_malicious_no_delete(watchdog, db_session, mocker):
    """Dry-run detects a malicious file but does not delete or blacklist."""
    watchdog.config["dry_run"] = True
    mock_download = watchdog.download_client
    mock_blacklist = mocker.patch.object(watchdog, "_blacklist_torrent")
    dl = Download(hash="mal_dry", dangerous_files=0, ignored=False)
    db_session.add(dl)
    db_session.commit()
    files = [{"name": "bad.exe"}]
    deleted = watchdog._delete_if_dangerous(db_session, dl, files, "Malicious", None)
    assert deleted is True
    mock_download.delete_torrent.assert_not_called()
    mock_blacklist.assert_not_called()


def test_dry_run_stalled_no_delete(watchdog, db_session, mocker):
    """Dry-run does not increment strikes or delete stalled torrents."""
    watchdog.config["dry_run"] = True
    watchdog.config["problematic_torrents"] = {"stalled_enabled": True, "stalled_min_age": 0, "stalled_min_progress": 0.05}
    watchdog.config["defaults"] = {"strike_threshold": 1, "strike_action": "delete",
                                   "strike_blacklist": True, "delete_policy": "none"}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value={
        'strike_threshold': 1, 'strike_action': 'delete', 'strike_blacklist': True,
        'delete_policy': 'none'
    })
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    dl = Download(hash='stalldry', grab_id=None, stall_strikes=0, ignored=False,
                  added_to_client_at=time.time() - 400, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        'hash': 'stalldry', 'name': 'Stalled Torrent', 'state': 'stalledDL',
        'progress': 0.01, 'added_on': time.time() - 400, 'num_seeds': 0, 'num_peers': 0,
        'tags': [],
    }
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None
    assert dl.delete_reason is None
    mock_delete.assert_not_called()
    assert dl.stall_strikes == 0


def test_dry_run_policy_no_delete(watchdog, db_session, mocker):
    """Dry-run reports policy deletion but does not delete or search."""
    watchdog.config["dry_run"] = True
    grab = Grab(id=10, release_title='Policy Movie', arr_name='radarr', media_id='1',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='policydry', grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'calculated', 'search_on_delete': True, 'policy_blacklist': True}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=True)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mock_arr_client = mocker.Mock()
    mock_arr_client.search_for_media.return_value = True
    watchdog.arr_clients = {'radarr': mock_arr_client}
    torrent_info = {'hash': 'policydry', 'name': 'Policy Movie', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None
    mock_delete.assert_not_called()
    mock_arr_client.search_for_media.assert_not_called()


def test_dry_run_age_no_delete(watchdog, db_session, mocker):
    """Dry-run reports age-based deletion but does not delete."""
    watchdog.config["dry_run"] = True
    watchdog.config["general_cleanup"] = {"torrent_age_days": 1}
    dl = Download(hash='agedry', ignored=False, dangerous_files=1,
                  added_to_client_at=time.time() - 10 * 86400)
    db_session.add(dl)
    db_session.commit()
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mocker.patch('services.watchdog.get_policy_for_torrent',
                return_value={'delete_policy': 'none'})
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    torrent_info = {'hash': 'agedry', 'name': 'Old Torrent',
                    'added_on': time.time() - 10 * 86400, 'tags': [],
                    'ratio': 0.0, 'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None
    mock_delete.assert_not_called()


def test_dry_run_error_state_no_delete(watchdog, db_session, mocker):
    """Dry-run reports error-state move but does not move or mark deleted."""
    watchdog.config["dry_run"] = True
    watchdog.config["problematic_torrents"] = {"error_state_enabled": True}
    dl = Download(hash='errdry', ignored=False, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mock_set_cat = mocker.patch.object(watchdog.download_client, 'set_torrent_category')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mocker.patch('services.watchdog.get_policy_for_torrent',
                return_value={'delete_policy': 'none'})
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    torrent_info = {'hash': 'errdry', 'name': 'Error Torrent', 'state': 'error',
                    'tags': [], 'added_on': time.time(), 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None
    mock_set_cat.assert_not_called()


def test_import_mode_move_deletes_after_import(watchdog, db_session, mocker):
    """import_mode=move deletes the torrent right after import with search/blocklist."""
    grab = Grab(id=20, release_title='Moved Movie', arr_name='radarr', media_id='1',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='moved1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'none', 'import_mode': 'move', 'policy_blacklist': True,
              'search_on_delete': True}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mock_arr = mocker.Mock()
    mock_arr.search_for_media.return_value = True
    watchdog.arr_clients = {'radarr': mock_arr}
    torrent_info = {'hash': 'moved1', 'name': 'Moved Movie', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_called_once()
    db_session.refresh(dl)
    assert dl.deleted_at is not None
    mock_arr.search_for_media.assert_called_once()


def test_import_mode_copy_no_delete_after_import(watchdog, db_session, mocker):
    """import_mode=copy does not force deletion after import."""
    grab = Grab(id=21, release_title='Copied Movie', arr_name='radarr', media_id='2',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='copied1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'none', 'import_mode': 'copy'}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[{'name': 'f.mkv'}])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'copied1', 'name': 'Copied Movie', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_import_mode_auto_files_gone_deletes(watchdog, db_session, mocker):
    """import_mode=auto deletes when files are gone after import."""
    grab = Grab(id=22, release_title='Auto Gone', arr_name='radarr', media_id='3',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='autogone1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'none', 'import_mode': 'auto', 'policy_blacklist': False,
              'search_on_delete': False}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'autogone1', 'name': 'Auto Gone', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_called_once()
    db_session.refresh(dl)
    assert dl.deleted_at is not None


def test_import_mode_auto_files_present_no_delete(watchdog, db_session, mocker):
    """import_mode=auto keeps the torrent when files are still present."""
    grab = Grab(id=23, release_title='Auto Present', arr_name='radarr', media_id='4',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='autopres1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'none', 'import_mode': 'auto'}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[{'name': 'f.mkv'}])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'autopres1', 'name': 'Auto Present', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_import_mode_dry_run_no_delete(watchdog, db_session, mocker):
    """import_mode=move does not delete in dry-run mode."""
    watchdog.config['dry_run'] = True
    grab = Grab(id=24, release_title='Dry Moved', arr_name='radarr', media_id='5',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='drymoved1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'none', 'import_mode': 'move'}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'drymoved1', 'name': 'Dry Moved', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_max_deletable_percentage_blocks_deletion(watchdog, db_session, mocker):
    """When the safety cap is reached, further deletions are skipped."""
    watchdog._max_deletions_this_cycle = 1
    watchdog._deletions_this_cycle = 1
    grab = Grab(id=30, release_title='Capped Movie', arr_name='radarr', media_id='1',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='capped1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'immediate', 'import_mode': 'copy'}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=True)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'capped1', 'name': 'Capped Movie', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_not_called()
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_max_deletable_percentage_allows_when_under_cap(watchdog, db_session, mocker):
    """When under the cap, deletion proceeds and increments the counter."""
    watchdog._max_deletions_this_cycle = 2
    watchdog._deletions_this_cycle = 1
    grab = Grab(id=31, release_title='Allowed Movie', arr_name='radarr', media_id='2',
                media_type='movie', grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash='allowed1', grab_id=grab.id, ignored=False,
                  import_completed_at=time.time(), dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    policy = {'delete_policy': 'immediate', 'import_mode': 'copy'}
    mocker.patch('services.watchdog.get_policy_for_torrent', return_value=policy)
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=True)
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    torrent_info = {'hash': 'allowed1', 'name': 'Allowed Movie', 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0, 'tags': [], 'added_on': time.time()}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    mock_delete.assert_called_once()
    assert watchdog._deletions_this_cycle == 2


def test_max_deletable_percentage_config_validation():
    from config_validator import validate_config
    issues = validate_config({"max_deletable_percentage": 150}, {"max_deletable_percentage": 150})
    assert any(i.field == "max_deletable_percentage" for i in issues)
    issues = validate_config({"max_deletable_percentage": 25}, {"max_deletable_percentage": 25})
    assert not any(i.field == "max_deletable_percentage" for i in issues)
    issues = validate_config({"max_deletable_percentage": "x"}, {"max_deletable_percentage": "x"})
    assert any(i.field == "max_deletable_percentage" for i in issues)


def test_import_mode_config_validation():
    from config_validator import validate_config
    issues = validate_config({"defaults": {"import_mode": "bogus"}},
                             {"defaults": {"import_mode": "bogus"}})
    assert any(i.field == "defaults.import_mode" for i in issues)
    issues = validate_config({"defaults": {"import_mode": "auto"}},
                             {"defaults": {"import_mode": "auto"}})
    assert not any(i.field == "defaults.import_mode" for i in issues)


def test_dry_run_config_validation():
    from config_validator import validate_config
    issues = validate_config({"dry_run": "yes"}, {"dry_run": "yes"})
    assert any(i.field == "dry_run" for i in issues)
    issues = validate_config({"dry_run": True}, {"dry_run": True})
    assert not any(i.field == "dry_run" for i in issues)


def test_problematic_availability_disabled(watchdog, db_session, mocker):
    watchdog.config["problematic_torrents"] = {
        "availability_enabled": False,
        "availability_seconds": 2,
        "policy_blacklist": False,
    }
    mock_download = watchdog.download_client
    dl = Download(hash="avail2", grab_id=None, ignored=False, category="",
                  availability_zero_since=time.time() - 10)
    db_session.add(dl)
    db_session.commit()
    torrent_info = {
        "hash": "avail2",
        "name": "No-Peers Torrent",
        "num_seeds": 0,
        "num_peers": 0,
        "tags": [],
    }
    deleted = watchdog._check_problematic_availability(torrent_info, dl, db_session)
    assert deleted is False
    mock_download.delete_torrent.assert_not_called()
    assert dl.deleted_at is None


def test_ignored_error_message_skips_deletion(watchdog, db_session, mocker):
    """A torrent whose error text matches a filter is not deleted."""
    watchdog.config["problematic_torrents"] = {
        "error_state_enabled": True,
        "ignored_error_messages": ["tracker timeout"],
    }
    dl = Download(hash='ignorederr', ignored=False, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mocker.patch('services.watchdog.get_policy_for_torrent',
                return_value={'delete_policy': 'none'})
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    torrent_info = {'hash': 'ignorederr', 'name': 'Error Torrent', 'state': 'error',
                    'error_message': 'Tracker timeout while connecting',
                    'tags': [], 'added_on': time.time(), 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None
    mock_delete.assert_not_called()


def test_non_matching_error_message_still_deleted(watchdog, db_session, mocker):
    """A torrent whose error text does not match a filter is still deleted."""
    watchdog.config["problematic_torrents"] = {
        "error_state_enabled": True,
        "ignored_error_messages": ["tracker timeout"],
    }
    dl = Download(hash='delerr', ignored=False, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mock_delete = mocker.patch.object(watchdog.download_client, 'delete_torrent')
    mocker.patch.object(watchdog.download_client, 'set_torrent_category')
    mocker.patch.object(watchdog.download_client, 'get_torrent_files', return_value=[])
    mocker.patch.object(watchdog.download_client, 'get_torrent_trackers', return_value=[])
    mocker.patch('services.watchdog.get_policy_for_torrent',
                return_value={'delete_policy': 'none'})
    mocker.patch('services.watchdog.should_delete_torrent', return_value=False)
    mocker.patch('services.watchdog.should_delete_after_import', return_value=False)
    torrent_info = {'hash': 'delerr', 'name': 'Error Torrent', 'state': 'error',
                    'error_message': 'Permission denied',
                    'tags': [], 'added_on': time.time(), 'ratio': 0.0,
                    'num_seeds': 0, 'num_peers': 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None


def test_per_arr_ignored_error_message_skips(watchdog, db_session, mocker):
    """Per-ARR ignored_error_messages filter skips matching torrents."""
    watchdog.config["problematic_torrents"] = {"error_state_enabled": True}
    watchdog.config["arrs_overrides"] = {
        "deletion": [{"arr_id": "radarr_1", "ignored_error_messages": ["tracker timeout"]}]
    }
    grab = Grab(id=50, release_title="Ignored Torrent", arr_name="radarr",
                arr_id="radarr_1", media_id="1", media_type="movie",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="perarrignored", grab_id=grab.id, ignored=False,
                  dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "perarrignored", "name": "Ignored Torrent", "state": "error",
                    "error_message": "Tracker timeout while connecting",
                    "tags": [], "added_on": time.time(), "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_per_arr_ignored_error_message_does_not_apply_other_arr(watchdog, db_session, mocker):
    """An arr without the filter still deletes on error state."""
    watchdog.config["problematic_torrents"] = {"error_state_enabled": True}
    watchdog.config["arrs_overrides"] = {
        "deletion": [{"arr_id": "radarr_1", "ignored_error_messages": ["tracker timeout"]}]
    }
    grab = Grab(id=51, release_title="Other Torrent", arr_name="sonarr",
                arr_id="sonarr_1", media_id="1", media_type="episode",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="perarrother", grab_id=grab.id, ignored=False,
                  dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mock_delete = mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "set_torrent_category")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "perarrother", "name": "Other Torrent", "state": "error",
                    "error_message": "Tracker timeout while connecting",
                    "tags": [], "added_on": time.time(), "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None


def test_per_arr_error_state_threshold_override(watchdog, db_session, mocker):
    """Per-ARR error_state_enabled override enables deletion when global is off."""
    watchdog.config["problematic_torrents"] = {"error_state_enabled": False}
    watchdog.config["arrs_overrides"] = {
        "deletion": [{"arr_id": "radarr_1", "error_state_enabled": True}]
    }
    grab = Grab(id=52, release_title="Err Override", arr_name="radarr",
                arr_id="radarr_1", media_id="1", media_type="movie",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="perarrerr", grab_id=grab.id, ignored=False,
                  dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "set_torrent_category")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "perarrerr", "name": "Err Override", "state": "error",
                    "tags": [], "added_on": time.time(), "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None


def test_per_arr_max_download_time_override(watchdog, db_session, mocker):
    """Per-ARR max_download_time_hours override triggers deletion."""
    watchdog.config["problematic_torrents"] = {"max_download_time_hours": 0}
    watchdog.config["arrs_overrides"] = {
        "deletion": [{"arr_id": "radarr_1", "max_download_time_hours": 1}]
    }
    grab = Grab(id=53, release_title="Slow", arr_name="radarr",
                arr_id="radarr_1", media_id="1", media_type="movie",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="perarrmdl", grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "perarrmdl", "name": "Slow", "state": "downloading",
                    "tags": [], "added_on": time.time() - 7200, "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None


def test_zero_progress_timeout_deletes(watchdog, db_session, mocker):
    """Zero-progress timeout deletes a torrent stuck at 0% progress."""
    watchdog.config["problematic_torrents"] = {"zero_progress_timeout_hours": 1}
    grab = Grab(id=70, release_title="Meta", arr_name="radarr",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="zeroprog", grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "zeroprog", "name": "Meta", "state": "downloading",
                    "tags": [], "added_on": time.time() - 7200, "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0, "progress": 0.0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None
    assert dl.delete_reason == "zero_progress"


def test_zero_progress_timeout_skips_progressing(watchdog, db_session, mocker):
    """A torrent with progress is not deleted by the zero-progress timeout."""
    watchdog.config["problematic_torrents"] = {"zero_progress_timeout_hours": 1}
    grab = Grab(id=71, release_title="Slow", arr_name="radarr",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="zeroprog2", grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "zeroprog2", "name": "Slow", "state": "downloading",
                    "tags": [], "added_on": time.time() - 7200, "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0, "progress": 0.5}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_zero_progress_timeout_protected(watchdog, db_session, mocker):
    """A protected torrent is not deleted by the zero-progress timeout."""
    watchdog.config["problematic_torrents"] = {"zero_progress_timeout_hours": 1}
    watchdog.config["protection"] = {"tags": ["private"], "categories": [], "tracker_domains": []}
    grab = Grab(id=72, release_title="Prot", arr_name="radarr",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="zeroprot", grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "zeroprot", "name": "Prot", "state": "downloading",
                    "tags": ["private"], "added_on": time.time() - 7200,
                    "ratio": 0.0, "num_seeds": 0, "num_peers": 0, "progress": 0.0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_zero_progress_timeout_dry_run(watchdog, db_session, mocker):
    """Dry run does not delete, but logs the zero-progress deletion."""
    watchdog.config["problematic_torrents"] = {"zero_progress_timeout_hours": 1}
    watchdog.config["dry_run"] = True
    grab = Grab(id=73, release_title="Dry", arr_name="radarr",
                grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()
    dl = Download(hash="zerodry", grab_id=grab.id, ignored=False,
                  import_completed_at=None, dangerous_files=1)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_files", return_value=[])
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    mocker.patch("services.watchdog.get_policy_for_torrent", return_value={"delete_policy": "none"})
    mocker.patch("services.watchdog.should_delete_torrent", return_value=False)
    mocker.patch("services.watchdog.should_delete_after_import", return_value=False)
    torrent_info = {"hash": "zerodry", "name": "Dry", "state": "downloading",
                    "tags": [], "added_on": time.time() - 7200, "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0, "progress": 0.0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is None


def test_zero_progress_timeout_deletes_ignored(watchdog, db_session, mocker):
    """Zero-progress timeout deletes an ignored torrent stuck at 0% progress."""
    watchdog.config["problematic_torrents"] = {"zero_progress_timeout_hours": 1}
    dl = Download(hash="ignoredzp", ignored=True, import_completed_at=None,
                  added_to_client_at=time.time() - 7200, dangerous_files=0)
    db_session.add(dl)
    db_session.commit()
    mocker.patch.object(watchdog.download_client, "delete_torrent")
    mocker.patch.object(watchdog.download_client, "get_torrent_trackers", return_value=[])
    torrent_info = {"hash": "ignoredzp", "name": "IgnoredMeta", "state": "downloading",
                    "tags": [], "added_on": time.time() - 7200, "ratio": 0.0,
                    "num_seeds": 0, "num_peers": 0, "progress": 0.0}
    watchdog._handle_existing_torrent(db_session, torrent_info)
    db_session.refresh(dl)
    assert dl.deleted_at is not None
    assert dl.delete_reason == "zero_progress"


def test_prefetch_parallel_populates_cache(watchdog):
    mock = watchdog.download_client
    mock.get_torrent_files.side_effect = lambda h: [{"name": h}]
    mock.get_torrent_trackers.side_effect = lambda h: [{"url": "http://t/" + h}]

    torrents = [{"hash": "h1"}, {"hash": "h2"}]
    watchdog._prefetch_client_data(torrents)

    assert watchdog._file_cache["h1"] == (True, [{"name": "h1"}])
    assert watchdog._tracker_cache["h2"] == (True, [{"url": "http://t/h2"}])

    # Cached helper returns without another client call.
    calls = mock.get_torrent_files.call_count
    assert watchdog._cached_get_torrent_files("h1") == [{"name": "h1"}]
    assert mock.get_torrent_files.call_count == calls


def test_prefetch_sequential_for_rtorrent_like_client(watchdog):
    class RTorrentLike:
        thread_safe = False

        def get_torrent_files(self, h):
            return [{"name": "f-" + h}]

        def get_torrent_trackers(self, h):
            return [{"url": "u-" + h}]

    watchdog.download_client = RTorrentLike()
    torrents = [{"hash": "r1"}]
    watchdog._prefetch_client_data(torrents)

    assert watchdog._file_cache["r1"] == (True, [{"name": "f-r1"}])
    assert watchdog._tracker_cache["r1"] == (True, [{"url": "u-r1"}])


def test_prefetch_caches_exceptions(watchdog):
    class Boom(RuntimeError):
        pass

    mock = watchdog.download_client
    mock.get_torrent_files.side_effect = Boom("boom")
    mock.get_torrent_trackers.return_value = []

    torrents = [{"hash": "bad"}]
    watchdog._prefetch_client_data(torrents)

    ok, exc = watchdog._file_cache["bad"]
    assert ok is False
    assert isinstance(exc, Boom)

    with pytest.raises(Boom):
        watchdog._cached_get_torrent_files("bad")


def test_cycle_commits_once_after_all_torrents(watchdog, mocker):
    watchdog.download_client.get_torrents.return_value = [
        {"hash": "h1", "name": "t1", "added_on": 1},
        {"hash": "h2", "name": "t2", "added_on": 1},
    ]
    mocker.patch.object(watchdog, "_prefetch_client_data")
    mocker.patch.object(watchdog, "_handle_new_torrent_impl")
    mocker.patch.object(watchdog, "_prune_old_grabs")
    mocker.patch.object(watchdog, "_cleanup_pending_imports")

    mock_session = mocker.MagicMock()
    mocker.patch("services.watchdog.SessionLocal", return_value=mock_session)
    mock_session.query.return_value.all.return_value = []

    watchdog._cycle()

    assert mock_session.commit.call_count == 4
    assert mock_session.rollback.call_count == 0


def test_cycle_rolls_back_whole_cycle_on_torrent_failure(watchdog, mocker):
    watchdog.download_client.get_torrents.return_value = [
        {"hash": "h1", "name": "t1", "added_on": 1},
        {"hash": "h2", "name": "t2", "added_on": 1},
    ]
    mocker.patch.object(watchdog, "_prefetch_client_data")
    mocker.patch.object(watchdog, "_handle_new_torrent_impl", side_effect=RuntimeError("boom"))
    mocker.patch.object(watchdog, "_prune_old_grabs")
    mocker.patch.object(watchdog, "_cleanup_pending_imports")

    mock_session = mocker.MagicMock()
    mocker.patch("services.watchdog.SessionLocal", return_value=mock_session)
    mock_session.query.return_value.all.return_value = []

    watchdog._cycle()

    # Torrent transaction rolled back; only cleanup-related commits remain.
    assert mock_session.commit.call_count == 3
    assert mock_session.rollback.call_count >= 1


def test_dry_run_records_pending_deletion(watchdog):
    watchdog.config["dry_run"] = True
    watchdog._dry_run_pending = []
    assert watchdog._dry_run("Torrent A", "policy_met") is True
    assert watchdog._dry_run_pending == [{"name": "Torrent A", "reason": "policy_met"}]


def test_ignored_torrent_fuzzy_match(watchdog, db_session):
    grab = Grab(release_title="Movie Name 2024 1080p", arr_name="radarr", grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()

    dl = Download(hash="fuzzy1", ignored=True, name="Movie Name 2024 1080p")
    db_session.add(dl)
    db_session.commit()

    torrent_info = {"hash": "fuzzy1", "name": "Movie.Name.2024.1080p.BluRay"}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    db_session.refresh(dl)
    assert dl.ignored is False
    assert dl.grab_id == grab.id


def test_ignored_torrent_fuzzy_no_match(watchdog, db_session):
    grab = Grab(release_title="Movie Name 2024 1080p", arr_name="radarr", grabbed_at=time.time())
    db_session.add(grab)
    db_session.commit()

    dl = Download(hash="fuzzy2", ignored=True, name="Movie Name 2024 1080p")
    db_session.add(dl)
    db_session.commit()

    torrent_info = {"hash": "fuzzy2", "name": "Completely Different Release 2023"}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    db_session.refresh(dl)
    assert dl.ignored is True
    assert dl.grab_id is None


def test_stalled_import_detection(watchdog, db_session):
    watchdog.config["stalled_import_hours"] = 1
    watchdog._stalled_imports = []

    dl = Download(hash="stallimp1", name="Stalled Import", ignored=False,
                 added_to_client_at=time.time() - 7200, import_completed_at=None)
    db_session.add(dl)
    db_session.commit()

    torrent_info = {"hash": "stallimp1", "name": "Stalled Import"}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    assert any(e["hash"] == "stallimp1" for e in watchdog._stalled_imports)


def test_stalled_import_not_detected_when_recent(watchdog, db_session):
    watchdog.config["stalled_import_hours"] = 1
    watchdog._stalled_imports = []

    dl = Download(hash="stallimp2", name="Recent Import", ignored=False,
                 added_to_client_at=time.time(), import_completed_at=None)
    db_session.add(dl)
    db_session.commit()

    torrent_info = {"hash": "stallimp2", "name": "Recent Import"}
    watchdog._handle_existing_torrent(db_session, torrent_info)

    assert not any(e["hash"] == "stallimp2" for e in watchdog._stalled_imports)


def test_handle_existing_torrent_resets_stale_timers_on_reappear(watchdog, db_session):
    now = time.time()
    watchdog.config["problematic_torrents"] = {
        "availability_enabled": True,
        "availability_seconds": 1,
        "policy_blacklist": False,
        "slow_speed_enabled": True,
        "slow_speed_kb": 5,
        "slow_speed_duration": 1,
    }
    dl = Download(
        hash="reappear1",
        ignored=False,
        deleted_at=now - 100,
        delete_reason="problematic_availability",
        availability_zero_since=now - 100000,
        speed_below_threshold_since=now - 100000,
    )
    db_session.add(dl)
    db_session.commit()

    torrent_info = {
        "hash": "reappear1",
        "name": "Reappearing Torrent",
        "category": "",
        "save_path": "/downloads",
        "total_size": 1024,
        "added_on": now,
        "progress": 0.5,
        "num_seeds": 0,
        "num_peers": 0,
        "dlspeed": 1024,
    }
    watchdog._handle_existing_torrent(db_session, torrent_info)

    assert dl.deleted_at is None
    assert dl.delete_reason is None
    # The stale timer is gone: availability starts fresh from this cycle
    # (there are zero seeds/peers, so it is stamped now, not left at the
    # old value), and the speed timer is cleared.
    assert dl.availability_zero_since is not None
    assert dl.availability_zero_since >= now - 1
    # Speed is below threshold, so it is stamped fresh this cycle rather
    # than keeping the stale value.
    assert dl.speed_below_threshold_since is not None
    assert dl.speed_below_threshold_since >= now - 1
