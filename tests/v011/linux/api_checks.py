#!/usr/bin/env python3
"""HTTP-level checks for the v0.1.1 Linux/WSL deployment (Python 3.8 stdlib only).

Used by tests/v011/linux/linux_validation.sh, running inside WSL Ubuntu-20.04
against the isolated project `opensmith-v011-linux`:
  web 127.0.0.1:29180 / api 127.0.0.1:29100 / postgres 127.0.0.1:55436

Subcommands:
  create   bootstrap admin, login, create project + API key, ingest a real
           batch trace (2 runs) + feedback via HTTP, optionally an OTLP/JSON
           span, wait for the worker to persist, save non-secret state
  mutate   delete the project's data and ingest an intruder project (so the
           stack state differs from the backup)
  verify   after restore/restart: login, project/trace/runs restored, intruder
           gone, API key replay works, /ready ok, Web page 200; write JSON evidence

Secrets (admin password, API key) live only in ignored .tmp/v011-linux-*.json
and are never written to artifacts/.
"""
from __future__ import annotations

import argparse
import gzip
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ARTIFACTS = ROOT / "artifacts" / "v0.1.1" / "linux"
STATE = ARTIFACTS / "state.json"
MUTATE = ARTIFACTS / "mutate.json"
RUNTIME = ROOT / ".tmp" / "v011-linux-runtime.json"
ADMIN = ROOT / ".tmp" / "v011-linux-admin.json"
API = os.environ.get("OPENSMITH_LINUX_API", "http://127.0.0.1:29100/api/v1")
WEB = os.environ.get("OPENSMITH_LINUX_WEB", "http://127.0.0.1:29180")
STABLE = ["organizations", "users", "memberships", "workspaces", "projects", "api_keys",
          "threads", "traces", "runs", "feedback", "ingestion_jobs", "ingestion_batches"]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path: Path, obj, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def fail(msg: str, code: int = 1) -> None:
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(code)


