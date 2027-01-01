# PingRelay

**Your location. Your map. Your notifications.**

PingRelay is a lightweight, self-hosted location reporting dashboard and notification service designed for a Raspberry Pi Zero 2 W. It provides a private map-first web interface, authenticated remote controls, configurable email notifications, and a location-provider interface.

> **Current version: 0.3.0.** The dashboard, email delivery, settings, and refresh workflows are implemented. The UGREEN FineTrack Duo 2 / Apple Find My adapter is **not yet implemented or verified**. Until then, PingRelay reads location reports from a local JSON bridge.

## Features

- Responsive map-first dashboard for desktop and mobile.
- Leaflet map with OpenStreetMap tiles, marker, zoom controls, and a recenter control.
- Google Maps coordinate links and copy-to-clipboard.
- Automatic authenticated dashboard polling with configurable 10–600 second interval.
- Manual **Refresh** action that re-reads the latest report from the configured provider.
- Clear **waiting**, **unavailable**, **available**, and **stale** location states.
- Stale-location policy: warn when sending, or block sending.
- Editable device display name, time zone, maximum report age, coordinate precision, map zoom, email recipients, and email subject.
- Settings persist in `data/dashboard_settings.json`, separately from the main config.
- Authenticated dashboard APIs and email trigger; public `/health` exposes only basic service health.
- SMTP email with HTML and plain-text templates.
- Activity feed records actions and timestamps, not coordinates or map links.
- CLI maintenance commands and a systemd service template.
- No mandatory third-party Python runtime packages.

## Architecture

```text
Browser (over Tailscale)
        |
        v
PingRelay map dashboard + authenticated API
        |
        +---- Location provider (JSON bridge for now)
        |
        +---- Email renderer and SMTP delivery
        |
        +---- Non-coordinate activity history
        v
Raspberry Pi Zero 2 W
```

The browser automatically polls PingRelay for current provider status. The manual Refresh action calls the provider's `refresh()` method. The JSON bridge implementation re-reads `data/current_location.json`; a future Find My adapter can override `refresh()` to check its upstream service.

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

Edit `config.json` with the sender, recipient list, SMTP settings, and the Raspberry Pi's Tailscale IP in `webhook.bind`. Put the SMTP App Password and dashboard token in `.env`; do not commit these values.

Generate a dashboard token with:

```bash
./ping-relay generate-token
```

Set the generated value as `FTRACK_WEBHOOK_TOKEN` in `.env`. That environment variable name is retained for compatibility with earlier FineTrack Mailer installations. For Gmail, use an App Password where supported, not the normal account password.

Validate the setup and run tests:

```bash
./ping-relay check
.venv/bin/python -m unittest discover -s tests -v
```

Run the dashboard manually for initial testing:

```bash
./ping-relay serve
```

Open `http://PI-TAILSCALE-IP:8787/` from a device on the same tailnet and unlock PingRelay using the bearer token.

### systemd service

The repository includes `systemd/ping-relay.service`, configured for the standard deployment path `/home/pi/ping-relay` and the `pi` account. Review the unit if your installation path or account differs.

```bash
sudo cp systemd/ping-relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ping-relay.service
sudo systemctl status ping-relay.service
```

The older `./finetrack` launcher and `finetrack_mailer` Python package remain as compatibility names. New installations should use `./ping-relay` and `ping-relay.service`.

An optional daily send timer is provided, but it is **not enabled by default**. Enable it only after a real location provider has been installed and tested:

```bash
sudo cp systemd/ping-relay-send.service /etc/systemd/system/
sudo cp systemd/ping-relay-send.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ping-relay-send.timer
systemctl list-timers ping-relay-send.timer
```

The example timer is set for 07:00 in the Pi's local time. Review the unit and schedule before enabling it.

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
| Email recipients | 1–10 validated recipients |
| Email subject | Supports `{device_name}` and `{test_prefix}` |

The sender address and SMTP credentials are read-only in the dashboard. Change the sender in `config.json` and SMTP credentials in the protected `.env` file.

## Location bridge format

Until a verified Find My adapter is available, the configured `json_file` provider reads `data/current_location.json`.

```json
{
  "device_name": "UGREEN FineTrack Duo 2",
  "latitude": 10.123456,
  "longitude": 106.654321,
  "last_reported_at": "2027-01-01T10:15:00+07:00",
  "source": "Apple Find My network"
}
```

Use genuine coordinates and a timezone-aware report timestamp only. Do not use the example coordinates as a real location.

## Location states

- **Waiting:** no report has been received yet. This is normal before the tracker is connected or before the first bridge file is written.
- **Unavailable:** the provider could not be read or returned an error. Check the provider and service logs.
- **Available:** a valid report is within the configured maximum age. It is the latest report returned by the source, not guaranteed live GPS.
- **Stale:** a valid report exceeds the configured maximum age or has a timestamp too far in the future. The dashboard displays its age and applies the configured warn/block send policy.

## Security and privacy

- Keep `.env`, `config.json`, live location data, dashboard settings, activity data, and logs out of Git.
- Keep the bearer token private. Anyone with tailnet access and the token can use the dashboard and API.
- Bind only to a Tailscale IP or loopback. Do not bind to `0.0.0.0` or forward the port from your router.
- `/health` is unauthenticated and returns only basic service health. All `/api/*` and email trigger routes require bearer authentication.
- The activity feed does not store coordinates, map URLs, email bodies, or secrets.
- The map uses Leaflet from a browser CDN and OpenStreetMap raster tiles. The viewing device needs internet access for these assets and tiles. Tile requests reveal the approximate map area being viewed to the tile provider; PingRelay's access token and email credentials are not sent to the tile provider.

## Versions

- **0.3.0** — PingRelay branding, expanded settings, live dashboard polling, manual provider refresh, clearer report states, and refined responsive map UI.
- **0.2.0** — Initial map-first dashboard and authenticated API.
- **0.1.0** — Original CLI, SMTP email, Google Maps link, JSON location bridge, and authenticated webhook. Sanitized source is preserved under `releases/v0.1.0/source/`.

The archived v0.1.0 source intentionally preserves the historical source as it existed for that release. Historical references there are not part of the current application UI.

## Find My integration status

The actual UGREEN FineTrack Duo 2 / Apple Find My adapter remains a future integration task. The current provider interface accepts a validated JSON report; do not describe the tracker as connected until a real report is retrieved and verified.

Research references:
- https://github.com/malmeloo/FindMy.py
- https://github.com/stek29/export-findmy
