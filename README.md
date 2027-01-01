# Ping-Relay

**Your location. Your map. Your notifications.**

Ping-Relay is a lightweight, self-hosted location-reporting dashboard and notification service designed for a Raspberry Pi Zero 2 W. It provides a private map-first web interface, authenticated remote triggers, and customizable email notifications. The initial implementation was developed as FineTrack Mailer; the repository now uses the Ping-Relay project name.

> **Current version: 0.2.0 (dashboard foundation).** The application is operational for dashboard, email, configuration, and trigger workflows when supplied with a valid location report. The real UGREEN FineTrack Duo 2 / Apple Find My location adapter is **not yet implemented or verified**. Until then, the application reads a location report from a local JSON bridge.

## Features in v0.2.0

- Private map-first dashboard with responsive desktop and mobile layouts.
- Leaflet map with OpenStreetMap tiles and attribution.
- Direct Google Maps coordinate links.
- Bearer-token protected dashboard APIs and email trigger.
- Tailscale-only or loopback binding; do not expose the service publicly.
- SMTP email with HTML and plain-text templates.
- Configurable recipients, subject, timezone, coordinate precision, and stale-report policy.
- Activity feed that records actions and timestamps, not coordinates.
- CLI maintenance commands and systemd service/timer examples.
- No mandatory third-party Python runtime packages.

## Architecture

```text
Browser (over Tailscale)
        |
        v
Ping-Relay dashboard + authenticated API
        |
        +---- Location provider (JSON bridge for now)
        |
        +---- Email renderer and SMTP delivery
        |
        +---- Non-coordinate activity history
        v
Raspberry Pi Zero 2 W
```

The dashboard uses Leaflet from a browser CDN and OpenStreetMap raster tiles. The viewing device needs internet access to load those assets and tiles. OpenStreetMap tile requests reveal the approximate map area being viewed to the tile provider; the dashboard token and email credentials are not sent to the tile provider.

## Quick start

Requirements: Linux, Python 3.10 or newer, and (for private remote access) Tailscale.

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

Edit config.json with your email sender, recipient list, SMTP settings, and the Raspberry Pi's Tailscale IP in webhook.bind. Put the SMTP app password and a newly generated dashboard/API token in .env; never commit those values. Generate a token with:

```bash
./finetrack generate-token
```

Set the generated value as FTRACK_WEBHOOK_TOKEN in .env. For Gmail, use an App Password where supported, not your normal account password.

Check the configuration and run the tests:

```bash
./finetrack check
python3 -m unittest discover -s tests -v
```

Run the application manually for initial testing:

```bash
./finetrack serve
```

Open http://PI-TAILSCALE-IP:8787/ from a device on the same tailnet and unlock the dashboard using the bearer token. The systemd/finetrack-webhook.service file is configured for the original deployment path /home/pi/finetrack-mailer; update its paths and service name if you install the repository elsewhere.

## Location bridge format

Until a verified Find My adapter is available, the configured json_file provider reads data/current_location.json. A real integration must write an actual report in this shape:

```json
{
  "device_name": "UGREEN FineTrack Duo 2",
  "latitude": 10.123456,
  "longitude": 106.654321,
  "last_reported_at": "2027-01-01T10:15:00+07:00",
  "source": "Apple Find My network"
}
```

Use genuine coordinates and a timezone-aware report timestamp only. Find My reports can be delayed or unavailable; they are not guaranteed live GPS. Do not use the example coordinates as a real location.

## Security and privacy

- Keep .env, config.json, live location data, activity data, and logs out of Git.
- Keep the bearer token private. Anyone with tailnet access and the token can use the dashboard and API.
- Bind only to a Tailscale IP or loopback. Never bind to 0.0.0.0 or forward the port from your router.
- /health is unauthenticated and returns only basic service health. All /api/* and /send trigger routes require bearer authentication.
- The activity feed does not store coordinates or map URLs.
- The original personalized configuration and secrets from local deployments are not included in this repository.

## Versions

- **v0.2.0** — current map-first dashboard source is maintained at the repository root. See CHANGELOG.md for details.
- **v0.1.0** — original CLI, SMTP email, Google Maps link, JSON location bridge, and authenticated webhook. Its complete sanitized source snapshot is preserved under releases/v0.1.0/source/.

The original v0.1.0 personalized config.json, .env, SMTP password, WeatherAPI key, location data, and logs were not transferred. The archived release contains placeholder-only configuration examples.

## Find My integration status

The actual UGREEN FineTrack Duo 2 / Apple Find My adapter remains a future integration task. The current provider interface accepts a validated JSON report; do not describe the tracker as connected until a real report is retrieved and verified. A Find My report is crowdsourced and may be delayed or unavailable.

Community research references:
- https://github.com/malmeloo/FindMy.py
- https://github.com/stek29/export-findmy
