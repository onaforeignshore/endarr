"""Watchdog service: periodically scans download client and enforces policies."""

import difflib
import logging
import re
import threading
import xmlrpc.client
from deluge_client import FailedToReconnectException
from concurrent.futures import ThreadPoolExecutor
import time
from typing import Any, Dict, List, Optional

from config_loader import get_policy_for_torrent, is_protected
from utils.retry import retry_call
from models.blacklist import Blacklist
from models.database import SessionLocal
from sqlalchemy.exc import SQLAlchemyError
from models.downloads import Download
from models.grabs import Grab
from models.pending_import import PendingImport
from models.torrent_files import TorrentFile
from utils.titles import normalize_release_title
from utils.url_utils import extract_domain

from services.deletion_policy import should_delete_after_import, should_delete_torrent
from services.download_client import DownloadClient
from services.file_scanner import has_dangerous_files

logger = logging.getLogger(__name__)

# Client-agnostic state strings that indicate a torrent is downloading but stalled.
# ("stalledDL" kept for backward compatibility with unnormalized dict passthrough.)
STALL_STATES = {"stalledDL", "stalled_download", "stalled"}


def normalize_tags(raw: Any) -> List[str]:
    """Coerce a client's tag value into a list of stripped tag strings.

    Every adapter reports tags as a list (a client's native comma-separated
    string is split at the adapter boundary); legacy dict passthroughs
    carried the raw string.

    Args:
        raw: Tag value from a torrent dict - a list, a comma-separated
            string, or missing/None.

    Returns:
        Non-empty, stripped tag strings.
    """
    if isinstance(raw, (list, tuple)):
        return [str(t).strip() for t in raw if str(t).strip()]
    if isinstance(raw, str):
        return [t.strip() for t in raw.split(",") if t.strip()]
    return []


RUNTIME_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError, xmlrpc.client.Fault, xmlrpc.client.ProtocolError, FailedToReconnectException)


