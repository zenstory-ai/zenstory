"""Single source of truth for Responses and Chat Completions wire serialization.

Shared by the native runtime stream adapters, failover prechecks, and (in PR 2)
``agent/loop/compaction.py``. Preserves exact key order and field parity with
``openai-agents 0.21`` so KV prompt-prefix caches and rolling-deploy Redis
``wire_prefix_cache`` entries remain byte-compatible across backends.

Zero ``agents.*`` imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from agent.tools.registry import get_exposed_tools

if TYPE_CHECKING:
    from agent.core.llm_providers import ModelProvider

# Placeholder ID emitted by legacy openai-agents Chat Completions paths; never emitted
# by native adapters and always stripped when reading legacy Redis cache entries.
FAKE_RESPONSES_ID = "__fake_id__"


def _extract_params_schema(tool_schema: dict[str, Any]) -> dict[str, Any]:
    schema = tool_schema.get("input_schema")
    if isinstance(schema, dict):
        return schema
    return {"type": "object", "properties": {}, "additionalProperties": True}


def _extract_reasoning_text(item: dict[str, Any]) -> str | None:
    """Extract plain reasoning text from either Chat ``summary`` or Responses ``content``."""
    summary = item.get("summary")
    if isinstance(summary, list) and summary:
        parts = [
            part["text"]
            for part in summary
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]
        ]
        if parts:
            return "\n".join(parts)

    content = item.get("content")
    if isinstance(content, list) and content:
        parts = [
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "reasoning_text"
            and isinstance(part.get("text"), str)
            and part["text"]
        ]
        if parts:
            return "\n".join(parts)
    return None


def _convert_content_parts(content: Any, *, text_only: bool = False) -> Any:
    """Convert Responses-style input content into Chat Completions message content."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)

    out: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype in ("input_text", "text", "output_text"):
            out.append({"type": "text", "text": str(part.get("text") or "")})
        elif ptype == "input_image" and not text_only:
            image_url = part.get("image_url")
            if not image_url:
                raise ValueError(f"Only image URLs are supported for input_image: {part!r}")
            detail = part.get("detail", "auto")
            if detail == "original":
                detail = "high"
            out.append({"type": "image_url", "image_url": {"url": image_url, "detail": detail}})
        elif ptype == "input_audio" and not text_only:
            audio_payload = part.get("input_audio")
            if not isinstance(audio_payload, dict) or not audio_payload.get("data") or not audio_payload.get("format"):
                raise ValueError(f"input_audio requires data and format: {part!r}")
            out.append(
                {
                    "type": "input_audio",
                    "input_audio": {
                        "data": audio_payload["data"],
                        "format": audio_payload["format"],
                    },
                }
            )
        elif ptype == "input_file" and not text_only:
            file_data: dict[str, Any] = {}
            if part.get("file_data"):
                file_data["file_data"] = part["file_data"]
            elif part.get("file_id"):
                file_data["file_id"] = part["file_id"]
            else:
                raise ValueError(f"Only file_data or file_id is supported for input_file: {part!r}")
            if part.get("filename"):
                file_data["filename"] = part["filename"]
            out.append({"type": "file", "file": file_data})
        elif not text_only:
            raise ValueError(f"Unknown content part type in chat conversion: {part!r}")
    return out


