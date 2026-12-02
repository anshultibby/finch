"""Tests for provider-safe image normalization in tool results and user messages."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.agent.llm_stream import (
    normalize_images_for_provider,
    normalize_tool_calls_for_provider,
)


PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _anthropic_img_tool_msg(tc_id="call_1", filename="chart.png"):
    return {
        "role": "tool",
        "tool_call_id": tc_id,
        "name": "read_chat_file",
        "content": [
            {"type": "text", "text": f"Image file '{filename}' contents:"},
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": PNG_B64},
            },
        ],
    }


def test_anthropic_and_native_gemini_keep_native_tool_images():
    msgs = [
        {"role": "user", "content": "Inspect chart.png"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_chat_file", "arguments": "{}"}}]},
        _anthropic_img_tool_msg(),
    ]
    assert normalize_images_for_provider(msgs, "anthropic/claude-sonnet-5-5") == msgs
    assert normalize_images_for_provider(msgs, "gemini/gemini-4-neon") == msgs
    assert normalize_images_for_provider(msgs, "agy/gemini-4-neon-high") == msgs


def test_openai_compat_providers_hoist_tool_image_to_user_message():
    msgs = [
        {"role": "user", "content": "Inspect chart.png"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_chat_file", "arguments": "{}"}}]},
        _anthropic_img_tool_msg(),
    ]
    for model in ("gpt-5", "zai/glm-5.1", "openai/gemini-4-neon"):
        out = normalize_images_for_provider(msgs, model)
        assert len(out) == 4
        # Tool message stays strictly text
        assert out[2]["role"] == "tool"
        assert out[2]["tool_call_id"] == "call_1"
        assert all(b["type"] == "text" for b in out[2]["content"])
        # Hoisted user message carries OpenAI image_url
        assert out[3]["role"] == "user"
        img_blocks = [b for b in out[3]["content"] if b.get("type") == "image_url"]
        assert len(img_blocks) == 1
        assert img_blocks[0]["image_url"]["url"] == f"data:image/png;base64,{PNG_B64}"


def test_parallel_tool_calls_keep_all_tool_results_contiguous_before_user_image():
    msgs = [
        {"role": "user", "content": "Read both files"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_chat_file", "arguments": "{}"}},
                {"id": "call_2", "type": "function", "function": {"name": "bash", "arguments": "{}"}},
            ],
        },
        _anthropic_img_tool_msg("call_1", "chart1.png"),
        {"role": "tool", "tool_call_id": "call_2", "name": "bash", "content": [{"type": "text", "text": "ok"}]},
    ]
    out = normalize_images_for_provider(msgs, "gpt-5")
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "tool", "user"]
    assert out[2]["tool_call_id"] == "call_1"
    assert out[3]["tool_call_id"] == "call_2"
    assert any(b.get("type") == "image_url" for b in out[4]["content"])


def test_merges_hoisted_image_into_following_user_message_without_consecutive_users():
    msgs = [
        {"role": "user", "content": "Inspect chart.png"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_chat_file", "arguments": "{}"}}]},
        _anthropic_img_tool_msg(),
        {"role": "user", "content": "Now explain the outlier"},
    ]
    out = normalize_images_for_provider(msgs, "gpt-5")
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "user"]
    assert any(b.get("type") == "image_url" for b in out[3]["content"])
    assert any(b.get("text") == "Now explain the outlier" for b in out[3]["content"])


def test_idempotent_across_repeated_calls():
    msgs = [
        {"role": "user", "content": "Inspect chart.png"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "read_chat_file", "arguments": "{}"}}]},
        _anthropic_img_tool_msg(),
    ]
    once = normalize_images_for_provider(msgs, "gpt-5")
    twice = normalize_images_for_provider(once, "gpt-5")
    assert once == twice


def test_promotes_legacy_extra_content_thought_signature_for_native_gemini():
    msgs = [
        {"role": "user", "content": "Check AAPL"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_legacy_1",
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{}"},
                    "extra_content": {"google": {"thought_signature": "QUFBQQ=="}},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_legacy_1", "name": "bash", "content": "ok"},
    ]
    out = normalize_tool_calls_for_provider(msgs, "gemini/gemini-4-neon")
    assert out[1]["tool_calls"][0]["provider_specific_fields"] == {"thought_signature": "QUFBQQ=="}


def test_strips_gemini_thought_metadata_and_id_suffix_for_anthropic():
    thought_id = "call_abc123__thought__CiUB+8/0=="
    msgs = [
        {"role": "user", "content": "Check AAPL"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": thought_id,
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{}"},
                    "provider_specific_fields": {"thought_signature": "CiUB+8/0=="},
                    "extra_content": {"google": {"thought_signature": "CiUB+8/0=="}},
                }
            ],
        },
        {"role": "tool", "tool_call_id": thought_id, "name": "bash", "content": "ok"},
    ]
    out = normalize_tool_calls_for_provider(msgs, "anthropic/claude-sonnet-5-5")
    tc = out[1]["tool_calls"][0]
    assert tc["id"] == "call_abc123"
    assert "provider_specific_fields" not in tc
    assert "extra_content" not in tc
    assert out[2]["tool_call_id"] == "call_abc123"
