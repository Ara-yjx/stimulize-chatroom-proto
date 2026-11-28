"""Stateless Responses API adapter. No conversation IDs or reasoning items cross turns."""

import json
import os
import time

import boto3
import requests

from chatroom_api.bedrock_client import SPEAK_MAX_OUTPUT_TOKENS
from chatroom_api.errors import InferenceError
from chatroom_api.prompts.speech_scaffold import SpeechOutputError


_secret = (None, 0, None)


def _api_key():
    global _secret
    arn = os.environ.get("OPENAI_API_KEY_SECRET_ARN")
    if not arn:
        key = os.environ.get("OPENAI_API_KEY")
        if key and not os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
            return key
        raise InferenceError("OpenAIKeyUnavailable", "Missing secret reference", False)
    cached_arn, expiry, key = _secret
    if arn == cached_arn and time.monotonic() < expiry:
        return key
    try:
        value = boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"].strip()
        key = json.loads(value)["OPENAI_API_KEY"] if value.startswith("{") else value
        if not isinstance(key, str) or not key.strip():
            raise ValueError()
    except Exception:
        raise InferenceError("OpenAIKeyUnavailable", "Cannot read configured secret", False) from None
    _secret = (arn, time.monotonic() + 300, key)
    return key


def _content(blocks, role):
    content = []
    for block in blocks:
        if "text" in block:
            content.append({"type": "output_text" if role == "assistant" else "input_text", "text": block["text"]})
        elif "cachePoint" in block and content:
            content[-1]["prompt_cache_breakpoint"] = {"mode": "explicit"}
        else:
            # Native binary attachments are not enabled for these routes.
            raise InferenceError("UnsupportedPromptBlock", "Unsupported native input", False)
    return content


def _request(model_id, system, messages, temperature, max_messages, allow_agreement):
    tools = [{"type": "function", "name": "speak", "strict": True,
              "description": f"Send up to {max_messages} public chat bubbles. Use [] only when silence is permitted.",
              "parameters": {"type": "object", "additionalProperties": False, "required": ["messages"],
                             "properties": {"messages": {"type": "array", "items": {"type": "string"}}}}}]
    if allow_agreement:
        tools.append({"type": "function", "name": "agreeToEnd", "strict": True,
                      "description": "Explicitly consent to end this conversation without sending a message.",
                      "parameters": {"type": "object", "properties": {}, "additionalProperties": False,
                                     "required": []}})
    inputs = [{"role": "developer", "content": _content([{"text": system}] if isinstance(system, str) else system, "developer")}]
    inputs.extend({"role": m["role"], "content": _content(m["content"], m["role"])} for m in messages)
    return {"model": model_id, "store": False, "service_tier": "default",
            "input": inputs, "reasoning": {"effort": "none"}, "temperature": temperature,
            "max_output_tokens": SPEAK_MAX_OUTPUT_TOKENS,
            "prompt_cache_options": {"mode": "explicit"},
            "tools": tools, "parallel_tool_calls": False, "tool_choice": "required"}


def _decode(response, request_id, *, require_message, max_messages, allow_agreement):
    status = response.get("status")
    truncated = status == "incomplete" and (response.get("incomplete_details") or {}).get("reason") == "max_output_tokens"
    output = response.get("output") or []
    calls = [item for item in output if isinstance(item, dict) and item.get("type") == "function_call"]
    messages, outcome, error = [], "error", None
    try:
        if status != "completed" and not truncated:
            raise SpeechOutputError("incomplete_response")
        if len(calls) != 1:
            raise SpeechOutputError("multiple_tool_calls" if calls else "missing_tool_call")
        call = calls[0]
        try:
            args = json.loads(call.get("arguments"))
        except (ValueError, TypeError):
            raise SpeechOutputError("invalid_tool_arguments") from None
        if call.get("name") == "agreeToEnd" and allow_agreement:
            if truncated or call.get("status", "completed") != "completed":
                raise SpeechOutputError("truncated_control_output")
            if args != {}:
                raise SpeechOutputError("invalid_agreement_arguments")
            outcome = "agree_to_end"
        elif call.get("name") == "speak":
            if not isinstance(args, dict) or set(args) != {"messages"}:
                raise SpeechOutputError("invalid_tool_arguments")
            bubbles = args["messages"]
            if not isinstance(bubbles, list) or not all(isinstance(x, str) and x.strip() for x in bubbles):
                raise SpeechOutputError("invalid_messages")
            if len(bubbles) > max_messages:
                raise SpeechOutputError("too_many_messages")
            if not bubbles and (truncated or require_message):
                raise SpeechOutputError("required_speech_missing")
            messages, outcome = bubbles, "speech" if bubbles else "silence"
        else:
            raise SpeechOutputError("unexpected_tool")
    except SpeechOutputError as exc:
        error = str(exc)
    usage = response.get("usage") or {}
    details = usage.get("input_tokens_details") or {}
    cached, written = details.get("cached_tokens", 0), details.get("cache_write_tokens", 0)
    return {"messages": messages, "outcome": outcome, "output_error": error, "truncated": truncated,
            "stop_reason": status, "request_id": request_id,
            "input_tokens": usage.get("input_tokens", 0) - cached - written,
            "cache_read_input_tokens": cached, "cache_write_input_tokens": written,
            "output_tokens": usage.get("output_tokens", 0),
            "usage_metadata": {"reported_model": response.get("model"), "request_id": request_id,
                               "usage_reported": bool(usage),
                               "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)}}


def invoke(model_id, system_prompt, messages, *, temperature=0.7, require_message=False,
           max_messages=5, before_attempt=None, allow_agreement=False):
    if os.environ.get("NATIVE_OPENAI_DISABLED", "").lower() == "true":
        raise InferenceError("OpenAIDisabled", "Native inference disabled", False)
    payload = _request(model_id, system_prompt, messages, temperature, max_messages, allow_agreement)
    key = _api_key()
    if before_attempt:
        before_attempt()
    try:
        response = requests.post("https://api.openai.com/v1/responses", json=payload,
                                 headers={"Authorization": f"Bearer {key}"}, timeout=(5, 75),
                                 allow_redirects=False)
    except requests.RequestException:
        raise InferenceError("OpenAITransportError", "Provider outcome unknown", True) from None
    if response.status_code != 200:
        code = response.status_code
        raise InferenceError(f"OpenAIHTTP{code}", "Provider request failed", code == 429 or code >= 500,
                             request_id=response.headers.get("x-request-id"))
    try:
        data = response.json()
    except ValueError:
        raise InferenceError("OpenAIProtocolError", "Invalid provider JSON", False) from None
    return _decode(data, response.headers.get("x-request-id"), require_message=require_message,
                   max_messages=max_messages, allow_agreement=allow_agreement)
