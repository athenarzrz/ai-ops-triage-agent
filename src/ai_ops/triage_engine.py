import json
import re

import httpx

from ai_ops.config import Settings
from ai_ops.extractor import extract_entities
from ai_ops.models import (
    Category,
    ExtractedEntities,
    IngestInput,
    Priority,
    ReplyDraft,
    WorkItem,
    WorkStatus,
)

SLA_MINUTES: dict[Priority, int] = {
    "P1_CRITICAL": 15,
    "P2_HIGH": 120,
    "P3_NORMAL": 1440,
    "P4_LOW": 4320,
}

TARGET_QUEUES: dict[Category, str] = {
    "billing_invoice": "finance-ap",
    "sales_lead": "sales-revops",
    "support_incident": "engineering-oncall",
    "legal_contract": "legal-review",
    "operations_request": "ops-desk",
    "spam_noise": "archive",
}

CRITICAL_RISK_FLAGS = frozenset({"potential_card_or_secret", "legal_threat_or_chargeback"})


def apply_governance_gate(
    *,
    category: Category,
    priority: Priority,
    confidence: float,
    entities: ExtractedEntities,
    settings: Settings,
) -> tuple[WorkStatus, list[str]]:
    """Enforce human-in-the-loop review for high-risk, high-value, or low-confidence items."""
    reasons: list[str] = []
    if priority == "P1_CRITICAL":
        reasons.append("P1 critical SLA requires operator confirmation")
    if category == "legal_contract":
        reasons.append("Legal/contractual document requires human review")
    if entities.max_amount_usd >= settings.high_value_review_threshold:
        reasons.append(
            f"Amount ${entities.max_amount_usd:,.2f} exceeds ${settings.high_value_review_threshold:,.0f} auto-approval limit"
        )
    if confidence < settings.auto_approve_confidence:
        reasons.append(f"Model confidence {confidence:.2f} below {settings.auto_approve_confidence:.2f} threshold")

    crit_flags = [f for f in entities.risk_flags if f in CRITICAL_RISK_FLAGS]
    if crit_flags:
        reasons.append(f"Critical risk flag(s): {', '.join(crit_flags)}")

    status: WorkStatus = "needs_review" if reasons else "auto_approved"
    return status, reasons


def _classify_heuristic(
    ingest: IngestInput,
    entities: ExtractedEntities,
) -> tuple[Category, Priority, float, str, list[str], ReplyDraft]:
    corpus = f"{ingest.subject}\n{ingest.content}".lower()
    sender_label = ingest.sender or (entities.emails[0] if entities.emails else "there")

    if any(k in corpus for k in ("unsubscribe", "seo backlinks", "buy followers", "crypto giveaway", "winner")):
        cat: Category = "spam_noise"
        prio: Priority = "P4_LOW"
        conf = 0.94
        summary = "Low-signal promotional / spam message."
        actions = ["Archive automatically", "Do not notify on-call or sales"]
        reply = ReplyDraft(subject=f"Re: {ingest.subject or 'Your message'}", body="No response required (archived as noise).")
        return cat, prio, conf, summary, actions, reply

    if "production_outage" in entities.risk_flags or any(
        k in corpus for k in ("500 error", "production down", "outage", "sev1", "webhook failing", "service unavailable")
    ):
        cat = "support_incident"
        prio = "P1_CRITICAL"
        conf = 0.93
        summary = f"Production incident reported by {sender_label}; immediate engineering triage needed."
        actions = [
            "Page engineering-oncall within 15m SLA",
            "Check API gateway error logs and recent deployments",
            "Send incident acknowledgment to customer",
        ]
        reply = ReplyDraft(
            subject=f"[P1 Incident] Re: {ingest.subject or 'Service Disruption'}",
            body=(
                f"Hi {sender_label},\n\n"
                "We have escalated this production issue as a P1 incident to our on-call engineering team (15-minute SLA).\n"
                "We are inspecting the logs right now and will post the next update within 15 minutes.\n\n"
                "Best,\nOperations Engineering"
            ),
        )
        return cat, prio, conf, summary, actions, reply

    if any(k in corpus for k in ("nda", "msa", "contract", "agreement", "compliance", "dpa", "legal")):
        cat = "legal_contract"
        prio = "P2_HIGH"
        conf = 0.89
        summary = "Contractual or legal review document requiring counsel sign-off."
        actions = [
            "Route document to legal-review queue",
            "Verify liability caps, payment terms, and governing law",
        ]
        reply = ReplyDraft(
            subject=f"Re: {ingest.subject or 'Agreement Review'}",
            body=(
                f"Hi {sender_label},\n\n"
                "Received the agreement. Our legal operations desk is reviewing the terms and will return redlines or confirmation within 1 business day.\n\n"
                "Best,\nOperations Desk"
            ),
        )
        return cat, prio, conf, summary, actions, reply

    if entities.invoice_numbers or any(k in corpus for k in ("invoice", "overdue", "remittance", "wire transfer", "billing", "payment due")):
        cat = "billing_invoice"
        is_urgent = "overdue" in corpus or "legal_threat_or_chargeback" in entities.risk_flags or entities.max_amount_usd >= 5000
        prio = "P2_HIGH" if is_urgent else "P3_NORMAL"
        conf = 0.91
        inv_ref = entities.invoice_numbers[0] if entities.invoice_numbers else "referenced invoice"
        amt_ref = entities.amounts[0] if entities.amounts else "the stated amount"
        summary = f"Billing / AP item ({inv_ref}, {amt_ref}) routed to Finance AP."
        actions = [
            f"Verify {inv_ref} against approved purchase orders",
            "Confirm bank/remittance details before releasing payment",
        ]
        reply = ReplyDraft(
            subject=f"Re: {ingest.subject or inv_ref}",
            body=(
                f"Hi {sender_label},\n\n"
                f"Thank you for sending {inv_ref} ({amt_ref}). Our Finance AP team has logged it for verification "
                "and will confirm the scheduled settlement date shortly.\n\n"
                "Best,\nFinance Operations"
            ),
        )
        return cat, prio, conf, summary, actions, reply

    if any(k in corpus for k in ("automate", "budget", "proposal", "quote", "demo", "scraping", "pipeline", "n8n", "looking to hire")):
        cat = "sales_lead"
        prio = "P2_HIGH" if entities.max_amount_usd >= 3000 or "asap" in corpus else "P3_NORMAL"
        conf = 0.88
        amt_note = f" (est. budget {entities.amounts[0]})" if entities.amounts else ""
        summary = f"Qualified inbound B2B automation inquiry{amt_note}."
        actions = [
            "Log lead in CRM (sales-revops)",
            "Prepare 2-minute architecture prototype / Loom walkthrough",
        ]
        reply = ReplyDraft(
            subject=f"Re: {ingest.subject or 'Automation Inquiry'}",
            body=(
                f"Hi {sender_label},\n\n"
                "Thanks for reaching out—this fits squarely in our automation & data pipeline stack. "
                "I've reviewed your scope and can put together a quick architecture outline and prototype.\n\n"
                "Could you share sample inputs or target systems so we can lock in timeline and fixed pricing?\n\n"
                "Best,\nAlex"
            ),
        )
        return cat, prio, conf, summary, actions, reply

    cat = "operations_request"
    prio = "P3_NORMAL"
    conf = 0.85
    summary = "Standard internal/partner operations request."
    actions = ["Assign to ops-desk queue", "Execute standard access/workflow checklist"]
    reply = ReplyDraft(
        subject=f"Re: {ingest.subject or 'Operations Request'}",
        body=(
            f"Hi {sender_label},\n\n"
            "Your operations request has been logged in our desk queue and will be handled within our standard SLA.\n\n"
            "Best,\nOperations Desk"
        ),
    )
    return cat, prio, conf, summary, actions, reply


