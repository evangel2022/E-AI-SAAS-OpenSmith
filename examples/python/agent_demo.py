#!/usr/bin/env python3
"""OpenSmith Python SDK demo — a simulated support-agent workflow.

What this demonstrates
----------------------
* A realistic two-turn support conversation sharing one ``thread_id``.
* Nested runs: ``agent`` -> ``retriever`` / ``tool`` / ``llm`` runs, auto parent linking.
* Inputs / outputs / metadata / tags / events / token usage / model + provider.
* One handled tool error: the failing tool run is marked ``failed`` with a captured
  exception (type/message/stack), while the parent agent recovers and succeeds.
* Feedback submitted for a run (with idempotency + bounded wait for worker persistence).

IMPORTANT — simulated model, no external AI call
------------------------------------------------
The "LLM" in this demo is a deterministic local mock (``MockLLM``). It performs
**no network call of any kind** and no vendor API key is needed. Every simulated
run is marked with ``metadata.simulated = true``, model ``mock-llm-v1`` and
provider ``mock``. Token counts are simulated values, not measured usage.
OpenSmith itself only receives the run data you report here.

Swapping in a real model
------------------------
Replace ``MockLLM.complete`` with a call to your model provider (or to the
DeepSeek Harness engine used by OpenSmith) and:
  1. pass the real model name/provider via ``set_model(...)``,
  2. pass the provider's *reported* token usage via ``set_token_usage(...)``,
  3. remove the ``simulated`` metadata / ``mock`` model labels,
  4. keep the rest of the tracing structure unchanged.
No vendor SDK is a dependency of this example.

Run
---
    pip install -e sdks/python        # from the repository root (not published to PyPI in v0.1.0)
    set OPENSMITH_BASE_URL=http://127.0.0.1:18080
    set OPENSMITH_API_KEY=osm_live_...   # project-scoped ingest key
    python examples/python/agent_demo.py

Simulated latency
-----------------
To make run durations and the Dashboard latency histogram meaningful, each
simulated step sleeps briefly (retriever ~30 ms, tool ~40 ms, mock LLM
~100-180 ms by default). These are **explicitly simulated delays**, not network
or model time; they are recorded as ``metadata.simulated_latency_ms`` and
``metadata.simulated = true``. Set ``OPENSMITH_DEMO_DELAY_MS`` (milliseconds,
default 80, 0 disables the sleeps) to speed up or slow down the demo.

Environment:
    OPENSMITH_BASE_URL   web origin (or an .../api/v1 URL)
    OPENSMITH_API_KEY    project-scoped API key (osm_live_...)
    OPENSMITH_THREAD_ID  optional fixed thread id (default: generated per run)
    OPENSMITH_DEMO_DELAY_MS  base simulated delay in ms (default 80; 0 = no sleeps)
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Allow running from a repo checkout without installing the package first.
try:
    import opensmith
except ImportError:  # pragma: no cover - convenience for repo checkouts
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdks" / "python"))
    import opensmith

from opensmith import OpenSmith, OpenSmithAPIError

MODEL = "mock-llm-v1"
PROVIDER = "mock"
SIMULATED_METADATA = {
    "simulated": True,
    "note": "Deterministic local mock; no external model call occurred. Token usage is simulated.",
}


def _demo_delay_ms() -> int:
    raw = os.environ.get("OPENSMITH_DEMO_DELAY_MS", "80")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 80
    return max(0, min(value, 2000))


#: Base simulated delay in ms (default 80). Used ONLY to make demo durations realistic;
#: it is a local sleep, not network or model latency.
DEMO_DELAY_MS = _demo_delay_ms()


def simulated_sleep(factor: float, extra_ms: int = 0) -> int:
    """Sleep for a clearly-simulated delay; returns the number of ms slept."""
    ms = int(round(DEMO_DELAY_MS * factor)) + max(0, extra_ms)
    if ms > 0:
        time.sleep(ms / 1000.0)
    return ms


def _latency_metadata(ms: int) -> dict[str, Any]:
    return {
        "simulated": True,
        "simulated_latency_ms": ms,
        "latency_note": "Explicit simulated sleep for demo realism; no external call or network latency.",
    }

ORDER = {
    "order_id": "A-1001",
    "status": "shipped",
    "carrier": "Demo Express",
    "eta": "2 business days",
    "item": "Blue widget",
    "price_usd": 24.0,
}

RETURN_POLICY = (
    "Unopened items can be returned within 30 days of delivery. "
    "Opened items are eligible for exchange within 14 days."
)


class ToolExecutionError(RuntimeError):
    """A handled tool failure (used to demonstrate error capture)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "E_TOOL_UNAVAILABLE"


