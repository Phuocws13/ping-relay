# Ping-relay

**Your location. Your map. Your notifications.**

Ping-relay is a lightweight, self-hosted location reporting dashboard and notification service designed for a Raspberry Pi Zero 2 W. It provides a private map-first web interface, authenticated remote controls, configurable email notifications, and a location-provider interface.

> **Current version: 1.27.0.** The dashboard, email delivery, settings, refresh workflows, and authenticated Diagnostics view are implemented. The Apple Find My integration for the selected 45297 / CM816 accessory is **not yet implemented or verified**. Until then, Ping-relay reads location reports from a local JSON bridge.

## Features

- Full-viewport, Google Maps-inspired map workspace with place/address/coordinate search, a temporary map-pin tool, compact Tracker/History/Geofences/Activity shortcuts, and an on-demand details drawer on desktop and mobile.
- Private local geofences with circle, polygon and route-corridor boundaries; map-based drawing/editing; click-to-place circle centers; one-click View on map navigation for saved zones; entry/exit events; pause/resume for individual zones without deleting their saved history; optional report-confirmed dwell reminders; a 30-day filtered event log with complete coordinate-free CSV export; date-filtered visit reports and coordinate-free visit exports; and opt-in email alerts; import/export of zone definitions as CSV.
- Authenticated Diagnostics panel for process uptime/version, provider adapter and JSON bridge state, local Find My library readiness, SMTP configuration and last delivery, local storage/disk capacity, network bind scope, and history-worker status; it does not expose coordinates or credentials.
- Light, dark, and system-following themes with a sun/moon indicator, smooth transitions, and reduced-motion-aware animations.
- Animated settings and confirmation dialogs.
- Leaflet map with OpenStreetMap street tiles by default and optional Esri World Imagery satellite tiles. If Esri fails before imagery loads, the dashboard automatically tries EOX Sentinel-2 cloudless imagery (lower detail); if that also fails, it restores the street map. Switching Street → Satellite retries Esri, and map attribution follows the active provider. The EOX fallback is intended for non-commercial use and requires its provider attribution.
- Compact floating map layer, recenter, and zoom controls; mobile tracker-summary peek card and swipe-dismissable details bottom sheet.
- Map search accepts place names, addresses, or `latitude, longitude` pairs. Place/address searches open Google Maps; coordinate searches place a separate temporary pin in Ping-relay. The Pinpoint toolbar tool also lets you click the map to drop a pin and open that exact coordinate in Google Maps. Temporary pins are browser-only and never change tracker reports or location history.
- Google Maps search links and coordinate copy-to-clipboard. The universal Maps URL flow does not require a Google Maps Platform API key.
- Keyboard shortcuts: `/` focuses map search, `R` refreshes the location source, `L` locates the selected tracker, `D` toggles the details drawer, and `Escape` closes active panels. Shortcuts are ignored while typing or when a dialog is open.
- Automatic authenticated dashboard polling with configurable 10–600 second interval.
- Manual **Refresh** action that re-reads the latest report from the configured provider.
- Clear **waiting**, **unavailable**, **available**, **stale**, and **TEST** report states.
- Atomic JSON bridge writes, strict finite coordinate validation, UTF-8/size checks, and a separate TEST report generator that cannot be sent as a real location.
- CLI bridge validator (`validate-location`) and safe simulator (`simulate-location`).
- Optional multiple tracker support with independent source files, report freshness policies, map markers, email selection, and location-history streams. A normal installation uses one implicit `default` tracker; a `trackers` array is only needed when a second tracker is actually added.
- Explicit tracker profiles for Apple AirTag, UGREEN FineTrack (including 45297 / CM816), other Find My network accessories, and unknown devices. Profiles identify hardware in the dashboard; they do not provide direct Apple location retrieval, so the existing local JSON bridge remains the active input.
- Local Find My readiness check (`findmy-check`) that reports optional library metadata only; it does not sign in, make network requests, or inspect account/key files.
- History queries stream the JSONL file once, retain only the bounded latest 20,000 rows in memory, compact invalid/expired entries, and parse sort timestamps once per entry.
- Optional location history, disabled by default, automatically collected by the service in the background even when no browser is open, with unique-report deduplication, private file permissions, manual clearing, and 1/3/7/14-day automatic retention. Includes date filters, observed-report route playback, stop/trip insights, an optional quality-filtered density heatmap, and CSV/GPX exports. Detected stop centers open in Google Maps, and trips offer Google Maps direction suggestions; these are not reconstructed tracker routes. Long report gaps remain unconnected.
- Optional location-quality metadata: horizontal accuracy, source quality flags, grouped sample count, and coarse battery status. Missing metadata remains unknown rather than being invented.
- Geofence monitoring runs in the service background even when Location History collection is disabled. Dashboard geofence summaries are grouped from one state-file read, and repeated reports do not rewrite unchanged state; the background collector reuses the geofence definitions it has already loaded. It uses only new, recent, quality-checked reports, establishes a baseline on the first observation, re-baselines after long gaps, and keeps a 30-day local visit/event history.
- Scheduled compressed backups of `config.json`, `.env`, and application data, with private filesystem permissions, SHA-256 verification, configurable retention, manual backup commands, and a guarded restore that first creates a safety snapshot.
- Stale-location policy: warn when sending, or block sending.
- Editable device display name, time zone, maximum report age, coordinate precision, map zoom, email recipients, and email subject.
- Settings persist in `data/dashboard_settings.json`, separately from the main config.
- A standalone, Pi-hole-inspired password-only login screen: dashboard content is hidden and inert until authentication succeeds; salted PBKDF2-SHA256 verification, expiring HttpOnly sessions, login throttling, and same-origin checks protect access.
- Leaflet scripts, OpenStreetMap tiles, location data, settings, and activity are not requested or displayed until a valid session is confirmed.
- Bearer-authenticated API access retained for existing integrations; public `/health` exposes only basic service health.
- SMTP email with HTML and plain-text templates.
- Activity feed records actions and timestamps, not coordinates or map links.
- CLI maintenance commands and a systemd service template.
- No mandatory third-party Python runtime packages.

