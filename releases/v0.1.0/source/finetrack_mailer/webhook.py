from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .email_service import send_location_email
from .location import get_provider


class WebhookConfigurationError(RuntimeError):
    pass


def _validate_bind_address(address: str, tailscale_only: bool) -> None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError as exc:
        raise WebhookConfigurationError("webhook.bind must be an IP address, not a hostname") from exc
    if not tailscale_only:
        if ip.is_unspecified:
            raise WebhookConfigurationError("Binding to 0.0.0.0/:: is disabled; use loopback or a specific private interface address")
        return
    if ip.is_loopback:
        return
    tailscale_network = ipaddress.ip_network("100.64.0.0/10")
    if ip not in tailscale_network:
        raise WebhookConfigurationError("With allow_tailscale_only=true, bind to 127.0.0.1 or the Pi's 100.64.0.0/10 Tailscale IP")


def run_webhook(config: dict[str, Any], root: Path, logger: logging.Logger) -> None:
    settings = config["webhook"]
    if not settings.get("enabled", False):
        raise WebhookConfigurationError("Webhook is disabled in config.json")

    token = os.getenv("FTRACK_WEBHOOK_TOKEN", "").strip()
    if len(token) < 32:
        raise WebhookConfigurationError("Set FTRACK_WEBHOOK_TOKEN to a random value of at least 32 characters in .env")

    bind = str(settings.get("bind", "127.0.0.1"))
    port = int(settings.get("port", 8787))
    path = str(settings.get("path", "/send"))
    if not path.startswith("/") or "?" in path or "#" in path:
        raise WebhookConfigurationError("webhook.path must be a simple absolute path, e.g. /send")
    _validate_bind_address(bind, bool(settings.get("allow_tailscale_only", True)))

    cooldown = max(0, int(settings.get("cooldown_seconds", 30)))
    state_lock = threading.Lock()
    state = {"last_request": 0.0}

    class Handler(BaseHTTPRequestHandler):
        server_version = "FineTrackMailer/0.1"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            logger.info("Webhook request: %s %s", self.command, self.path.split("?", 1)[0])

        def _reply(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._reply(200, {"ok": True, "service": "finetrack-mailer"})
            else:
                self._reply(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:
            if self.path != path:
                self._reply(404, {"ok": False, "error": "not_found"})
                return

            supplied = self.headers.get("Authorization", "")
            expected = "Bearer " + token
            if not hmac.compare_digest(supplied, expected):
                self._reply(401, {"ok": False, "error": "unauthorized"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._reply(400, {"ok": False, "error": "invalid_content_length"})
                return
            if length > 4096:
                self._reply(413, {"ok": False, "error": "request_too_large"})
                return
            if length:
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._reply(400, {"ok": False, "error": "invalid_json"})
                    return
                if not isinstance(payload, dict) or payload.get("action", "send") != "send":
                    self._reply(400, {"ok": False, "error": "unsupported_action"})
                    return

            with state_lock:
                now = time.monotonic()
                wait_left = cooldown - (now - state["last_request"])
                if wait_left > 0:
                    self._reply(429, {"ok": False, "error": "cooldown", "retry_after_seconds": int(wait_left) + 1})
                    return
                state["last_request"] = now

            try:
                provider = get_provider(config, root)
                report = provider.get_location()
                send_location_email(report, config, root, logger)
            except Exception as exc:
                logger.exception("Webhook-triggered send failed")
                self._reply(500, {"ok": False, "error": str(exc)[:240]})
                return
            self._reply(200, {"ok": True, "message": "Location email sent"})

    server = ThreadingHTTPServer((bind, port), Handler)
    server.daemon_threads = True
    logger.info("Webhook listening on %s:%d%s", bind, port, path)
    print(f"FineTrack webhook listening on {bind}:{port}{path}")
    print("Health endpoint: /health — trigger endpoint requires Authorization: Bearer <token>")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("Stopping webhook...")
    finally:
        server.server_close()
