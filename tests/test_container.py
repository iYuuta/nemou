"""NEW tests for the container wiring (app/container.py).

Just verifies the DI graph is assembled with the right concrete types — no
live Supabase/Gemini call is made (construction is lazy everywhere).
"""

from __future__ import annotations

from app.container import create_webhook_buffer, create_webhook_service
from app.providers.channels.instagram import InstagramProvider
from app.providers.notifications.owner_notification_service import (
    OwnerNotificationService,
)
from app.providers.products.supabase_product_provider import SupabaseProductProvider
from app.repositories.agent_repository import SupabaseAgentRepository
from app.repositories.client_channel_repository import SupabaseClientChannelRepository
from app.repositories.client_lead_field_repository import SupabaseClientLeadFieldRepository
from app.repositories.client_repository import SupabaseClientRepository
from app.repositories.conversation_repository import (
    SupabaseConversationRepository,
    SupabaseMessageRepository,
)
from app.repositories.lead_repository import SupabaseLeadRepository
from app.repositories.product_repository import SupabaseProductRepository
from app.repositories.webhook_idempotency_repository import (
    SupabaseWebhookIdempotencyRepository,
)
from app.services.ai_response_service import AIResponseService
from app.services.channel_resolution_service import ChannelResolutionService
from app.services.lead_qualification_fsm import LeadQualificationFSM
from app.services.memory_service import ConversationMemoryService
from app.services.webhook_buffer import WebhookMessageBuffer
from app.services.webhook_service import WebhookService


def test_create_webhook_service_wires_every_dependency():
    service = create_webhook_service()
    deps = service.dependencies

    assert isinstance(service, WebhookService)
    assert isinstance(deps.client_repository, SupabaseClientRepository)
    assert isinstance(deps.agent_repository, SupabaseAgentRepository)
    assert isinstance(deps.client_lead_field_repository, SupabaseClientLeadFieldRepository)
    assert isinstance(deps.conversation_repository, SupabaseConversationRepository)
    assert isinstance(deps.message_repository, SupabaseMessageRepository)
    assert isinstance(deps.lead_repository, SupabaseLeadRepository)
    assert isinstance(deps.product_repository, SupabaseProductRepository)
    assert isinstance(deps.product_provider, SupabaseProductProvider)
    assert isinstance(deps.webhook_idempotency_repository, SupabaseWebhookIdempotencyRepository)
    assert isinstance(deps.notification_provider, OwnerNotificationService)
    assert len(deps.channel_providers) == 1
    assert isinstance(deps.channel_providers[0], InstagramProvider)
    assert isinstance(deps.memory_service, ConversationMemoryService)
    assert isinstance(deps.ai_response_service, AIResponseService)
    assert isinstance(deps.lead_fsm, LeadQualificationFSM)
    assert isinstance(deps.channel_resolution_service, ChannelResolutionService)


def test_ai_response_service_and_product_provider_share_one_ai_provider():
    # Matches the TS: both AIResponseService and the embedding path default to
    # `new GeminiProvider()` — here the container builds ONE and reuses it, so
    # e.g. usage logging/retry state stays consistent between the two.
    service = create_webhook_service()
    deps = service.dependencies
    assert deps.ai_response_service._ai_provider is deps.product_provider._embedding_service._ai_provider


def test_create_webhook_buffer_wraps_a_webhook_service():
    buffer = create_webhook_buffer()
    assert isinstance(buffer, WebhookMessageBuffer)
    assert isinstance(buffer._service, WebhookService)
