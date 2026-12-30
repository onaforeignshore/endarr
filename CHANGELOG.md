## [Unreleased]

## [0.3.2] - 2026-12-30

### Security

- **Patched CVE-listed dependencies** – pinned the Docker base image to Python 3.12 on Alpine 3.25 and pinned Werkzeug 3.1.9, Mako 1.4.3, certifi 2026.11.20 and urllib3 2.8.1. No application code changes were needed.

## [0.3.1] - 2026-12-29

### Added

- **Bulk actions on queue and blacklist** – checkboxes and select-all on the current page, with bulk Mark as Imported, Delete and Blacklist on the queue page and bulk Remove on the blacklist page. Backed by batch endpoints for import, blacklist and removal.

### Fixed

- **Reappearing torrents no longer inherit stale timers** – when a previously deleted torrent reappeared in the download client, Endarr cleared `deleted_at` but kept the old `availability_zero_since` and `speed_below_threshold_since` values, so it could be deleted within seconds of re-adding. Those timers are now reset on reappearance, and the new torrent starts a fresh availability/speed window.
- **Blacklist matching handles truncated *Arr titles** – Sonarr can send an ellipsis-truncated `releaseTitle` that no longer equals the full blacklisted title, so a blacklisted release could be re-grabbed. Blacklist matching now recognises truncated titles and matches them by their normalised prefix, while still keeping distinct scene groups separate for complete titles.

### Changed

- **Hide empty selection counter** – the "N selected" label on the queue and blacklist pages now hides together with the bulk action buttons when nothing is selected, instead of showing "0 selected".


## [0.3.0] - 2026-12-29

### Changed

- Version bump to 0.3.0.

## [0.2.0] - 2026-12-26

### Added

