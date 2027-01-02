# Changelog

## [1.28.0] - 2027-01-02

- Reorganized the CLI into Pi-hole-inspired command groups: `location`, `email`, `auth`, `backup`, and `findmy`.
- Added discoverable root and command-specific help, a friendly no-argument help screen, `help COMMAND`, `version`/`-v`, and `-c/--config` support before or after commands.
- Preserved the previous hyphenated command names as compatibility forms for existing scripts.
- Added CLI parser regression tests for grouped commands, aliases, help lookup, global configuration placement, and version output.
- Added a dedicated CLI reference and updated the README and operations guide.

## [1.27.0] - 2027-01-02

- Refreshed the README for v1.27.0, corrected the active package version, consolidated release history in this changelog, and added an operations guide for CLI, service, backup, and troubleshooting workflows.

- Reworked geofence dashboard summaries to read the state document once and group visits/events by zone in a single pass.
- Indexed the newest open visit per tracker/geofence during evaluation, replacing repeated reverse scans through retained visits.
- Skipped geofence state-file writes when reports are duplicate and no retention cleanup is needed.
- Streamed location history once into a bounded 20,000-line window, removed the redundant full-file read, and cached timestamp sort keys.
- Reused the already-loaded geofence definitions in the background collector.
- Added regression tests for summary parity, one-read aggregation, no-op writes, and single-pass history compaction.


## [1.26.0] - 2027-01-02

- Raised newly generated dashboard password hashes to PBKDF2-HMAC-SHA256 with 600,000 iterations; existing encoded hashes remain compatible.
- Moved password verification outside the shared dashboard state lock and serialized KDF work separately; rate-limit slots are reserved before expensive checks.
- Bounded dashboard HTTP handler concurrency, added socket timeouts and a small 503/Retry-After response when saturated.
- Hardened `.env` login setup with a randomized exclusive temporary file, restrictive permissions, fsync, atomic replacement, and symlink refusal.
- Tightened Referrer-Policy and CSP directives while explicitly allowing the Esri and EOX imagery hosts already used by the map.
- Added systemd `UMask=0077` and pinned the Python setup GitHub Action to a full commit SHA.
- Added regression tests for legacy hash compatibility, rate limiting, handler limits, and private temporary-file behavior.


## [1.25.1] - 2027-01-02

- Added the `/` keyboard shortcut to focus the map search field, with a visible tooltip hint and accessible shortcut metadata.
- Prevented dashboard shortcuts from firing while Settings, confirmation, Diagnostics, or Geofence dialogs are open.
- Added regression coverage for the new search shortcut and modal guards.


## [1.25.0] - 2027-01-02

- Added one-tap Today, 7-day, and 30-day presets to geofence event and visit reports.
- Presets use the Pi's server calendar date, preserve the selected zone filter, and refresh both reports together.
- Manual date edits update the selected preset state; existing date validation and CSV exports remain unchanged.


## [1.24.0] - 2027-01-02

- Recheck Ping-relay service reachability after browser online/offline events, using the authenticated status endpoint rather than the browser's generic network flag.
- Prevent overlapping connectivity probes and preserve the existing tab-resume refresh behavior.
- Added regression coverage for network-change probes.


## [1.23.2] - 2027-01-02

- Removed the footer's "Ping-relay online · Email ready" service text and its separate status dot.
- The Ping-relay brand icon now reflects dashboard service reachability: neutral before the first check, green after a successful API check, and red when the Raspberry Pi cannot be reached.
- Kept the tracker-location indicator separate because it represents location-report state, not service health.


## [1.23.1] - 2027-01-02

- Fixed the map search bar label appearing as visible, wrapped text beside the placeholder. The input now carries its full accessible name directly through `aria-label`.
- Made the search input explicitly flex into the available space without pushing the search icon or submit button.
- Added regression checks to ensure no visible label element remains and the search input has the intended flex sizing.


## [1.23.0] - 2027-01-02

- Made dashboard locking fail-safe: the password login overlay is revealed before protected dashboard cleanup, preventing a cleanup exception from leaving a blank page.
- Made the map search placeholder responsive: compact screens show a short hint while the full search description remains available to assistive technology and as a tooltip.
- Added regression checks for lock-screen visibility ordering and narrow-screen search behavior.


