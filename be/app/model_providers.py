from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx


TextCallback = Callable[[str], None]
ReasoningCallback = Callable[[int], None]
# Per-turn cap on hidden reasoning for local (vLLM) models. Without it a single
# turn can spend its entire output allowance thinking and never emit a tool call.
LOCAL_THINKING_BUDGET_TOKENS = {"low": 1_024, "medium": 4_096, "xhigh": 8_192}


def local_thinking_budget(effort: str, max_tokens: int) -> int:
    # Leave at least half of the turn for the visible answer or tool call.
    return max(256, min(LOCAL_THINKING_BUDGET_TOKENS.get(effort, 4_096), max_tokens // 2))


class ProviderConfigurationError(ValueError):
    code = "MODEL_CONFIGURATION"
    retryable = False


class ProviderOutputTruncated(RuntimeError):
    code = "MODEL_OUTPUT_TRUNCATED"
    retryable = False


class ProviderCapabilityError(ValueError):
    code = "MODEL_CAPABILITY"
    retryable = False


class ProviderHTTPError(RuntimeError):
    """An HTTP/network failure whose message never includes response or request data."""

    def __init__(self, status_code: int | None = None):
        self.status_code = status_code
        if status_code in {401, 403}:
            self.code, self.retryable = "MODEL_AUTH", False
            message = f"Model provider authentication failed (HTTP {status_code})."
        elif status_code == 429:
            self.code, self.retryable = "MODEL_RATE_LIMIT", True
            message = "Model provider rate limit was reached (HTTP 429)."
        elif status_code is None:
            self.code, self.retryable = "MODEL_UNAVAILABLE", True
            message = "Could not reach the model provider."
        elif status_code in {408, 425} or status_code >= 500:
            self.code, self.retryable = "MODEL_UNAVAILABLE", True
            message = f"Model provider is temporarily unavailable (HTTP {status_code})."
        else:
            self.code, self.retryable = "MODEL_REQUEST", False
            message = f"Model provider rejected the request (HTTP {status_code})."
        super().__init__(message)


class ProviderProtocolError(RuntimeError):
    code = "MODEL_PROTOCOL"

    def __init__(self, message: str, *, retryable: bool = False):
        self.retryable = retryable
        super().__init__(message)


class ProviderResponseStopped(RuntimeError):
    code = "MODEL_RESPONSE_STOPPED"
    retryable = False


@dataclass(frozen=True)
class OpenAICompatibleProvider:
    name: str
    base_url: str
    model_id: str
    api_key: str = field(default="", repr=False)

    async def turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        effort: str,
        *,
        on_text: TextCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": _to_openai_messages(messages, self.name, self.model_id),
            "stream": True,
            "stream_options": {"include_usage": True},
            "reasoning_effort": effort,
        }
        if self.name == "local":
            payload["chat_template_kwargs"] = {"enable_thinking": True}
            payload["max_tokens"] = max_tokens
            payload["temperature"] = 0.2
            if self.model_id == "qwen3.8-flash-next":
                payload["temperature"] = 0
            else:
                payload["thinking_token_budget"] = local_thinking_budget(effort, max_tokens)
        else:
            payload["max_completion_tokens"] = max_tokens
        if tools:
            payload.update({"tools": tools, "tool_choice": "auto"})
        state: dict[str, Any] = {"content": [], "reasoning": [], "tools": {}}
        usage = None
        finish_reason = None
        stream_done = False
        async with _http_client(client, httpx.Timeout(900, connect=10)) as session:
            async with _checked_stream(
                session,
                "POST",
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
            ) as response:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        stream_done = True
                        break
                    chunk = _json_event(data, self.name)
                    if chunk.get("error") is not None:
                        raise ProviderProtocolError(
                            "Model provider reported a streaming error.", retryable=True
                        )
                    usage = chunk.get("usage") or usage
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    finish_reason = choice.get("finish_reason") or finish_reason
                    emitted = _apply_openai_delta(state, choice.get("delta") or {})
                    if emitted and on_text:
                        on_text(emitted)
                    _report_reasoning(state, on_reasoning)
        if not stream_done:
            raise ProviderProtocolError(
                "Model provider stream ended before the final marker.", retryable=True
            )
        if finish_reason is None:
            raise ProviderProtocolError(
                "Model provider stream ended without a finish reason.", retryable=True
            )
        if finish_reason == "length":
            message = _finish_message(state)
            # A tool call cut off mid-JSON cannot be executed safely. Preserve text
            # and hidden reasoning so the next model turn can continue from it.
            message.pop("tool_calls", None)
            message["_output_truncated"] = True
            return message, usage
        if finish_reason == "content_filter":
            raise ProviderResponseStopped("The model provider blocked the response.")
        if finish_reason not in {"stop", "tool_calls"}:
            raise ProviderProtocolError("Model provider returned an unsupported finish reason.")
        return _finish_message(state), usage

    async def list_models(self, client: httpx.AsyncClient | None = None) -> list[str]:
        async with _http_client(client, httpx.Timeout(10, connect=5)) as session:
            return await _list_models(session, f"{self.base_url}/models", self._headers())

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}