class Watchdog:
    """Background thread that monitors a download client and applies policies."""

    def __init__(
        self,
        config: Dict[str, Any],
        download_client: DownloadClient,
        arr_clients: Dict[str, Any],
        check_interval: int = 900,
        name: str = "default",
        client_id: Optional[str] = None,
    ) -> None:
        """Initialise the watchdog for a specific download client."""
        self.config = config
        self.download_client = download_client
        self.arr_clients = arr_clients
        self.interval = check_interval
        self.name = name
        self.client_id = client_id
        self._cycle_grabs = None
        self._file_cache = {}
        self._tracker_cache = {}
        self._deletions_this_cycle = 0
        self._dry_run_pending = []
        self._stalled_imports = []
        self.last_cycle_seconds = None
        self.last_prefetch_ms = None
        self._max_deletions_this_cycle = 0
        self._stop_event = threading.Event()
        self._scan_lock = threading.Lock()
        self.thread: Optional[threading.Thread] = None
        self.last_run: Optional[float] = None
        self.logger = logging.getLogger(f"watchdog.{name or 'default'}")

    def start(self) -> None:
        """Start the watchdog thread."""
        if self.thread and self.thread.is_alive():
            return
        # Reset cached dangerous-file verdicts so config changes (e.g. new
        # dangerous extensions) are re-evaluated on the next scan.
        try:
            db = SessionLocal()
            try:
                if self.client_id:
                    db.query(Download).filter(Download.client_id == self.client_id).update({"dangerous_files": 0})
                else:
                    db.query(Download).update({"dangerous_files": 0})
                db.commit()
            finally:
                db.close()
        except (RuntimeError, SQLAlchemyError) as e:
            self.logger.warning("{bold}Watchdog{reset} Could not reset dangerous-file cache on start: %s", e)
        self._stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=False)
        self.thread.start()
        self.logger.info("{bold}Watchdog{reset} Thread started")

    def stop(self) -> None:
        """Stop the watchdog thread."""
        self._stop_event.set()
        if self.thread:
            self.thread.join(timeout=10)
        self.logger.info("{bold}Watchdog{reset} Thread stopped")

    def _dry_run(self, name: str, reason: str) -> bool:
        """Return True (and log) when dry-run mode is on.

        In dry-run mode no destructive action is taken: no deletion, no
        blocklisting, no search triggering, no category moves. The method
        logs what would have happened so policies can be validated safely.
        """
        if not self.config.get("dry_run", False):
            return False
        self.logger.info(
            "{bold}Watchdog{reset} DRY RUN: would delete {cyan}%s{reset} (%s)",
            name, reason,
        )
        self._dry_run_pending.append({"name": name, "reason": reason})
        return True

    def _delete_allowed(self, name: str) -> bool:
        """Return True if the safety cap allows another deletion this cycle.

        A cap of 0 means disabled (unlimited).
        """
        cap = self._max_deletions_this_cycle
        if cap <= 0:
            return True
        if self._deletions_this_cycle >= cap:
            self.logger.warning(
                "{bold}Watchdog{reset} Max deletable percentage reached (%d/%d) - skipping deletion of {cyan}%s{reset}",
                self._deletions_this_cycle, cap, name,
            )
            return False
        return True

    def _record_deletion(self) -> None:
        """Increment the per-cycle deletion counter."""
        self._deletions_this_cycle += 1

    def _prefetch_client_data(self, torrents: List[Dict[str, Any]]) -> None:
        """Prefetch read-only client data; DB writes stay single-threaded."""
        self._file_cache = {}
        self._tracker_cache = {}
        hashes = [t.get("hash") for t in torrents if t.get("hash")]
        if not hashes:
            return

        def fetch_all(h):
            try:
                files = (True, self.download_client.get_torrent_files(h))
            except RUNTIME_ERRORS as exc:
                files = (False, exc)
            try:
                trackers = (True, self.download_client.get_torrent_trackers(h))
            except RUNTIME_ERRORS as exc:
                trackers = (False, exc)
            return h, files, trackers

        parallel = getattr(self.download_client, "thread_safe", True)
        started = time.perf_counter()
        if parallel:
            configured = getattr(self.download_client, "prefetch_workers", self.config.get("prefetch_max_workers", 8))
            try:
                configured = int(configured)
            except (TypeError, ValueError):
                configured = 8
            max_workers = max(1, min(configured, len(hashes)))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                for h, files, trackers in executor.map(fetch_all, hashes):
                    self._file_cache[h] = files
                    self._tracker_cache[h] = trackers
        else:
            for h in hashes:
                h, files, trackers = fetch_all(h)
                self._file_cache[h] = files
                self._tracker_cache[h] = trackers
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.last_prefetch_ms = elapsed_ms
        mode = "parallel" if parallel else "sequential"
        self.logger.info(
            "{bold}Watchdog{reset} Prefetched files/trackers for {cyan}%d{reset} torrents in {cyan}%.0f ms{reset} (%s)",
            len(hashes), elapsed_ms, mode,
        )

    def _cached(self, cache: dict, fetch, torrent_hash: str):
        """Return a cached result, or fetch (and cache) on demand."""
        if torrent_hash in cache:
            ok, value = cache[torrent_hash]
            if ok:
                return value
            raise value
        try:
            value = fetch(torrent_hash)
        except RUNTIME_ERRORS as exc:
            cache[torrent_hash] = (False, exc)
            raise
        cache[torrent_hash] = (True, value)
        return value

    def _cached_get_torrent_files(self, torrent_hash: str):
        """Return prefetched file list, or fetch (and cache) on demand."""
        return self._cached(
            self._file_cache, self.download_client.get_torrent_files, torrent_hash
        )

    def _cached_get_torrent_trackers(self, torrent_hash: str):
        """Return prefetched tracker list, or fetch (and cache) on demand."""
        return self._cached(
            self._tracker_cache, self.download_client.get_torrent_trackers, torrent_hash
        )

    def _get_cycle_grabs(self, db) -> List[Grab]:
        """Return grabs cached for the current cycle, or fetch from db if not cached.

        Caching avoids scanning the grabs table once per torrent (N+1).
        """
        cached = getattr(self, "_cycle_grabs", None)
        if cached is not None:
            return cached
        return db.query(Grab).all()

    def _run(self) -> None:
        """Main loop: run cycle at set interval."""
        while not self._stop_event.is_set():
            try:
                self._cycle()
            except (RUNTIME_ERRORS + (SQLAlchemyError,)) as e:
                self.logger.exception("{bold}Watchdog{reset} Cycle error: %s", e)
            self._stop_event.wait(self.interval)

    def _cycle(self) -> None:
        """Run a scan, skipping if another scan is already running."""
        if not self._scan_lock.acquire(blocking=False):
            self.logger.debug("{bold}Watchdog{reset} Scan already in progress; skipping")
            return
        try:
            self._cycle_impl()
        finally:
            self._scan_lock.release()

    def _cycle_impl(self) -> None:
        """Perform one full cycle: fetch torrents, process new/existing, prune grabs."""
        self.logger.debug("{bold}Watchdog{reset} Cycle starting")
        cycle_started = time.perf_counter()
        # Connectivity guard: skip the cycle if the download client is unreachable.
        # Transient blips are retried before giving up.
        try:
            _retry = self.config.get("retry", {}) or {}
            torrents = retry_call(
                self.download_client.get_torrents,
                retries=_retry.get("watchdog_retries", 2),
                base_delay=_retry.get("watchdog_base_delay", 1.0),
                factor=_retry.get("watchdog_factor", 2.0),
                exceptions=(Exception,), retryable=lambda e: True,
                sleep=time.sleep,
            )
        except RUNTIME_ERRORS as e:
            self.logger.warning("{bold}Watchdog{reset} Skipping cycle: download client unreachable: %s", e)
            self.last_cycle_seconds = time.perf_counter() - cycle_started
            return

        # Safety cap: limit how many torrents may be deleted in one cycle.
        pct = self.config.get("max_deletable_percentage", 0) or 0
        total = len(torrents)
        if pct <= 0 or pct >= 100 or total == 0:
            self._max_deletions_this_cycle = 0  # 0 means disabled
        else:
            import math
            self._max_deletions_this_cycle = max(1, math.ceil(total * pct / 100.0))
        self._deletions_this_cycle = 0
        self._dry_run_pending = []
        self._stalled_imports = []

        self._prefetch_client_data(torrents)

        db = SessionLocal()
        try:
            # Fetch grabs once per cycle so per-torrent handlers do not each
            # scan the whole grabs table (avoids N+1 queries).
            self._cycle_grabs = db.query(Grab).all()
            known_hashes = {d.hash for d in db.query(Download.hash).all()}
            # Process each torrent in one transaction; commit once after all.
            cycle_failed = False
            for t in torrents:
                torrent_hash = t["hash"]
                try:
                    if torrent_hash not in known_hashes:
                        self._handle_new_torrent_impl(db, t)
                    else:
                        self._handle_existing_torrent_impl(db, t)
                except (RUNTIME_ERRORS + (SQLAlchemyError,)) as e:
                    self.logger.exception(
                        "{bold}Watchdog{reset} Error processing torrent %s: %s",
                        torrent_hash, e
                    )
                    db.rollback()
                    cycle_failed = True
                    continue
            if not cycle_failed:
                db.commit()
            else:
                db.rollback()

            # Stale cleanup – mark torrents no longer in client as deleted
            try:
                client_hashes = {t["hash"] for t in torrents}
                stale = db.query(Download).filter(
                    Download.deleted_at.is_(None),
                    Download.hash.notin_(client_hashes)
                ).all()
                for stale_torrent in stale:
                    stale_torrent.deleted_at = time.time()
                    stale_torrent.delete_reason = "removed_from_client"
                    self.logger.info(
                        "{bold}Watchdog{reset} Torrent {cyan}%s{reset} removed from client – marked deleted",
                        stale_torrent.hash
                    )
                db.commit()
            except SQLAlchemyError as e:
                self.logger.exception("{bold}Watchdog{reset} Stale cleanup error: %s", e)
                db.rollback()

            # Prune old grabs
            try:
                self._prune_old_grabs(db)
                db.commit()
            except SQLAlchemyError as e:
                self.logger.exception("{bold}Watchdog{reset} Grab pruning error: %s", e)
                db.rollback()

            # Cleanup stale pending imports
            try:
                self._cleanup_pending_imports(db)
                db.commit()
            except SQLAlchemyError as e:
                self.logger.exception("{bold}Watchdog{reset} Cleaning pending imports error: %s", e)
                db.rollback()
        finally:
            db.close()
            self._cycle_grabs = None
        self.last_cycle_seconds = time.perf_counter() - cycle_started
        self.logger.debug("{bold}Watchdog{reset} Cycle finished")
        self.last_run = time.time()

    def _check_problematic_idle(
        self,
        torrent_info: Dict[str, Any],
        download: Download,
        db,
        arr_id: Optional[str] = None,
    ) -> bool:
        """Delete a torrent that has been idle (no upload) too long.

        Returns True if the torrent was deleted.
        """
        if arr_id is None and getattr(download, "grab_id", None):
            _g = db.query(Grab).filter(Grab.id == download.grab_id).first()
            arr_id = _g.arr_id if _g is not None else None
        prob_cfg = self._problematic_config(arr_id)
        if not prob_cfg.get("idle_enabled", False):
            return False
        idle_threshold = prob_cfg.get("idle_seconds", 0) or 0
        if idle_threshold <= 0:
            return False
        upload_speed = torrent_info.get("upspeed", 0)
        last_activity = torrent_info.get("last_activity", 0)
        now = time.time()
        idle_seconds = now - last_activity if last_activity > 0 else 0
        if not (upload_speed == 0 and idle_seconds >= idle_threshold):
            return False
        name = torrent_info.get("name", torrent_info.get("hash"))
        tags = normalize_tags(torrent_info.get("tags"))
        cat = download.category or ""
        if is_protected(self.config, tags, cat, ""):
            self.logger.info(
                "{bold}Watchdog{reset} Skipping problematic-idle deletion of protected torrent {cyan}%s{reset}",
                name,
            )
            db.commit()
            return False
        if not self._delete_allowed(name):
            db.commit()
            return False
        if self._dry_run(name, "problematic_idle"):
            self._record_deletion()
            db.commit()
            return True
        self.download_client.delete_torrent(torrent_info["hash"], delete_files=True)
        self._record_deletion()
        download.deleted_at = now
        download.delete_reason = "problematic_idle"
        self.logger.info(
            "{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to problematic idle timeout (%.0f sec)",
            name, idle_seconds,
        )
        if prob_cfg.get("policy_blacklist", False):
            self._blacklist_torrent(db, download, torrent_info, reason="problematic_idle")
        db.commit()
        return True

    def _check_problematic_availability(
        self,
        torrent_info: Dict[str, Any],
        download: Download,
        db,
        arr_id: Optional[str] = None,
    ) -> bool:
        """Delete a torrent that has had zero seeds/peers too long.

        Returns True if the torrent was deleted.
        """
        if arr_id is None and getattr(download, "grab_id", None):
            _g = db.query(Grab).filter(Grab.id == download.grab_id).first()
            arr_id = _g.arr_id if _g is not None else None
        prob_cfg = self._problematic_config(arr_id)
        if not prob_cfg.get("availability_enabled", False):
            return False
        avail_threshold = prob_cfg.get("availability_seconds", 0) or 0
        if avail_threshold <= 0:
            return False
        seeds = torrent_info.get("num_seeds", 0)
        peers = torrent_info.get("num_peers", 0)
        if not (seeds + peers == 0 and download.availability_zero_since is not None):
            return False
        now = time.time()
        if (now - download.availability_zero_since) < avail_threshold:
            return False
        name = torrent_info.get("name", torrent_info.get("hash"))
        tags = normalize_tags(torrent_info.get("tags"))
        cat = download.category or ""
        if is_protected(self.config, tags, cat, ""):
            self.logger.info(
                "{bold}Watchdog{reset} Skipping problematic-availability deletion of protected torrent {cyan}%s{reset}",
                name,
            )
            db.commit()
            return False
        if not self._delete_allowed(name):
            db.commit()
            return False
        if self._dry_run(name, "problematic_availability"):
            self._record_deletion()
            db.commit()
            return True
        self.download_client.delete_torrent(torrent_info["hash"], delete_files=True)
        self._record_deletion()
        download.deleted_at = now
        download.delete_reason = "problematic_availability"
        self.logger.info(
            "{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to problematic no-availability timeout",
            name,
        )
        if prob_cfg.get("policy_blacklist", False):
            self._blacklist_torrent(db, download, torrent_info, reason="problematic_availability")
        db.commit()
        return True

    def _check_speed_threshold(
        self,
        torrent_info: Dict[str, Any],
        download: Download,
        db,
        arr_id: Optional[str] = None,
    ) -> bool:
        """Check if torrent should be deleted due to slow download speed."""
        if arr_id is None and getattr(download, "grab_id", None):
            _g = db.query(Grab).filter(Grab.id == download.grab_id).first()
            arr_id = _g.arr_id if _g is not None else None
        prob_cfg = self._problematic_config(arr_id)
        if not prob_cfg.get("slow_speed_enabled", False):
            return False

        progress = torrent_info.get("progress", 0.0)
        if progress >= 1.0:
            if download.speed_below_threshold_since is not None:
                if (not self.config.get("dry_run", False)) or self.config.get("dry_run_track_state", False):
                    download.speed_below_threshold_since = None
                    db.commit()
            return False

        min_speed_kb = prob_cfg.get("slow_speed_kb", 10)
        min_speed_duration = prob_cfg.get("slow_speed_duration", 300)
        action = "delete"
        blacklist_on_delete = prob_cfg.get("policy_blacklist", False)

        dlspeed = torrent_info.get("dlspeed", 0)
        dlspeed_kb = dlspeed / 1024.0
        now = time.time()

        if dlspeed_kb < min_speed_kb:
            if download.speed_below_threshold_since is None:
                if (not self.config.get("dry_run", False)) or self.config.get("dry_run_track_state", False):
                    download.speed_below_threshold_since = now
                    db.commit()
            else:
                duration = now - download.speed_below_threshold_since
                if duration >= min_speed_duration and action == "delete":
                    tags = normalize_tags(torrent_info.get("tags"))
                    cat = download.category or ""
                    if is_protected(self.config, tags, cat, ""):
                        self.logger.info(
                            "{bold}Watchdog{reset} Skipping slow‑speed deletion of protected torrent {cyan}%s{reset}",
                            torrent_info.get("name", torrent_info["hash"])
                        )
                        return False
                    name = torrent_info.get("name", torrent_info["hash"])
                    if not self._delete_allowed(name):
                        return False
                    if self._dry_run(name, "slow_download_speed"):
                        self._record_deletion()
                        return True
                    self.download_client.delete_torrent(torrent_info["hash"], delete_files=True)
                    self._record_deletion()
                    download.deleted_at = now
                    download.delete_reason = "slow_download_speed"
                    self.logger.info(
                        "{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to slow download speed (%.1f KB/s for %.0f sec)",
                        torrent_info.get("name", torrent_info["hash"]), dlspeed_kb, duration
                    )
                    if blacklist_on_delete:
                        self._blacklist_torrent(db, download, torrent_info, reason="slow_download")
                    db.commit()
                    return True
        else:
            if download.speed_below_threshold_since is not None:
                if (not self.config.get("dry_run", False)) or self.config.get("dry_run_track_state", False):
                    download.speed_below_threshold_since = None
                    db.commit()
        return False

    def _blacklist_torrent(
        self,
        db,
        download: Download,
        torrent_info: Dict[str, Any],
        reason: str,
    ) -> None:
        """Add a blacklist entry for a torrent."""
        name = torrent_info.get("name", "")
        release_title = name
        arr_name = None
        grab_id = None
        if download.grab_id:
            grab = db.query(Grab).filter(Grab.id == download.grab_id).first()
            if grab:
                release_title = grab.release_title
                arr_name = grab.arr_name
                grab_id = grab.id
        blacklist = Blacklist(
            release_title=release_title,
            arr_name=arr_name,
            reason=reason,
            source="watchdog",
            blocked_at=time.time(),
            expires_at=None,
            grab_id=grab_id,
        )
        db.add(blacklist)
        self.logger.info("{bold}Watchdog{reset} Blacklisted release {cyan}%s{reset} due to %s", release_title, reason)

    def _delete_if_dangerous(
        self,
        db,
        download: Download,
        files: List[Dict[str, Any]],
        name: str,
        grab: Optional[Grab],
    ) -> bool:
        """Delete a torrent (and blacklist it) if its file list contains dangerous files.

        Args:
            db: Database session.
            download: Download record to update.
            files: File list from the download client.
            name: Torrent name (used for the blacklist entry).
            grab: Matching grab record (may be None).

        Returns:
            True if the torrent was deleted as malicious.
        """
        dangerous_exts = self.config.get("dangerous_extensions", [])
        if not has_dangerous_files(files, dangerous_exts):
            download.dangerous_files = 1
            return False
        if not self._delete_allowed(name):
            return False
        if self._dry_run(name, "malicious_file"):
            self._record_deletion()
            return True
        download.dangerous_files = 2
        download.deleted_at = time.time()
        download.delete_reason = "malicious"
        self.download_client.delete_torrent(download.hash, delete_files=True)
        self._record_deletion()
        blacklist = Blacklist(
            release_title=name,
            arr_name=grab.arr_name if grab else None,
            indexer=grab.indexer if grab else None,
            reason="malicious_file",
            source="file_scanner",
            blocked_at=time.time(),
        )
        db.add(blacklist)
        self.logger.warning("{bold}Watchdog{reset} Deleted malicious torrent {cyan}%s{reset}", name)
        return True

    def _arr_override_for(self, arr_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """Return the per-ARR deletion override for the given arr id, if any."""
        from services.watchdog_config import arr_override_for
        return arr_override_for(self.config, arr_id)

    def _problematic_config(self, arr_id: Optional[str] = None) -> Dict[str, Any]:
        """Return the effective problematic_torrents config for an arr."""
        from services.watchdog_config import problematic_config
        return problematic_config(self.config, arr_id)

    def _ignored_error_filters(self, arr_id: Optional[str] = None) -> List[str]:
        """Return ignored-error-message filters (lowercased) for an arr."""
        from services.watchdog_config import ignored_error_filters
        return ignored_error_filters(self.config, arr_id)

    def _torrent_error_text(self, torrent_info: Dict[str, Any]) -> str:
        """Extract a lowercased error message from a torrent_info dict."""
        from services.watchdog_config import torrent_error_text
        return torrent_error_text(torrent_info)

    def _is_ignored_error(self, torrent_info: Dict[str, Any], arr_id: Optional[str] = None) -> bool:
        """Return True if the torrent's error text matches an ignored filter."""
        from services.watchdog_config import is_ignored_error
        return is_ignored_error(self.config, torrent_info, arr_id)

    def _handle_new_torrent(self, db, torrent_info: Dict[str, Any]) -> None:
        """Process a new torrent, committing once on success."""
        try:
            self._handle_new_torrent_impl(db, torrent_info)
        except (RUNTIME_ERRORS + (SQLAlchemyError,)):
            db.rollback()
            raise
        else:
            db.commit()

    def _handle_new_torrent_impl(self, db, torrent_info: Dict[str, Any]) -> None:
        """Process a torrent that appears for the first time."""
        torrent_hash = torrent_info["hash"]
        name = torrent_info.get("name", "")
        category = torrent_info.get("category", "")
        save_path = torrent_info.get("save_path", "")
        total_size = torrent_info.get("total_size", 0)
        added_on = torrent_info.get("added_on", time.time())

        normalized_name = normalize_release_title(name)

        # Try to match grab, newest first and limited to a recent window for the
        # fuzzy passes (torrents normally appear in the client soon after grab).
        # The ILIKE fallback below stays unbounded for slow torrents.
        match_window = time.time() - 7 * 86400
        grabs = [g for g in self._get_cycle_grabs(db)
                if g.grabbed_at and g.grabbed_at > match_window]
        grabs.sort(key=lambda g: g.grabbed_at or 0, reverse=True)
        grab = None

        # 1st pass – exact normalised title match
        for g in grabs:
            if normalize_release_title(g.release_title) == normalized_name:
                grab = g
                break

        # 2nd pass – normalized title containment
        if not grab:
            for g in grabs:
                if normalize_release_title(g.release_title) in normalized_name:
                    grab = g
                    break

        # 3rd pass – token overlap (guarded against cross-episode false matches)
        if not grab:
            torrent_tokens = set(normalized_name.split())
            torrent_episodes = {t for t in torrent_tokens if re.match(r'^s\d+e\d+$', t, re.I)}
            for g in grabs:
                grab_tokens = set(normalize_release_title(g.release_title).split())
                grab_episodes = {t for t in grab_tokens if re.match(r'^s\d+e\d+$', t, re.I)}
                if torrent_episodes and grab_episodes and torrent_episodes != grab_episodes:
                    continue
                common = torrent_tokens & grab_tokens
                if len(common) >= len(grab_tokens) * 0.8:
                    grab = g
                    break

        # 3rd pass – broad case-insensitive substring search (over cached grabs)
        if not grab:
            candidates = [g for g in self._get_cycle_grabs(db)
                          if name.lower() in (g.release_title or "").lower()]
            candidates.sort(key=lambda g: g.grabbed_at or 0, reverse=True)
            grab = candidates[0] if candidates else None

        # --- Check for pending import (even if no grab) ---
        pending = db.query(PendingImport).filter(PendingImport.hash == torrent_hash).first()
        if pending:
            import_completed_at = pending.import_completed_at
            db.delete(pending)
            self.logger.info("{bold}Watchdog{reset} Applied pending import for {cyan}%s{reset}", torrent_hash)
        else:
            import_completed_at = None

        if grab:
            # Ignore torrents whose error text matches a configured filter.
            if self._is_ignored_error(torrent_info, getattr(grab, "arr_id", None)):
                self.logger.debug(
                    "{bold}Watchdog{reset} Ignoring torrent {cyan}%s{reset} (error text matches filter)", name
                )
                # Guard: only link the grab if its id is not already in use by another download.
                existing_grab_owner = db.query(Download).filter(Download.grab_id == grab.id).first()
                if existing_grab_owner is not None and existing_grab_owner.hash != torrent_hash:
                    self.logger.warning(
                        "{bold}Watchdog{reset} Grab ID {cyan}%d{reset} already associated with download {cyan}%s{reset}. "
                        "Ignored-error torrent {cyan}%s{reset} will be stored without a grab link.",
                        grab.id, existing_grab_owner.hash, torrent_hash,
                    )
                    ignored_error_grab_id = None
                else:
                    ignored_error_grab_id = grab.id
                download = Download(
                    hash=torrent_hash,
                    name=name,
                    grab_id=ignored_error_grab_id,
                    client_id=self.client_id,
                    added_to_client_at=added_on,
                    save_path=save_path,
                    total_size=total_size,
                    category=category,
                    ignored=False,
                    import_completed_at=None,
                )
                db.add(download)
                return

            # Check if this grab_id is already used by another download
            existing = db.query(Download).filter(Download.grab_id == grab.id).first()
            if existing:
                self.logger.warning(
                    "{bold}Watchdog{reset} Grab ID {cyan}%d{reset} already associated with download {cyan}%s{reset}. "
                    "New torrent {cyan}%s{reset} will be ignored.",
                    grab.id, existing.hash, torrent_hash
                )
                # Insert as ignored (no grab link) to avoid reprocessing
                download = Download(
                    hash=torrent_hash,
                    name=name,
                    grab_id=None,
                    client_id=self.client_id,
                    added_to_client_at=added_on,
                    save_path=save_path,
                    total_size=total_size,
                    category=category,
                    ignored=True,
                    import_completed_at=import_completed_at,
                )
                db.add(download)
                return

            grab_id = grab.id
            self.logger.info("{bold}Watchdog{reset} Matched new torrent {cyan}%s{reset} to grab ID {cyan}%d{reset}", name, grab_id)

            download = Download(
                hash=torrent_hash,
                name=name,
                grab_id=grab_id,
                client_id=self.client_id,
                added_to_client_at=added_on,
                save_path=save_path,
                total_size=total_size,
                category=category,
                dangerous_files=0,
                last_check=time.time(),
                ignored=False,
                import_completed_at=import_completed_at,
            )
            db.add(download)
            db.flush()

            # File scan for dangerous content
            try:
                files = self._cached_get_torrent_files(torrent_hash)
                dangerous_exts = self.config.get("dangerous_extensions", [])
                for f in files:
                    tf = TorrentFile(
                        hash=torrent_hash,
                        file_path=f.get("name", ""),
                        file_size=f.get("size", 0),
                        progress=f.get("progress", 0.0),
                        is_dangerous=has_dangerous_files([f], dangerous_exts),
                    )
                    db.add(tf)
                self._delete_if_dangerous(db, download, files, name, grab)
            except (RUNTIME_ERRORS + (SQLAlchemyError,)) as e:
                self.logger.error("{bold}Watchdog{reset} File scan failed for {cyan}%s{reset}: %s", torrent_hash, e)
        else:
            self.logger.warning("{bold}Watchdog{reset} No matching grab for {cyan}%s{reset} – marking as ignored", name)
            download = Download(
                hash=torrent_hash,
                name=name,
                grab_id=None,
                client_id=self.client_id,
                added_to_client_at=added_on,
                save_path=save_path,
                total_size=total_size,
                category=category,
                ignored=True,
                import_completed_at=import_completed_at,
            )
            db.add(download)


    def _handle_existing_torrent(self, db, torrent_info: Dict[str, Any]) -> None:
        """Process an existing torrent, committing once on success."""
        try:
            self._handle_existing_torrent_impl(db, torrent_info)
        except (RUNTIME_ERRORS + (SQLAlchemyError,)):
            db.rollback()
            raise
        else:
            db.commit()

    def _handle_existing_torrent_impl(self, db, torrent_info: Dict[str, Any]) -> None:
        """Process an already tracked torrent (apply policies, strikes, etc.)."""
        torrent_hash = torrent_info["hash"]
        name = torrent_info.get("name", torrent_hash)
        download = db.query(Download).filter(Download.hash == torrent_hash).first()
        if not download:
            return

        stalled_hours = self.config.get("stalled_import_hours", 0) or 0
        if (stalled_hours > 0 and download.import_completed_at is None
                and (download.added_to_client_at or 0)
                and time.time() - (download.added_to_client_at or 0) > stalled_hours * 3600):
            self.logger.warning(
                "{bold}Watchdog{reset} Stalled import detected for {cyan}%s{reset}", name
            )
            entry = {"hash": torrent_hash, "name": name}
            if entry not in self._stalled_imports:
                self._stalled_imports.append(entry)

        arr_id = None
        if download.grab_id:
            _g = db.query(Grab).filter(Grab.id == download.grab_id).first()
            if _g is not None:
                arr_id = _g.arr_id

        # A torrent previously flagged as malicious must never stay active: if
        # it reappears in the client (or was resurrected by an earlier cycle)
        # re-delete it instead of treating it as healthy.
        if download.dangerous_files == 2:
            if not self._delete_allowed(name):
                return
            if self._dry_run(name, "malicious"):
                self._record_deletion()
                return
            try:
                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                self._record_deletion()
            except RUNTIME_ERRORS as e:
                self.logger.debug(
                    "{bold}Watchdog{reset} Could not re-delete malicious torrent {cyan}%s{reset}: %s",
                    name, e,
                )
            download.deleted_at = time.time()
            download.delete_reason = "malicious"
            self.logger.warning(
                "{bold}Watchdog{reset} Re-deleted malicious torrent {cyan}%s{reset} (.exe/.scr/... detected)",
                name,
            )
            return

        # Resolve arr id from the grab, if any, for per-ARR filters.
        arr_id = None
        if download.grab_id:
            grab = db.query(Grab).filter(Grab.id == download.grab_id).first()
            if grab is not None:
                arr_id = grab.arr_id

        # Ignore torrents whose error text matches a configured filter.
        if self._is_ignored_error(torrent_info, arr_id):
            self.logger.debug(
                "{bold}Watchdog{reset} Skipping torrent {cyan}%s{reset} (error text matches filter)", name
            )
            return

        # Resurrect if previously deleted
        if download.deleted_at and not download.ignored:
            download.deleted_at = None
            download.delete_reason = None
            # A reappearing torrent gets a fresh availability/speed timer;
            # otherwise stale timers from its previous life can delete it
            # within seconds of re-adding.
            download.availability_zero_since = None
            download.speed_below_threshold_since = None
            self.logger.info("{bold}Watchdog{reset} Torrent {cyan}%s{reset} reappeared in client – undeleting", name)

        # Re-check ignored torrents
        if download.ignored:
            if name and name != download.name:
                download.name = name
            download.total_size = torrent_info.get("total_size", download.total_size)
            download.category = torrent_info.get("category", download.category)
            download.save_path = torrent_info.get("save_path", download.save_path)

            is_hash_like = (len(name) == 40 and all(c in "0123456789abcdef" for c in name.lower())) or len(name) < 10
            if is_hash_like:
                return

            normalized_name = normalize_release_title(name)
            match_window = time.time() - 7 * 86400
            grabs = [g for g in self._get_cycle_grabs(db)
                    if g.grabbed_at and g.grabbed_at > match_window]
            grabs.sort(key=lambda g: g.grabbed_at or 0, reverse=True)
            matched_grab = None
            # Prefer an exact normalised title match first.
            for g in grabs:
                if normalize_release_title(g.release_title) == normalized_name:
                    matched_grab = g
                    break
            # Then containment.
            if not matched_grab:
                for g in grabs:
                    if normalize_release_title(g.release_title) in normalized_name:
                        matched_grab = g
                        break
            # Then token overlap, guarded against cross-episode false matches.
            if not matched_grab:
                torrent_tokens = set(normalized_name.split())
                torrent_episodes = {t for t in torrent_tokens if re.match(r'^s\d+e\d+$', t, re.I)}
                for g in grabs:
                    grab_tokens = set(normalize_release_title(g.release_title).split())
                    grab_episodes = {t for t in grab_tokens if re.match(r'^s\d+e\d+$', t, re.I)}
                    if torrent_episodes and grab_episodes and torrent_episodes != grab_episodes:
                        continue
                    common = torrent_tokens & grab_tokens
                    if len(common) >= len(grab_tokens) * 0.8:
                        matched_grab = g
                        break
            # Fuzzy pass – handle slightly differing release names for ignored torrents.
            if not matched_grab:
                torrent_episodes = {t for t in normalized_name.split() if re.match(r'^s\d+e\d+$', t, re.I)}
                best_ratio = 0.0
                for g in grabs:
                    grab_norm = normalize_release_title(g.release_title)
                    grab_episodes = {t for t in grab_norm.split() if re.match(r'^s\d+e\d+$', t, re.I)}
                    if torrent_episodes and grab_episodes and torrent_episodes != grab_episodes:
                        continue
                    ratio = difflib.SequenceMatcher(None, normalized_name, grab_norm).ratio()
                    if ratio >= 0.85 and ratio > best_ratio:
                        best_ratio = ratio
                        matched_grab = g

            if matched_grab:
                # Guard: only assign grab_id if it is not already used by another download.
                existing = db.query(Download).filter(Download.grab_id == matched_grab.id).first()
                if existing is not None and existing.hash != download.hash:
                    self.logger.warning(
                        "{bold}Watchdog{reset} Grab ID {cyan}%d{reset} already associated with download {cyan}%s{reset}. "
                        "Previously ignored torrent {cyan}%s{reset} will remain ignored.",
                        matched_grab.id, existing.hash, torrent_hash,
                    )
                else:
                    download.grab_id = matched_grab.id
                    download.ignored = False
                    self.logger.info("{bold}Watchdog{reset} Matched previously ignored torrent {cyan}%s{reset} to grab {cyan}%d{reset}", name, matched_grab.id)
            else:
                self.logger.debug("{bold}Watchdog{reset} Ignored torrent {cyan}%s{reset} still unmatched", name)

            # Handle import-completed deletion for ignored (still unmatched) torrents.
            if download.ignored and download.import_completed_at:
                from config_loader import get_policy_for_torrent as _gpt
                from services.deletion_policy import should_delete_after_import as _sdai
                policy = _gpt(self.config, None, download.category or "")
                import_mode = policy.get("import_mode", "auto")
                tags = normalize_tags(torrent_info.get("tags"))
                cat = download.category or ""
                protected = is_protected(self.config, tags, cat, "")
                moved_files_gone = False
                if import_mode == "auto":
                    try:
                        files = self._cached_get_torrent_files(torrent_hash)
                        moved_files_gone = isinstance(files, list) and len(files) == 0
                    except RUNTIME_ERRORS:
                        moved_files_gone = False
                delete_after_move = (
                    bool(download.import_completed_at)
                    and not protected
                    and (import_mode == "move" or (import_mode == "auto" and moved_files_gone))
                )
                delete_after_import = (
                    _sdai(policy, bool(download.import_completed_at))
                    and not protected
                    and not delete_after_move
                )
                if delete_after_move or delete_after_import:
                    reason_label = "import_moved" if delete_after_move else "delete_after_import"
                    if not self._delete_allowed(name):
                        return
                    if self._dry_run(name, reason_label):
                        self._record_deletion()
                        return
                    try:
                        self.download_client.delete_torrent(torrent_hash, delete_files=True)
                    except RUNTIME_ERRORS as e:
                        self.logger.debug(
                            "{bold}Watchdog{reset} Could not delete ignored imported torrent {cyan}%s{reset}: %s",
                            name, e,
                        )
                    self._record_deletion()
                    download.deleted_at = time.time()
                    download.delete_reason = "policy_met"
                    self.logger.info(
                        "{bold}Watchdog{reset} Deleted ignored torrent {cyan}%s{reset} after import", name
                    )
                    return
            # Zero-progress timeout also applies to ignored (unmatched) torrents
            # stuck fetching metadata, so they do not linger in the client.
            problematic_cfg = self._problematic_config(None)
            zp_hours = problematic_cfg.get("zero_progress_timeout_hours", 0)
            zp_enabled = problematic_cfg.get("zero_progress_timeout_enabled", zp_hours > 0)
            if zp_enabled and zp_hours > 0 and not download.import_completed_at:
                progress = torrent_info.get("progress", 0.0)
                added_on = torrent_info.get("added_on", download.added_to_client_at or 0)
                if progress <= 0 and added_on and (time.time() - added_on) > zp_hours * 3600:
                    tags = normalize_tags(torrent_info.get("tags"))
                    cat = download.category or ""
                    if not is_protected(self.config, tags, cat, ""):
                        if self._delete_allowed(name):
                            if self._dry_run(name, "zero_progress"):
                                self._record_deletion()
                                return
                            try:
                                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                            except RUNTIME_ERRORS as e:
                                self.logger.debug(
                                    "{bold}Watchdog{reset} Could not delete ignored torrent {cyan}%s{reset}: %s",
                                    name, e,
                                )
                            self._record_deletion()
                            download.deleted_at = time.time()
                            download.delete_reason = "zero_progress"
                            self.logger.info(
                                "{bold}Watchdog{reset} Deleted ignored torrent {cyan}%s{reset} after %d hours with zero progress",
                                name, zp_hours,
                            )
                            return
            self.logger.debug("{bold}Watchdog{reset} Skipping ignored torrent {cyan}%s{reset}", name)
            return

        # Update basic fields
        if name and name != download.name:
            download.name = name
        download.save_path = torrent_info.get("save_path", download.save_path)
        download.category = torrent_info.get("category", download.category)
        download.total_size = torrent_info.get("total_size", download.total_size)
        download.last_check = time.time()

        # Ensure file list exists, and re-scan unchecked torrents: the initial
        # pre-emptive scan may have failed, or files may only now be visible.
        files_exist = db.query(TorrentFile).filter(TorrentFile.hash == torrent_hash).first()
        # Re-scan torrents that are not yet blocked, including ones previously
        # marked clean when their stored file list now contains a dangerous file.
        has_dangerous_row = (
            files_exist is not None
            and db.query(TorrentFile)
            .filter(TorrentFile.hash == torrent_hash, TorrentFile.is_dangerous.is_(True))
            .first()
            is not None
        )
        if not files_exist or download.dangerous_files == 0 or (download.dangerous_files == 1 and has_dangerous_row):
            try:
                files = self._cached_get_torrent_files(torrent_hash)
                dangerous_exts = self.config.get("dangerous_extensions", [])
                if not files_exist:
                    for f in files:
                        tf = TorrentFile(
                            hash=torrent_hash,
                            file_path=f.get("name", ""),
                            file_size=f.get("size", 0),
                            progress=f.get("progress", 0.0),
                            is_dangerous=has_dangerous_files([f], dangerous_exts),
                        )
                        db.add(tf)
                    self.logger.debug("{bold}Watchdog{reset} Fetched file list for existing torrent {cyan}%s{reset}", name)
                else:
                    # Refresh stored verdicts so config changes are reflected.
                    existing = {
                        tf.file_path: tf
                        for tf in db.query(TorrentFile).filter(TorrentFile.hash == torrent_hash).all()
                    }
                    for f in files:
                        path = f.get("name", "")
                        if path in existing:
                            existing[path].is_dangerous = has_dangerous_files([f], dangerous_exts)
                            existing[path].file_size = f.get("size", existing[path].file_size)
                            existing[path].progress = f.get("progress", existing[path].progress)
                        else:
                            db.add(TorrentFile(
                                hash=torrent_hash,
                                file_path=path,
                                file_size=f.get("size", 0),
                                progress=f.get("progress", 0.0),
                                is_dangerous=has_dangerous_files([f], dangerous_exts),
                            ))
                if download.dangerous_files in (0, 1):
                    scan_grab = None
                    if download.grab_id:
                        scan_grab = db.query(Grab).filter(Grab.id == download.grab_id).first()
                    if self._delete_if_dangerous(db, download, files, name, scan_grab):
                        return
            except (RUNTIME_ERRORS + (SQLAlchemyError,)) as e:
                self.logger.warning("{bold}Watchdog{reset} Could not fetch files for {cyan}%s{reset}: %s", name, e)

        # General Cleanup: Torrent Age
        general_cleanup = self.config.get("general_cleanup", {})
        max_age_days = general_cleanup.get("torrent_age_days", 0)
        if max_age_days > 0:
            added_on = torrent_info.get("added_on", 0)
            tags = normalize_tags(torrent_info.get("tags"))
            cat = download.category or ""
            if is_protected(self.config, tags, cat, ""):
                self.logger.info("{bold}Watchdog{reset} Skipping age deletion of protected torrent {cyan}%s{reset}", name)
                return
            if added_on and (time.time() - added_on) > max_age_days * 86400:
                if not self._delete_allowed(name):
                    return
                if self._dry_run(name, "torrent_age"):
                    self._record_deletion()
                    return
                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                self._record_deletion()
                download.deleted_at = time.time()
                download.delete_reason = "torrent_age"
                self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to age (older than %d days)", name, max_age_days)
                return

        # Error State Check
        problematic_cfg = self._problematic_config(arr_id)
        state = torrent_info.get("state", "")
        if state == "error" and problematic_cfg.get("error_state_enabled", False):
            tags = normalize_tags(torrent_info.get("tags"))
            cat = download.category or ""
            if is_protected(self.config, tags, cat, ""):
                self.logger.info("{bold}Watchdog{reset} Skipping error‑state deletion of protected torrent {cyan}%s{reset}", name)
                return
            if not self._delete_allowed(name):
                return
            if self._dry_run(name, "error_state"):
                self._record_deletion()
                return
            # Non-destructive: keep files, move to a problem category if possible
            # Non-destructive: keep the torrent and its files, just move it to a
            # problem category so the user can inspect it.
            try:
                self.download_client.set_torrent_category(torrent_hash, "problematic")
            except RUNTIME_ERRORS as e:
                self.logger.debug("{bold}Watchdog{reset} Could not move torrent to problem category: %s", e)
            download.deleted_at = time.time()
            download.delete_reason = "error_state"
            self._record_deletion()
            self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to error state", name)
            return

        # Maximum Download Time Check
        max_download_hours = problematic_cfg.get("max_download_time_hours", 0)
        max_download_enabled = problematic_cfg.get("max_download_time_enabled", max_download_hours > 0)
        if max_download_enabled and max_download_hours > 0 and not download.import_completed_at:
            added_on = torrent_info.get("added_on", 0)
            if added_on and (time.time() - added_on) > max_download_hours * 3600:
                tags = normalize_tags(torrent_info.get("tags"))
                cat = download.category or ""
                if is_protected(self.config, tags, cat, ""):
                    self.logger.info("{bold}Watchdog{reset} Skipping max‑download‑time deletion of protected torrent {cyan}%s{reset}", name)
                    return
                if not self._delete_allowed(name):
                    return
                if self._dry_run(name, "max_download_time"):
                    self._record_deletion()
                    return
                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                self._record_deletion()
                download.deleted_at = time.time()
                download.delete_reason = "max_download_time"
                self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} after exceeding max download time (%d hours)", name, max_download_hours)
                return

        # Zero-progress timeout: catches torrents stuck fetching metadata (0% progress).
        zero_progress_hours = problematic_cfg.get("zero_progress_timeout_hours", 0)
        zero_progress_enabled = problematic_cfg.get("zero_progress_timeout_enabled", zero_progress_hours > 0)
        if zero_progress_enabled and zero_progress_hours > 0 and not download.import_completed_at:
            progress = torrent_info.get("progress", 0.0)
            added_on = torrent_info.get("added_on", 0)
            if progress <= 0 and added_on and (time.time() - added_on) > zero_progress_hours * 3600:
                tags = normalize_tags(torrent_info.get("tags"))
                cat = download.category or ""
                if is_protected(self.config, tags, cat, ""):
                    self.logger.info("{bold}Watchdog{reset} Skipping zero-progress deletion of protected torrent {cyan}%s{reset}", name)
                    return
                if not self._delete_allowed(name):
                    return
                if self._dry_run(name, "zero_progress"):
                    self._record_deletion()
                    return
                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                self._record_deletion()
                download.deleted_at = time.time()
                download.delete_reason = "zero_progress"
                self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} after %d hours with zero progress", name, zero_progress_hours)
                return

        # Problematic idle timeout (no upload activity)
        if self._check_problematic_idle(torrent_info, download, db, arr_id=arr_id):
            return

        # Problematic no-availability timeout (zero seeds/peers)
        if self._check_problematic_availability(torrent_info, download, db, arr_id=arr_id):
            return

        # Speed threshold cleanup
        if self._check_speed_threshold(torrent_info, download, db, arr_id=arr_id):
            return

        # Extract tags and tracker domain
        tags = normalize_tags(torrent_info.get("tags"))
        tracker_domain = ""
        try:
            trackers = self._cached_get_torrent_trackers(torrent_hash)
            if trackers:
                tracker_url = trackers[0].get("url", "")
                if tracker_url:
                    tracker_domain = extract_domain(tracker_url)
        except RUNTIME_ERRORS as e:
            self.logger.debug("{bold}Watchdog{reset} Could not fetch trackers for {cyan}%s{reset}: %s", name, e)

        protected = is_protected(self.config, tags, download.category, tracker_domain)

        # Availability tracking
        seeds = torrent_info.get("num_seeds", 0)
        peers = torrent_info.get("num_peers", 0)
        if seeds + peers == 0:
            if download.availability_zero_since is None:
                download.availability_zero_since = time.time()
        else:
            download.availability_zero_since = None

        # Grace period: only count stalls for torrents older than stall_min_age
        # (already enforced by is_stalled). Strike reset on recovery is handled below.

        # Strike system
        progress = torrent_info.get("progress", 0.0)
        added_on = torrent_info.get("added_on", 0)
        age = time.time() - added_on
        prob_cfg = self._problematic_config(arr_id)
        stalled_enabled = prob_cfg.get("stalled_enabled", False)
        stall_min_age = prob_cfg.get("stalled_min_age", 300)
        stall_progress_threshold = prob_cfg.get("stalled_min_progress", 0.05)

        is_stalled = stalled_enabled and (state in STALL_STATES and progress < stall_progress_threshold and age > stall_min_age)

        policy = get_policy_for_torrent(self.config, arr_id, download.category, tracker_domain)
        strike_threshold = policy.get("strike_threshold", 3)
        strike_action = policy.get("strike_action", "delete")
        strike_blacklist = policy.get("strike_blacklist", False)

        if is_stalled:
            if (not self.config.get("dry_run", False)) or self.config.get("dry_run_track_state", False):
                download.stall_strikes += 1
            self.logger.debug("{bold}Watchdog{reset} Torrent {cyan}%s{reset} stalled, strike %d/%d", name, download.stall_strikes, strike_threshold)
            if protected:
                self.logger.info("{bold}Watchdog{reset} Skipping stall‑strike deletion of protected torrent {cyan}%s{reset}", name)
                return
            if download.stall_strikes >= strike_threshold and strike_action == "delete":
                if not self._delete_allowed(name):
                    return
                if self._dry_run(name, "stalled_strikes"):
                    self._record_deletion()
                    return
                self.download_client.delete_torrent(torrent_hash, delete_files=True)
                self._record_deletion()
                download.deleted_at = time.time()
                download.delete_reason = "stalled_strikes"
                self.logger.info("{bold}Watchdog{reset} Deleted stalled torrent {cyan}%s{reset} after %d strikes", name, download.stall_strikes)
                if strike_blacklist:
                    release_title = name
                    blacklist_arr_name = None
                    blacklist_grab_id = None
                    if download.grab_id:
                        grab = db.query(Grab).filter(Grab.id == download.grab_id).first()
                        if grab:
                            release_title = grab.release_title
                            blacklist_arr_name = grab.arr_name
                            blacklist_grab_id = grab.id
                    blacklist_entry = Blacklist(
                        release_title=release_title,
                        arr_name=blacklist_arr_name,
                        reason="stalled",
                        source="watchdog",
                        blocked_at=time.time(),
                        expires_at=None,
                        grab_id=blacklist_grab_id,
                    )
                    db.add(blacklist_entry)
                    self.logger.info("{bold}Watchdog{reset} Blacklisted release {cyan}%s{reset} due to stall strikes", release_title)
                self._trigger_search(db, download, torrent_info, "stalled_strikes")
                return
        else:
            if download.stall_strikes > 0:
                if (not self.config.get("dry_run", False)) or self.config.get("dry_run_track_state", False):
                    download.stall_strikes = 0
                self.logger.debug("{bold}Watchdog{reset} Torrent {cyan}%s{reset} no longer stalled, resetting strikes", name)

        # Normal Deletion Policy (guards for min_seeders/upload_amount_bytes are
        # handled inside the policy engine as deletion vetoes)
        import_mode = policy.get("import_mode", "auto")

        # Detect whether *Arr moved the files (import_mode=auto): if the import
        # completed but the torrent's files are gone from the client, treat it
        # as a move and delete immediately (with search/blocklist side effects).
        moved_files_gone = False
        if import_mode == "auto" and download.import_completed_at:
            try:
                files = self._cached_get_torrent_files(torrent_hash)
            except RUNTIME_ERRORS:
                files = []
            moved_files_gone = isinstance(files, list) and len(files) == 0

        delete_after_move = (
            bool(download.import_completed_at)
            and not protected
            and (
                import_mode == "move"
                or (import_mode == "auto" and moved_files_gone)
            )
        )

        delete_after_import = (
            should_delete_after_import(policy, bool(download.import_completed_at))
            and not protected
            and not delete_after_move
        )
        should_delete = should_delete_torrent(
            torrent_info, policy, protected, download.availability_zero_since,
            import_completed=False
        )

        self.logger.debug(
            "{bold}Watchdog{reset} Torrent {cyan}%s{reset} (%s): delete=%s, policy=%s, ratio=%.2f, seeds=%d, peers=%d, "
            "import=%s, protected=%s",
            name, torrent_hash, should_delete, policy.get("delete_policy"),
            torrent_info.get("ratio", 0.0), seeds, peers,
            "yes" if download.import_completed_at else "no",
            protected
        )

        if delete_after_move:
            if not self._delete_allowed(name):
                return
            if self._dry_run(name, "import_moved"):
                self._record_deletion()
                return
            self.download_client.delete_torrent(torrent_hash, delete_files=True)
            self._record_deletion()
            download.deleted_at = time.time()
            download.delete_reason = "policy_met"
            if policy.get("policy_blacklist", False):
                self._blacklist_torrent(db, download, torrent_info, reason="policy_deletion")
            self._trigger_search(db, download, torrent_info, "policy_met")
            self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} after import (files moved)", name)
        elif delete_after_import:
            if not self._delete_allowed(name):
                return
            if self._dry_run(name, "delete_after_import"):
                self._record_deletion()
                return
            self.download_client.delete_torrent(torrent_hash, delete_files=True)
            self._record_deletion()
            download.deleted_at = time.time()
            download.delete_reason = "policy_met"
            self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} after import (delete-after-import)", name)
        elif should_delete:
            if not self._delete_allowed(name):
                return
            if self._dry_run(name, "policy_met"):
                self._record_deletion()
                return
            self.download_client.delete_torrent(torrent_hash, delete_files=True)
            self._record_deletion()
            download.deleted_at = time.time()
            download.delete_reason = "policy_met"
            if policy.get("policy_blacklist", False):
                self._blacklist_torrent(db, download, torrent_info, reason="policy_deletion")
            self._trigger_search(db, download, torrent_info, "policy_met")
            self.logger.info("{bold}Watchdog{reset} Deleted torrent {cyan}%s{reset} due to policy {cyan}%s{reset}", name, policy.get("delete_policy"))

    def _prune_old_grabs(self, db) -> None:
        """Delete grab records older than retention period."""
        retention_days = self.config.get("grabs_retention_days", 30)
        if retention_days <= 0:
            return
        cutoff = time.time() - (retention_days * 86400)
        deleted = db.query(Grab).filter(Grab.grabbed_at < cutoff).delete()
        if deleted:
            self.logger.info("{bold}Watchdog{reset} Pruned {cyan}%d{reset} old grabs", deleted)

    def _cleanup_pending_imports(self, db) -> None:
        """Delete pending imports older than configured hours."""
        cleanup_hours = self.config.get("pending_imports_cleanup_hours", 1)
        if cleanup_hours <= 0:
            return
        cutoff = time.time() - (cleanup_hours * 3600)
        deleted = db.query(PendingImport).filter(PendingImport.created_at < cutoff).delete()
        if deleted:
            self.logger.info("{bold}Watchdog{reset} Cleaned up {cyan}%d{reset} stale pending imports", deleted)


    def _trigger_search(self, db, download: Download, torrent_info: Dict[str, Any], delete_reason: str) -> None:
        """Trigger a search in the *Arr for a replacement."""
        if not download.grab_id:
            return
        grab = db.query(Grab).filter(Grab.id == download.grab_id).first()
        if not grab:
            return
        arr_name = grab.arr_name
        media_id = grab.media_id
        media_type = grab.media_type
        arr_client = self.arr_clients.get(arr_name)
        if not arr_client:
            self.logger.warning("{bold}Watchdog{reset} No client for {cyan}%s{reset} to trigger search", arr_name)
            return
        policy = get_policy_for_torrent(self.config, arr_name, download.category)
        if policy.get("search_on_delete", False):
            arr_client.search_for_media(media_type, int(media_id))
