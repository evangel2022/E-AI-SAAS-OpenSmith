#!/usr/bin/env python3
"""Read-only discovery probe for the local Ollama runtime (OpenSmith v0.1.1).

This script performs NO model download and NOWHERE writes to Ollama storage.
It only reads runtime metadata and sends a few tiny inference requests to the
models that are already installed, to learn:

* Ollama version, installed models (size/quantisation/context), loaded state;
* whether the OpenAI-compatible ``/v1/chat/completions`` endpoint reports token
  usage for non-streaming calls and (with ``stream_options.include_usage``)
  for streaming calls;
* whether the native ``/api/chat`` stream reports ``prompt_eval_count`` /
  ``eval_count`` and timing durations.

Output: a JSON document printed to stdout and optionally written with
``--out``. No credentials are read or written.

Usage:
    backend/.venv/Scripts/python.exe scripts/local_model/probe_ollama.py \
        --out artifacts/v0.1.1/local_model/probe_ollama.json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:7b"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _get_json(url: str, timeout: float = 15.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - localhost only
        return json.loads(resp.read().decode("utf-8"))


def _memory_info() -> dict[str, Any]:
    info: dict[str, Any] = {}
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        info["total_bytes"] = int(vm.total)
        info["available_bytes"] = int(vm.available)
        info["psutil"] = getattr(psutil, "__version__", "unknown")
    except Exception as exc:  # pragma: no cover - optional dependency
        info["psutil_error"] = f"{type(exc).__name__}: {exc}"
        info["source"] = "platform fallback"
        try:
            if sys.platform == "win32":
                import ctypes

                class _MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = _MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    info["total_bytes"] = int(stat.ullTotalPhys)
                    info["available_bytes"] = int(stat.ullAvailPhys)
                    info["memory_load_percent"] = int(stat.dwMemoryLoad)
                else:  # pragma: no cover - defensive
                    info["fallback_error"] = "GlobalMemoryStatusEx failed"
            else:
                with open("/proc/meminfo", encoding="utf-8") as fh:
                    mem: dict[str, int] = {}
                    for line in fh:
                        parts = line.split()
                        if len(parts) >= 2 and parts[0].endswith(":"):
                            mem[parts[0][:-1]] = int(parts[1]) * 1024
                    info["total_bytes"] = mem.get("MemTotal")
                    info["available_bytes"] = mem.get("MemAvailable")
        except Exception as fallback_exc:  # pragma: no cover - defensive
            info["fallback_error"] = f"{type(fallback_exc).__name__}: {fallback_exc}"
    return info


def _disk_info(path: str) -> dict[str, Any]:
    try:
        usage = shutil.disk_usage(path)
        return {
            "path": path,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
        }
    except Exception as exc:  # pragma: no cover - defensive
        return {"path": path, "error": f"{type(exc).__name__}: {exc}"}


def _listening_ports() -> dict[str, Any]:
    """Best-effort check that the expected local ports are listening (no admin needed)."""

    result: dict[str, Any] = {}
    for name, host, port in (
        ("ollama", "127.0.0.1", 11434),
        ("opensmith_api_direct", "127.0.0.1", 18000),
        ("opensmith_web", "127.0.0.1", 18080),
        ("test_postgres", "127.0.0.1", 55432),
    ):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        try:
            s.connect((host, port))
            result[name] = {"host": host, "port": port, "listening": True}
        except OSError as exc:
            result[name] = {"host": host, "port": port, "listening": False, "error": type(exc).__name__}
        finally:
            s.close()
    return result


def probe_nonstream_openai(client: httpx.Client, model: str, prompt: str) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are terse. Answer with one word only."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": 16,
        "stream": False,
    }
    started = time.perf_counter()
    try:
        resp = client.post("/v1/chat/completions", json=payload)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        body: Any = None
        parse_error = None
        try:
            body = resp.json()
        except Exception as exc:  # malformed-json evidence
            parse_error = f"{type(exc).__name__}: {exc}"
        text = None
        finish_reason = None
        if isinstance(body, dict):
            choices = body.get("choices") or []
            if choices and isinstance(choices[0], dict):
                message = choices[0].get("message") or {}
                text = message.get("content") if isinstance(message, dict) else None
                finish_reason = choices[0].get("finish_reason")
        usage = body.get("usage") if isinstance(body, dict) else None
        return {
            "endpoint": "POST /v1/chat/completions (stream=false)",
            "request": {"model": model, "message_roles": ["system", "user"], "max_tokens": 16, "temperature": 0},
            "http_status": resp.status_code,
            "elapsed_ms": elapsed_ms,
            "content_type": resp.headers.get("content-type"),
            "usage_reported": isinstance(usage, dict) and any(
                isinstance(usage.get(k), (int, float)) for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            ),
            "usage": usage,
            "model_returned": body.get("model") if isinstance(body, dict) else None,
            "id": body.get("id") if isinstance(body, dict) else None,
            "finish_reason": finish_reason,
            "text": text,
            "parse_error": parse_error,
            "raw_body": body if parse_error is None else resp.text[:2000],
            "raw_headers": {k: v for k, v in resp.headers.items() if k.lower() in ("content-type", "server", "date")},
        }
    except Exception as exc:
        return {
            "endpoint": "POST /v1/chat/completions (stream=false)",
            "ok": False,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
            "error": f"{type(exc).__name__}: {exc}",
        }


def probe_stream_openai(client: httpx.Client, model: str, prompt: str) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are terse. Answer with one word only."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": 16,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    started = time.perf_counter()
    first_chunk_ms = None
    events: list[dict[str, Any]] = []
    text_parts: list[str] = []
    usage = None
    finish_reason = None
    timings = None
    raw_lines: list[str] = []
    try:
        with client.stream("POST", "/v1/chat/completions", json=payload) as resp:
            status = resp.status_code
            content_type = resp.headers.get("content-type")
            for line in resp.iter_lines():
                if not line:
                    continue
                raw_lines.append(line)
                if first_chunk_ms is None:
                    first_chunk_ms = round((time.perf_counter() - started) * 1000.0, 3)
                if not line.startswith("data:"):
                    events.append({"non_sse_line": line[:500]})
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    events.append({"done_marker": True})
                    continue
                try:
                    obj = json.loads(data)
                except Exception as exc:
                    events.append({"parse_error": f"{type(exc).__name__}: {exc}", "line": data[:500]})
                    continue
                ee: dict[str, Any] = {"keys": sorted(obj.keys()) if isinstance(obj, dict) else None}
                if isinstance(obj, dict):
                    if obj.get("usage") is not None:
                        usage = obj.get("usage")
                        ee["usage"] = usage
                    if obj.get("timings") is not None:
                        timings = obj.get("timings")
                        ee["timings"] = timings
                    choices = obj.get("choices") or []
                    if choices and isinstance(choices[0], dict):
                        delta = choices[0].get("delta") or {}
                        if isinstance(delta, dict) and delta.get("content"):
                            text_parts.append(delta["content"])
                            ee["delta"] = delta.get("content")
                        if choices[0].get("finish_reason"):
                            finish_reason = choices[0]["finish_reason"]
                            ee["finish_reason"] = finish_reason
                    if obj.get("model"):
                        ee["model"] = obj["model"]
                events.append(ee)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        return {
            "endpoint": "POST /v1/chat/completions (stream=true, stream_options.include_usage=true)",
            "request": {
                "model": model,
                "message_roles": ["system", "user"],
                "max_tokens": 16,
                "temperature": 0,
                "stream_options": {"include_usage": True},
            },
            "http_status": status,
            "content_type": content_type,
            "elapsed_ms": elapsed_ms,
            "first_chunk_ms": first_chunk_ms,
            "sse_event_count": len([e for e in events if "done_marker" not in e and "non_sse_line" not in e]),
            "done_marker_seen": any(e.get("done_marker") for e in events),
            "usage_reported": usage is not None,
            "usage": usage,
            "timings": timings,
            "finish_reason": finish_reason,
            "text": "".join(text_parts),
            "events": events,
            "raw_sse_lines_count": len(raw_lines),
            "raw_sse_lines_sample": raw_lines[:6] + (["..."] if len(raw_lines) > 12 else []) + raw_lines[-8:],
        }
    except Exception as exc:
        return {
            "endpoint": "POST /v1/chat/completions (stream=true, stream_options.include_usage=true)",
            "ok": False,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
            "error": f"{type(exc).__name__}: {exc}",
            "raw_sse_lines_sample": raw_lines[:10],
        }


def probe_stream_native(client: httpx.Client, model: str, prompt: str) -> dict[str, Any]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are terse. Answer with one word only."},
            {"role": "user", "content": prompt},
        ],
        "stream": True,
        "options": {"temperature": 0, "num_predict": 16},
    }
    started = time.perf_counter()
    first_chunk_ms = None
    chunks: list[dict[str, Any]] = []
    text_parts: list[str] = []
    final: dict[str, Any] | None = None
    try:
        with client.stream("POST", "/api/chat", json=payload) as resp:
            status = resp.status_code
            content_type = resp.headers.get("content-type")
            for line in resp.iter_lines():
                if not line:
                    continue
                if first_chunk_ms is None:
                    first_chunk_ms = round((time.perf_counter() - started) * 1000.0, 3)
                try:
                    obj = json.loads(line)
                except Exception as exc:
                    chunks.append({"parse_error": f"{type(exc).__name__}: {exc}", "line": line[:500]})
                    continue
                message = obj.get("message") or {}
                content = message.get("content") if isinstance(message, dict) else None
                if content:
                    text_parts.append(content)
                chunks.append(
                    {
                        "done": obj.get("done"),
                        "content": content,
                        "keys": sorted(obj.keys()),
                        "model": obj.get("model"),
                        "done_reason": obj.get("done_reason"),
                    }
                )
                if obj.get("done"):
                    final = obj
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
        timing_keys = [
            "total_duration",
            "load_duration",
            "prompt_eval_duration",
            "eval_duration",
            "prompt_eval_count",
            "eval_count",
            "done_reason",
            "model",
            "created_at",
        ]
        return {
            "endpoint": "POST /api/chat (stream=true, native NDJSON)",
            "request": {"model": model, "message_roles": ["system", "user"], "num_predict": 16, "temperature": 0},
            "http_status": status,
            "content_type": content_type,
            "elapsed_ms": elapsed_ms,
            "first_chunk_ms": first_chunk_ms,
            "chunk_count": len(chunks),
            "text": "".join(text_parts),
            "usage_reported": bool(
                final
                and isinstance(final.get("prompt_eval_count"), int)
                and isinstance(final.get("eval_count"), int)
            ),
            "final_usage": (
                {
                    "prompt_eval_count": final.get("prompt_eval_count"),
                    "eval_count": final.get("eval_count"),
                }
                if final
                else None
            ),
            "timing": {k: final.get(k) for k in timing_keys} if final else None,
            "chunks_sample": (
                chunks
                if len(chunks) <= 8
                else chunks[:4] + [{"...": f"{len(chunks) - 8} middle chunks omitted"}] + chunks[-4:]
            ),
            "raw_chunk_count": len(chunks),
        }
    except Exception as exc:
        return {
            "endpoint": "POST /api/chat (stream=true, native NDJSON)",
            "ok": False,
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 3),
            "error": f"{type(exc).__name__}: {exc}",
            "chunks_sample": chunks[:10],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Ollama discovery probe")
    parser.add_argument("--base-url", default=os.environ.get("OLLAMA_BASE_URL", DEFAULT_BASE_URL))
    parser.add_argument("--model", default=os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL))
    parser.add_argument("--prompt", default="Reply with exactly one word: pong")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--out", default=None)
    parser.add_argument("--skip-inference", action="store_true")
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    started_at = utc_now()
    report: dict[str, Any] = {
        "probed_at": started_at,
        "ollama_base_url": base_url,
        "requested_model": args.model,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "system": {
            "os": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "memory": _memory_info(),
            "disk": _disk_info("E:\\"),
        },
        "ports": _listening_ports(),
        "downloads_performed": False,
        "writes_to_ollama": False,
    }

    try:
        report["version"] = _get_json(f"{base_url}/api/version", timeout=15.0)
        tags = _get_json(f"{base_url}/api/tags", timeout=15.0)
        report["models"] = [
            {
                "name": m.get("name"),
                "model": m.get("model"),
                "size_bytes": m.get("size"),
                "modified_at": m.get("modified_at"),
                "digest": m.get("digest"),
                "details": m.get("details"),
            }
            for m in tags.get("models", [])
        ]
        try:
            ps = _get_json(f"{base_url}/api/ps", timeout=15.0)
            report["ps"] = [
                {
                    "name": m.get("name"),
                    "size_bytes": m.get("size"),
                    "size_vram_bytes": m.get("size_vram"),
                    "context_length": m.get("context_length"),
                    "expires_at": m.get("expires_at"),
                }
                for m in ps.get("models", [])
            ]
        except Exception as exc:
            report["ps_error"] = f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        report["discovery_error"] = f"{type(exc).__name__}: {exc}"
        report["ok"] = False
        _emit(report, args.out)
        return 1

    if not args.skip_inference:
        with httpx.Client(base_url=base_url, timeout=httpx.Timeout(args.timeout)) as client:
            t0 = time.perf_counter()
            report["nonstream_openai"] = probe_nonstream_openai(client, args.model, args.prompt)
            report["stream_openai"] = probe_stream_openai(client, args.model, args.prompt)
            report["stream_native"] = probe_stream_native(client, args.model, args.prompt)
            report["inference_wall_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        report["conclusions"] = {
            "nonstream_openai_usage": report["nonstream_openai"].get("usage_reported"),
            "stream_openai_usage": report["stream_openai"].get("usage_reported"),
            "stream_openai_done_marker": report["stream_openai"].get("done_marker_seen"),
            "stream_native_usage": report["stream_native"].get("usage_reported"),
            "stream_native_timing": bool(report["stream_native"].get("timing")),
        }
    report["ok"] = True
    report["finished_at"] = utc_now()
    _emit(report, args.out)
    return 0


def _emit(report: dict[str, Any], out: str | None) -> None:
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
