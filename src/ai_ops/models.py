from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "billing_invoice",
    "sales_lead",
    "support_incident",
    "legal_contract",
    "operations_request",
    "spam_noise",
]
Priority = Literal["P1_CRITICAL", "P2_HIGH", "P3_NORMAL", "P4_LOW"]
WorkStatus = Literal["needs_review", "auto_approved", "approved", "rejected", "dispatched"]


class ExtractedEntities(BaseModel):
    """Structured entities and risk flags extracted from an incoming document/message."""

    amounts: list[str] = Field(default_factory=list)
    max_amount_usd: float = 0.0
    invoice_numbers: list[str] = Field(default_factory=list)
    due_dates: list[str] = Field(default_factory=list)
    emails: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    risk_flags: list[str] = Field(default_factory=list)


class ReplyDraft(BaseModel):
    """Actionable response draft prepared by the triage engine."""

    subject: str
    body: str


class IngestInput(BaseModel):
    """Normalized incoming payload from file upload, email, webhook, or CLI."""

    source_type: Literal["upload", "email", "webhook", "cli", "sample"] = "webhook"
    filename: str = ""
    sender: str = ""
    subject: str = ""
    content: str


class WorkItem(BaseModel):
    """Triaged operational work item persisted in SQLite."""

    id: int | None = None
    source_type: Literal["upload", "email", "webhook", "cli", "sample"] = "webhook"
    filename: str = ""
    sender: str = ""
    subject: str = ""
    raw_preview: str = ""
    category: Category
    priority: Priority
    sla_minutes: int
    target_queue: str
    confidence: float = Field(ge=0.0, le=1.0)
    status: WorkStatus
    review_reasons: list[str] = Field(default_factory=list)
    summary: str
    entities: ExtractedEntities
    recommended_actions: list[str] = Field(default_factory=list)
    draft_reply: ReplyDraft
    source_mode: Literal["llm", "heuristic"] = "heuristic"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AuditEntry(BaseModel):
    """Immutable audit trail entry for compliance & human-in-the-loop tracking."""

    id: int
    work_item_id: int
    actor: str
    action: str
    details: str
    created_at: datetime
