import re

from ai_ops.models import ExtractedEntities

AMOUNT_RE = re.compile(
    r"(?:(\$|USD|EUR|USDT)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?))|"
    r"(?:([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*(USD|EUR|USDT))",
    re.I,
)
INVOICE_RE = re.compile(r"\b(?:INV|PO|BILL|ORDER)[-_#]?[A-Z0-9-]{3,16}\b", re.I)
DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}|ASAP|EOD|overdue)\b",
    re.I,
)
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
CARD_RE = re.compile(r"\b(?:\d[ -]?){15,16}\b")
SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|seed phrase|password\s*:)", re.I)


def extract_entities(text: str, *, high_value_threshold: float = 5000.0) -> ExtractedEntities:
    """Extract monetary amounts, invoice IDs, due dates, contacts, and compliance risk flags."""
    amounts: list[str] = []
    max_amount = 0.0

    for match in AMOUNT_RE.finditer(text):
        raw_str = match.group(0).strip()
        num_str = match.group(2) or match.group(3) or "0"
        try:
            val = float(num_str.replace(",", ""))
        except ValueError:
            val = 0.0
        if raw_str not in amounts:
            amounts.append(raw_str)
        if val > max_amount:
            max_amount = val

    invoices = list(dict.fromkeys(m.group(0).upper() for m in INVOICE_RE.finditer(text)))
    dates = list(dict.fromkeys(m.group(0) for m in DATE_RE.finditer(text)))
    emails = list(dict.fromkeys(m.group(0).lower() for m in EMAIL_RE.finditer(text)))
    domains = list(dict.fromkeys(e.split("@", 1)[1] for e in emails))

    low = text.lower()
    risk_flags: list[str] = []

    if CARD_RE.search(text) or SECRET_RE.search(text):
        risk_flags.append("potential_card_or_secret")
    if any(k in low for k in ("chargeback", "lawsuit", "attorney", "breach of contract", "gdpr violation")):
        risk_flags.append("legal_threat_or_chargeback")
    if any(k in low for k in ("production down", "500 error", "outage", "sev1", "cannot login", "data loss")):
        risk_flags.append("production_outage")
    if max_amount >= high_value_threshold:
        risk_flags.append("high_value_transaction")

    return ExtractedEntities(
        amounts=amounts,
        max_amount_usd=max_amount,
        invoice_numbers=invoices,
        due_dates=dates,
        emails=emails,
        domains=domains,
        risk_flags=risk_flags,
    )
