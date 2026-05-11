"""
logger.py
---------
Logging configuration for the audio-video sync tool.

Sets up a named logger ("syncer") with two handlers:
  - StreamHandler  → console (stdout)
  - FileHandler    → sync_audio_video.log, overwritten on each run (mode="w")

Call setup_logging() once at application startup (CLI or GUI entry point).
All other modules obtain the logger with logging.getLogger("syncer").

Log file location
-----------------
Default: sync_audio_video.log next to this file.
Override by passing log_path= to setup_logging().

Log levels
----------
The "syncer" logger itself is set to DEBUG so all messages flow through.
Each handler has its own level:
  console : INFO  — clean, human-readable progress
  file    : DEBUG — full detail including ffmpeg commands
"""

import logging
import os
import sys

LOGGER_NAME = "syncer"
DEFAULT_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "sync_audio_video.log")

# Console format: clean, no timestamps
_CONSOLE_FMT = "%(message)s"

# File format: timestamp + level for diagnostics
_FILE_FMT = "%(asctime)s  %(levelname)-8s  %(message)s"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"


def setup_logging(
    log_path: str = DEFAULT_LOG_FILE,
    console_level: int = logging.INFO,
    file_level: int = logging.DEBUG,
) -> logging.Logger:
    """
    Configure and return the "syncer" logger.

    Parameters
    ----------
    log_path      : path to the log file (overwritten on each run)
    console_level : minimum level printed to the console (default INFO)
    file_level    : minimum level written to the file   (default DEBUG)

    Returns
    -------
    The configured logging.Logger instance.
    """
    logger = logging.getLogger(LOGGER_NAME)

    # Guard against double-configuration if called more than once.
    # NullHandlers (added by syncer.py for library safety) don't count —
    # only real handlers (StreamHandler, FileHandler, etc.) indicate the
    # logger has already been fully configured.
    real_handlers = [h for h in logger.handlers
                     if not isinstance(h, logging.NullHandler)]
    if real_handlers:
        return logger

    logger.setLevel(logging.DEBUG)  # let handlers decide what to show

    # ── Console handler ───────────────────────────────────────────────────
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(console_level)
    console_handler.setFormatter(logging.Formatter(_CONSOLE_FMT))
    logger.addHandler(console_handler)

    # ── File handler (mode="w" overwrites on every run) ───────────────────
    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setLevel(file_level)
    file_handler.setFormatter(logging.Formatter(_FILE_FMT, datefmt=_DATE_FMT))
    logger.addHandler(file_handler)

    # Prevent messages from bubbling up to the root logger
    logger.propagate = False

    logger.debug("Logging initialised — log file: %s", log_path)
    return logger


def get_logger() -> logging.Logger:
    """Return the 'syncer' logger (must call setup_logging() first)."""
    return logging.getLogger(LOGGER_NAME)
