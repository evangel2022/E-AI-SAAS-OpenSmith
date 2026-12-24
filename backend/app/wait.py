"""Database wait helper used by the container entrypoint and the worker.

Usage: ``python -m app.wait`` waits until PostgreSQL accepts connections.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

from sqlalchemy import text

from .db import engine

logger = logging.getLogger("opensmith.wait")


def wait_for_database(
    *,
    timeout: float | None = None,
    require_schema: bool = False,
    stop_event: threading.Event | None = None,
    poll_interval: float = 1.0,
) -> bool:
    """Block until the database (and optionally the schema) is usable.

    Returns ``True`` when ready, ``False`` on timeout or stop request.
    """

    started = time.monotonic()
    attempt = 0
    last_error: str | None = None
    while True:
        if stop_event is not None and stop_event.is_set():
            return False
        attempt += 1
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                if require_schema:
                    present = conn.execute(
                        text("SELECT to_regclass('public.ingestion_jobs') IS NOT NULL")
                    ).scalar()
                    if not present:
                        raise RuntimeError("database schema is not migrated yet")
            if attempt > 1:
                logger.info("database is ready (after %d attempts)", attempt)
            return True
        except Exception as exc:  # noqa: BLE001 - retry every connection error
            message = f"{type(exc).__name__}: {str(exc)[:200]}"
            if message != last_error:
                # Only log when the failure mode changes, to avoid log spam.
                logger.warning(
                    "database not ready (attempt %d): %s", attempt, message
                )
                last_error = message
            elapsed = time.monotonic() - started
            if timeout is not None and elapsed >= timeout:
                return False
            if stop_event is not None:
                if stop_event.wait(poll_interval):
                    return False
            else:
                time.sleep(poll_interval)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    ok = wait_for_database(timeout=None, require_schema=False)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
