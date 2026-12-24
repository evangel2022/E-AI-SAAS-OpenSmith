"""Offline pricing-semantics tests for v0.1.1 LOCAL_INFERENCE (no DB/network).

The database-backed API flow is covered by backend/tests/test_local_pricing.py
(run against opensmith_test_local); this file checks the pure pricing functions
and the bundled pricing.json without touching PostgreSQL.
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
    aggregate_cost_estimates,
    aggregate_cost_from_sums,
    clear_price_cache,
    estimate_run_cost,
    get_price_table,
    price_table_meta,
)

ROOT = Path(__file__).resolve().parents[3]
PRICING_JSON = ROOT / "backend" / "app" / "pricing.json"
NOW = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)
LOCAL_MODELS = ("qwen2.5:7b", "llama3.1:8b")


@pytest.fixture(autouse=True)
def _fresh_table():
    clear_price_cache()
    yield
    clear_price_cache()


def test_bundled_local_entries_marked_local_inference_and_have_no_cloud_prices():
    raw = json.loads(PRICING_JSON.read_text(encoding="utf-8"))
    assert raw["price_version"] == "opensmith-reference-2025-05-v1"
    local = {m["model"]: m for m in raw["models"] if m.get("local") is True}
    assert set(local) == set(LOCAL_MODELS)
    for model, entry in local.items():
        assert entry["provider"] == "ollama"
        assert entry["cost_type"] == "LOCAL_INFERENCE"
        assert entry["price_source"] == "Local Ollama inference — no cloud provider bill"
        assert entry["source_url"] is None
        assert entry["currency"] == "N/A"
        assert "LOCAL_INFERENCE" in entry["billing_note"]
        assert "no cloud provider bill" in entry["billing_note"]
        for key in ("input_price_per_million", "output_price_per_million", "cached_input_price_per_million"):
            assert key not in entry


@pytest.mark.parametrize("model", LOCAL_MODELS)
def test_local_model_run_estimate_is_unpriced_local_inference_never_zero(model):
    cost = estimate_run_cost(
        model,
        "ollama",
        {"input_tokens": 30, "output_tokens": 3, "cached_tokens": 29, "total_tokens": 33},
        now=NOW,
    )
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_LOCAL
    assert cost["estimated_cost"] is None
    assert "LOCAL_INFERENCE" in cost["reason"]
    assert "no cloud provider bill" in cost["reason"]
    assert "estimated_cost is null" in cost["reason"]
    assert cost["price_source"] == "Local Ollama inference — no cloud provider bill"
    assert cost["currency"] == "N/A"
    assert cost["source_url"] is None
    assert cost["pricing"] is None and cost["billable"] is None
    assert "LOCAL_INFERENCE" in cost["billing_note"]
    assert "never $0" in cost["billing_note"]
    assert cost["estimated_at"] == "2026-12-24T00:00:00Z"


def test_local_model_without_provider_or_usage_is_still_local_inference():
    no_provider = estimate_run_cost("qwen2.5:7b", None, {"input_tokens": 1, "output_tokens": 1})
    assert no_provider["status"] == "unpriced"
    assert no_provider["cost_type"] == COST_TYPE_LOCAL
    assert no_provider["estimated_cost"] is None

    no_usage = estimate_run_cost("llama3.1:8b", "ollama", {})
    assert no_usage["status"] == "unpriced"
    assert no_usage["cost_type"] == COST_TYPE_LOCAL
    assert no_usage["estimated_cost"] is None
    assert "LOCAL_INFERENCE" in no_usage["reason"]
    assert "no token usage was reported" in no_usage["reason"]


def test_local_model_with_foreign_provider_is_not_local_and_not_priced():
    cost = estimate_run_cost("qwen2.5:7b", "openai", {"input_tokens": 100, "output_tokens": 100})
    assert cost["status"] == "unpriced"
    assert cost["cost_type"] == COST_TYPE_UNPRICED
    assert cost["estimated_cost"] is None
    assert "not in the bundled reference price table" in cost["reason"]


def test_reference_entries_still_estimate_and_are_reference_estimate():
    gpt = estimate_run_cost(
        "gpt-4o-mini",
        "openai",
        {"input_tokens": 1000, "output_tokens": 500, "cached_tokens": 200, "reasoning_tokens": 100},
        now=NOW,
    )
    assert gpt["status"] == "estimated"
    assert gpt["cost_type"] == COST_TYPE_REFERENCE
    assert gpt["estimated_cost"] == pytest.approx(0.000435)
    assert gpt["billable"] == {
        "uncached_input_tokens": 800,
        "cached_input_tokens": 200,
        "output_tokens": 500,
    }
    assert gpt["currency"] == "USD"
    assert gpt["price_version"] == "opensmith-reference-2025-05-v1"
    assert gpt["source_url"] == "https://openai.com/api/pricing/"
    assert gpt["pricing"] == {
        "input_price_per_million": 0.15,
        "output_price_per_million": 0.6,
        "cached_input_price_per_million": 0.075,
    }
    assert "billing_note" not in gpt

    # Tokens+fields: cached is a subset of input; reasoning a subset of output.
    assert gpt["estimated_cost"] == pytest.approx(
        (1000 - 200) * 0.15 / 1e6 + 200 * 0.075 / 1e6 + 500 * 0.6 / 1e6
    )


def test_mock_pricing_is_unchanged_and_labelled_reference_estimate():
    mock = estimate_run_cost("mock-llm-v1", "mock", {"input_tokens": 100, "output_tokens": 50}, now=NOW)
    assert mock["status"] == "estimated"
    assert mock["cost_type"] == COST_TYPE_REFERENCE
    assert mock["estimated_cost"] == pytest.approx(0.0002)
    assert "Synthetic demo rate" in mock["price_source"]
    assert "not a real provider price" in mock["price_source"]
    assert mock["source_url"] is None
    assert mock["currency"] == "USD"


def test_unknown_and_no_usage_are_unpriced_not_local():
    unknown = estimate_run_cost("totally-unknown", "acme", {"input_tokens": 10, "output_tokens": 10})
    assert unknown["status"] == "unpriced"
    assert unknown["cost_type"] == COST_TYPE_UNPRICED
    assert unknown["estimated_cost"] is None
    assert "not in the bundled reference price table" in unknown["reason"]

    missing = estimate_run_cost(
        "gpt-4o", "openai", {"input_tokens": 0, "output_tokens": 0}
    )
    assert missing["status"] == "unpriced"
    assert missing["cost_type"] == COST_TYPE_UNPRICED
    assert missing["estimated_cost"] is None
    assert "No token usage reported" in missing["reason"]

    no_model = estimate_run_cost(None, None, {})
    assert no_model["status"] == "unpriced"
    assert no_model["cost_type"] == COST_TYPE_UNPRICED
    assert no_model["estimated_cost"] is None


def test_mixed_aggregate_sums_only_reference_cost():
    local = estimate_run_cost("qwen2.5:7b", "ollama", {"input_tokens": 30, "output_tokens": 3}, now=NOW)
    ref = estimate_run_cost("gpt-4o-mini", "openai", {"input_tokens": 1000, "output_tokens": 500}, now=NOW)
    agg = aggregate_cost_estimates([local, ref], now=NOW)
    assert agg["status"] == "estimated"
    assert agg["cost_type"] == COST_TYPE_REFERENCE
    assert agg["estimated_cost"] == pytest.approx(0.00045)
    assert agg["priced_run_count"] == 1 and agg["unpriced_run_count"] == 1
    assert agg["local_run_count"] == 1
    assert "LOCAL_INFERENCE" in agg["billing_note"]


def test_local_only_precomputed_aggregate_is_local_inference():
    local = estimate_run_cost("llama3.1:8b", "ollama", {"input_tokens": 30, "output_tokens": 3}, now=NOW)
    agg = aggregate_cost_estimates([local], now=NOW)
    assert agg["status"] == "unpriced"
    assert agg["cost_type"] == COST_TYPE_LOCAL
    assert agg["estimated_cost"] is None
    assert "LOCAL_INFERENCE" in agg["reason"]
    assert agg["local_run_count"] == 1


def test_db_style_aggregate_of_unpriced_runs_explains_local_inference():
    # queries.py passes counts only, so the aggregate is UNPRICED but the
    # reason names LOCAL_INFERENCE runs as excluded from cloud cost.
    agg = aggregate_cost_from_sums(
        priced_run_count=0, unpriced_run_count=2, estimated_cost_sum=0, now=NOW
    )
    assert agg["status"] == "unpriced"
    assert agg["cost_type"] == COST_TYPE_UNPRICED
    assert agg["estimated_cost"] is None
    assert "No priced runs" in agg["reason"]
    assert "LOCAL_INFERENCE" in agg["reason"]


def test_price_table_meta_lists_local_entries_with_null_prices():
    meta = price_table_meta()
    by_model = {m["model"]: m for m in meta["models"]}
    for model in LOCAL_MODELS:
        assert by_model[model]["provider"] == "ollama"
        assert by_model[model]["local"] is True
        assert by_model[model]["cost_type"] == COST_TYPE_LOCAL
        assert by_model[model]["input_price_per_million"] is None
        assert by_model[model]["output_price_per_million"] is None
        assert by_model[model]["cached_input_price_per_million"] is None
        assert by_model[model]["currency"] == "N/A"
        assert by_model[model]["price_source"] == "Local Ollama inference — no cloud provider bill"
    assert by_model["gpt-4o-mini"]["input_price_per_million"] == 0.15
    assert by_model["mock-llm-v1"]["cost_type"] == COST_TYPE_REFERENCE
    assert meta["cost_types"] == [COST_TYPE_REFERENCE, COST_TYPE_LOCAL, COST_TYPE_UNPRICED]


def test_table_lookup_does_not_borrow_local_rate_for_other_provider():
    table = get_price_table()
    assert ("ollama", "qwen2.5:7b") in table.by_provider_model
    assert ("ollama", "llama3.1:8b") in table.by_provider_model
    assert ("openai", "qwen2.5:7b") not in table.by_provider_model
    assert table.by_provider_model[("ollama", "qwen2.5:7b")].is_local is True
