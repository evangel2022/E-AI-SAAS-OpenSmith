#!/usr/bin/env python3
"""OpenSmith v0.1.1 — real local-model (Ollama) end-to-end example + verification.

This script exercises the **real** path:

    Python OpenSmith SDK  ->  OpenSmith API (0.1.1)  ->  reliable Worker
        ->  PostgreSQL  ->  read API  ->  Dashboard aggregates
    with real inference executed by local Ollama (qwen2.5:7b, llama3.1:8b).

It creates/reuses the dedicated project ``v0.1.1 Local Model E2E`` (via the
admin session API; existing acceptance/SDK projects are never touched), creates a
fresh project-scoped ingest key, instruments real calls with the OpenSmith SDK,
and verifies the result through the read API **and** direct PostgreSQL queries.

Scenarios (each is its own trace; root agent run -> llm child run):

REAL INFERENCE (evidence_class = "real-ollama", actual local Ollama calls):
  1. local.real.qwen.nonstream    qwen2.5:7b  non-streaming chat
  2. local.real.qwen.stream       qwen2.5:7b  streaming (ordered chunks + real usage)
  3. local.real.qwen.multiturn    qwen2.5:7b  system + user + assistant + user
  4. local.real.llama.nonstream   llama3.1:8b non-streaming chat

FAULT INJECTION (evidence_class != "real-ollama"; no real inference):
  5. local.fault.unreachable            real Ollama provider -> unreachable localhost URL
  6. local.fault.stub.invalid_json      controlled local stub -> non-JSON HTTP 200
  7. local.fault.stub.interrupted_stream stub -> SSE cut before finish/[DONE]
  8. local.fault.stub.slow_timeout      stub -> slower than client timeout
  9. local.fault.stub.http_500          stub -> HTTP 500
 10. local.fault.stub.malformed_usage   stub -> invalid usage types
 11. local.fault.stub.no_usage           stub -> complete stream without usage
                                          (provider must label tokens "estimated")

The stub (examples/local_model/fault_stub.py) is NOT a model and is clearly
labelled ``provider="fault-injection-stub"`` and ``real_model_inference=false``.

Honesty rules verified here
---------------------------
* Real Ollama calls record real model names and real provider token counts
  (``metadata.token_usage_source == "provider_reported"`` when Ollama returns
  usage; the code labels heuristic fallbacks ``estimated``).
* Local inference cost is labelled ``LOCAL_INFERENCE``: backend cost_estimate is
  ``status=unpriced``, ``cost_type=LOCAL_INFERENCE``, ``estimated_cost=null``
  (never $0), ``price_source="Local Ollama inference — no cloud provider bill"``.
* Local runs never contribute to the Dashboard cost sum / priced_run_count.
* Fault-injection runs are clearly flagged and never claim real inference.

Run (stack must be v0.1.1; admin creds from artifacts/qa/admin-creds.json or
OPENSMITH_ADMIN_EMAIL/OPENSMITH_ADMIN_PASSWORD):

    backend/.venv/Scripts/python.exe examples/local_model/e2e_local_model.py

Optional env:
    OPENSMITH_WEB_URL          default http://127.0.0.1:18080
    OLLAMA_BASE_URL            default http://127.0.0.1:11434
    LOCAL_MODEL_PRIMARY        default qwen2.5:7b
    LOCAL_MODEL_SECONDARY      default llama3.1:8b
    LOCAL_MODEL_E2E_PROJECT    default "v0.1.1 Local Model E2E"
    LOCAL_MODEL_E2E_ARTIFACTS  default artifacts/v0.1.1/local_model
    LOCAL_MODEL_E2E_TIMEOUT    per-call real-inference timeout seconds (default 180)
    LOCAL_MODEL_E2E_DB_URL     optional psycopg URL; otherwise built from .env
    LOCAL_MODEL_E2E_NO_DB=1    skip direct PostgreSQL verification (not recommended)

The script never prints or stores the API key, admin password, session cookie or
DB password.  Artifacts contain IDs, sizes, outputs and cost/token metadata only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "examples" / "local_model", ROOT / "sdks" / "python"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from fault_stub import (  # noqa: E402
    STUB_MODEL,
    STUB_PROVIDER,
    STUB_STATUS_TEXT,
    FaultStubServer,
)
from local_provider import (  # noqa: E402
    LocalOllamaProvider,
    LocalProviderError,
    LocalProviderHTTPError,
    LocalProviderProtocolError,
    LocalProviderStreamInterruptedError,
    LocalProviderTimeoutError,
    LocalProviderUnavailableError,
)
from opensmith import OpenSmith  # noqa: E402

TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
PROJECT_NAME = "v0.1.1 Local Model E2E"
THREAD_PREFIX = "local-model-e2e"


# ---------------------------------------------------------------------------
# Small utilities
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_dotenv() -> dict[str, str]:
    out: dict[str, str] = {}
    path = ROOT / ".env"
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _load_admin_creds() -> tuple[str, str]:
    email = os.environ.get("OPENSMITH_ADMIN_EMAIL")
    password = os.environ.get("OPENSMITH_ADMIN_PASSWORD")
    if email and password:
        return email, password
    path = ROOT / "artifacts" / "qa" / "admin-creds.json"
    if not path.exists():
        raise SystemExit(
            "admin credentials not found: set OPENSMITH_ADMIN_EMAIL / OPENSMITH_ADMIN_PASSWORD "
            f"or provide {path}"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    return str(data["email"]), str(data["password"])


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _print(*args: Any) -> None:
    print(*args, flush=True)


class Checks:
    """Tiny assertion recorder so one failed check does not hide later evidence."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def check(self, name: str, condition: bool, detail: str = "") -> bool:
        row = {"name": name, "ok": bool(condition), "detail": detail}
        self.rows.append(row)
        if not condition:
            _print(f"  [FAIL] {name}: {detail}")
        return bool(condition)

    def eq(self, name: str, actual: Any, expected: Any) -> bool:
        ok = actual == expected
        return self.check(name, ok, "" if ok else f"actual={actual!r} expected={expected!r}")

    def note(self, name: str, detail: str = "") -> None:
        """Record an informational observation that never fails the run."""

        self.rows.append({"name": name, "ok": True, "detail": detail, "informational": True})

    @property
    def failed(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if not r["ok"]]


# ---------------------------------------------------------------------------
# Admin session + API helpers
# ---------------------------------------------------------------------------


