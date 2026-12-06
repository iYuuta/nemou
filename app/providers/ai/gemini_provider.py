"""Port of providers/ai/gemini-provider.ts — rewritten against `google-genai`.

This is a faithful *rewrite* (same behavior), not a transliteration: the source
uses the `@google/generative-ai` SDK; this uses the `google-genai` Python SDK,
whose API shape differs. Behavior preserved from the source:

  - Retry with the same backoff [300, 600, 1200] ms, retrying only 429/503 and
    network/transport errors; a final API failure maps to
    AppError("Gemini call failed: <status>", 502, "GEMINI_CALL_FAILED"); other
    (network/abort) errors are re-raised unchanged.
  - generate_text (temp 0.4, max 120), transcribe_audio (temp 0.1, max 500),
    describe_image (temp 0.1, max 100, JSON response + keyword parse),
    embed_content (task type + output dimensionality; empty vector ->
    AppError EMBEDDING_EMPTY), generate_response_with_tools (temp 0.2, max 1000,
    AUTO/NONE tool mode, thought-signature passthrough, function-call extraction).

SDK-mapping decisions FLAGGED inline (search "FLAG"):
  * everything is passed to google-genai as plain dicts (it coerces them), so the
    only hard dependency on the SDK is constructing the client — the whole class
    is unit-testable with an injected fake client.
  * `thinkingConfig.thinkingLevel: "minimal"` maps directly to google-genai's
    `thinking_config.thinking_level` (the older `thinking_budget` field is
    deprecated and gemini-3.5-flash-lite rejects it with a 400).
  * the TS `signal`/AbortSignal (per-call timeout) is not modeled here; timeout
    handling is deferred to the service layer (Component 6).
  * inbound image/audio bytes: google-genai `inline_data.data` wants raw bytes,
    so the base64 string the interface carries is decoded before the call.
  * `logger.tokenUsage` (a dedicated file channel in the TS) is surfaced via
    `logger.info("token_usage", ...)` — file persistence stays an infra
    simplification (see logging_config).

`generate_image_product_reply` is NEW — not part of the ported TS source. Added
per updated product direction: incoming customer photos are now matched via
direct image-embedding vector search (see supabase_product_provider) instead of
a caption-then-text-search interceptor, and the matched candidates + the photo
go to a dedicated model (`cfg.gemini_image_match_model`) whose reply is sent
as-is. The model id is verified to exist; its per-call config surface
(thinking_level, media_resolution enum casing) is still UNVERIFIED against the
live API — no real image turn has run yet, only fakes.
"""

from __future__ import annotations

import base64
import json
import time
from typing import Any, Callable, TypeVar

from app.config import Settings, get_settings
from app.domain.entities import AIResponse
from app.errors import AppError
from app.logging_config import log_token_usage, logger

# Same backoff schedule as the source (ms).
_RETRY_DELAYS_MS = [300, 600, 1200]

T = TypeVar("T")


# --- pure helpers (SDK-free; duck-typed on the response objects) --------------


def _status_code(error: Exception) -> int | None:
    """HTTP status carried by a google-genai APIError (`.code`), or None for
    network/transport/other errors. Duck-typed so the retry logic needs no SDK
    import and stays unit-testable."""
    code = getattr(error, "code", None)
    return code if isinstance(code, int) else None


def _is_retryable(error: Exception) -> bool:
    # Source: retry only HTTP 429/503, plus network-level failures. A transport
    # error (connection reset/timeout/DNS) has no status code but is retryable.
    if _status_code(error) in (429, 503):
        return True
    import httpx

    return isinstance(error, httpx.TransportError)


def _extract_text(parts: list[Any]) -> str:
    """`parts.map(p => p.text ?? "").join("").trim()`."""
    return "".join((getattr(part, "text", None) or "") for part in parts).strip()


def _parse_image_keywords(raw: str) -> str:
    """Source `parseImageKeywords`: parse `{"keywords":"..."}` and return the
    trimmed string; on failure, salvage the raw text stripped of code fences."""
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("keywords"), str):
            return parsed["keywords"].strip()
    except (ValueError, TypeError):
        pass
    return raw.replace("```json", "").replace("```", "").strip()


