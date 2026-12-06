"""NEW tests for the ported GeminiProvider (google-genai rewrite).

Covers the pure helpers and the call flow via an injected fake client (no SDK,
no network): retry/backoff, error->AppError mapping, tool-call extraction,
thought-signature passthrough, and the embedding empty-vector guard.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.errors import AppError
from app.providers.ai import gemini_provider as gp
from app.providers.ai.gemini_provider import (
    GeminiProvider,
    _extract_text,
    _extract_usage,
    _is_retryable,
    _normalize_parts,
    _parse_image_keywords,
    _to_sdk_contents,
)


# --- pure helpers ----------------------------------------------------------


def test_parse_image_keywords_valid_json():
    assert _parse_image_keywords('{"keywords":"  blue jacket "}') == "blue jacket"


def test_parse_image_keywords_empty_keywords():
    assert _parse_image_keywords('{"keywords":""}') == ""


def test_parse_image_keywords_non_json_strips_fences():
    # JSON.parse fails -> raw stripped of code fences, trimmed (NOT re-parsed).
    assert _parse_image_keywords('```json\n{"keywords":"x"}```') == '{"keywords":"x"}'


def test_parse_image_keywords_keywords_not_string():
    assert _parse_image_keywords('{"keywords":123}') == '{"keywords":123}'


def test_extract_text_joins_and_trims():
    parts = [SimpleNamespace(text="  hello "), SimpleNamespace(text="world  ")]
    assert _extract_text(parts) == "hello world"


def test_extract_text_ignores_missing_text():
    parts = [SimpleNamespace(text=None), SimpleNamespace(text="hi")]
    assert _extract_text(parts) == "hi"


def test_extract_usage_defaults_and_total_fallback():
    usage = SimpleNamespace(
        prompt_token_count=10, candidates_token_count=5, thoughts_token_count=2,
        total_token_count=None,
    )
    assert _extract_usage(usage) == {
        "promptTokens": 10, "candidatesTokens": 5, "thoughtsTokens": 2, "totalTokens": 17,
    }


def test_extract_usage_all_missing():
    assert _extract_usage(None) == {
        "promptTokens": 0, "candidatesTokens": 0, "thoughtsTokens": 0, "totalTokens": 0,
    }


def test_is_retryable_status_and_transport():
    assert _is_retryable(SimpleNamespace(code=429)) is True  # type: ignore[arg-type]
    assert _is_retryable(SimpleNamespace(code=503)) is True  # type: ignore[arg-type]
    assert _is_retryable(SimpleNamespace(code=500)) is False  # type: ignore[arg-type]
    assert _is_retryable(SimpleNamespace(code=400)) is False  # type: ignore[arg-type]
    assert _is_retryable(httpx.ConnectError("boom")) is True


def test_to_sdk_contents_translates_camel_to_snake():
    contents = [
        {"role": "user", "parts": [{"text": "hi"}]},
        {
            "role": "model",
            "parts": [
                {"functionCall": {"name": "search_products", "args": {"query": "x"}}, "thoughtSignature": b"sig"},
            ],
        },
        {
            "role": "user",
            "parts": [
                {"functionResponse": {"name": "search_products", "response": {"ok": True}}},
            ],
        },
    ]
    out = _to_sdk_contents(contents)
    assert out[0] == {"role": "user", "parts": [{"text": "hi"}]}
    assert out[1]["parts"][0] == {
        "function_call": {"name": "search_products", "args": {"query": "x"}},
        "thought_signature": b"sig",
    }
    assert out[2]["parts"][0] == {
        "function_response": {"name": "search_products", "response": {"ok": True}}
    }


def test_to_sdk_contents_passes_through_function_call_and_response_ids():
    contents = [
        {
            "role": "model",
            "parts": [{"functionCall": {"name": "search_products", "args": {}, "id": "fc1"}}],
        },
        {
            "role": "user",
            "parts": [{"functionResponse": {"name": "search_products", "response": {"ok": True}, "id": "fc1"}}],
        },
    ]
    out = _to_sdk_contents(contents)
    assert out[0]["parts"][0]["function_call"] == {"name": "search_products", "args": {}, "id": "fc1"}
    assert out[1]["parts"][0]["function_response"] == {
        "name": "search_products", "response": {"ok": True}, "id": "fc1",
    }


def test_normalize_parts_text_and_function_call():
    parts = [
        SimpleNamespace(text="hi", function_call=None, thought_signature=b"s1"),
        SimpleNamespace(
            text=None,
            function_call=SimpleNamespace(name="search_products", args={"query": "x"}),
            thought_signature=b"s2",
        ),
    ]
    assert _normalize_parts(parts) == [
        {"text": "hi", "thoughtSignature": b"s1"},
        {"thoughtSignature": b"s2", "functionCall": {"name": "search_products", "args": {"query": "x"}}},
    ]


def test_normalize_parts_includes_function_call_id_when_present():
    parts = [
        SimpleNamespace(
            text=None,
            function_call=SimpleNamespace(name="search_products", args={"query": "x"}, id="fc1"),
            thought_signature=None,
        ),
    ]
    assert _normalize_parts(parts) == [
        {
            "thoughtSignature": None,
            "functionCall": {"name": "search_products", "args": {"query": "x"}, "id": "fc1"},
        },
    ]


# --- flow (fake client) ----------------------------------------------------


def _part_text(text, ts=None):
    return SimpleNamespace(text=text, function_call=None, thought_signature=ts)


def _part_fc(name, args, ts=None, call_id=None):
    return SimpleNamespace(
        text=None, function_call=SimpleNamespace(name=name, args=args, id=call_id), thought_signature=ts
    )


def _resp(parts=(), usage=None):
    content = SimpleNamespace(parts=list(parts))
    return SimpleNamespace(candidates=[SimpleNamespace(content=content)], usage_metadata=usage)


class _FakeAPIError(Exception):
    def __init__(self, code):
        super().__init__(f"api error {code}")
        self.code = code


class _FakeModels:
    def __init__(self, gen=None, embed=None):
        self._gen = list(gen or [])
        self._embed = list(embed or [])
        self.gen_calls = []
        self.embed_calls = []

    def generate_content(self, *, model, contents, config):
        self.gen_calls.append({"model": model, "contents": contents, "config": config})
        item = self._gen.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def embed_content(self, *, model, contents, config):
        self.embed_calls.append({"model": model, "contents": contents, "config": config})
        item = self._embed.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(gen=None, embed=None):
    return SimpleNamespace(models=_FakeModels(gen=gen, embed=embed))


_SETTINGS = SimpleNamespace(
    gemini_api_key="key", gemini_model="test-model",
    gemini_embedding_model="embed-model", gemini_embedding_dimensions=8,
    # Deliberately distinct from gemini_model so the image-match call can be
    # asserted to use its OWN configured model, not the chat one.
    gemini_image_match_model="image-match-model",
)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(gp.time, "sleep", lambda _s: None)


def _provider(client):
    return GeminiProvider(client=client, settings=_SETTINGS)


def test_generate_text_returns_trimmed_text():
    client = _client(gen=[_resp([_part_text("  hello  ")])])
    result = _provider(client).generate_text(prompt="hi")
    assert result == "hello"
    call = client.models.gen_calls[0]
    assert call["model"] == "test-model"
    assert call["config"]["temperature"] == 0.4
    assert call["config"]["max_output_tokens"] == 120


def test_generate_text_custom_max_tokens():
    client = _client(gen=[_resp([_part_text("x")])])
    _provider(client).generate_text(prompt="hi", max_output_tokens=50)
    assert client.models.gen_calls[0]["config"]["max_output_tokens"] == 50


def test_embed_content_returns_values():
    client = _client(embed=[SimpleNamespace(embeddings=[SimpleNamespace(values=[0.1, 0.2])])])
    result = _provider(client).embed_content(parts=[{"text": "q"}], task_type="RETRIEVAL_QUERY")
    assert result == [0.1, 0.2]
    call = client.models.embed_calls[0]
    assert call["model"] == "embed-model"
    assert call["config"] == {"task_type": "RETRIEVAL_QUERY", "output_dimensionality": 8}


def test_embed_content_empty_vector_raises():
    client = _client(embed=[SimpleNamespace(embeddings=[SimpleNamespace(values=[])])])
    with pytest.raises(AppError) as exc:
        _provider(client).embed_content(parts=[{"text": "q"}], task_type="RETRIEVAL_QUERY")
    assert exc.value.code == "EMBEDDING_EMPTY"
    assert exc.value.status_code == 502


def test_embed_content_normalizes_non_query_task_to_document():
    client = _client(embed=[SimpleNamespace(embeddings=[SimpleNamespace(values=[1.0])])])
    _provider(client).embed_content(parts=[{"text": "q"}], task_type="ANYTHING")
    assert client.models.embed_calls[0]["config"]["task_type"] == "RETRIEVAL_DOCUMENT"


def test_generate_response_with_tools_extracts_calls_and_text():
    client = _client(
        gen=[_resp([_part_text("sure", ts=b"s1"), _part_fc("search_products", {"query": "x"}, ts=b"s2")])]
    )
    result = _provider(client).generate_response_with_tools(
        system_prompt="SYS", conversation_contents=[{"role": "user", "parts": [{"text": "hi"}]}],
        tools=[{"function_declarations": []}],
    )
    assert result.text == "sure"
    assert result.function_calls == [
        {"name": "search_products", "args": {"query": "x"}, "id": None}
    ]
    assert result.content == {
        "role": "model",
        "parts": [
            {"text": "sure", "thoughtSignature": b"s1"},
            {"thoughtSignature": b"s2", "functionCall": {"name": "search_products", "args": {"query": "x"}}},
        ],
    }
    config = client.models.gen_calls[0]["config"]
    assert config["tool_config"]["function_calling_config"]["mode"] == "AUTO"
    assert config["system_instruction"] == "SYS"
    # `thinking_budget` is deprecated and rejected outright (400) by
    # gemini-3.5-flash-lite; `thinking_level` is the supported replacement.
    assert config["thinking_config"] == {"thinking_level": "minimal"}


def test_generate_response_with_tools_extracts_function_call_id():
    client = _client(
        gen=[_resp([_part_fc("search_products", {"query": "x"}, call_id="fc1")])]
    )
    result = _provider(client).generate_response_with_tools(
        system_prompt="SYS", conversation_contents=[], tools=[],
    )
    assert result.function_calls == [
        {"name": "search_products", "args": {"query": "x"}, "id": "fc1"}
    ]


def test_generate_response_force_text_reply_sets_none_mode():
    client = _client(gen=[_resp([_part_text("done")])])
    _provider(client).generate_response_with_tools(
        system_prompt="SYS", conversation_contents=[], tools=[], force_text_reply=True,
    )
    mode = client.models.gen_calls[0]["config"]["tool_config"]["function_calling_config"]["mode"]
    assert mode == "NONE"


def test_retries_on_503_then_succeeds():
    client = _client(gen=[_FakeAPIError(503), _resp([_part_text("ok")])])
    assert _provider(client).generate_text(prompt="hi") == "ok"
    assert len(client.models.gen_calls) == 2


def test_final_api_error_maps_to_502():
    # 500 is not retryable (only 429/503) -> immediate final failure.
    client = _client(gen=[_FakeAPIError(500)])
    with pytest.raises(AppError) as exc:
        _provider(client).generate_text(prompt="hi")
    assert exc.value.status_code == 502
    assert exc.value.code == "GEMINI_CALL_FAILED"
    assert "500" in exc.value.message


def test_retryable_exhaustion_maps_to_502():
    client = _client(gen=[_FakeAPIError(503)] * 4)  # initial + 3 retries
    with pytest.raises(AppError) as exc:
        _provider(client).generate_text(prompt="hi")
    assert exc.value.code == "GEMINI_CALL_FAILED"
    assert len(client.models.gen_calls) == 4


def test_network_error_reraised_not_wrapped():
    client = _client(gen=[httpx.ConnectError("boom")] * 4)
    with pytest.raises(httpx.ConnectError):
        _provider(client).generate_text(prompt="hi")


def test_missing_api_key_raises_not_configured():
    settings = SimpleNamespace(gemini_api_key=None, gemini_model="m")
    with pytest.raises(AppError) as exc:
        GeminiProvider(client=None, settings=settings).generate_text(prompt="hi")
    assert exc.value.code == "GEMINI_NOT_CONFIGURED"
    assert exc.value.status_code == 500


# --- generate_image_product_reply (NEW: not in the ported TS source) -------


def test_image_product_reply_uses_dedicated_model_not_main_one():
    client = _client(gen=[_resp([_part_text("This is our Denim Jacket.")])])
    result = _provider(client).generate_image_product_reply(
        system_prompt="SYS",
        conversation_contents=[{"role": "user", "parts": [{"text": "runtime context"}]}],
        images=[{"image_base64": "Zm9v", "mime_type": "image/jpeg"}],
        candidates=[{"id": "p1", "name": "Denim Jacket"}],
    )
    assert result == "This is our Denim Jacket."
    call = client.models.gen_calls[0]
    # Reads cfg.gemini_image_match_model (was a hardcoded module constant, which
    # made GEMINI_IMAGE_MATCH_MODEL dead config).
    assert call["model"] == "image-match-model"
    assert call["model"] != "test-model"  # not cfg.gemini_model
    assert call["config"]["system_instruction"] == "SYS"
    # Deliberately no temperature/top_p/thinking_config for this model family
    # (see the FLAG comments) — locking that in so it isn't silently reintroduced.
    assert "temperature" not in call["config"]
    assert "thinking_config" not in call["config"]


def test_image_product_reply_merges_into_trailing_user_turn():
    client = _client(gen=[_resp([_part_text("ok")])])
    _provider(client).generate_image_product_reply(
        system_prompt="SYS",
        conversation_contents=[{"role": "user", "parts": [{"text": "runtime context"}]}],
        images=[{"image_base64": "Zm9v", "mime_type": "image/jpeg"}],
        candidates=[],
    )
    contents = client.models.gen_calls[0]["contents"]
    # One turn, not two — the image/candidate parts joined the existing user
    # turn rather than creating a second consecutive user-role entry.
    assert len(contents) == 1
    assert contents[0]["role"] == "user"
    assert contents[0]["parts"][0] == {"text": "runtime context"}
    assert "catalog products found by vector search" in contents[0]["parts"][1]["text"]
    assert contents[0]["parts"][2]["inline_data"]["mime_type"] == "image/jpeg"


def test_image_product_reply_appends_new_turn_when_last_is_model():
    client = _client(gen=[_resp([_part_text("ok")])])
    _provider(client).generate_image_product_reply(
        system_prompt="SYS",
        conversation_contents=[{"role": "model", "parts": [{"text": "previous reply"}]}],
        images=[{"image_base64": "Zm9v", "mime_type": "image/jpeg"}],
        candidates=[],
    )
    contents = client.models.gen_calls[0]["contents"]
    assert len(contents) == 2
    assert contents[0]["role"] == "model"
    assert contents[1]["role"] == "user"  # never ends on a model-role turn


def test_image_product_reply_no_candidates_says_none_found():
    client = _client(gen=[_resp([_part_text("ok")])])
    _provider(client).generate_image_product_reply(
        system_prompt="SYS", conversation_contents=[],
        images=[{"image_base64": "Zm9v", "mime_type": "image/jpeg"}],
        candidates=[],
    )
    text_part = client.models.gen_calls[0]["contents"][0]["parts"][0]["text"]
    assert "(none found)" in text_part


def test_image_product_reply_multiple_images_all_attached_and_counted():
    client = _client(gen=[_resp([_part_text("ok")])])
    _provider(client).generate_image_product_reply(
        system_prompt="SYS",
        conversation_contents=[],
        images=[
            {"image_base64": "Zm9v", "mime_type": "image/jpeg"},
            {"image_base64": "YmFy", "mime_type": "image/png"},
        ],
        candidates=[],
    )
    parts = client.models.gen_calls[0]["contents"][0]["parts"]
    assert "2 photos" in parts[0]["text"]
    image_parts = [p for p in parts if "inline_data" in p]
    assert [p["inline_data"]["mime_type"] for p in image_parts] == ["image/jpeg", "image/png"]


def test_image_product_reply_request_validates_against_real_sdk_schema():
    """Regression guard: the fake client above accepts ANY dict, so a request
    shape the real SDK rejects passes every other test in this file. This one
    round-trips the built contents through google-genai's own pydantic models.

    Caught in production terms: per-part `media_resolution` was `"HIGH"`, but
    the field is a PartMediaResolution object (`{"level": ...}`) — every real
    image turn died in SDK validation before a request was ever sent.
    """
    from google.genai import types

    client = _client(gen=[_resp([_part_text("ok")])])
    _provider(client).generate_image_product_reply(
        system_prompt="SYS",
        conversation_contents=[{"role": "user", "parts": [{"text": "hi"}]}],
        images=[
            {"image_base64": "Zm9v", "mime_type": "image/jpeg"},
            {"image_base64": "YmFy", "mime_type": "image/png"},
        ],
        candidates=[{"id": "p1", "name": "Denim Jacket"}],
    )
    call = client.models.gen_calls[0]
    for content in call["contents"]:
        types.Content.model_validate(content)

    # ...and the level is a real PartMediaResolutionLevel member, not just any
    # string (the SDK only warns on an unknown one, so validation alone would
    # still let "HIGH" through).
    levels = [
        p["media_resolution"]["level"]
        for content in call["contents"]
        for p in content["parts"]
        if "media_resolution" in p
    ]
    assert levels == ["MEDIA_RESOLUTION_HIGH"] * 2
    assert all(lvl in {m.value for m in types.PartMediaResolutionLevel} for lvl in levels)