## Architecture

```text
Browser (over Tailscale)
        |
        v
Ping-relay map dashboard + authenticated API
        |
        +---- Location provider (JSON bridge for now)
        |
        +---- Email renderer and SMTP delivery
        |
        +---- Non-coordinate activity history
        v
Raspberry Pi Zero 2 W
```

**Tracker compatibility:** Apple documents support for AirTag and compatible third-party Find My accessories. UGREEN identifies model 45297 / CM816 as Find My certified. Ping-relay's device profile is descriptive metadata only: it does not connect to an Apple location API, and the local JSON bridge remains the active location input.

The browser automatically polls Ping-relay for current provider status. When Location History is enabled, a service-owned background worker independently checks the configured provider and records each unique real report; the browser does not need to be open. Configured geofences also wake this worker even when history collection is off. New, recent reports are tested against each zone and generate local entry/exit events and visit-duration records. Circle boundaries use a small hysteresis margin to reduce repeated alerts from location jitter. The first observation establishes a baseline rather than generating a false arrival, and gaps longer than two hours are re-baselined rather than guessed. History playback and Movement Insights continue to summarize reported sightings only: neither a visit nor a line between reports proves continuous presence or reconstructs the route taken. Authenticated CSV and GPX downloads let you keep a separate copy of recorded points. The manual Refresh action also calls the provider's `refresh()` method. The JSON bridge implementation re-reads `data/current_location.json`; a future Find My adapter can override `refresh()` to check its upstream service.

**Refresh does not force Apple Find My, nearby Apple devices, or the accessory to create a new location report.** Find My is a crowdsourced network, and reports can be delayed or unavailable.

## Installation

Requirements: Linux, Python 3.10 or newer, and Tailscale for private remote access.