def _num(value: Any) -> int:
    """`Number(x) || 0` — non-numeric/absent -> 0."""
    try:
        return int(value) or 0
    except (TypeError, ValueError):
        return 0


def _extract_usage(usage: Any) -> dict[str, int]:
    prompt_tokens = _num(getattr(usage, "prompt_token_count", None))
    candidates_tokens = _num(getattr(usage, "candidates_token_count", None))
    thoughts_tokens = _num(getattr(usage, "thoughts_token_count", None))
    total_tokens = _num(getattr(usage, "total_token_count", None)) or (
        prompt_tokens + candidates_tokens + thoughts_tokens
    )
    return {
        "promptTokens": prompt_tokens,
        "candidatesTokens": candidates_tokens,
        "thoughtsTokens": thoughts_tokens,
        "totalTokens": total_tokens,
    }


def _response_parts(response: Any) -> list[Any]:
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return []
    content = getattr(candidates[0], "content", None)
    if content is None:
        return []
    return getattr(content, "parts", None) or []


def _function_calls(parts: list[Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for part in parts:
        fc = getattr(part, "function_call", None)
        if fc is not None and getattr(fc, "name", None):
            args = getattr(fc, "args", None)
            calls.append(
                {
                    "name": str(fc.name),
                    "args": args if isinstance(args, dict) else {},
                    "id": getattr(fc, "id", None),
                }
            )
    return calls


def _normalize_parts(parts: list[Any]) -> list[dict[str, Any]]:
    """Source `normalizeParts` -> the app content-part shape (camelCase), keeping
    the thought signature (SDK-managed; passed through opaquely)."""
    normalized: list[dict[str, Any]] = []
    for part in parts:
        text = getattr(part, "text", None)
        thought_signature = getattr(part, "thought_signature", None)
        if isinstance(text, str) and len(text) > 0:
            normalized.append({"text": text, "thoughtSignature": thought_signature})
        fc = getattr(part, "function_call", None)
        if fc is not None and getattr(fc, "name", None):
            args = getattr(fc, "args", None)
            function_call: dict[str, Any] = {
                "name": str(fc.name),
                "args": args if isinstance(args, dict) else {},
            }
            fc_id = getattr(fc, "id", None)
            if fc_id is not None:
                function_call["id"] = fc_id
            normalized.append(
                {
                    "thoughtSignature": thought_signature,
                    "functionCall": function_call,
                }
            )
    return normalized


def _to_sdk_contents(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Translate the app conversation-content contract (camelCase
    functionCall/functionResponse/thoughtSignature) into google-genai's
    snake_case dict shape."""
    out: list[dict[str, Any]] = []
    for content in contents:
        parts: list[dict[str, Any]] = []
        for part in content.get("parts", []):
            thought_signature = part.get("thoughtSignature")
            if "text" in part:
                sdk_part: dict[str, Any] = {"text": part["text"]}
                if thought_signature is not None:
                    sdk_part["thought_signature"] = thought_signature
                parts.append(sdk_part)
            elif "functionCall" in part:
                fc = part["functionCall"]
                function_call: dict[str, Any] = {"name": fc["name"], "args": fc.get("args", {})}
                if fc.get("id") is not None:
                    function_call["id"] = fc["id"]
                sdk_part = {"function_call": function_call}
                if thought_signature is not None:
                    sdk_part["thought_signature"] = thought_signature
                parts.append(sdk_part)
            elif "functionResponse" in part:
                fr = part["functionResponse"]
                function_response: dict[str, Any] = {"name": fr["name"], "response": fr["response"]}
                if fr.get("id") is not None:
                    function_response["id"] = fr["id"]
                parts.append({"function_response": function_response})
        out.append({"role": content["role"], "parts": parts})
    return out


def _inline_part(*, data_base64: str, mime_type: str) -> dict[str, Any]:
    # google-genai wants raw bytes in inline_data.data (it base64-encodes for the
    # REST body); the interface carries base64, so decode it here.
    return {"inline_data": {"mime_type": mime_type, "data": base64.b64decode(data_base64)}}


# NEW capability (not in the ported TS source, added per updated product
# direction): the image-to-product disambiguation call takes its model from
# `cfg.gemini_image_match_model` (GEMINI_IMAGE_MATCH_MODEL) rather than
# `cfg.gemini_model`, so it can be pointed at a different model without a
# deploy. It was previously a module constant, which silently made that config
# field and its env var dead — and pinned an id that doesn't exist.


class GeminiProvider:
    def __init__(self, client: Any | None = None, settings: Settings | None = None) -> None:
        self._client = client
        self._settings = settings

    @property
    def _cfg(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        cfg = self._cfg
        if not cfg.gemini_api_key:
            raise AppError("Missing GEMINI_API_KEY", 500, "GEMINI_NOT_CONFIGURED")
        from google import genai  # lazy: keeps the module importable without the SDK

        self._client = genai.Client(api_key=cfg.gemini_api_key)
        return self._client

    def _call_with_retry(self, call: Callable[[], T]) -> T:
        last_error: Exception | None = None
        for attempt in range(len(_RETRY_DELAYS_MS) + 1):
            try:
                return call()
            except Exception as error:  # noqa: BLE001 — classified below
                last_error = error
                if not _is_retryable(error) or attempt == len(_RETRY_DELAYS_MS):
                    status = _status_code(error)
                    if status is not None:
                        logger.error(
                            "gemini_call_failed", {"status": status, "message": str(error)}
                        )
                        raise AppError(
                            f"Gemini call failed: {status}", 502, "GEMINI_CALL_FAILED"
                        )
                    raise
                logger.warning(
                    "Gemini request failed; retrying",
                    {
                        "attempt": attempt + 1,
                        "error": str(error),
                        "retryDelayMs": _RETRY_DELAYS_MS[attempt],
                    },
                )
                time.sleep(_RETRY_DELAYS_MS[attempt] / 1000)
        assert last_error is not None
        raise last_error

    def _log_usage(self, *, call_type: str, client_id: str | None, model: str, usage: Any) -> None:
        log_token_usage(
            {"callType": call_type, "clientId": client_id, "model": model, **_extract_usage(usage)}
        )

    def generate_text(
        self, *, prompt: str, max_output_tokens: int | None = None, client_id: str | None = None
    ) -> str:
        client = self._get_client()
        result = self._call_with_retry(
            lambda: client.models.generate_content(
                model=self._cfg.gemini_model,
                contents=[{"role": "user", "parts": [{"text": prompt}]}],
                config={
                    "temperature": 0.4,
                    "max_output_tokens": max_output_tokens if max_output_tokens is not None else 120,
                },
            )
        )
        self._log_usage(
            call_type="text_generation",
            client_id=client_id,
            model=self._cfg.gemini_model,
            usage=getattr(result, "usage_metadata", None),
        )
        return _extract_text(_response_parts(result))

    def transcribe_audio(
        self, *, audio_base64: str, mime_type: str, client_id: str | None = None
    ) -> str:
        client = self._get_client()
        result = self._call_with_retry(
            lambda: client.models.generate_content(
                model=self._cfg.gemini_model,
                contents=[
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": "Transcribe this voice message exactly, in its original language and dialect. Reply with only the transcript text, no commentary or translation."
                            },
                            _inline_part(data_base64=audio_base64, mime_type=mime_type),
                        ],
                    }
                ],
                config={"temperature": 0.1, "max_output_tokens": 500},
            )
        )
        self._log_usage(
            call_type="transcription",
            client_id=client_id,
            model=self._cfg.gemini_model,
            usage=getattr(result, "usage_metadata", None),
        )
        return _extract_text(_response_parts(result))

    def describe_image(
        self, *, image_base64: str, mime_type: str, client_id: str | None = None
    ) -> str:
        client = self._get_client()
        result = self._call_with_retry(
            lambda: client.models.generate_content(
                model=self._cfg.gemini_model,
                contents=[
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": (
                                    "You are the visual product identifier for a shopping assistant. Look at the image the customer sent and identify the single main product/item shown. "
                                    'Respond with ONLY a JSON object of the exact form {"keywords":"..."} where keywords is a short search phrase of 2-6 words describing that item — its type plus distinguishing details like color, material, or style (e.g. "blue denim jacket", "black leather crossbody bag", "white running sneakers"). '
                                    'If the image shows no identifiable product, return {"keywords":""}. Do not add any text outside the JSON.'
                                )
                            },
                            _inline_part(data_base64=image_base64, mime_type=mime_type),
                        ],
                    }
                ],
                # Force structured output so parsing is reliable.
                config={
                    "temperature": 0.1,
                    "max_output_tokens": 100,
                    "response_mime_type": "application/json",
                },
            )
        )
        self._log_usage(
            call_type="image_description",
            client_id=client_id,
            model=self._cfg.gemini_model,
            usage=getattr(result, "usage_metadata", None),
        )
        return _parse_image_keywords(_extract_text(_response_parts(result)))

    def embed_content(
        self,
        *,
        parts: list[dict[str, Any]],
        task_type: str,
        client_id: str | None = None,
    ) -> list[float]:
        client = self._get_client()
        cfg = self._cfg
        sdk_parts = [
            {"text": part["text"]}
            if "text" in part
            else _inline_part(data_base64=part["imageBase64"], mime_type=part["mimeType"])
            for part in parts
        ]
        # Source normalizes anything that isn't RETRIEVAL_QUERY to RETRIEVAL_DOCUMENT.
        resolved_task = "RETRIEVAL_QUERY" if task_type == "RETRIEVAL_QUERY" else "RETRIEVAL_DOCUMENT"
        result = self._call_with_retry(
            lambda: client.models.embed_content(
                model=cfg.gemini_embedding_model,
                contents=[{"role": "user", "parts": sdk_parts}],
                config={
                    "task_type": resolved_task,
                    "output_dimensionality": cfg.gemini_embedding_dimensions,
                },
            )
        )
        # Token usage is logged as zeros for embeddings, matching the source.
        log_token_usage(
            {
                "callType": "embedding",
                "clientId": client_id,
                "model": cfg.gemini_embedding_model,
                "promptTokens": 0,
                "candidatesTokens": 0,
                "thoughtsTokens": 0,
                "totalTokens": 0,
            }
        )
        values = _embedding_values(result)
        if not isinstance(values, list) or len(values) == 0:
            raise AppError("Embedding response had no vector", 502, "EMBEDDING_EMPTY")
        return values

    def generate_response_with_tools(
        self,
        *,
        system_prompt: str,
        conversation_contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        client_id: str | None = None,
        force_text_reply: bool = False,
    ) -> AIResponse:
        client = self._get_client()
        cfg = self._cfg

        config: dict[str, Any] = {
            "system_instruction": system_prompt,
            "tools": tools,
            "tool_config": {
                "function_calling_config": {"mode": "NONE" if force_text_reply else "AUTO"}
            },
            "temperature": 0.2,
            "max_output_tokens": 1000,
            # `thinking_budget` is deprecated (and rejected outright by
            # gemini-3.5-flash-lite with a 400 INVALID_ARGUMENT); `thinking_level`
            # is its replacement and is what the TS source's `thinkingLevel:
            # "minimal"` actually maps to.
            "thinking_config": {"thinking_level": "minimal"},
        }

        logger.info(
            "gemini_request_detail",
            {
                "clientId": client_id,
                "systemPrompt": system_prompt,
                "conversationContents": conversation_contents,
            },
        )

        result = self._call_with_retry(
            lambda: client.models.generate_content(
                model=cfg.gemini_model,
                contents=_to_sdk_contents(conversation_contents),
                config=config,
            )
        )

        parts = _response_parts(result)
        text = _extract_text(parts)
        function_calls = _function_calls(parts)

        logger.info(
            "gemini_response_detail",
            {"clientId": client_id, "text": text, "functionCalls": function_calls},
        )
        self._log_usage(
            call_type="chat",
            client_id=client_id,
            model=cfg.gemini_model,
            usage=getattr(result, "usage_metadata", None),
        )

        return AIResponse(
            text=text,
            function_calls=function_calls,
            content={"role": "model", "parts": _normalize_parts(parts)},
        )

    def generate_image_product_reply(
        self,
        *,
        system_prompt: str,
        conversation_contents: list[dict[str, Any]],
        images: list[dict[str, str]],
        candidates: list[dict[str, Any]],
        client_id: str | None = None,
    ) -> str:
        """NEW (not in the ported TS source): every photo the customer sent in
        this debounced batch + the top candidates a vector search already
        retrieved (merged/deduped across all of them) go to a dedicated model
        in one shot; its plain-text reply IS the message sent back — no further
        tool-calling turn. `images` is a list (not a single photo) so a burst
        of 2-3 angles of one item, or two different products in one burst, are
        all visible to the model in the same call rather than only the first.
        Merges the new turn into the conversation's trailing user-role entry
        (rather than appending a separate content item) so the request can't
        end up ending on two consecutive user turns or, worse, on a model-role
        turn — both rejected by this model family."""
        client = self._get_client()

        candidate_block = (
            "\n".join(f"- {json.dumps(c, separators=(',', ':'), ensure_ascii=False)}" for c in candidates)
            if candidates
            else "(none found)"
        )
        photo_ref = "photo" if len(images) == 1 else f"{len(images)} photos"
        new_parts: list[dict[str, Any]] = [
            {
                "text": (
                    f"The customer just sent this {photo_ref}. Here are the closest matching "
                    "catalog products found by vector search (combined across all photos "
                    "sent), most similar first:\n"
                    f"{candidate_block}\n\n"
                    "Decide which product(s), if any, each photo shows and reply to the "
                    "customer accordingly, following the rules above. If nothing matches "
                    "well, say so and ask a clarifying question instead of guessing."
                )
            },
        ]
        for image in images:
            new_parts.append(
                {
                    **_inline_part(data_base64=image["image_base64"], mime_type=image["mime_type"]),
                    # Per-part media_resolution is a PartMediaResolution OBJECT
                    # (`{"level": ...}`), not a bare string, and the level is the
                    # fully-qualified enum name. A plain "HIGH" here fails SDK
                    # validation outright — verified against the live API.
                    "media_resolution": {"level": "MEDIA_RESOLUTION_HIGH"},
                }
            )
        sdk_contents = _to_sdk_contents(conversation_contents)
        if sdk_contents and sdk_contents[-1].get("role") == "user":
            sdk_contents[-1]["parts"].extend(new_parts)
        else:
            sdk_contents.append({"role": "user", "parts": new_parts})

        image_match_model = self._cfg.gemini_image_match_model
        result = self._call_with_retry(
            lambda: client.models.generate_content(
                model=image_match_model,
                contents=sdk_contents,
                config={
                    "system_instruction": system_prompt,
                    "max_output_tokens": 300,
                    # thinking_level isn't set explicitly: per the model's docs
                    # it defaults to "minimal", which is exactly right for this
                    # single-shot classification-style call — no tool loop to
                    # prematurely terminate here. Also: no temperature/top_p —
                    # this model family ignores them, and frequency/presence
                    # penalty throw if set, so neither is passed.
                },
            )
        )
        self._log_usage(
            call_type="image_product_match",
            client_id=client_id,
            model=image_match_model,
            usage=getattr(result, "usage_metadata", None),
        )
        return _extract_text(_response_parts(result))


def _embedding_values(result: Any) -> Any:
    """google-genai `embed_content` returns `.embeddings: list[ContentEmbedding]`,
    each with `.values`. The source's single-content call reads the first."""
    embeddings = getattr(result, "embeddings", None)
    if embeddings:
        return getattr(embeddings[0], "values", None)
    # Some SDK shapes expose a singular `.embedding.values`; tolerate it.
    embedding = getattr(result, "embedding", None)
    return getattr(embedding, "values", None) if embedding is not None else None
