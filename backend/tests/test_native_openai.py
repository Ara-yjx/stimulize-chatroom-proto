import json
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from chatroom_api import config, inferencer, mock_dynamo, mock_rds, openai_client, tick_handler
from chatroom_api.ai_batch import worker
from chatroom_api.errors import InferenceError
from chatroom_api.pricing import estimate_cost_usd, openai_pricing_expired, resolve_pricing


def reply(name="speak", args=None, status="completed"):
    return {"status": status, "incomplete_details": {"reason": "max_output_tokens"},
            "output": [{"type": "reasoning", "content": "never export"},
                       {"type": "function_call", "name": name, "arguments": json.dumps(args)}],
            "usage": {"input_tokens": 1100, "input_tokens_details": {"cached_tokens": 700, "cache_write_tokens": 300},
                      "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 7}}}


@pytest.mark.parametrize("name,args,status,required,consent,outcome", [
    ("speak", {"messages": ["hello"]}, "completed", True, False, "speech"),
    ("speak", {"messages": []}, "completed", False, False, "silence"),
    ("speak", {"messages": []}, "completed", True, False, "error"),
    ("speak", {"messages": ["one", "two"]}, "completed", True, True, "error"),
    ("speak", {"messages": ["hello"]}, "incomplete", True, False, "speech"),
    ("agreeToEnd", {}, "completed", True, True, "agree_to_end"),
    ("agreeToEnd", {}, "incomplete", True, True, "error"),
    ("agreeToEnd", {}, "completed", False, False, "error"),
])
def test_actions_and_paid_usage(name, args, status, required, consent, outcome):
    result = openai_client._decode(reply(name, args, status), "req", require_message=required,
                                   allow_agreement=consent, max_messages=1)
    assert result["outcome"] == outcome
    assert (result["input_tokens"], result["cache_read_input_tokens"],
            result["cache_write_input_tokens"], result["output_tokens"]) == (100, 700, 300, 20)
    assert result["usage_metadata"]["reasoning_tokens"] == 7
    assert "never export" not in str(result)


@pytest.mark.parametrize("model,rates", [
    ("gpt-6-luna", ("0.10", "0.50", "0.01", "0.125")),
    ("gpt-6.1-terra", ("1", "5", "0.05", "1.25")),
    ("gpt-6-sol", ("2", "10", "0.20", "2.50")),
    ("gpt-5.6-luna", ("0.20", "1.20", "0.02", "0.25")),
    ("gpt-5.6-terra", ("2", "12", "0.20", "2.50")),
    ("gpt-5.6-sol", ("4", "20", "0.40", "5")),
])
def test_model_rates_stable_prefix_and_isolation(model, rates):
    rate = resolve_pricing("openai", model)
    assert (rate.input_per_million_usd, rate.output_per_million_usd,
            rate.cache_read_input_per_million_usd, rate.cache_write_input_per_million_usd) == tuple(map(Decimal, rates))
    payload = openai_client._request(model, "platform", [
        {"role": "user", "content": [{"text": "settings"}, {"cachePoint": {}}, {"text": "history"}]},
        {"role": "assistant", "content": [{"text": "previous public reply"}]},
    ], 0.0, 1, True)
    assert payload["store"] is False and "previous_response_id" not in payload and "conversation" not in payload
    stable, dynamic = payload["input"][1]["content"]
    assert stable["prompt_cache_breakpoint"] == {"mode": "explicit"} and "prompt_cache_breakpoint" not in dynamic
    assert payload["temperature"] == 0 and not payload["parallel_tool_calls"]
    assert payload["model"] == model and payload["reasoning"] == {"effort": "none"}
    assert [t["name"] for t in payload["tools"]] == ["speak", "agreeToEnd"]
    assert payload["input"][2] == {"role": "assistant", "content": [{"type": "output_text", "text": "previous public reply"}]}


def test_promo_expires_before_dispatch_not_before_metering(monkeypatch):
    model = "gpt-5.6-sol"
    assert not openai_pricing_expired(model, datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc))
    cutoff = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert openai_pricing_expired(model, cutoff)
    assert not openai_pricing_expired("gpt-6-sol", cutoff)
    monkeypatch.setattr(inferencer, "openai_pricing_expired", lambda m: openai_pricing_expired(m, cutoff))
    invoke = Mock()
    monkeypatch.setattr(openai_client, "invoke", invoke)
    with pytest.raises(InferenceError) as err:
        inferencer.invoke_speak_tool("openai/" + model, "system", [])
    assert err.value.error_type == "ExpiredOpenAIPricing"
    invoke.assert_not_called()
    assert estimate_cost_usd("openai", model, 10, 5) == ("openai_gpt-5.6-sol_promo_20261128", Decimal("0.00014"))


def test_rate_card_and_large_context_boundary():
    def cost(n):
        return estimate_cost_usd("openai", "gpt-6-luna", n, 20, cache_read_input_tokens=700,
                                 cache_write_input_tokens=300)
    assert cost(100)[1] == Decimal("0.00006450")
    assert not cost(271000)[0].endswith("_long")
    assert cost(271001)[0].endswith("_long")
    assert cost(271001)[1] == Decimal("0.05430420")


def test_http_and_unknown_routes_never_fallback(monkeypatch):
    monkeypatch.setattr(openai_client, "_api_key", lambda: "fixture")
    post = Mock(return_value=Mock(status_code=404, headers={"x-request-id": "req-not-found"}))
    monkeypatch.setattr(openai_client.requests, "post", post)
    for route, code in [("openai/not-enabled", "UnsupportedOpenAIModel"),
                        ("openai/gpt-6.2-sol", "UnsupportedOpenAIModel"), ("openai/gpt-6-luna", "OpenAIHTTP404")]:
        with pytest.raises(InferenceError) as error:
            tick_handler._invoke_with_model_fallback(route, "system", [], temperature=0.7)
        assert error.value.error_type == code
    assert error.value.request_id == "req-not-found"
    assert post.call_count == 1 and not post.call_args.kwargs["allow_redirects"]


def test_lambda_secret_cache(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_SECRET_ARN", "fixture-arn")
    monkeypatch.setattr(openai_client, "_secret", (None, 0, None))
    client = Mock()
    client.get_secret_value.return_value = {"SecretString": '{"OPENAI_API_KEY":"fixture-key"}'}
    monkeypatch.setattr(openai_client.boto3, "client", lambda _: client)
    assert openai_client._api_key() == openai_client._api_key() == "fixture-key"
    client.get_secret_value.assert_called_once_with(SecretId="fixture-arn")
    monkeypatch.delenv("OPENAI_API_KEY_SECRET_ARN")
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "test")
    monkeypatch.setenv("OPENAI_API_KEY", "local-only")
    with pytest.raises(InferenceError):
        openai_client._api_key()


def test_spend_metric_uses_only_environment_and_write_time_estimate(monkeypatch, capsys):
    from chatroom_api.inference_usage import record_inference_usage
    monkeypatch.setenv("OPENAI_USAGE_ENVIRONMENT", "local-test")
    monkeypatch.setattr(config, "STIMULIZE_API_URL", "")
    rds = Mock()
    record_inference_usage(rds=rds, usage_event_id="private-event", owner_id=1, chatroom_id="private-room",
        conversation_id="private-conv", ai_participant_id="private-ai", model_id="gpt-6-luna", invoked_at_ms=123,
        result={"provider":"openai", "input_tokens":100, "output_tokens":25})
    metric = json.loads(capsys.readouterr().out)
    assert set(metric) == {"_aws", "Environment", "OpenAIEstimatedUSD"}
    assert metric["Environment"] == "local-test" and metric["_aws"]["Timestamp"] == 123
    assert Decimal(str(metric["OpenAIEstimatedUSD"])) == rds.write_usage.call_args.kwargs["estimated_cost_usd"]


@pytest.mark.skipif(os.getenv("INFERENCE_PAID_SMOKE") != "1", reason="opt-in real provider calls")
@pytest.mark.parametrize("route,path", [("openai/gpt-6-luna", "live"),
                                        ("global.anthropic.claude-sonnet-4-6", "live"),
                                        ("openai/gpt-6.1-terra", "batch")])
def test_paid_local_runtime(monkeypatch, route, path):
    # Only the model call leaves the process. No shared DDB, ledger, or scheduler.
    for flag in ("USE_MOCK_DYNAMO", "USE_MOCK_RDS", "USE_MOCK_LOBBY"):
        monkeypatch.setattr(config, flag, True)
    monkeypatch.setattr(config, "STIMULIZE_API_URL", "")
    monkeypatch.setattr(mock_rds, "_usage_records", [])
    mock_dynamo.reset()
    now = int(time.time() * 1000)
    setting = {"model_id": "global.anthropic.claude-sonnet-4-6", "human_count": 1, "ai_count": 1,
               "mimic_human": False, "max_duration_seconds": 45, "topic_instruction": "Weekend travel."}
    ai = {"ai_participant_id": "ai_test", "role": "ai", "nickname": "Mars", "model_id": route}
    if path == "live":
        monkeypatch.setitem(mock_rds._chatrooms, "fixture-room", {"owner_id": "fixture", "setting": setting})
        mock_dynamo.append_events("test-native", "fixture-room", [
            {"type": "message", "role": "human", "session_id": "h", "sender": "Earth",
             "content": "What is one advantage of taking a train?", "timestamp": now - 5000}],
            participants=[ai, {"role": "human", "session_id": "h", "nickname": "Earth"}],
            chatroom_setting=setting)
        result = tick_handler.handle_tick({"conversation_id": "test-native"})
        assert result["status"] == "spoke", result
        assert any(e["type"] == "message" and e["role"] == "ai" for e in mock_dynamo.get_events("test-native"))
    else:
        setting.update(human_count=0, ai_count=2, max_turns=3, max_total_chars=1000)
        decision = worker._invoke_candidate_once(
            {"owner_id": "fixture", "chatroom_id": "fixture-room", "batch_job_id": "test",
             "settings_snapshot": setting, "deadline_at": now + 45000},
            {"conversation_id": "test-native", "participants": [ai], "next_turn": 0},
            ai, [], require_message=True, attempt=0)
        assert decision.action == "speech"
    row, = mock_rds._usage_records
    assert row["provider"] == ("openai" if route.startswith("openai/") else "bedrock")
    assert row["model_id"] == route.removeprefix("openai/")
    assert row["estimated_cost_usd"] > 0