```bash
git clone https://github.com/Phuocws13/ping-relay.git
cd ping-relay
python3 -m venv .venv
cp config.example.json config.json
cp .env.example .env
chmod 600 config.json .env
mkdir -p data logs
chmod 700 data logs
```

Edit `config.json` with the sender, recipient list, SMTP settings, and the Raspberry Pi's Tailscale IP in `webhook.bind`. Keep every secret in the private `.env` file; never commit it.

Generate a dashboard token with:

```bash
./ping-relay generate-token
```

Set the generated value as `PINGRELAY_API_TOKEN` in `.env`. Existing installations may keep `FTRACK_WEBHOOK_TOKEN`; Ping-relay accepts it as a legacy fallback. For Gmail, use an App Password where supported, not the normal account password.

Set up the dashboard password. This prompts for the password twice without echoing it, then writes only a salted PBKDF2-SHA256 hash into `.env`:

```bash
./ping-relay setup-login
chmod 600 .env
```

Keep the token private for bearer-authenticated API clients. The browser dashboard signs in with the password above and does not store the API token in browser storage.

Validate the setup and run tests:

```bash
./ping-relay check
.venv/bin/python -m unittest discover -s tests -v
```

Run the dashboard manually for initial testing:

```bash
./ping-relay serve
```

Open `http://PI-TAILSCALE-IP:8787/` from a device on the same tailnet and sign in with your dashboard password.

### systemd service

The repository includes `systemd/ping-relay.service`, configured for the standard deployment path `/home/pi/ping-relay` and the `pi` account. Review the unit if your installation path or account differs.

```bash
sudo cp systemd/ping-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ping-relay.service
sudo systemctl status ping-relay.service
```

The current application uses the `ping_relay` Python package (v1.13.0) and the `./ping-relay` launcher. The old package path is not required. The v0.1.0 archived source remains unchanged solely as a historical release record.

An optional daily send timer is provided, but it is **not enabled by default**. Enable it only after a real location provider has been installed and tested:

```bash
sudo cp systemd/ping-relay-send.service /etc/systemd/system/
sudo cp systemd/ping-relay-send.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ping-relay-send.timer
systemctl list-timers ping-relay-send.timer
```

The example timer is set for 07:00 in the Pi's local time. Review the unit and schedule before enabling it.

## Backups and recovery

Automatic backups are enabled by default. When the dashboard service starts, its background backup worker checks whether a verified backup exists within the configured interval. It creates one when needed, then checks again at the next interval. The default schedule is one backup every 24 hours, keeping the newest 7 archives in the project-root `backups/` directory.

Configure the schedule in `config.json`:

```json
"backup": {
  "enabled": true,
  "interval_hours": 24,
  "retention_count": 7,
  "directory": "backups"
}
```

The interval can be 1–168 hours and retention can be 1–30 archives. The directory must be a relative path inside the Git-ignored `backups/` subtree. Older installations receive these defaults automatically when configuration is loaded.

Create and inspect backups with the CLI:

```bash
./ping-relay backup
./ping-relay backup-list
./ping-relay backup-verify --file backups/NAME.tar.gz
```

A backup includes the active configuration file, `.env` when present, and regular files under `data/` (including dashboard settings, activity, location history, and its history checkpoint). Transient `.tmp` files, logs, the virtual environment, Git metadata, and existing backup archives are excluded. The archive includes a manifest with file sizes and SHA-256 checksums; creation verifies the completed archive before publishing it.

To restore a snapshot, stop the service first. Restore verifies the archive before changing files and creates a new pre-restore safety backup automatically:

```bash
sudo systemctl stop ping-relay.service
./ping-relay backup-restore --file backups/NAME.tar.gz --confirm
./ping-relay check
sudo systemctl start ping-relay.service
sudo systemctl status ping-relay.service --no-pager
```

Restore writes each file through a temporary file and atomic replacement; the complete multi-file restore is not one transaction. It does not delete files that are absent from the selected archive. The pre-restore safety snapshot is retained in `backups/`; check the command output for its filename. If a restore stops partway through, that safety snapshot can itself be selected with `backup-restore` to reapply the files it contains. Review restored settings before restarting the service. Backups restore application state, not application source code or the Python virtual environment.