def check(cond, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


class Client:
    def __init__(self, base: str = API):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def cookie(self, name: str):
        for c in self.jar:
            if c.name == name:
                return c.value
        return None

    def request(self, method: str, path: str, body=None, headers=None, timeout: float = 30.0, base: str = None):
        url = path if path.startswith("http") else (base or self.base) + "/" + path.lstrip("/")
        h = {"Accept": "application/json", "User-Agent": "opensmith-v011-linux-qa"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            tok = self.cookie("opensmith_csrf")
            if tok:
                h["X-CSRF-Token"] = tok
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, data=data, headers=h, method=method.upper())
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, dict((k.lower(), v) for k, v in resp.headers.items()), resp.read(), resp.geturl()
        except urllib.error.HTTPError as exc:
            return exc.code, dict((k.lower(), v) for k, v in exc.headers.items()), exc.read(), url

    def json(self, method: str, path: str, body=None, **kw):
        status, headers, raw, url = self.request(method, path, body=body, **kw)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = raw.decode("utf-8", "replace")
        return status, parsed


def wait_ready(timeout: float = 150.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            status, _, raw, _ = Client().request("GET", "/ready", timeout=5)
            if status == 200:
                body = json.loads(raw.decode("utf-8"))
                if body.get("status") == "ok":
                    return body
            last = "%s %s" % (status, raw[:120])
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(1.5)
    fail("API not ready within %ss: %s" % (timeout, last))


def load_admin():
    if ADMIN.exists():
        data = read_json(ADMIN, {})
    else:
        data = None
    if not data:
        data = {"email": "v011-linux-admin@opensmith.test", "password": "OsmLinux!" + uuid.uuid4().hex[:20],
                "name": "Linux QA Admin", "organization_name": "OpenSmith v0.1.1 Linux QA"}
        write_json(ADMIN, data, private=True)
    return data


def login(admin, client=None):
    c = client or Client()
    status, body = c.json("POST", "/auth/login", {"email": admin["email"], "password": admin["password"]})
    check(status == 200, "login failed: %s %s" % (status, str(body)[:200]))
    check(c.cookie("opensmith_csrf") and c.cookie("opensmith_session"), "login did not set session/CSRF cookies")
    return c


def bearer(method: str, path: str, key: str, body=None, raw: bytes = None, content_type: str = "application/json"):
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    req = urllib.request.Request(
        API + "/" + path.lstrip("/"), data=data, method=method.upper(),
        headers={"Authorization": "Bearer " + key, "Accept": "application/json",
                 "Content-Type": content_type, "User-Agent": "opensmith-v011-linux-qa"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(text)
        except Exception:
            return exc.code, text


def build_batch(project_name: str, suffix: str):
    trace_id = uuid.uuid4().hex
    root_id = uuid.uuid4().hex
    child_id = uuid.uuid4().hex
    thread_id = str(uuid.uuid4())
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    batch = {"data_format_version": "1", "batch_id": str(uuid.uuid4()), "events": [
        {"op": "create", "event_id": str(uuid.uuid4()), "run": {
            "id": root_id, "trace_id": trace_id, "thread_id": thread_id, "name": "linux.qa.root." + suffix,
            "run_type": "agent", "status": "running", "start_time": ts,
            "inputs": {"question": "linux deployment validation " + project_name},
            "metadata": {"source": "tests/v011/linux"}, "tags": ["linux-qa"]}},
        {"op": "create", "event_id": str(uuid.uuid4()), "run": {
            "id": child_id, "trace_id": trace_id, "parent_run_id": root_id, "thread_id": thread_id,
            "name": "linux.qa.llm." + suffix, "run_type": "llm", "status": "running", "start_time": ts,
            "model": "linux-qa-model", "provider": "linux-qa-provider",
            "token_usage": {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100},
            "inputs": {"prompt": "hello from linux"}, "metadata": {"source": "tests/v011/linux"}}},
        {"op": "end", "event_id": str(uuid.uuid4()), "run_id": child_id, "end": {
            "status": "succeeded", "end_time": ts, "outputs": {"text": "linux restored marker " + project_name}}},
        {"op": "end", "event_id": str(uuid.uuid4()), "run_id": root_id, "end": {
            "status": "succeeded", "end_time": ts, "outputs": {"answer": "done", "runs": 2}}},
    ]}
    return {"batch": batch, "trace_id": trace_id, "root_id": root_id, "child_id": child_id, "thread_id": thread_id}


def wait_trace(client: Client, project_id: str, trace_id: str, timeout: float = 90.0, runs: int = 2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body = client.json("GET", "/traces/%s?project_id=%s" % (trace_id, project_id))
        if status == 200 and isinstance(body, dict):
            rs = body.get("runs") or []
            if len(rs) >= runs and all(r.get("status") in ("succeeded", "failed", "cancelled", "interrupted") for r in rs):
                return body
        time.sleep(1)
    fail("trace %s did not settle with %d runs in %ss" % (trace_id, runs, timeout))


def otlp_json(trace_id: str, span_id: str, service: str = "opensmith-v011-linux-qa"):
    start = int(time.time() * 1_000_000_000)
    payload = {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
        "scopeSpans": [{"scope": {"name": "v011-linux-qa", "version": "0.1.1"}, "spans": [{
            "traceId": trace_id, "spanId": span_id, "name": "linux.qa.otlp.agent", "kind": 1,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 50_000_000),
            "attributes": [
                {"key": "openinference.span.kind", "value": {"stringValue": "AGENT"}},
                {"key": "input.value", "value": {"stringValue": "otlp http/json linux validation"}},
            ],
            "status": {"code": 1},
        }]}],
    }]}
    return payload


def cmd_create(args) -> int:
    admin = load_admin()
    c = Client()
    status, meta = c.json("GET", "/meta")
    check(status == 200 and meta.get("version") == "0.1.1", "GET /meta failed: %s %s" % (status, meta))
    if meta.get("bootstrap_required"):
        status, body = c.json("POST", "/auth/bootstrap", {
            "email": admin["email"], "name": admin["name"], "password": admin["password"],
            "organization_name": admin["organization_name"]})
        check(status in (200, 201), "bootstrap failed: %s %s" % (status, str(body)[:200]))
    c = login(admin)
    status, me = c.json("GET", "/auth/me")
    check(status == 200, "GET /auth/me failed: %s" % status)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    status, body = c.json("POST", "/projects", {"name": "v011-linux-qa-" + stamp, "description": "Linux/WSL deployment validation"})
    check(status in (200, 201), "project create failed: %s %s" % (status, str(body)[:200]))
    project = body["project"]
    pid = project["id"]
    status, body = c.json("POST", "/projects/%s/api-keys" % pid, {"name": "linux-qa-" + stamp, "scopes": ["ingest"]})
    check(status in (200, 201), "API key create failed: %s %s" % (status, str(body)[:200]))
    key = body["key"]
    key_meta = body["api_key"]

    built = build_batch(project["name"], stamp.lower())
    status, body = bearer("POST", "/runs/batch", key, built["batch"])
    check(status == 202, "batch ingestion failed: %s %s" % (status, str(body)[:300]))
    trace = wait_trace(c, pid, built["trace_id"])

    fb_status, fb_body = c.json("POST", "/feedback", {
        "project_id": pid, "run_id": built["root_id"], "key": "quality", "score": 0.9,
        "comment": "linux deployment validation", "source": "user"})
    check(fb_status in (200, 201), "feedback create failed: %s %s" % (fb_status, str(fb_body)[:200]))

    # --- optional OTLP/HTTP JSON span (real OTLP mapping, no SDK) ---------------
    otlp = {"attempted": True}
    try:
        otlp_trace = uuid.uuid4().hex
        otlp_span = uuid.uuid4().hex[:16]
        status, body = bearer("POST", "/otlp/v1/traces", key, otlp_json(otlp_trace, otlp_span))
        otlp.update({"http": status, "response": body if isinstance(body, dict) else str(body)[:300]})
        if status in (200, 202):
            ot = wait_trace(c, pid, otlp_trace, timeout=60, runs=1)
            otlp.update({"trace_id": otlp_trace, "persisted": True, "runs": [r["name"] for r in ot["runs"]],
                         "run_count": len(ot["runs"])})
        else:
            otlp.update({"persisted": False, "note": "OTLP/HTTP JSON rejected; HTTP batch ingestion above is the required real ingest path"})
    except Exception as exc:  # noqa: BLE001
        otlp.update({"persisted": False, "error": str(exc)[:300]})

    state = {
        "created_utc": now(), "base_urls": {"api": API, "web": WEB},
        "admin_email": admin["email"], "project_id": pid, "project_name": project["name"], "project_slug": project["slug"],
        "api_key_id": key_meta["id"], "api_key_prefix": key_meta.get("prefix"), "thread_id": built["thread_id"],
        "trace_id": built["trace_id"], "root_run_id": built["root_id"], "child_run_id": built["child_id"],
        "batch_id": built["batch"]["batch_id"], "feedback_id": (fb_body.get("feedback") or {}).get("id"),
        "otlp": otlp,
    }
    write_json(STATE, state)
    write_json(RUNTIME, {"api_key": key, "batch_body": built["batch"]}, private=True)
    print(json.dumps({"event": "create", "project_id": pid, "trace_id": built["trace_id"], "runs": [r["name"] for r in trace["runs"]],
                      "feedback_id": state["feedback_id"], "otlp": otlp}, indent=2))
    return 0


def _load():
    state = read_json(STATE, None)
    runtime = read_json(RUNTIME, None)
    admin = load_admin()
    if not state or not runtime:
        fail("state/runtime missing; run create first")
    return state, runtime, admin


def cmd_mutate(args) -> int:
    state, runtime, admin = _load()
    c = login(admin)
    pid, slug = state["project_id"], state["project_slug"]
    status, body = c.json("DELETE", "/projects/%s/data?confirm=%s" % (pid, slug))
    check(status in (200, 202), "delete project data failed: %s %s" % (status, str(body)[:200]))
    deadline = time.time() + 60
    while time.time() < deadline:
        st, _ = c.json("GET", "/traces/%s?project_id=%s" % (state["trace_id"], pid))
        if st == 404:
            break
        time.sleep(0.5)
    check(st == 404, "trace still readable after delete")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    status, body = c.json("POST", "/projects", {"name": "v011-linux-intruder-" + stamp, "description": "post-backup mutation"})
    check(status in (200, 201), "intruder project create failed: %s" % status)
    extra = body["project"]
    status, body = c.json("POST", "/projects/%s/api-keys" % extra["id"], {"name": "linux-intruder-" + stamp, "scopes": ["ingest"]})
    check(status in (200, 201), "intruder key create failed: %s" % status)
    ekey = body["key"]
    built = build_batch(extra["name"], "intruder-" + stamp.lower())
    status, body = bearer("POST", "/runs/batch", ekey, built["batch"])
    check(status == 202, "intruder ingestion failed: %s %s" % (status, str(body)[:200]))
    wait_trace(c, extra["id"], built["trace_id"])
    info = {"mutation": "delete project data + ingest intruder project", "intruder_project_id": extra["id"],
            "intruder_trace_id": built["trace_id"], "deleted_trace_http": 404, "mutated_utc": now()}
    write_json(MUTATE, info)
    print(json.dumps(info, indent=2))
    return 0


def cmd_verify(args) -> int:
    state, runtime, admin = _load()
    ready = wait_ready()
    c = login(admin)
    status, me = c.json("GET", "/auth/me")
    check(status == 200, "admin session after restore failed: %s" % status)
    status, body = c.json("GET", "/projects")
    check(status == 200, "GET /projects failed: %s" % status)
    projects = body.get("items", [])
    ids = set(p["id"] for p in projects)
    check(state["project_id"] in ids, "restored project missing after restore")
    mut = read_json(MUTATE, {}) or {}
    intruder = mut.get("intruder_project_id")
    if intruder:
        check(intruder not in ids, "post-backup intruder project survived restore")
    status, body = c.json("GET", "/traces/%s?project_id=%s" % (state["trace_id"], state["project_id"]))
    check(status == 200, "restored trace not readable: %s %s" % (status, str(body)[:150]))
    runs = dict((r["id"], r) for r in (body.get("runs") or []))
    check(state["root_run_id"] in runs and state["child_run_id"] in runs, "restored runs missing: %s" % list(runs))
    check(runs[state["child_run_id"]].get("status") == "succeeded", "child run not restored as succeeded")
    check("linux restored marker" in json.dumps(runs[state["child_run_id"]].get("outputs") or {}), "child outputs not restored")
    check(runs[state["child_run_id"]].get("parent_run_id") == state["root_run_id"], "parent linkage not restored")

    # restored API key must authenticates; replay the same batch -> 202 replayed=true, no new rows
    status, body = bearer("POST", "/runs/batch", runtime["api_key"], runtime["batch_body"])
    replayed = body.get("replayed") if isinstance(body, dict) else None
    check(status == 202 and replayed is True, "restored API key replay failed: %s %s" % (status, str(body)[:200]))

    # Web SPA served over the Linux-deployed stack
    req = urllib.request.Request(WEB + "/", headers={"User-Agent": "opensmith-v011-linux-qa"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", "replace")
        web_status = resp.status
    check(web_status == 200 and "OpenSmith" in html, "Web page not served by Linux stack")

    result = {
        "label": args.label, "checked_utc": now(),
        "ready": ready, "admin_login_ok": True, "project_restored": True,
        "intruder_project_absent": bool(intruder) if intruder else None,
        "trace_id": state["trace_id"], "runs_restored": sorted(runs),
        "child_status": runs[state["child_run_id"]].get("status"),
        "api_key_replay_http": status, "api_key_replay_replayed": replayed,
        "web_http": web_status, "web_bytes": len(html),
    }
    if isinstance(state.get("otlp"), dict) and state["otlp"].get("persisted"):
        try:
            st, ot = c.json("GET", "/traces/%s?project_id=%s" % (state["otlp"]["trace_id"], state["project_id"]))
            result["otlp_trace_restored"] = st == 200
        except Exception:
            result["otlp_trace_restored"] = False
    out = ARTIFACTS / ("verify-%s.json" % args.label)
    write_json(out, result)
    print(json.dumps(result, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create").set_defaults(func=cmd_create)
    sub.add_parser("mutate").set_defaults(func=cmd_mutate)
    p = sub.add_parser("verify")
    p.add_argument("--label", default="restored")
    p.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    try:
        return args.func(args)
    except AssertionError as exc:
        fail(str(exc), 1)
    except Exception as exc:  # noqa: BLE001
        fail("%s: %s" % (type(exc).__name__, exc), 1)


if __name__ == "__main__":
    sys.exit(main())
