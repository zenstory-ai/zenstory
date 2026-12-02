"""Single source of truth for Responses and Chat Completions wire serialization.

Shared by stream adapters, failover prechecks, and ``agent/loop/compaction.py``.
Preserves exact key order and field parity with ``wire_parity_golden.json`` so KV
prefix caches and Redis ``wire_prefix_cache`` entries remain byte-compatible.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

from agent.tools.registry import get_exposed_tools

if TYPE_CHECKING:
    from agent.core.llm_providers import ModelProvider

# Legacy placeholder ID stripped when reading older Redis wire_prefix_cache entries.
FAKE_RESPONSES_ID = "__fake_id__"

_DEFAULT_PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": True,
}


def _iter_named_tools(
    tools: Sequence[dict[str, Any]] | None,
) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for tool_schema in get_exposed_tools() if tools is None else tools:
        name = str(tool_schema.get("name") or "").strip()
        if not name:
            continue
        schema = tool_schema.get("input_schema")
        params = schema if isinstance(schema, dict) else dict(_DEFAULT_PARAMS_SCHEMA)
        yield name, str(tool_schema.get("description") or ""), params


def _extract_reasoning_text(item: dict[str, Any]) -> str | None:
    """Extract plain reasoning text from Chat ``summary`` or Responses ``content``."""
    for field_name, required_type in (("summary", None), ("content", "reasoning_text")):
        entries = item.get(field_name)
        if not isinstance(entries, list) or not entries:
            continue
        parts = [
            part["text"]
            for part in entries
            if isinstance(part, dict)
            and (required_type is None or part.get("type") == required_type)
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
            detail = "high" if part.get("detail") == "original" else part.get("detail", "auto")
            out.append({"type": "image_url", "image_url": {"url": image_url, "detail": detail}})
        elif ptype == "input_audio" and not text_only:
            audio = part.get("input_audio")
            if not isinstance(audio, dict) or not audio.get("data") or not audio.get("format"):
                raise ValueError(f"input_audio requires data and format: {part!r}")
            out.append(
                {
                    "type": "input_audio",
                    "input_audio": {"data": audio["data"], "format": audio["format"]},
                }
            )
        elif ptype == "input_file" and not text_only:
            if part.get("file_data"):
                file_data: dict[str, Any] = {"file_data": part["file_data"]}
            elif part.get("file_id"):
                file_data = {"file_id": part["file_id"]}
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
        # Key order preserved for wire_parity_golden.json / KV prefix stability.
        return [
            {
                "name": name,
                "parameters": params,
                "strict": False,
                "type": "function",
                "description": description,
            }
            for name, description, params in _iter_named_tools(tools)
        ]

    @classmethod
    def serialize_tools_chat(
        cls,
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": params,
                    "strict": False,
                },
            }
            for name, description, params in _iter_named_tools(tools)
        ]

    @classmethod
    def to_responses_input(cls, items: str | Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert canonical items to ``/v1/responses`` ``input`` without mutating inputs.

        Preserves Responses ``reasoning`` items with opaque ``encrypted_content``, drops
        synthetic Chat ``reasoning`` items, and strips legacy ``__fake_id__`` / ``provider_data``.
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
        """Convert canonical items to ``/v1/chat/completions`` ``messages`` (exact golden parity)."""
        result: list[dict[str, Any]] = []
        if system_prompt:
            result.append({"content": system_prompt, "role": "system"})
        if isinstance(items, str):
            result.append({"role": "user", "content": items})
            return result

        current_assistant_msg: dict[str, Any] | None = None
        pending_reasoning_content: str | None = None

        def flush_assistant(*, clear_pending_reasoning: bool = True) -> None:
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

        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"Unsupported non-dict item in chat conversion: {item!r}")

            item_type = item.get("type")

            if item_type == "reasoning":
                flush_assistant(clear_pending_reasoning=True)
                if replay_reasoning:
                    pending_reasoning_content = _extract_reasoning_text(item)
                continue

            if item_type == "message" and item.get("role") == "assistant":
                raw_content = item.get("content")
                if isinstance(raw_content, str) and "status" not in item and "id" not in item:
                    flush_assistant(clear_pending_reasoning=True)
                    result.append({"role": "assistant", "content": raw_content})
                    continue

                flush_assistant(clear_pending_reasoning=False)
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
                            if isinstance(text := part.get("text"), str):
                                text_segments.append(text)
                        elif ptype == "refusal":
                            if isinstance(refusal := part.get("refusal"), str):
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
                # Keep "content": None (JSON null) when tool calls have no preceding assistant text.
                if current_assistant_msg is None:
                    current_assistant_msg = {"role": "assistant", "content": None, "tool_calls": []}
                apply_pending_reasoning(current_assistant_msg)
                raw_args = item.get("arguments")
                current_assistant_msg["tool_calls"].append(
                    {
                        "id": str(item.get("call_id") or ""),
                        "type": "function",
                        "function": {
                            "name": str(item.get("name") or ""),
                            "arguments": raw_args if isinstance(raw_args, str) and raw_args else "{}",
                        },
                    }
                )
                continue

            if item_type == "function_call_output":
                flush_assistant(clear_pending_reasoning=True)
                raw_output = item.get("output")
                result.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(item.get("call_id") or ""),
                        "content": (
                            raw_output
                            if isinstance(raw_output, str)
                            else _convert_content_parts(raw_output, text_only=True)
                        ),
                    }
                )
                continue

            if "role" in item and "content" in item:
                role = item["role"]
                flush_assistant(clear_pending_reasoning=True)
                if role not in ("user", "system", "developer", "assistant"):
                    raise ValueError(f"Unexpected role in message item: {role!r}")
                result.append(
                    {
                        "role": role,
                        "content": _convert_content_parts(item["content"], text_only=role != "user"),
                    }
                )
                continue

            raise ValueError(f"Unhandled item type or structure: {item!r}")

        flush_assistant(clear_pending_reasoning=True)
        return result

    @classmethod
    def rejects_missing_tool_turn_reasoning(cls, provider: ModelProvider, items: Any) -> bool:
        """Whether ``provider`` (e.g. DeepSeek thinking) rejects missing tool-turn ``reasoning_content``."""
        if not provider.kind.requires_tool_turn_reasoning or isinstance(items, str):
            return False
        try:
            messages = cls.to_chat_messages("", items, replay_reasoning=True)
        except Exception:  # noqa: BLE001
            return False
        last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
        return any(
            m.get("role") == "assistant" and m.get("tool_calls") and not m.get("reasoning_content")
            for m in messages[last_user + 1 :]
        )
