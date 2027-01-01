# Ping-Relay v0.1.0 — archived release

This is the first release, originally developed as FineTrack Mailer. It is preserved here as a source snapshot for reference.

## Capabilities

- Python CLI for configuration checks, preview generation, test emails, and live email send attempts.
- SMTP delivery with HTML and plain-text email templates.
- Google Maps coordinate links.
- JSON-file location provider interface.
- Coordinate range and timezone-aware timestamp validation.
- Configurable stale-location warning/block policy.
- Authenticated bearer-token webhook with Tailscale address validation and cooldown.
- systemd service and optional daily timer examples.
- No mandatory third-party Python runtime dependencies.

## Important limitation

The real UGREEN FineTrack Duo 2 / Apple Find My adapter was not implemented in v0.1.0. The project consumed a normalized data/current_location.json report. Do not treat sample coordinates as a real tracker position.

## Source layout

The exact v0.1.0 source files are under source/. The active application is the map-first v0.2.0 code at the repository root.

The original personalized config.json, .env, SMTP password, WeatherAPI key, runtime location reports, and logs were excluded. config.example.json and .env.example contain placeholders only.

## Tests

The archived v0.1.0 suite passed 6/6 tests before transfer:

```bash
python3 -m unittest discover -s tests -v
```
