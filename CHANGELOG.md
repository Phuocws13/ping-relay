# Changelog

All notable project changes are recorded here.

## [0.3.0] - 2027-01-01

- Rebranded the active application UI, CLI output, email templates, logging, and service metadata as PingRelay.
- Kept the historical `finetrack` launcher and `finetrack_mailer` Python package for compatibility; added the `ping-relay` launcher and canonical `ping-relay.service`.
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