@dataclass(frozen=True)
class OpenAIResponsesProvider:
    base_url: str
    model_id: str
    api_key: str = field(repr=False)

    name: str = "openai"

    async def turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        effort: str,
        *,
        on_text: TextCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        instructions, input_items, previous_response_id = _to_responses_input(messages)
        payload: dict[str, Any] = {
            "model": self.model_id,
            "input": input_items,
            "stream": True,
            "store": True,
            "max_output_tokens": max_tokens,
        }
        if _supports_openai_reasoning(self.model_id):
            payload["reasoning"] = {"effort": effort}
        if instructions:
            payload["instructions"] = instructions
        if previous_response_id:
            payload["previous_response_id"] = previous_response_id
        if tools:
            payload.update(
                {
                    "tools": [_to_responses_tool(tool) for tool in tools],
                    "tool_choice": "auto",
                }
            )

        state: dict[str, Any] = {
            "content": [],
            "reasoning": [],
            "tools": {},
            "response_id": "",
            "refused": False,
        }
        usage = None
        completed = False
        incomplete = False
        async with _http_client(client, httpx.Timeout(900, connect=10)) as session:
            async with _checked_stream(
                session,
                "POST",
                f"{self.base_url}/responses",
                headers=self._headers(),
                json=payload,
            ) as response:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    event = _json_event(data, self.name)
                    event_type = event.get("type")
                    if event_type == "error":
                        raise ProviderProtocolError(
                            "Model provider reported a streaming error.", retryable=True
                        )
                    emitted = _apply_responses_event(state, event)
                    if emitted and on_text:
                        on_text(emitted)
                    _report_reasoning(state, on_reasoning)
                    if event_type == "response.incomplete":
                        response_data = event.get("response") or {}
                        reason = (response_data.get("incomplete_details") or {}).get("reason")
                        usage = response_data.get("usage")
                        if reason == "max_output_tokens":
                            incomplete = True
                            break
                        if reason == "model_context_window_exceeded":
                            raise ProviderOutputTruncated(
                                "The model response reached the selected output limit."
                            )
                        raise ProviderResponseStopped("The model provider stopped the response.")
                    if event_type in {"response.failed", "response.cancelled"}:
                        raise ProviderProtocolError(
                            "Model provider did not complete the response.", retryable=True
                        )
                    if event_type == "response.completed":
                        completed = True
                        response_data = event.get("response") or {}
                        usage = response_data.get("usage")

        if not completed and not incomplete:
            raise ProviderProtocolError(
                "Model provider stream ended before response.completed.", retryable=True
            )
        if state["refused"]:
            raise ProviderResponseStopped("The model provider refused the response.")
        if not state["response_id"]:
            raise ProviderProtocolError("Model provider response did not include an id.")
        message = _finish_message(state)
        message["_provider_response_id"] = state["response_id"]
        if incomplete:
            message["_output_truncated"] = True
        return message, _normalize_responses_usage(usage)

    async def list_models(self, client: httpx.AsyncClient | None = None) -> list[str]:
        async with _http_client(client, httpx.Timeout(10, connect=5)) as session:
            return await _list_models(session, f"{self.base_url}/models", self._headers())

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }


@dataclass(frozen=True)
class AnthropicProvider:
    base_url: str
    model_id: str
    api_key: str = field(repr=False)

    name: str = "anthropic"

    async def turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        effort: str,
        *,
        on_text: TextCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        system, converted_messages = _to_anthropic_messages(messages, self.model_id)
        payload: dict[str, Any] = {
            "model": self.model_id,
            "messages": converted_messages,
            "max_tokens": max_tokens,
            "stream": True,
        }
        resolved_effort = _anthropic_effort(self.model_id, effort)
        if resolved_effort:
            payload["output_config"] = {"effort": resolved_effort}
        if system:
            payload["system"] = system
        if tools:
            payload.update(
                {
                    "tools": [_to_anthropic_tool(tool) for tool in tools],
                    "tool_choice": {"type": "auto"},
                }
            )
        state: dict[str, Any] = {
            "content": [],
            "reasoning": [],
            "tools": {},
            "anthropic_blocks": {},
        }
        input_tokens = 0
        output_tokens = 0
        stop_reason = None
        message_stopped = False
        async with _http_client(client, httpx.Timeout(900, connect=10)) as session:
            async with _checked_stream(
                session,
                "POST",
                f"{self.base_url}/messages",
                headers=self._headers(),
                json=payload,
            ) as response:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = _json_event(line[5:].strip(), self.name)
                    event_type = event.get("type")
                    if event_type == "error":
                        raise ProviderProtocolError(
                            "Model provider reported a streaming error.", retryable=True
                        )
                    if event_type == "message_start":
                        usage = (event.get("message") or {}).get("usage") or {}
                        input_tokens = int(usage.get("input_tokens") or 0)
                        output_tokens = int(usage.get("output_tokens") or 0)
                    elif event_type == "content_block_start":
                        emitted = _start_anthropic_block(state, event)
                        if emitted and on_text:
                            on_text(emitted)
                        _report_reasoning(state, on_reasoning)
                    elif event_type == "content_block_delta":
                        emitted = _apply_anthropic_delta(state, event)
                        if emitted and on_text:
                            on_text(emitted)
                        _report_reasoning(state, on_reasoning)
                    elif event_type == "message_delta":
                        stop_reason = (event.get("delta") or {}).get("stop_reason") or stop_reason
                        usage = event.get("usage") or {}
                        output_tokens = int(usage.get("output_tokens") or output_tokens)
                    elif event_type == "message_stop":
                        message_stopped = True
        if not message_stopped:
            raise ProviderProtocolError(
                "Model provider stream ended before message_stop.", retryable=True
            )
        if stop_reason is None:
            raise ProviderProtocolError(
                "Model provider stream ended without a stop reason.", retryable=True
            )
        usage = {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        if stop_reason in {"max_tokens", "model_context_window_exceeded"}:
            message = _finish_message(state)
            message["_output_truncated"] = True
            # A truncated tool_use block cannot be followed by a valid tool_result.
            message.pop("tool_calls", None)
            if "_anthropic_content" in message:
                message["_anthropic_content"] = [
                    block
                    for block in message["_anthropic_content"]
                    if block.get("type") != "tool_use"
                ]
            return message, usage
        if stop_reason in {"refusal", "pause_turn"}:
            raise ProviderResponseStopped("The model provider stopped the response.")
        if stop_reason not in {"end_turn", "stop_sequence", "tool_use"}:
            raise ProviderProtocolError("Model provider returned an unsupported stop reason.")
        return _finish_message(state), usage

    async def list_models(self, client: httpx.AsyncClient | None = None) -> list[str]:
        async with _http_client(client, httpx.Timeout(10, connect=5)) as session:
            return await _list_models(session, f"{self.base_url}/models", self._headers())

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }


ModelProvider = OpenAICompatibleProvider | OpenAIResponsesProvider | AnthropicProvider


def validate_model_base_url(provider: str, base_url: str) -> str:
    """Validate one provider URL for both startup and runtime settings paths."""
    if not isinstance(provider, str) or provider.strip().lower() not in {
        "local",
        "openai",
        "anthropic",
    }:
        raise ProviderConfigurationError(
            "AGENT_MODEL_PROVIDER must be local, openai, or anthropic."
        )
    provider = provider.strip().lower()
    if not isinstance(base_url, str):
        raise ProviderConfigurationError("Model provider base URL must be a string.")
    base_url = base_url.strip().rstrip("/")
    if not base_url:
        return ""
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
    except ValueError as error:
        raise ProviderConfigurationError("Model provider base URL is invalid.") from error
    hostname = parsed.hostname or ""
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(character.isspace() for character in hostname)
        or port == 0
    ):
        raise ProviderConfigurationError(
            "Model provider base URL must be a plain HTTP(S) URL without credentials, "
            "query, or fragment."
        )
    if provider in {"openai", "anthropic"} and parsed.scheme != "https":
        raise ProviderConfigurationError(
            "OpenAI and Anthropic provider URLs must use HTTPS."
        )
    return base_url


