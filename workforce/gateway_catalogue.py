"""Conservative discovery from the repository's provider and source catalogues."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower()).strip()


def is_explicitly_free_kilo_model(model: dict[str, Any]) -> bool:
    """Accept only Kilo IDs/metadata that affirmatively identifies a free model."""
    model_id = model.get("id")
    if not isinstance(model_id, str) or not model_id:
        return False
    explicit = (model_id in {"kilo-auto/free", "openrouter/free"}
                or model_id.endswith(":free") or model.get("free") is True)
    if not explicit:
        return False
    pricing = model.get("pricing")
    if isinstance(pricing, dict):
        for field in ("prompt", "completion", "input", "output"):
            if field not in pricing:
                continue
            value = pricing[field]
            try:
                if float(value) != 0:
                    return False
            except (TypeError, ValueError):
                return False
    return True


def catalogue_candidates(root: Path) -> list[dict[str, Any]]:
    """Return supported OpenAI-compatible candidates with cited evidence.

    Candidate discovery does not approve routes. Kilo and OVH are anonymous;
    OpenRouter and Groq require owner-provided free-tier API keys. Every route
    remains subject to live official-source and inference tests.
    """
    data = json.loads((root / "data.json").read_text(encoding="utf-8"))
    sources = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    source_rows = sources.get("sources", [])
    result: list[dict[str, Any]] = []
    keyed_openai = {"OpenRouter", "Groq"}
    for provider in data.get("providers", []):
        description = str(provider.get("description", ""))
        desc = _norm(description)
        compatible = ("openai-compatible" in desc or "openai sdk-compatible" in desc
                      or provider.get("name") == "Kilo Code" or provider.get("name") in keyed_openai)
        if not compatible:
            continue
        free_rows = [s for s in source_rows if s.get("provider") == provider.get("name")
                     and s.get("fact") == "freeTier" and s.get("url")]
        if not free_rows:
            continue
        free = free_rows[0]
        free_text = _norm(str(free.get("value", "")) + " " + str(free.get("quote", "")))
        keyless = ("no api key" in free_text or "no key" in free_text or "anonymous" in free_text
                   or "unauthenticated" in free_text)
        if not keyless and provider.get("name") not in keyed_openai:
            continue
        models = provider.get("models", [])
        if provider.get("name") == "OVHcloud AI Endpoints":
            model = next((m for m in models if m.get("id") == "gpt-oss-20b"), None)
        elif provider.get("name") == "Kilo Code":
            # This seed is replaced during every live discovery by the current
            # model endpoint. It never suffices by itself for owner approval.
            model = next((m for m in models if m.get("id") == "kilo-auto/free"), None)
        elif provider.get("name") == "OpenRouter":
            model = next((m for m in models if str(m.get("id", "")).endswith(":free")), None)
        elif provider.get("name") == "Groq":
            rated_ids = {s.get("model") for s in source_rows if s.get("provider") == provider.get("name")
                         and s.get("fact") == "rateLimit" and s.get("model")}
            model = next((m for m in models if m.get("id") in rated_ids), None)
        else:
            model = next((m for m in models if "free" in _norm(str(m.get("id", "")))), None)
        if not model:
            continue
        rates = [s for s in source_rows if s.get("provider") == provider.get("name")
                 and s.get("model") == model.get("id") and s.get("fact") == "rateLimit"]
        if not rates:
            rates = [s for s in source_rows if s.get("provider") == provider.get("name")
                     and s.get("fact") == "rateLimit"]
        rate = rates[0] if rates else None
        if not rate:
            continue
        evidence_sources: list[dict[str, str]] = []
        seen_sources: set[tuple[str, str]] = set()
        for source in [*free_rows, *rates]:
            source_url = source.get("url")
            source_fact = str(source.get("fact", ""))
            source_key = (source_url, source_fact) if isinstance(source_url, str) else None
            if source_key is not None and source_key not in seen_sources:
                seen_sources.add(source_key)
                # Keep the excerpt with its fact record. Free access and rate
                # limits can live on different pages, so neither record may
                # borrow the other's citation during verification.
                evidence_sources.append({"url": source_url, "fact": source_fact,
                                         "quote": str(source.get("quote", ""))})
        listed = next((s for s in source_rows if s.get("provider") == provider.get("name")
                       and s.get("model") == model.get("id") and s.get("fact") == "listed"), None)
        base = str(provider.get("baseUrl", "")).rstrip("/")
        parsed = urlsplit(base)
        free_url = urlsplit(str(free["url"]))
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or free_url.scheme != "https" or not free_url.hostname):
            continue
        evidence = _norm(str(free.get("value", "")) + " " + str(free.get("quote", "")) + " "
                         + str(rate.get("value", "")) + " " + str(rate.get("quote", "")))
        key = provider["name"]
        model_list_url = provider.get("modelsEndpoint")
        if not isinstance(model_list_url, str) and provider.get("name") in {
                "Kilo Code", "OpenRouter", "Groq"}:
            model_list_url = base + "/models"
        if model_list_url:
            model_parts = urlsplit(model_list_url)
            if (model_parts.scheme != "https" or model_parts.hostname != parsed.hostname
                    or model_parts.username or model_parts.password or model_parts.query or model_parts.fragment):
                continue
        # These are conservative local ceilings, distinct from Kilo's dynamic
        # provider-side shared IP allowance, whose numeric value is unpublished.
        result.append({
            "name": key,
            "base_url": base,
            "provider_url": provider.get("url"),
            "model": str(model["id"]),
            "api_key_env": ("OPENROUTER_API_KEY" if provider.get("name") == "OpenRouter" else
                            "GROQ_API_KEY" if provider.get("name") == "Groq" else ""),
            "keyless": keyless,
            "source_model_ids": sorted({str(s.get("model")) for s in source_rows
                                         if s.get("provider") == provider.get("name")
                                         and s.get("fact") == "rateLimit" and s.get("model")}),
            "free": True,
            "terms_verified": False,
            "availability_verified": False,
            "commercial_use": "unverified",
            "daily_request_limit": 50 if provider.get("name") in keyed_openai else 100,
            "daily_token_limit": 20000,
            "provider_quota": ({"kind": "dynamic-shared-ip", "published_numeric_limit": None}
                               if provider.get("name") == "Kilo Code" else
                               {"kind": "provider-published", "value": rate.get("value", "unknown"),
                                "scope": "shared-free-models" if provider.get("name") == "OpenRouter"
                                else "selected-model" if provider.get("name") == "Groq" else "provider"}),
            "local_cap": {"requests_per_utc_day": 50 if provider.get("name") in keyed_openai else 100,
                          "tokens_per_utc_day": 20000},
            "source_date": free.get("reviewedAt") or (rate or {}).get("reviewedAt") or data.get("lastUpdated"),
            "free_source_url": free["url"],
            "evidence_sources": evidence_sources,
            "free_source_value": free.get("value", ""),
            "free_source_quote": free.get("quote", ""),
            "rate_limit_source_url": (rate or {}).get("url"),
            "rate_limit_source_quote": (rate or {}).get("quote", ""),
            "model_list_url": model_list_url or (listed or {}).get("url"),
            "evidence_mentions_free": "free" in evidence,
            "evidence_mentions_rate": ("dynamic" in evidence or "shared ip" in evidence
                                        if provider.get("name") == "Kilo Code"
                                        else bool(re.search(r"\b\d+\s*(?:requests? per|req(?:uests?)?/|rpm|per hour)", evidence))),
            "status": "candidate-unverified",
        })
    result.sort(key=lambda c: (not c["keyless"], c["name"]))
    return result


def assert_evidence_is_current(candidates: list[dict[str, Any]], max_age_days: int = 60) -> None:
    today = datetime.now(timezone.utc).date()
    for item in candidates:
        try:
            source_date = datetime.fromisoformat(str(item["source_date"])).date()
        except (ValueError, KeyError) as error:
            raise ValueError(f"{item.get('name', 'provider')}: catalogue date missing/invalid") from error
        age = (today - source_date).days
        if age < 0 or age > max_age_days:
            raise ValueError(f"{item['name']}: catalogue evidence is {age} days old; refresh and review it")