- **Manual grab claim for ignored torrents** – an ignored (unmatched) torrent now shows a "Claim matching grab" action in the queue. It re-links the torrent to a matching grab only when that grab's previous owner is already deleted or imported, so two active torrents never share one grab. Useful for redownloads or replacement releases.
- **Zero-progress timeout** – torrents that stay at 0% progress for a configured number of hours are deleted. Useful for torrents stuck on fetching metadata, without affecting slow but progressing torrents.
- **Arr queue fallback for claim-grab** – when no local grab matches, Endarr can check the matching *Arr download queue for a release with the same title and show queue items as candidates for confirmation. The *Arr client is chosen from the torrent category when available, otherwise from title hints.
- **Failure message filters** – `problematic_torrents.ignored_error_messages` (list of case-insensitive substrings) makes the watchdog skip torrents whose download-client error text contains a filter, instead of deleting or striking them. Evaluated each cycle without persisting state.
- **Dry-run / test mode** – `dry_run: true` makes the watchdog log what it would delete (idle, availability, slow speed, stalled strikes, policy, age, error state, malicious) without deleting, blocklisting, searching or moving categories. By default fully read-only (no state mutation); set `dry_run_track_state: true` to track strikes and timestamps so speed-threshold and stalled-strike deletions can be reported, while still not deleting anything.
- **Retry logic with exponential backoff** – transient *Arr and download-client failures are now retried before giving up (ArrClient requests and the watchdog's torrent fetch). Reduces skipped cycles and missed actions from brief network blips.
- **Per-tracker seeding rules** – `tracker_overrides.deletion` applies a different deletion policy per tracker domain (wildcard supported), resolved after per-ARR and before per-category overrides. Useful for hit-and-run floors: put `ratio`/`time` conditions in a policy's `guards` list to block deletion until the torrent has seeded enough (e.g. ratio >= 1.0 or 1 day). Wired into the watchdog policy resolution using the torrent's tracker domain.

### Fixed

- **Claim-grab requires an exact normalised title match** – it no longer fuzzy-matches releases, and lists candidate grabs for confirmation when several share one title.
- **Release title normalisation handles more formats** – dashes, unlisted trailing scene groups, and emojis are now handled, so more ignored torrents auto-match to their grabs.
- **apply_sort supports joined-model columns** – apply_sort now accepts an extra_columns mapping, so columns coming from joined models (like arr_name on torrents) sort instead of being silently dropped. Unknown columns still warn.
- **Unmonitor-on-import works when Sonarr omits episodes** – Sonarr Download webhooks normally carry an episodes array, but when it is missing (or lacks ids) unmonitor silently did nothing. Ids are now recovered from the Grab raw payload (stored at Grab time) and, failing that, from the episode file record.
- **Torrent sorting by arr_name now works** – arr_name is derived from the joined Grab, not a Download column, so apply_sort rejected it and clicking the column header did nothing. The torrents endpoint now joins Grab and orders by it.
- **handle_grab resolves the ARR client by id** – the blacklist branch looked up the ARR client by the lowercase type name (e.g. "radarr"), but ARR_CLIENTS is keyed by arr id, so reject_release was never called in real setups and blacklisted grabs were not blocklisted. It now resolves the client instance by arr id like handle_download.
- **Health checker logs failures** – the background health checker discarded the exception when a download or ARR client check failed; it now logs the cause at warning level.
- **`_find_queue_record` includes unknown queue items** – the queue scan omitted the app-specific `includeUnknown*Items` parameter, so unmatched (unknown) items — the common case when blocklisting a rejected release — were filtered out and blocklisting silently failed.
- **`apply_sort` validates inputs** – unknown sort columns and invalid sort orders are now warned about and normalized instead of being silently ignored.
- **Per-torrent grab scans batched** – the watchdog scanned the whole grabs table for every torrent in every cycle; grabs are now fetched once per cycle.
- **ARR init no longer raises NameError** – `client_id` was referenced before assignment in the API-version detection block.

- **Problematic-torrent triggers respect their enable toggles** – the stalled strike system, and the idle/no-availability problematic triggers, now check `stalled_enabled`/`idle_enabled`/`availability_enabled` before firing; unticking a section disables it without discarding the stored thresholds. Problematic idle and no-availability triggers are now actually evaluated by the watchdog (previously dead config).
- **Unmonitor on import** – new `unmonitor_on_import` option (Successful Torrents, and per-ARR override) asks the *Arr to unmonitor the movie/episode(s)/album after a successful import, via the *Arr monitor endpoints. Defaults to off.
- **Malicious torrents no longer resurrect** – a torrent flagged as malicious (dangerous file such as `.exe`) was deleted once, but when it reappeared in the client the watchdog cleared its `deleted_at` and treated it as healthy; since `dangerous_files` was already 2 the file scan was skipped, so the torrent stayed active forever. The watchdog now re-deletes any torrent with `dangerous_files == 2` (and never resurrects one) instead of undeleting it.
- **Problematic-torrent config unified** – the legacy `stalled_download_cleanup` block is retired; its fields now live in `problematic_torrents` and old configs are migrated automatically. The watchdog reads the unified block, so UI edits take effect without a restart.
- **Error-state handling is non-destructive** – torrents that enter an error state are moved to a "problematic" category and their files are kept for inspection instead of being deleted.
- **Delete-after-import no longer re-grabs** – immediate-policy deletion after import no longer triggers a replacement search or blocklists the release, which previously caused the *Arr to re-grab the same release. Problem-driven deletions keep their search and blocklist side effects.
- **Sonarr 5 / future Radarr v5 support** – arr clients auto-detect the API version from `/system/status` and use `/api/v5` endpoints (including `removalMethod`/`blocklistMethod` for queue blocklisting) on v5 instances, while staying on `/api/v3` for v4 and earlier.
- **Hidden issue fixes** – deep-merge now drops keys explicitly set to None; blacklist matching is case-insensitive; single-instance ARR grabs inherit that instance's id so per-ARR policy overrides apply.
- **Blacklisted grabs are blocklisted through the *Arr queue** – `reject_release` posted `{releaseTitle, rejected, rejections}` to `/release/push`, but that endpoint is a download-push API: its validator demands `title`, a download URL or magnet, `protocol` and `publishDate`, its `Rejected`/`Rejections` fields are decision-engine outputs, and a valid push makes the *Arr **download** the release. Every call had failed validation — the field mismatch was hiding a landmine. Rejection now matches the webhook's `downloadId` against the *Arr queue and calls `DELETE /queue/{id}?blocklist=true&skipRedownload=true`, the Servarr blocklist path present in Sonarr, Radarr and Lidarr.
- **DELETE requests get the API version prefix** – `ArrClient.delete()` bypassed the per-app `/api/v3` (Sonarr, Radarr) or `/api/v1` (Lidarr) prefix, so any DELETE hit the app root instead of the API. Prefixing now lives in the base client and applies to every verb.
- **Queue fetch uses the real parameters** – `includeUnknown` is not a queue parameter; each app spells it `includeUnknownSeriesItems` (Sonarr), `includeUnknownMovieItems` (Radarr) or `includeUnknownArtistItems` (Lidarr), and the fetch now asks for `pageSize=200` explicitly instead of silently taking the API default of 10.
- **Grab metadata is read from the right place** – Radarr, Sonarr and Lidarr send `indexer`, `quality` and `size` inside the payload's `release` object (`release.quality` is the quality *name* string, e.g. `WEBDL-1080p`), never at the root, so every recorded grab stored an empty indexer and quality and size 0. The handler now reads `release.*` (verified against the three apps' `WebhookRelease.cs` on develop, 2026-10-26). Lidarr's Grab payload has an `albums` array rather than an `album` object, so the album-id fallback now reads it.
- **Watchdog survives list-valued tags** – every adapter reports `tags` as a list, but the watchdog split it as a comma-separated string, so any qBittorrent, Transmission or Flood torrent raised `AttributeError` at the protection check and its whole watchdog cycle was aborted (availability tracking, stall strikes and policy deletion never ran). A `normalize_tags` helper accepts both shapes at all five call sites.
- **Transmission error states reach the watchdog** – Transmission reports failures through `error_string` while its status stays downloading/seeding/stopped, so the canonical `error` state never appeared and `problematic_torrents` error handling could not fire for Transmission; a non-empty `error_string` now maps to `error`.