## [1.22.0] - 2027-01-02

- Refreshed the dashboard into a clearer map-first workspace inspired by Google Maps, TagLogger, and Airpinpoint: compact four-way navigation, stronger tracker/report cards, and refined map/search controls.
- Improved desktop, tablet, and mobile spacing while preserving the existing details drawer, light/dark themes, keyboard focus, and reduced-motion behavior.
- Presentation-only update: no tracker integration, location polling, map provider, history, geofence, notification, authentication, or data-retention behavior changed.


## [1.21.0] - 2027-01-02

- Rebranded the active project and dashboard as Ping-relay; the browser tab title now includes the Pi hostname.
- Rebuilt the login screen as a minimal Pi-hole-inspired password-only form with Log in and a project GitHub link.
- Removed the dashboard username requirement while retaining the existing password hash, HttpOnly sessions, throttling, same-origin checks, and legacy `.env` compatibility.
- Moved quick navigation into the sidebar, removed persistent click highlighting, constrained map search sizing, and fixed lock-screen focus after removing the username field.


## [1.20.0] - 2027-01-02

- Added explicit hardware profiles for Apple AirTag, UGREEN FineTrack, generic Find My network accessories, and unknown trackers.
- Exposed tracker type in the dashboard tracker switcher without changing tracker IDs, source files, or history.
- Kept both device types on the existing JSON bridge; no unsupported direct Apple Find My API or account/session access is claimed.
- Added configuration validation and regression coverage for supported profiles and legacy configurations.


All notable project changes are recorded here.

## [1.19.0] - 2027-01-02

- Added one-click Pause/Resume controls to saved geofence cards and an Enable monitoring setting in the editor.
- Pausing stops new zone evaluations while retaining the saved boundary and past event/visit history; an open visit is closed as interrupted at its last observation.
- Resuming clears the prior live baseline and waits for the next fresh report, avoiding inferred transitions during the pause.
- Added regression coverage for interrupted visits, resume baselining, and dashboard state preservation without adding storage or dependencies.

## [1.18.0] - 2027-01-02

- Added a tracker-, zone-, and date-filtered geofence event log for entry, exit, and dwell events, using the existing local 30-day event store.
- The dashboard shows the newest 100 matching events; a separate CSV download includes every matching retained event, with spreadsheet-safe text fields and no coordinates.
- Reused the visit report's date and zone filters; no new storage, tracker polling, notification channel, dependency, or external service was added.
- Added event-query, CSV-export, privacy, and dashboard-wiring regression tests.

## [1.17.0] - 2027-01-02

- Added a map-based circle-center picker to the geofence editor, following the click-to-place workflow supported by TagLogger and Airpinpoint.
- Preserved the unsaved zone name, radius, and alert settings while switching between the editor and map; cancel returns without changing the center.
- Kept circle picking mutually exclusive with temporary map pinpoint and existing polygon/route drawing.
- Added browser-side regression checks; no backend, storage, tracker, or geofence-evaluation behavior changed.

## [1.16.0] - 2027-01-02

- Added a View on map action to each saved geofence card; it fits the map to circle, polygon, or route-corridor bounds and opens the zone popup.
- On narrow screens, the navigation drawer closes before map navigation so the selected zone is visible.
- Kept this as browser-only navigation with no new external services, storage, or geofence calculation changes.
- Added dashboard regression checks for zone selection, map fitting, popup opening, and mobile drawer handling.

## [1.15.0] - 2027-01-02

- Added automatic satellite-imagery failover: after repeated initial Esri tile failures, the map switches to EOX Sentinel-2 cloudless imagery with visible provider attribution.
- If both imagery providers fail, the dashboard restores OpenStreetMap streets instead of leaving the map blank; switching Street → Satellite retries Esri.
- Added regression checks for EOX WMS configuration, both tile-error paths, fallback labels, and street-map recovery.

## [1.14.0] - 2027-01-02

