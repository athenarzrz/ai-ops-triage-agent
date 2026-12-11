from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from ai_ops.config import get_settings
from ai_ops.models import AuditEntry, IngestInput, WorkItem
from ai_ops.parsers import parse_file_bytes
from ai_ops.pipeline import (
    approve_and_dispatch,
    load_realistic_ops_batch,
    process_ingest,
)
from ai_ops.storage import OpsStorage

app = FastAPI(
    title="AI Operations & Document Triage Agent",
    version="0.1.0",
    description=(
        "PDF/EML/JSON ingestion, entity & risk extraction, SLA routing, "
        "human-in-the-loop gate, audit trail, and n8n webhook dispatch."
    ),
)


class IngestRequest(BaseModel):
    """JSON payload accepted from webhooks, forms, or n8n."""

    sender: str = ""
    subject: str = ""
    content: str
    source_type: str = "webhook"


class ApproveRequest(BaseModel):
    """Optional edited reply when operator approves a work item."""

    reply_subject: str | None = None
    reply_body: str | None = None
    actor: str = "operator"


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe."""
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/stats")
async def get_stats() -> dict[str, object]:
    """Return KPI aggregates and engine capability flags."""
    settings = get_settings()
    stats = OpsStorage(settings.ops_db_path).get_stats()
    stats["capabilities"] = {
        "pdf_eml_parser": True,
        "high_value_threshold": settings.high_value_review_threshold,
        "llm_configured": bool(settings.openai_api_key),
        "webhook_live": bool(settings.outbound_webhook_url),
    }
    return stats


@app.get("/api/items", response_model=list[WorkItem])
async def list_items(
    status: str = Query(default=""),
    priority: str = Query(default=""),
    category: str = Query(default=""),
    q: str = Query(default=""),
) -> list[WorkItem]:
    """List triaged work items with optional filters."""
    settings = get_settings()
    return OpsStorage(settings.ops_db_path).list_items(
        status=status,
        priority=priority,
        category=category,
        query=q,
    )


@app.get("/api/items/{item_id}")
async def get_item_detail(item_id: int) -> dict[str, object]:
    """Fetch a work item together with its audit trail."""
    settings = get_settings()
    storage = OpsStorage(settings.ops_db_path)
    item = storage.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Work item not found")
    audit = storage.list_audit(work_item_id=item_id)
    return {"item": item.model_dump(mode="json"), "audit": [a.model_dump(mode="json") for a in audit]}


@app.post("/api/ingest", response_model=WorkItem)
async def ingest_json(payload: IngestRequest) -> WorkItem:
    """Ingest a message or webhook event and run AI triage."""
    settings = get_settings()
    src = payload.source_type if payload.source_type in ("upload", "email", "webhook", "cli", "sample") else "webhook"
    ingest = IngestInput(
        source_type=src,  # type: ignore[arg-type]
        sender=payload.sender,
        subject=payload.subject,
        content=payload.content,
    )
    return await process_ingest(ingest, settings=settings)


@app.post("/api/ingest/upload", response_model=WorkItem)
async def ingest_upload(file: UploadFile = File(...)) -> WorkItem:  # noqa: B008
    """Upload and triage a real .pdf, .eml, .txt, .md, or .json document."""
    settings = get_settings()
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    ingest = parse_file_bytes(file.filename or "document.txt", data)
    return await process_ingest(ingest, settings=settings)


@app.post("/api/ingest/sample-batch", response_model=list[WorkItem])
async def ingest_sample_batch() -> list[WorkItem]:
    """Load the built-in 6-case operational dataset."""
    settings = get_settings()
    return await load_realistic_ops_batch(settings=settings)


@app.post("/api/items/{item_id}/approve", response_model=WorkItem)
async def approve_item(item_id: int, payload: ApproveRequest | None = None) -> WorkItem:
    """Approve a work item (optionally updating draft reply) and dispatch it."""
    settings = get_settings()
    req = payload or ApproveRequest()
    updated = await approve_and_dispatch(
        item_id,
        reply_subject=req.reply_subject,
        reply_body=req.reply_body,
        actor=req.actor,
        settings=settings,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Work item not found")
    return updated


@app.post("/api/items/{item_id}/reject", response_model=WorkItem)
async def reject_item(item_id: int) -> WorkItem:
    """Reject a work item without dispatching."""
    settings = get_settings()
    storage = OpsStorage(settings.ops_db_path)
    updated = storage.update_item_decision(item_id, "rejected")
    if updated is None:
        raise HTTPException(status_code=404, detail="Work item not found")
    storage.add_audit(item_id, "operator", "rejected", "Rejected in console")
    return updated


@app.delete("/api/items/{item_id}")
async def delete_item(item_id: int) -> dict[str, bool]:
    """Delete a work item and its audit entries."""
    settings = get_settings()
    if not OpsStorage(settings.ops_db_path).delete_item(item_id):
        raise HTTPException(status_code=404, detail="Work item not found")
    return {"deleted": True}


@app.get("/api/audit", response_model=list[AuditEntry])
async def list_audit(limit: int = Query(default=30, ge=1, le=100)) -> list[AuditEntry]:
    """Return global recent audit log entries."""
    settings = get_settings()
    return OpsStorage(settings.ops_db_path).list_audit(limit=limit)


@app.get("/api/export/csv")
async def export_csv() -> PlainTextResponse:
    """Export all triaged work items as CSV."""
    settings = get_settings()
    csv_text = OpsStorage(settings.ops_db_path).export_csv()
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ai_ops_triage.csv"'},
    )


@app.get("/api/export/json")
async def export_json() -> JSONResponse:
    """Export all triaged work items as JSON."""
    settings = get_settings()
    items = OpsStorage(settings.ops_db_path).list_items()
    return JSONResponse(content=[it.model_dump(mode="json") for it in items])


CONSOLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>AI Operations &amp; Document Triage Console</title>
  <style>
    :root {
      --bg:#080c17; --card:#101729; --card2:#151f36; --border:#233152;
      --text:#e8eeff; --muted:#8e9dc4; --accent:#5b8cff; --green:#4ade80;
      --yellow:#facc15; --red:#f87171;
    }
    * { box-sizing:border-box; }
    body { margin:0; font-family:Inter,system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--text); padding:24px; }
    .wrap { max-width:1320px; margin:0 auto; }
    .topbar { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:16px; margin-bottom:20px; }
    h1 { margin:0; font-size:22px; }
    .sub { color:var(--muted); font-size:13px; margin-top:4px; }
    .badges { display:flex; gap:8px; flex-wrap:wrap; margin-top:8px; }
    .pill { font-size:11px; padding:3px 9px; border-radius:999px; border:1px solid var(--border); background:var(--card2); color:var(--muted); }
    .pill.on { border-color:#1f513b; color:var(--green); background:#0f291e; }
    .actions { display:flex; gap:10px; flex-wrap:wrap; }
    .btn { background:var(--accent); color:#fff; border:none; padding:9px 14px; border-radius:8px; cursor:pointer; font-weight:600; font-size:13px; text-decoration:none; display:inline-flex; align-items:center; gap:6px; }
    .btn.sec { background:var(--card2); border:1px solid var(--border); color:var(--text); }
    .btn.danger { background:#3a1821; border:1px solid #6b2434; color:#fca5a5; }
    .panel { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:18px; }
    .tabs { display:flex; gap:8px; margin-bottom:12px; }
    .tab { padding:7px 12px; border-radius:8px; background:var(--card2); border:1px solid var(--border); color:var(--muted); cursor:pointer; font-size:13px; font-weight:600; }
    .tab.active { background:var(--accent); border-color:var(--accent); color:#fff; }
    .row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
    input, select, textarea { background:var(--card2); border:1px solid var(--border); color:var(--text); padding:9px 12px; border-radius:8px; font-size:13px; font-family:inherit; }
    input[type="text"] { flex:1; min-width:200px; }
    textarea { width:100%; min-height:84px; resize:vertical; }
    .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-bottom:18px; }
    .kpi { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px 16px; }
    .kpi .label { color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.05em; }
    .kpi .val { font-size:24px; font-weight:700; margin-top:6px; }
    .status-bar { font-size:12px; color:var(--muted); margin-top:10px; min-height:18px; }
    table { width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:12px; overflow:hidden; margin-bottom:18px; }
    th, td { padding:11px 13px; text-align:left; border-bottom:1px solid var(--border); font-size:13px; vertical-align:top; }
    th { color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase; background:var(--card2); }
    .prio { display:inline-block; padding:3px 8px; border-radius:999px; font-weight:700; font-size:11px; }
    .p1 { background:#3a1821; color:var(--red); }
    .p2 { background:#3d3012; color:var(--yellow); }
    .p3 { background:#132b52; color:#93c5fd; }
    .p4 { background:var(--card2); color:var(--muted); }
    .st { display:inline-block; padding:2px 8px; border-radius:6px; font-size:11px; border:1px solid var(--border); }
    .st-review { border-color:#7c5814; color:var(--yellow); background:#291f0a; }
    .st-ok { border-color:#1f513b; color:var(--green); background:#0f291e; }
    .st-rej { border-color:#6b2434; color:var(--red); background:#2b1118; }
    .tag { display:inline-block; background:var(--card2); border:1px solid var(--border); padding:2px 7px; border-radius:6px; font-size:11px; margin:2px 4px 2px 0; }
    .meta { color:var(--muted); font-size:11px; margin-top:3px; }
    .empty { text-align:center; padding:30px; color:var(--muted); }
    .modal-bg { position:fixed; inset:0; background:rgba(3,6,14,.8); display:none; align-items:center; justify-content:center; padding:20px; z-index:50; }
    .modal-bg.open { display:flex; }
    .modal { background:var(--card); border:1px solid var(--border); border-radius:14px; max-width:820px; width:100%; max-height:90vh; overflow-y:auto; padding:22px; }
    .section-title { font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); margin:14px 0 6px; font-weight:700; }
    .alert { background:#291f0a; border:1px solid #7c5814; color:#fde68a; border-radius:8px; padding:10px 12px; font-size:12px; margin:10px 0; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="topbar">
      <div>
        <h1>AI Operations &amp; Document Triage Console</h1>
        <div class="sub">PDF / EML / JSON Ingestion &rarr; Entity &amp; Risk Extraction &rarr; SLA Routing &amp; Human-in-the-Loop Gate</div>
        <div class="badges" id="cap-badges"></div>
      </div>
      <div class="actions">
        <a class="btn sec" href="/api/export/csv">Export CSV</a>
        <a class="btn sec" href="/api/export/json">Export JSON</a>
      </div>
    </div>

    <div class="panel">
      <div class="tabs">
        <button class="tab active" onclick="switchTab('upload', this)">Upload Real File (.pdf, .eml, .txt, .json)</button>
        <button class="tab" onclick="switchTab('paste', this)">Paste Incoming Message / Ticket</button>
      </div>

      <div id="tab-upload">
        <div class="row">
          <input type="file" id="file-input" accept=".pdf,.eml,.txt,.md,.json" />
          <button class="btn" onclick="uploadFile()">Process File</button>
          <button class="btn sec" onclick="loadSampleBatch()">Load 6-Case Ops Batch</button>
        </div>
      </div>

      <div id="tab-paste" style="display:none">
        <div class="row" style="margin-bottom:8px">
          <input type="text" id="in-sender" placeholder="Sender email (e.g. cfo@client.com)" />
          <input type="text" id="in-subject" placeholder="Subject (e.g. Overdue Invoice INV-2026-412 for $8,500)" />
        </div>
        <textarea id="in-content" placeholder="Paste email body, invoice text, contract summary, or support incident..."></textarea>
        <div class="row" style="margin-top:8px">
          <button class="btn" onclick="ingestText()">Triage Message</button>
        </div>
      </div>
      <div class="status-bar" id="status-bar">Ready.</div>
    </div>

    <div class="kpis">
      <div class="kpi"><div class="label">Total Processed</div><div class="val" id="k-total">0</div></div>
      <div class="kpi"><div class="label">Needs Review</div><div class="val" id="k-review">0</div></div>
      <div class="kpi"><div class="label">Auto-Handled</div><div class="val" id="k-auto">0%</div></div>
      <div class="kpi"><div class="label">P1 Critical</div><div class="val" id="k-p1">0</div></div>
      <div class="kpi"><div class="label">Dispatched</div><div class="val" id="k-disp">0</div></div>
      <div class="kpi"><div class="label">Est. Hours Saved</div><div class="val" id="k-hours">0h</div></div>
    </div>

    <div class="panel" style="padding:12px 16px">
      <div class="row">
        <input type="text" id="f-q" placeholder="Search sender, subject, invoice, summary..." oninput="loadItems()" />
        <select id="f-status" onchange="loadItems()">
          <option value="">All Statuses</option>
          <option value="needs_review">needs_review</option>
          <option value="auto_approved">auto_approved</option>
          <option value="dispatched">dispatched</option>
          <option value="rejected">rejected</option>
        </select>
        <select id="f-prio" onchange="loadItems()">
          <option value="">All Priorities</option>
          <option value="P1_CRITICAL">P1_CRITICAL</option>
          <option value="P2_HIGH">P2_HIGH</option>
          <option value="P3_NORMAL">P3_NORMAL</option>
          <option value="P4_LOW">P4_LOW</option>
        </select>
        <select id="f-cat" onchange="loadItems()">
          <option value="">All Categories</option>
          <option value="billing_invoice">billing_invoice</option>
          <option value="support_incident">support_incident</option>
          <option value="sales_lead">sales_lead</option>
          <option value="legal_contract">legal_contract</option>
          <option value="operations_request">operations_request</option>
          <option value="spam_noise">spam_noise</option>
        </select>
      </div>
    </div>

    <table>
      <thead>
        <tr>
          <th>ID / Source</th>
          <th>Priority &amp; SLA</th>
          <th>Category &amp; Queue</th>
          <th>Status</th>
          <th>Amounts / Risk Flags</th>
          <th>Action</th>
        </tr>
      </thead>
      <tbody id="items-body"></tbody>
    </table>
  </div>

  <div class="modal-bg" id="modal-bg" onclick="if(event.target===this) closeModal()">
    <div class="modal" id="modal-body"></div>
  </div>

  <script>
    function esc(s) {
      return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    }
    function switchTab(name, btn) {
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById('tab-upload').style.display = name === 'upload' ? 'block' : 'none';
      document.getElementById('tab-paste').style.display = name === 'paste' ? 'block' : 'none';
    }
    function setStatus(msg) { document.getElementById('status-bar').textContent = msg; }

    async function uploadFile() {
      const inp = document.getElementById('file-input');
      if (!inp.files.length) { setStatus('Select a .pdf, .eml, .txt, or .json file first.'); return; }
      const fd = new FormData();
      fd.append('file', inp.files[0]);
      setStatus(`Processing ${inp.files[0].name}...`);
      const res = await fetch('/api/ingest/upload', {method: 'POST', body: fd});
      const data = await res.json();
      setStatus(`Processed #${data.id}: ${data.category} (${data.priority}) -> ${data.status}`);
      await refreshAll();
    }

    async function ingestText() {
      const sender = document.getElementById('in-sender').value;
      const subject = document.getElementById('in-subject').value;
      const content = document.getElementById('in-content').value.trim();
      if (!content) { setStatus('Paste message content first.'); return; }
      setStatus('Running AI triage...');
      const res = await fetch('/api/ingest', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({sender, subject, content, source_type: 'webhook'})
      });
      const data = await res.json();
      setStatus(`Processed #${data.id}: ${data.category} (${data.priority}) -> ${data.status}`);
      await refreshAll();
    }

    async function loadSampleBatch() {
      setStatus('Loading 6-case operational batch...');
      const res = await fetch('/api/ingest/sample-batch', {method: 'POST'});
      const data = await res.json();
      setStatus(`Loaded ${data.length} operational cases.`);
      await refreshAll();
    }

    async function loadStats() {
      const res = await fetch('/api/stats');
      const s = await res.json();
      document.getElementById('k-total').textContent = s.total_items;
      document.getElementById('k-review').textContent = s.needs_review;
      document.getElementById('k-auto').textContent = s.auto_handled_pct + '%';
      document.getElementById('k-p1').textContent = s.p1_critical;
      document.getElementById('k-disp').textContent = s.dispatched;
      document.getElementById('k-hours').textContent = s.est_hours_saved + 'h';
      const cap = s.capabilities || {};
      document.getElementById('cap-badges').innerHTML = [
        `<span class="pill on">PDF / EML / JSON Parser: ON</span>`,
        `<span class="pill on">HITL Gate: &ge;$${cap.high_value_threshold} / P1 / Legal</span>`,
        `<span class="pill ${cap.llm_configured ? 'on' : ''}">Engine: ${cap.llm_configured ? 'LLM + Rules' : 'Deterministic Rules'}</span>`,
        `<span class="pill ${cap.webhook_live ? 'on' : ''}">Webhook: ${cap.webhook_live ? 'Live' : 'Simulated'}</span>`,
      ].join('');
    }

    async function loadItems() {
      const params = new URLSearchParams({
        q: document.getElementById('f-q').value,
        status: document.getElementById('f-status').value,
        priority: document.getElementById('f-prio').value,
        category: document.getElementById('f-cat').value,
      });
      const res = await fetch('/api/items?' + params.toString());
      const items = await res.json();
      const tbody = document.getElementById('items-body');
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="empty">No work items yet. Upload a file or click Load 6-Case Ops Batch.</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(it => {
        const pCls = it.priority === 'P1_CRITICAL' ? 'p1' : (it.priority === 'P2_HIGH' ? 'p2' : (it.priority === 'P3_NORMAL' ? 'p3' : 'p4'));
        const sCls = it.status === 'needs_review' ? 'st-review' : (it.status === 'rejected' ? 'st-rej' : 'st-ok');
        const ent = it.entities || {};
        const amt = ent.amounts && ent.amounts.length ? `<b>${esc(ent.amounts.join(', '))}</b> ` : '';
        const flags = (ent.risk_flags || []).map(f => `<span class="tag">${esc(f)}</span>`).join('');
        return `<tr>
          <td>
            <div><b>#${it.id}</b> ${esc(it.subject)}</div>
            <div class="meta">${esc(it.sender)} &bull; ${esc(it.filename || it.source_type)}</div>
          </td>
          <td><span class="prio ${pCls}">${esc(it.priority)}</span><div class="meta">SLA: ${it.sla_minutes}m</div></td>
          <td><div>${esc(it.category)}</div><div class="meta">&rarr; ${esc(it.target_queue)}</div></td>
          <td><span class="st ${sCls}">${esc(it.status)}</span></td>
          <td>${amt}${flags || '<span class="meta">No risk flags</span>'}</td>
          <td><button class="btn sec" onclick="openInspector(${it.id})">Review / Action</button></td>
        </tr>`;
      }).join('');
    }

    async function openInspector(id) {
      const res = await fetch('/api/items/' + id);
      const data = await res.json();
      const it = data.item;
      const audit = data.audit || [];
      const reasons = (it.review_reasons || []).length
        ? `<div class="alert"><b>Human Review Required:</b> ${it.review_reasons.map(esc).join(' &bull; ')}</div>` : '';
      const actionsHtml = (it.recommended_actions || []).map(a => `<li>${esc(a)}</li>`).join('');
      const auditHtml = audit.map(a => `<div class="meta">[${esc(a.actor)}] <b>${esc(a.action)}</b>: ${esc(a.details)}</div>`).join('');
      document.getElementById('modal-body').innerHTML = `
        <div class="row" style="justify-content:space-between; align-items:flex-start">
          <div>
            <h2 style="margin:0;font-size:18px">#${it.id} ${esc(it.subject)}</h2>
            <div class="meta">${esc(it.sender)} &bull; ${esc(it.category)} &rarr; ${esc(it.target_queue)} &bull; Confidence: ${it.confidence}</div>
          </div>
          <button class="btn sec" onclick="closeModal()">Close</button>
        </div>
        ${reasons}
        <div class="section-title">Summary &amp; Extracted Entities</div>
        <div style="font-size:13px">${esc(it.summary)}</div>
        <div class="meta" style="margin-top:6px">
          <b>Amounts:</b> ${(it.entities.amounts || []).map(esc).join(', ') || 'None'} |
          <b>Invoices:</b> ${(it.entities.invoice_numbers || []).map(esc).join(', ') || 'None'} |
          <b>Due/Urgency:</b> ${(it.entities.due_dates || []).map(esc).join(', ') || 'None'}
        </div>
        <div class="section-title">Recommended Actions</div>
        <ul style="margin:4px 0 10px 18px;font-size:13px">${actionsHtml}</ul>
        <div class="section-title">Draft Reply (Editable before Dispatch)</div>
        <input type="text" id="ed-subj" value="${esc(it.draft_reply.subject)}" style="width:100%;margin-bottom:8px" />
        <textarea id="ed-body" style="min-height:120px">${esc(it.draft_reply.body)}</textarea>
        <div class="row" style="margin-top:12px;justify-content:space-between">
          <div class="row">
            <button class="btn" onclick="approveItem(${it.id})">Approve &amp; Dispatch</button>
            <button class="btn sec" onclick="copyReply()">Copy Reply</button>
            <button class="btn danger" onclick="rejectItem(${it.id})">Reject</button>
          </div>
          <button class="btn danger" onclick="deleteItem(${it.id})">Delete</button>
        </div>
        <div class="section-title">Audit Trail</div>
        <div>${auditHtml}</div>
      `;
      document.getElementById('modal-bg').classList.add('open');
    }

    function closeModal() { document.getElementById('modal-bg').classList.remove('open'); }

    async function approveItem(id) {
      const reply_subject = document.getElementById('ed-subj').value;
      const reply_body = document.getElementById('ed-body').value;
      await fetch(`/api/items/${id}/approve`, {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({reply_subject, reply_body})
      });
      closeModal();
      setStatus(`Item #${id} approved and dispatched.`);
      await refreshAll();
    }

    async function rejectItem(id) {
      await fetch(`/api/items/${id}/reject`, {method: 'POST'});
      closeModal();
      setStatus(`Item #${id} rejected.`);
      await refreshAll();
    }

    async function deleteItem(id) {
      await fetch(`/api/items/${id}`, {method: 'DELETE'});
      closeModal();
      await refreshAll();
    }

    async function copyReply() {
      const txt = `Subject: ${document.getElementById('ed-subj').value}\\n\\n${document.getElementById('ed-body').value}`;
      await navigator.clipboard.writeText(txt);
      setStatus('Reply copied to clipboard.');
    }

    async function refreshAll() {
      await loadStats();
      await loadItems();
    }
    refreshAll();
  </script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
async def console() -> HTMLResponse:
    """Serve the AI Operations Console."""
    return HTMLResponse(content=CONSOLE_HTML)