### Encrypted backup export (optional)

Ping-relay can encrypt a verified local archive with the optional `age` command-line tool. This adds no Python dependency and does not change automatic local backups. Install `age` using your operating system's package manager before using these commands.

Create an age key pair on a separate trusted computer:

```bash
age-keygen -o pingrelay-backup-identity.txt
```

The tool prints a public recipient beginning with `age1`; copy **only that public recipient** to the Raspberry Pi. Keep `pingrelay-backup-identity.txt` private and off the Pi. Make a secure recovery copy of the identity somewhere separate from the encrypted backups. Never upload or share the private identity.

Encrypt a verified backup to a destination on a different disk or trusted mounted storage:

```bash
./ping-relay backup-encrypt \
  --file backups/NAME.tar.gz \
  --recipient age1YOUR_PUBLIC_RECIPIENT \
  --output /path/on/separate-storage/pingrelay-NAME.tar.gz.age
```

The source archive is verified before encryption. The command refuses to overwrite an existing destination and creates the encrypted file with owner-only permissions where supported. An encrypted file on the same SD card is **not** an off-device backup; copy it to storage that is physically separate from the Pi.

To recover, make the encrypted file available on a trusted computer with Ping-relay and `age`, then decrypt and verify it:

```bash
./ping-relay backup-decrypt \
  --file /path/to/pingrelay-NAME.tar.gz.age \
  --identity /path/to/pingrelay-backup-identity.txt \
  --output backups/recovered.tar.gz
./ping-relay backup-verify --file backups/recovered.tar.gz
```

The identity file must have private POSIX permissions (normally mode `0600`). Decryption does not restore files automatically. Follow the normal restore procedure only after reviewing the verified archive and stopping the service.

**Privacy and durability:** `backups/` is created with owner-only directory permissions (0700), and archives are owner-readable/writable only (0600). Backups contain SMTP credentials, dashboard authentication settings, and potentially precise location history. They are **not encrypted** and remain on the same Pi storage; filesystem permissions do not protect them from a compromised Pi account or a failed SD card. Keep this directory private and make a separate encrypted/off-device copy if you need disaster recovery.

## Dashboard settings

Open **Settings** in the dashboard to configure:

| Setting | Description |
|---|---|
| Device display name | Name shown in the dashboard and reports |
| Time zone | IANA time-zone name, such as `Asia/Ho_Chi_Minh` |
| Maximum report age | 1 minute to 7 days |
| Stale policy | Warn and allow sending, or block sending |
| Coordinate precision | 0–8 decimal places |
| Automatic refresh | Every 10–600 seconds |
| Default map zoom | Zoom level 3–19 |
| Location history | Optional; off by default |
| History retention | 1, 3, 7, or 14 days (7 days recommended) |
| Email recipients | 1–10 validated recipients |
| Email subject | Supports `{device_name}` and `{test_prefix}` |

The sender address and SMTP credentials are read-only in the dashboard. Change the sender in `config.json` and SMTP credentials in the protected `.env` file.

## Multiple trackers (optional)

The normal configuration uses one tracker and does not include a `trackers` array. The existing device and location settings are treated as the implicit `default` tracker. Multi-tracker support remains available for later, but it is not required or activated for a single-tracker setup.

Ping-relay supports up to 16 tracker entries. Each tracker has a stable lowercase ID, display name, provider, independent JSON bridge file, freshness threshold, stale policy, and coordinate precision. The dashboard selector switches the detail panel and history stream, while the map can show the latest available marker for every enabled tracker. Email sending is explicitly scoped to the selected tracker.

The existing `device` and `location` settings remain supported. When the top-level `trackers` array is absent, Ping-relay automatically treats the existing configuration as one tracker with ID `default`; no config migration is required. The `default` tracker continues to use the existing `data/current_location.json` and `data/location_history.jsonl` paths.