- Added an optional location-history heatmap for the active tracker and selected date range, aggregated from saved, quality-filtered reports into a bounded adaptive Web Mercator density grid.
- Kept density aggregation on the authenticated history response, capped at 400 cells by default, without storing additional data or adding map dependencies.
- Added direct Google Maps links for detected stop centers and suggested directions between detected stops, explicitly distinguishing Google-calculated directions from observed tracker paths.
- Added heatmap aggregation, quality-filtering, cell-limit, adaptive-grid, and dashboard wiring tests.

## [1.13.0] - 2027-01-02

- Added authenticated CSV import/export for circle, area, and route geofence definitions, with all-or-nothing validation, fresh IDs, selected-tracker scoping, and append-only imports.
- Kept exported zone definitions separate from tracker reports, location history, visits, and event history; escaped formula-leading names in PingRelay's versioned export.
- Added TagLogger-inspired route-specific event and email wording: back on route, left route, and still off route.
- Displayed recent per-zone events and scaled route-corridor map overlays approximately with map zoom while retaining metre-based boundary calculations.
- Added import/export, format-validation, route-language, and dashboard wiring regression tests.


## [1.12.0] - 2027-01-02

- Added route-corridor geofences with map-drawn centreline paths and configurable full corridor width.
- Added optional dwell reminders (off by default) after the configured time span is confirmed by fresh outside reports; stale reports and gaps over two hours reset the observation window.
- Added Google Maps place/address search and coordinate pinpoints, plus click-to-drop temporary map pins with direct Google Maps links.
- Kept temporary map pinpoints separate from tracker reports, saved Location History, geofence data, and email notifications.
- Added regression tests for corridor geometry, dwell timing/re-arming, long-gap resets, dwell email opt-in, and map pinpoint UI wiring.

## [1.11.0] - 2027-01-02

- Added map-based polygon creation and editing with point undo/clear, draft preview, and a 500-corner limit.
- Added stricter polygon geometry validation to reject repeated vertices, zero-area outlines, and self-crossing/touching edges.
- Added date-range and per-zone visit report filters plus coordinate-free CSV export.
- Kept visit duration anchored to observed reports; report gaps do not imply continuous presence.
## [1.10.0] - 2027-01-02

- Added private local geofences for circles and polygon areas, scoped to the selected tracker, with up to 100 saved zones.
- Added background entry/exit evaluation that runs independently of Location History collection, visit records with observed durations, a 30-day visits report, and map boundary overlays.
- Added circle-boundary hysteresis to reduce noisy toggling, an initial observation baseline to avoid false arrival events, and re-baselining across observation gaps longer than two hours.
- Added source-quality and freshness checks before evaluating a transition. TEST, old, inaccurate, low-accuracy, and stale reports do not change geofence state.
- Added optional email alerts for entry/exit, explicitly off by default and delivered only to existing configured recipients.
- Added private owner-only geofence definition/state files, automatic backup coverage, a consent reminder, and reset handling when a zone boundary is edited.
- Added tests for boundary geometry, state persistence, visit duration, long gaps, quality filtering, geofence collection while history is disabled, and visit date windows.


## [1.9.0] - 2027-01-02

- Added dependency-free local Movement Insights for recorded history: candidate stops, estimated trips between detected stops, observed-window duration, straight-line distance between sightings, and long-gap reporting.
- A candidate stop needs at least two reports within 100 metres over a 15-minute minimum observed window. Report gaps over 120 minutes are left unconnected; trips are shown only between detected stops when no segment crosses a long gap.
- Added optional source-provided location quality metadata: accuracy in metres, inaccurate/old flags, sample count, sighting-window end time, settled-fix flag, and coarse battery status. Metadata is validated, retained in history, returned to the dashboard, and included in CSV exports.
- The JSON bridge accepts TagLogger-style lat/lng/timestamp and camelCase point metadata, normalizing it into PingRelay's internal report model. This is format compatibility only, not a hosted TagLogger API integration.
- Added tests for stop/trip analysis, low-confidence point exclusion, long report gaps, metadata validation, and JSON bridge round trips.
- Made the sample configuration single-tracker by default. Optional multi-tracker support remains available for a future second tracker.


## [1.8.0] - 2027-01-01

