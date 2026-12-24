"""Projects, API key lifecycle, organisation roles, instance-admin users, isolation."""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta

from sqlalchemy import select

from app.models import ApiKey, Organization, User
from app.security import hash_api_key, verify_password
from app.timeutil import utcnow
from conftest import login, new_run_ids, run_payload


def create_key(admin, project_id, name="Key"):
    return admin.client.post(f"/api/v1/projects/{project_id}/api-keys", json={"name": name})


def key_list(client, project_id):
    return client.get(f"/api/v1/projects/{project_id}/api-keys")


# ---------------------------------------------------------------------------
# Project CRUD
# ---------------------------------------------------------------------------


def test_project_crud(admin):
    resp = admin.client.post(
        "/api/v1/projects",
        json={"name": "Support Copilot", "description": "Helps customers", "retention_days": 30},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert set(body) == {"project"}
    p = body["project"]
    assert set(p) == {
        "id",
        "workspace_id",
        "name",
        "slug",
        "description",
        "status",
        "retention_days",
        "created_at",
        "updated_at",
    }
    assert p["name"] == "Support Copilot" and p["slug"] == "support-copilot"
    assert p["description"] == "Helps customers" and p["retention_days"] == 30
    assert p["status"] == "active" and p["workspace_id"] == admin.workspace["id"]
    pid = p["id"]

    listed = admin.client.get("/api/v1/projects").json()
    assert [i["id"] for i in listed["items"]] == [pid]

    got = admin.client.get(f"/api/v1/projects/{pid}")
    assert got.status_code == 200 and got.json() == {"project": p}

    updated = admin.client.patch(f"/api/v1/projects/{pid}", json={"name": "Renamed", "description": "d"})
    assert updated.status_code == 200
    up = updated.json()["project"]
    assert up["name"] == "Renamed" and up["description"] == "d"
    assert up["slug"] == "support-copilot"  # slug is immutable

    # Partial updates: each field individually, retention_days may be cleared.
    assert admin.client.patch(f"/api/v1/projects/{pid}", json={"retention_days": 3650}).json()["project"]["retention_days"] == 3650
    assert admin.client.patch(f"/api/v1/projects/{pid}", json={"retention_days": None}).json()["project"]["retention_days"] is None
    archived = admin.client.patch(f"/api/v1/projects/{pid}", json={"status": "archived"}).json()["project"]
    assert archived["status"] == "archived" and archived["name"] == "Renamed"
    assert admin.client.patch(f"/api/v1/projects/{pid}", json={"status": "active"}).json()["project"]["status"] == "active"


def test_project_validation(admin):
    bad = [
        ({"name": ""}, "name"),
        ({"name": "x" * 121}, "name"),
        ({"name": "ok", "retention_days": 0}, "retention_days"),
        ({"name": "ok", "retention_days": 3651}, "retention_days"),
        ({"name": "ok", "slug": "Bad Slug!"}, "slug"),
        ({"name": "ok", "slug": "x" * 61}, "slug"),
    ]
    for body, field in bad:
        resp = admin.client.post("/api/v1/projects", json=body)
        assert resp.status_code == 422, (body, resp.text)
        assert resp.json()["error"]["code"] == "validation_error"
        assert field in resp.json()["error"]["fields"], (body, resp.json())
    pid = admin.client.post("/api/v1/projects", json={"name": "Valid"}).json()["project"]["id"]
    for body, field in (
        ({"name": None}, "name"),
        ({"description": None}, "description"),
        ({"status": None}, "status"),
        ({"status": "deleted"}, "status"),
        ({"retention_days": 0}, "retention_days"),
        ({"retention_days": 3651}, "retention_days"),
    ):
        resp = admin.client.patch(f"/api/v1/projects/{pid}", json=body)
        assert resp.status_code == 422, (body, resp.text)
        assert field in resp.json()["error"]["fields"], (body, resp.json())


def test_project_slug_generation_and_uniqueness(admin):
    a = admin.client.post("/api/v1/projects", json={"name": "My Project"}).json()["project"]
    b = admin.client.post("/api/v1/projects", json={"name": "My Project"}).json()["project"]
    assert a["slug"] == "my-project"
    assert b["slug"] == "my-project-2"
    c = admin.client.post("/api/v1/projects", json={"name": "Custom", "slug": "custom-slug"}).json()["project"]
    assert c["slug"] == "custom-slug"
    dup = admin.client.post("/api/v1/projects", json={"name": "Other", "slug": "custom-slug"})
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "slug_taken"
    # Non-ASCII names still produce a usable slug.
    d = admin.client.post("/api/v1/projects", json={"name": "支持助手"}).json()["project"]
    assert d["slug"] == "project"
    e = admin.client.post("/api/v1/projects", json={"name": "支持助手"}).json()["project"]
    assert e["slug"] == "project-2"


def test_unknown_project_is_404_envelope(admin):
    for path in (
        f"/api/v1/projects/{uuid.uuid4()}",
        f"/api/v1/projects/not-a-uuid",
        f"/api/v1/projects/{uuid.uuid4()}/api-keys",
        f"/api/v1/projects/{uuid.uuid4()}/export",
    ):
        resp = admin.client.get(path)
        assert resp.status_code == 404, path
        assert resp.json()["error"]["code"] == "project_not_found", path


# ---------------------------------------------------------------------------
# Member role (read-only) vs owner/admin
# ---------------------------------------------------------------------------


def test_member_can_read_but_cannot_write(admin, project, member):
    c = member["client"]
    pid = project["id"]
    assert c.get("/api/v1/projects").status_code == 200
    assert [p["id"] for p in c.get("/api/v1/projects").json()["items"]] == [pid]
    assert c.get(f"/api/v1/projects/{pid}").status_code == 200
    assert c.get(f"/api/v1/projects/{pid}/export").status_code == 200
    assert c.get(f"/api/v1/traces?project_id={pid}").status_code == 200
    assert c.get(f"/api/v1/threads?project_id={pid}").status_code == 200
    assert c.get(f"/api/v1/dashboard?project_id={pid}").status_code == 200
    assert c.get("/api/v1/feedback").status_code == 200

    # Writes are forbidden for members (403, they can see the project).
    cases = [
        ("post", "/api/v1/projects", {"name": "Nope"}),
        ("patch", f"/api/v1/projects/{pid}", {"name": "Nope"}),
        ("post", f"/api/v1/projects/{pid}/api-keys", {"name": "Nope"}),
        ("delete", f"/api/v1/projects/{pid}/api-keys/{uuid.uuid4()}", None),
        ("post", f"/api/v1/projects/{pid}/api-keys/{uuid.uuid4()}/rotate", {}),
        ("delete", f"/api/v1/projects/{pid}/data?confirm={project['slug']}", None),
    ]
    for method, path, body in cases:
        resp = c.request(method, path, json=body) if body is not None else c.request(method, path)
        assert resp.status_code == 403, (method, path, resp.text)
        assert resp.json()["error"]["code"] == "forbidden", (method, path)
    # Members cannot list or manage API keys.
    assert key_list(c, pid).status_code == 403


def test_member_can_submit_user_feedback(admin, project, api_key, member, drain):
    run_id, trace_id = new_run_ids()
    admin.client.post("/api/v1/runs", headers=api_key["headers"], json=run_payload(run_id, trace_id, status="succeeded"))
    drain()
    resp = member["client"].post(
        "/api/v1/feedback",
        json={"run_id": run_id, "project_id": project["id"], "score": 1, "comment": "nice"},
    )
    assert resp.status_code == 201, resp.text
    fb = resp.json()["feedback"]
    assert fb["source"] == "user"
    assert fb["created_by_user_id"] == member["user"]["id"]
    assert fb["created_by_label"] == member["user"]["name"]
    # Members cannot delete feedback.
    d = member["client"].delete(f"/api/v1/feedback/{fb['id']}?project_id={project['id']}")
    assert d.status_code == 403 and d.json()["error"]["code"] == "forbidden"


def test_csrf_required_for_project_and_key_mutations(admin, project, client_factory):
    other = client_factory()
    login(other)
    del other.headers["X-CSRF-Token"]
    assert other.post("/api/v1/projects", json={"name": "x"}).status_code == 403
    assert other.patch(f"/api/v1/projects/{project['id']}", json={"name": "x"}).status_code == 403
    assert other.post(f"/api/v1/projects/{project['id']}/api-keys", json={"name": "x"}).status_code == 403
    assert other.patch("/api/v1/organizations/" + admin.org_id, json={"name": "x"}).status_code == 403
    assert other.post("/api/v1/admin/users", json={"email": "a@b.co", "name": "A", "password": "long-enough-123"}).status_code == 403


# ---------------------------------------------------------------------------
# API key lifecycle
# ---------------------------------------------------------------------------


def test_api_key_create_one_time_reveal_and_storage(admin, project, db):
    resp = create_key(admin, project["id"], "Production agent")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"api_key", "key"}
    full = body["key"]
    meta = body["api_key"]
    assert full.startswith("osm_live_") and len(full) > 40
    assert meta["prefix"] == "osm_live_" + full[len("osm_live_"): len("osm_live_") + 8]
    assert meta["last4"] == full[-4:]
    assert meta["name"] == "Production agent"
    assert meta["scopes"] == ["ingest"]
    assert meta["status"] == "active"
    assert meta["rotated_from_id"] is None
    assert meta["last_used_at"] is None and meta["revoked_at"] is None
    assert set(meta) == {
        "id",
        "project_id",
        "name",
        "prefix",
        "last4",
        "scopes",
        "status",
        "rotated_from_id",
        "created_at",
        "last_used_at",
        "revoked_at",
    }
    assert full not in str(meta)  # full key never in metadata

    # DB stores only SHA-256(key), plus prefix/last4.
    row = db.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(meta["id"]))).scalar_one()
    assert row.key_hash == hashlib.sha256(full.encode()).hexdigest() == hash_api_key(full)
    assert row.key_hash != full and full not in row.key_hash
    assert row.prefix == meta["prefix"] and row.last4 == meta["last4"]
    assert row.created_by_user_id == uuid.UUID(admin.user["id"])

    # List never reveals the key or its hash, and returns newest first.
    listed = key_list(admin.client, project["id"]).json()
    assert [k["id"] for k in listed["items"]] == [meta["id"]]
    assert full not in str(listed) and row.key_hash not in str(listed)
    assert "key_hash" not in listed["items"][0]

    # The key authenticates ingestion.
    r = admin.client.post(
        "/api/v1/runs",
        headers={"Authorization": f"Bearer {full}"},
        json={"name": "x", "run_type": "agent"},
    )
    assert r.status_code == 202