Example multi-tracker configuration (keep the existing top-level `device` and `location` blocks for compatibility):

```json
"trackers": [
  {
    "id": "default",
    "name": "Main tracker",
    "provider": "json_file",
    "file": "data/current_location.json",
    "enabled": true,
    "max_age_minutes": 360,
    "stale_policy": "warn",
    "coordinate_precision": 6
  },
  {
    "id": "spare",
    "name": "Second tracker",
    "provider": "json_file",
    "file": "data/trackers/spare/current_location.json",
    "enabled": true,
    "max_age_minutes": 360,
    "stale_policy": "warn",
    "coordinate_precision": 6
  }
]
```

Each non-default tracker must keep its JSON bridge under its own `data/trackers/ID/` directory. Create that directory with owner-only permissions (`mkdir -p data/trackers/spare && chmod 700 data/trackers data/trackers/spare`). Do not point two trackers at the same file. The Find My provider is still not implemented; selecting `provider: "findmy"` shows an unavailable status rather than fabricating a location.

For manual email delivery with more than one tracker, specify the tracker ID:

```bash
./ping-relay send --tracker default
./ping-relay send --tracker spare
```

## Map pinpoints and Google Maps

Use the map search field to enter a place name, address, or coordinates. Place/address searches open Google Maps in a new tab so you can select the matching result. Coordinates place a temporary pinpoint on Ping-relay's map. The **Pinpoint** toolbar button switches to click-to-drop mode; select it, click the desired point, and open that exact coordinate in Google Maps from the pin popup.