- Added a validated tracker registry supporting up to 16 independently configured trackers with stable IDs, names, provider types, enabled state, per-tracker JSON source paths, freshness thresholds, stale policy, and coordinate precision.
- Preserved legacy single-tracker configuration as an implicit `default` tracker.
- Added tracker-aware CLI location sending and status output.
- Added shared tracker registry and path/config resolvers for dashboard, per-tracker history, and map switching.


## [1.7.0] - 2027-01-01

- Added optional `backup-encrypt` and `backup-decrypt` commands using the age CLI, with no mandatory Python dependency.
- Encryption verifies the source PingRelay archive first, writes a private encrypted output without overwriting an existing file, and uses only a public age recipient.
- Decryption uses a private identity file, checks its POSIX permissions, verifies the decrypted manifest and SHA-256 checksums, and only then publishes the recovered archive.
- Both commands skip normal config validation and do not load `.env`; they can still be used when the active config is missing or malformed. Automatic local snapshots, retention, JSON location provider, and dashboard behavior are unchanged.
- Documented keeping the private age identity off the Pi and storing encrypted exports on separate storage.


## [1.6.0] - 2027-01-01

- Added `findmy-check`, a local-only readiness command that reports the installed optional FindMy.py distribution version without loading `.env`, importing the library, signing in, reading account/key files, or contacting Apple.
- Flagged the known FindMy.py 0.10.2 Apple token/report-fetch compatibility issue; other installed versions remain explicitly unverified until live retrieval is tested.
- Added a secret-free Find My readiness card to authenticated Diagnostics. The active provider and JSON bridge behavior remain unchanged; live Find My retrieval is still not implemented.


## [1.5.2] - 2027-01-01

- Standardized typography across the tracker panel, activity, location history, Diagnostics, Settings, dialogs, map controls, and mobile summary sheet.
- Introduced a shared system-font stack and reusable type-scale tokens without adding a downloaded font or external font request.
- Increased supporting text and metadata to improve readability, tightened heading hierarchy, and normalized line-height and numeric alignment.
- Set form fields to 16px on mobile to avoid automatic browser zoom when focused.


## [1.5.1] - 2027-01-01

- Switched the satellite tile URL to Esri's documented `server.arcgisonline.com` World Imagery endpoint.
- Updated the imagery attribution to match the service's current copyright metadata (Esri, Vantor, Earthstar Geographics, and the GIS User Community).
- Added a throttled notice after repeated satellite tile failures before any imagery tile loads, so blocked/unreachable imagery does not fail silently.
- Reset satellite tile error state on layer re-selection and dashboard lock; OpenStreetMap remains the default and fallback layer.


## [1.5.0] - 2027-01-01

- Added an optional Street/Satellite basemap selector. OpenStreetMap remains the default; Esri World Imagery loads only when Satellite is selected and its attribution is shown by Leaflet.
- Replaced Leaflet's default zoom widget with compact floating layer, recenter, and zoom controls on the right side of the map.
- Added a mobile tracker-summary peek card and a bottom-sheet details panel that opens from the menu or quick links, and can be dismissed with its grab handle or Escape.
- Moved mobile report summary into the peek card to preserve map space and avoid overlapping the details sheet.
- Removed the duplicate static map attribution text; active-layer attribution is now managed by Leaflet.


## [1.4.1] - 2027-01-01

- Removed the redundant permanent left navigation rail and duplicate Tracker, History, Activity, Diagnostics, Settings, and Lock shortcuts.
- Consolidated navigation into one menu button, three compact Tracker/History/Activity quick links, and the existing drawer-only Diagnostics and Settings actions.
- Reclaimed horizontal map space on desktop and made the mobile topbar a compact menu/search/map-controls row with a separate horizontally scrollable shortcut row.
- Removed the unused hidden map subtitle element and its JavaScript updates; location status remains available in the details drawer and map summary card.
- Kept location search, map controls, authentication, tracker reporting, history, email, Diagnostics, Settings, and backup behavior unchanged.


## [1.4.0] - 2027-01-01

