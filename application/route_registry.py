"""Pick up facilities added while the platform is running.

The launcher writes this file; it is operator-controlled and every entry passes
the same loopback validation as the start-up configuration. Discovery results
can never add a route.
"""
import json
import logging
import os
import threading

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_seen = None


def refresh(main):
    global _seen
    path = os.getenv("PARKFLOW_ROUTE_REGISTRY")
    if not path:
        return False
    try:
        stamp = (path, os.stat(path).st_mtime_ns)
    except OSError:
        return False
    with _lock:
        if stamp == _seen:
            return False
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            routes = main.validate_routes(data["routes"])
            gates = main.validate_gates(data["gates"], routes)
        except (OSError, ValueError, KeyError, RuntimeError):
            logger.error("Ignoring an invalid facility route registry")
            return False
        # Replace the objects rather than mutating them: readers may be iterating.
        main.PMS_ROUTES, main.GATE_ROUTES = routes, gates
        _seen = stamp
        return True
