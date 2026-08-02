"""Port of services/ai-response-service.ts.

Thin pass-through over an `AIProvider` (the seam the webhook service depends on
instead of the concrete GeminiProvider, so tests can inject a fake). The TS
defaults the provider to `new GeminiProvider()`; this port requires it injected
(the container wires the real provider), matching the port's testability
convention. Kept synchronous like the rest of the provider layer.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import AIResponse
from app.domain.ports import AIProvider


class AIResponseService:
    def __init__(self, ai_provider: AIProvider) -> None:
        self._ai_provider = ai_provider

    def generate_with_tools(
        self,
        *,
        system_prompt: str,
        conversation_contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        client_id: str | None = None,
        force_text_reply: bool = False,
    ) -> AIResponse:
        return self._ai_provider.generate_response_with_tools(
            system_prompt=system_prompt,
            conversation_contents=conversation_contents,
            tools=tools,
            client_id=client_id,
            force_text_reply=force_text_reply,
        )

    def generate_text(
        self, *, prompt: str, max_output_tokens: int | None = None, client_id: str | None = None
    ) -> str:
        return self._ai_provider.generate_text(
            prompt=prompt, max_output_tokens=max_output_tokens, client_id=client_id
        )

    def transcribe_audio(
        self, *, audio_base64: str, mime_type: str, client_id: str | None = None
    ) -> str:
        return self._ai_provider.transcribe_audio(
            audio_base64=audio_base64, mime_type=mime_type, client_id=client_id
        )

    def describe_image(
        self, *, image_base64: str, mime_type: str, client_id: str | None = None
    ) -> str:
        return self._ai_provider.describe_image(
            image_base64=image_base64, mime_type=mime_type, client_id=client_id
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
        return self._ai_provider.generate_image_product_reply(
            system_prompt=system_prompt,
            conversation_contents=conversation_contents,
            images=images,
            candidates=candidates,
            client_id=client_id,
        )