- Reworked the dashboard into a full-viewport, Google Maps-inspired workspace with a compact left navigation rail and an animated, dimmed-background details drawer.
- Added a floating coordinate search bar and quick-access category chips for Tracker, History, Activity, Diagnostics, and Settings.
- Kept map navigation local to the browser: coordinate search validates latitude/longitude bounds and centers the Leaflet map without calling a geocoding service.
- Preserved authenticated map loading, OpenStreetMap attribution, tracker refresh/recenter, location history playback and export, email confirmation, Diagnostics, Settings, and lock controls.
- Updated the responsive layout for narrow screens and added JavaScript syntax checking to CI.


## [1.3.0] - 2027-01-01

- Added a scheduled backup worker that creates a verified snapshot when the latest verified archive is older than the configured interval; defaults are 24 hours and 7 retained archives.
- Added compressed backups of the active JSON configuration, `.env`, and regular files under `data/`, excluding logs, temporary files, backups, Git metadata, and the virtual environment.
- Added a manifest with SHA-256 checksums, strict archive-path and entry-type validation, owner-only backup permissions, and archive verification before restore.
- Added `backup`, `backup-list`, `backup-verify`, and confirmed `backup-restore` CLI commands. Restore makes a pre-restore safety snapshot, atomically replaces archived files, and leaves files absent from the archive untouched.
- Added backup scheduler and backup health details to authenticated diagnostics; documented that local snapshots are not encrypted or an off-device disaster-recovery copy.

## [1.2.1] - 2027-01-01

- Fixed the diagnostics `NameError` by importing the shared `resolve_project_path()` helper used to inspect the configured provider and log paths.
- Kept the change limited to path resolution; no configuration format or runtime behavior was otherwise changed.

## [1.2.0] - 2027-01-01

- Fixed the Settings-open error caused by a stale `closeMoreMenu()` call after the overflow menu was removed in v1.1.0; added a regression test.
- Added an authenticated Diagnostics view for process state/version/uptime, location adapter and JSON bridge file state, latest provider check/report age, SMTP configuration and last delivery result, data/log directory access and disk space, network bind scope, and background history-worker status.
- Recorded provider checks and email-delivery outcomes in memory for the current service session only.
- Kept diagnostics coordinate-free and secret-free. SMTP connectivity is not probed automatically, and Tailscale daemon status is explicitly marked as unqueried.
- Added regression tests for diagnostics output and the Find My adapter's not-implemented state.

## [1.1.0] - 2027-01-01

- Removed the duplicate overflow menu because Settings, appearance, and lock controls already have dedicated locations.
- Collapsed Recent Activity by default and removed its redundant refresh action; activity continues to update with the dashboard refresh cycle.
- Added one-tap copying for the Google Maps location link alongside coordinate copying.
- Added Today, 7-day, and 14-day history presets, calculated using the configured device time zone, plus corrected the default date range to match the selected retention length.
- Added keyboard shortcuts: R refreshes the source, L centers the map on the current report, D opens or collapses details, and Escape closes an open drawer or dialog. Shortcuts do not trigger while typing or while a dialog is open.
- Tightened the desktop layout and report summary cards without changing the authenticated API or location privacy safeguards.

## [1.0.0] - 2027-01-01

- Replaced the legacy application package with canonical `ping_relay`, updated both systemd service commands and all maintained imports, and removed the obsolete `finetrack` launcher.
- Added a map-first mobile layout with an on-demand details drawer, backdrop dismissal, Escape-to-close, safe-area spacing, and larger touch controls; retained the persistent collapsible desktop sidebar.
- Refined dashboard information density, status cards, map controls, contrast, and keyboard focus styling.
- Updated tracker defaults and copy for the selected Apple Find My accessory 45297 / CM816; the live Find My integration remains unimplemented and unverified.
- Added `PINGRELAY_API_TOKEN` while continuing to accept `FTRACK_WEBHOOK_TOKEN` for existing `.env` files.

## [0.9.0] - 2027-01-01

- Added authenticated CSV and GPX-waypoint exports using the selected history date range; GPX points remain independent observations, not a continuous route.
- Added UTC timestamp serialization, safe GPX XML escaping, spreadsheet-formula neutralization for CSV text fields, and date-window/export regression tests.
- Increased the bounded internal history-query capacity for exports while keeping the interactive map response capped at 1,500 points.

## [0.8.0] - 2027-01-01