def create_model_provider(
    provider: str,
    base_url: str,
    model_id: str,
    *,
    openai_api_key: str = "",
    anthropic_api_key: str = "",
    local_api_key: str = "",
) -> ModelProvider:
    if not isinstance(provider, str):
        raise ProviderConfigurationError(
            "AGENT_MODEL_PROVIDER must be local, openai, or anthropic."
        )
    provider = provider.strip().lower()
    if provider not in {"local", "openai", "anthropic"}:
        raise ProviderConfigurationError(
            "AGENT_MODEL_PROVIDER must be local, openai, or anthropic."
        )
    if not isinstance(model_id, str) or not model_id.strip():
        raise ProviderConfigurationError("AGENT_MODEL_ID is required.")
    resolved_base_url = base_url or {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com/v1",
    }.get(provider, "")
    resolved_base_url = validate_model_base_url(provider, resolved_base_url)
    if provider == "local":
        if not resolved_base_url:
            raise ProviderConfigurationError(
                "AGENT_MODEL_BASE_URL is required for the local provider."
            )
        return OpenAICompatibleProvider("local", resolved_base_url, model_id, local_api_key)
    if provider == "openai":
        if not openai_api_key:
            raise ProviderConfigurationError(
                "AGENT_OPENAI_API_KEY or OPENAI_API_KEY is required for the OpenAI provider."
            )
        if _supports_audio("openai", model_id):
            return OpenAICompatibleProvider(
                "openai",
                resolved_base_url,
                model_id,
                openai_api_key,
            )
        return OpenAIResponsesProvider(
            resolved_base_url,
            model_id,
            openai_api_key,
        )
    if not anthropic_api_key:
        raise ProviderConfigurationError(
            "AGENT_ANTHROPIC_API_KEY or ANTHROPIC_API_KEY is required for the Anthropic provider."
        )
    return AnthropicProvider(
        resolved_base_url,
        model_id,
        anthropic_api_key,
    )


@asynccontextmanager
async def _http_client(client: httpx.AsyncClient | None, timeout: httpx.Timeout):
    if client:
        yield client
    else:
        async with httpx.AsyncClient(timeout=timeout) as session:
            yield session


@asynccontextmanager
async def _checked_stream(session: httpx.AsyncClient, method: str, url: str, **kwargs: Any):
    try:
        async with session.stream(method, url, **kwargs) as response:
            _raise_for_status(response)
            yield response
    except ProviderHTTPError:
        raise
    except httpx.HTTPError as error:
        raise ProviderHTTPError() from error


def _raise_for_status(response: httpx.Response) -> None:
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        raise ProviderHTTPError(response.status_code) from error