- **Flood adapter corrected against Flood's real API** – `GET /api/torrents` returns the list summary `{id, torrents: {<hash>: {...}}}` with camelCase properties, not a bare snake_case list: the adapter now unwraps it, so `get_torrents()` no longer raises on the first payload. `last_activity` comes from `dateActive` (`-1` while the torrent is active maps to now; `0` means the backend has no data and leaves idle tracking off) instead of `date_added`.
- **Flood endpoints corrected** – delete is `POST /api/torrents/delete`, the category is set through `PATCH /api/torrents/tags` with a tag array (Flood has tags, not a label), and the file list is read from `/torrents/{hash}/contents` (there is no `/files` route).
- **Flood reports `seeding_time` as 0** – Flood exposes no seeding-time property, so the `time` condition stays off for Flood instead of reading a key that never existed.
- **qBittorrent upload speed and peer counts corrected** – the adapter read `up_speed`, which only exists in `/torrents/properties`, so `upspeed` was always 0 and an `idle` condition could fire on an actively seeding torrent; it now reads `upspeed`. Peers come from `num_leechs` (connected leechers) — the previous fallback used `num_complete`, the swarm total, and this response has no `num_peers` key.
- **uTorrent adapter corrected to the documented column layout** – label is column 11 (not an appended one), seeds connected 14, peers connected 12, uploaded bytes 6 (so `upload` conditions can now fire), and the status bits follow the documented values (16 error, 32 paused, 64 queued; 4 and 8 are check flags). File progress is `downloaded / size`, since the third column is bytes downloaded rather than per-mille progress. The documented list has no added-time column, so `added_on` reports 0 instead of the status bitmask.
- **Transmission works with transmission-rpc 7** – the library renamed `seeding_time` to `seconds_seeding` and exposes no `seeds_connected`, so the adapter raised `AttributeError` on every torrent and the client never worked. Connected seeds now use `peers_sending_to_us`.
- **Deluge file lists, labels and idle tracking fixed** – per-file progress comes from the separate `file_progress` key (`files` carries none, so the file scan raised), labels are set through the Label plugin's `label.set_torrent` (there is no `core.set_torrent_label`), a daemon without the Label plugin is retried without the `label` key instead of faulting the whole call, and `time_since_transfer` of -1 (never transferred) no longer becomes a timestamp in the future.
- **rTorrent runs on stock rTorrent** – `d.timestamp.last_active` is not a stock command and faulted the whole multicall, leaving the torrent list empty; it is now probed separately. Progress is computed from `completed_bytes` (`d.complete` is 0/1, not a percentage), state is derived from `d.state`/`d.complete`/rates (`d.state` is only 0 or 1), `added_on` uses `d.load_date`, peers use `d.peers_connected`, and deleting always erases the torrent instead of merely stopping it. `f.multicall` passes its pattern argument as a string.
- **rTorrent label changes reach the client** – stock rTorrent has no `d.set_custom1` command (the registered setter is `d.custom1.set`, verified against `src/command_download.cc`), so `set_torrent_category` failed at runtime. rTorrent hashes are also normalised to lowercase (`d.hash` returns uppercase hex) to match the *Arr `downloadId` and pending-imports convention; rTorrent resolves targets case-insensitively.
- **qBittorrent tracker pseudo-rows filtered** – `torrents/trackers` prepends DHT/PeX/LSD pseudo-rows (tier −1, urls like `** [DHT] **`) that carry no announce URL and would poison the watchdog's tracker-domain extraction.
- **uTorrent file list and tracker parsing hardened** – `getfiles` returns `["TORRENT_HASH", [rows]]` per the WebUI API docs; the adapter now unwraps either shape, and the `getprops` trackers string is split on both comma and CRLF since the docs do not pin the separator.
- **Transmission file and tracker lists use the real library API** – transmission-rpc 7 has no `Client.get_torrent_files`/`Client.get_torrent_trackers`; the data lives on the `Torrent` objects (`get_files()`, `.trackers`, both in the default torrent-get arguments), and Transmission's empty-announce first tracker row is skipped.

