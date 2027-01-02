# Ping-relay CLI Reference

The Ping-relay CLI follows the discoverable command style of Pi-hole's `pihole` utility: a single command entry point, clear command families, focused help, and practical administration commands. It keeps Ping-relay-specific operations separate and does not add Pi-hole DNS functionality.

Run commands from the project directory using `./ping-relay`. The launcher uses `.venv/bin/python` when the project virtual environment exists, otherwise it uses `python3`.

## Help and version

```bash
./ping-relay --help
./ping-relay help
./ping-relay help location
./ping-relay help backup restore
./ping-relay -v
./ping-relay version
```

Running `./ping-relay` without arguments displays the top-level help successfully. Most commands also accept `--help` directly, for example `./ping-relay email send --help`.

The global configuration option can be placed before or after the command:

```bash
./ping-relay --config /path/to/config.json status
./ping-relay location validate --config /path/to/config.json
```

The short form is `-c`.

## Core commands

| Command | Purpose |
|---|---|
| `status` | Show non-sensitive configuration and local readiness. |
| `check` | Validate configuration and show readiness. |
| `diagnose` / `diagnostics` | Aliases for `check`. |
| `serve` | Run the private dashboard and authenticated API in the foreground. |
| `version` / `-v` | Show the installed Ping-relay version. |

`status` and `check` read the application configuration; they do not start, stop, restart, or modify the systemd service.

## Location provider

```bash
./ping-relay location validate
./ping-relay location validate --file data/current_location.json
./ping-relay location simulate
./ping-relay location simulate --latitude 10.8 --longitude 106.6
./ping-relay location simulate --output data/simulated_location.json
```

- `location validate` validates the configured JSON bridge or the file supplied with `--file`. It never sends an email.
- `location simulate` writes a separate report marked `is_test: true`; the default path is `data/simulated_location.json`. It does not overwrite the configured live bridge by default.

Short group alias: `loc`.

## Email

```bash
./ping-relay email send
./ping-relay email send --tracker default
./ping-relay email send --force-stale
./ping-relay email preview
./ping-relay email preview --test-data
./ping-relay email test --confirm
```

- `email send` sends the latest valid report for the default tracker. Specify `--tracker ID` when multiple trackers are configured.
- `--force-stale` overrides stale-location blocking only after the report age has been reviewed.
- `email preview` renders an HTML preview locally and does not send it. The output defaults to `output/preview.html`.
- `email test --confirm` sends a test message containing simulated coordinates. The explicit confirmation flag is required.

Short group alias: `mail`.

## Authentication

```bash
./ping-relay auth setup-password
./ping-relay auth token
```

- `auth setup-password` prompts for the dashboard password twice and stores only the salted password hash in `.env`. The service must be restarted to load a changed password.
- `auth token` prints a new random bearer token. Copy it into `PINGRELAY_API_TOKEN` in the private `.env` file. Treat the printed value as a secret and do not paste it into tickets, logs, or source control.

## Backups

```bash
./ping-relay backup
./ping-relay backup create
./ping-relay backup list
./ping-relay backup verify --file backups/NAME.tar.gz
./ping-relay backup restore --file backups/NAME.tar.gz --confirm
```

- `backup` and `backup create` create and verify a protected archive.
- `backup list` lists locally stored Ping-relay archives.
- `backup verify` checks the manifest and file SHA-256 digests.
- `backup restore` verifies first, creates a pre-restore safety snapshot, then restores the files in the archive.

**Before restoring:** stop `ping-relay.service`, verify the selected archive, review the restore target, and supply `--confirm`. Restore is not a single multi-file transaction. It does not delete files absent from the selected archive. Review the command output and retain the safety snapshot.

Optional encryption uses the external `age` command-line utility; it does not add a Python dependency:

```bash
./ping-relay backup encrypt \
  --file backups/NAME.tar.gz \
  --recipient age1YOUR_PUBLIC_RECIPIENT \
  --output /path/on/separate-storage/pingrelay-NAME.tar.gz.age

./ping-relay backup decrypt \
  --file /path/to/pingrelay-NAME.tar.gz.age \
  --identity /path/to/pingrelay-backup-identity.txt \
  --output backups/recovered.tar.gz

./ping-relay backup verify --file backups/recovered.tar.gz
```

Create and retain the private age identity on a separate trusted device. Only the public recipient belongs on the Pi. A decrypted archive is verified but not restored automatically.

## Find My readiness

```bash
./ping-relay findmy check
```

This is a local metadata-only preflight. It does not load `.env`, sign in to Apple, contact Apple servers, inspect account/session files, or read accessory key material. A package version or tracker profile does not mean live Find My retrieval is implemented.

## Backwards-compatible commands

The previous flat command names remain available so that existing shell scripts and installations do not break.

| Legacy form | Preferred form |
|---|---|
| `check` | `check` |
| `findmy-check` | `findmy check` |
| `generate-token` | `auth token` |
| `setup-login` | `auth setup-password` |
| `validate-location` | `location validate` |
| `simulate-location` | `location simulate` |
| `send` | `email send` |
| `preview` | `email preview` |
| `test-email --confirm` | `email test --confirm` |
| `backup-list` | `backup list` |
| `backup-verify` | `backup verify` |
| `backup-restore` | `backup restore` |
| `backup-encrypt` | `backup encrypt` |
| `backup-decrypt` | `backup decrypt` |

The `backup` command remains shorthand for `backup create`.

## Safety and scope

- The CLI does not automatically invoke `sudo` or change operating-system network configuration.
- It does not start, stop, or restart systemd units. Use the documented `systemctl` commands for service administration.
- TEST reports cannot be sent as real tracker-location emails.
- Direct Apple Find My retrieval is not implemented; the configured JSON bridge remains the active input.
- Keep `.env`, API tokens, private age identities, backup archives, and location exports confidential.
- Keep the dashboard on loopback or a trusted Tailscale interface. Do not expose port 8787 directly to the public internet.
