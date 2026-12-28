"""Bounded local diagnostics for Workspace Voice."""

import logging
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from settings import APP_DATA


LOG_PATH = APP_DATA / "workspace-voice.log"
LOG = logging.getLogger("workspace_voice")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def configure_logging(path=LOG_PATH):
    if any(isinstance(handler, RotatingFileHandler) for handler in LOG.handlers):
        return True
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=256_000, backupCount=2, encoding="utf-8")
    except OSError:
        return False
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    return True


def failure_details(error):
    """Log only exception types and numeric protocol statuses."""
    if isinstance(error, BaseExceptionGroup):
        return ", ".join(failure_details(child) for child in error.exceptions)
    details = [type(error).__name__]
    for label, obj, attribute in (
        ("http", getattr(error, "response", None), "status_code"),
        ("close", getattr(error, "rcvd", None), "code"),
    ):
        value = getattr(obj, attribute, None)
        if isinstance(value, int):
            details.append(f"{label}={value}")
    return " ".join(details)


def redact(text, secrets):
    """Return text with every non-empty secret replaced."""
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def log_exception(context, error):
    """Log types and code locations, never exception messages."""
    LOG.warning("%s failed: %s", context, failure_details(error))
    for frame in traceback.extract_tb(error.__traceback__):
        LOG.warning("  %s:%s in %s", Path(frame.filename).name, frame.lineno, frame.name)
    if isinstance(error, BaseExceptionGroup):
        for child in error.exceptions:
            log_exception(context + " (child)", child)


def install_hooks():
    """Record errors nothing else caught."""
    def main_hook(kind, error, trace):
        if not issubclass(kind, KeyboardInterrupt):
            log_exception("Unhandled error", error)
        sys.__excepthook__(kind, error, trace)

    def thread_hook(args):
        if args.exc_value is not None:
            log_exception("Unhandled thread error", args.exc_value)

    sys.excepthook = main_hook
    threading.excepthook = thread_hook
