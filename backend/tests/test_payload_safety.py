"""Payload safety: redaction, inline media omission, truncation, limits, logs."""

from __future__ import annotations

import json
import logging

from conftest import new_run_ids, run_payload

REDACTED = "[REDACTED]"


def prose(n: int) -> str:
    """Long natural-language text (contains punctuation, so it is not a base64 blob)."""

    return ("The quick brown fox jumps over the lazy dog. " * (n // 45 + 1))[:n]


def create(admin, api_key, body):
    return admin.client.post("/api/v1/runs", headers=api_key["headers"], json=body)


def patch(admin, api_key, run_id, body):
    return admin.client.patch(f"/api/v1/runs/{run_id}", headers=api_key["headers"], json=body)


def end(admin, api_key, run_id, body):
    return admin.client.post(f"/api/v1/runs/{run_id}/end", headers=api_key["headers"], json=body)


def get_run(admin, project, run_id):
    return admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}").json()["run"]


def test_recursive_sensitive_key_redaction(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    body = run_payload(
        run_id,
        trace_id,
        inputs={
            "prompt": "hello",
            "password": "hunter2",
            "nested": {"api_key": "sk-123", "safe": "visible", "myPassword": "camel"},
            "list": [{"Authorization": "Bearer abc"}, {"ok": True}],
            "user_password": "x",
            "x-api-key": "y",
        },
        outputs={"access_token": "t", "normal": 1, "client_secret": "cs"},
        error={"message": "boom", "stack": "trace", "secret": "s", "code": "E1"},
        metadata={
            "Cookie": "sid=abc",
            "set-cookie": "a=b",
            "refresh_token": "r",
            "id_token": "i",
            "session_token": "sess",
            "auth_token": "auth",
            "private_key": "pk",
            "credit_card": "4111",
            "card_number": "4111",
            "cvv": "123",
            "ssn": "000-00-0000",
            "keep": "yes",
            "token_usage": {"input_tokens": 5},
            "total_tokens": 5,
        },
        events=[
            {"event_id": "e1", "name": "step", "attributes": {"authorization": "Bearer z", "safe": "ok", "token_usage": {"input_tokens": 3}}}
        ],
    )
    resp = create(admin, api_key, body)
    assert resp.status_code == 202, resp.text
    drain()
    run = get_run(admin, project, run_id)
    inp = run["inputs"]
    assert inp["prompt"] == "hello"
    assert inp["password"] == REDACTED
    assert inp["nested"] == {"api_key": REDACTED, "safe": "visible", "myPassword": REDACTED}
    assert inp["list"] == [{"Authorization": REDACTED}, {"ok": True}]
    assert inp["user_password"] == REDACTED and inp["x-api-key"] == REDACTED
    assert run["outputs"] == {"access_token": REDACTED, "normal": 1, "client_secret": REDACTED}
    assert run["error"] == {"message": "boom", "stack": "trace", "secret": REDACTED, "code": "E1"}
    meta = run["metadata"]
    for key in ("Cookie", "set-cookie", "refresh_token", "id_token", "session_token", "auth_token", "private_key", "credit_card", "card_number", "cvv", "ssn"):
        assert meta[key] == REDACTED, key
    assert meta["keep"] == "yes"
    # Token-usage keys are never redacted.
    assert meta["token_usage"] == {"input_tokens": 5}
    assert meta["total_tokens"] == 5
    assert run["events"][0]["attributes"] == {"authorization": REDACTED, "safe": "ok", "token_usage": {"input_tokens": 3}}

    # The raw secret values must not exist in the persisted run row either.
    from app.db import SessionLocal
    from sqlalchemy import select
    from app.models import Run

    with SessionLocal() as s:
        row = s.execute(select(Run).where(Run.id == run_id)).scalar_one()
        dumped = json.dumps(
            {
                "inputs": row.inputs,
                "outputs": row.outputs,
                "error": row.error,
                "metadata": row.metadata_,
                "events": row.events,
            }
        )
        for secret in ("hunter2", "sk-123", "Bearer abc", "Bearer z", "sid=abc", "4111", "000-00-0000"):
            assert secret not in dumped, secret


def test_redaction_applies_on_update_and_end(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(admin, api_key, run_payload(run_id, trace_id))
    drain()
    patch(admin, api_key, run_id, {"metadata": {"api_key": "late-secret", "ok": 1}})
    drain()
    end(admin, api_key, run_id, {"outputs": {"password": "end-secret", "visible": True}})
    drain()
    run = get_run(admin, project, run_id)
    assert run["metadata"] == {"api_key": REDACTED, "ok": 1}
    assert run["outputs"] == {"password": REDACTED, "visible": True}


def test_custom_redact_keys_setting(admin, project, api_key, drain, override_settings):
    override_settings(redact_keys="employee_id, my_custom_secret")
    run_id, trace_id = new_run_ids()
    create(
        admin,
        api_key,
        run_payload(run_id, trace_id, inputs={"employee_id": "E-1", "my_custom_secret": "s", "name": "keep"}),
    )
    drain()
    run = get_run(admin, project, run_id)
    assert run["inputs"] == {"employee_id": REDACTED, "my_custom_secret": REDACTED, "name": "keep"}


def test_token_usage_fields_are_not_redacted(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        admin,
        api_key,
        run_payload(
            run_id,
            trace_id,
            status="succeeded",
            model="gpt-4o-mini",
            provider="openai",
            token_usage={"input_tokens": 10, "output_tokens": 5, "cached_tokens": 2},
        ),
    )
    drain()
    run = get_run(admin, project, run_id)
    assert run["token_usage"]["input_tokens"] == 10
    assert run["token_usage"]["output_tokens"] == 5
    assert run["token_usage"]["total_tokens"] == 15
    assert run["cost_estimate"]["status"] == "estimated"


def test_inline_media_is_omitted_with_marker(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    data_uri = "data:image/png;base64," + "A" * 200
    b64_blob = "B" * 5000
    create(
        admin,
        api_key,
        run_payload(
            run_id,
            trace_id,
            inputs={
                "image": data_uri,
                "blob": b64_blob,
                "short_b64": "A" * 100,
                "text": "hello world",
                "text_uri": "data:text/plain,hello world",
            },
        ),
    )
    drain()
    run = get_run(admin, project, run_id)
    inp = run["inputs"]
    assert inp["image"] == {
        "$omitted_media": True,
        "source": "data_uri",
        "mime_type": "image/png",
        "estimated_bytes": 150,
    }
    assert inp["blob"] == {
        "$omitted_media": True,
        "source": "base64",
        "mime_type": "application/octet-stream",
        "estimated_bytes": 3750,
    }
    assert inp["short_b64"] == "A" * 100  # short strings untouched
    assert inp["text"] == "hello world"
    assert inp["text_uri"]["$omitted_media"] is True
    assert inp["text_uri"]["mime_type"] == "text/plain"
    # Raw base64 must not be stored.
    dumped = json.dumps(inp)
    assert "A" * 200 not in dumped and "B" * 5000 not in dumped


def test_long_strings_truncated_with_marker(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(
        admin,
        api_key,
        run_payload(
            run_id,
            trace_id,
            inputs={"long": prose(70_000)},
            metadata={"long_meta": prose(66_000)},
            events=[{"event_id": "e", "name": "evt", "attributes": {"long_attr": prose(66_000)}}],
        ),
    )
    drain()
    run = get_run(admin, project, run_id)
    long_out = run["inputs"]["long"]
    assert long_out.startswith(prose(70_000)[:65_536])
    assert long_out.endswith("[truncated: 4464 characters omitted]")
    assert len(long_out) == 65_536 + len("[truncated: 4464 characters omitted]")
    assert run["metadata"]["long_meta"].endswith("[truncated: 464 characters omitted]")
    assert run["events"][0]["attributes"]["long_attr"].endswith("[truncated: 464 characters omitted]")


def test_strings_at_or_below_limit_are_not_truncated(admin, project, api_key, drain, override_settings):
    override_settings(max_string_chars=1000)
    run_id, trace_id = new_run_ids()
    create(
        admin,
        api_key,
        run_payload(run_id, trace_id, inputs={"exact": "y" * 1000, "long": "x" * 1200}),
    )
    drain()
    run = get_run(admin, project, run_id)
    assert run["inputs"]["exact"] == "y" * 1000  # exactly at the limit: untouched
    assert run["inputs"]["long"] == "x" * 1000 + "[truncated: 200 characters omitted]"


def test_truncation_applies_on_update_outputs_and_error_stack(admin, project, api_key, drain):
    run_id, trace_id = new_run_ids()
    create(admin, api_key, run_payload(run_id, trace_id))
    drain()
    patch(admin, api_key, run_id, {"outputs": {"text": prose(66_000)}, "error": {"message": "e", "stack": prose(66_000)}})
    drain()
    run = get_run(admin, project, run_id)
    assert run["outputs"]["text"] == prose(66_000)[:65_536] + "[truncated: 464 characters omitted]"
    assert run["error"]["stack"] == prose(66_000)[:65_536] + "[truncated: 464 characters omitted]"


def test_feedback_metadata_redacted_and_comment_truncated(admin, project, api_key, drain, override_settings):
    run_id, trace_id = new_run_ids()
    create(admin, api_key, run_payload(run_id, trace_id, status="succeeded"))
    drain()
    override_settings(max_string_chars=500)
    resp = admin.client.post(
        "/api/v1/feedback",
        headers=api_key["headers"],
        json={
            "run_id": run_id,
            "score": 1,
            "comment": "c" * 900,
            "metadata": {"password": "pw", "safe": 1},
        },
    )
    assert resp.status_code == 201, resp.text
    fb = resp.json()["feedback"]
    assert fb["metadata"] == {"password": REDACTED, "safe": 1}
    assert fb["comment"].endswith("[truncated: 400 characters omitted]")
    assert len(fb["comment"]) == 500 + len("[truncated: 400 characters omitted]")


def test_feedback_body_limit_64kib(admin, project, api_key):
    resp = admin.client.post(
        "/api/v1/feedback",
        headers={**api_key["headers"], "Content-Type": "application/json"},
        content=json.dumps({"run_id": "run-12345678", "comment": "x" * 70_000}).encode(),
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "payload_too_large"


def test_errors_do_not_echo_secrets_or_payload_values(admin, project, api_key):
    secret = "super-secret-value-xyz"
    resp = create(
        admin,
        api_key,
        {
            "name": "x",
            "run_type": "bogus",
            "password": secret,
            "inputs": {"api_key": secret},
            "trace_id": secret,
        },
    )
    assert resp.status_code == 422
    assert secret not in resp.text
    # Invalid credentials never echo the password or key.
    bad_login = admin.client.post(
        "/api/v1/auth/login", json={"email": "admin@example.com", "password": "wrong-" + secret}
    )
    assert bad_login.status_code == 401
    assert secret not in bad_login.text
    bad_key = admin.client.post(
        "/api/v1/runs",
        headers={"Authorization": "Bearer osm_live_" + secret},
        json={"name": "x", "run_type": "agent"},
    )
    assert bad_key.status_code == 401
    assert secret not in bad_key.text
    # Error responses never echo API keys or passwords.
    me = admin.client.get("/api/v1/auth/me")
    assert api_key["key"] not in me.text
    assert admin.password not in me.text


def test_logs_do_not_contain_secrets_or_payloads(admin, project, api_key, drain, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "log-secret-payload-value-abc"
    run_id, trace_id = new_run_ids()
    create(admin, api_key, run_payload(run_id, trace_id, inputs={"password": secret, "text": secret}))
    drain()
    end(admin, api_key, run_id, {"outputs": {"token": secret}})
    drain()
    admin.client.get(f"/api/v1/traces?project_id={project['id']}&search={secret}")
    # Exclude the httpx *client* library's URL log (that's the test client, not
    # our server); the server's own structured access log omits query strings
    # and uvicorn's access log is disabled in the image (--no-access-log).
    logs = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("httpx")
    )
    assert secret not in logs
    assert api_key["key"] not in logs
    assert "osm_live_" not in logs
    assert admin.password not in logs
    assert "opensmith_session" not in logs
    # Our own access log really ran, and logged the path without the query.
    assert "path=/api/v1/traces" in logs
    assert "search=" not in logs