async def _list_models(
    session: httpx.AsyncClient, url: str, headers: dict[str, str]
) -> list[str]:
    try:
        response = await session.get(url, headers=headers)
        _raise_for_status(response)
    except ProviderHTTPError:
        raise
    except httpx.HTTPError as error:
        raise ProviderHTTPError() from error
    try:
        payload = response.json()
    except ValueError as error:
        raise ProviderProtocolError("Model provider returned invalid JSON.") from error
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise ProviderProtocolError("Model provider returned an invalid model list.")
    return [str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")]


def _json_event(data: str, provider: str) -> dict[str, Any]:
    try:
        event = json.loads(data)
    except json.JSONDecodeError as error:
        raise ProviderProtocolError(
            f"{provider} returned invalid streaming JSON."
        ) from error
    if not isinstance(event, dict):
        raise ProviderProtocolError(f"{provider} returned an invalid streaming event.")
    return event


def _report_reasoning(state: dict[str, Any], on_reasoning: ReasoningCallback | None) -> None:
    if on_reasoning is None:
        return
    fragments = state["reasoning"]
    reported = state.get("_reasoning_fragments", 0)
    if len(fragments) > reported:
        state["_reasoning_chars"] = state.get("_reasoning_chars", 0) + sum(
            len(item) for item in fragments[reported:]
        )
        state["_reasoning_fragments"] = len(fragments)
        on_reasoning(state["_reasoning_chars"])


def _apply_openai_delta(state: dict[str, Any], delta: dict[str, Any]) -> str:
    content = delta.get("content")
    emitted = content if isinstance(content, str) else ""
    if emitted:
        state["content"].append(emitted)
    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if isinstance(reasoning, str):
        state["reasoning"].append(reasoning)
    for fragment in delta.get("tool_calls") or []:
        index = int(fragment.get("index", 0))
        target = state["tools"].setdefault(
            index,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        target["id"] += str(fragment.get("id") or "")
        function = fragment.get("function") or {}
        target["function"]["name"] += str(function.get("name") or "")
        arguments = function.get("arguments")
        if arguments:
            target["function"]["arguments"] += (
                arguments
                if isinstance(arguments, str)
                else json.dumps(arguments, ensure_ascii=False)
            )
    return emitted


def _apply_responses_event(state: dict[str, Any], event: dict[str, Any]) -> str:
    event_type = event.get("type")
    response = event.get("response") or {}
    response_id = response.get("id")
    if isinstance(response_id, str) and response_id:
        state["response_id"] = response_id

    if event_type == "response.output_text.delta":
        delta = event.get("delta")
        if isinstance(delta, str) and delta:
            state["content"].append(delta)
            return delta
    if event_type in {
        "response.reasoning_summary_text.delta",
        "response.reasoning_text.delta",
    }:
        delta = event.get("delta")
        if isinstance(delta, str):
            state["reasoning"].append(delta)
    if event_type in {"response.refusal.delta", "response.refusal.done"}:
        state["refused"] = True

    if event_type in {"response.output_item.added", "response.output_item.done"}:
        item = event.get("item") or {}
        if item.get("type") == "function_call":
            index = int(event.get("output_index", 0))
            target = state["tools"].setdefault(
                index,
                {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            target["id"] = str(item.get("call_id") or target["id"])
            target["function"]["name"] = str(
                item.get("name") or target["function"]["name"]
            )
            if event_type == "response.output_item.done" and isinstance(
                item.get("arguments"), str
            ):
                target["function"]["arguments"] = item["arguments"]

    if event_type == "response.function_call_arguments.delta":
        index = int(event.get("output_index", 0))
        target = state["tools"].setdefault(
            index,
            {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            },
        )
        target["function"]["arguments"] += str(event.get("delta") or "")
    elif event_type == "response.function_call_arguments.done":
        index = int(event.get("output_index", 0))
        target = state["tools"].setdefault(
            index,
            {
                "id": "",
                "type": "function",
                "function": {"name": "", "arguments": ""},
            },
        )
        if isinstance(event.get("arguments"), str):
            target["function"]["arguments"] = event["arguments"]

    if event_type == "response.completed":
        for index, item in enumerate(response.get("output") or []):
            if not isinstance(item, dict):
                continue
            if item.get("type") == "function_call":
                target = state["tools"].setdefault(
                    index,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                target["id"] = str(item.get("call_id") or target["id"])
                target["function"]["name"] = str(
                    item.get("name") or target["function"]["name"]
                )
                if isinstance(item.get("arguments"), str):
                    target["function"]["arguments"] = item["arguments"]
        if not state["content"]:
            recovered: list[str] = []
            for item in response.get("output") or []:
                if not isinstance(item, dict) or item.get("type") != "message":
                    continue
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") == "output_text":
                        text = part.get("text")
                        if isinstance(text, str):
                            state["content"].append(text)
                            if text:
                                recovered.append(text)
            return "".join(recovered)
    return ""


def _start_anthropic_block(state: dict[str, Any], event: dict[str, Any]) -> str:
    index = int(event.get("index", 0))
    block = event.get("content_block") or {}
    if block.get("type") in {"thinking", "redacted_thinking", "text", "tool_use"}:
        state.get("anthropic_blocks", {})[index] = dict(block)
    if block.get("type") == "tool_use":
        initial = block.get("input")
        state["tools"][index] = {
            "id": str(block.get("id") or ""),
            "type": "function",
            "function": {
                "name": str(block.get("name") or ""),
                "arguments": json.dumps(initial, ensure_ascii=False) if initial else "",
            },
        }
        return ""
    if block.get("type") == "thinking" and isinstance(block.get("thinking"), str):
        state["reasoning"].append(block["thinking"])
        return ""
    if block.get("type") == "text" and isinstance(block.get("text"), str):
        state["content"].append(block["text"])
        return block["text"]
    return ""


def _apply_anthropic_delta(state: dict[str, Any], event: dict[str, Any]) -> str:
    index = int(event.get("index", 0))
    delta = event.get("delta") or {}
    block = state.get("anthropic_blocks", {}).get(index)
    if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
        state["content"].append(delta["text"])
        if isinstance(block, dict):
            block["text"] = str(block.get("text") or "") + delta["text"]
        return delta["text"]
    if delta.get("type") == "thinking_delta" and isinstance(delta.get("thinking"), str):
        state["reasoning"].append(delta["thinking"])
        if isinstance(block, dict):
            block["thinking"] = str(block.get("thinking") or "") + delta["thinking"]
    if delta.get("type") == "signature_delta" and isinstance(delta.get("signature"), str):
        if isinstance(block, dict):
            block["signature"] = delta["signature"]
    if delta.get("type") == "input_json_delta" and index in state["tools"]:
        state["tools"][index]["function"]["arguments"] += str(delta.get("partial_json") or "")
    return ""


def _finish_message(state: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": "".join(state["content"]) or None}
    reasoning = "".join(state["reasoning"])
    if reasoning:
        message["reasoning_content"] = reasoning
    if state["tools"]:
        message["tool_calls"] = [state["tools"][index] for index in sorted(state["tools"])]
    anthropic_blocks = state.get("anthropic_blocks")
    if isinstance(anthropic_blocks, dict) and anthropic_blocks:
        preserved = []
        for index in sorted(anthropic_blocks):
            block = dict(anthropic_blocks[index])
            if block.get("type") == "tool_use" and index in state["tools"]:
                arguments = state["tools"][index]["function"]["arguments"] or "{}"
                try:
                    block["input"] = json.loads(arguments)
                except json.JSONDecodeError:
                    block["input"] = {}
            preserved.append(block)
        message["_anthropic_content"] = preserved
    return message


def _to_anthropic_tool(tool: dict[str, Any]) -> dict[str, Any]:
    function = tool.get("function") or {}
    return {
        "name": function.get("name"),
        "description": function.get("description", ""),
        "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
    }


def _to_responses_tool(tool: dict[str, Any]) -> dict[str, Any]:
    function = tool.get("function") or {}
    converted = {
        "type": "function",
        "name": function.get("name"),
        "description": function.get("description", ""),
        "parameters": function.get("parameters")
        or {"type": "object", "properties": {}},
    }
    if "strict" in function:
        converted["strict"] = bool(function["strict"])
    return converted


def _to_responses_input(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]], str | None]:
    instructions: list[str] = []
    previous_response_id = None
    previous_index = -1
    for index, message in enumerate(messages):
        if message.get("role") in {"system", "developer"}:
            content = message.get("content")
            if isinstance(content, str) and content:
                instructions.append(content)
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict) or block.get("type") not in {
                        "text",
                        "input_text",
                    }:
                        raise ProviderCapabilityError(
                            "OpenAI instructions support text content only."
                        )
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        instructions.append(text)
        marker = message.get("_provider_response_id")
        if isinstance(marker, str) and marker:
            previous_response_id = marker
            previous_index = index

    converted: list[dict[str, Any]] = []
    for message in messages[previous_index + 1 :]:
        role = message.get("role")
        if role in {"system", "developer"}:
            continue
        content = message.get("content")
        if role == "user":
            converted.append(
                {
                    "role": "user",
                    "content": (
                        [_to_responses_content_block(block) for block in content]
                        if isinstance(content, list)
                        else str(content or "")
                    ),
                }
            )
        elif role == "assistant":
            if isinstance(content, str) and content:
                converted.append({"role": "assistant", "content": content})
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = function.get("arguments") or "{}"
                converted.append(
                    {
                        "type": "function_call",
                        "call_id": str(call.get("id") or ""),
                        "name": str(function.get("name") or ""),
                        "arguments": (
                            arguments
                            if isinstance(arguments, str)
                            else json.dumps(arguments, ensure_ascii=False)
                        ),
                    }
                )
        elif role == "tool":
            output = content
            if isinstance(content, list):
                output = [_to_responses_content_block(block) for block in content]
            elif not isinstance(content, str):
                output = json.dumps(content, ensure_ascii=False)
            converted.append(
                {
                    "type": "function_call_output",
                    "call_id": str(message.get("tool_call_id") or ""),
                    "output": output,
                }
            )
    return "\n\n".join(instructions), converted, previous_response_id


def _to_responses_content_block(block: Any) -> dict[str, Any]:
    if not isinstance(block, dict):
        raise ProviderCapabilityError("Multimodal content blocks must be JSON objects.")
    block_type = block.get("type")
    if block_type in {"input_text", "text"}:
        text = block.get("text")
        if not isinstance(text, str):
            raise ProviderCapabilityError("Text content blocks require a text string.")
        return {"type": "input_text", "text": text}
    if block_type in {"input_image", "image_url"}:
        image = block.get("image_url")
        url = image.get("url") if isinstance(image, dict) else image
        if not isinstance(url, str) or not url:
            raise ProviderCapabilityError("Image content blocks require an image_url.")
        converted = {"type": "input_image", "image_url": url}
        detail = block.get("detail") or (image.get("detail") if isinstance(image, dict) else None)
        if detail:
            converted["detail"] = detail
        return converted
    if block_type == "input_audio":
        raise ProviderCapabilityError(
            "OpenAI Responses currently accepts text, image, and file inputs; "
            "select an OpenAI audio model to use the audio Chat Completions path."
        )
    raise ProviderCapabilityError(f"Unsupported OpenAI Responses content block: {block_type!r}.")


def _normalize_responses_usage(usage: Any) -> dict[str, Any] | None:
    if not isinstance(usage, dict):
        return None
    normalized = dict(usage)
    normalized["prompt_tokens"] = int(usage.get("input_tokens") or 0)
    normalized["completion_tokens"] = int(usage.get("output_tokens") or 0)
    return normalized


def _to_anthropic_messages(
    messages: list[dict[str, Any]],
    model_id: str,
) -> tuple[str, list[dict[str, Any]]]:
    system: list[str] = []
    converted: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            content = message.get("content")
            if isinstance(content, str) and content:
                system.append(content)
            elif isinstance(content, list):
                blocks = _to_anthropic_content(content, model_id)
                if any(block.get("type") != "text" for block in blocks):
                    raise ProviderCapabilityError(
                        "Anthropic system messages support text content only."
                    )
                system.extend(str(block.get("text") or "") for block in blocks)
            continue
        if role == "tool":
            content = message.get("content")
            block = {
                "type": "tool_result",
                "tool_use_id": str(message.get("tool_call_id") or ""),
                "content": (
                    _to_anthropic_content(content, model_id)
                    if isinstance(content, list)
                    else str(content or "")
                ),
            }
            if converted and converted[-1]["role"] == "user" and isinstance(
                converted[-1]["content"], list
            ):
                converted[-1]["content"].append(block)
            else:
                converted.append({"role": "user", "content": [block]})
            continue
        if role == "assistant":
            preserved = message.get("_anthropic_content")
            if isinstance(preserved, list) and preserved:
                converted.append(
                    {
                        "role": "assistant",
                        "content": [dict(block) for block in preserved if isinstance(block, dict)],
                    }
                )
                continue
            blocks: list[dict[str, Any]] = []
            content = message.get("content")
            if isinstance(content, str) and content:
                blocks.append({"type": "text", "text": content})
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                raw_arguments = function.get("arguments") or "{}"
                try:
                    arguments = (
                        raw_arguments
                        if isinstance(raw_arguments, dict)
                        else json.loads(raw_arguments)
                    )
                except (TypeError, json.JSONDecodeError):
                    arguments = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or ""),
                        "name": str(function.get("name") or ""),
                        "input": arguments,
                    }
                )
            if blocks:
                converted.append({"role": "assistant", "content": blocks})
            continue
        if role == "user":
            content = message.get("content") or ""
            converted.append(
                {
                    "role": "user",
                    "content": (
                        _to_anthropic_content(content, model_id)
                        if isinstance(content, list)
                        else content
                    ),
                }
            )
    return "\n\n".join(system), converted


