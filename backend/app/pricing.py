"""Bundled reference cost estimation.

IMPORTANT: every value produced here is an *estimate* based on a small bundled
reference table, never a vendor bill.  Unknown models are ``unpriced`` with
``estimated_cost = null`` — never zero.  See docs/API.md §3.2 and
backend/README.md.

v0.1.1 — explicit ``cost_type`` semantics
-----------------------------------------
Every ``cost_estimate`` object now carries a ``cost_type``:

* ``REFERENCE_ESTIMATE`` — a priced reference entry (e.g. OpenAI list price,
  or the synthetic ``mock`` demo rate).  ``estimated_cost`` is a reference
  estimate, never a vendor bill.
* ``LOCAL_INFERENCE`` — a bundled local entry (``provider: ollama``,
  ``qwen2.5:7b`` / ``llama3.1:8b``).  Local inference is executed on the
  operator's own hardware and has no cloud provider bill.  Such runs are
  ``status: unpriced`` with ``estimated_cost: null`` (never ``$0``), carry
  ``price_source: "Local Ollama inference — no cloud provider bill"`` and a
  ``billing_note``, and never contribute to ``estimated_cost`` sums or the
  dashboard's priced-run count.
* ``UNPRICED`` — unknown model/provider, missing token usage, or an
  aggregate with no priced runs.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import get_settings
from .timeutil import iso, utcnow

COST_BASIS = "reported tokens × bundled reference unit prices; estimate only"
COST_CURRENCY = "USD"
COST_TYPE_REFERENCE = "REFERENCE_ESTIMATE"
COST_TYPE_LOCAL = "LOCAL_INFERENCE"
COST_TYPE_UNPRICED = "UNPRICED"
COST_TYPES = (COST_TYPE_REFERENCE, COST_TYPE_LOCAL, COST_TYPE_UNPRICED)
REFERENCE_BILLING_NOTE = (
    "Reference estimate only — sum of estimated_cost for priced reference runs; "
    "not a vendor bill. Unpriced runs (including LOCAL_INFERENCE local runs) are excluded."
)
LOCAL_BASIS = (
    "LOCAL_INFERENCE: local model execution via Ollama; no cloud provider bill; "
    "estimated_cost is null (not $0)"
)
_MICRO = Decimal("1000000")
_QUANT = Decimal("0.000000000001")


@dataclass(frozen=True)
class PriceEntry:
    provider: str
    model: str
    input_price_per_million: Decimal
    output_price_per_million: Decimal
    cached_input_price_per_million: Decimal
    price_source: str
    source_url: str | None
    cost_type: str = COST_TYPE_REFERENCE
    billing_note: str | None = None
    currency: str | None = None

    @property
    def is_local(self) -> bool:
        return self.cost_type == COST_TYPE_LOCAL


@dataclass(frozen=True)
class PriceTable:
    price_version: str
    currency: str
    price_source: str
    source_url: str | None
    source_date: str | None
    effective_date: str | None
    basis: str
    local_inference_note: str | None
    models: tuple[PriceEntry, ...]
    by_provider_model: dict[tuple[str, str], PriceEntry]
    by_model: dict[str, list[PriceEntry]]


_lock = threading.Lock()


@lru_cache(maxsize=4)
def _load_table_cached(path_str: str, mtime_ns: int) -> PriceTable:
    path = Path(path_str)
    raw = json.loads(path.read_text(encoding="utf-8"))
    models: list[PriceEntry] = []
    for item in raw.get("models", []):
        provider = str(item["provider"]).strip().lower()
        model = str(item["model"]).strip().lower()
        # ``local: true`` or ``cost_type: LOCAL_INFERENCE`` marks a local entry.
        # Local entries have no cloud unit prices; price fields are omitted in
        # the bundled JSON and default to zero placeholders that are never used
        # to compute a cost (they always resolve to status "unpriced").
        cost_type = str(
            item.get("cost_type")
            or (COST_TYPE_LOCAL if item.get("local") is True else COST_TYPE_REFERENCE)
        ).strip().upper()
        if cost_type not in (COST_TYPE_REFERENCE, COST_TYPE_LOCAL):
            raise ValueError(
                f"pricing.json: unsupported cost_type {cost_type!r} for {provider}/{model}"
            )
        if item.get("local") is True and cost_type != COST_TYPE_LOCAL:
            raise ValueError(
                f"pricing.json: {provider}/{model} sets local=true with cost_type={cost_type!r}"
            )
        is_local = cost_type == COST_TYPE_LOCAL
        cached = item.get("cached_input_price_per_million")
        entry = PriceEntry(
            provider=provider,
            model=model,
            input_price_per_million=(
                Decimal("0") if is_local else Decimal(str(item["input_price_per_million"]))
            ),
            output_price_per_million=(
                Decimal("0") if is_local else Decimal(str(item["output_price_per_million"]))
            ),
            cached_input_price_per_million=(
                Decimal("0")
                if is_local
                else (
                    Decimal(str(cached))
                    if cached is not None
                    else Decimal(str(item["input_price_per_million"]))
                )
            ),
            price_source=str(item.get("price_source") or raw.get("price_source") or ""),
            source_url=item.get("source_url", raw.get("source_url")),
            cost_type=cost_type,
            billing_note=item.get("billing_note"),
            currency=item.get("currency"),
        )
        models.append(entry)
    by_pm = {(e.provider, e.model): e for e in models}
    by_model: dict[str, list[PriceEntry]] = {}
    for entry in models:
        by_model.setdefault(entry.model, []).append(entry)
    return PriceTable(
        price_version=str(raw["price_version"]),
        currency=str(raw.get("currency", "USD")),
        price_source=str(raw.get("price_source", "")),
        source_url=raw.get("source_url"),
        source_date=raw.get("source_date"),
        effective_date=raw.get("effective_date"),
        basis=str(raw.get("basis") or COST_BASIS),
        local_inference_note=raw.get("local_inference_note"),
        models=tuple(models),
        by_provider_model=by_pm,
        by_model=by_model,
    )


def get_price_table() -> PriceTable:
    """Load the bundled (or OPENSMITH_PRICES_PATH) reference table.

    The file is re-read if its mtime changes, so a custom table can be swapped
    without a restart in development.
    """

    path = get_settings().prices_file
    try:
        stat = path.stat()
    except OSError as exc:  # pragma: no cover - defensive
        raise RuntimeError(f"price table not readable: {path}") from exc
    with _lock:
        return _load_table_cached(str(path), stat.st_mtime_ns)


def clear_price_cache() -> None:
    _load_table_cached.cache_clear()


def find_price_entry(model: str | None, provider: str | None) -> PriceEntry | None:
    table = get_price_table()
    model_norm = (model or "").strip().lower()
    provider_norm = (provider or "").strip().lower()
    if not model_norm:
        return None
    if provider_norm:
        entry = table.by_provider_model.get((provider_norm, model_norm))
        if entry is not None:
            return entry
        # Provider explicitly supplied but not in the table: treat as unpriced
        # rather than silently borrowing another provider's reference rate.
        return None
    candidates = table.by_model.get(model_norm) or []
    return candidates[0] if candidates else None


def normalize_usage(token_usage: dict[str, Any] | None) -> dict[str, int]:
    usage = token_usage or {}

    def _n(key: str) -> int:
        try:
            value = int(usage.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        return max(0, value)

    input_tokens = _n("input_tokens")
    output_tokens = _n("output_tokens")
    total_raw = usage.get("total_tokens")
    if total_raw is None:
        total_tokens = input_tokens + output_tokens
    else:
        try:
            total_tokens = max(0, int(total_raw))
        except (TypeError, ValueError):
            total_tokens = input_tokens + output_tokens
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": _n("cached_tokens"),
        "reasoning_tokens": _n("reasoning_tokens"),
    }


def _base_cost_fields(
    table: PriceTable,
    estimated_at: str,
    entry: PriceEntry | None = None,
    *,
    cost_type: str = COST_TYPE_UNPRICED,
) -> dict[str, Any]:
    """Attribution fields for a cost estimate.

    For a matched price entry the *entry-specific* ``price_source`` and
    ``source_url`` are used (so the synthetic ``mock`` rate is never attributed
    to OpenAI, and an entry with ``source_url: null`` keeps null); table-level
    values are the fallback for unknown models and aggregates.  ``cost_type``
    distinguishes cloud reference estimates from local inference and unpriced
    results; ``billing_note`` is present whenever the entry carries one (the
    bundled local Ollama entries do).
    """

    if entry is not None:
        price_source = entry.price_source or table.price_source
        source_url = entry.source_url
        currency = entry.currency or table.currency
    else:
        price_source = table.price_source
        source_url = table.source_url
        currency = table.currency
    fields: dict[str, Any] = {
        "currency": currency,
        "price_version": table.price_version,
        "price_source": price_source,
        "source_url": source_url,
        "estimated_at": estimated_at,
        "basis": LOCAL_BASIS if cost_type == COST_TYPE_LOCAL else COST_BASIS,
        "cost_type": cost_type,
    }
    billing_note = entry.billing_note if entry is not None else None
    if billing_note:
        fields["billing_note"] = billing_note
    return fields


def _unpriced(
    table: PriceTable,
    reason: str,
    now: Any = None,
    entry: PriceEntry | None = None,
    *,
    cost_type: str = COST_TYPE_UNPRICED,
) -> dict[str, Any]:
    estimated_at = iso(now or utcnow())
    return {
        "status": "unpriced",
        "estimated_cost": None,
        **_base_cost_fields(table, estimated_at, entry, cost_type=cost_type),
        "reason": reason,
        "pricing": None,
        "billable": None,
    }


def estimate_run_cost(
    model: str | None,
    provider: str | None,
    token_usage: dict[str, Any] | None,
    *,
    now: Any = None,
) -> dict[str, Any]:
    """Build the contract ``cost_estimate`` object for a single run."""

    table = get_price_table()
    estimated_at = iso(now or utcnow())
    usage = normalize_usage(token_usage)
    model_norm = (model or "").strip()
    provider_norm = (provider or "").strip()

    if not model_norm:
        return _unpriced(
            table,
            "No model reported; cost cannot be estimated"
            + (f" (provider '{provider_norm}')" if provider_norm else ""),
            now,
            cost_type=COST_TYPE_UNPRICED,
        )

    entry = find_price_entry(model_norm, provider_norm)
    if entry is None:
        if provider_norm:
            reason = (
                f"Unknown model/provider: '{model_norm}' from provider "
                f"'{provider_norm}' is not in the bundled reference price table"
            )
        else:
            reason = (
                f"Unknown model: '{model_norm}' is not in the bundled reference "
                "price table"
            )
        return _unpriced(table, reason, now, cost_type=COST_TYPE_UNPRICED)

    if entry.is_local:
        # Local inference (Ollama on the operator's own hardware) has no cloud
        # provider bill.  It is never priced from the reference table and never
        # contributes to estimated_cost sums; estimated_cost stays null, not $0.
        tokens_reported = any(
            usage[k] > 0
            for k in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "cached_tokens",
                "reasoning_tokens",
            )
        )
        reason = (
            f"LOCAL_INFERENCE: '{entry.model}' on provider '{entry.provider}' runs "
            "locally via Ollama; there is no cloud provider bill, so no cloud cost "
            "is estimated. estimated_cost is null (not $0) and this run is excluded "
            "from cloud cost estimates"
        )
        if not tokens_reported:
            reason += "; no token usage was reported for this run"
        return _unpriced(
            table,
            reason,
            now,
            entry=entry,
            cost_type=COST_TYPE_LOCAL,
        )

    tokens_reported = any(
        usage[k] > 0
        for k in (
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cached_tokens",
            "reasoning_tokens",
        )
    )
    if not tokens_reported:
        # The model matched a bundled entry, so keep that entry's attribution
        # (e.g. the synthetic mock rate) even though there is no usage to price.
        return _unpriced(
            table,
            "No token usage reported; cost cannot be estimated",
            now,
            entry=entry,
            cost_type=COST_TYPE_UNPRICED,
        )

    input_tokens = usage["input_tokens"]
    output_tokens = usage["output_tokens"]
    # cached_tokens is a subset of input_tokens; reasoning_tokens is already
    # part of output_tokens.  Neither is added again.
    cached_input = min(max(usage["cached_tokens"], 0), input_tokens)
    uncached_input = input_tokens - cached_input
    billable = {
        "uncached_input_tokens": uncached_input,
        "cached_input_tokens": cached_input,
        "output_tokens": output_tokens,
    }

    cost = (
        Decimal(uncached_input) * entry.input_price_per_million
        + Decimal(cached_input) * entry.cached_input_price_per_million
        + Decimal(output_tokens) * entry.output_price_per_million
    ) / _MICRO
    cost = cost.quantize(_QUANT, rounding=ROUND_HALF_UP)

    return {
        "status": "estimated",
        "estimated_cost": float(cost),
        **_base_cost_fields(
            table, estimated_at, entry, cost_type=COST_TYPE_REFERENCE
        ),
        "reason": None,
        "pricing": {
            "input_price_per_million": float(entry.input_price_per_million),
            "output_price_per_million": float(entry.output_price_per_million),
            "cached_input_price_per_million": float(
                entry.cached_input_price_per_million
            ),
        },
        "billable": billable,
    }


def aggregate_cost_from_sums(
    *,
    priced_run_count: int,
    unpriced_run_count: int,
    estimated_cost_sum: float | Decimal | None,
    uncached_input_tokens: int = 0,
    cached_input_tokens: int = 0,
    output_tokens: int = 0,
    not_applicable_run_count: int = 0,
    local_run_count: int = 0,
    now: Any = None,
) -> dict[str, Any]:
    """Build a contract ``cost_estimate`` aggregate for traces / threads.

    ``local_run_count`` lets callers that aggregate pre-computed per-run
    ``cost_estimate`` objects (``aggregate_cost_estimates``) label a
    local-only aggregate ``LOCAL_INFERENCE``.  SQL-backed aggregates in
    ``queries.py`` / ``dashboard.py`` do not yet pass this count, so for them
    a local-only aggregate is ``UNPRICED`` with a reason that names
    ``LOCAL_INFERENCE`` runs as excluded from cloud cost.
    """

    table = get_price_table()
    estimated_at = iso(now or utcnow())
    priced = int(priced_run_count or 0)
    unpriced = int(unpriced_run_count or 0)
    local_runs = int(local_run_count or 0)
    if priced > 0:
        amount = Decimal(str(estimated_cost_sum or 0)).quantize(
            _QUANT, rounding=ROUND_HALF_UP
        )
        aggregated: dict[str, Any] = {
            "status": "estimated",
            "estimated_cost": float(amount),
            **_base_cost_fields(
                table, estimated_at, cost_type=COST_TYPE_REFERENCE
            ),
            "billing_note": REFERENCE_BILLING_NOTE,
            "reason": None,
            "pricing": None,
            "billable": {
                "uncached_input_tokens": int(uncached_input_tokens or 0),
                "cached_input_tokens": int(cached_input_tokens or 0),
                "output_tokens": int(output_tokens or 0),
            },
            "priced_run_count": priced,
            "unpriced_run_count": unpriced,
            "not_applicable_run_count": int(not_applicable_run_count or 0),
        }
        if local_runs > 0:
            aggregated["local_run_count"] = local_runs
        return aggregated
    if unpriced > 0 and local_runs > 0 and local_runs == unpriced:
        return {
            "status": "unpriced",
            "estimated_cost": None,
            **_base_cost_fields(table, estimated_at, cost_type=COST_TYPE_LOCAL),
            "reason": (
                "LOCAL_INFERENCE: every unpriced run in this aggregate is local "
                "Ollama inference; there is no cloud provider bill and "
                "estimated_cost is null (not $0)"
            ),
            "pricing": None,
            "billable": None,
            "priced_run_count": priced,
            "unpriced_run_count": unpriced,
            "not_applicable_run_count": int(not_applicable_run_count or 0),
            "local_run_count": local_runs,
        }
    if unpriced > 0:
        reason = (
            "No priced runs in this aggregate; unpriced runs (unknown models, "
            "missing usage, or LOCAL_INFERENCE local runs) are excluded from "
            "cloud cost estimates"
        )
    else:
        reason = "No runs with reported usage/model; cost cannot be estimated"
    return {
        "status": "unpriced",
        "estimated_cost": None,
        **_base_cost_fields(table, estimated_at, cost_type=COST_TYPE_UNPRICED),
        "reason": reason,
        "pricing": None,
        "billable": None,
        "priced_run_count": priced,
        "unpriced_run_count": unpriced,
        "not_applicable_run_count": int(not_applicable_run_count or 0),
    }


def aggregate_cost_estimates(
    estimates: list[dict[str, Any]], *, now: Any = None
) -> dict[str, Any]:
    priced = 0
    unpriced = 0
    not_applicable = 0
    local_runs = 0
    cost_sum = Decimal("0")
    uncached = cached = output = 0
    for est in estimates:
        status = est.get("status")
        if status == "estimated" and est.get("estimated_cost") is not None:
            priced += 1
            cost_sum += Decimal(str(est["estimated_cost"]))
            billable = est.get("billable") or {}
            uncached += int(billable.get("uncached_input_tokens") or 0)
            cached += int(billable.get("cached_input_tokens") or 0)
            output += int(billable.get("output_tokens") or 0)
        elif status == "unpriced":
            unpriced += 1
            if est.get("cost_type") == COST_TYPE_LOCAL:
                local_runs += 1
        else:
            not_applicable += 1
    return aggregate_cost_from_sums(
        priced_run_count=priced,
        unpriced_run_count=unpriced,
        estimated_cost_sum=cost_sum,
        uncached_input_tokens=uncached,
        cached_input_tokens=cached,
        output_tokens=output,
        not_applicable_run_count=not_applicable,
        local_run_count=local_runs,
        now=now,
    )


def price_table_meta() -> dict[str, Any]:
    table = get_price_table()
    return {
        "price_version": table.price_version,
        "currency": table.currency,
        "price_source": table.price_source,
        "source_url": table.source_url,
        "source_date": table.source_date,
        "effective_date": table.effective_date,
        "local_inference_note": table.local_inference_note,
        "cost_types": list(COST_TYPES),
        "models": [
            {
                "provider": e.provider,
                "model": e.model,
                "cost_type": e.cost_type,
                "local": e.is_local,
                "billing_note": e.billing_note,
                "currency": e.currency or table.currency,
                "input_price_per_million": (
                    None if e.is_local else float(e.input_price_per_million)
                ),
                "output_price_per_million": (
                    None if e.is_local else float(e.output_price_per_million)
                ),
                "cached_input_price_per_million": (
                    None
                    if e.is_local
                    else float(e.cached_input_price_per_million)
                ),
                "price_source": e.price_source,
                "source_url": e.source_url,
            }
            for e in table.models
        ],
    }
