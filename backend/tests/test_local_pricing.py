"""v0.1.1 — LOCAL_INFERENCE cost semantics and backward-compatible pricing.

Covers:
* bundled local Ollama entries (qwen2.5:7b, llama3.1:8b) are LOCAL_INFERENCE,
  status unpriced, estimated_cost null (never $0), with a clear LOCAL_INFERENCE
  reason and no cloud price fields;
* reference entries (OpenAI + synthetic mock) keep their exact existing
  estimates, attribution, statuses and cost_type=REFERENCE_ESTIMATE;
* unknown models / missing usage remain UNPRICED;
* local runs never contribute to estimated_cost, priced_run_count or the
  dashboard cost sum, while non-local pricing counts stay unchanged;
* API → Worker → PostgreSQL → trace aggregate → dashboard flow.

Run against the dedicated local-model test DB:
    $env:TEST_DATABASE_URL='postgresql+psycopg://opensmith:opensmith_test_password@127.0.0.1:55432/opensmith_test_local'
    backend/.venv/Scripts/python.exe -m pytest backend/tests/test_local_pricing.py -q
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.pricing import (
    COST_TYPE_LOCAL,
    COST_TYPE_REFERENCE,
    COST_TYPE_UNPRICED,
    LOCAL_BASIS,
    aggregate_cost_estimates,
    aggregate_cost_from_sums,
    clear_price_cache,
    estimate_run_cost,
    get_price_table,
    price_table_meta,
)
from conftest import new_run_ids, run_payload

PRICING_JSON = Path(__file__).resolve().parents[1] / "app" / "pricing.json"
FIXED_NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
USAGE = {"input_tokens": 30, "output_tokens": 3, "cached_tokens": 29, "total_tokens": 33}


# ---------------------------------------------------------------------------
# Bundled table metadata
# ---------------------------------------------------------------------------


def test_bundled_local_entries_are_marked_local_without_cloud_prices():
    raw = json.loads(PRICING_JSON.read_text(encoding="utf-8"))
    # The reference price version stays unchanged for v0.1.0 compatibility.
    assert raw["price_version"] == "opensmith-reference-2025-05-v1"
    local = {m["model"]: m for m in raw["models"] if m.get("cost_type") == "LOCAL_INFERENCE"}
    assert set(local) == {"qwen2.5:7b", "llama3.1:8b"}
    for model, entry in local.items():
        assert entry["provider"] == "ollama"
        assert entry["local"] is True
        assert entry["price_source"] == "Local Ollama inference — no cloud provider bill"
        assert entry["source_url"] is None
        assert entry["currency"] == "N/A"
        assert "LOCAL_INFERENCE" in entry["billing_note"]
        assert "no cloud provider bill" in entry["billing_note"]
        # Local entries carry no cloud unit prices at all.
        for price_key in (
            "input_price_per_million",
            "output_price_per_million",
            "cached_input_price_per_million",
        ):
            assert price_key not in entry, f"{model} must not carry a cloud unit price"
    # Reference entries are untouched.
    refs = {m["model"]: m for m in raw["models"] if not m.get("local")}
    assert refs["gpt-4o-mini"]["input_price_per_million"] == 0.15
    assert refs["gpt-4o-mini"]["output_price_per_million"] == 0.6
    assert refs["mock-llm-v1"]["price_source"].startswith("Synthetic demo rate")


def test_price_table_meta_exposes_cost_type_and_null_local_prices():
    meta = price_table_meta()
    assert meta["price_version"] == "opensmith-reference-2025-05-v1"
    assert meta["currency"] == "USD"
    assert "LOCAL_INFERENCE" in meta["cost_types"]
    by_model = {m["model"]: m for m in meta["models"]}
    for model in ("qwen2.5:7b", "llama3.1:8b"):
        m = by_model[model]
        assert m["provider"] == "ollama"
        assert m["local"] is True
        assert m["cost_type"] == COST_TYPE_LOCAL
        assert m["input_price_per_million"] is None
        assert m["output_price_per_million"] is None
        assert m["cached_input_price_per_million"] is None
        assert m["price_source"] == "Local Ollama inference — no cloud provider bill"
        assert "LOCAL_INFERENCE" in m["billing_note"]
    assert by_model["gpt-4o-mini"]["input_price_per_million"] == 0.15
    assert by_model["mock-llm-v1"]["cost_type"] == COST_TYPE_REFERENCE
    assert by_model["mock-llm-v1"]["local"] is False


def test_price_entries_loaded_with_cost_type():
    table = get_price_table()
    qwen = table.by_provider_model[("ollama", "qwen2.5:7b")]
    llama = table.by_provider_model[("ollama", "llama3.1:8b")]
    assert qwen.cost_type == COST_TYPE_LOCAL and qwen.is_local
    assert llama.cost_type == COST_TYPE_LOCAL and llama.is_local
    assert qwen.price_source == "Local Ollama inference — no cloud provider bill"
    # Local entries never fall back to another provider's rate by model alone.
    assert table.by_model["qwen2.5:7b"] == [qwen]
    ref = table.by_provider_model[("openai", "gpt-4o-mini")]
    assert ref.cost_type == COST_TYPE_REFERENCE and not ref.is_local


# ---------------------------------------------------------------------------
# Per-run cost_estimate semantics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model", ["qwen2.5:7b", "llama3.1:8b"])
def test_local_models_are_local_inference_unpriced_never_zero(model):
    cost = estimate_run_cost(model, "ollama", USAGE, now=FIXED_NOW)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None  # never 0 / 0.0
    assert "LOCAL_INFERENCE" in cost["reason"]
    assert "no cloud provider bill" in cost["reason"]
    assert "estimated_cost is null" in cost["reason"]
    assert cost["price_source"] == "Local Ollama inference — no cloud provider bill"
    assert cost["source_url"] is None
    assert cost["currency"] == "N/A"
    assert cost["pricing"] is None
    assert cost["billable"] is None
    assert cost["basis"] == LOCAL_BASIS
    assert "LOCAL_INFERENCE" in cost["billing_note"]
    assert "never $0" in cost["billing_note"]
    assert cost["estimated_at"] == "2026-01-02T03:04:05Z"
    assert cost["price_version"] == "opensmith-reference-2025-05-v1"


def test_local_without_provider_is_still_local_inference():
    cost = estimate_run_cost("qwen2.5:7b", None, USAGE)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None
    assert "ollama" in cost["reason"]
    assert cost["price_source"] == "Local Ollama inference — no cloud provider bill"


def test_local_is_case_insensitive():
    cost = estimate_run_cost("Qwen2.5:7B", "Ollama", USAGE)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None


@pytest.mark.parametrize("model", ["qwen2.5:7b", "llama3.1:8b"])
def test_local_without_usage_still_local_inference(model):
    cost = estimate_run_cost(model, "ollama", None)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None
    assert "LOCAL_INFERENCE" in cost["reason"]
    assert "no token usage was reported" in cost["reason"]


def test_local_model_with_foreign_provider_is_unpriced_not_local():
    # An explicit non-Ollama provider must not borrow the local entry.
    cost = estimate_run_cost("qwen2.5:7b", "openai", USAGE)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_UNPRICED
    assert cost["estimated_cost"] is None
    assert "not in the bundled reference price table" in cost["reason"]
    assert cost["price_source"] == "OpenSmith bundled reference rates — not a vendor bill"


def test_reference_priced_entry_unchanged():
    cost = estimate_run_cost(
        "gpt-4o-mini",
        "openai",
        {"input_tokens": 1000, "output_tokens": 500, "cached_tokens": 200, "reasoning_tokens": 100},
        now=FIXED_NOW,
    )
    # 800 uncached * 0.15 + 200 cached * 0.075 + 500 output * 0.60 = 0.000435
    assert cost["status"] == "estimated"
    assert cost["cost_type"] == COST_TYPE_REFERENCE
    assert cost["estimated_cost"] == pytest.approx(0.000435)
    assert cost["billable"] == {
        "uncached_input_tokens": 800,
        "cached_input_tokens": 200,
        "output_tokens": 500,
    }
    assert cost["pricing"] == {
        "input_price_per_million": 0.15,
        "output_price_per_million": 0.6,
        "cached_input_price_per_million": 0.075,
    }
    assert cost["price_source"] == (
        "OpenAI published standard-tier API list price (reference; not a vendor bill)"
    )
    assert cost["source_url"] == "https://openai.com/api/pricing/"
    assert cost["currency"] == "USD"
    assert cost["reason"] is None
    assert "billing_note" not in cost  # only local entries carry a billing note
    assert cost["basis"] == "reported tokens × bundled reference unit prices; estimate only"


def test_mock_entry_unchanged_and_labelled_reference_estimate():
    cost = estimate_run_cost(
        "mock-llm-v1", "mock", {"input_tokens": 100, "output_tokens": 50}, now=FIXED_NOW
    )
    assert cost["status"] == "estimated"
    assert cost["cost_type"] == COST_TYPE_REFERENCE
    assert cost["estimated_cost"] == pytest.approx(0.0002)
    assert "Synthetic demo rate" in cost["price_source"]
    assert "not a real provider price" in cost["price_source"]
    assert cost["source_url"] is None
    assert cost["currency"] == "USD"


def test_tokens_and_cost_fields_are_consistent_for_reference():
    cost = estimate_run_cost(
        "gpt-4o",
        "openai",
        {"input_tokens": 1000, "output_tokens": 1000},
        now=FIXED_NOW,
    )
    assert cost["estimated_cost"] == pytest.approx(1000 * 2.5 / 1e6 + 1000 * 10.0 / 1e6)
    assert cost["billable"] == {
        "uncached_input_tokens": 1000,
        "cached_input_tokens": 0,
        "output_tokens": 1000,
    }
    # cached_tokens larger than input is clamped to input, never negative cost.
    clamped = estimate_run_cost(
        "gpt-4o-mini",
        "openai",
        {"input_tokens": 100, "output_tokens": 0, "cached_tokens": 9999},
        now=FIXED_NOW,
    )
    assert clamped["billable"] == {
        "uncached_input_tokens": 0,
        "cached_input_tokens": 100,
        "output_tokens": 0,
    }
    assert clamped["estimated_cost"] == pytest.approx(100 * 0.075 / 1e6)


def test_known_reference_model_without_usage_is_unpriced_not_reference_estimate():
    cost = estimate_run_cost("gpt-4o", "openai", {}, now=FIXED_NOW)
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_UNPRICED
    assert cost["estimated_cost"] is None
    assert "No token usage reported" in cost["reason"]
    # Attribution of the matched reference entry is preserved for diagnostics.
    assert cost["source_url"] == "https://openai.com/api/pricing/"


def test_unknown_and_missing_model_are_unpriced():
    unknown = estimate_run_cost("totally-unknown-model", "acme", USAGE, now=FIXED_NOW)
    assert unknown["status"] == "unpriced"
    assert unknown["cost_type"] == COST_TYPE_UNPRICED
    assert unknown["estimated_cost"] is None
    assert "not in the bundled reference price table" in unknown["reason"]

    no_model = estimate_run_cost(None, "openai", USAGE, now=FIXED_NOW)
    assert no_model["status"] == "unpriced"
    assert no_model["cost_type"] == COST_TYPE_UNPRICED
    assert no_model["estimated_cost"] is None
    assert "No model reported" in no_model["reason"]


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


def test_aggregate_priced_sums_are_reference_estimates():
    agg = aggregate_cost_from_sums(
        priced_run_count=2,
        unpriced_run_count=3,
        estimated_cost_sum=0.000435,
        uncached_input_tokens=800,
        cached_input_tokens=200,
        output_tokens=500,
        now=FIXED_NOW,
    )
    assert agg["status"] == "estimated"
    assert agg["cost_type"] == COST_TYPE_REFERENCE
    assert agg["estimated_cost"] == pytest.approx(0.000435)
    assert agg["priced_run_count"] == 2
    assert agg["unpriced_run_count"] == 3
    assert "not a vendor bill" in agg["billing_note"]
    assert "LOCAL_INFERENCE" in agg["billing_note"]
    assert agg["basis"] == "reported tokens × bundled reference unit prices; estimate only"


def test_aggregate_db_style_local_only_is_unpriced_with_local_reason():
    # SQL-backed aggregates (queries.py) supply only counts; they cannot tell
    # local-only unpriced runs apart from unknown-model unpriced runs.
    agg = aggregate_cost_from_sums(
        priced_run_count=0, unpriced_run_count=2, estimated_cost_sum=0, now=FIXED_NOW
    )
    assert agg["status"] == "unpriced"
    assert agg["cost_type"] == COST_TYPE_UNPRICED
    assert agg["estimated_cost"] is None
    assert "No priced runs" in agg["reason"]
    assert "LOCAL_INFERENCE" in agg["reason"]
    assert agg["priced_run_count"] == 0 and agg["unpriced_run_count"] == 2


def test_aggregate_precomputed_local_only_is_local_inference():
    local_cost = estimate_run_cost("qwen2.5:7b", "ollama", USAGE, now=FIXED_NOW)
    agg = aggregate_cost_estimates([local_cost], now=FIXED_NOW)
    assert agg["status"] == "unpriced"
    assert agg["cost_type"] == COST_TYPE_LOCAL
    assert agg["estimated_cost"] is None
    assert "LOCAL_INFERENCE" in agg["reason"]
    assert agg["local_run_count"] == 1
    assert agg["unpriced_run_count"] == 1 and agg["priced_run_count"] == 0


def test_aggregate_mixed_local_and_reference_excludes_local_cost():
    local_cost = estimate_run_cost("qwen2.5:7b", "ollama", USAGE, now=FIXED_NOW)
    ref_cost = estimate_run_cost(
        "gpt-4o-mini", "openai", {"input_tokens": 1000, "output_tokens": 500}, now=FIXED_NOW
    )
    agg = aggregate_cost_estimates([local_cost, ref_cost], now=FIXED_NOW)
    assert agg["status"] == "estimated"
    assert agg["cost_type"] == COST_TYPE_REFERENCE
    # Only the OpenAI run contributes: 1000*0.15 + 500*0.6 = 0.00045.
    assert agg["estimated_cost"] == pytest.approx(0.00045)
    assert agg["priced_run_count"] == 1
    assert agg["unpriced_run_count"] == 1
    assert agg["billable"] == {
        "uncached_input_tokens": 1000,
        "cached_input_tokens": 0,
        "output_tokens": 500,
    }
    assert agg["local_run_count"] == 1


def test_aggregate_no_runs_is_unpriced():
    agg = aggregate_cost_from_sums(priced_run_count=0, unpriced_run_count=0, estimated_cost_sum=0)
    assert agg["status"] == "unpriced"
    assert agg["cost_type"] == COST_TYPE_UNPRICED
    assert agg["estimated_cost"] is None
    assert "No runs with reported usage/model" in agg["reason"]


# ---------------------------------------------------------------------------
# API → Worker → PostgreSQL → trace aggregate → dashboard
# ---------------------------------------------------------------------------


def _create(api_key, body, admin):
    resp = admin.client.post("/api/v1/runs", headers=api_key["headers"], json=body)
    assert resp.status_code == 202, resp.text
    return resp.json()


def _get_run(admin, project, run_id):
    resp = admin.client.get(f"/api/v1/runs/{run_id}?project_id={project['id']}")
    assert resp.status_code == 200, resp.text
    return resp.json()["run"]


def _trace_summary(admin, project, trace_id):
    resp = admin.client.get(f"/api/v1/traces/{trace_id}?project_id={project['id']}")
    assert resp.status_code == 200, resp.text
    return resp.json()["trace"]


def _dashboard(admin, project):
    resp = admin.client.get(f"/api/v1/dashboard?project_id={project['id']}&range=all")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _local_run_body(api_key, *, model="qwen2.5:7b", trace_id=None, name="llm.local.chat"):
    run_id, new_trace_id = new_run_ids()
    trace_id = trace_id or new_trace_id
    return run_payload(
        run_id,
        trace_id,
        name=name,
        run_type="llm",
        status="succeeded",
        model=model,
        provider="ollama",
        token_usage={
            "input_tokens": 30,
            "output_tokens": 3,
            "total_tokens": 33,
            "cached_tokens": 29,
            "reasoning_tokens": 0,
        },
        metadata={
            "token_usage_source": "provider_reported",
            "simulated": False,
            "local_inference": True,
        },
        tags=["local", "ollama", "real-inference"],
        inputs={"messages": [{"role": "user", "content": "Reply with exactly one word: pong"}]},
        outputs={"text": "Pong"},
    )


def test_api_local_run_is_local_inference_unpriced_and_not_cloud_billed(
    admin, project, api_key, drain
):
    body = _local_run_body(api_key)
    _create(api_key, body, admin)
    assert drain()["succeeded"] == 1

    run = _get_run(admin, project, body["id"])
    assert run["status"] == "succeeded"
    assert run["model"] == "qwen2.5:7b" and run["provider"] == "ollama"
    assert run["token_usage"] == {
        "input_tokens": 30,
        "output_tokens": 3,
        "total_tokens": 33,
        "cached_tokens": 29,
        "reasoning_tokens": 0,
    }
    assert run["metadata"]["token_usage_source"] == "provider_reported"
    cost = run["cost_estimate"]
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None
    assert cost["price_source"] == "Local Ollama inference — no cloud provider bill"
    assert "LOCAL_INFERENCE" in cost["reason"]
    assert cost["pricing"] is None and cost["billable"] is None
    assert cost["currency"] == "N/A"

    # Trace aggregate: no priced runs; local run is unpriced and excluded.
    trace = _trace_summary(admin, project, body["trace_id"])
    assert trace["models"] == ["qwen2.5:7b"]
    assert trace["run_count"] == 1
    assert trace["token_usage"]["total_tokens"] == 33
    tc = trace["cost_estimate"]
    assert tc["status"] == "unpriced"
    assert tc["estimated_cost"] is None
    assert tc["priced_run_count"] == 0 and tc["unpriced_run_count"] == 1
    assert "No priced runs" in tc["reason"] and "LOCAL_INFERENCE" in tc["reason"]

    # Dashboard: local run raises run/trace/model counts and token totals,
    # never the cloud cost sum or priced count.
    dash = _dashboard(admin, project)
    m = dash["metrics"]
    assert m["trace_count"] == 1 and m["run_count"] == 1
    assert m["priced_run_count"] == 0
    assert m["unpriced_run_count"] == 1
    assert m["estimated_cost_usd"] == 0.0
    assert m["total_tokens"] == 33
    model_row = next(x for x in dash["models"] if x["model"] == "qwen2.5:7b")
    assert model_row == {
        "model": "qwen2.5:7b",
        "provider": "ollama",
        "run_count": 1,
        "total_tokens": 33,
        "estimated_cost_usd": 0.0,
        "unpriced_run_count": 1,
    }
    recent = next(r for r in dash["recent_runs"] if r["id"] == body["id"])
    assert recent["cost_estimate"]["cost_type"] == COST_TYPE_LOCAL
    assert recent["cost_estimate"]["estimated_cost"] is None


def test_api_llama_local_run_also_local_inference(admin, project, api_key, drain):
    body = _local_run_body(api_key, model="llama3.1:8b", name="llm.local.llama")
    _create(api_key, body, admin)
    assert drain()["succeeded"] == 1
    run = _get_run(admin, project, body["id"])
    assert run["model"] == "llama3.1:8b" and run["provider"] == "ollama"
    cost = run["cost_estimate"]
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None
    assert "llama3.1:8b" in cost["reason"]


def test_api_reference_and_mock_counts_and_cost_sum_stay_valid_with_local(
    admin, project, api_key, drain
):
    local_body = _local_run_body(api_key)
    ref_run_id, ref_trace_id = new_run_ids()
    ref_body = run_payload(
        ref_run_id,
        ref_trace_id,
        name="llm.reference",
        run_type="llm",
        status="succeeded",
        model="gpt-4o-mini",
        provider="openai",
        token_usage={
            "input_tokens": 1000,
            "output_tokens": 500,
            "cached_tokens": 200,
            "reasoning_tokens": 100,
        },
    )
    mock_run_id, mock_trace_id = new_run_ids()
    mock_body = run_payload(
        mock_run_id,
        mock_trace_id,
        name="llm.mock",
        run_type="llm",
        status="succeeded",
        model="mock-llm-v1",
        provider="mock",
        token_usage={"input_tokens": 100, "output_tokens": 50},
    )
    for body in (local_body, ref_body, mock_body):
        _create(api_key, body, admin)
    assert drain()["succeeded"] == 3

    local_cost = _get_run(admin, project, local_body["id"])["cost_estimate"]
    ref_cost = _get_run(admin, project, ref_run_id)["cost_estimate"]
    mock_cost = _get_run(admin, project, mock_run_id)["cost_estimate"]

    assert local_cost["status"] == "unpriced" and local_cost["cost_type"] == COST_TYPE_LOCAL
    assert local_cost["estimated_cost"] is None
    assert ref_cost["status"] == "estimated" and ref_cost["cost_type"] == COST_TYPE_REFERENCE
    assert ref_cost["estimated_cost"] == pytest.approx(0.000435)
    assert mock_cost["status"] == "estimated" and mock_cost["cost_type"] == COST_TYPE_REFERENCE
    assert mock_cost["estimated_cost"] == pytest.approx(0.0002)
    assert "Synthetic demo rate" in mock_cost["price_source"]

    dash = _dashboard(admin, project)
    m = dash["metrics"]
    assert m["run_count"] == 3 and m["trace_count"] == 3
    # Local run is NOT priced / NOT part of the cloud cost sum.
    assert m["priced_run_count"] == 2
    assert m["unpriced_run_count"] == 1
    assert m["estimated_cost_usd"] == pytest.approx(0.000435 + 0.0002)
    assert m["total_tokens"] == 33 + 1500 + 150

    by_model = {x["model"]: x for x in dash["models"]}
    assert by_model["qwen2.5:7b"]["estimated_cost_usd"] == 0.0
    assert by_model["qwen2.5:7b"]["unpriced_run_count"] == 1
    assert by_model["gpt-4o-mini"]["run_count"] == 1
    assert by_model["gpt-4o-mini"]["unpriced_run_count"] == 0
    assert by_model["gpt-4o-mini"]["estimated_cost_usd"] == pytest.approx(0.000435)
    assert by_model["mock-llm-v1"]["run_count"] == 1
    assert by_model["mock-llm-v1"]["unpriced_run_count"] == 0
    assert by_model["mock-llm-v1"]["estimated_cost_usd"] == pytest.approx(0.0002)

    # The local-only trace still explains why it is unpriced.
    local_trace = _trace_summary(admin, project, local_body["trace_id"])
    assert local_trace["cost_estimate"]["status"] == "unpriced"
    assert local_trace["cost_estimate"]["cost_type"] == COST_TYPE_UNPRICED
    assert "LOCAL_INFERENCE" in local_trace["cost_estimate"]["reason"]


def test_api_mixed_trace_sums_only_reference_cost(admin, project, api_key, drain):
    local_body = _local_run_body(api_key)
    # Add an OpenAI LLM run to the SAME trace as the local run.
    ref_run_id, _ = new_run_ids()
    ref_body = run_payload(
        ref_run_id,
        local_body["trace_id"],
        name="llm.reference.same_trace",
        run_type="llm",
        status="succeeded",
        model="gpt-4o-mini",
        provider="openai",
        token_usage={"input_tokens": 1000, "output_tokens": 500},
        parent_run_id=local_body["id"],
    )
    _create(api_key, local_body, admin)
    _create(api_key, ref_body, admin)
    assert drain()["succeeded"] == 2

    trace = _trace_summary(admin, project, local_body["trace_id"])
    assert trace["run_count"] == 2
    assert trace["models"] == ["gpt-4o-mini", "qwen2.5:7b"]
    cost = trace["cost_estimate"]
    assert cost["status"] == "estimated"
    assert cost["cost_type"] == COST_TYPE_REFERENCE
    # Only the reference run: 1000*0.15 + 500*0.6 = 0.00045.
    assert cost["estimated_cost"] == pytest.approx(0.00045)
    assert cost["priced_run_count"] == 1
    assert cost["unpriced_run_count"] == 1
    assert cost["billable"] == {
        "uncached_input_tokens": 1000,
        "cached_input_tokens": 0,
        "output_tokens": 500,
    }
    assert "LOCAL_INFERENCE" in cost["billing_note"]
