from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from .config import resolve_project_path


def setup_logging(config: dict[str, Any], root: Path) -> logging.Logger:
    settings = config.get("logging", {})
    level_name = str(settings.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    log_path = resolve_project_path(root, str(settings.get("file", "logs/finetrack.log")))
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    logger = logging.getLogger("finetrack-mailer")
    logger.handlers.clear()
    logger.setLevel(level)
    logger.propagate = False

    handler = RotatingFileHandler(log_path, maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger
