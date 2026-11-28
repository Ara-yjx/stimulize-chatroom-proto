"""Dispatch a participant's proposed action. Only the caller publishes messages."""

from typing import Callable

from chatroom_api import bedrock_client, openai_client
from chatroom_api.errors import InferenceError
from chatroom_api.pricing import openai_pricing_expired, resolve_pricing


def invoke_speak_tool(model_id: str, system_prompt: str | list[dict], messages: list[dict], *,
                      temperature: float = 0.7, require_message: bool = False, max_messages: int = 5,
                      allow_agreement: bool = False, before_attempt: Callable[[], None] | None = None) -> dict:
    options = dict(temperature=temperature, require_message=require_message, max_messages=max_messages,
                   allow_agreement=allow_agreement, before_attempt=before_attempt)
    if model_id.startswith("openai/"):
        native_id = model_id.removeprefix("openai/")
        # Check before spending; an admitted in-flight call must still be metered.
        if openai_pricing_expired(native_id):
            raise InferenceError("ExpiredOpenAIPricing", "Model pricing needs review", False)
        try:
            resolve_pricing("openai", native_id)
        except ValueError:
            raise InferenceError(
                "UnsupportedOpenAIModel", "Native model is not enabled", False
            ) from None
        result = openai_client.invoke(native_id, system_prompt, messages, **options)
        return {**result, "provider": "openai", "resolved_model_id": native_id}
    result = bedrock_client.invoke_speak_tool(model_id, system_prompt, messages, **options)
    return {**result, "provider": "bedrock", "resolved_model_id": model_id}