## [0.1.9] - 2026-09-08

### Security

- **Removed unauthenticated `/api/v1/public_key` endpoint** – the API key is no longer retrievable over HTTP without authentication. On first boot a secure key is generated server-side and printed to the container log; the WebUI onboarding modal now asks the user to paste it.
- **Removed unauthenticated `/api/v1/webhook_key/generate` endpoint** – eliminates first-boot key takeover.
- **API key comparisons now use `secrets.compare_digest`** (webhook and API auth) to prevent timing attacks.
- **Secrets redacted in `GET /api/v1/config`** – *Arr API keys and download client passwords are replaced by a sentinel; the server restores stored values on save and resolves them for connection tests. The browser never receives real credentials.
- **`POST /api/v1/config` no longer accepts `webhook_key` changes** – key rotation only via the authenticated `/api/v1/webhook_key/reset` endpoint.
- **CSRF guard** – state-changing requests bearing a mismatching `Origin` header are rejected (API clients and *Arr webhooks are unaffected).
- **Optional TLS in the container** – set `ENDARR_TLS_CERT`/`ENDARR_TLS_KEY` to serve HTTPS directly from Gunicorn; documented reverse-proxy guidance remains.

### Fixed

- **Calculated deletion policy now works** – `deletion_rules` conditions (`ratio`, `time`, `idle`, `availability`, `upload`, `seeders`) are actually evaluated with any/all operator semantics; previously the `calculated` policy deleted nothing. Legacy policies (`ratio`, `time`, `idle`, `availability`, `all`) are translated to the same engine, preserving existing behaviour.
- **Legacy migration converts instead of wiping** – `/api/v1/config/migrate_legacy` now converts legacy thresholds into an equivalent `calculated` policy with `deletion_rules`, instead of resetting `delete_policy` to `none` (which silently disabled deletion after migration). `min_seeders` and `upload_amount_bytes` become **guards** (`min_seeders`/`min_upload`), preserving their original veto semantics rather than becoming inverted triggers.
- **Upload and idle conditions now receive data** – all client adapters map `total_uploaded`/`last_activity` (previously no adapter supplied them, so `upload`/`idle` conditions could never fire).
- **Renaming a client no longer wipes its stored credentials** – the UI sends the previous id and the server uses it as a fallback when un-redacting secrets.
- **Read-only config mount warning** – if the generated first-boot API key cannot be persisted, Endarr logs a critical warning explaining that webhook URLs will break on every restart.
- **TLS misconfiguration detected** – setting only one of `ENDARR_TLS_CERT`/`ENDARR_TLS_KEY` now logs an explicit error instead of silently starting without TLS.
- **Fresh configs no longer flagged as deprecated** – `DEFAULT_CONFIG` no longer ships the legacy `delete_policy: "ratio"`.
- **Stall detection works on all six download clients** – client adapters now map native states to canonical Endarr states (`stalled_download`, `downloading`, `seeding`, ...); stall strikes previously only fired for qBittorrent's raw `stalledDL` string. rTorrent/uTorrent also report error states and qBittorrent now provides `seeding_time`/peer fields to the policy engine.
- **Dangerous-file scan is retried** – torrents whose initial pre-emptive scan failed (or whose files were not yet visible) are re-scanned on subsequent watchdog cycles instead of staying "unchecked" forever.
- **Grab matching is bounded** – fuzzy grab matching now queries a recent window (7 days, newest first) instead of loading the entire grabs table every watchdog cycle.