- Added server-side date filtering for private location history, a chronological route polyline, report-point selection, and timeline playback.
- Added bounded history-query responses and count/truncation metadata for larger histories.
- Added a private hash-only last-seen checkpoint so clearing or expiring history does not immediately re-add an unchanged provider report.
- Refined dashboard motion with a shared easing/duration system, animated vertical overflow icon, route reveal, and reduced-motion support.
- Retained service-owned background collection while history is enabled; simulated TEST reports remain excluded.

## [0.7.0] - 2027-01-01

- Added service-owned background location-history collection, so reports are recorded while the dashboard is closed.
- The collector starts with the PingRelay service only when history is enabled, checks the configured provider at the Automatic refresh interval, and responds immediately to settings changes.
- Preserved unique-report deduplication, configured retention, private history-file permissions, and the exclusion of simulated TEST reports.

## [0.6.0] - 2027-01-01

- Added finite numeric coordinate validation, stricter metadata/timestamp checks, UTF-8 and 64 KiB bridge file checks, and atomic private JSON bridge writes.
- Added a separate `simulate-location` CLI command that writes TEST data to `data/simulated_location.json`, plus `validate-location` for real or test bridge files.
- Added explicit `is_test` provenance to reports, TEST state in the dashboard, and safeguards preventing simulated reports from being sent as real tracker emails.
- Added opt-in private location history with deduplication, 1/3/7/14-day retention, automatic pruning, manual clear, and authenticated API access. History remains disabled by default.


## [0.5.0] - 2027-01-01

- Replaced the overlay-on-dashboard login with a standalone, responsive login screen; protected dashboard markup starts hidden and inert.
- Deferred Leaflet CSS/JavaScript and all OpenStreetMap tile requests until a valid dashboard session is confirmed.
- Clear protected dashboard state from the page and stop polling/map activity when the dashboard is locked.
- Reduced the unauthenticated session probe to a boolean and removed the dashboard username from its response.
- Added a password visibility control, a theme-aware sun/moon indicator, consistent SVG alignment, and corrected the custom map marker anchor.
- Improved mobile safe-area spacing, touch targets, and settings-dialog sizing; made browser preference storage failures non-fatal.


## [0.4.0] - 2027-01-01

- Added browser-local light, dark, and system themes with smooth transitions and reduced-motion support.
- Added a collapsible details sidebar, persisting its state per browser.
- Animated settings and login dialogs and improved small-screen space usage.
- Replaced browser bearer-token storage with username/password login and server-managed HttpOnly, SameSite=Strict sessions.
- Added salted PBKDF2-SHA256 password hashes, 30-minute idle expiry, 12-hour absolute expiry, per-IP login throttling, and same-origin checks for session-authenticated writes.
- Preserved bearer authentication for existing API integrations and the legacy webhook.
- Added the `setup-login` CLI command to update dashboard credentials safely in the local `.env` file.

## [0.3.0] - 2027-01-01

- Rebranded the active application UI, CLI output, email templates, logging, and service metadata as PingRelay.
- Preserved historical launcher/package compatibility entry points; added the canonical `ping-relay` launcher and `ping-relay.service`.
- Added a provider refresh contract and authenticated manual `POST /api/refresh` endpoint.
- Added device display name, IANA time zone, and default map zoom to dashboard settings.
- Improved manual refresh feedback, automatic polling, checked-at display, location state messaging, and stale map marker styling.
- Refined responsive map and settings layouts.
- Added tests for device, time-zone, and map preference validation.

## [0.2.0] - 2027-01-01

- Reworked the application around a private, map-first web dashboard.
- Added authenticated dashboard APIs, editable settings, and a non-coordinate activity feed.
- Retained SMTP email delivery, CLI maintenance commands, the JSON location bridge, and the legacy authenticated `/send` endpoint.
- Added tests for dashboard status, settings validation, settings persistence, and activity logging.

## [0.1.0] - 2026-12-31

- Initial Python location-email service for Raspberry Pi Zero 2 W.
- Added HTML/plain-text email templates, SMTP delivery, Google Maps links, stale-report validation, CLI commands, authenticated webhook, and systemd timer/service units.
- Added a JSON-file location-provider interface; no real Apple Find My adapter was connected.
