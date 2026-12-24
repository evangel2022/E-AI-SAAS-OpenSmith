"""OpenSmith Python SDK — trace LLM/agent runs to an OpenSmith backend.

Quick start::

    import opensmith

    client = opensmith.OpenSmith(base_url="http://localhost:18080", api_key="osm_live_...")
    with client.trace("support-turn", thread_id="thread-1") as trace:
        with trace.run("support-agent", run_type="agent", inputs={"question": "..."}) as run:
            run.set_outputs({"answer": "..."})
    client.shutdown()
"""

from ._version import DATA_FORMAT_VERSION, __version__
from .client import (
    ALL_STATUSES,
    RETRYABLE_EVENT_CODES,
    RUN_TYPES,
    TERMINAL_STATUSES,
    OpenSmith,
    Run,
    Trace,
    feedback,
    get_client,
    run,
    trace,
    use_client,
)
from .errors import (
    OpenSmithAPIError,
    OpenSmithBufferFullError,
    OpenSmithConfigError,
    OpenSmithError,
    OpenSmithNetworkError,
    OpenSmithRetryExhaustedError,
    OpenSmithSerializationError,
    OpenSmithTimeoutError,
)

__all__ = [
    "__version__",
    "DATA_FORMAT_VERSION",
    "OpenSmith",
    "Run",
    "Trace",
    "OpenSmithError",
    "OpenSmithConfigError",
    "OpenSmithAPIError",
    "OpenSmithNetworkError",
    "OpenSmithTimeoutError",
    "OpenSmithRetryExhaustedError",
    "OpenSmithBufferFullError",
    "OpenSmithSerializationError",
    "use_client",
    "get_client",
    "trace",
    "run",
    "feedback",
    "RUN_TYPES",
    "TERMINAL_STATUSES",
    "ALL_STATUSES",
    "RETRYABLE_EVENT_CODES",
]