### Changed

- WebUI onboarding flow requires the operator to paste the key from the container log (no unauthenticated key generation/round-trip).
- Version string in `/api/v1/status` updated.
- Per-ARR and per-category policy override resolution covered by tests (override matrix from the design brief).

## [0.1.8] - 2026-06-12

### Added

- **Tests for multi-ARR client identification** – new `test_multi_arr.py` covering `arr_client` parameter, ID uniqueness, URL‑safe validation, and default ID assignment.
- **Idempotency test for Grab events** – ensures duplicate grabs within 60 seconds are ignored.

### Changed

- **Documentation** – comprehensive wiki update:
    - Added `arr_client` parameter to webhook setup.
    - Documented ARR client `id` usage and uniqueness.
    - Added `pending_imports_cleanup_hours` section.
    - Fixed formatting, typos, and leading spaces across all wiki pages.
    - Updated protection rule keys (`tags`, `categories`, `tracker_domains`).
    - Standardised UI menu formatting (bold for menu paths).

### Fixed

- Minor formatting issues in wiki (stray characters, control characters, inconsistent backticks).

## [0.1.7] - 2026-06-11

### Added

- **Multi-ARR client identification** – differentiate multiple instances of the same \*Arr type via `arr_client` query parameter.
    - Each ARR client now has a unique, URL‑safe `id` (auto‑assigned from type, editable in UI).
    - Webhook URL displayed in ARR modal with copy button, includes `arr_client` parameter.
    - Per‑instance policy overrides now work using `arr_id` from the grab record.
- **Idempotency for Grab events** – duplicate grabs within 60 seconds are ignored to prevent database duplicates.
- **Deprecation banner** – warns when legacy seeding policy fields (`ratio_goal`, `seed_time_seconds`, etc.) are detected.
    - One‑click migration removes legacy fields while preserving comments.
    - Endpoints `/api/v1/config/deprecated` and `/api/v1/config/migrate_legacy`.

### Fixed

- **Race condition** where Download webhook arrived before torrent was seen in client – added `pending_imports` table.
    - Watchdog now applies pending import timestamp even when no grab is matched.
- **Password toggle** in ARR modal now works correctly (pre‑filled API key, direct event listener).
- **Webhook URL** in ARR modal updates live when changing Client ID.
- **Modal aria-hidden warning** – blur focused element before closing modal.
- **Tests** updated to pass after legacy field removal and multi-ARR changes.

### Changed

- Removed legacy seeding policy fields from `DEFAULT_CONFIG` (new configs no longer include them).
- Updated `config.sample.yaml` to reflect current state, with comments for `arr_client`, `pending_imports_cleanup_hours`, etc.
- `get_policy_for_torrent` now uses `arr_id` from grab for override matching.

### Security

- None.

## [0.1.6] - 2026-06-11

### Added

