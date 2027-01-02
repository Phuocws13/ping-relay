# Ping-relay Operations Guide

This guide covers routine checks and maintenance for the current **Ping-relay 1.27.0** application. For installation, configuration structure, map behavior, geofences, privacy details, and the location bridge schema, start with the [main README](../README.md). Release-by-release changes are in the [changelog](../CHANGELOG.md).

## Runtime requirements

- Linux and Python **3.10 or newer**.
- No mandatory third-party Python runtime packages.
- Tailscale is recommended for private remote access. Keep the dashboard bound to loopback or a trusted Tailscale address; do not expose port 8787 directly to the internet.
- The optional `age` command-line utility is required only for encrypted backup export/import. It is not a Python dependency.

The supplied systemd unit assumes user/group `pi`, working directory `/home/pi/ping-relay`, and a virtual environment at `.venv`. Adjust the unit if your installation differs.

## CLI quick reference

Run commands from the project directory. The launcher uses `.venv/bin/python` when it exists, otherwise it falls back to `python3`.

| Command | Purpose |
|---|---|
| `./ping-relay --version` | Print the application version. |
| `./ping-relay check` | Validate configuration and show readiness. |
| `./ping-relay status` | Show non-sensitive service readiness. |
| `./ping-relay serve` | Run the private dashboard and authenticated API in the foreground. |
| `./ping-relay validate-location` | Validate the configured JSON location bridge without sending email. |
| `./ping-relay validate-location --file PATH` | Validate a specific JSON report. |
| `./ping-relay simulate-location` | Write a TEST-only report to a separate file (default: `data/simulated_location.json`). |
| `./ping-relay preview` | Render a local email preview without sending. |
| `./ping-relay preview --test-data` | Render a preview using clearly labelled simulated coordinates. |
| `./ping-relay test-email --confirm` | Send a clearly labelled test email using simulated data. |
| `./ping-relay send` | Send an email using the latest valid report for the default tracker. |
| `./ping-relay send --tracker ID` | Select a tracker explicitly when multiple trackers are configured. |
| `./ping-relay findmy-check` | Inspect local FindMy.py package metadata only; it does not connect to Apple. |
| `./ping-relay generate-token` | Generate a private bearer token for trusted API integrations. |
| `./ping-relay setup-login` | Set or replace the dashboard password hash interactively. |

The real-location send command refuses TEST reports and follows the configured stale-location policy. Do not use `simulate-location` output as a real tracker report. The test-email command sends a message containing simulated data and requires the explicit `--confirm` flag.

## Check the service

For the supplied systemd unit:

```bash
sudo systemctl status ping-relay.service --no-pager
sudo journalctl -u ping-relay.service -n 100 --no-pager
```

Common service operations:

```bash
sudo systemctl start ping-relay.service
sudo systemctl stop ping-relay.service
sudo systemctl restart ping-relay.service
sudo systemctl enable ping-relay.service
```