def test_api_key_scopes_validation(admin, project):
    for scopes in ([], ["read"], ["ingest", "admin"], "ingest"):
        resp = admin.client.post(
            f"/api/v1/projects/{project['id']}/api-keys", json={"name": "k", "scopes": scopes}
        )
        assert resp.status_code == 422, (scopes, resp.text)
        assert "scopes" in resp.json()["error"]["fields"]
    for name in ("", "x" * 101):
        resp = admin.client.post(f"/api/v1/projects/{project['id']}/api-keys", json={"name": name})
        assert resp.status_code == 422 and "name" in resp.json()["error"]["fields"]
    resp = admin.client.post(
        f"/api/v1/projects/{project['id']}/api-keys", json={"name": "explicit", "scopes": ["ingest"]}
    )
    assert resp.status_code == 201


def test_api_key_rotate_revokes_old_and_returns_new_once(admin, project, api_key, db):
    old_id = api_key["api_key"]["id"]
    old_full = api_key["key"]
    resp = admin.client.post(
        f"/api/v1/projects/{project['id']}/api-keys/{old_id}/rotate", json={"name": "Rotated name"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"api_key", "key", "revoked_key_id"}
    assert body["revoked_key_id"] == old_id
    new_full = body["key"]
    new_meta = body["api_key"]
    assert new_full.startswith("osm_live_") and new_full != old_full
    assert new_meta["id"] != old_id
    assert new_meta["rotated_from_id"] == old_id
    assert new_meta["name"] == "Rotated name"
    assert new_meta["status"] == "active" and new_meta["revoked_at"] is None

    # Old key is revoked immediately.
    old_resp = admin.client.post(
        "/api/v1/runs", headers={"Authorization": f"Bearer {old_full}"}, json={"name": "x", "run_type": "agent"}
    )
    assert old_resp.status_code == 401 and old_resp.json()["error"]["code"] == "invalid_api_key"
    # New key works.
    new_resp = admin.client.post(
        "/api/v1/runs", headers={"Authorization": f"Bearer {new_full}"}, json={"name": "x", "run_type": "agent"}
    )
    assert new_resp.status_code == 202

    # List shows both, newest first, old revoked, no full keys.
    items = key_list(admin.client, project["id"]).json()["items"]
    assert [i["id"] for i in items] == [new_meta["id"], old_id]
    assert items[1]["status"] == "revoked" and items[1]["revoked_at"] is not None
    assert new_full not in str(items) and old_full not in str(items)
    # Last 4 / prefix rotated.
    assert new_meta["prefix"] != api_key["api_key"]["prefix"] or new_meta["last4"] != api_key["api_key"]["last4"]

    # Rotating the already-revoked key is a 409.
    again = admin.client.post(f"/api/v1/projects/{project['id']}/api-keys/{old_id}/rotate", json={})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "invalid_transition"


def test_api_key_revoke_is_idempotent_and_scoped_to_project(admin, project, api_key, make_project, make_key):
    key_id = api_key["api_key"]["id"]
    resp = admin.client.delete(f"/api/v1/projects/{project['id']}/api-keys/{key_id}")
    assert resp.status_code == 200 and resp.json()["api_key"]["status"] == "revoked"
    assert resp.json()["api_key"]["revoked_at"] is not None
    # Revoking again is idempotent and keeps the original revoked_at.
    revoked_at = resp.json()["api_key"]["revoked_at"]
    again = admin.client.delete(f"/api/v1/projects/{project['id']}/api-keys/{key_id}")
    assert again.status_code == 200
    assert again.json()["api_key"]["revoked_at"] == revoked_at

    # Missing key id / non-UUID / key from another project -> 404.
    assert admin.client.delete(f"/api/v1/projects/{project['id']}/api-keys/{uuid.uuid4()}").status_code == 404
    assert admin.client.delete(f"/api/v1/projects/{project['id']}/api-keys/not-a-uuid").status_code == 404
    other = make_project("Other Project")
    other_key = make_key(other["id"])
    cross = admin.client.delete(f"/api/v1/projects/{project['id']}/api-keys/{other_key['api_key']['id']}")
    assert cross.status_code == 404
    assert cross.json()["error"]["code"] == "api_key_not_found"
    # The other project's key was not revoked.
    assert key_list(admin.client, other["id"]).json()["items"][0]["status"] == "active"


def test_key_rotation_body_optional_and_rotate_requires_csrf(admin, project, api_key, client_factory):
    other = client_factory()
    login(other)
    del other.headers["X-CSRF-Token"]
    kid = api_key["api_key"]["id"]
    r = other.post(f"/api/v1/projects/{project['id']}/api-keys/{kid}/rotate", json={})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert other.delete(f"/api/v1/projects/{project['id']}/api-keys/{kid}").status_code == 403
    # No body at all is accepted for rotation (name defaults to the old name).
    r = admin.client.post(f"/api/v1/projects/{project['id']}/api-keys/{kid}/rotate")
    assert r.status_code == 200, r.text
    assert r.json()["api_key"]["name"] == api_key["api_key"]["name"]


# ---------------------------------------------------------------------------
# Organisations / members / instance-admin users
# ---------------------------------------------------------------------------


def test_org_members_and_rename(admin, member):
    org_id = admin.org_id
    resp = admin.client.get(f"/api/v1/organizations/{org_id}/members")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 2
    by_email = {i["email"]: i for i in items}
    assert by_email["admin@example.com"]["role"] == "owner"
    assert by_email["member@example.com"]["role"] == "member"
    assert set(items[0]) == {"user_id", "email", "name", "role", "joined_at"}
    assert all(i["joined_at"].endswith("Z") for i in items)

    # Members can read the member list.
    assert member["client"].get(f"/api/v1/organizations/{org_id}/members").status_code == 200

    # Only owner/admin can rename.
    denied = member["client"].patch(f"/api/v1/organizations/{org_id}", json={"name": "Hacked"})
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden"

    renamed = admin.client.patch(f"/api/v1/organizations/{org_id}", json={"name": "Acme Corp"})
    assert renamed.status_code == 200
    org = renamed.json()["organization"]
    assert set(org) == {"id", "name", "slug", "created_at", "updated_at"}
    assert org["name"] == "Acme Corp" and org["slug"] == "acme"
    me = admin.client.get("/api/v1/auth/me").json()
    assert me["memberships"][0]["organization_name"] == "Acme Corp"

    # Validation.
    assert admin.client.patch(f"/api/v1/organizations/{org_id}", json={"name": ""}).status_code == 422
    assert admin.client.patch(f"/api/v1/organizations/{org_id}", json={"name": "x" * 121}).status_code == 422
    assert admin.client.get(f"/api/v1/organizations/{uuid.uuid4()}/members").status_code == 404


def test_admin_user_creation_and_roles(admin, db, client_factory):
    resp = admin.client.post(
        "/api/v1/admin/users",
        json={"email": "new@example.com", "name": "New Admin", "password": "new-user-password-1", "role": "admin"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == {"user", "membership"}
    assert body["user"]["email"] == "new@example.com" and body["user"]["is_instance_admin"] is False
    assert body["membership"]["role"] == "admin"
    assert body["membership"]["organization_id"] == admin.org_id
    assert body["membership"]["user_id"] == body["user"]["id"]
    assert "password" not in body["user"]

    row = db.execute(select(User).where(User.email == "new@example.com")).scalar_one()
    assert verify_password("new-user-password-1", row.password_hash)
    assert row.is_instance_admin is False

    # The new admin can log in and write projects, but is not an instance admin.
    c = client_factory()
    login(c, "new@example.com", "new-user-password-1")
    assert c.post("/api/v1/projects", json={"name": "By Admin"}).status_code == 201
    assert c.post("/api/v1/admin/users", json={"email": "x@example.com", "name": "X", "password": "long-enough-123"}).status_code == 403

    # Role defaults to member.
    resp2 = admin.client.post(
        "/api/v1/admin/users",
        json={"email": "def@example.com", "name": "Default", "password": "default-password-1"},
    )
    assert resp2.status_code == 201 and resp2.json()["membership"]["role"] == "member"


def test_admin_user_validation_and_duplicates(admin):
    dup = admin.client.post(
        "/api/v1/admin/users",
        json={"email": "admin@example.com", "name": "Dup", "password": "long-enough-123"},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "email_taken" and "email" in dup.json()["error"]["fields"]

    bad = admin.client.post(
        "/api/v1/admin/users",
        json={"email": "bad-email", "name": "", "password": "short", "role": "superuser"},
    )
    assert bad.status_code == 422
    fields = bad.json()["error"]["fields"]
    assert "email" in fields and "name" in fields and "password" in fields and "role" in fields

    missing_org = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": "u@example.com",
            "name": "U",
            "password": "long-enough-123",
            "organization_id": str(uuid.uuid4()),
        },
    )
    assert missing_org.status_code == 404 and missing_org.json()["error"]["code"] == "organization_not_found"


def test_admin_token_is_not_a_project_member(admin, other_org, client_factory, db):
    """Instance admins can create users in any org but gain no project access."""

    # Admin is not a member of the other org: project is invisible (404, no leak).
    assert admin.client.get(f"/api/v1/projects/{other_org['project_id']}").status_code == 404
    listed = admin.client.get("/api/v1/projects").json()["items"]
    assert other_org["project_id"] not in [p["id"] for p in listed]
    assert admin.client.get(f"/api/v1/organizations/{other_org['organization_id']}/members").status_code == 404
    assert admin.client.patch(f"/api/v1/organizations/{other_org['organization_id']}", json={"name": "X"}).status_code == 404
    assert admin.client.get(f"/api/v1/traces?project_id={other_org['project_id']}").status_code == 404
    assert admin.client.get(f"/api/v1/dashboard?project_id={other_org['project_id']}").status_code == 404
    assert admin.client.get(f"/api/v1/projects/{other_org['project_id']}/export").status_code == 404
    assert admin.client.delete(f"/api/v1/projects/{other_org['project_id']}/data?confirm={other_org['slug']}").status_code == 404

    # Admin can still create a user + membership in that org (instance admin power).
    resp = admin.client.post(
        "/api/v1/admin/users",
        json={
            "email": "other@example.com",
            "name": "Other User",
            "password": "other-user-password-1",
            "role": "owner",
            "organization_id": other_org["organization_id"],
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["membership"]["organization_id"] == other_org["organization_id"]

    # The new user sees the other project; the admin still does not.
    c = client_factory()
    login(c, "other@example.com", "other-user-password-1")
    assert c.get(f"/api/v1/projects/{other_org['project_id']}").status_code == 200
    assert [p["id"] for p in c.get("/api/v1/projects").json()["items"]] == [other_org["project_id"]]
    assert admin.client.get(f"/api/v1/projects/{other_org['project_id']}").status_code == 404

    # A user in the admin's own org also cannot see the other project.
    m = admin.client.post(
        "/api/v1/admin/users",
        json={"email": "a-member@example.com", "name": "A Member", "password": "a-member-password-1"},
    )
    assert m.status_code == 201
    mc = client_factory()
    login(mc, "a-member@example.com", "a-member-password-1")
    assert mc.get(f"/api/v1/projects/{other_org['project_id']}").status_code == 404
    assert mc.get(f"/api/v1/traces/{'a' * 32}?project_id={other_org['project_id']}").status_code == 404
    assert mc.get(f"/api/v1/runs/{'a' * 32}?project_id={other_org['project_id']}").status_code == 404
    assert mc.get(f"/api/v1/threads/thread-1?project_id={other_org['project_id']}").status_code == 404
    assert mc.get(f"/api/v1/feedback?project_id={other_org['project_id']}").status_code == 404


def test_cross_project_isolation_for_keys_and_ids(admin, project, api_key, make_project, make_key, drain):
    """A key for project A cannot read/write/attach to project B's data."""

    p2 = make_project("Project B")
    key2 = make_key(p2["id"])
    run_a, trace_a = new_run_ids()
    run_b, trace_b = new_run_ids()
    admin.client.post("/api/v1/runs", headers=api_key["headers"], json=run_payload(run_a, trace_a, status="succeeded"))
    admin.client.post("/api/v1/runs", headers=key2["headers"], json=run_payload(run_b, trace_b, status="succeeded"))
    drain()

    # Run IDs are looked up within project_id only.
    assert admin.client.get(f"/api/v1/runs/{run_b}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/runs/{run_a}?project_id={p2['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/traces/{trace_b}?project_id={project['id']}").status_code == 404
    assert admin.client.get(f"/api/v1/traces/{trace_a}?project_id={p2['id']}").status_code == 404

    # Project A's key cannot update project B's run: accepted (eventual), but
    # the worker never applies it to B (missing run in A -> dead-letter).
    r = admin.client.patch(f"/api/v1/runs/{run_b}", headers=api_key["headers"], json={"outputs": {"hack": True}})
    assert r.status_code == 202
    base = utcnow() + timedelta(seconds=1)
    for i in range(4):
        drain(now=base + timedelta(seconds=i))
    run_b_after = admin.client.get(f"/api/v1/runs/{run_b}?project_id={p2['id']}").json()["run"]
    assert run_b_after["outputs"] == {}
    assert run_b_after["status"] == "succeeded"

    # Feedback targeting another project's run is rejected.
    fb = admin.client.post(
        "/api/v1/feedback",
        headers=api_key["headers"],
        json={"run_id": run_b, "score": 1},
    )
    assert fb.status_code == 404 and fb.json()["error"]["code"] == "run_not_found"