The Google Maps integration uses the universal [Maps URLs](https://developers.google.com/maps/documentation/urls/get-started) format. It does not load the Google Maps JavaScript or Places SDK, make billable Places Autocomplete/Geocoding requests, or require an API key on the Raspberry Pi. Place/address search text is sent to Google only when you submit that search. Temporary pins exist only in the current browser session: they do not alter the tracker marker, current location report, saved location history, geofence storage, or email notifications.

## Geofences and visits

Open **Geofences** in the dashboard drawer to create a circle, draw a polygon area, or draw a route corridor directly on the map for the selected tracker. Polygon corners and route points can be undone, cleared, and adjusted before saving; existing boundaries can be edited later. Corridors use a centreline with 2–1,000 points and a full width of 500–20,000 metres. Zones can record entry and exit events, track visit durations, and optionally trigger a dwell reminder after fresh reports continue to show the tracker outside the boundary. Dwell reminders are off by default and can be set from 5 minutes to 7 days. Email delivery is separately opt-in and uses only existing Ping-relay recipients. Zones and their visit/event state are stored locally in `data/geofences.json` and `data/geofence_state.json`, with owner-only file permissions; automatic backups include them.

The first valid report for a zone establishes the initial inside/outside baseline. It does not produce a false entry or exit alert. Subsequent transitions require a newer, recent report. Reports marked TEST, old, or inaccurate, reports with accuracy worse than 500 metres, and reports older than the selected tracker's freshness limit are ignored. If the gap between observations exceeds two hours, Ping-relay re-baselines rather than guessing what happened during the gap. Circle boundaries use a hysteresis margin (up to 50 metres, or 20% of the radius) to reduce boundary flapping. Polygon boundaries require at least three distinct, non-repeating corners and reject zero-area or self-intersecting outlines. Corridor boundaries use the shortest distance to the drawn centreline, with half the configured width on each side. Dwell reminders are evaluated only when another fresh, quality-checked report confirms the outside state after the configured interval. A silent tracker, stale report, or gap longer than two hours never triggers a dwell reminder; long gaps reset the dwell observation window. The reminder describes a span between observations, not continuous tracking.

### Geofence CSV exchange

Use **Download zones CSV** to export the selected tracker's circle, area, and route definitions, or **Import zones CSV** to add definitions from a CSV file. The exchange file contains boundary coordinates and alert preferences because those are required to recreate a zone; it does not contain tracker reports, saved location history, visit records, event history, or private runtime state. CSV import validates every row before writing anything, assigns fresh zone IDs, and appends to the selected tracker without replacing existing zones. Imports are limited to 100 rows and the installation-wide limit of 100 saved geofences still applies. Formula-leading names are escaped in Ping-relay's own versioned export format.

The header is `format_version,name,shape,latitude,longitude,radius_meters,vertices,path,width_meters,enabled,notify_on_entry,notify_on_exit,email_enabled,dwell_enabled,dwell_minutes`. The `shape` column uses `circle`, `area`, or `route`; `vertices` and `path` are compact JSON arrays of latitude/longitude points. Circle rows use `latitude`, `longitude`, and `radius_meters`; route rows use `path` and `width_meters`. Imported zones are assigned to the tracker selected in the dashboard. A failed row rejects the complete import, so no partial set is saved.

Route-corridor notifications use route-specific wording: **Back on the route**, **Left the route**, and **Still off the route**. The corridor overlay adjusts its approximate screen width as the map zoom changes; the stored width and geofence calculations continue to use metres.


The visit report supports date-range and per-zone filters, with a CSV export containing tracker, zone, entry/exit times, observed duration, and status (never coordinates). The visit list defaults to the last 30 days. Visit duration is the observed span between the first inside report and the latest inside/exit report; Ping-relay does not keep adding time while a tracker is silent. A visit that was already underway when monitoring started is labelled as first seen rather than claiming an observed arrival. Editing a zone's boundary resets its current monitoring baseline but preserves completed visits; deleting a zone removes its saved visit/event history. The authenticated `/api/geofences/visits` endpoint supports date-filtered visit reports.

Only configure geofences for a tracker you own or whose location has been knowingly shared with you. A visit means that a location report fell inside the boundary; it is not proof that a person was physically present. Crowdsourced Find My reports can be delayed or inaccurate, and Ping-relay still does not retrieve Apple Find My reports directly.

## Location bridge format

Until a verified Find My adapter is available, the configured `json_file` provider reads `data/current_location.json`.

```json
{
  "device_name": "Apple Find My tracker (45297 / CM816)",
  "lat": 10.123456,
  "lng": 106.654321,
  "timestamp": "2027-01-01T10:15:00+07:00",
  "source": "Apple Find My network",
  "accuracy": 25,
  "sampleCount": 3,
  "isInaccurate": false,
  "isOld": false,
  "locationFinished": true,
  "battery": {
    "level": null,
    "status": 1
  }
}
```

Use genuine coordinates and a timezone-aware report timestamp only. Do not use the example coordinates as a real location. The optional `is_test` boolean must be `true` for simulated records; those records are labelled TEST and cannot be sent by the real-location send command. The JSON bridge accepts both Ping-relay's `latitude`/`longitude`/`last_reported_at` names and TagLogger-style `lat`/`lng`/`timestamp` names. It also normalizes optional `timestampMs` (authoritative when supplied), `endTimestampMs`, `accuracy`, `sampleCount`, `isInaccurate`, `isOld`, `locationFinished`, and `battery.status`. Horizontal accuracy is an error radius in metres; the sample count represents grouped sightings; battery status uses 0=unknown, 1=good, 2=medium, 3=low, 4=critical. All metadata is optional and should only be supplied when the upstream source provides it. TagLogger-style field compatibility is format support only: Ping-relay does not connect to the hosted TagLogger API or require a TagLogger account.

Generate a separate test file without touching the configured live bridge:

```bash
./ping-relay simulate-location
./ping-relay validate-location --file data/simulated_location.json
```

To validate the currently configured bridge instead, run `./ping-relay validate-location`. The simulator defaults to `0,0` and always writes `is_test: true`; it is not a real tracker location.

## Location states

- **Waiting:** no report has been received yet. This is normal before the tracker is connected or before the first bridge file is written.
- **Unavailable:** the provider could not be read or returned an error. Check the provider and service logs.
- **Available:** a valid report is within the configured maximum age. It is the latest report returned by the source, not guaranteed live GPS.
- **Stale:** a valid report exceeds the configured maximum age or has a timestamp too far in the future. The dashboard displays its age and applies the configured warn/block send policy.

## Security and privacy

- Keep `.env`, `config.json`, live location data, dashboard settings, activity data, geofence definitions/state, and logs out of Git.
- Keep the API bearer token, password hash, SMTP secret, and all local state private.
- The GitHub Actions Python setup action is pinned to a verified full commit SHA rather than a mutable version tag. Newly generated dashboard password hashes use PBKDF2-HMAC-SHA256 with 600,000 iterations and a unique 16-byte random salt; plaintext passwords are never written to disk. Existing 310,000-iteration hashes remain valid. After upgrading, run `./ping-relay setup-login` with the same password to generate a stronger hash, then restart the service.
- Browser sessions use an HttpOnly, SameSite=Strict cookie, expire after 30 minutes of inactivity or 12 hours maximum, and are invalidated when the service restarts. Failed logins are rate-limited.
- Mutating browser requests are checked for same-origin; the API still accepts bearer tokens for existing trusted integrations.
- The dashboard limits concurrent HTTP handlers to eight, applies a 15-second socket timeout, and returns HTTP 503 with a short retry hint when all handler slots are busy. Login password checks are serialized separately from the dashboard state lock to limit CPU contention on the Pi.
- Bind only to a Tailscale IP or loopback. Do not bind to `0.0.0.0` or forward the port from your router.
- The supplied systemd units use `UMask=0077` so newly created service files default to owner-only permissions; sensitive files are additionally created with explicit restrictive modes.
- `/health` is unauthenticated and returns only basic service health. `/api/session` exposes only whether the browser has a valid session; dashboard data and controls under `/api/*` require a session or valid bearer token.
- The HTML login screen and local app assets contain no live location/settings data. The dashboard shell is hidden and inert until sign-in succeeds. Map-library CDN requests and OpenStreetMap tile requests begin only after authentication.
- The dashboard currently uses HTTP on the Tailscale interface. Keep it tailnet-only; do not expose this port directly to the internet. Configure HTTPS and a Secure cookie before using a public reverse proxy.
- The activity feed does not store coordinates, map URLs, email bodies, or secrets.
- CSV and GPX history exports are served only through the authenticated API. Export files contain precise coordinates and timestamps; store and share them as private location data.
- Location history is disabled by default. When enabled in Dashboard Settings, the Ping-relay service checks the configured provider in the background at the Automatic refresh interval and stores only unique real reports in `data/location_history.jsonl`, even when no browser is connected. Simulated TEST reports are excluded. Collection stops when the setting is disabled or the service stops. Retention is 1, 3, 7, or 14 days (7 by default). Clearing or expiring a report does not immediately re-add an unchanged source report: a private, permission-restricted SHA-256 checkpoint in `data/location_history.jsonl.cursor` remembers only its fingerprint, not its coordinates. This is precise location data: keep it private and use the shortest retention that meets your needs.
- Backup archives include `.env`, configuration, and saved application data. They are stored locally in `backups/` with owner-only permissions but are not encrypted. Keep archives private and copy them securely off the Pi for protection against device or storage failure.
- The map uses Leaflet from a browser CDN and OpenStreetMap raster tiles. The viewing device needs internet access for these assets and tiles. Tile requests reveal the approximate map area being viewed to the tile provider; Ping-relay's access token and email credentials are not sent to the tile provider.

## Versions

- **1.3.0** — Added scheduled protected backups of configuration, `.env`, and application data, manifest/SHA-256 verification, retention, manual backup-list/verify commands, guarded restore with a pre-restore safety snapshot, and backup health diagnostics.
- **1.2.1** — Fixed a diagnostics `NameError` by importing the shared project-path resolver used for provider and log-file checks.
- **1.2.0** — Fixed the stale overflow-menu callback left in Settings loading and added an authenticated diagnostics view for process uptime, provider/bridge state, SMTP configuration and last delivery, local storage, network bind scope, and history-worker status. SMTP and Tailscale connectivity are explicitly distinguished from local configuration checks.
- **1.1.0** — Simplified the dashboard by removing repeated controls, collapsing Recent Activity by default, adding timezone-correct history date presets, one-tap Google Maps link copying, and keyboard shortcuts (R refresh, L locate, D details, Escape close). Reduced the desktop sidebar width and tightened report summary cards.
- **1.0.0** — Renamed the active Python package to `ping_relay`, removed the obsolete `finetrack` launcher, and rebuilt the mobile layout around a full-screen map with a touch-friendly details drawer. Desktop keeps its persistent collapsible details sidebar. Updated tracker defaults for Apple Find My accessory 45297 / CM816.
- **0.9.0** — Authenticated CSV and GPX-waypoint exports for the selected location-history date range, with safer metadata encoding and export tests.

- **0.8.0** — Date-filtered location-history explorer with a route polyline, report-point selection, timeline playback, and a polished accessible motion system.
- **0.7.0** — Background location-history collection while the service is running, independent of browser activity; uses the configured automatic-refresh interval and remains opt-in.
- **0.6.0** — Atomic and strictly validated location bridge, separate TEST-only location simulator and validator, send guard for test reports, optional private location history with configurable retention and manual deletion.
- **0.5.0** — Login-first privacy screen, lazy-loaded map resources, hidden protected UI before authentication, sun/moon theme indicator, corrected map marker/icon alignment, improved mobile touch targets, reduced public session metadata.
- **0.4.0** — Dark/light/system themes, collapsible details panel, animations, password-only login, expiring HttpOnly sessions, login throttling, and API/CSRF hardening.
- **0.3.0** — Ping-relay branding, expanded settings, live dashboard polling, manual provider refresh, clearer report states, and refined responsive map UI.
- **0.2.0** — Initial map-first dashboard and authenticated API.
- **0.1.0** — Original CLI, SMTP email, Google Maps link, JSON location bridge, and authenticated webhook. Sanitized source is preserved under `releases/v0.1.0/source/`.

The archived v0.1.0 source intentionally preserves the historical source as it existed for that release. Historical references there are not part of the current application UI.

## Find My integration status

The Apple Find My integration for the selected 45297 / CM816 accessory remains a future task. The current provider interface accepts a validated JSON report; do not describe the tracker as connected until a real report is retrieved and verified.

Run `./ping-relay findmy-check` to inspect the locally installed optional FindMy.py package version. This is deliberately a **local-only preflight**: it does not load `.env`, sign in to Apple, contact Apple servers, inspect account/session files, or read accessory key material. The authenticated Diagnostics panel shows the same non-sensitive readiness summary.

As of January 1, 2027, PyPI's latest FindMy.py release is 0.10.2. Upstream issue #278 was closed on October 25, 2026 after working report-fetch examples were demonstrated with macOS/iOS-provenance Anisette sessions; this does not mean every Linux provisioning path is fixed. The proposed macOS Anisette integration remains open in [PR #279](https://github.com/malmeloo/FindMy.py/pull/279). More importantly for a fresh Raspberry Pi setup, [issue #286](https://github.com/malmeloo/FindMy.py/issues/286) reports new local Anisette provisioning failures and failed remote-Anisette login attempts. That report says previously provisioned sessions may still work, so **do not delete an existing FindMy.py account/session file or Anisette state as a troubleshooting step**. Ping-relay flags 0.10.2 as a compatibility risk and treats other installed versions as unverified; it does not enable live Find My retrieval based on a version check alone. See [issue #278](https://github.com/malmeloo/FindMy.py/issues/278), [PR #279](https://github.com/malmeloo/FindMy.py/pull/279), and [issue #286](https://github.com/malmeloo/FindMy.py/issues/286).

Research references:
- https://github.com/malmeloo/FindMy.py
- https://github.com/stek29/export-findmy
