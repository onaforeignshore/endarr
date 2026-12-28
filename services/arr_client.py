"""Base and specific *Arr API clients."""

import logging
import threading
import time
from typing import Any, Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from utils.retry import retry_call

logger = logging.getLogger(__name__)


class ArrClient:
    """Base client for *Arr APIs (Sonarr, Radarr, Lidarr)."""

    def __init__(self, base_url: str, api_key: str, timeout: int = 30,
                 retry_retries: int = 3, retry_base_delay: float = 0.5,
                 retry_factor: float = 2.0, rate_limit_rps: float = 0.0) -> None:
        """Initialise the ARR client.

        Args:
            base_url: Root URL of the *Arr service (e.g., "http://sonarr:8989").
            api_key: API key from the *Arr settings.
            timeout: Request timeout in seconds.
            retry_retries: Number of retry attempts for ArrClient requests.
            retry_base_delay: Base delay in seconds for ArrClient retries.
            retry_factor: Backoff factor for ArrClient retries.
        """
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.timeout = timeout
        self.retry_retries = retry_retries
        self.retry_base_delay = retry_base_delay
        self.retry_factor = retry_factor
        self.rate_limit_rps = rate_limit_rps or 0.0
        self._rate_limit_lock = threading.Lock()
        self._last_request_time = 0.0
        self.session = self._create_session()

    def _create_session(self) -> requests.Session:
        """Create a requests session with retry strategy.

        Returns:
            Configured requests Session.
        """
        session = requests.Session()
        session.headers.update({"X-Api-Key": self.api_key})
        retries = Retry(total=self.retry_retries, backoff_factor=self.retry_base_delay,
                        status_forcelist=[500, 502, 503, 504])
        session.mount('http://', HTTPAdapter(max_retries=retries))
        session.mount('https://', HTTPAdapter(max_retries=retries))
        return session

    # API route prefix set by the subclasses ("/api/v3" for Sonarr and
    # Radarr, "/api/v1" for Lidarr).
    _api_version: str = ""

    def _prefix(self, endpoint: str) -> str:
        """Apply the API version prefix unless the endpoint already has one."""
        if endpoint.startswith("/api/") or not self._api_version:
            return endpoint
        return f"{self._api_version}{endpoint}"

    def _request(self, method: str, endpoint: str, **kwargs) -> Optional[Dict[str, Any]]:
        """Make an API request and return JSON response.

        Args:
            method: HTTP method (GET, POST, DELETE).
            endpoint: API endpoint (e.g., "/system/status").
            **kwargs: Additional arguments for requests.

        Returns:
            JSON response as dict, or None on error or 204 No Content.

        Raises:
            RequestException: For network errors (logged, returns None).
        """
        url = f"{self.base_url}{self._prefix(endpoint)}"

        if self.rate_limit_rps and self.rate_limit_rps > 0:
            min_interval = 1.0 / self.rate_limit_rps
            with self._rate_limit_lock:
                now = time.monotonic()
                wait = min_interval - (now - self._last_request_time)
                if wait > 0:
                    time.sleep(wait)
                self._last_request_time = time.monotonic()

        def _do():
            resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            resp.raise_for_status()
            return resp

        try:
            resp = retry_call(
                _do, retries=self.retry_retries, base_delay=self.retry_base_delay,
                factor=self.retry_factor,
                exceptions=(requests.exceptions.RequestException,),
                logger=logger,
            )
        except requests.exceptions.RequestException as e:
            logger.error("{bold}ArrClient{reset} {red}[ERROR]{reset} %s %s: %s", method, url, e)
            return None
        if resp.status_code == 204:  # No content
            return None
        try:
            return resp.json()
        except (ValueError, requests.exceptions.JSONDecodeError):
            logger.debug("{bold}ArrClient{reset} Non-JSON response from %s: %r", url, resp.text[:200])
            return None

    def get(self, endpoint: str, params: Optional[Dict] = None) -> Optional[Dict[str, Any]]:
        """Perform a GET request.

        Args:
            endpoint: API endpoint.
            params: Query parameters.

        Returns:
            JSON response or None.
        """
        return self._request("GET", endpoint, params=params)

    def post(self, endpoint: str, data: Optional[Dict] = None) -> Optional[Dict[str, Any]]:
        """Perform a POST request.

        Args:
            endpoint: API endpoint.
            data: JSON payload.

        Returns:
            JSON response or None.
        """
        return self._request("POST", endpoint, json=data)

    def put(self, endpoint: str, data: Optional[Dict] = None) -> Optional[Dict[str, Any]]:
        """Perform a PUT request.

        Args:
            endpoint: API endpoint.
            data: JSON payload.

        Returns:
            JSON response or None.
        """
        return self._request("PUT", endpoint, json=data)

    def delete(self, endpoint: str, params: Optional[Dict] = None) -> bool:
        """Perform a DELETE request.

        Args:
            endpoint: API endpoint.
            params: Query parameters.

        Returns:
            True if successful (2xx), False otherwise.
        """
        url = f"{self.base_url}{self._prefix(endpoint)}"

        def _do():
            resp = self.session.delete(url, timeout=self.timeout, params=params)
            resp.raise_for_status()
            return True

        try:
            return retry_call(
                _do, retries=self.retry_retries, base_delay=self.retry_base_delay,
                factor=self.retry_factor,
                exceptions=(requests.exceptions.RequestException,),
                logger=logger,
            )
        except requests.exceptions.RequestException as e:
            logger.error("{bold}ArrClient{reset} {red}[ERROR]{reset} DELETE %s: %s", url, e)
            return False

    def health(self) -> bool:
        """Check if the *Arr service is reachable and API key is valid.

        Uses /system/status endpoint (common across all *Arr apps).

        Returns:
            True if healthy, False otherwise.
        """
        status = self.get("/system/status")
        if status and "version" in status:
            logger.debug("{bold}ArrClient{reset} Health check OK for %s (version %s)", self.base_url, status["version"])
            return True
        return False

    # Per-app query parameter for including queue items whose media is
    # unknown (verified 2026-10-26 against each app's QueueController on
    # develop): the three apps spell it differently, and the base name
    # Endarr used before - "includeUnknown" - is ignored by all of them.
    queue_include_unknown_param: Optional[str] = None

    def get_queue(self, include_unknown: bool = True) -> Optional[List[Dict]]:
        """Get download queue.

        Args:
            include_unknown: Include unknown items.

        Returns:
            List of queue records, or None on error.
        """
        # The API pages the queue and defaults to 10 records; ask for more
        # explicitly instead of silently truncating.
        params: Dict[str, Any] = {"page": 1, "pageSize": 200}
        if self.queue_include_unknown_param:
            params[self.queue_include_unknown_param] = "true" if include_unknown else "false"
        result = self.get("/queue", params=params)
        return result.get("records") if result else None

    def get_history(self, page: int = 1, page_size: int = 50) -> Optional[List[Dict]]:
        """Get history (grabs, downloads, failures).

        Args:
            page: Page number.
            page_size: Items per page.

        Returns:
            List of history records, or None on error.
        """
        params = {"page": page, "pageSize": page_size}
        result = self.get("/history", params=params)
        return result.get("records") if result else None

    def reject_release(
        self,
        release_title: str,
        reason: str = "Blacklisted by Endarr",
        download_id: Optional[str] = None,
    ) -> bool:
        """Blocklist a grabbed release in the *Arr that sent it.

        The *Arr API has no reject-by-title endpoint: POST /release/push
        is a download-push API (its validator demands title, an URL or
        magnet, protocol and publish date, and a valid push makes the
        *Arr DOWNLOAD the release; Rejected/Rejections are outputs of
        the decision engine, not inputs). Blacklisted grabs are therefore
        blocklisted through the queue instead - verified 2026-10-26
        against Sonarr/Radarr/Lidarr QueueController on develop:
        DELETE /queue/{id}?blocklist=true removes the item from the
        download client and blocklists it.

        Args:
            release_title: Title of the release (for logging).
            reason: Rejection reason (logged; the queue API has no
                per-item reason field).
            download_id: The *Arr downloadId from the webhook payload;
                the queue item is matched on it.

        Returns:
            True if the queue item was blocklisted, False otherwise.
        """
        if not download_id:
            logger.warning(
                "{bold}ArrClient{reset} Cannot blocklist {cyan}%s{reset}: no downloadId in the webhook payload",
                release_title,
            )
            return False
        record = self._find_queue_record(download_id)
        if record is None:
            logger.warning(
                "{bold}ArrClient{reset} No queue item for {cyan}%s{reset} (downloadId=%s); nothing to blocklist",
                release_title, download_id,
            )
            return False
        if self._api_version == "/api/v5":
            params = {
                "removalMethod": "RemoveFromClient",
                "blocklistMethod": "BlocklistOnly",
            }
        else:
            params = {"blocklist": "true", "skipRedownload": "true"}
        ok = self.delete(
            f"/queue/{record['id']}",
            params=params,
        )
        if ok:
            logger.info(
                "{bold}ArrClient{reset} Blocklisted {cyan}%s{reset} on %s (%s)",
                release_title, self.base_url, reason,
            )
        return ok

    def _find_queue_record(
        self, download_id: str, page_size: int = 200, max_pages: int = 5
    ) -> Optional[Dict[str, Any]]:
        """Find a queue record by its downloadId, newest first.

        Args:
            download_id: The *Arr downloadId to match (case-insensitive).
            page_size: Records per page.
            max_pages: Bound on the pages scanned.

        Returns:
            The queue record dict, or None when not found.
        """
        for page in range(1, max_pages + 1):
            params = {
                "page": page,
                "pageSize": page_size,
                "sortKey": "added",
                "sortDirection": "descending",
            }
            if self.queue_include_unknown_param:
                params[self.queue_include_unknown_param] = "true"
            result = self.get("/queue", params=params)
            records = (result or {}).get("records") or []
            for record in records:
                if str(record.get("downloadId") or "").lower() == str(download_id or "").lower():
                    return record
            if len(records) < page_size:
                break
        return None

    def unmonitor_media(self, media_type: str, ids: Any) -> bool:
        """Unmonitor one or more media items on this *Arr instance.

        Args:
            media_type: "movie", "episode", or "album".
            ids: A single id or a list of ids to unmonitor.

        Returns:
            True if the request succeeded, False otherwise.
        """
        try:
            id_list = [int(x) for x in (ids if isinstance(ids, (list, tuple)) else [ids])]
        except (TypeError, ValueError):
            return False
        if not id_list:
            return False
        endpoint = getattr(self, "unmonitor_endpoint", None)
        key = getattr(self, "unmonitor_ids_key", None)
        if not endpoint or not key:
            return False
        return self.put(endpoint, data={key: id_list, "monitored": False}) is not None

    def search_for_media(self, media_type: str, media_id: int) -> bool:
        """Trigger a search based on media type.

        Args:
            media_type: "movie", "episode", or "album".
            media_id: ID of the media item.

        Returns:
            True if command was accepted, False otherwise.
        """
        if media_type == "movie":
            payload = {"name": "MoviesSearch", "movieIds": [media_id]}
            endpoint = "/command"
        elif media_type == "episode":
            # Sonarr uses SeriesSearch (searches all episodes of a series)
            payload = {"name": "SeriesSearch", "seriesId": media_id}
            endpoint = "/command"
        elif media_type == "album":
            payload = {"name": "AlbumSearch", "albumIds": [media_id]}
            endpoint = "/command"
        else:
            logger.warning("{bold}ArrClient{reset} Unknown media type {cyan}%s{reset}", media_type)
            return False
        result = self.post(endpoint, data=payload)
        if result is not None:
            logger.info("{bold}ArrClient{reset} Triggered search for %s ID %d on %s", media_type, media_id, self.base_url)
        return result is not None