@dataclass
class LlmResult:
    text: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0


class MockLLM:
    """Deterministic offline stand-in for a chat model. Makes NO network calls."""

    def complete(self, prompt: str, *, draft: str) -> LlmResult:
        # Pretend to "generate" a grounded answer from the retrieved data.
        text = draft.strip()
        return LlmResult(
            text=text,
            input_tokens=96 + len(prompt) // 4,
            output_tokens=24 + len(text) // 4,
            cached_tokens=32,
        )


def lookup_order(order_id: str) -> dict[str, Any]:
    """Simulated order-system lookup (local dict, no network)."""
    if order_id != ORDER["order_id"]:
        raise ToolExecutionError(f"order {order_id} was not found in the mock order store")
    return dict(ORDER)


def lookup_ticket_history(customer_id: str) -> dict[str, Any]:
    """Simulated ticketing-system lookup that always fails (to show handled errors)."""
    raise ToolExecutionError(
        f"ticket history service unavailable for customer {customer_id} (simulated outage)"
    )


def search_policy(query: str) -> list[dict[str, str]]:
    """Simulated retriever over a tiny in-memory knowledge base (no network)."""
    words = set(query.lower().split())
    if words & {"return", "refund", "exchange", "policy"}:
        return [{"id": "policy-returns", "title": "Return policy", "text": RETURN_POLICY}]
    return []


def mock_llm_call(trace: Any, prompt: str, draft: str) -> LlmResult:
    """Run a clearly-marked *simulated* LLM call as an ``llm`` run."""
    with trace.run(
        "llm.draft_reply",
        run_type="llm",
        model=MODEL,
        provider=PROVIDER,
        metadata=SIMULATED_METADATA,
        inputs={"prompt": prompt, "temperature": 0.0},
        tags=["simulated", "llm"],
    ) as llm_run:
        llm_run.add_event("llm.request", {"model": MODEL, "provider": PROVIDER, "simulated": True})
        # Clearly-simulated "generation" latency (~100-180 ms at the default base delay).
        latency_ms = simulated_sleep(1.5, extra_ms=(len(prompt) % 4) * 8)
        result = MockLLM().complete(prompt, draft=draft)
        llm_run.add_event(
            "llm.response",
            {
                "finish_reason": "stop",
                "simulated": True,
                "output_chars": len(result.text),
                "simulated_latency_ms": latency_ms,
            },
        )
        llm_run.set_outputs({"text": result.text})
        # Simulated token usage (not measured by any provider).
        llm_run.set_token_usage(
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            total_tokens=result.input_tokens + result.output_tokens,
            cached_tokens=result.cached_tokens,
        )
        llm_run.set_metadata(_latency_metadata(latency_ms))
        return result


def submit_feedback(
    client: OpenSmith,
    run_id: str,
    *,
    key: str = "quality",
    score: float | None = 1,
    comment: str | None = None,
) -> dict[str, Any] | None:
    """Submit feedback, tolerating the Worker's eventual persistence of the run.

    ``client.feedback()`` already flushes pending events and retries 404
    ``run_not_found`` a few times. This helper adds a bounded outer wait so a
    busy worker still gets its chance. The same idempotency key is reused, so
    retries can never create duplicate feedback rows.
    """
    idempotency_key = str(uuid.uuid4())
    deadline = time.monotonic() + 20.0
    delay = 0.25
    while True:
        try:
            return client.feedback(
                run_id,
                key,
                score,
                comment,
                created_by_label="examples/python/agent_demo.py",
                metadata={"simulated": True, "demo": "support-agent"},
                idempotency_key=idempotency_key,
            )
        except OpenSmithAPIError as exc:
            if exc.status_code == 404 and exc.code == "run_not_found" and time.monotonic() < deadline:
                time.sleep(delay)
                delay = min(delay * 1.5, 2.0)
                continue
            raise


