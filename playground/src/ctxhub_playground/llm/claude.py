"""Claude adapter (official ``anthropic`` SDK, Messages API, streaming).

* Default model ``claude-opus-5-5`` with adaptive thinking and an explicit effort.
* Streams text deltas to the UI; tool inputs use eager input streaming, so the
  agent validates every tool input itself (see ``tools.py``).
* Server-side refusal fallback (``fallbacks="default"``) is enabled; a final
  refusal is surfaced as a :class:`ModelError`.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import anthropic

from .base import ModelError, ModelTurn, ToolCall

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_PRE_FALLBACK_DROP = {"thinking", "redacted_thinking", "tool_use"}


class ClaudeModel:
    name = "claude"

    def __init__(
        self,
        *,
        model: str = "claude-opus-5-5",
        effort: str = "medium",
        max_tokens: int = 64000,
        client: Any | None = None,
        use_fallbacks: bool = True,
    ) -> None:
        self.model_id = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.use_fallbacks = use_fallbacks
        self.client = client or anthropic.Anthropic()

    def stream_turn(
        self,
        *,
        system: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        context: Any = None,
    ) -> Generator[dict[str, Any], None, ModelTurn]:
        params: dict[str, Any] = {
            "model": self.model_id,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
        }
        if tools:
            params["tools"] = [{**t, "eager_input_streaming": True} for t in tools]
        if self.use_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"

        json_retries = 0
        while True:
            streamed_text = False
            try:
                with self.client.beta.messages.stream(**params) as stream:
                    for event in stream:
                        if event.type == "text" and event.text:
                            streamed_text = True
                            yield {"type": "text_delta", "text": event.text}
                    final = stream.get_final_message()
                break
            except ValueError:
                # Tool-input JSON the SDK could not parse at all (eager streaming). The
                # tool_use block never completed, so re-issue the turn (bounded).
                json_retries += 1
                if streamed_text:
                    yield {"type": "text_reset"}
                if json_retries > 2:
                    raise ModelError("The model produced unparseable tool input three times in a row.") from None
            except anthropic.AuthenticationError as exc:
                raise ModelError("Anthropic authentication failed; check ANTHROPIC_API_KEY or `ant auth login`.") from exc
            except anthropic.RateLimitError as exc:
                raise ModelError("Rate limited by the Anthropic API (after retries); try again shortly.") from exc
            except anthropic.BadRequestError as exc:
                raise ModelError(f"Anthropic API rejected the request: {exc.message}") from exc
            except anthropic.APIStatusError as exc:
                raise ModelError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
            except anthropic.APIConnectionError as exc:
                raise ModelError("Could not reach the Anthropic API.") from exc

        if final.stop_reason == "refusal":
            category = getattr(getattr(final, "stop_details", None), "category", None)
            raise ModelError(f"The model declined this request (category: {category or 'unspecified'}).")

        content = echo_safe_content([_block_param(b) for b in final.content])
        tool_calls = [ToolCall(id=b["id"], name=b["name"], input=b.get("input")) for b in content if b["type"] == "tool_use"]
        if final.stop_reason == "max_tokens" and tool_calls:
            raise ModelError("The response hit max_tokens while writing a tool call; nothing was executed.")
        text = "".join(b.get("text", "") for b in content if b["type"] == "text")
        usage = final.usage.to_dict(mode="json") if getattr(final, "usage", None) else None
        return ModelTurn(
            content=content,
            stop_reason=final.stop_reason or "end_turn",
            text=text,
            tool_calls=tool_calls,
            model=getattr(final, "model", self.model_id),
            usage=usage,
        )


def _block_param(block: Any) -> dict[str, Any]:
    data = block.to_dict(mode="json") if hasattr(block, "to_dict") else dict(block)
    return {k: v for k, v in data.items() if v is not None}


def echo_safe_content(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply the fallback echo rule before a block list is replayed.

    After a mid-output fallback, thinking / redacted_thinking / tool_use blocks that
    appear *before* the final ``fallback`` block are omitted; the ``fallback`` block
    itself stays exactly where it was, and everything after it is kept.
    """
    last_fallback = max((i for i, b in enumerate(content) if b.get("type") == "fallback"), default=-1)
    if last_fallback < 0:
        return content
    return [b for i, b in enumerate(content) if i >= last_fallback or b.get("type") not in _PRE_FALLBACK_DROP]