def _to_openai_messages(
    messages: list[dict[str, Any]], provider: str, model_id: str
) -> list[dict[str, Any]]:
    converted = []
    for message in messages:
        copy = dict(message)
        content = copy.get("content")
        if isinstance(content, list):
            copy["content"] = [
                _to_openai_content_block(block, provider, model_id) for block in content
            ]
        converted.append(copy)
    return converted


def _to_openai_content_block(
    block: Any, provider: str, model_id: str
) -> dict[str, Any]:
    if not isinstance(block, dict):
        raise ProviderCapabilityError("Multimodal content blocks must be JSON objects.")
    block_type = block.get("type")
    if block_type in {"input_text", "text"}:
        text = block.get("text")
        if not isinstance(text, str):
            raise ProviderCapabilityError("Text content blocks require a text string.")
        return {"type": "text", "text": text}
    if block_type in {"input_image", "image_url"}:
        image = block.get("image_url")
        if isinstance(image, str):
            image = {"url": image}
            if block.get("detail"):
                image["detail"] = block["detail"]
        if not isinstance(image, dict) or not isinstance(image.get("url"), str):
            raise ProviderCapabilityError("Image content blocks require an image_url.")
        return {"type": "image_url", "image_url": dict(image)}
    if block_type == "input_audio":
        if not _supports_audio(provider, model_id):
            raise ProviderCapabilityError(
                f"Model '{model_id}' via provider '{provider}' does not support input_audio. "
                "Select an audio-capable model."
            )
        audio = block.get("input_audio")
        if not isinstance(audio, dict) or not isinstance(audio.get("data"), str):
            raise ProviderCapabilityError(
                "Audio content blocks require base64 input_audio.data."
            )
        if audio.get("format") not in {"mp3", "wav"}:
            raise ProviderCapabilityError("Audio input format must be mp3 or wav.")
        try:
            base64.b64decode(audio["data"], validate=True)
        except (binascii.Error, ValueError) as error:
            raise ProviderCapabilityError("Audio input contains invalid base64 data.") from error
        return {"type": "input_audio", "input_audio": dict(audio)}
    raise ProviderCapabilityError(f"Unsupported multimodal content block: {block_type!r}.")