class AdminSession:
    def __init__(self, web_url: str) -> None:
        self.web_url = web_url.rstrip("/")
        self.client = httpx.Client(base_url=self.web_url, timeout=30.0, follow_redirects=True)
        self.csrf = ""

    def login(self, email: str, password: str) -> dict[str, Any]:
        resp = self.client.post("/api/v1/auth/login", json={"email": email, "password": password})
        if resp.status_code != 200:
            raise RuntimeError(f"admin login failed: HTTP {resp.status_code}")
        csrf = self.client.cookies.get("opensmith_csrf")
        if not csrf:
            raise RuntimeError("admin login did not set the opensmith_csrf cookie")
        self.csrf = csrf
        self.client.headers["X-CSRF-Token"] = csrf
        return resp.json()

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.client.get(path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.client.post(path, **kwargs)

    def close(self) -> None:
        self.client.close()


def ensure_project(admin: AdminSession, name: str, *, create_if_missing: bool = True) -> tuple[dict[str, Any], bool]:
    resp = admin.get("/api/v1/projects")
    if resp.status_code != 200:
        raise RuntimeError(f"list projects failed: HTTP {resp.status_code}")
    for item in resp.json()["items"]:
        if item["name"] == name and item["status"] == "active":
            return item, False
    if not create_if_missing:
        raise RuntimeError(f"project {name!r} not found")
    resp = admin.post(
        "/api/v1/projects",
        json={
            "name": name,
            "description": "Dedicated v0.1.1 local-model (Ollama) real-inference E2E project; created by examples/local_model/e2e_local_model.py.",
        },
    )
    if resp.status_code != 201:
        raise RuntimeError(f"create project failed: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()["project"], True


def create_api_key(admin: AdminSession, project_id: str, name: str) -> tuple[str, dict[str, Any]]:
    resp = admin.post(f"/api/v1/projects/{project_id}/api-keys", json={"name": name})
    if resp.status_code != 201:
        raise RuntimeError(f"create API key failed: HTTP {resp.status_code}: {resp.text[:300]}")
    body = resp.json()
    meta = body["api_key"]
    # Return the full key to the caller only; never log or persist it.
    return body["key"], {
        "id": meta["id"],
        "name": meta["name"],
        "prefix": meta["prefix"],
        "last4": meta["last4"],
        "scopes": meta["scopes"],
        "status": meta["status"],
    }


def wait_for_trace(admin: AdminSession, project_id: str, trace_id: str, *, expected_runs: int, timeout: float = 60.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    last_status: Any = None
    while time.monotonic() < deadline:
        resp = admin.get(f"/api/v1/traces/{trace_id}", params={"project_id": project_id})
        if resp.status_code == 200:
            last = resp.json()
            last_status = resp.status_code
            runs = last.get("runs") or []
            trace = last.get("trace") or {}
            if (
                len(runs) >= expected_runs
                and all(r.get("status") in TERMINAL for r in runs)
                and trace.get("status") in TERMINAL
            ):
                return last
        time.sleep(0.25)
    raise RuntimeError(
        f"timed out waiting for trace {trace_id} to persist/terminate "
        f"(last HTTP {last_status}, runs={len((last or {}).get('runs') or [])})"
    )


def dashboard_snapshot(admin: AdminSession, project_id: str) -> dict[str, Any]:
    resp = admin.get("/api/v1/dashboard", params={"project_id": project_id, "range": "all"})
    if resp.status_code != 200:
        raise RuntimeError(f"dashboard failed: HTTP {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def metric_snapshot(dash: dict[str, Any]) -> dict[str, Any]:
    m = dash["metrics"]
    return {
        "trace_count": m["trace_count"],
        "run_count": m["run_count"],
        "terminal_run_count": m["terminal_run_count"],
        "total_tokens": m["total_tokens"],
        "input_tokens": m["input_tokens"],
        "output_tokens": m["output_tokens"],
        "cached_tokens": m["cached_tokens"],
        "estimated_cost_usd": float(m["estimated_cost_usd"]),
        "priced_run_count": m["priced_run_count"],
        "unpriced_run_count": m["unpriced_run_count"],
    }


def model_snapshot(dash: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        row["model"]: {
            "provider": row["provider"],
            "run_count": row["run_count"],
            "total_tokens": row["total_tokens"],
            "estimated_cost_usd": float(row["estimated_cost_usd"]),
            "unpriced_run_count": row["unpriced_run_count"],
        }
        for row in dash["models"]
    }


# ---------------------------------------------------------------------------
# Real-inference scenarios
# ---------------------------------------------------------------------------

REAL_PROMPTS = {
    "qwen_nonstream": {
        "system": "You are a concise, accurate assistant. Answer in at most two short sentences.",
        "messages": [
            {
                "role": "user",
                "content": "In one or two short sentences, explain what OpenSmith records when an LLM call runs.",
            }
        ],
        "temperature": 0.2,
        "max_tokens": 70,
    },
    "qwen_stream": {
        "system": "You are a concise assistant. Answer in at most 40 words.",
        "messages": [
            {
                "role": "user",
                "content": "Name three practical benefits of tracing LLM calls in production. Use a short comma-separated list.",
            }
        ],
        "temperature": 0.2,
        "max_tokens": 70,
    },
    "qwen_multiturn": {
        "system": "You are a careful arithmetic assistant. Reply with a single integer and nothing else.",
        "messages": [
            {"role": "user", "content": "What is 2 + 2?"},
            {"role": "assistant", "content": "4"},
            {"role": "user", "content": "Add 3 to the previous result. Reply with the integer only."},
        ],
        "temperature": 0.0,
        "max_tokens": 8,
    },
    "llama_nonstream": {
        "system": "You are terse and practical.",
        "messages": [
            {"role": "user", "content": "Name one benefit of running an LLM locally, in one short sentence."}
        ],
        "temperature": 0.2,
        "max_tokens": 48,
    },
}


def _real_base_meta(model: str, scenario: str) -> dict[str, Any]:
    return {
        "evidence_class": "real-ollama",
        "local_inference": True,
        "real_model_inference": True,
        "fault_injection": False,
        "simulated": False,
        "scenario": scenario,
        "provider": "ollama",
        "model": model,
        "note": "Real local Ollama inference via /v1/chat/completions; token_usage_source is set from the provider response; no cloud provider bill.",
    }


def run_real_chat(
    *,
    sdk: OpenSmith,
    admin: AdminSession,
    project_id: str,
    provider: LocalOllamaProvider,
    model: str,
    scenario: str,
    trace_name: str,
    llm_name: str,
    prompt: dict[str, Any],
    thread_id: str,
    checks: Checks,
) -> dict[str, Any]:
    """Real non-streaming chat (also used for the multi-turn scenario)."""

    system = prompt["system"]
    messages = prompt["messages"]
    temperature = prompt["temperature"]
    max_tokens = prompt["max_tokens"]
    expected_roles = (["system"] if system else []) + [m["role"] for m in messages]
    meta = _real_base_meta(model, scenario)
    state: dict[str, Any] = {
        "scenario": scenario,
        "kind": "real",
        "evidence_class": "real-ollama",
        "model": model,
        "provider": "ollama",
        "streaming": False,
        "trace_name": trace_name,
        "llm_name": llm_name,
        "thread_id": thread_id,
        "expected_roles": expected_roles,
        "expected_trace_status": "succeeded",
        "expected_llm_status": "succeeded",
    }
    with sdk.trace(trace_name, thread_id=thread_id) as trace:
        state["trace_id"] = trace.trace_id
        with trace.run(
            trace_name,
            run_type="agent",
            inputs={"scenario": scenario, "model": model, "system": system, "messages": messages},
            metadata=meta,
            tags=["local-model", "real-inference", "ollama", scenario],
        ) as agent:
            state["agent_run_id"] = agent.id
            agent.add_event("agent.started", {"scenario": scenario, "model": model})
            with trace.run(
                llm_name,
                run_type="llm",
                model=model,
                provider="ollama",
                inputs={
                    "messages": messages,
                    "system": system,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": False,
                },
                metadata=meta,
                tags=["local-model", "real-inference", "ollama", scenario, "nonstream"],
            ) as llm:
                state["llm_run_id"] = llm.id
                llm.add_event(
                    "llm.request",
                    {
                        "endpoint": "/v1/chat/completions",
                        "model": model,
                        "provider": "ollama",
                        "streaming": False,
                        "message_roles": expected_roles,
                        "message_count": len(expected_roles),
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                    },
                )
                result = provider.chat(
                    messages, system=system, temperature=temperature, max_tokens=max_tokens
                )
                llm.add_event(
                    "llm.response",
                    {
                        "finish_reason": result.finish_reason,
                        "duration_ms": result.duration_ms,
                        "token_usage_source": result.token_usage_source,
                        "output_chars": len(result.text),
                        "request_id": result.request_id,
                        "input_tokens": result.token_usage["input_tokens"],
                        "output_tokens": result.token_usage["output_tokens"],
                    },
                )
                llm.set_outputs({"text": result.text})
                llm.set_token_usage(result.token_usage)
                llm.set_metadata(
                    result.to_run_metadata(
                        {
                            "evidence_class": "real-ollama",
                            "scenario": scenario,
                            "fault_injection": False,
                            "simulated": False,
                        }
                    )
                )
                state["result"] = {
                    "output_text": result.text,
                    "token_usage": result.token_usage,
                    "token_usage_source": result.token_usage_source,
                    "duration_ms": result.duration_ms,
                    "finish_reason": result.finish_reason,
                    "model_returned": result.model,
                    "requested_model": result.requested_model,
                    "message_roles": result.message_roles,
                    "message_count": result.message_count,
                    "request_id": result.request_id,
                    "token_usage_detail": result.token_usage_detail,
                }
            agent.set_outputs(
                {
                    "answer": result.text,
                    "model": result.model,
                    "provider": "ollama",
                    "token_usage": result.token_usage,
                    "token_usage_source": result.token_usage_source,
                }
            )
            agent.add_event(
                "agent.completed",
                {
                    "answered": True,
                    "model": result.model,
                    "token_usage_source": result.token_usage_source,
                    "output_chars": len(result.text),
                },
            )
    sdk.flush()
    body = wait_for_trace(admin, project_id, state["trace_id"], expected_runs=2)
    state["read_ok"] = validate_real_trace(body, state, checks)
    return {"state": state, "read": body}


def run_real_stream(
    *,
    sdk: OpenSmith,
    admin: AdminSession,
    project_id: str,
    provider: LocalOllamaProvider,
    model: str,
    scenario: str,
    trace_name: str,
    llm_name: str,
    prompt: dict[str, Any],
    thread_id: str,
    checks: Checks,
) -> dict[str, Any]:
    """Real streaming chat: collect deltas in order, compare joined text, record real usage."""

    system = prompt["system"]
    messages = prompt["messages"]
    temperature = prompt["temperature"]
    max_tokens = prompt["max_tokens"]
    expected_roles = (["system"] if system else []) + [m["role"] for m in messages]
    meta = _real_base_meta(model, scenario)
    state: dict[str, Any] = {
        "scenario": scenario,
        "kind": "real",
        "evidence_class": "real-ollama",
        "model": model,
        "provider": "ollama",
        "streaming": True,
        "trace_name": trace_name,
        "llm_name": llm_name,
        "thread_id": thread_id,
        "expected_roles": expected_roles,
        "expected_trace_status": "succeeded",
        "expected_llm_status": "succeeded",
    }
    deltas: list[str] = []
    chunk_events: list[dict[str, Any]] = []
    with sdk.trace(trace_name, thread_id=thread_id) as trace:
        state["trace_id"] = trace.trace_id
        with trace.run(
            trace_name,
            run_type="agent",
            inputs={"scenario": scenario, "model": model, "system": system, "messages": messages},
            metadata=meta,
            tags=["local-model", "real-inference", "ollama", scenario],
        ) as agent:
            state["agent_run_id"] = agent.id
            agent.add_event("agent.started", {"scenario": scenario, "model": model, "streaming": True})
            with trace.run(
                llm_name,
                run_type="llm",
                model=model,
                provider="ollama",
                inputs={
                    "messages": messages,
                    "system": system,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                },
                metadata=meta,
                tags=["local-model", "real-inference", "ollama", scenario, "streaming"],
            ) as llm:
                state["llm_run_id"] = llm.id
                llm.add_event(
                    "llm.request",
                    {
                        "endpoint": "/v1/chat/completions",
                        "model": model,
                        "provider": "ollama",
                        "streaming": True,
                        "stream_options": {"include_usage": True},
                        "message_roles": expected_roles,
                        "message_count": len(expected_roles),
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                    },
                )
                stream = provider.stream_chat(
                    messages, system=system, temperature=temperature, max_tokens=max_tokens
                )
                for chunk in stream:
                    deltas.append(chunk.text)
                    attrs = {
                        "index": chunk.index,
                        "delta": chunk.text,
                        "chars": len(chunk.text),
                        "cumulative_chars": chunk.cumulative_chars,
                        "elapsed_ms": chunk.elapsed_ms,
                        "time_to_first_chunk_ms": chunk.time_to_first_chunk_ms,
                    }
                    chunk_events.append(attrs)
                    llm.add_event("llm.chunk", attrs)
                result = stream.result
                if result is None:  # defensive: a completed stream must expose a result
                    raise RuntimeError("stream completed without a result")
                joined = "".join(deltas)
                joined_equals_final = joined == result.text
                llm.add_event(
                    "llm.response",
                    {
                        "finish_reason": result.finish_reason,
                        "duration_ms": result.duration_ms,
                        "time_to_first_chunk_ms": result.time_to_first_chunk_ms,
                        "token_usage_source": result.token_usage_source,
                        "output_chars": len(result.text),
                        "chunk_count": len(deltas),
                        "joined_chunks_equals_text": joined_equals_final,
                        "request_id": result.request_id,
                        "input_tokens": result.token_usage["input_tokens"],
                        "output_tokens": result.token_usage["output_tokens"],
                    },
                )
                llm.set_outputs(
                    {
                        "text": result.text,
                        "streamed_chunks": list(deltas),
                        "joined_chunks": joined,
                        "chunk_count": len(deltas),
                        "joined_chunks_equals_text": joined_equals_final,
                        "finish_reason": result.finish_reason,
                        "chunk_events": chunk_events,
                    }
                )
                llm.set_token_usage(result.token_usage)
                llm.set_metadata(
                    result.to_run_metadata(
                        {
                            "evidence_class": "real-ollama",
                            "scenario": scenario,
                            "fault_injection": False,
                            "simulated": False,
                            "joined_chunks_equals_text": joined_equals_final,
                        }
                    )
                )
                state["result"] = {
                    "output_text": result.text,
                    "streamed_chunks": list(deltas),
                    "joined_chunks": joined,
                    "joined_chunks_equals_text": joined_equals_final,
                    "chunk_count": len(deltas),
                    "chunk_events": chunk_events,
                    "token_usage": result.token_usage,
                    "token_usage_source": result.token_usage_source,
                    "duration_ms": result.duration_ms,
                    "time_to_first_chunk_ms": result.time_to_first_chunk_ms,
                    "finish_reason": result.finish_reason,
                    "model_returned": result.model,
                    "requested_model": result.requested_model,
                    "message_roles": result.message_roles,
                    "provider_timings": result.provider_timings,
                    "request_id": result.request_id,
                    "token_usage_detail": result.token_usage_detail,
                }
            agent.set_outputs(
                {
                    "answer": result.text,
                    "model": result.model,
                    "provider": "ollama",
                    "token_usage": result.token_usage,
                    "token_usage_source": result.token_usage_source,
                    "chunk_count": len(deltas),
                    "joined_chunks_equals_text": joined_equals_final,
                }
            )
            agent.add_event(
                "agent.completed",
                {
                    "answered": True,
                    "model": result.model,
                    "token_usage_source": result.token_usage_source,
                    "chunk_count": len(deltas),
                    "joined_chunks_equals_text": joined_equals_final,
                },
            )
    sdk.flush()
    body = wait_for_trace(admin, project_id, state["trace_id"], expected_runs=2)
    state["read_ok"] = validate_real_trace(body, state, checks)
    return {"state": state, "read": body}


# ---------------------------------------------------------------------------
# Fault-injection scenarios
# ---------------------------------------------------------------------------


def run_unreachable_fault(
    *,
    sdk: OpenSmith,
    admin: AdminSession,
    project_id: str,
    model: str,
    unreachable_url: str,
    trace_name: str,
    llm_name: str,
    thread_id: str,
    checks: Checks,
) -> dict[str, Any]:
    """Real Ollama provider pointed at an unreachable local endpoint (no inference)."""

    meta = {
        "evidence_class": "fault-injection-unreachable-endpoint",
        "fault_injection": True,
        "stub": False,
        "real_model_inference": False,
        "inference_performed": False,
        "simulated": False,
        "scenario": "unreachable_ollama_endpoint",
        "target_base_url": unreachable_url,
        "target_model": model,
        "provider": "ollama",
        "model": model,
        "note": "Fault injection: real Ollama provider pointed at an unreachable localhost endpoint. No model inference occurred; this is NOT a real-inference result.",
    }
    state: dict[str, Any] = {
        "scenario": "unreachable",
        "kind": "fault",
        "evidence_class": "fault-injection-unreachable-endpoint",
        "model": model,
        "provider": "ollama",
        "streaming": False,
        "trace_name": trace_name,
        "llm_name": llm_name,
        "thread_id": thread_id,
        "expected_trace_status": "failed",
        "expected_llm_status": "failed",
        "expected_error_type": "LocalProviderUnavailableError",
        "expected_error_code": "local_provider_unavailable",
        "target_base_url": unreachable_url,
        "metadata_scenario": "unreachable_ollama_endpoint",
    }
    bad_provider = LocalOllamaProvider(base_url=unreachable_url, model=model, timeout=0.6)
    caught: LocalProviderError | None = None
    try:
        with sdk.trace(trace_name, thread_id=thread_id) as trace:
            state["trace_id"] = trace.trace_id
            with trace.run(
                trace_name,
                run_type="agent",
                inputs={"scenario": "unreachable_ollama_endpoint", "target_base_url": unreachable_url},
                metadata=meta,
                tags=["local-model", "fault-injection", "unreachable-endpoint"],
            ) as agent:
                state["agent_run_id"] = agent.id
                agent.add_event("agent.started", {"scenario": "unreachable_ollama_endpoint"})
                with trace.run(
                    llm_name,
                    run_type="llm",
                    model=model,
                    provider="ollama",
                    inputs={"messages": REAL_PROMPTS["qwen_nonstream"]["messages"], "target_base_url": unreachable_url},
                    metadata={**meta, "cost_type": "LOCAL_INFERENCE", "local_inference": True},
                    tags=["local-model", "fault-injection", "unreachable-endpoint", "ollama"],
                ) as llm:
                    state["llm_run_id"] = llm.id
                    llm.add_event(
                        "llm.request",
                        {
                            "endpoint": "/v1/chat/completions",
                            "target_base_url": unreachable_url,
                            "model": model,
                            "provider": "ollama",
                            "streaming": False,
                        },
                    )
                    try:
                        bad_provider.chat(
                            REAL_PROMPTS["qwen_nonstream"]["messages"],
                            system=REAL_PROMPTS["qwen_nonstream"]["system"],
                            temperature=0,
                            max_tokens=8,
                        )
                    except LocalProviderError as exc:
                        llm.add_event(
                            "llm.error",
                            {
                                "type": type(exc).__name__,
                                "code": getattr(exc, "code", None),
                                "message": str(exc)[:300],
                            },
                        )
                        raise
    except LocalProviderError as exc:
        caught = exc
    finally:
        bad_provider.close()
    state["caught"] = {
        "type": type(caught).__name__ if caught is not None else None,
        "code": getattr(caught, "code", None) if caught is not None else None,
        "message": str(caught)[:500] if caught is not None else None,
    }
    checks.check(
        "unreachable: provider raised expected error",
        caught is not None and isinstance(caught, LocalProviderUnavailableError),
        f"caught={state['caught']}",
    )
    sdk.flush()
    body = wait_for_trace(admin, project_id, state["trace_id"], expected_runs=2)
    state["read_ok"] = validate_fault_trace(body, state, checks)
    return {"state": state, "read": body}


def run_stub_fault(
    *,
    sdk: OpenSmith,
    admin: AdminSession,
    project_id: str,
    stub: FaultStubServer,
    scenario: str,
    trace_name: str,
    llm_name: str,
    thread_id: str,
    checks: Checks,
) -> dict[str, Any]:
    """Controlled localhost stub fault (never real model inference)."""

    spec = {
        "invalid_json": {
            "mode": "chat",
            "expected_error_type": "LocalProviderProtocolError",
            "expected_error_code": "local_provider_protocol_error",
            "expected_trace_status": "failed",
            "timeout": 5.0,
        },
        "http_500": {
            "mode": "chat",
            "expected_error_type": "LocalProviderHTTPError",
            "expected_error_code": "local_provider_http_error",
            "expected_trace_status": "failed",
            "timeout": 5.0,
        },
        "slow": {
            "mode": "stream",
            "expected_error_type": "LocalProviderTimeoutError",
            "expected_error_code": "local_provider_timeout",
            "expected_trace_status": "failed",
            "timeout": 0.45,
        },
        "interrupted_stream": {
            "mode": "stream",
            "expected_error_type": "LocalProviderStreamInterruptedError",
            "expected_error_code": "local_provider_stream_interrupted",
            "expected_trace_status": "failed",
            "timeout": 5.0,
        },
        "malformed_usage": {
            "mode": "stream",
            "expected_error_type": "LocalProviderProtocolError",
            "expected_error_code": "local_provider_protocol_error",
            "expected_trace_status": "failed",
            "timeout": 5.0,
        },
        "no_usage_stream": {
            "mode": "stream",
            "expected_error_type": None,
            "expected_error_code": None,
            "expected_trace_status": "succeeded",
            "timeout": 5.0,
        },
    }[scenario]
    messages = [
        {"role": "system", "content": "Fault-injection stub (not a model; no real inference)."},
        {"role": "user", "content": f"Return a stub answer for scenario {scenario}."},
    ]
    meta = {
        "evidence_class": "fault-injection-stub",
        "fault_injection": True,
        "stub": True,
        "real_model_inference": False,
        "inference_performed": False,
        "simulated": False,
        "scenario": scenario,
        "expected_error_type": spec["expected_error_type"],
        "expected_error_code": spec["expected_error_code"],
        "stub_status_text": STUB_STATUS_TEXT,
        "note": "Controlled local fault-injection stub (not a model); no real model inference occurred. Tokens, if any, are heuristic estimates and labelled estimated.",
    }
    state: dict[str, Any] = {
        "scenario": scenario,
        "kind": "fault",
        "evidence_class": "fault-injection-stub",
        "model": STUB_MODEL,
        "provider": STUB_PROVIDER,
        "streaming": spec["mode"] == "stream",
        "trace_name": trace_name,
        "llm_name": llm_name,
        "thread_id": thread_id,
        "expected_trace_status": spec["expected_trace_status"],
        "expected_llm_status": spec["expected_trace_status"],
        "expected_error_type": spec["expected_error_type"],
        "expected_error_code": spec["expected_error_code"],
        "stub_status_text": STUB_STATUS_TEXT,
    }
    provider = LocalOllamaProvider(
        base_url=stub.base_url,
        model=STUB_MODEL,
        timeout=spec["timeout"],
        provider_name=STUB_PROVIDER,
        local_inference=False,
        extra_headers={"X-Stub-Scenario": scenario},
    )
    caught: LocalProviderError | None = None
    try:
        with sdk.trace(trace_name, thread_id=thread_id) as trace:
            state["trace_id"] = trace.trace_id
            with trace.run(
                trace_name,
                run_type="agent",
                inputs={"scenario": scenario, "stub": True, "messages": messages},
                metadata=meta,
                tags=["local-model", "fault-injection", "stub", scenario],
            ) as agent:
                state["agent_run_id"] = agent.id
                agent.add_event("agent.started", {"scenario": scenario, "stub": True})
                with trace.run(
                    llm_name,
                    run_type="llm",
                    model=STUB_MODEL,
                    provider=STUB_PROVIDER,
                    inputs={"messages": messages, "stream": spec["mode"] == "stream", "stub": True},
                    metadata=meta,
                    tags=["local-model", "fault-injection", "stub", scenario],
                ) as llm:
                    state["llm_run_id"] = llm.id
                    llm.add_event(
                        "llm.request",
                        {
                            "endpoint": "/v1/chat/completions",
                            "target_base_url": stub.base_url,
                            "model": STUB_MODEL,
                            "provider": STUB_PROVIDER,
                            "streaming": spec["mode"] == "stream",
                            "stub": True,
                            "scenario": scenario,
                            "note": "FAULT-INJECTION STUB — not real model inference",
                        },
                    )
                    try:
                        if spec["mode"] == "chat":
                            result = provider.chat(messages, temperature=0, max_tokens=8)
                            llm.add_event(
                                "llm.response",
                                {
                                    "stub": True,
                                    "finish_reason": result.finish_reason,
                                    "token_usage_source": result.token_usage_source,
                                    "output_chars": len(result.text),
                                },
                            )
                            llm.set_outputs({"text": result.text})
                            llm.set_token_usage(result.token_usage)
                            llm.set_metadata(result.to_run_metadata({**meta, "expected_error_type": None, "expected_error_code": None}))
                            state["result"] = {
                                "output_text": result.text,
                                "token_usage": result.token_usage,
                                "token_usage_source": result.token_usage_source,
                                "duration_ms": result.duration_ms,
                                "finish_reason": result.finish_reason,
                            }
                        else:
                            stream = provider.stream_chat(messages, temperature=0, max_tokens=16)
                            deltas: list[str] = []
                            chunk_events: list[dict[str, Any]] = []
                            try:
                                for chunk in stream:
                                    deltas.append(chunk.text)
                                    attrs = {
                                        "index": chunk.index,
                                        "delta": chunk.text,
                                        "chars": len(chunk.text),
                                        "cumulative_chars": chunk.cumulative_chars,
                                        "elapsed_ms": chunk.elapsed_ms,
                                        "time_to_first_chunk_ms": chunk.time_to_first_chunk_ms,
                                    }
                                    chunk_events.append(attrs)
                                    llm.add_event("llm.chunk", attrs)
                            except LocalProviderError as exc:
                                partial = getattr(exc, "partial_text", "".join(deltas)) or "".join(deltas)
                                partial_usage = getattr(exc, "partial_token_usage", None)
                                extra_meta: dict[str, Any] = {
                                    "partial_text": partial,
                                    "chunks_received": getattr(exc, "chunks_received", len(deltas)),
                                    "token_usage_source": "estimated" if partial_usage else None,
                                    "chunks": list(deltas),
                                    "provider_code": getattr(exc, "code", None),
                                    "note": "Fault-injection stub stream failed; partial text recorded; token usage (if any) is a heuristic estimate, NOT provider-reported and NOT real inference.",
                                }
                                if getattr(exc, "partial_token_usage_detail", None):
                                    extra_meta["partial_token_usage_detail"] = exc.partial_token_usage_detail
                                llm.add_metadata(extra_meta)
                                if partial_usage:
                                    llm.set_token_usage(partial_usage)
                                llm.set_outputs(
                                    {"partial_text": partial, "chunks": list(deltas), "completed": False, "stub": True}
                                )
                                llm.add_event(
                                    "llm.error",
                                    {
                                        "type": type(exc).__name__,
                                        "code": getattr(exc, "code", None),
                                        "message": str(exc)[:300],
                                        "partial_text_chars": len(partial),
                                    },
                                )
                                raise
                            result = stream.result
                            if result is None:
                                raise RuntimeError("stub stream completed without a result")
                            joined = "".join(deltas)
                            llm.add_event(
                                "llm.response",
                                {
                                    "stub": True,
                                    "finish_reason": result.finish_reason,
                                    "token_usage_source": result.token_usage_source,
                                    "output_chars": len(result.text),
                                    "chunk_count": len(deltas),
                                    "joined_chunks_equals_text": joined == result.text,
                                },
                            )
                            llm.set_outputs(
                                {
                                    "text": result.text,
                                    "streamed_chunks": list(deltas),
                                    "joined_chunks": joined,
                                    "chunk_count": len(deltas),
                                    "joined_chunks_equals_text": joined == result.text,
                                    "finish_reason": result.finish_reason,
                                    "stub": True,
                                }
                            )
                            llm.set_token_usage(result.token_usage)
                            llm.set_metadata(
                                result.to_run_metadata(
                                    {
                                        **meta,
                                        "expected_error_type": None,
                                        "expected_error_code": None,
                                        "joined_chunks_equals_text": joined == result.text,
                                    }
                                )
                            )
                            state["result"] = {
                                "output_text": result.text,
                                "streamed_chunks": list(deltas),
                                "joined_chunks": joined,
                                "joined_chunks_equals_text": joined == result.text,
                                "chunk_count": len(deltas),
                                "token_usage": result.token_usage,
                                "token_usage_source": result.token_usage_source,
                                "token_usage_detail": result.token_usage_detail,
                                "duration_ms": result.duration_ms,
                                "finish_reason": result.finish_reason,
                                "model_returned": result.model,
                            }
                    except LocalProviderError as exc:
                        # For the non-streaming modes (chat) record the error event then re-raise.
                        if spec["mode"] == "chat":
                            llm.add_event(
                                "llm.error",
                                {
                                    "type": type(exc).__name__,
                                    "code": getattr(exc, "code", None),
                                    "message": str(exc)[:300],
                                },
                            )
                        raise
                # agent success path only for no_usage_stream
                if state.get("result"):
                    agent.set_outputs(
                        {
                            "answer": state["result"].get("output_text"),
                            "model": STUB_MODEL,
                            "provider": STUB_PROVIDER,
                            "token_usage": state["result"].get("token_usage"),
                            "token_usage_source": state["result"].get("token_usage_source"),
                            "stub": True,
                        }
                    )
                    agent.add_event("agent.completed", {"answered": True, "stub": True, "real_model_inference": False})
    except LocalProviderError as exc:
        caught = exc
    finally:
        provider.close()
    state["caught"] = {
        "type": type(caught).__name__ if caught is not None else None,
        "code": getattr(caught, "code", None) if caught is not None else None,
        "message": str(caught)[:500] if caught is not None else None,
        "partial_text": getattr(caught, "partial_text", None) if caught is not None else None,
        "chunks_received": getattr(caught, "chunks_received", None) if caught is not None else None,
    }
    if spec["expected_error_type"] is None:
        checks.check(f"{scenario}: no provider error raised (expected success with estimated usage)", caught is None, f"caught={state['caught']}")
    else:
        checks.check(
            f"{scenario}: provider raised {spec['expected_error_type']}",
            caught is not None and type(caught).__name__ == spec["expected_error_type"],
            f"caught={state['caught']}",
        )
        checks.check(
            f"{scenario}: provider error code {spec['expected_error_code']}",
            caught is not None and getattr(caught, "code", None) == spec["expected_error_code"],
            f"code={getattr(caught, 'code', None) if caught is not None else None}",
        )
    sdk.flush()
    body = wait_for_trace(admin, project_id, state["trace_id"], expected_runs=2)
    state["read_ok"] = validate_fault_trace(body, state, checks)
    return {"state": state, "read": body}


# ---------------------------------------------------------------------------
# Read-API validators
# ---------------------------------------------------------------------------


def _find_run(body: dict[str, Any], run_id: str | None) -> dict[str, Any]:
    for run in body.get("runs") or []:
        if run["id"] == run_id:
            return run
    raise AssertionError(f"run {run_id} not found in trace {body.get('trace', {}).get('trace_id')}")


def _check_common_tree(
    body: dict[str, Any], state: dict[str, Any], checks: Checks, *, expected_trace_status: str, expected_llm_status: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    scenario = state["scenario"]
    trace = body["trace"]
    runs = body["runs"]
    agent = _find_run(body, state["agent_run_id"])
    llm = _find_run(body, state["llm_run_id"])
    checks.eq(f"{scenario}: trace status", trace["status"], expected_trace_status)
    checks.eq(f"{scenario}: trace run_count", trace["run_count"], 2)
    checks.eq(f"{scenario}: trace root_run_id", trace["root_run_id"], state["agent_run_id"])
    checks.eq(f"{scenario}: trace thread_id", trace["thread_id"], state["thread_id"])
    checks.eq(f"{scenario}: agent parent is root", agent["parent_run_id"], None)
    checks.eq(f"{scenario}: llm parent is agent", llm["parent_run_id"], state["agent_run_id"])
    checks.eq(f"{scenario}: agent thread_id", agent["thread_id"], state["thread_id"])
    checks.eq(f"{scenario}: llm thread_id", llm["thread_id"], state["thread_id"])
    checks.eq(f"{scenario}: agent run_type", agent["run_type"], "agent")
    checks.eq(f"{scenario}: llm run_type", llm["run_type"], "llm")
    checks.eq(f"{scenario}: agent name = trace name", agent["name"], state["trace_name"])
    checks.eq(f"{scenario}: llm name", llm["name"], state["llm_name"])
    checks.eq(f"{scenario}: agent status", agent["status"], expected_trace_status)
    checks.eq(f"{scenario}: llm status", llm["status"], expected_llm_status)
    checks.eq(f"{scenario}: runs source sdk", sorted({r["source"] for r in runs}), ["sdk"])
    checks.check(f"{scenario}: llm run has real duration", isinstance(llm["duration_ms"], (int, float)) and llm["duration_ms"] >= 0, f"duration_ms={llm['duration_ms']}")
    checks.eq(f"{scenario}: agent trace_id", agent["trace_id"], state["trace_id"])
    checks.eq(f"{scenario}: llm trace_id", llm["trace_id"], state["trace_id"])
    return trace, agent, llm


def validate_real_trace(body: dict[str, Any], state: dict[str, Any], checks: Checks) -> bool:
    scenario = state["scenario"]
    failed_before = len(checks.failed)
    trace, agent, llm = _check_common_tree(
        body, state, checks, expected_trace_status="succeeded", expected_llm_status="succeeded"
    )
    result = state["result"]
    checks.eq(f"{scenario}: model", llm["model"], state["model"])
    checks.eq(f"{scenario}: provider", llm["provider"], "ollama")
    checks.eq(f"{scenario}: trace models", trace["models"], [state["model"]])
    checks.check(f"{scenario}: real output non-empty", isinstance(result["output_text"], str) and len(result["output_text"].strip()) > 0, repr(result["output_text"])[:120])
    checks.eq(f"{scenario}: persisted output text == actual provider output", llm["outputs"].get("text"), result["output_text"])
    checks.eq(f"{scenario}: agent answer == actual provider output", agent["outputs"].get("answer"), result["output_text"])
    checks.eq(f"{scenario}: agent outputs model", agent["outputs"].get("model"), state["model"])
    checks.eq(f"{scenario}: token_usage persisted == provider result", llm["token_usage"], result["token_usage"])
    checks.check(f"{scenario}: token total = input + output", llm["token_usage"]["total_tokens"] == llm["token_usage"]["input_tokens"] + llm["token_usage"]["output_tokens"], str(llm["token_usage"]))
    checks.check(f"{scenario}: real tokens > 0", llm["token_usage"]["input_tokens"] > 0 and llm["token_usage"]["output_tokens"] > 0, str(llm["token_usage"]))
    checks.eq(f"{scenario}: token_usage_source", llm["metadata"].get("token_usage_source"), "provider_reported")
    checks.eq(f"{scenario}: token usage source is provider_reported (not estimated)", result["token_usage_source"], "provider_reported")
    checks.eq(f"{scenario}: token_usage_detail source", llm["metadata"].get("token_usage_detail", {}).get("source"), "ollama_openai_usage")
    checks.eq(f"{scenario}: metadata real_model_inference", llm["metadata"].get("real_model_inference"), True)
    checks.eq(f"{scenario}: metadata local_inference", llm["metadata"].get("local_inference"), True)
    checks.eq(f"{scenario}: metadata fault_injection", llm["metadata"].get("fault_injection"), False)
    checks.eq(f"{scenario}: metadata model", llm["metadata"].get("model"), state["model"])
    checks.eq(f"{scenario}: metadata request_message_roles", llm["metadata"].get("request_message_roles"), state["expected_roles"])
    # cost_estimate: LOCAL_INFERENCE, unpriced, null (never $0), no cloud bill
    cost = llm["cost_estimate"]
    checks.eq(f"{scenario}: llm cost status", cost.get("status"), "unpriced")
    checks.eq(f"{scenario}: llm cost_type", cost.get("cost_type"), "LOCAL_INFERENCE")
    checks.check(f"{scenario}: llm estimated_cost is None", cost.get("estimated_cost") is None, repr(cost.get("estimated_cost")))
    checks.check(f"{scenario}: llm cost reason mentions LOCAL_INFERENCE", "LOCAL_INFERENCE" in (cost.get("reason") or ""), str(cost.get("reason"))[:160])
    checks.eq(f"{scenario}: llm price_source", cost.get("price_source"), "Local Ollama inference — no cloud provider bill")
    checks.eq(f"{scenario}: llm cost source_url", cost.get("source_url"), None)
    checks.eq(f"{scenario}: llm cost currency", cost.get("currency"), "N/A")
    checks.check(f"{scenario}: llm cost pricing/billable are None", cost.get("pricing") is None and cost.get("billable") is None, f"pricing={cost.get('pricing')} billable={cost.get('billable')}")
    checks.check(f"{scenario}: llm cost billing_note present", "LOCAL_INFERENCE" in (cost.get("billing_note") or ""), str(cost.get("billing_note"))[:80])
    checks.eq(f"{scenario}: llm cost version unchanged", cost.get("price_version"), "opensmith-reference-2025-05-v1")
    # Agent run has no model => UNPRICED, null cost.
    acost = agent["cost_estimate"]
    checks.eq(f"{scenario}: agent cost status", acost.get("status"), "unpriced")
    checks.eq(f"{scenario}: agent cost_type", acost.get("cost_type"), "UNPRICED")
    checks.check(f"{scenario}: agent estimated_cost is None", acost.get("estimated_cost") is None, repr(acost.get("estimated_cost")))
    checks.eq(f"{scenario}: agent model", agent["model"], None)
    # Trace aggregate: no priced runs, local runs excluded and explained.
    tcost = trace["cost_estimate"]
    checks.eq(f"{scenario}: trace cost status", tcost.get("status"), "unpriced")
    checks.check(f"{scenario}: trace estimated_cost is None", tcost.get("estimated_cost") is None, repr(tcost.get("estimated_cost")))
    checks.eq(f"{scenario}: trace priced_run_count", tcost.get("priced_run_count"), 0)
    checks.eq(f"{scenario}: trace unpriced_run_count", tcost.get("unpriced_run_count"), 2)
    checks.check(f"{scenario}: trace reason mentions LOCAL_INFERENCE", "LOCAL_INFERENCE" in (tcost.get("reason") or ""), str(tcost.get("reason"))[:160])
    checks.check(f"{scenario}: trace reason explains no priced runs", "No priced runs" in (tcost.get("reason") or ""), str(tcost.get("reason"))[:160])
    checks.eq(f"{scenario}: trace cost_type (DB aggregate; see report note)", tcost.get("cost_type"), "UNPRICED")
    # Trace tokens sum both runs.
    expected_tokens = sum(int(result["token_usage"].get(k, 0)) for k in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"))
    actual_tokens = sum(int(trace["token_usage"].get(k, 0)) for k in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"))
    checks.eq(f"{scenario}: trace token sums", actual_tokens, expected_tokens)

    events = llm["events"]
    names = [e["name"] for e in events]
    checks.eq(f"{scenario}: exactly one llm.request event", names.count("llm.request"), 1)
    checks.eq(f"{scenario}: exactly one llm.response event", names.count("llm.response"), 1)

    if state["streaming"]:
        chunk_events = [e for e in events if e["name"] == "llm.chunk"]
        # NOTE: Worker threads may persist update events out of seq order when
        # several ingestion jobs for the same run are processed concurrently.
        # Each chunk event carries its stream index, and the end payload's
        # outputs.streamed_chunks preserves the actual arrival order.  Verify
        # both; do not assume the DB `events` array itself is append-ordered.
        raw_indexes = [e["attributes"]["index"] for e in chunk_events]
        checks.eq(f"{scenario}: chunk events contain each index exactly once", sorted(raw_indexes), list(range(len(chunk_events))))
        ordered_events = sorted(chunk_events, key=lambda e: e["attributes"]["index"])
        deltas = [e["attributes"]["delta"] for e in ordered_events]
        raw_names = names
        canonical_order = ["llm.request"] + ["llm.chunk"] * len(deltas) + ["llm.response"]
        state["event_array_order_is_canonical"] = raw_names == canonical_order
        state["event_array_order"] = raw_names
        checks.note(
            f"{scenario}: DB events array arrival order (informational)",
            f"canonical={raw_names == canonical_order} order={raw_names} — concurrent worker threads may append "
            "update events out of seq order; chunk events carry index and outputs.streamed_chunks preserves arrival order",
        )
        checks.check(f"{scenario}: stream emitted multiple ordered chunks", len(deltas) >= 2, f"chunks={len(deltas)}")
        checks.eq(f"{scenario}: chunk events ordered by index give 0..n-1", [e["attributes"]["index"] for e in ordered_events], list(range(len(ordered_events))))
        checks.eq(f"{scenario}: per-chunk elapsed_ms non-decreasing by index", [e["attributes"]["elapsed_ms"] for e in ordered_events], sorted(e["attributes"]["elapsed_ms"] for e in ordered_events))
        checks.eq(f"{scenario}: per-chunk cumulative_chars monotonic by index", [e["attributes"]["cumulative_chars"] for e in ordered_events], sorted(e["attributes"]["cumulative_chars"] for e in ordered_events))
        checks.eq(f"{scenario}: persisted chunk deltas == client-observed deltas", deltas, result["streamed_chunks"])
        checks.eq(f"{scenario}: index-ordered event deltas joined == final text", "".join(deltas), result["output_text"])
        checks.eq(f"{scenario}: outputs.streamed_chunks == deltas", llm["outputs"].get("streamed_chunks"), deltas)
        checks.eq(f"{scenario}: outputs.joined_chunks == final text", llm["outputs"].get("joined_chunks"), result["output_text"])
        checks.eq(f"{scenario}: joined_chunks_equals_text flag", llm["outputs"].get("joined_chunks_equals_text"), True)
        checks.eq(f"{scenario}: outputs.chunk_count", llm["outputs"].get("chunk_count"), len(deltas))
        checks.eq(f"{scenario}: metadata chunk_count", llm["metadata"].get("chunk_count"), len(deltas))
        checks.eq(f"{scenario}: metadata streaming", llm["metadata"].get("streaming"), True)
        checks.check(f"{scenario}: time_to_first_chunk_ms > 0", isinstance(llm["metadata"].get("time_to_first_chunk_ms"), (int, float)) and llm["metadata"]["time_to_first_chunk_ms"] > 0, repr(llm["metadata"].get("time_to_first_chunk_ms")))
        checks.check(f"{scenario}: provider timings recorded", isinstance(llm["metadata"].get("provider_timings"), dict) and llm["metadata"]["provider_timings"].get("predicted_n") == result["token_usage"]["output_tokens"], str(llm["metadata"].get("provider_timings"))[:140])
    else:
        checks.eq(f"{scenario}: no chunk events for non-streaming", [n for n in names if n == "llm.chunk"], [])
        checks.eq(f"{scenario}: metadata streaming", llm["metadata"].get("streaming"), False)

    if scenario == "qwen_multiturn":
        sent = llm["inputs"].get("messages") or []
        checks.eq(f"{scenario}: stored multi-turn roles", [m["role"] for m in sent], ["user", "assistant", "user"])
        checks.eq(f"{scenario}: stored assistant turn content", sent[1]["content"], "4")
        checks.eq(f"{scenario}: metadata request_message_roles", llm["metadata"].get("request_message_roles"), ["system", "user", "assistant", "user"])
        checks.eq(f"{scenario}: metadata request_message_count", llm["metadata"].get("request_message_count"), 4)
        checks.check(
            f"{scenario}: real multi-turn answer reflects assistant history ('7')",
            "7" in result["output_text"].strip(),
            f"actual={result['output_text']!r}",
        )
    checks.check(f"{scenario}: all scenario checks passed", len(checks.failed) == failed_before, f"new failures={len(checks.failed) - failed_before}")
    return len(checks.failed) == failed_before


def validate_fault_trace(body: dict[str, Any], state: dict[str, Any], checks: Checks) -> bool:
    scenario = state["scenario"]
    failed_before = len(checks.failed)
    expected = state["expected_trace_status"]
    trace, agent, llm = _check_common_tree(
        body,
        state,
        checks,
        expected_trace_status=expected,
        expected_llm_status=expected,
    )
    checks.eq(f"{scenario}: llm model", llm["model"], state["model"])
    checks.eq(f"{scenario}: llm provider", llm["provider"], state["provider"])
    checks.eq(f"{scenario}: metadata fault_injection", llm["metadata"].get("fault_injection"), True)
    checks.eq(f"{scenario}: metadata real_model_inference", llm["metadata"].get("real_model_inference"), False)
    checks.eq(f"{scenario}: metadata evidence_class", llm["metadata"].get("evidence_class"), state["evidence_class"])
    checks.eq(f"{scenario}: metadata scenario", llm["metadata"].get("scenario"), state.get("metadata_scenario") or scenario)

    if expected == "failed":
        error = llm["error"] or {}
        checks.eq(f"{scenario}: llm error type", error.get("type"), state["expected_error_type"])
        checks.eq(f"{scenario}: llm error code", error.get("code"), state["expected_error_code"])
        checks.check(f"{scenario}: llm error message present", bool(error.get("message")), str(error.get("message"))[:120])
        checks.check(f"{scenario}: llm error stack captured", "Traceback" in (error.get("stack") or ""), f"stack_chars={len(error.get('stack') or '')}")
        aerror = agent["error"] or {}
        checks.eq(f"{scenario}: agent error type propagates", aerror.get("type"), state["expected_error_type"])
        checks.eq(f"{scenario}: agent error code propagates", aerror.get("code"), state["expected_error_code"])
        checks.check(f"{scenario}: trace status failed", trace["status"] == "failed", trace["status"])
        names = [e["name"] for e in llm["events"]]
        checks.check(f"{scenario}: llm.error event recorded", names.count("llm.error") == 1, str(names))
        checks.eq(f"{scenario}: llm.error event type", next((e["attributes"].get("type") for e in llm["events"] if e["name"] == "llm.error"), None), state["expected_error_type"])
    else:
        checks.check(f"{scenario}: successful stub run has no error", llm["error"] is None, str(llm["error"])[:120])
        checks.check(f"{scenario}: agent has no error", agent["error"] is None, str(agent["error"])[:120])
        result = state["result"]
        checks.eq(f"{scenario}: output text is the stub's canned text", llm["outputs"].get("text"), result["output_text"])
        checks.eq(f"{scenario}: agent answer", agent["outputs"].get("answer"), result["output_text"])
        checks.eq(f"{scenario}: token_usage_source is estimated", llm["metadata"].get("token_usage_source"), "estimated")
        checks.eq(f"{scenario}: metadata token detail source", llm["metadata"].get("token_usage_detail", {}).get("source"), "heuristic_chars_per_token_fallback")
        checks.check(f"{scenario}: estimated usage has tokens > 0", llm["token_usage"]["total_tokens"] > 0, str(llm["token_usage"]))
        checks.eq(f"{scenario}: token_usage matches heuristic estimate", llm["token_usage"], result["token_usage"])
        checks.eq(f"{scenario}: metadata usage is NOT provider-reported", llm["metadata"].get("token_usage_source") == "provider_reported", False)
        checks.eq(f"{scenario}: metadata local_inference false", llm["metadata"].get("local_inference"), False)
        checks.eq(f"{scenario}: metadata billing stub", llm["metadata"].get("billing"), "NOT_APPLICABLE_FAULT_INJECTION_STUB")
        checks.eq(f"{scenario}: metadata stub", llm["metadata"].get("stub"), True)

    cost = llm["cost_estimate"]
    checks.eq(f"{scenario}: llm cost status unpriced", cost.get("status"), "unpriced")
    checks.check(f"{scenario}: llm estimated_cost is None", cost.get("estimated_cost") is None, repr(cost.get("estimated_cost")))
    if state["kind"] == "fault" and scenario == "unreachable":
        checks.eq(f"{scenario}: attempted local inference cost_type LOCAL_INFERENCE", cost.get("cost_type"), "LOCAL_INFERENCE")
        checks.check(f"{scenario}: reason mentions LOCAL_INFERENCE", "LOCAL_INFERENCE" in (cost.get("reason") or ""), str(cost.get("reason"))[:140])
        checks.eq(f"{scenario}: metadata inference_performed false", llm["metadata"].get("inference_performed"), False)
    else:
        checks.eq(f"{scenario}: stub cost_type UNPRICED", cost.get("cost_type"), "UNPRICED")
        checks.eq(f"{scenario}: stub metadata inference_performed false", llm["metadata"].get("inference_performed"), False)
        checks.eq(f"{scenario}: stub metadata stub", llm["metadata"].get("stub"), True)
    checks.eq(f"{scenario}: trace priced_run_count", trace["cost_estimate"].get("priced_run_count"), 0)
    checks.eq(f"{scenario}: trace unpriced_run_count", trace["cost_estimate"].get("unpriced_run_count"), 2)
    checks.check(f"{scenario}: trace estimated_cost None", trace["cost_estimate"].get("estimated_cost") is None, repr(trace["cost_estimate"].get("estimated_cost")))

    if scenario == "interrupted_stream":
        checks.eq(f"{scenario}: partial text recorded", llm["metadata"].get("partial_text"), "Partial answer ")
        checks.eq(f"{scenario}: chunks_received", llm["metadata"].get("chunks_received"), 2)
        checks.eq(f"{scenario}: partial output", llm["outputs"].get("partial_text"), "Partial answer ")
        checks.eq(f"{scenario}: partial outputs completed=false", llm["outputs"].get("completed"), False)
        checks.eq(f"{scenario}: interrupted partial token source estimated", llm["metadata"].get("token_usage_source"), "estimated")
        checks.eq(f"{scenario}: interrupted partial token detail", llm["metadata"].get("partial_token_usage_detail", {}).get("source"), "heuristic_chars_per_token")
        checks.check(f"{scenario}: interrupted run token_usage is estimated partial (>0)", llm["token_usage"]["total_tokens"] > 0, str(llm["token_usage"]))
        err_msg = (llm["error"] or {}).get("message", "")
        checks.check(f"{scenario}: interrupted error message explains truncation", ("before completion" in err_msg or "interrupted" in err_msg.lower()), err_msg[:140])
        chunk_events = [e["attributes"] for e in llm["events"] if e["name"] == "llm.chunk"]
        checks.eq(f"{scenario}: persisted chunk deltas", [c["delta"] for c in chunk_events], ["Partial ", "answer "])
    if scenario == "malformed_usage":
        checks.eq(f"{scenario}: partial text recorded for malformed usage", llm["metadata"].get("partial_text"), "Estimated only.")
        checks.eq(f"{scenario}: malformed usage run has zero token_usage", llm["token_usage"]["total_tokens"], 0)
        checks.check(f"{scenario}: malformed usage error mentions usage field", "usage" in (llm["error"] or {}).get("message", ""), str((llm["error"] or {}).get("message"))[:140])
    if scenario == "slow":
        checks.check(f"{scenario}: timeout error message mentions timed out", "timed out" in (llm["error"] or {}).get("message", "").lower(), str((llm["error"] or {}).get("message"))[:140])
    if scenario == "http_500":
        checks.check(f"{scenario}: HTTP 500 error message", "HTTP 500" in (llm["error"] or {}).get("message", ""), str((llm["error"] or {}).get("message"))[:140])
    if scenario == "invalid_json":
        checks.check(f"{scenario}: invalid response error message", "non-JSON" in (llm["error"] or {}).get("message", ""), str((llm["error"] or {}).get("message"))[:140])
    if scenario == "unreachable":
        msg = (llm["error"] or {}).get("message", "")
        checks.check(f"{scenario}: unreachable error message mentions connection", ("Cannot reach" in msg or "Could not connect" in msg), msg[:140])
    checks.check(f"{scenario}: all scenario checks passed", len(checks.failed) == failed_before, f"new failures={len(checks.failed) - failed_before}")
    return len(checks.failed) == failed_before


# ---------------------------------------------------------------------------
# PostgreSQL verification
# ---------------------------------------------------------------------------


def _pg_connect(env: dict[str, str]):
    import psycopg
    from psycopg.rows import dict_row

    db_url = os.environ.get("LOCAL_MODEL_E2E_DB_URL")
    if db_url:
        return psycopg.connect(db_url, connect_timeout=8, row_factory=dict_row)
    host = "127.0.0.1"
    port = int(os.environ.get("LOCAL_MODEL_E2E_PG_PORT") or env.get("OPENSMITH_POSTGRES_PORT") or "55433")
    user = os.environ.get("LOCAL_MODEL_E2E_PG_USER") or env.get("POSTGRES_USER") or "opensmith"
    password = os.environ.get("LOCAL_MODEL_E2E_PG_PASSWORD") or env.get("POSTGRES_PASSWORD") or ""
    dbname = os.environ.get("LOCAL_MODEL_E2E_PG_DB") or env.get("POSTGRES_DB") or "opensmith"
    return psycopg.connect(host=host, port=port, user=user, password=password, dbname=dbname, connect_timeout=8, row_factory=dict_row)


RUN_COLUMNS = (
    "project_id, id, trace_id, parent_run_id, thread_id, name, run_type, status, start_time, end_time, "
    "inputs, outputs, error, metadata, tags, events, model, provider, token_usage, cost_estimate, source"
)


def verify_database(
    *,
    env: dict[str, str],
    project_id: str,
    trace_states: list[dict[str, Any]],
    read_payloads: dict[str, dict[str, Any]],
    api_key: str,
    checks: Checks,
    artifacts_dir: Path,
) -> dict[str, Any]:
    summary: dict[str, Any] = {"checked": True, "traces": 0, "runs": 0, "jobs": {}, "mismatches": []}
    rows_out: list[dict[str, Any]] = []
    traces_out: list[dict[str, Any]] = []
    try:
        conn = _pg_connect(env)
    except Exception as exc:
        summary["checked"] = False
        summary["error"] = f"postgres connection failed: {type(exc).__name__}: {exc}"
        checks.check("postgres: direct DB verification available", False, summary["error"])
        return summary
    try:
        with conn:
            with conn.cursor() as cur:
                for state in trace_states:
                    scenario = state["scenario"]
                    trace_id = state["trace_id"]
                    cur.execute(
                        f"SELECT {RUN_COLUMNS} FROM runs WHERE project_id = %s AND trace_id = %s ORDER BY start_time ASC, created_at ASC, id ASC",
                        (project_id, trace_id),
                    )
                    db_runs = [dict(r) for r in cur.fetchall()]
                    cur.execute(
                        "SELECT project_id, id, start_time, end_time, root_run_id, name, status, thread_id, tags, metadata FROM traces WHERE project_id = %s AND id = %s",
                        (project_id, trace_id),
                    )
                    db_trace = cur.fetchone()
                    checks.eq(f"db[{scenario}]: 2 run rows", len(db_runs), 2)
                    checks.check(f"db[{scenario}]: trace row exists", db_trace is not None)
                    if db_trace is None or len(db_runs) != 2:
                        summary["mismatches"].append({"scenario": scenario, "reason": "row count"})
                        continue
                    read = read_payloads[trace_id]
                    read_by_id = {r["id"]: r for r in read["runs"]}
                    # Compare persisted JSONB row fields with the read API result.
                    for r in db_runs:
                        rd = read_by_id.get(r["id"])
                        checks.check(f"db[{scenario}]: run {r['name']} present in read API", rd is not None)
                        if rd is None:
                            continue
                        for field in (
                            "name",
                            "run_type",
                            "status",
                            "model",
                            "provider",
                            "inputs",
                            "outputs",
                            "error",
                            "metadata",
                            "token_usage",
                            "cost_estimate",
                            "source",
                            "events",
                            "tags",
                            "thread_id",
                            "parent_run_id",
                        ):
                            left = r[field]
                            right = rd[field]
                            if field == "cost_estimate":
                                # estimated_at is refreshed whenever a late/duplicate
                                # update recomputes the estimate; all cost semantics
                                # (status, cost_type, estimated_cost, attribution) are
                                # stable.  It is therefore excluded from the strict
                                # DB-vs-earlier-read-snapshot comparison.
                                left = {k: v for k, v in (left or {}).items() if k != "estimated_at"}
                                right = {k: v for k, v in (right or {}).items() if k != "estimated_at"}
                            ok = left == right
                            if not ok:
                                summary["mismatches"].append({"scenario": scenario, "run": r["id"], "field": field})
                                checks.check(f"db[{scenario}]: {r['name']}.{field} matches read API", False, f"db={str(left)[:100]} read={str(right)[:100]}")
                        if r["status"] in ("succeeded", "failed"):
                            checks.check(f"db[{scenario}]: run {r['name']} end_time set", r["end_time"] is not None)
                    trace_row = dict(db_trace)
                    db_trace_map = {k: trace_row[k] for k in ("id", "root_run_id", "name", "status", "thread_id", "tags")}
                    read_trace_map = {k: read["trace"].get(k) for k in ("id", "root_run_id", "name", "status", "thread_id", "tags")}
                    checks.eq(f"db[{scenario}]: trace row matches read API", db_trace_map, read_trace_map)
                    # Indexes / JSONB access checks.
                    cur.execute(
                        "SELECT count(*) AS n, count(*) FILTER (WHERE cost_estimate->>'cost_type' = 'LOCAL_INFERENCE') AS local_n, "
                        "count(*) FILTER (WHERE cost_estimate->>'estimated_cost' IS NOT NULL) AS priced_n "
                        "FROM runs WHERE project_id = %s AND trace_id = %s",
                        (project_id, trace_id),
                    )
                    agg = dict(cur.fetchone())
                    if scenario in ("nonstream_qwen", "stream_qwen", "multiturn_qwen"):
                        if state["model"] == "qwen2.5:7b":
                            checks.eq(f"db[{scenario}]: SQL cost_type LOCAL_INFERENCE count", agg["local_n"], 1)
                            checks.eq(f"db[{scenario}]: SQL non-null estimated_cost rows", agg["priced_n"], 0)
                    rows_out.extend(db_runs)
                    traces_out.append(trace_row)
                    summary["traces"] += 1
                    summary["runs"] += len(db_runs)
                # Job health for the dedicated project (all runs, incl. earlier E2E runs if reused).
                cur.execute(
                    "SELECT status, count(*) AS n, count(*) FILTER (WHERE payload = '{}'::jsonb) AS cleared "
                    "FROM ingestion_jobs WHERE project_id = %s GROUP BY status ORDER BY status",
                    (project_id,),
                )
                job_rows = [dict(r) for r in cur.fetchall()]
                summary["jobs"] = {r["status"]: {"count": r["n"], "payload_cleared": r["cleared"]} for r in job_rows}
                checks.check("db: all ingestion jobs succeeded", len(job_rows) == 1 and job_rows[0]["status"] == "succeeded", str(job_rows))
                checks.check("db: all succeeded job payloads cleared", all(r["cleared"] == r["n"] for r in job_rows if r["status"] == "succeeded"), str(job_rows))
                # Thread consistency: every run/thread row for our traces.
                cur.execute(
                    "SELECT count(*) AS n FROM runs WHERE project_id = %s AND trace_id = ANY(%s) AND thread_id = %s",
                    (project_id, [s["trace_id"] for s in trace_states], trace_states[0]["thread_id"]),
                )
                checks.eq("db: all run rows carry the shared thread_id", dict(cur.fetchone())["n"], len(trace_states) * 2)
                cur.execute(
                    "SELECT count(*) AS n FROM traces WHERE project_id = %s AND id = ANY(%s)",
                    (project_id, [s["trace_id"] for s in trace_states]),
                )
                checks.eq("db: all trace rows present", dict(cur.fetchone())["n"], len(trace_states))
    finally:
        conn.close()

    # Secret-leak check: the full API key must never appear in persisted project rows.
    blob = json.dumps({"runs": rows_out, "traces": traces_out}, ensure_ascii=False, default=str)
    leaked = bool(api_key) and api_key in blob
    checks.check("db: API key does not appear in persisted trace/run rows", not leaked)
    summary["api_key_present_in_db_rows"] = leaked
    summary["rows"] = len(rows_out)
    _write_json(artifacts_dir / "db_rows.json", {"runs": rows_out, "traces": traces_out})
    _write_json(artifacts_dir / "db_summary.json", summary)
    return summary


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenSmith v0.1.1 real local-model E2E")
    parser.add_argument("--artifacts-dir", default=os.environ.get("LOCAL_MODEL_E2E_ARTIFACTS") or str(ROOT / "artifacts" / "v0.1.1" / "local_model"))
    parser.add_argument("--project", default=os.environ.get("LOCAL_MODEL_E2E_PROJECT") or PROJECT_NAME)
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("LOCAL_MODEL_E2E_TIMEOUT") or "180"))
    parser.add_argument("--no-db", action="store_true")
    args = parser.parse_args()

    artifacts_dir = Path(args.artifacts_dir)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    env = _load_dotenv()
    web_url = (os.environ.get("OPENSMITH_WEB_URL") or "http://127.0.0.1:18080").rstrip("/")
    ollama_url = (os.environ.get("OLLAMA_BASE_URL") or "http://127.0.0.1:11434").rstrip("/")
    primary = os.environ.get("LOCAL_MODEL_PRIMARY") or "qwen2.5:7b"
    secondary = os.environ.get("LOCAL_MODEL_SECONDARY") or "llama3.1:8b"
    unreachable_url = os.environ.get("LOCAL_MODEL_UNREACHABLE_URL") or "http://127.0.0.1:1"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    thread_id = f"{THREAD_PREFIX}-{uuid.uuid4().hex[:12]}"
    checks = Checks()
    started_at = utc_now()
    _print("OpenSmith v0.1.1 — real local-model (Ollama) E2E")
    _print(f"  web_url           : {web_url}")
    _print(f"  ollama_url        : {ollama_url}")
    _print(f"  primary model     : {primary}")
    _print(f"  secondary model   : {secondary}")
    _print(f"  project           : {args.project}")
    _print(f"  artifacts         : {artifacts_dir}")
    _print(f"  thread_id         : {thread_id}")
    _print(f"  started_at        : {started_at}")

    email, password = _load_admin_creds()
    admin = AdminSession(web_url)
    state: dict[str, Any] = {
        "schema": "opensmith-local-model-e2e/0.1.1",
        "started_at": started_at,
        "finished_at": None,
        "web_url": web_url,
        "ollama_url": ollama_url,
        "project_name": args.project,
        "thread_id": thread_id,
        "primary_model": primary,
        "secondary_model": secondary,
        "evidence_rules": {
            "real_inference": "evidence_class=real-ollama; real Ollama /v1/chat/completions; token_usage_source=provider_reported",
            "fault_injection_stub": "evidence_class=fault-injection-stub; controlled localhost stub, NOT a model; no real inference",
            "fault_injection_unreachable": "evidence_class=fault-injection-unreachable-endpoint; real provider at unreachable URL; no inference occurred",
            "cost": "LOCAL_INFERENCE: status=unpriced, cost_type=LOCAL_INFERENCE, estimated_cost=null (never $0); no cloud bill",
        },
    }
    stubs: list[FaultStubServer] = []
    sdk: OpenSmith | None = None
    qwen_provider: LocalOllamaProvider | None = None
    llama_provider: LocalOllamaProvider | None = None
    trace_payloads: list[dict[str, Any]] = []
    exit_code = 1
    try:
        login = admin.login(email, password)
        health = admin.get("/api/v1/health").json()
        version = health.get("version")
        _print(f"  auth              : admin session OK; stack version = {version}")
        checks.eq("stack version is 0.1.1", version, "0.1.1")
        state["stack_version"] = version
        state["user_id"] = (login.get("user") or {}).get("id")
        state["organization_id"] = (login.get("organization") or {}).get("id")

        project, created = ensure_project(admin, args.project)
        project_id = project["id"]
        state["project_id"] = project_id
        state["project_created_this_run"] = created
        _print(f"  project           : {project['id']} ({'created' if created else 'reused'})")
        api_key, key_meta = create_api_key(admin, project_id, f"local-model-e2e-{stamp}")
        state["api_key_meta"] = key_meta
        # Full key stays in memory only; never print/store it.
        _print(f"  api key           : id={key_meta['id']} prefix={key_meta['prefix']}…{key_meta['last4']} (full key held in memory only)")

        # ---- baseline (for repeat-safe deltas) ------------------------------
        before_dash = dashboard_snapshot(admin, project_id)
        before_metrics = metric_snapshot(before_dash)
        before_models = model_snapshot(before_dash)
        before_traces = admin.get("/api/v1/traces", params={"project_id": project_id, "page_size": 100}).json()
        before_failed = admin.get("/api/v1/traces", params={"project_id": project_id, "status": "failed", "page_size": 100}).json()
        state["before"] = {
            "metrics": before_metrics,
            "models": before_models,
            "trace_total": before_traces["total"],
            "failed_trace_total": before_failed["total"],
            "trace_ids": [t["trace_id"] for t in before_traces["items"]],
        }
        _write_json(artifacts_dir / "dashboard_before.json", before_dash)
        _print(f"  baseline          : traces={before_traces['total']} runs={before_metrics['run_count']} priced={before_metrics['priced_run_count']}")

        # ---- real provider runtime discovery (no downloads) ------------------
        probe = LocalOllamaProvider(base_url=ollama_url, model=primary, timeout=20.0)
        try:
            runtime = probe.get_runtime_info()
        finally:
            probe.close()
        state["ollama_runtime"] = runtime
        installed = {m.get("name"): m for m in (runtime.get("tags") or {}).get("models", [])}
        for model in (primary, secondary):
            info = installed.get(model)
            checks.check(f"ollama: model {model} installed (reused, no download)", info is not None, f"installed={sorted(installed)}")
            if info:
                details = info.get("details") or {}
                _print(
                    f"  installed model   : {model} size={info.get('size')} params={details.get('parameter_size')} quant={details.get('quantization_level')} context={details.get('context_length')}"
                )
        checks.eq("ollama: version 0.40.25", (runtime.get("version") or {}).get("version"), "0.40.25")
        state["downloads_performed"] = False

        sdk = OpenSmith(
            base_url=web_url,
            api_key=api_key,
            flush_interval=0.5,
            timeout=20.0,
            max_retries=4,
            retry_base_delay=0.25,
            on_error=lambda exc: _print(f"  [SDK on_error] {type(exc).__name__}: {str(exc)[:160]}"),
        )
        qwen_provider = LocalOllamaProvider(base_url=ollama_url, model=primary, timeout=args.timeout)
        llama_provider = LocalOllamaProvider(base_url=ollama_url, model=secondary, timeout=args.timeout)

        scenarios: list[dict[str, Any]] = []

        # ---- real inference ---------------------------------------------------
        _print("\n== REAL INFERENCE (Ollama, actual model calls) ==")
        for scenario, trace_name, llm_name, model_key, stream in (
            ("nonstream_qwen", "local.real.qwen.nonstream", "llm.local.qwen.nonstream", "qwen_nonstream", False),
            ("stream_qwen", "local.real.qwen.stream", "llm.local.qwen.stream", "qwen_stream", True),
            ("multiturn_qwen", "local.real.qwen.multiturn", "llm.local.qwen.multiturn", "qwen_multiturn", False),
            ("nonstream_llama", "local.real.llama.nonstream", "llm.local.llama.nonstream", "llama_nonstream", False),
        ):
            model = primary if scenario != "nonstream_llama" else secondary
            provider = qwen_provider if model == primary else llama_provider
            prompt = REAL_PROMPTS[model_key]
            runner = run_real_stream if stream else run_real_chat
            out = runner(
                sdk=sdk,
                admin=admin,
                project_id=project_id,
                provider=provider,
                model=model,
                scenario=scenario,
                trace_name=trace_name,
                llm_name=llm_name,
                prompt=prompt,
                thread_id=thread_id,
                checks=checks,
            )
            st = out["state"]
            st["trace_name"] = trace_name
            st["llm_name"] = llm_name
            st["thread_id"] = thread_id
            st["prompt"] = {"system": prompt["system"], "messages": prompt["messages"], "temperature": prompt["temperature"], "max_tokens": prompt["max_tokens"]}
            scenarios.append(st)
            trace_payloads.append(out["read"])
            res = st["result"]
            tok = res["token_usage"]
            _print(
                f"  [{scenario}] trace={st['trace_id']} agent={st['agent_run_id']} llm={st['llm_run_id']}\n"
                f"    status={out['read']['trace']['status']} model={st['model']} tokens(in/out/total/cached)={tok['input_tokens']}/{tok['output_tokens']}/{tok['total_tokens']}/{tok['cached_tokens']} source={res['token_usage_source']} duration_ms={res['duration_ms']} chunks={res.get('chunk_count')} chunks_joined_ok={res.get('joined_chunks_equals_text')}\n"
                f"    output={res['output_text']!r}"
            )

        # ---- fault: unreachable real endpoint ---------------------------------
        _print("\n== FAULT INJECTION (clearly segregated, NOT real model inference) ==")
        out = run_unreachable_fault(
            sdk=sdk,
            admin=admin,
            project_id=project_id,
            model=primary,
            unreachable_url=unreachable_url,
            trace_name="local.fault.unreachable",
            llm_name="llm.fault.unreachable",
            thread_id=thread_id,
            checks=checks,
        )
        st = out["state"]
        st["trace_name"] = "local.fault.unreachable"
        st["llm_name"] = "llm.fault.unreachable"
        st["thread_id"] = thread_id
        scenarios.append(st)
        trace_payloads.append(out["read"])
        _print(f"  [unreachable] trace={st['trace_id']} status={out['read']['trace']['status']} error={st['caught']['type']} code={st['caught']['code']} target={unreachable_url}")

        # ---- fault: controlled local stub scenarios ---------------------------
        stub = FaultStubServer(slow_delay=1.8).start()
        stubs.append(stub)
        _print(f"  [stub] controlled fault-injection server at {stub.base_url} ({STUB_STATUS_TEXT})")
        for scenario, trace_name, llm_name in (
            ("invalid_json", "local.fault.stub.invalid_json", "llm.fault.stub.invalid_json"),
            ("interrupted_stream", "local.fault.stub.interrupted_stream", "llm.fault.stub.interrupted_stream"),
            ("slow", "local.fault.stub.slow_timeout", "llm.fault.stub.slow_timeout"),
            ("http_500", "local.fault.stub.http_500", "llm.fault.stub.http_500"),
            ("malformed_usage", "local.fault.stub.malformed_usage", "llm.fault.stub.malformed_usage"),
            ("no_usage_stream", "local.fault.stub.no_usage_estimated", "llm.fault.stub.no_usage_estimated"),
        ):
            out = run_stub_fault(
                sdk=sdk,
                admin=admin,
                project_id=project_id,
                stub=stub,
                scenario=scenario,
                trace_name=trace_name,
                llm_name=llm_name,
                thread_id=thread_id,
                checks=checks,
            )
            st = out["state"]
            st["trace_name"] = trace_name
            st["llm_name"] = llm_name
            st["thread_id"] = thread_id
            scenarios.append(st)
            trace_payloads.append(out["read"])
            extra = ""
            if st.get("result"):
                r = st["result"]
                extra = f" tokens={r['token_usage']} source={r['token_usage_source']} output={r['output_text']!r}"
            _print(
                f"  [{scenario}] trace={st['trace_id']} status={out['read']['trace']['status']}"
                + (f" error={st['caught']['type']} code={st['caught']['code']}" if st.get("caught", {}).get("type") else "")
                + extra
            )
        state["stub_requests"] = list(stub.requests)
        checks.eq("stub: exactly 6 fault-injection requests recorded", len(stub.requests), 6)
        checks.check("stub: every recorded request is labelled non-inference", all(r.get("stub") is True and r.get("real_model_inference") is False for r in stub.requests), str([r.get("scenario") for r in stub.requests]))
        checks.eq("stub: all scenarios exercised", sorted(r["scenario"] for r in stub.requests), ["http_500", "interrupted_stream", "invalid_json", "malformed_usage", "no_usage_stream", "slow"])

        # ---- flush + SDK metrics ---------------------------------------------
        sdk.flush()
        sdk_metrics = dict(sdk.metrics)
        state["sdk_metrics"] = sdk_metrics
        state["sdk_last_error"] = str(sdk.last_error) if sdk.last_error else None
        checks.check("sdk: no dropped events", sdk_metrics.get("dropped_events", 0) == 0, str(sdk_metrics))
        checks.check("sdk: some batches sent", sdk_metrics.get("batches_sent", 0) > 0, str(sdk_metrics))
        checks.check("sdk: no unresolved last_error", sdk.last_error is None, str(sdk.last_error))

        # ---- read API cross-checks --------------------------------------------
        _print("\n== VERIFICATION ==")
        state["scenarios"] = scenarios
        _write_json(artifacts_dir / "read_api_traces.json", {p["trace"]["trace_id"]: p for p in trace_payloads})
        _write_json(artifacts_dir / "e2e_state.partial.json", state)

        all_trace_ids = [s["trace_id"] for s in scenarios]
        failed_ids = [s["trace_id"] for s in scenarios if s["expected_trace_status"] == "failed"]
        checks.eq("read: 11 traces exercised", len(all_trace_ids), 11)
        checks.eq("read: 6 expected failed traces", len(failed_ids), 6)

        # Trace list (all + failed filter + model filter).
        after_list = admin.get("/api/v1/traces", params={"project_id": project_id, "page_size": 100}).json()
        listed_ids = {t["trace_id"] for t in after_list["items"]}
        checks.check("read: all new trace IDs visible in trace list", set(all_trace_ids) <= listed_ids, f"missing={sorted(set(all_trace_ids) - listed_ids)}")
        checks.eq("read: trace total delta", after_list["total"] - before_traces["total"], 11)
        failed_list = admin.get("/api/v1/traces", params={"project_id": project_id, "status": "failed", "page_size": 100}).json()
        failed_listed = {t["trace_id"] for t in failed_list["items"]}
        checks.check("read: all failed trace IDs visible via status=failed", set(failed_ids) <= failed_listed, f"missing={sorted(set(failed_ids) - failed_listed)}")
        checks.eq("read: failed trace total delta", failed_list["total"] - before_failed["total"], 6)
        qwen_list = admin.get("/api/v1/traces", params={"project_id": project_id, "model": primary, "page_size": 100}).json()
        qwen_listed = {t["trace_id"] for t in qwen_list["items"]}
        checks.check("read: model filter qwen2.5:7b includes real + unreachable qwen traces", {s["trace_id"] for s in scenarios if s["model"] == primary} <= qwen_listed, f"qwen_traces={sorted(qwen_listed)[:8]}")

        # Thread aggregation: one shared thread with 11 traces / 22 runs.
        threads = admin.get("/api/v1/threads", params={"project_id": project_id, "page_size": 100}).json()
        thread_item = next((t for t in threads["items"] if t["id"] == thread_id), None)
        checks.check("read: shared thread exists", thread_item is not None, f"threads={threads.get('total')}")
        if thread_item is not None:
            checks.eq("read: thread trace_count", thread_item["trace_count"], 11)
            checks.eq("read: thread run_count", thread_item["run_count"], 22)
            tdetail = admin.get(f"/api/v1/threads/{thread_id}", params={"project_id": project_id})
            checks.eq("read: thread detail HTTP 200", tdetail.status_code, 200)
            if tdetail.status_code == 200:
                tb = tdetail.json()
                checks.eq("read: thread detail trace count", len(tb.get("traces") or []), 11)
                checks.eq("read: thread detail run count", len(tb.get("runs") or []), 22)
                state["thread_verification"] = {"thread_id": thread_id, "trace_count": thread_item["trace_count"], "run_count": thread_item["run_count"], "detail_traces": len(tb.get("traces") or []), "detail_runs": len(tb.get("runs") or [])}

        # ---- dashboard ---------------------------------------------------------
        after_dash = dashboard_snapshot(admin, project_id)
        _write_json(artifacts_dir / "dashboard_after.json", after_dash)
        after_metrics = metric_snapshot(after_dash)
        after_models = model_snapshot(after_dash)
        delta = {k: after_metrics[k] - before_metrics[k] for k in ("trace_count", "run_count", "terminal_run_count", "total_tokens", "input_tokens", "output_tokens", "cached_tokens", "priced_run_count", "unpriced_run_count")}
        delta["estimated_cost_usd"] = round(after_metrics["estimated_cost_usd"] - before_metrics["estimated_cost_usd"], 12)
        state["after"] = {"metrics": after_metrics, "models": after_models, "delta": delta}
        # Expected token sums from the scenario results actually recorded.
        expected_in = expected_out = expected_cached = expected_total = 0
        for s in scenarios:
            if s.get("result"):
                tu = s["result"]["token_usage"]
                expected_in += int(tu["input_tokens"])
                expected_out += int(tu["output_tokens"])
                expected_cached += int(tu["cached_tokens"])
                expected_total += int(tu["total_tokens"])
            elif s.get("caught") and s["scenario"] == "interrupted_stream":
                # interrupted partial estimated tokens are recorded in the run's metadata/state read
                pass
        # For interrupted partial tokens, read the persisted run's token_usage from the read snapshot.
        interrupted_state = next(s for s in scenarios if s["scenario"] == "interrupted_stream")
        interrupted_read = next(p for p in trace_payloads if p["trace"]["trace_id"] == interrupted_state["trace_id"])
        interrupted_llm = next(r for r in interrupted_read["runs"] if r["id"] == interrupted_state["llm_run_id"])
        iu = interrupted_llm["token_usage"]
        expected_in += int(iu["input_tokens"]); expected_out += int(iu["output_tokens"]); expected_cached += int(iu["cached_tokens"]); expected_total += int(iu["total_tokens"])
        state["expected_token_sums"] = {"input_tokens": expected_in, "output_tokens": expected_out, "cached_tokens": expected_cached, "total_tokens": expected_total}

        checks.eq("dashboard: trace_count delta", delta["trace_count"], 11)
        checks.eq("dashboard: run_count delta", delta["run_count"], 22)
        checks.eq("dashboard: terminal_run_count delta", delta["terminal_run_count"], 22)
        checks.eq("dashboard: priced_run_count delta (local not cloud-billed)", delta["priced_run_count"], 0)
        checks.eq("dashboard: unpriced_run_count delta", delta["unpriced_run_count"], 22)
        checks.eq("dashboard: estimated_cost_usd delta", delta["estimated_cost_usd"], 0.0)
        checks.eq("dashboard: total_tokens delta", delta["total_tokens"], expected_total)
        checks.eq("dashboard: input_tokens delta", delta["input_tokens"], expected_in)
        checks.eq("dashboard: output_tokens delta", delta["output_tokens"], expected_out)
        checks.eq("dashboard: cached_tokens delta", delta["cached_tokens"], expected_cached)
        checks.eq("dashboard: cost_basis unchanged", after_dash["data_quality"]["cost_basis"], "sum of estimated_cost for priced runs; unpriced runs excluded and counted")

        # Per-model deltas.
        def _model_delta(model: str) -> dict[str, Any]:
            b = before_models.get(model, {"run_count": 0, "total_tokens": 0, "estimated_cost_usd": 0.0, "unpriced_run_count": 0})
            a = after_models.get(model, {"run_count": 0, "total_tokens": 0, "estimated_cost_usd": 0.0, "unpriced_run_count": 0})
            return {
                "run_count": a["run_count"] - b["run_count"],
                "total_tokens": a["total_tokens"] - b["total_tokens"],
                "estimated_cost_usd": round(float(a["estimated_cost_usd"]) - float(b["estimated_cost_usd"]), 12),
                "unpriced_run_count": a["unpriced_run_count"] - b["unpriced_run_count"],
            }

        qwen_real = [s for s in scenarios if s["kind"] == "real" and s["model"] == primary]
        llama_real = [s for s in scenarios if s["kind"] == "real" and s["model"] == secondary]
        stub_runs = [s for s in scenarios if s["kind"] == "fault" and s["scenario"] != "unreachable"]
        qwen_tokens = sum(s["result"]["token_usage"]["total_tokens"] for s in qwen_real)
        llama_tokens = sum(s["result"]["token_usage"]["total_tokens"] for s in llama_real)
        stub_tokens = sum(int(s["result"]["token_usage"]["total_tokens"]) for s in stub_runs if s.get("result")) + int(iu["total_tokens"])
        qwen_expected_runs = len(qwen_real) + 1  # + unreachable attempted-qwen fault run
        qwen_delta = _model_delta(primary)
        llama_delta = _model_delta(secondary)
        stub_delta = _model_delta(STUB_MODEL)
        state["model_deltas"] = {primary: qwen_delta, secondary: llama_delta, STUB_MODEL: stub_delta}
        checks.eq("dashboard: qwen model run_count delta (3 real + 1 unreachable attempt)", qwen_delta["run_count"], qwen_expected_runs)
        checks.eq("dashboard: qwen model total_tokens delta (real only)", qwen_delta["total_tokens"], qwen_tokens)
        checks.eq("dashboard: qwen model cost delta", qwen_delta["estimated_cost_usd"], 0.0)
        checks.eq("dashboard: qwen model unpriced delta", qwen_delta["unpriced_run_count"], qwen_expected_runs)
        checks.eq("dashboard: llama model run_count delta", llama_delta["run_count"], len(llama_real))
        checks.eq("dashboard: llama model total_tokens delta", llama_delta["total_tokens"], llama_tokens)
        checks.eq("dashboard: llama model cost delta", llama_delta["estimated_cost_usd"], 0.0)
        checks.eq("dashboard: llama model unpriced delta", llama_delta["unpriced_run_count"], len(llama_real))
        checks.eq("dashboard: fault-injection-stub model run_count delta", stub_delta["run_count"], len(stub_runs))
        checks.eq("dashboard: fault-injection-stub total_tokens delta (estimated only)", stub_delta["total_tokens"], stub_tokens)
        checks.eq("dashboard: fault-injection-stub cost delta", stub_delta["estimated_cost_usd"], 0.0)
        checks.eq("dashboard: fault-injection-stub unpriced delta", stub_delta["unpriced_run_count"], len(stub_runs))
        checks.check("dashboard: total tokens delta equals sum of all run tokens", delta["total_tokens"] == qwen_tokens + llama_tokens + stub_tokens, f"{delta['total_tokens']} vs {qwen_tokens}+{llama_tokens}+{stub_tokens}")
        own_run_ids = {s["agent_run_id"] for s in scenarios} | {s["llm_run_id"] for s in scenarios}
        recent_ids = {r["id"] for r in after_dash.get("recent_runs", [])}
        checks.check("dashboard: recent_runs includes runs from this E2E", bool(own_run_ids & recent_ids), f"recent={[(r.get('model'), r.get('status')) for r in after_dash.get('recent_runs', [])]}")
        state["dashboard_verification"] = {
            "before": before_metrics,
            "after": after_metrics,
            "delta": delta,
            "models_before": before_models,
            "models_after": after_models,
            "model_deltas": state["model_deltas"],
            "expected_token_sums": state["expected_token_sums"],
            "checks_passed": not checks.failed,
        }

        # ---- direct PostgreSQL verification ----------------------------------
        if args.no_db:
            state["database"] = {"checked": False, "skipped": True}
            checks.check("postgres: verification not skipped", False, "LOCAL_MODEL_E2E_NO_DB/--no-db set")
        else:
            db_summary = verify_database(
                env=env,
                project_id=project_id,
                trace_states=scenarios,
                read_payloads={p["trace"]["trace_id"]: p for p in trace_payloads},
                api_key=api_key,
                checks=checks,
                artifacts_dir=artifacts_dir,
            )
            state["database"] = db_summary
            _print(f"  db                : checked={db_summary.get('checked')} traces={db_summary.get('traces')} runs={db_summary.get('runs')} jobs={db_summary.get('jobs')} mismatches={len(db_summary.get('mismatches', []))}")

        # ---- final summary -----------------------------------------------------
        state["finished_at"] = utc_now()
        state["checks"] = checks.rows
        state["checks_passed"] = len(checks.rows) - len(checks.failed)
        state["checks_failed"] = len(checks.failed)
        state["ok"] = not checks.failed
        state["results"] = {
            "real_inference_runs": len(qwen_real) + len(llama_real),
            "fault_injection_runs": len(scenarios) - len(qwen_real) - len(llama_real),
            "traces": len(all_trace_ids),
            "runs": len(all_trace_ids) * 2,
            "trace_ids": all_trace_ids,
            "failed_trace_ids": failed_ids,
        }
        _write_json(artifacts_dir / "e2e_state.json", state)
        partial = artifacts_dir / "e2e_state.partial.json"
        if partial.exists():
            partial.unlink()

        _print("\n== SUMMARY ==")
        _print(f"  checks            : {state['checks_passed']} passed, {state['checks_failed']} failed")
        _print(f"  project_id        : {project_id}")
        _print(f"  thread_id         : {thread_id}")
        _print(f"  trace ids         : {', '.join(all_trace_ids)}")
        _print(f"  dashboard delta   : traces={delta['trace_count']} runs={delta['run_count']} unpriced={delta['unpriced_run_count']} priced={delta['priced_run_count']} cost=${delta['estimated_cost_usd']} total_tokens={delta['total_tokens']}")
        _print(f"  model deltas      : {json.dumps(state['model_deltas'], ensure_ascii=False)}")
        _print(f"  sdk metrics       : {sdk_metrics}")
        _print(f"  artifacts         : {artifacts_dir / 'e2e_state.json'}")
        if checks.failed:
            _print(f"  FAILED CHECKS     : {len(checks.failed)}")
            for row in checks.failed[:20]:
                _print(f"    - {row['name']}: {row['detail']}")
            exit_code = 1
        else:
            _print("  RESULT            : PASS")
            exit_code = 0
    except Exception as exc:
        state["finished_at"] = utc_now()
        state["error"] = {"type": type(exc).__name__, "message": str(exc)[:1000]}
        state["checks"] = checks.rows
        state["checks_passed"] = len(checks.rows) - len(checks.failed)
        state["checks_failed"] = len(checks.failed)
        state["ok"] = False
        _write_json(artifacts_dir / "e2e_state.json", state)
        _print(f"\nE2E ABORTED: {type(exc).__name__}: {exc}")
        import traceback

        traceback.print_exc()
        exit_code = 1
    finally:
        if sdk is not None:
            try:
                sdk.shutdown()
            except Exception:
                pass
        if qwen_provider is not None:
            qwen_provider.close()
        if llama_provider is not None:
            llama_provider.close()
        for stub in stubs:
            try:
                stub.stop()
            except Exception:
                pass
        admin.close()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
