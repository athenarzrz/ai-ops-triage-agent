from pathlib import Path

from typer.testing import CliRunner

from ai_ops.cli import app as cli_app
from ai_ops.config import Settings, get_settings
from ai_ops.extractor import extract_entities
from ai_ops.models import IngestInput
from ai_ops.parsers import parse_file_bytes
from ai_ops.pipeline import approve_and_dispatch, process_ingest
from ai_ops.storage import OpsStorage


def _minimal_pdf_bytes(text: str) -> bytes:
    """Build a minimal valid single-page PDF containing extractable text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("latin-1") + stream + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1"))
    return bytes(buf)


def test_parse_pdf_eml_and_json() -> None:
    pdf_ing = parse_file_bytes("invoice.pdf", _minimal_pdf_bytes("Invoice INV-2026-991 for $7500"))
    assert "INV-2026-991" in pdf_ing.content
    assert "$7500" in pdf_ing.content

    eml_bytes = b"From: ops@acme.io\nSubject: API 500 error\n\nProduction down, cannot login."
    eml_ing = parse_file_bytes("alert.eml", eml_bytes)
    assert eml_ing.sender == "ops@acme.io"
    assert eml_ing.subject == "API 500 error"
    assert "Production down" in eml_ing.content

    json_ing = parse_file_bytes("ticket.json", b'{"sender": "a@b.com", "subject": "Help", "content": "Need staging access"}')
    assert json_ing.sender == "a@b.com"
    assert "Need staging access" in json_ing.content


def test_extractor_amounts_and_risk_flags() -> None:
    ent = extract_entities(
        "Overdue INV-2026-441 for $18,400.00 due 2026-12-20. Threatening chargeback. Key sk-test1234567890abcdef",
        high_value_threshold=5000.0,
    )
    assert ent.max_amount_usd == 18400.0
    assert "INV-2026-441" in ent.invoice_numbers
    assert "high_value_transaction" in ent.risk_flags
    assert "legal_threat_or_chargeback" in ent.risk_flags
    assert "potential_card_or_secret" in ent.risk_flags


async def test_governance_gate_and_dispatch_audit(tmp_path: Path) -> None:
    db_path = tmp_path / "ops_test.db"
    settings = Settings(ops_db_path=db_path)

    # High-value invoice -> needs_review
    inv = await process_ingest(
        IngestInput(
            sender="billing@vendor.io",
            subject="Overdue INV-2026-100",
            content="Amount due: $9,500.00 overdue.",
        ),
        settings=settings,
    )
    assert inv.category == "billing_invoice"
    assert inv.status == "needs_review"
    assert any("exceeds" in r for r in inv.review_reasons)

    # Routine ops request -> auto_approved
    routine = await process_ingest(
        IngestInput(
            sender="teammate@internal.io",
            subject="Staging DB read-only access",
            content="Please grant read-only staging access for reporting.",
        ),
        settings=settings,
    )
    assert routine.category == "operations_request"
    assert routine.status == "auto_approved"

    # Approve & dispatch high-value item with edited reply
    assert inv.id is not None
    dispatched = await approve_and_dispatch(
        inv.id,
        reply_subject="Approved INV-2026-100",
        settings=settings,
    )
    assert dispatched is not None
    assert dispatched.status == "dispatched"
    assert dispatched.draft_reply.subject == "Approved INV-2026-100"

    audit = OpsStorage(db_path).list_audit(work_item_id=inv.id)
    assert len(audit) >= 3


def test_cli_process_samples_and_export(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "cli_ops.db"
    out_csv = tmp_path / "ops.csv"
    monkeypatch.setenv("OPS_DB_PATH", str(db_path))
    get_settings.cache_clear()

    samples_dir = Path(__file__).resolve().parent.parent / "samples"
    runner = CliRunner()
    res = runner.invoke(cli_app, ["process", str(samples_dir)])
    assert res.exit_code == 0, res.output
    assert "AI Ops Triage Queue" in res.output

    res_exp = runner.invoke(cli_app, ["export", "--format", "csv", "--output", str(out_csv)])
    assert res_exp.exit_code == 0, res_exp.output
    assert out_csv.exists()
    assert "INV-2026-8841" in out_csv.read_text(encoding="utf-8")