def _to_anthropic_content(content: list[Any], model_id: str) -> list[dict[str, Any]]:
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            raise ProviderCapabilityError("Multimodal content blocks must be JSON objects.")
        block_type = block.get("type")
        if block_type in {"input_text", "text"}:
            text = block.get("text")
            if not isinstance(text, str):
                raise ProviderCapabilityError("Text content blocks require a text string.")
            blocks.append({"type": "text", "text": text})
        elif block_type in {"input_image", "image_url"}:
            blocks.append(_to_anthropic_image(block))
        elif block_type == "image" and isinstance(block.get("source"), dict):
            blocks.append(dict(block))
        elif block_type == "input_audio":
            raise ProviderCapabilityError(
                f"Model '{model_id}' via provider 'anthropic' does not support input_audio. "
                "Claude Messages accepts text and image inputs; transcribe audio first."
            )
        else:
            raise ProviderCapabilityError(
                f"Unsupported Anthropic content block: {block_type!r}."
            )
    return blocks


def _to_anthropic_image(block: dict[str, Any]) -> dict[str, Any]:
    image = block.get("image_url")
    url = image.get("url") if isinstance(image, dict) else image
    if not isinstance(url, str) or not url:
        raise ProviderCapabilityError("Image content blocks require an image_url.")
    if url.startswith("data:"):
        header, separator, data = url.partition(",")
        media_type = header[5:-7].lower() if header.endswith(";base64") else ""
        if not separator or media_type not in {
            "image/jpeg",
            "image/png",
            "image/gif",
            "image/webp",
        }:
            raise ProviderCapabilityError(
                "Anthropic base64 images must be JPEG, PNG, GIF, or WebP data URLs."
            )
        try:
            base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ProviderCapabilityError("Image data URL contains invalid base64 data.") from error
        source = {"type": "base64", "media_type": media_type, "data": data}
    elif urlsplit(url).scheme in {"http", "https"}:
        source = {"type": "url", "url": url}
    else:
        raise ProviderCapabilityError("Anthropic images require an HTTP(S) or base64 data URL.")
    return {"type": "image", "source": source}


