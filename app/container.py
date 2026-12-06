"""Port of modules/container.ts — bot-facing slice only.

Assembles all the concrete repos/services/providers into a `WebhookService`
and wraps it in the async `WebhookMessageBuffer` coordinator. Only the
webhook-relevant subset of the TS container is ported: `clientService`/
`leadService`/`conversationService` are dashboard-facing (used by the
Next.js API routes, never by the webhook pipeline) — out of bot-logic scope.
"""

from __future__ import annotations

from app.providers.ai.gemini_provider import GeminiProvider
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
from app.repositories.notification_repository import SupabaseNotificationRepository
from app.repositories.product_repository import SupabaseProductRepository
from app.repositories.webhook_idempotency_repository import (
    SupabaseWebhookIdempotencyRepository,
)
from app.services.ai_response_service import AIResponseService
from app.services.channel_resolution_service import ChannelResolutionService
from app.services.lead_qualification_fsm import LeadQualificationFSM
from app.services.memory_service import ConversationMemoryService
from app.services.product_embedding_service import ProductEmbeddingService
from app.services.webhook_buffer import WebhookMessageBuffer
from app.services.webhook_service import WebhookDependencies, WebhookService


def create_webhook_service() -> WebhookService:
    client_repository = SupabaseClientRepository()
    channel_repository = SupabaseClientChannelRepository()
    client_lead_field_repository = SupabaseClientLeadFieldRepository()
    agent_repository = SupabaseAgentRepository()
    conversation_repository = SupabaseConversationRepository()
    message_repository = SupabaseMessageRepository()
    lead_repository = SupabaseLeadRepository()
    notification_repository = SupabaseNotificationRepository()
    webhook_idempotency_repository = SupabaseWebhookIdempotencyRepository()
    product_repository = SupabaseProductRepository()

    # Logs every notification to the `notifications` table, then sends via
    # whichever channel each client's `notifier_type` names (get_notifier) —
    # so no client is bound to a channel at wiring time.
    notification_provider = OwnerNotificationService(notification_repository)

    # One GeminiProvider instance backs both text/tool-loop generation and
    # product embedding — matches the TS, which defaults both AIResponseService
    # and the embedding path to `new GeminiProvider()` (same client, same key).
    ai_provider = GeminiProvider()
    product_embedding_service = ProductEmbeddingService(ai_provider)
    product_provider = SupabaseProductProvider(product_embedding_service)

    memory_service = ConversationMemoryService(message_repository)
    ai_response_service = AIResponseService(ai_provider)
    lead_fsm = LeadQualificationFSM()
    channel_resolution_service = ChannelResolutionService(channel_repository)

    return WebhookService(
        WebhookDependencies(
            client_repository=client_repository,
            agent_repository=agent_repository,
            client_lead_field_repository=client_lead_field_repository,
            conversation_repository=conversation_repository,
            message_repository=message_repository,
            lead_repository=lead_repository,
            product_repository=product_repository,
            product_provider=product_provider,
            webhook_idempotency_repository=webhook_idempotency_repository,
            notification_provider=notification_provider,
            channel_providers=[InstagramProvider()],
            memory_service=memory_service,
            ai_response_service=ai_response_service,
            lead_fsm=lead_fsm,
            channel_resolution_service=channel_resolution_service,
        )
    )


def create_webhook_buffer() -> WebhookMessageBuffer:
    return WebhookMessageBuffer(create_webhook_service())
