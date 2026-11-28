"""Shared credit gate and inference usage persistence."""

from __future__ import annotations

import logging
import json
import os
from datetime import datetime, timezone

from chatroom_api import config, credits_client
from chatroom_api._providers import get_rds_provider
from chatroom_api.pricing import estimate_cost_usd, is_unknown_pricing_key


logger = logging.getLogger(__name__)


def credits_allow(owner_id: str | int | None) -> bool:
    # Record incurred costs even at zero/negative balance. Only an explicit
    # enforcement opt-in may prevent an inference; ledger writes stay enabled.
    if not config.CHATROOM_BALANCE_ENFORCEMENT_ENABLED or not config.STIMULIZE_API_URL:
        return True
    if owner_id is None:
        logger.warning("credit check: missing owner_id; skipping inference")
        return False
    return credits_client.check_credits(owner_id)


def record_inference_usage(
    *,
    usage_event_id: str,
    owner_id: str | int,
    chatroom_id: str,
    conversation_id: str,
    ai_participant_id: str,
    model_id: str,
    result: dict,
    invoked_at_ms: int,
    rds=None,
    extra_raw_usage: dict | None = None,
) -> None:
    provider = result.get("provider", "bedrock")
    model_id = result.get("resolved_model_id", model_id)
    input_tokens = int(result.get("input_tokens", 0) or 0)
    output_tokens = int(result.get("output_tokens", 0) or 0)
    cache_read = int(result.get("cache_read_input_tokens", 0) or 0)
    cache_write = int(result.get("cache_write_input_tokens", 0) or 0)
    pricing_key, estimated_cost = estimate_cost_usd(
        provider,
        model_id,
        input_tokens,
        output_tokens,
        cache_read_input_tokens=cache_read,
        cache_write_input_tokens=cache_write,
        allow_unknown=True,
    )
    pricing_estimated = not is_unknown_pricing_key(pricing_key)
    environment = os.getenv("OPENAI_USAGE_ENVIRONMENT")
    if provider == "openai" and environment and pricing_estimated:
        # Lambda forwards a bare EMF object via stdout. Monitor incurred estimates
        # even if the subsequent usage insert or debit fails; this is not an invoice.
        print(json.dumps({"_aws": {"Timestamp": invoked_at_ms, "CloudWatchMetrics": [{
            "Namespace": "Stimulize/Inference", "Dimensions": [["Environment"]],
            "Metrics": [{"Name": "OpenAIEstimatedUSD", "Unit": "None"}]}]},
            "Environment": environment, "OpenAIEstimatedUSD": float(estimated_cost)}))
    if not pricing_estimated:
        logger.warning("unknown pricing for provider=%s model_id=%s", provider, model_id)
    (rds if rds is not None else get_rds_provider()).write_usage(
        usage_event_id=usage_event_id,
        owner_id=owner_id,
        chatroom_id=chatroom_id,
        conversation_id=conversation_id,
        session_id=ai_participant_id,
        provider=provider,
        model_id=model_id,
        pricing_key=pricing_key,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=estimated_cost,
        invoked_at=datetime.fromtimestamp(invoked_at_ms / 1000, timezone.utc),
        raw_usage_json={
            f"{provider}_invoked": True,
            **result.get("usage_metadata", {}),
            "cache_read_input_tokens": cache_read,
            "cache_write_input_tokens": cache_write,
            "pricing_estimated": pricing_estimated,
            **(extra_raw_usage or {}),
        },
    )
    if config.STIMULIZE_API_URL:
        try:
            credits_client.debit_usage(
                owner_id=owner_id,
                usage_event_id=usage_event_id,
                estimated_cost_usd=estimated_cost,
                chatroom_id=chatroom_id,
                conversation_id=conversation_id,
            )
        except Exception as exc:
            logger.warning("credit debit failed for %s: %s", usage_event_id, exc)
