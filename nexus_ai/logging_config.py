"""Structured logging configuration for Nexus AI."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from nexus_ai.config import LOGS_DIR


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configure root Nexus AI logger with console and optional rotating file output."""
    logger = logging.getLogger("nexus_ai")
    if logger.handlers:
        return logger

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_file: Path = LOGS_DIR / "nexus_ai.log"
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass

    logger.propagate = False
    return logger


logger = setup_logging()