class SonarrClient(ArrClient):
    """Sonarr API client (v3 by default; v5 on request)."""

    queue_include_unknown_param = "includeUnknownSeriesItems"
    unmonitor_endpoint = "/episode/monitor"
    unmonitor_ids_key = "episodeIds"

    def get_episode_ids_for_file(self, episode_file_id: Any) -> List[int]:
        """Return the episode ids attached to an episode file.

        Sonarr's Download webhook normally carries the ``episodes`` array,
        but when it is missing we can recover the ids from the episode file
        record (``GET /episodefile/{id}``).
        """
        try:
            efid = int(episode_file_id)
        except (TypeError, ValueError):
            return []
        result = self.get(f"/episodefile/{efid}")
        if not isinstance(result, dict):
            return []
        ids = []
        for ep in (result.get("episodes") or []):
            if isinstance(ep, dict) and ep.get("id") is not None:
                try:
                    ids.append(int(ep["id"]))
                except (TypeError, ValueError):
                    continue
        return ids

    def __init__(self, base_url: str, api_key: str, timeout: int = 30,
                 api_version: Optional[str] = None,
                 retry_retries: int = 3, retry_base_delay: float = 0.5,
                 retry_factor: float = 2.0, rate_limit_rps: float = 0.0) -> None:
        """Initialise Sonarr client.

        Args:
            base_url: Base URL of Sonarr.
            api_key: API key.
            timeout: Request timeout.
            api_version: "v3" or "v5". None (default) keeps v3.
            retry_retries: Number of retry attempts for ArrClient requests.
            retry_base_delay: Base delay in seconds for ArrClient retries.
            retry_factor: Backoff factor for ArrClient retries.
            rate_limit_rps: Optional requests-per-second limit.
        """
        super().__init__(base_url, api_key, timeout,
                         retry_retries=retry_retries,
                         retry_base_delay=retry_base_delay,
                         retry_factor=retry_factor,
                         rate_limit_rps=rate_limit_rps)
        self._api_version = "/api/v5" if api_version == "v5" else "/api/v3"

    def detect_api_version(self) -> str:
        """Detect the Sonarr API version from /system/status.

        Returns:
            "v5" or "v3".
        """
        # Try v5 first; fall back to v3.
        self._api_version = "/api/v5"
        status = self.get("/system/status")
        if status and "version" in status:
            self._api_version = "/api/v5"
            return "v5"
        self._api_version = "/api/v3"
        status = self.get("/system/status")
        if status and "version" in status:
            self._api_version = "/api/v3"
            return "v3"
        self._api_version = "/api/v3"
        return "v3"


class RadarrClient(ArrClient):
    """Radarr API client (v3 by default; v5 on request)."""

    queue_include_unknown_param = "includeUnknownMovieItems"
    unmonitor_endpoint = "/movie/editor"
    unmonitor_ids_key = "movieIds"

    def __init__(self, base_url: str, api_key: str, timeout: int = 30,
                 api_version: Optional[str] = None,
                 retry_retries: int = 3, retry_base_delay: float = 0.5,
                 retry_factor: float = 2.0, rate_limit_rps: float = 0.0) -> None:
        """Initialise Radarr client."""
        super().__init__(base_url, api_key, timeout,
                         retry_retries=retry_retries,
                         retry_base_delay=retry_base_delay,
                         retry_factor=retry_factor,
                         rate_limit_rps=rate_limit_rps)
        self._api_version = "/api/v5" if api_version == "v5" else "/api/v3"

    def detect_api_version(self) -> str:
        """Detect the Radarr API version from /system/status.

        Returns:
            "v5" or "v3".
        """
        self._api_version = "/api/v5"
        status = self.get("/system/status")
        if status and "version" in status:
            self._api_version = "/api/v5"
            return "v5"
        self._api_version = "/api/v3"
        status = self.get("/system/status")
        if status and "version" in status:
            self._api_version = "/api/v3"
            return "v3"
        self._api_version = "/api/v3"
        return "v3"


class LidarrClient(ArrClient):
    """Lidarr API client (v1)."""

    queue_include_unknown_param = "includeUnknownArtistItems"
    unmonitor_endpoint = "/album/monitor"
    unmonitor_ids_key = "albumIds"

    def __init__(self, base_url: str, api_key: str, timeout: int = 30,
                 retry_retries: int = 3, retry_base_delay: float = 0.5,
                 retry_factor: float = 2.0, rate_limit_rps: float = 0.0) -> None:
        """Initialise Lidarr client."""
        super().__init__(base_url, api_key, timeout,
                         retry_retries=retry_retries,
                         retry_base_delay=retry_base_delay,
                         retry_factor=retry_factor,
                         rate_limit_rps=rate_limit_rps)
        self._api_version = "/api/v1"