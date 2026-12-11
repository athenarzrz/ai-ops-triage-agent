from ai_ops.config import Settings, get_settings
from ai_ops.dispatcher import dispatch_work_item
from ai_ops.models import IngestInput, ReplyDraft, WorkItem
from ai_ops.storage import OpsStorage
from ai_ops.triage_engine import triage_ingest

REALISTIC_OPS_BATCH: list[IngestInput] = [
    IngestInput(
        source_type="sample",
        filename="invoice_overdue_18400.pdf",
        sender="billing@nordicfreight.eu",
        subject="OVERDUE: Invoice INV-2026-8841 ($18,400.00)",
        content=(
            "Attached is overdue invoice INV-2026-8841 for $18,400.00 due 2026-12-05. "
            "Please confirm wire transfer date ASAP to avoid late penalty."
        ),
    ),
    IngestInput(
        source_type="sample",
        filename="p1_api_outage.eml",
        sender="cto@finflow.io",
        subject="URGENT: Production webhook 500 error / outage",
        content=(
            "Our production down alert fired 5 minutes ago: all /api/webhook calls return 500 error. "
            "Customers cannot login. Need SEV1 engineering response ASAP."
        ),
    ),
    IngestInput(
        source_type="sample",
        filename="enterprise_lead.txt",
        sender="vp.ops@meridianhealth.com",
        subject="Automate patient intake & CRM scraping ($12,000 budget)",
        content=(
            "We want to automate manual spreadsheet intake across 14 clinics using n8n + Python. "
            "Allocated Q1 budget is $12,000. Can you send a proposal?"
        ),
    ),
    IngestInput(
        source_type="sample",
        filename="vendor_nda.pdf",
        sender="counsel@apexpartners.us",
        subject="Mutual NDA & DPA for Q1 Integration",
        content=(
            "Please review the attached Mutual NDA and Data Processing Agreement (DPA) "
            "before we share production API credentials."
        ),
    ),
    IngestInput(
        source_type="sample",
        filename="ops_access_request.txt",
        sender="alex.chen@internal-team.io",
        subject="Provision read-only staging Postgres access",
        content="Requesting read-only analytics access to staging Postgres for weekly reporting.",
    ),
    IngestInput(
        source_type="sample",
        filename="promo_spam.eml",
        sender="growth@rankfast-seo.biz",
        subject="Buy 10,000 SEO backlinks today! Unsubscribe anytime",
        content="Boost your Google ranking overnight. Click here or unsubscribe.",
    ),
]


async def process_ingest(
    ingest: IngestInput,
    *,
    settings: Settings | None = None,
) -> WorkItem:
    """Triage an incoming item, persist to SQLite, log audit, and auto-dispatch when eligible."""
    cfg = settings or get_settings()
    storage = OpsStorage(cfg.ops_db_path)

    triaged = await triage_ingest(ingest, cfg)
    saved = storage.create_item(triaged)
    assert saved.id is not None

    storage.add_audit(
        saved.id,
        "triage_engine",
        "classified",
        f"category={saved.category} priority={saved.priority} status={saved.status} mode={saved.source_mode}",
    )

    if saved.status == "auto_approved" and cfg.outbound_webhook_url:
        ok, details = await dispatch_work_item(saved, cfg)
        if ok:
            updated = storage.update_item_decision(saved.id, "dispatched")
            storage.add_audit(saved.id, "dispatcher", "auto_dispatched", details)
            if updated is not None:
                return updated

    return saved


async def approve_and_dispatch(
    item_id: int,
    *,
    reply_subject: str | None = None,
    reply_body: str | None = None,
    actor: str = "operator",
    settings: Settings | None = None,
) -> WorkItem | None:
    """Approve a work item (with optional edited reply) and dispatch it."""
    cfg = settings or get_settings()
    storage = OpsStorage(cfg.ops_db_path)
    item = storage.get_item(item_id)
    if item is None:
        return None

    new_reply: ReplyDraft | None = None
    if reply_subject is not None or reply_body is not None:
        new_reply = ReplyDraft(
            subject=reply_subject if reply_subject is not None else item.draft_reply.subject,
            body=reply_body if reply_body is not None else item.draft_reply.body,
        )

    approved = storage.update_item_decision(item_id, "approved", draft_reply=new_reply)
    assert approved is not None
    storage.add_audit(item_id, actor, "approved", f"Approved for queue {approved.target_queue}")

    ok, details = await dispatch_work_item(approved, cfg)
    if ok:
        dispatched = storage.update_item_decision(item_id, "dispatched")
        storage.add_audit(item_id, "dispatcher", "dispatched", details)
        return dispatched
    storage.add_audit(item_id, "dispatcher", "dispatch_failed", details)
    return approved


async def load_realistic_ops_batch(*, settings: Settings | None = None) -> list[WorkItem]:
    """Process the built-in 6-case operational dataset."""
    cfg = settings or get_settings()
    results: list[WorkItem] = []
    for sample in REALISTIC_OPS_BATCH:
        results.append(await process_ingest(sample, settings=cfg))
    return results