async def _llm_triage(
    ingest: IngestInput,
    entities: ExtractedEntities,
    settings: Settings,
) -> tuple[Category, Priority, float, str, list[str], ReplyDraft] | None:
    if not settings.openai_api_key:
        return None

    prompt = (
        "Classify this incoming B2B operational message/document and return ONLY strict JSON with keys:\n"
        "category (one of: billing_invoice, sales_lead, support_incident, legal_contract, operations_request, spam_noise),\n"
        "priority (one of: P1_CRITICAL, P2_HIGH, P3_NORMAL, P4_LOW),\n"
        "confidence (float 0.0-1.0),\n"
        "summary (str),\n"
        "recommended_actions (list[str], 2-4 concise steps),\n"
        "reply_subject (str), reply_body (str).\n\n"
        f"Sender: {ingest.sender}\nSubject: {ingest.subject}\n"
        f"Extracted entities: {entities.model_dump_json()}\n"
        f"Content:\n{ingest.content[:2200]}"
    )

    endpoint = f"{settings.openai_base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.llm_model,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": "You are an autonomous AI operations triage engine. Output strict JSON."},
            {"role": "user", "content": prompt},
        ],
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(endpoint, headers=headers, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            match = re.search(r"\{.*\}", content, re.DOTALL)
            data = json.loads(match.group(0) if match else content)

        cat = data["category"]
        prio = data["priority"]
        if cat not in TARGET_QUEUES or prio not in SLA_MINUTES:
            return None
        conf = max(0.0, min(1.0, float(data.get("confidence", 0.85))))
        actions = [str(a) for a in data.get("recommended_actions", [])][:4] or ["Review in queue"]
        reply = ReplyDraft(
            subject=str(data.get("reply_subject") or f"Re: {ingest.subject}"),
            body=str(data.get("reply_body") or "Received and queued."),
        )
        return cat, prio, conf, str(data.get("summary") or "Triaged via LLM."), actions, reply
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        return None


async def triage_ingest(ingest: IngestInput, settings: Settings) -> WorkItem:
    """Extract entities, classify & route item, enforce governance gate, and draft reply."""
    combined_text = f"{ingest.sender}\n{ingest.subject}\n{ingest.content}"
    entities = extract_entities(
        combined_text, high_value_threshold=settings.high_value_review_threshold
    )

    source_mode: str = "heuristic"
    llm_res = await _llm_triage(ingest, entities, settings)
    if llm_res is not None:
        cat, prio, conf, summary, actions, reply = llm_res
        source_mode = "llm"
    else:
        cat, prio, conf, summary, actions, reply = _classify_heuristic(ingest, entities)

    status, review_reasons = apply_governance_gate(
        category=cat,
        priority=prio,
        confidence=conf,
        entities=entities,
        settings=settings,
    )

    return WorkItem(
        source_type=ingest.source_type,
        filename=ingest.filename,
        sender=ingest.sender or (entities.emails[0] if entities.emails else "unknown"),
        subject=ingest.subject or ingest.filename or "Untitled Item",
        raw_preview=ingest.content[:400],
        category=cat,
        priority=prio,
        sla_minutes=SLA_MINUTES[prio],
        target_queue=TARGET_QUEUES[cat],
        confidence=conf,
        status=status,
        review_reasons=review_reasons,
        summary=summary,
        entities=entities,
        recommended_actions=actions,
        draft_reply=reply,
        source_mode="llm" if source_mode == "llm" else "heuristic",
    )
