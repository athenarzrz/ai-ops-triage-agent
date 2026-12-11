# Autonomous AI Operations & Document Triage Agent

Production-ready AI operations engine that ingests **PDF invoices/contracts, RFC822 `.eml` emails, JSON webhooks, and text tickets**, extracts monetary amounts, invoice IDs, deadlines, and compliance risk flags, routes items by **priority & SLA**, enforces a **Human-in-the-Loop approval gate**, logs an **immutable audit trail**, and dispatches approved actions to **Slack / n8n / CRM**.

---

## Architecture

```mermaid
flowchart LR
    A[PDF / EML / JSON / Webhook] --> B[Document & Email Parser\npypdf · email.policy]
    B --> C[Entity & Risk Extractor\nAmounts · Invoices · Dates · Risk Flags]
    C --> D[AI / Rule Triage Engine\nCategory · P1-P4 SLA · Queue · Draft Reply]
    D --> E{Human-in-the-Loop Gate\nP1 / Legal / >=$5k / Risks}
    E -- High Risk --> F[needs_review\nOperator Console + Editable Reply]
    E -- Safe & High Conf --> G[auto_approved]
    F --> H[Approve & Dispatch + Audit Log]
    G --> H
    H --> I[n8n / Slack / CRM Webhook]
```

---

## Key Features

- **Multi-Format Ingestion (`parsers.py`):** Real parsing for `.pdf` (`pypdf`), `.eml` (headers + multipart body), `.json`, `.txt`, and `.md` via CLI or `POST /api/ingest/upload`.
- **Entity & Risk Extraction (`extractor.py`):** Extracts USD/EUR/USDT amounts, invoice/PO numbers, due dates, and flags `potential_card_or_secret`, `legal_threat_or_chargeback`, `production_outage`, and `high_value_transaction`.
- **Human-in-the-Loop Governance Gate (`triage_engine.py`):** Automatically holds `P1_CRITICAL`, `legal_contract`, high-value items (`>= $5,000`), or critical risk flags for operator review with explicit reasons, while auto-approving safe routine requests.
- **FastAPI AI Operations Console (`web.py`):** Upload real files, paste tickets, inspect extracted entities, edit draft replies before dispatching, filter by status/priority/category, view audit logs, and export CSV/JSON.

---

## Quickstart

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```bash
# 1. Install dependencies
uv sync

# 2. Process real sample documents (.eml & .txt)
uv run ai-ops process samples/

# 3. Launch the AI Operations Console
uv run ai-ops web --host 127.0.0.1 --port 8010
```

Open `http://127.0.0.1:8010` in your browser.

---

## CLI & Verification

```bash
uv run ai-ops demo
uv run ai-ops list --status needs_review
uv run ai-ops approve 1
uv run ai-ops export --format csv --output exports/ops_report.csv

uv run ruff check src tests
uv run pytest -v
docker compose up --build -d
```
