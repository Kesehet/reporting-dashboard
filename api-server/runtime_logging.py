"""Bounded, timestamped diagnostics for the three executable entry points."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path

MAX_LOG_BYTES = 2 * 1024 * 1024
LOG_BACKUPS = 2


def configure_logging(component, directory=None):
    """Keep at most three 2 MiB files per executable; don't log raw payloads."""
    directory = Path(directory or os.environ.get("REPORTING_LOG_DIR") or "logs")
    root = logging.getLogger()
    # Test and application imports must not install global logging handlers.
    for handler in root.handlers:
        if getattr(handler, "_reporting_component", None) == component:
            return handler
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / (component + ".log"),
                                      maxBytes=MAX_LOG_BYTES, backupCount=LOG_BACKUPS,
                                      encoding="utf-8")
    except OSError:
        # Logging directory permissions must not stop an otherwise healthy job.
        handler = logging.StreamHandler()
        handler.setLevel(logging.WARNING)
        print("Runtime log directory unavailable; warnings will go to stderr.", file=__import__("sys").stderr)
    handler._reporting_component = component
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for name in ("urllib3", "requests", "waitress", "werkzeug"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return handler
