"""Opt-in timings, excluding credentials and URL query strings."""
import logging
import os

log = logging.getLogger("rommfolio.performance")
log.setLevel(logging.WARNING)


def enable_from_environment():
    if os.environ.get("ROMMFOLIO_DEBUG_ARTWORK") == "1":
        log.setLevel(logging.DEBUG)
        if not log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            log.addHandler(handler)
        log.propagate = False
