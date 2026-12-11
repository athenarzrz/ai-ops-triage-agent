import csv
import io
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from ai_ops.models import (
    AuditEntry,
    ExtractedEntities,
    ReplyDraft,
    WorkItem,
    WorkStatus,
)


class OpsStorage:
    """WAL-enabled SQLite persistence for triaged work items and audit log."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS work_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_type TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    raw_preview TEXT NOT NULL,
                    category TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    sla_minutes INTEGER NOT NULL,
                    target_queue TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    status TEXT NOT NULL,
                    review_reasons_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    entities_json TEXT NOT NULL,
                    recommended_actions_json TEXT NOT NULL,
                    draft_reply_json TEXT NOT NULL,
                    source_mode TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    work_item_id INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def _row_to_item(self, row: sqlite3.Row) -> WorkItem:
        return WorkItem(
            id=row["id"],
            source_type=row["source_type"],
            filename=row["filename"],
            sender=row["sender"],
            subject=row["subject"],
            raw_preview=row["raw_preview"],
            category=row["category"],
            priority=row["priority"],
            sla_minutes=row["sla_minutes"],
            target_queue=row["target_queue"],
            confidence=row["confidence"],
            status=row["status"],
            review_reasons=json.loads(row["review_reasons_json"]),
            summary=row["summary"],
            entities=ExtractedEntities.model_validate_json(row["entities_json"]),
            recommended_actions=json.loads(row["recommended_actions_json"]),
            draft_reply=ReplyDraft.model_validate_json(row["draft_reply_json"]),
            source_mode=row["source_mode"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def create_item(self, item: WorkItem) -> WorkItem:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO work_items (
                    source_type, filename, sender, subject, raw_preview,
                    category, priority, sla_minutes, target_queue, confidence,
                    status, review_reasons_json, summary, entities_json,
                    recommended_actions_json, draft_reply_json, source_mode,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.source_type,
                    item.filename,
                    item.sender,
                    item.subject,
                    item.raw_preview,
                    item.category,
                    item.priority,
                    item.sla_minutes,
                    item.target_queue,
                    item.confidence,
                    item.status,
                    json.dumps(item.review_reasons),
                    item.summary,
                    item.entities.model_dump_json(),
                    json.dumps(item.recommended_actions),
                    item.draft_reply.model_dump_json(),
                    item.source_mode,
                    now,
                    now,
                ),
            )
            item_id = int(cur.lastrowid or 0)
        created = self.get_item(item_id)
        assert created is not None
        return created

    def get_item(self, item_id: int) -> WorkItem | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM work_items WHERE id = ?", (item_id,)).fetchone()
        return self._row_to_item(row) if row else None

    def list_items(
        self,
        *,
        status: str = "",
        priority: str = "",
        category: str = "",
        query: str = "",
    ) -> list[WorkItem]:
        sql = "SELECT * FROM work_items WHERE 1=1"
        params: list[object] = []

        if status.strip():
            sql += " AND status = ?"
            params.append(status.strip())
        if priority.strip():
            sql += " AND priority = ?"
            params.append(priority.strip())
        if category.strip():
            sql += " AND category = ?"
            params.append(category.strip())
        if query.strip():
            like = f"%{query.strip().lower()}%"
            sql += (
                " AND (LOWER(sender) LIKE ? OR LOWER(subject) LIKE ? "
                "OR LOWER(summary) LIKE ? OR LOWER(entities_json) LIKE ?)"
            )
            params.extend([like, like, like, like])

        sql += " ORDER BY id DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_item(r) for r in rows]

    def update_item_decision(
        self,
        item_id: int,
        status: WorkStatus,
        draft_reply: ReplyDraft | None = None,
    ) -> WorkItem | None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            if draft_reply is not None:
                conn.execute(
                    "UPDATE work_items SET status = ?, draft_reply_json = ?, updated_at = ? WHERE id = ?",
                    (status, draft_reply.model_dump_json(), now, item_id),
                )
            else:
                conn.execute(
                    "UPDATE work_items SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, item_id),
                )
        return self.get_item(item_id)

    def delete_item(self, item_id: int) -> bool:
        with self._connect() as conn:
            conn.execute("DELETE FROM audit_log WHERE work_item_id = ?", (item_id,))
            cur = conn.execute("DELETE FROM work_items WHERE id = ?", (item_id,))
            return cur.rowcount > 0

    def add_audit(self, work_item_id: int, actor: str, action: str, details: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (work_item_id, actor, action, details, created_at) VALUES (?, ?, ?, ?, ?)",
                (work_item_id, actor, action, details, now),
            )

    def list_audit(self, *, work_item_id: int | None = None, limit: int = 40) -> list[AuditEntry]:
        if work_item_id is not None:
            sql = "SELECT * FROM audit_log WHERE work_item_id = ? ORDER BY id DESC LIMIT ?"
            params: tuple[object, ...] = (work_item_id, limit)
        else:
            sql = "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?"
            params = (limit,)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            AuditEntry(
                id=r["id"],
                work_item_id=r["work_item_id"],
                actor=r["actor"],
                action=r["action"],
                details=r["details"],
                created_at=datetime.fromisoformat(r["created_at"]),
            )
            for r in rows
        ]

    def get_stats(self) -> dict[str, object]:
        with self._connect() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'needs_review' THEN 1 ELSE 0 END) AS needs_review,
                    SUM(CASE WHEN status IN ('auto_approved', 'dispatched') THEN 1 ELSE 0 END) AS auto_or_dispatched,
                    SUM(CASE WHEN status = 'dispatched' THEN 1 ELSE 0 END) AS dispatched,
                    SUM(CASE WHEN priority = 'P1_CRITICAL' THEN 1 ELSE 0 END) AS p1_count
                FROM work_items
                """
            ).fetchone()
        total = int(agg["total"] or 0)
        auto_or_disp = int(agg["auto_or_dispatched"] or 0)
        auto_pct = round((auto_or_disp / total) * 100, 1) if total else 0.0
        est_hours_saved = round(total * 0.25, 2)
        return {
            "total_items": total,
            "needs_review": int(agg["needs_review"] or 0),
            "dispatched": int(agg["dispatched"] or 0),
            "p1_critical": int(agg["p1_count"] or 0),
            "auto_handled_pct": auto_pct,
            "est_hours_saved": est_hours_saved,
        }

    def export_csv(self) -> str:
        items = self.list_items()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "status",
                "priority",
                "category",
                "target_queue",
                "sla_minutes",
                "sender",
                "subject",
                "max_amount_usd",
                "invoice_numbers",
                "risk_flags",
                "summary",
            ]
        )
        for it in items:
            writer.writerow(
                [
                    it.id,
                    it.status,
                    it.priority,
                    it.category,
                    it.target_queue,
                    it.sla_minutes,
                    it.sender,
                    it.subject,
                    it.entities.max_amount_usd,
                    "; ".join(it.entities.invoice_numbers),
                    "; ".join(it.entities.risk_flags),
                    it.summary,
                ]
            )
        return buf.getvalue()