def run_turn_one(client: OpenSmith, thread_id: str) -> dict[str, Any]:
    """Turn 1: order status + return question. Includes a handled tool failure."""
    question = "Where is my order A-1001, and can I return the blue widget?"
    summary: dict[str, Any] = {"turn": 1, "question": question}
    with client.trace("support-turn-1", thread_id=thread_id) as trace:
        summary["trace_id"] = trace.trace_id
        with trace.run(
            "support-agent",
            run_type="agent",
            inputs={"question": question, "customer_id": "cust-42"},
            metadata={"simulated": True, "demo": "support-agent", "turn": 1},
            tags=["demo", "support", "simulated"],
        ) as agent:
            summary["run_id"] = agent.id
            agent.add_event("agent.started", {"turn": 1})

            # 1) Retrieve the return policy (retriever).
            with trace.run(
                "retrieve.return_policy",
                run_type="retriever",
                inputs={"query": "return policy", "top_k": 3},
                metadata={"simulated": True, "source": "in-memory mock knowledge base"},
                tags=["simulated", "retriever"],
            ) as retriever:
                latency_ms = simulated_sleep(0.375)  # ~30 ms at the default base delay
                docs = search_policy("return policy")
                retriever.set_outputs({"documents": docs, "count": len(docs)})
                retriever.add_event(
                    "retriever.hits",
                    {"count": len(docs), "doc_ids": [d["id"] for d in docs], "simulated_latency_ms": latency_ms},
                )
                retriever.set_metadata(_latency_metadata(latency_ms))

            # 2) Look up the order (tool) — succeeds.
            with trace.run(
                "lookup_order",
                run_type="tool",
                inputs={"order_id": "A-1001"},
                metadata={"simulated": True, "system": "mock-order-store"},
                tags=["simulated", "tool"],
            ) as order_tool:
                latency_ms = simulated_sleep(0.5)  # ~40 ms at the default base delay
                order = lookup_order("A-1001")
                order_tool.set_outputs(order)
                order_tool.set_metadata(_latency_metadata(latency_ms))

            # 3) Try the ticket-history tool; it fails with a simulated outage.
            #    The exception is captured on the tool run (status=failed, error with
            #    type/message/stack) and then handled by the agent, which keeps going.
            handled_error: dict[str, Any] = {}
            try:
                with trace.run(
                    "lookup_ticket_history",
                    run_type="tool",
                    inputs={"customer_id": "cust-42"},
                    metadata={"simulated": True, "system": "mock-ticketing"},
                    tags=["simulated", "tool", "fault-injection"],
                ) as history_tool:
                    history_tool.set_metadata(_latency_metadata(simulated_sleep(0.5)))  # ~40 ms, then fail
                    lookup_ticket_history("cust-42")
            except ToolExecutionError as exc:
                handled_error = {"type": type(exc).__name__, "message": str(exc), "code": exc.code}
                agent.add_event("tool.fallback", {"tool": "lookup_ticket_history", **handled_error})
                agent.add_metadata("degraded", True)

            # 4) Simulated LLM call producing the answer.
            prompt = (
                f"Customer question: {question}\n"
                f"Order: {order}\nPolicy: {RETURN_POLICY}\n"
                "Answer concisely and cite the order + policy."
            )
            draft = (
                "Your order A-1001 (Blue widget) has shipped and should arrive in about 2 business days. "
                "Unopened items can be returned within 30 days of delivery; opened items can be exchanged within 14 days."
            )
            llm = mock_llm_call(trace, prompt, draft)

            answer = llm.text
            agent.set_outputs(
                {
                    "answer": answer,
                    "order": {"order_id": order["order_id"], "status": order["status"], "eta": order["eta"]},
                    "policy_doc_ids": ["policy-returns"],
                    "degraded": True,
                    "simulated": True,
                }
            )
            agent.add_metadata("model", MODEL)
            agent.add_metadata("provider", PROVIDER)
            agent.add_event(
                "agent.completed",
                {"answered": True, "degraded": True, "simulated": True},
            )
            summary["answer"] = answer
            summary["handled_error"] = handled_error

    return summary