- **Deprecation banner** – warns when legacy seeding policy fields (ratio_goal, seed_time_seconds, etc.) are detected in the config.
- **One‑click migration** – removes deprecated fields from config.yaml while preserving comments and formatting.
- **API endpoints** – `/api/v1/config/deprecated` (check) and `/api/v1/config/migrate_legacy` (clean).

### Changed

- Remove legacy seeding fields from `DEFAULT_CONFIG`; new configs no longer include them.

### Fixed

- Global notification banner now appears in the correct position (inside `.main`) with improved button styling for both light and dark themes.

## [0.1.5] - 2026-06-11

### Added

- **Global notification banner** – displays configuration issues and API key onboarding messages across all pages (replaces dashboard‑only banners). (#feat)
- **Pending imports table** – stores Download webhooks that arrive before the torrent is seen in the download client, preventing race conditions. (#fix)
- Configuration option `pending_imports_cleanup_hours` (default 1) to automatically remove stale pending imports. (#fix)

### Fixed

- Race condition where a Download webhook could arrive before the watchdog matched the torrent, causing `import_completed_at` to never be set. The pending imports table now captures the event, and the watchdog applies it when the torrent appears. (#fix)

## v0.1.4 (2026-06-06)

### Added

- Unified numeric helper (`initNumericHelpers`) to replace duration/byte helpers.
- Tooltips for Policy Mode dropdown and problematic torrent numeric fields.
- `.max-download-group` CSS class to separate Maximum Download Time from error state checkbox.

### Changed

- `formatDuration` now outputs multi‑unit compact strings (e.g., `1d 2h 3m 4s`).
- Settings pages now use `data-numeric-helper` attributes for consistent helper text.
- `retentionDays` shows `(Never)` when disabled; other fields show `(Disabled)` when zero.

### Removed

- Old `initDurationInputs`, `initByteInputs`, `parseDurationToSeconds`, `parseBytesToNumber`, `formatSeconds`, and duplicate `formatBytes`.

### Fixed

- Redundant helper text (e.g., `(7 days)` next to `7 days` label) no longer appears.
- Zero values without `data-zero-label` now show no helper text (unit label remains visible).

## v0.1.3 (2026-06-05)

### Security

- Upgraded `flask` to 3.1.3 (fixes missing `Vary: Cookie` header), `requests` to 2.33.0 (fixes `.netrc` credential leak and insecure temp file reuse), and `gunicorn` to 23.0.0 (fixes request smuggling). All Dependabot alerts are now resolved.

## v0.1.2 (2026-06-05)

### Security

- **Dependency updates**: Upgraded `gunicorn` to 23.0.0, `requests` to 2.32.3, and `flask` to 3.1.0 to fix known vulnerabilities (request smuggling, credential leak, temp file reuse, etc.).

## v0.1.1 (2026-06-05)

### Fixed

- **Integrations page**: Restored missing download client modal fields and Test button.
- **qBittorrent authentication**: Added `Referer` header and handle `204 No Content` response (API v2 compatibility).
- **Password handling**: Test button now uses existing password when editing a client.
- **CSS**: Added success/error styles for test icons.

### Changed

- None.

### Removed

- None.

## v0.1.0 (2026-05-16)

### Added

- **Generic DataTable component**: replaces ad‑hoc tables in Queue, History, Blacklist, and Dashboard activity feed. Supports sorting, filtering, column toggles, pagination, and detail modals.
- **Unified SettingsToolbar**: single “Save Changes” button with dirty‑state detection (snapshot comparison) across all settings pages. Shows “No Changes” / “Save Changes” and reverts on save success.
- **Condition utilities** (`conditionUtils.js`): shared rendering and logic for condition rows (ratio/time) used both in main Torrent Handling page and ARR override modal.
- **ConsoleDebug**: frontend logging that respects server log level (only outputs when `LOG_LEVEL=DEBUG`). Replaces all `console.log`.
- **CSS utility classes**: `.flex-row`, `.monospace`, `.hidden`, `.mb-12`, `.mt-8`, `.flex-align-center` – eliminates inline styles in JavaScript (except one temporary placeholder).
- **Database indexes** (Alembic migration): `ix_grabs_grabbed_at`, `ix_grabs_arr_name`, `ix_downloads_added_to_client_at`, `ix_downloads_import_completed_at`, `ix_downloads_deleted_at`, `ix_downloads_upgraded_at`, `ix_downloads_grab_id`, `ix_blacklist_blocked_at` – significantly speeds up paginated queries and history filtering.
- **Explicit modal imports**: removed globals `window.openModal` / `window.closeModal`; now imported directly from `modal.js` in every file that uses modals.
- **Form error clearing utility** (`setupFieldErrorClearing` in `ui-helpers.js`): attaches input listeners to remove error styling on change – used consistently across all settings pages.
- **Advanced toggle integration**: `SettingsToolbar` now directly controls visibility of `.advanced-field` elements, eliminating per‑page `toggleAdvancedFields` functions.

### Changed

- **Settings pages**:
    - All pages use the same function order: imports → exported function → DOM refs → state → helpers → render → modals → `load()` → `save()` → event listeners → toolbar init.
    - Removed individual “Save” buttons; toolbar handles saving.
    - Added `data-field` attributes where missing (e.g., `problematic_torrents.search_on_delete`, `problematic_torrents.policy_blacklist`).
    - ARR Overrides now use a card‑based “Add override” (no separate button), matching Integrations page style.
- **Torrent Handling page**:
    - Conditions displayed in a responsive grid (4 → 3 → 2 → 1 columns).
    - Operator dropdown (Any/All) moved to same row as “Add Condition” button, hidden when <2 conditions.
    - Placeholder “No conditions – click + Add Condition to add one.” appears when condition list empty.
- **Upgrade Handling page**: moved ARR Overrides into an advanced section (hidden behind “Show Advanced” toggle).
- **Protection & Blocking page**: moved Tracker Domains into an advanced section. Hidden state uses `data-field` JSON serialisation.
- **General page**: Database Backup/Restore moved to advanced section.
- **Watchdog page**: no functional changes, but code now uses shared utilities.
- **Integrations page**: removed duplicate broken event listener (referencing `arrSelect` and `updateArrSelect`). No toolbar (immediate save modals).
- **Backend**:
    - Added missing `DownloadClient` import in `app.py`.
    - Watchdog `_cycle` now isolates errors per torrent; stale cleanup always runs even if some torrents fail.
    - Fixed `IntegrityError` (duplicate `grab_id`) by checking existing download before inserting new.
    - Page size validation in `config_validator.py` now accepts any integer between 5 and 250 (matches frontend).
    - All Python files now have Google‑style docstrings and type hints.

### Fixed

- **Watchdog**:
    - `IntegrityError` when a grab was already associated with a download.
    - Stale torrents not being cleaned because exceptions aborted the cycle.
- **Frontend**:
    - Unused imports (`showButtonFeedback`, `getAvailableTypes`, `updateAddButtonState`) removed.
    - Dead function `updateOperatorValue` in `settings_torrents.js` removed.
    - Duplicate `globalAction` event listener in `settings_upgrade.js` removed.
    - Broken duplicate event listener in `settings_integrations.js` removed.
    - `operatorSelect` change listener removed (toolbar already tracks via `data-field`).
- **Backend**:
    - Page size validation now allows any 5–250, not just {50,100,200}.

### Deprecated

- None.

### Removed

- Global modal exports (`window.openModal`, `window.closeModal`).
- Per‑page `clearFieldErrorOnInput` functions (replaced by `setupFieldErrorClearing`).
- Per‑page `toggleAdvancedFields` functions (integrated into `SettingsToolbar`).
- Standalone “Add override” button in ARR Overrides section (now card‑only).
- Unused imports and dead code as listed above.

### Security

- None.

### Performance

- Database indexes added for pagination and filtering.
- Watchdog cycle now more resilient; stale cleanup no longer skipped.

### Dependencies

- None changed.

## v0.0.3 (2026-04-26)

## v0.0.2 (2026-04-26)

### Ci

- docker publish workflow

## v0.0.1 (2026-04-26)

### Feat

- initial public release