class ItemWireConverter:
    """Stateless wire converter shared across Responses and Chat Completions surfaces."""

    @classmethod
    def serialize_tools_responses(
        cls,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Serialize tools for ``/v1/responses`` with exact SDK key order and fields."""
        source = get_exposed_tools() if tools is None else tools
        serialized: list[dict[str, Any]] = []
        for tool_schema in source:
            name = str(tool_schema.get("name") or "").strip()
            if not name:
                continue
            serialized.append(
                {
                    "name": name,
                    "parameters": _extract_params_schema(tool_schema),
                    "strict": False,
                    "type": "function",
                    "description": str(tool_schema.get("description") or ""),
                }
            )
        return serialized

    @classmethod
    def serialize_tools_chat(
        cls,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Serialize tools for ``/v1/chat/completions`` with exact SDK key order and ``strict: False``."""
        source = get_exposed_tools() if tools is None else tools
        serialized: list[dict[str, Any]] = []
        for tool_schema in source:
            name = str(tool_schema.get("name") or "").strip()
            if not name:
                continue
            serialized.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": str(tool_schema.get("description") or ""),
                        "parameters": _extract_params_schema(tool_schema),
                        "strict": False,
                    },
                }
            )
        return serialized

    @classmethod
    def to_responses_input(
        cls,
        items: str | Sequence[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Convert canonical items to ``/v1/responses`` ``input`` list without mutating inputs.

        - Preserves valid Responses ``reasoning`` items (those carrying ``encrypted_content``
          and no ``provider_data``), ``message``, ``function_call``, ``function_call_output``,
          and shorthand ``user``/``assistant`` dicts.
        - Drops Chat Completions synthetic ``reasoning`` items (containing ``provider_data``
          or missing ``encrypted_content``).
        - Strips legacy ``id == "__fake_id__"`` and ``provider_data`` keys for rolling-deploy
          cross-read compatibility with Redis ``wire_prefix_cache``.
        """
        if isinstance(items, str):
            return [{"role": "user", "content": items}]

        cleaned: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                cleaned.append(item)
                continue
            if item.get("type") == "reasoning" and (
                item.get("provider_data") or not item.get("encrypted_content")
            ):
                continue
            if item.get("id") == FAKE_RESPONSES_ID or "provider_data" in item:
                cleaned.append(
                    {
                        k: v
                        for k, v in item.items()
                        if k != "provider_data" and not (k == "id" and v == FAKE_RESPONSES_ID)
                    }
                )
            else:
                cleaned.append(dict(item))
        return cleaned

    @classmethod
    def to_chat_messages(
        cls,
        system_prompt: str | None,
        items: str | Sequence[dict[str, Any]],
        *,
        replay_reasoning: bool = True,
    ) -> list[dict[str, Any]]:
        """Convert canonical items to ``/v1/chat/completions`` ``messages`` list.

        Exact byte-level parity with ``OpenAIChatCompletionsModel`` +
        ``bridge_responses_reasoning_for_chat_completions`` + ``Converter.items_to_messages``:
        - Prepends ``{"content": system_prompt, "role": "system"}`` when ``system_prompt`` is non-empty.
        - Extracts reasoning from both Responses ``content[].reasoning_text`` and Chat
          ``summary[].summary_text`` and attaches it as ``reasoning_content`` on the
          following assistant message.
        - Merges consecutive ``function_call`` items into one assistant message's ``tool_calls``,
          with ``"content": None`` (JSON ``null``) when no assistant text precedes them.
        - Flattens ``type="message"`` assistant items (with or without ``id``) to
          ``role="assistant"`` and converts ``function_call_output`` to ``role="tool"``.
        """
        result: list[dict[str, Any]] = []
        if system_prompt:
            result.append({"content": system_prompt, "role": "system"})

        if isinstance(items, str):
            result.append({"role": "user", "content": items})
            return result

        current_assistant_msg: dict[str, Any] | None = None
        pending_reasoning_content: str | None = None

        def flush_assistant_message(*, clear_pending_reasoning: bool = True) -> None:
            nonlocal current_assistant_msg, pending_reasoning_content
            if current_assistant_msg is not None:
                if not current_assistant_msg.get("tool_calls"):
                    current_assistant_msg.pop("tool_calls", None)
                result.append(current_assistant_msg)
                current_assistant_msg = None
            if clear_pending_reasoning:
                pending_reasoning_content = None

        def apply_pending_reasoning(assistant_msg: dict[str, Any]) -> None:
            nonlocal pending_reasoning_content
            if pending_reasoning_content:
                assistant_msg["reasoning_content"] = pending_reasoning_content
                pending_reasoning_content = None

        def ensure_assistant_message() -> dict[str, Any]:
            nonlocal current_assistant_msg
            if current_assistant_msg is None:
                current_assistant_msg = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [],
                }
            apply_pending_reasoning(current_assistant_msg)
            return current_assistant_msg

        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Unsupported non-dict item in chat conversion: {item!r}")

            item_type = item.get("type")

            if item_type == "reasoning":
                flush_assistant_message(clear_pending_reasoning=True)
                if replay_reasoning:
                    pending_reasoning_content = _extract_reasoning_text(item)
                continue

            if item_type == "message" and item.get("role") == "assistant":
                raw_content = item.get("content")
                # Shorthand EasyInputMessage with explicit type="message" and string content
                if isinstance(raw_content, str) and "status" not in item and "id" not in item:
                    flush_assistant_message(clear_pending_reasoning=True)
                    result.append({"role": "assistant", "content": raw_content})
                    continue

                # Canonical / Responses output message (with or without "id")
                flush_assistant_message(clear_pending_reasoning=False)
                new_asst: dict[str, Any] = {"role": "assistant"}
                text_segments: list[str] = []
                if isinstance(raw_content, str):
                    text_segments.append(raw_content)
                elif isinstance(raw_content, list):
                    for part in raw_content:
                        if not isinstance(part, dict):
                            continue
                        ptype = part.get("type")
                        if ptype in ("output_text", "input_text", "text"):
                            text = part.get("text")
                            if isinstance(text, str):
                                text_segments.append(text)
                        elif ptype == "refusal":
                            refusal = part.get("refusal")
                            if isinstance(refusal, str):
                                new_asst["refusal"] = refusal
                        else:
                            raise ValueError(f"Unknown content type in assistant message: {part!r}")
                if text_segments:
                    new_asst["content"] = "\n".join(text_segments)
                new_asst["tool_calls"] = []
                apply_pending_reasoning(new_asst)
                current_assistant_msg = new_asst
                continue

            if item_type == "function_call":
                asst = ensure_assistant_message()
                raw_args = item.get("arguments")
                arguments = raw_args if isinstance(raw_args, str) and raw_args else "{}"
                asst["tool_calls"].append(
                    {
                        "id": str(item.get("call_id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(item.get("name") or ""),
                            "arguments": arguments,
                        },
                    }
                )
                continue

            if item_type == "function_call_output":
                flush_assistant_message(clear_pending_reasoning=True)
                raw_output = item.get("output")
                output_content = (
                    raw_output
                    if isinstance(raw_output, str)
                    else _convert_content_parts(raw_output, text_only=True)
                )
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(item.get("call_id") or ""),
                        "content": output_content,
                    }
                )
                continue

            if "role" in item and "content" in item:
                role = item["role"]
                content = item["content"]
                flush_assistant_message(clear_pending_reasoning=True)
                if role == "user":
                    result.append(
                        {
                            "role": "user",
                            "content": _convert_content_parts(content, text_only=False),
                        }
                    )
                elif role in ("system", "developer", "assistant"):
                    result.append(
                        {
                            "role": role,
                            "content": _convert_content_parts(content, text_only=True),
                        }
                    )
                else:
                    raise ValueError(f"Unexpected role in message item: {role!r}")
                continue

            raise ValueError(f"Unhandled item type or structure: {item!r}")

        flush_assistant_message(clear_pending_reasoning=True)
        return result

    @classmethod
    def rejects_missing_tool_turn_reasoning(
        cls,
        provider: ModelProvider,
        items: Any,
    ) -> bool:
        """Whether ``provider`` would reject ``items`` with HTTP 400 for missing tool-turn reasoning.

        DeepSeek in thinking mode rejects an assistant tool-call message after the last
        ``user`` message when ``reasoning_content`` is missing/empty. Checked against the
        exact ``to_chat_messages("", items)`` wire payload; conversion errors fail open
        (return ``False``) to preserve existing failover behavior.
        """
        if not provider.kind.requires_tool_turn_reasoning or isinstance(items, str):
            return False
        try:
            messages = cls.to_chat_messages("", items, replay_reasoning=True)
        except Exception:  # noqa: BLE001
            return False
        last_user = max(
            (i for i, m in enumerate(messages) if m.get("role") == "user"),
            default=-1,
        )
        return any(
            m.get("role") == "assistant"
            and m.get("tool_calls")
            and not m.get("reasoning_content")
            for m in messages[last_user + 1 :]
        )