def run_turn_two(client: OpenSmith, thread_id: str) -> dict[str, Any]:
    """Turn 2 on the same thread: follow-up about the return window."""
    question = "Great — how long do I have to return it?"
    summary: dict[str, Any] = {"turn": 2, "question": question}
    with client.trace("support-turn-2", thread_id=thread_id) as trace:
        summary["trace_id"] = trace.trace_id
        with trace.run(
            "support-agent",
            run_type="agent",
            inputs={"question": question, "customer_id": "cust-42"},
            metadata={"simulated": True, "demo": "support-agent", "turn": 2},
            tags=["demo", "support", "simulated"],
        ) as agent:
            summary["run_id"] = agent.id
            agent.add_event("agent.started", {"turn": 2})
            with trace.run(
                "retrieve.return_policy",
                run_type="retriever",
                inputs={"query": "how long do I have to return it"},
                metadata={"simulated": True, "source": "in-memory mock knowledge base"},
                tags=["simulated", "retriever"],
            ) as retriever:
                latency_ms = simulated_sleep(0.375)  # ~30 ms at the default base delay
                docs = search_policy("return policy")
                retriever.set_outputs({"documents": docs, "count": len(docs)})
                retriever.set_metadata(_latency_metadata(latency_ms))

            prompt = f"Customer question: {question}\nPolicy: {RETURN_POLICY}\nAnswer concisely."
            draft = "You have 30 days from delivery to return unopened items; opened items can be exchanged within 14 days."
            llm = mock_llm_call(trace, prompt, draft)
            agent.set_outputs(
                {
                    "answer": llm.text,
                    "policy_doc_ids": ["policy-returns"],
                    "simulated": True,
                }
            )
            agent.add_metadata("model", MODEL)
            agent.add_metadata("provider", PROVIDER)
            agent.add_event("agent.completed", {"answered": True, "simulated": True})
            summary["answer"] = llm.text
    return summary


def main() -> int:
    base_url = os.environ.get("OPENSMITH_BASE_URL")
    api_key = os.environ.get("OPENSMITH_API_KEY")
    if not base_url or not api_key:
        print(
            "Missing OPENSMITH_BASE_URL and/or OPENSMITH_API_KEY.\n"
            "Example:\n"
            "  $env:OPENSMITH_BASE_URL='http://127.0.0.1:18080'; $env:OPENSMITH_API_KEY='osm_live_...'\n"
            "  python examples/python/agent_demo.py",
            file=sys.stderr,
        )
        return 2

    thread_id = os.environ.get("OPENSMITH_THREAD_ID") or f"demo-support-thread-{uuid.uuid4().hex[:12]}"
    print("OpenSmith Python SDK — simulated support-agent demo")
    print(f"  base_url : {base_url}")
    print(f"  thread_id: {thread_id}")
    print(f"  model    : {MODEL} (provider={PROVIDER}) — SIMULATED; no external model call occurred")
    print(f"  latency  : simulated local sleeps, base {DEMO_DELAY_MS} ms (OPENSMITH_DEMO_DELAY_MS; 0 disables)")
    print()

    client = OpenSmith(base_url=base_url, api_key=api_key, flush_interval=1.0)
    try:
        turn1 = run_turn_one(client, thread_id)
        client.flush()
        fb1 = submit_feedback(client, turn1["run_id"], key="quality", score=1, comment="Simulated demo: helpful, grounded answer.")
        turn2 = run_turn_two(client, thread_id)
        client.flush()
        fb2 = submit_feedback(client, turn2["run_id"], key="quality", score=1, comment="Simulated demo: follow-up answered clearly.")
        client.shutdown()

        print("Turn 1 —", turn1["question"])
        print("  answer :", turn1["answer"])
        print(f"  trace  : {turn1['trace_id']}")
        print(f"  run    : {turn1['run_id']}")
        print(f"  handled tool error: {turn1['handled_error']}")
        print("  feedback:", (fb1 or {}).get("feedback", {}).get("id"), "deduplicated=", (fb1 or {}).get("deduplicated"))
        print()
        print("Turn 2 —", turn2["question"])
        print("  answer :", turn2["answer"])
        print(f"  trace  : {turn2['trace_id']}")
        print(f"  run    : {turn2['run_id']}")
        print("  feedback:", (fb2 or {}).get("feedback", {}).get("id"), "deduplicated=", (fb2 or {}).get("deduplicated"))
        print()
        print("SDK metrics:", client.metrics)
        print("Thread id (both turns):", thread_id)
        print()
        print("NOTE: The LLM and all tools in this demo are simulated locally; no external model call occurred.")
        print("      Run durations include explicitly simulated sleeps (metadata.simulated_latency_ms),")
        print("      not network or model time. Trace/run data was reported to OpenSmith over HTTP")
        print("      with data_format_version='1'.")
        return 0
    except Exception as exc:  # surface a concise error without leaking the API key
        print(f"Demo failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            client.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
