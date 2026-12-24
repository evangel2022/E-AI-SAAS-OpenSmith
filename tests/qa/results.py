"""Tiny result recorder for QA scripts -> JSON + console lines."""
from __future__ import annotations

import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from common import ARTIFACTS, utcnow, write_artifact


class Recorder:
    def __init__(self, suite: str, verbose: bool = True):
        self.suite = suite
        self.verbose = verbose
        self.items: list[dict[str, Any]] = []
        self.started_at = utcnow().isoformat()
        self.t0 = time.perf_counter()
        self.extra: dict[str, Any] = {}

    def add(self, cid: str, desc: str, status: str, evidence: str = "", elapsed_ms: float | None = None) -> None:
        item = {
            "id": cid,
            "desc": desc,
            "status": status,
            "evidence": evidence,
            "elapsed_ms": round(elapsed_ms, 1) if elapsed_ms is not None else None,
        }
        self.items.append(item)
        if self.verbose:
            mark = {"PASS": "PASS", "FAIL": "FAIL", "NOT_RUN": "SKIP", "INFO": "INFO"}.get(status, status)
            print(f"[{mark}] {cid}: {desc}" + (f" | {evidence[:500]}" if evidence else ""), flush=True)

    @contextmanager
    def case(self, cid: str, desc: str) -> Iterator[list[str]]:
        ev: list[str] = []
        t0 = time.perf_counter()
        try:
            yield ev
            self.add(cid, desc, "PASS", " ; ".join(ev), (time.perf_counter() - t0) * 1000)
        except AssertionError as e:
            self.add(cid, desc, "FAIL", (str(e) + (" ; " + " ; ".join(ev) if ev else "")), (time.perf_counter() - t0) * 1000)
        except Exception as e:  # noqa: BLE001
            tb = traceback.format_exc(limit=3).replace("\n", " | ")
            self.add(cid, desc, "ERROR", f"{type(e).__name__}: {e} ; " + tb[:500] + (" ; " + " ; ".join(ev) if ev else ""), (time.perf_counter() - t0) * 1000)

    def info(self, cid: str, desc: str, evidence: str = "") -> None:
        self.add(cid, desc, "INFO", evidence, None)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in self.items:
            out[it["status"]] = out.get(it["status"], 0) + 1
        return out

    def save(self, name: str | None = None) -> Path:
        data = {
            "suite": self.suite,
            "started_at": self.started_at,
            "finished_at": utcnow().isoformat(),
            "duration_s": round(time.perf_counter() - self.t0, 2),
            "counts": self.counts(),
            **self.extra,
            "items": self.items,
        }
        path = write_artifact(name or f"{self.suite}.json", data)
        print(f"\n== {self.suite}: {self.counts()} | duration {data['duration_s']}s -> {path}", flush=True)
        return path