def _supports_openai_reasoning(model_id: str) -> bool:
    name = model_id.lower().rsplit("/", 1)[-1]
    return "-chat" not in name and name.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))


def _anthropic_effort(model_id: str, effort: str) -> str | None:
    name = model_id.lower().rsplit("/", 1)[-1]
    supported = (
        "fable-5",
        "mythos-5",
        "mythos-preview",
        "opus-4-5",
        "opus-4-6",
        "opus-4-7",
        "opus-4-8",
        "opus-5",
        "sonnet-4-6",
        "sonnet-5",
    )
    if not any(family in name for family in supported):
        return None
    if effort != "xhigh":
        return effort
    if any(
        family in name
        for family in (
            "fable-5",
            "mythos-5",
            "opus-4-7",
            "opus-4-8",
            "opus-5",
            "sonnet-5",
        )
    ):
        return "xhigh"
    if any(family in name for family in ("opus-4-6", "sonnet-4-6")):
        return "max"
    return "high"


def _supports_audio(provider: str, model_id: str) -> bool:
    name = model_id.lower().rsplit("/", 1)[-1]
    if provider == "openai":
        supported = {
            "gpt-audio",
            "gpt-audio-1.5",
            "gpt-audio-mini",
            "gpt-4o-audio-preview",
            "gpt-4o-mini-audio-preview",
        }
        return name in supported or any(name.startswith(f"{model}-20") for model in supported)
    if provider == "local":
        return any(
            name == family or name.startswith(f"{family}-")
            for family in ("qwen-omni", "qwen2.5-omni", "qwen3-omni")
        )
    return False
