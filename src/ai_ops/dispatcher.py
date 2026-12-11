import httpx

from ai_ops.config import Settings
from ai_ops.models import WorkItem


async def dispatch_work_item(item: WorkItem, settings: Settings) -> tuple[bool, str]:
    """Dispatch approved work item to Slack / n8n / CRM webhook (or simulate if unconfigured)."""
    payload = {
        "work_item_id": item.id,
        "category": item.category,
        "priority": item.priority,
        "sla_minutes": item.sla_minutes,
        "target_queue": item.target_queue,
        "sender": item.sender,
        "subject": item.subject,
        "summary": item.summary,
        "entities": item.entities.model_dump(),
        "recommended_actions": item.recommended_actions,
        "draft_reply": item.draft_reply.model_dump(),
    }

    if not settings.outbound_webhook_url:
        return True, f"Dispatched to local queue '{item.target_queue}' (simulated webhook)"

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(settings.outbound_webhook_url, json=payload)
            resp.raise_for_status()
        return True, f"Delivered to webhook ({resp.status_code}) -> {item.target_queue}"
    except httpx.HTTPError as exc:
        return False, f"Webhook delivery failed: {exc}"