The dashboard normally listens on port **8787**. Reach it through the configured private interface (for example, the Raspberry Pi's Tailscale IP). The unauthenticated `/health` endpoint exposes only basic service health; dashboard data and controls require a valid browser session or bearer token.

## Routine backup checks

Automatic backups are enabled by default: one verified archive every 24 hours, retaining the newest seven archives. The schedule and retention are configurable under the top-level `backup` object in `config.json`.

Create, list, and verify a backup:

```bash
./ping-relay backup
./ping-relay backup-list
./ping-relay backup-verify --file backups/NAME.tar.gz
```

A backup contains configuration, `.env` when present, and saved application data. It can therefore contain SMTP credentials, dashboard authentication settings, and precise location history. Local archives are permission-restricted but **not encrypted** and do not protect against loss of the Pi's storage. Keep an encrypted copy on separate storage when disaster recovery is required.

### Restore a backup

Stop the service before restoring. The restore command verifies the archive and creates a pre-restore safety backup before replacing files.

```bash
sudo systemctl stop ping-relay.service
./ping-relay backup-verify --file backups/NAME.tar.gz
./ping-relay backup-restore --file backups/NAME.tar.gz --confirm
./ping-relay check
sudo systemctl start ping-relay.service
sudo systemctl status ping-relay.service --no-pager
```

Restore is not a single multi-file transaction and does not delete files absent from the archive. Read the command output and retain the pre-restore safety snapshot. Backups restore application state, not source code or the virtual environment.

### Optional encrypted export

Encrypted backup commands require the external `age` utility:

```bash
./ping-relay backup-encrypt \
  --file backups/NAME.tar.gz \
  --recipient age1YOUR_PUBLIC_RECIPIENT \
  --output /path/on/separate-storage/pingrelay-NAME.tar.gz.age

./ping-relay backup-decrypt \
  --file /path/to/pingrelay-NAME.tar.gz.age \
  --identity /path/to/pingrelay-backup-identity.txt \
  --output backups/recovered.tar.gz

./ping-relay backup-verify --file backups/recovered.tar.gz
```

Create and retain the private age identity on a separate trusted device. Only the public recipient belongs on the Pi. Decryption verifies the Ping-relay archive but does not restore it automatically.

## Upgrade an existing checkout

Use a maintenance window because stopping the service temporarily interrupts dashboard access and background collection. From the project directory:

1. Stop the service so it is not writing application state during maintenance.
2. Create and verify a backup.
3. Check for local changes before pulling.
4. Fast-forward the checkout; do not reset or force-update a branch to make an upgrade succeed.
5. Run the configuration check and test suite.
6. Start the service and verify its status and logs.

Example:

```bash
sudo systemctl stop ping-relay.service
./ping-relay backup
./ping-relay backup-list
git status --short
git pull --ff-only
./ping-relay --version
./ping-relay check
.venv/bin/python -m unittest discover -s tests -v
sudo systemctl start ping-relay.service
sudo systemctl status ping-relay.service --no-pager
sudo journalctl -u ping-relay.service -n 50 --no-pager
```

If `git status --short` shows local edits, review and preserve them before updating. If `git pull --ff-only` reports divergence, stop and inspect the branch history rather than using `git reset --hard`. Do not update while the service is still writing location history or geofence state.

## Troubleshooting

| Symptom | Checks |
|---|---|
| Dashboard shows **Waiting** | Confirm the provider is configured and the expected JSON bridge file has been created. |
| Provider shows **Unavailable** | Run `./ping-relay validate-location`; check JSON syntax, UTF-8 encoding, file permissions, configured path, and service logs. |
| Location is **Stale** | Check the report timestamp and timezone, the tracker's `max_age_minutes`, and the warn/block policy. |
| No location history appears | History is disabled by default. Enable it in Dashboard Settings and keep the service running; TEST reports are excluded. |
| A geofence has no initial arrival event | The first valid observation establishes a baseline. A transition is recorded only after a later, fresh, quality-checked report. |
| Geofence events pause after a long gap | Gaps over two hours cause a new baseline rather than guessed movement or presence. |
| Email delivery fails | Check the sender, SMTP host/port/security, and locally configured `SMTP_PASSWORD`; inspect service logs. Use `test-email --confirm` only when a labelled simulated email is appropriate. |
| Map tiles do not load | The viewing device needs internet access to load the map library and selected tile provider. Check browser connectivity and provider attribution/fallback state. |
| Find My readiness is not available | `findmy-check` is only a local package metadata check. Direct Apple Find My retrieval is not implemented; a profile or installed package does not mean the tracker is connected. |

## Data and privacy reminders

- Keep `.env`, `config.json`, live reports, location history, geofence files, activity data, and backup archives private and out of Git.
- Location History is disabled by default. Choose the shortest retention period that meets the need.
- CSV/GPX exports contain precise coordinates and timestamps; treat them as sensitive location data.
- Geofence visits describe observations from reports, not continuous presence or proof that a person was physically at a place.
- Use geofences only for a tracker you own or whose location has been knowingly shared with you.
- Do not expose the dashboard port to the public internet. Tailscale-only access is the intended remote-access model.
