from pathlib import Path

from fastapi.testclient import TestClient

from ai_ops.config import get_settings
from ai_ops.web import app


def test_web_console_upload_approve_reject_and_audit(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "web_ops.db"
    monkeypatch.setenv("OPS_DB_PATH", str(db_path))
    get_settings.cache_clear()

    client = TestClient(app)

    assert client.get("/health").status_code == 200

    # Multipart upload of real .eml content
    eml_bytes = b"From: cto@client.io\nSubject: Production Down 500 error\n\nAll webhooks failing SEV1."
    up = client.post(
        "/api/ingest/upload",
        files={"file": ("outage.eml", eml_bytes, "message/rfc822")},
    )
    assert up.status_code == 200
    up_item = up.json()
    assert up_item["priority"] == "P1_CRITICAL"
    assert up_item["status"] == "needs_review"

    # JSON ingest + reject
    ing = client.post(
        "/api/ingest",
        json={"sender": "spam@seo.biz", "subject": "Buy SEO backlinks", "content": "Unsubscribe here."},
    )
    assert ing.status_code == 200
    spam_id = ing.json()["id"]
    assert client.post(f"/api/items/{spam_id}/reject").json()["status"] == "rejected"

    # Approve P1 item with custom reply
    app_res = client.post(
        f"/api/items/{up_item['id']}/approve",
        json={"reply_subject": "P1 Ack", "reply_body": "On-call engineer assigned."},
    )
    assert app_res.status_code == 200
    assert app_res.json()["status"] == "dispatched"

    stats = client.get("/api/stats").json()
    assert stats["total_items"] == 2
    assert stats["dispatched"] == 1

    assert len(client.get("/api/audit").json()) >= 4
    assert "INV" in client.get("/api/export/csv").text or "P1_CRITICAL" in client.get("/api/export/csv").text
    assert "AI Operations" in client.get("/").text
